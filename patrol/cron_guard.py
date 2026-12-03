"""Wrap one cron command; when it keeps failing, open one work item for a human. No model involved.

Background: a production checkout was switched to the wrong branch and seven data-ingestion cron
jobs failed every day. Their log said FAILED for four days in a row, but nothing put that log in
front of a person; a manual inventory found it on day six. Machines could not reach each other, so
the alarm has to come from the machine where the job runs; the work tracker is reachable from all.

Rules:

* **Threshold.** ``--threshold N`` consecutive failures before escalating (default 1). Jobs with a
  known flaky first attempt can wait for the second.
* **One item per job and error.** The marker is ``cron:<host>:<job>#<fingerprint>``. The fingerprint
  is a hash of the last error-like line with digits and hashes removed. With a job-only marker, one
  open item once covered three different root causes in a row and the later two were never seen.
* **Recovery is reported, not closed.** When a failing job succeeds again, the open item gets a
  comment. Closing it is a human decision: recovery is not the same as knowing the cause.
* **Secrets are redacted** from anything sent to the tracker. Covered forms: credentials in
  connection URLs; ``NAME=value`` / ``NAME: value`` / ``"name": "value"`` where the name contains
  pass, pwd, secret, token or key (``DB_PASSWORD``, ``PGPASSWORD``, ``PRIVATE_KEY``...);
  ``Authorization: Bearer`` and ``Basic`` values; ``--password`` arguments; ``-p<pw>`` after mysql
  commands; ``NAME value`` with an upper-case secret-like name (``PGPASSWORD hunter2``);
  ``curl -u user:pass``; PEM private key blocks; cloud access key ids; GitHub (``ghp_``,
  ``github_pat_``...), ``sk-`` and Slack ``xox?-`` tokens (any letter); bare JWTs. Anything else is not
  guaranteed, so the list grows with every miss (a missed spelling once leaked a value).
* **The command's output streams through** to stdout line by line, so cron's own mail still works
  and a long job shows progress, and the exit code is the command's exit code, so existing
  ``|| ...`` chains keep working.
* **A hung command is a failure.** ``--timeout`` (default 3600 s) kills its whole process group;
  the guard reports exit code 124 and escalates like any other failure, instead of hanging with it.
* **The tracker CLI must be on PATH.** cron's PATH is narrow; if the CLI is missing the alarm cannot
  be raised, so the guard says so loudly before running the command.

The default is to act, not to dry-run, unlike the other patrol scripts: a wrapper that does nothing
by default is no alarm at all. Use ``--dry-run`` to try it.

Usage::

    python -m patrol.cron_guard --job ingest --log /var/log/ingest.log \\
        --shell 'run-ingest >> /var/log/ingest.log 2>&1'
    python -m patrol.cron_guard --job demo --dry-run --shell 'false'

Settings from the environment: ``PATROL_HOST`` (host name used in markers; hostnames like "ubuntu"
collide), ``CRON_GUARD_STATE`` (state directory), ``TRACKER_CLI``, ``PATROL_ASSIGNEE``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from functools import partial
from pathlib import Path

from patrol._escalate import MISSING_ASSIGNEE, Escalator, default_assignee
from patrol.tracker import CLI_ENV, DEFAULT_CLI, CliTracker, Tracker, TrackerError

TAIL_LINES = 40
# Kept in memory for the fingerprint and the summary; the full output already streamed to stdout
KEEP_LINES = 1000
ShellRunner = Callable[[str], tuple[int, str]]

_SECRET_NAME = r"[A-Za-z0-9_-]*(?:pass(?:word|wd)?|ps?w(?:or)?d|secret|token|key)[A-Za-z0-9_-]*"
_REDACTIONS = (
    # PEM private key blocks first, as a whole; a block cut off at the end runs to the end of text.
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.DOTALL
        ),
        "[private key redacted]",
    ),
    # The log tail keeps the last lines, so a block it cuts has lost its BEGIN line: redact the
    # base64 lines that run up to an END line.
    (
        re.compile(r"(?:^[A-Za-z0-9+/=]{16,}\r?\n)+-----END [A-Z0-9 ]*PRIVATE KEY-----", re.MULTILINE),
        "[private key redacted]",
    ),
    (re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@", re.IGNORECASE), r"\1***@"),
    # NAME=value, NAME: value, "name": "value", 'name': 'value' where NAME contains a secret-like
    # word anywhere (DB_PASSWORD, PGPASSWORD, PRIVATE_KEY, api_token ...). The value is a quoted
    # string (which may contain spaces) or a bare token.
    (
        re.compile(
            rf"(?<![A-Za-z0-9_-])(['\"]?)({_SECRET_NAME})\1(\s*[=:]\s*)"
            rf"(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s'\",}}]+)",
            re.IGNORECASE,
        ),
        r"\1\2\1\3***",
    ),
    # NAME value with only spaces between, for upper-case variable names (PGPASSWORD hunter2,
    # PASSWORD hunter2). Upper case only, so that prose such as "password authentication failed"
    # stays readable; upper-case prose such as "KEY FEATURES" is over-redacted, the cheaper mistake.
    (
        re.compile(
            r"(?<![A-Za-z0-9_-])([A-Z0-9_]*(?:PASS(?:WORD|WD)?|PWD|SECRET|TOKEN|KEY)[A-Z0-9_]*)"
            r"([ \t]+)(?![=:*])\S+"
        ),
        r"\1\2***",
    ),
    # curl -u user:pass, --user user:pass, combined short options (-su), quoted values with spaces;
    # the user name is kept
    (
        re.compile(
            r"(\bcurl\b[^\n]*?\s(?:-[A-Za-z]*u|--user)(?:=|\s+))"
            r"(?:'([^':\n]*):[^'\n]*'|\"([^\":\n]*):[^\"\n]*\"|([^\s:'\"]*):\S+)"
        ),
        lambda m: f"{m.group(1)}{m.group(2) or m.group(3) or m.group(4) or ''}:***",
    ),
    (re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"\b(Basic\s+)[A-Za-z0-9+/]{6,}={0,2}", re.IGNORECASE), r"\1***"),
    # Command-line passwords: --password VALUE, --password=VALUE, -pVALUE (mysql style)
    (re.compile(r"(--password[=\s]+)(['\"])(.*?)\2", re.IGNORECASE), r"\1***"),
    (re.compile(r"(--password[=\s]+)(?!['\"])\S+", re.IGNORECASE), r"\1***"),
    # `-p<pw>` only after the MySQL family, where it means a password (elsewhere -p is a port, -pthread...)
    (re.compile(r"((?:mysql|mysqldump|mariadb)\b[^\n]*?\s-p)(?=[^\s-])\S+"), r"\1***"),
    # Cloud access key ids and bare JWTs (three base64url segments, header starts with eyJ)
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA***"),
    # Vendor token prefixes: GitHub (ghp_ gho_ ghu_ ghs_ ghr_, github_pat_), API keys starting sk-
    # (including sk-ant-), Slack (xoxa- xoxb- xoxp- xoxs- xoxr- xoxe- ...)
    (re.compile(r"\b(gh[pousr]_)[A-Za-z0-9]{20,}"), r"\1***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "github_pat_***"),
    (re.compile(r"(?<![A-Za-z0-9_-])sk-(?:ant-)?[A-Za-z0-9_-]{16,}"), "sk-***"),
    (re.compile(r"\b(xox[a-z]-)[A-Za-z0-9-]{10,}"), r"\1***"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), "***.jwt"),
)
_ERROR_LINE = re.compile(r"\w+(?:Error|Exception)\b|Refused|denied|not found|fatal|FAILED", re.IGNORECASE)


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def fingerprint(text: str) -> str:
    """Stable 8-hex id of the error: the last error-like line (else the last line), numbers removed."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    errors = [ln for ln in lines if _ERROR_LINE.search(ln)]
    pick = (errors or lines or [""])[-1]
    norm = re.sub(r"\b[0-9a-f]{7,}\b|\d+", "#", pick.lower())
    return hashlib.sha1(norm.encode()).hexdigest()[:8]


@dataclass(frozen=True)
class State:
    failures: int = 0
    marker: str = ""


def load_state(path: Path) -> State:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return State(failures=int(data.get("failures", 0)), marker=str(data.get("marker", "")))
    except (OSError, ValueError, AttributeError):
        return State()


def save_state(path: Path, state: State) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(state)), encoding="utf-8")
    os.replace(tmp, path)


TIMEOUT_RC = 124


def _shell(command: str, timeout: float = 3600.0) -> tuple[int, str]:
    """Run under /bin/sh, stream stdout+stderr through line by line, keep a copy for the summary.

    The command runs in its own process group and a timeout kills the whole group: killing only
    ``/bin/sh`` leaves its children holding the output pipe, so the guard would hang with them.
    """
    proc = subprocess.Popen(
        ["/bin/sh", "-c", command],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    timed_out = threading.Event()

    def _kill_group() -> None:
        timed_out.set()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    timer = threading.Timer(timeout, _kill_group)
    timer.start()
    lines: deque[str] = deque(maxlen=KEEP_LINES)
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            lines.append(line)
        rc = proc.wait()
    finally:
        timer.cancel()
    if timed_out.is_set() and rc != 0:
        lines.append(f"cron_guard: killed after {timeout:g} s timeout\n")
        rc = TIMEOUT_RC
    return rc, "".join(lines)


def _tail(output: str, log: Path | None) -> str:
    text = output
    if log is not None:
        try:
            text += "\n" + log.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            text += f"\n(could not read {log}: {exc})"
    return "\n".join(text.splitlines()[-TAIL_LINES:])


@dataclass(frozen=True)
class Job:
    name: str
    host: str
    command: str
    log: Path | None
    threshold: int


def on_failure(job: Job, rc: int, tail: str, state: State, escalator: Escalator) -> tuple[State, str]:
    failures = state.failures + 1
    if failures < job.threshold:
        return replace(state, failures=failures), f"failure {failures}/{job.threshold}; not escalating yet"
    marker = f"cron:{job.host}:{job.name}#{fingerprint(tail)}"
    body = (
        f"Cron job `{job.name}` on `{job.host}` exited {rc} ({failures} failures in a row).\n\n"
        f"Command:\n```\n{redact(job.command)}\n```\n\nLast output:\n```\n{redact(tail)}\n```"
    )
    result = escalator.ensure(marker, f"[Ops] cron {job.name} failing on {job.host}", body)
    return State(failures=failures, marker=marker), result.note


def on_success(job: Job, state: State, escalator: Escalator) -> tuple[State, str]:
    if state.failures < job.threshold or not state.marker:
        return State(), "ok"
    existing, _ = escalator.find(state.marker)
    if existing is None:
        return State(), "recovered; no open escalation to notify"
    if not escalator.apply:
        return State(), f"recovered; would comment on {existing.identifier}"
    try:
        escalator.tracker.add_comment(
            existing.id,
            f"[patrol] `{job.name}` succeeded again after "
            f"{state.failures} failures. Left open: recovery is not a root cause.",
        )
    except TrackerError as exc:
        return state, f"recovered, but the comment failed: {exc}"
    return State(), f"recovered; noted on {existing.identifier}"


def guard(
    job: Job, *, state_path: Path, escalator: Escalator, runner: ShellRunner = _shell
) -> tuple[int, str]:
    rc, output = runner(job.command)  # the runner passes the output through as it arrives
    state = load_state(state_path)
    if rc == 0:
        new_state, note = on_success(job, state, escalator)
    else:
        new_state, note = on_failure(job, rc, _tail(output, job.log), state, escalator)
    if escalator.apply:
        save_state(state_path, new_state)
    return rc, note


def main(
    argv: Sequence[str] | None = None,
    *,
    tracker: Tracker | None = None,
    runner: ShellRunner | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m patrol.cron_guard", description=__doc__.split("\n")[0])
    parser.add_argument("--job", required=True)
    parser.add_argument("--shell", required=True, help="command, passed to /bin/sh -c as cron would")
    parser.add_argument("--log", type=Path, default=None, help="absolute path; cron's cwd is $HOME")
    parser.add_argument("--host", default=os.environ.get("PATROL_HOST") or socket.gethostname())
    parser.add_argument("--threshold", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=3600.0, help="seconds before the command is killed")
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(os.environ.get("CRON_GUARD_STATE", "~/.cache/cron-guard")).expanduser(),
    )
    parser.add_argument("--cli", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", args.job) or args.threshold < 1 or args.timeout <= 0:
        parser.error("--job must be [A-Za-z0-9_.-]+, --threshold >= 1 and --timeout > 0")
    if tracker is None:
        # The one fallback to the conventional name: cron passes a bare environment, and a guard that
        # refused to start would turn a configuration gap into a missed job. It only writes on failure.
        tracker = CliTracker(cli=args.cli or os.environ.get(CLI_ENV) or DEFAULT_CLI)
        if shutil.which(tracker.cli) is None:
            print(
                f"cron_guard: '{tracker.cli}' is not on PATH; a failure here cannot be escalated",
                file=sys.stderr,
            )
    if default_assignee() is None and not args.dry_run:
        # The job still runs (skipping it would turn a config gap into an outage); only escalation fails
        print(f"cron_guard: {MISSING_ASSIGNEE}; a failure here cannot be escalated", file=sys.stderr)
    job = Job(args.job, args.host, args.shell, args.log, args.threshold)
    escalator = Escalator(tracker, default_assignee(), apply=not args.dry_run)
    runner = runner or partial(_shell, timeout=args.timeout)
    rc, note = guard(job, state_path=args.state_dir / f"{args.job}.json", escalator=escalator, runner=runner)
    print(f"cron_guard[{args.job}]: rc={rc}; {note}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
