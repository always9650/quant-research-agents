"""Per-run budget: a PostToolUse hook that tells an agent how far it has gone.

Why
---
The token cost of one agent run is roughly the sum of the context sent on every turn. The context
grows as the run goes on, so cost grows with roughly the square of the number of turns. One measured
run made 40 tool calls, its context grew from 55K to 190K tokens, and it read 3.8M tokens from cache in
total; loading the work item on the first turn was about 1.4% of that. (These numbers are from the
platform's server-side usage and run log, not the transcript: an earlier version of this hook summed
transcript lines and reported the same run as 88 turns and 10.0M.)

So the expensive failure is not "the run cost a lot". It is "the run hit the usage limit after an
hour of exploration that nobody else can see", and the next run starts that exploration again.
An agent therefore needs to know, inside the run, how far it has gone, so that it turns progress into
visible state (a commit, a progress comment, a job card) before it is cut off.

Why a hook and not a rule
-------------------------
The rule "a run stays within 40 tool turns" was added to the agents' instructions on 2026-10-06. That
same day a run went 108 tool turns, 2.7 times the budget, because checking the budget depended on the agent
remembering to check. (108 is counted from the platform's server-side run messages, not from the
transcript counter below.) As a PostToolUse hook, the harness injects one line into the context when the
run crosses 70% and 100%; the agent sees it whether it remembers or not.

What it reads
-------------
The Claude Code transcript (JSONL). Every assistant message carries ``message.usage``. The hook only
reads a local file: no API call, no tokens, no credentials. The hook input gives
``transcript_path``; when it is missing the newest transcript of the working directory is used.

Settings (environment variables, all optional)
----------------------------------------------
``RUN_BUDGET_TURNS``      turn budget (default 40)
``RUN_BUDGET_READ_M``     cache-read budget in millions of tokens (default 5.0)
``RUN_BUDGET_GATE_ENV``   name of the variable that marks an agent run (default ``AGENT_TASK_ID``).
                          The hook does nothing when that variable is unset, so a person's own
                          interactive session is never nagged.
``RUN_BUDGET_STATE_DIR``  where the reminder throttle state is kept (default ``~/.cache/run-budget``)

Usage
-----
    python -m hooks.run_budget hook                      # hook entry point (stdin = hook JSON)
    python -m hooks.run_budget report --transcript F     # table for a person or a script
    python -m hooks.run_budget settings-json             # the settings block to install the hook

``report`` exit codes, so it can gate a script: 0 under 70%, 1 at 70% (wrap up), 2 over budget
(hand off), 3 no transcript found, 4 invalid budget settings. The hook itself always exits 0:
a broken budget reminder must never fail the run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TextIO

DEFAULT_TURNS = 40
DEFAULT_READ_M = 5.0
DEFAULT_GATE_ENV = "AGENT_TASK_ID"
WARN_RATIO = 0.70
REMIND_EVERY_TURNS = 10
# Every tool: MCP tools and web search grow the context as much as file reads do, and a run built
# mostly on them would otherwise never be reminded. The hook only reads a local file, so the cost of
# running it after every tool call is small.
HOOK_MATCHER = "*"
STATE_MAX_AGE_DAYS = 7
BAND_OK, BAND_WARN, BAND_OVER = "ok", "warn", "over"
# Claude Code names a project directory after the working directory with '/', '_' and '.' as '-'.
_SLUG_RE = re.compile(r"[/_.]")


@dataclass(frozen=True)
class Budget:
    turns: int = DEFAULT_TURNS
    read_tokens: int = int(DEFAULT_READ_M * 1_000_000)

    @staticmethod
    def from_env(env: Mapping[str, str]) -> Budget:
        turns = int(env.get("RUN_BUDGET_TURNS") or DEFAULT_TURNS)
        read_m = float(env.get("RUN_BUDGET_READ_M") or DEFAULT_READ_M)
        if turns <= 0 or read_m <= 0:
            raise ValueError("RUN_BUDGET_TURNS and RUN_BUDGET_READ_M must be positive")
        return Budget(turns=turns, read_tokens=int(read_m * 1_000_000))


@dataclass(frozen=True)
class Usage:
    turns: int = 0
    cache_read: int = 0
    cache_write: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    context_first: int = 0
    context_now: int = 0


def usage_from_lines(lines: Iterable[str]) -> Usage:
    """Sum the usage of assistant messages. Bad lines are skipped: the transcript is written while
    the run is going, so the last line can be half written.

    One assistant message is written as several lines (one per content block), each carrying the same
    ``message.id`` and the same ``usage``. Counting lines nearly doubles both turns and cache reads
    (one transcript: 249 usage lines for 130 messages), so a message id is counted once. Lines without
    an id are counted one by one."""
    turns = read = write = inp = out = first = now = 0
    seen: set[str] = set()
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        message = record.get("message") if isinstance(record, dict) else None
        usage = message.get("usage") if isinstance(message, dict) else None
        if not isinstance(usage, dict):
            continue
        message_id = message.get("id")
        if isinstance(message_id, str) and message_id:
            if message_id in seen:
                continue
            seen.add(message_id)
        r = int(usage.get("cache_read_input_tokens") or 0)
        w = int(usage.get("cache_creation_input_tokens") or 0)
        i = int(usage.get("input_tokens") or 0)
        turns += 1
        read, write, inp = read + r, write + w, inp + i
        out += int(usage.get("output_tokens") or 0)
        now = r + w + i
        first = now if turns == 1 else first
    return Usage(turns, read, write, inp, out, first, now)


def read_usage(transcript: Path) -> Usage:
    with transcript.open(encoding="utf-8", errors="replace") as fh:
        return usage_from_lines(line for line in fh if line.strip())


def used_ratio(usage: Usage, budget: Budget) -> float:
    """The larger of the two ratios: either axis alone can make a run too expensive."""
    return max(usage.turns / budget.turns, usage.cache_read / budget.read_tokens)


def band(ratio: float) -> str:
    if ratio >= 1.0:
        return BAND_OVER
    return BAND_WARN if ratio >= WARN_RATIO else BAND_OK


def exit_code(ratio: float) -> int:
    return {BAND_OK: 0, BAND_WARN: 1, BAND_OVER: 2}[band(ratio)]


def should_remind(now_band: str, turns: int, last: Mapping[str, object]) -> bool:
    """Always remind when the band changes; inside a non-ok band, remind again every N turns so a
    long tail does not forget. Nothing is said while the run is under 70%."""
    if now_band == BAND_OK:
        return False
    if last.get("band") != now_band:
        return True
    return turns - int(last.get("turns") or 0) >= REMIND_EVERY_TURNS


def reminder(usage: Usage, budget: Budget, ratio: float) -> str:
    head = (
        f"[run budget] turn {usage.turns}/{budget.turns}, "
        f"cache read {usage.cache_read / 1e6:.1f}M/{budget.read_tokens / 1e6:.1f}M, "
        f"context now {usage.context_now / 1000:.0f}K ({ratio * 100:.0f}% used)."
    )
    if band(ratio) == BAND_OVER:
        return (
            f"{head} Over budget: make progress visible now (commit and push, post a hand-off "
            "comment), open the remaining work as a staged sub-item, and end the run. The risk of "
            "going on is not the cost; it is losing the whole exploration when the limit hits."
        )
    return (
        f"{head} 70% reached: start wrapping up. Make progress visible (commit and push, a progress "
        "comment, a job card) and do not open new lines of exploration."
    )


# ── locating the transcript ──────────────────────────────────────────────────
def slug_for(path: Path) -> str:
    return _SLUG_RE.sub("-", str(path))


def find_transcript(payload: Mapping[str, object], projects_dir: Path) -> Path | None:
    explicit = payload.get("transcript_path")
    if isinstance(explicit, str) and Path(explicit).is_file():
        return Path(explicit)
    cwd = payload.get("cwd")
    if not isinstance(cwd, str):
        return None
    folder = projects_dir / slug_for(Path(cwd).resolve())
    session = payload.get("session_id")
    if isinstance(session, str) and (folder / f"{session}.jsonl").is_file():
        return folder / f"{session}.jsonl"
    files = [f for f in folder.glob("*.jsonl") if f.is_file()] if folder.is_dir() else []
    return max(files, key=lambda f: f.stat().st_mtime) if files else None


# ── throttle state ───────────────────────────────────────────────────────────
def state_path(state_dir: Path, run_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "-", run_id)[:80]
    return state_dir / f"{safe}.json"


def load_state(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: Path, state: Mapping[str, object]) -> None:
    """Atomic write. A failure only means one extra reminder, so it is reported and ignored."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(dict(state)), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        print(f"run-budget: could not save throttle state ({exc})", file=sys.stderr)
        return
    prune_state(path.parent, keep=path)


def prune_state(state_dir: Path, keep: Path, max_age_days: float = STATE_MAX_AGE_DAYS) -> int:
    """Delete throttle files of runs older than ``max_age_days``: one file per run would otherwise
    pile up forever. Returns how many were removed; errors are ignored (the next write retries)."""
    cutoff = time.time() - max_age_days * 86400
    removed = 0
    for old in state_dir.glob("*.json"):
        try:
            if old != keep and old.stat().st_mtime < cutoff:
                old.unlink()
                removed += 1
        except OSError:
            continue
    return removed


# ── entry points ─────────────────────────────────────────────────────────────
def hook_output(text: str) -> dict[str, object]:
    return {
        "systemMessage": text,
        "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text},
    }


def run_hook(stdin: TextIO, stdout: TextIO, env: Mapping[str, str]) -> int:
    """Fail open: any error is logged to stderr and the tool result passes through unchanged."""
    run_id = env.get(env.get("RUN_BUDGET_GATE_ENV") or DEFAULT_GATE_ENV)
    if not run_id:
        return 0
    try:
        payload = json.load(stdin)
        payload = payload if isinstance(payload, dict) else {}
        budget = Budget.from_env(env)
        config_dir = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        transcript = find_transcript(payload, config_dir / "projects")
        if transcript is None:
            return 0
        usage = read_usage(transcript)
        ratio = used_ratio(usage, budget)
        state_dir = Path(env.get("RUN_BUDGET_STATE_DIR") or Path.home() / ".cache" / "run-budget")
        path = state_path(state_dir, run_id)
        if not should_remind(band(ratio), usage.turns, load_state(path)):
            return 0
        save_state(path, {"band": band(ratio), "turns": usage.turns})
        json.dump(hook_output(reminder(usage, budget, ratio)), stdout)
    except Exception as exc:  # noqa: BLE001 - fail open, but visibly
        print(f"run-budget: skipped ({type(exc).__name__}: {exc})", file=sys.stderr)
    return 0


def run_report(transcript: Path, budget: Budget, as_json: bool, stdout: TextIO) -> int:
    if not transcript.is_file():
        print(f"run-budget: no transcript at {transcript}", file=sys.stderr)
        return 3
    usage = read_usage(transcript)
    ratio = used_ratio(usage, budget)
    if as_json:
        json.dump({**asdict(usage), "used_ratio": round(ratio, 3), "band": band(ratio)}, stdout)
        stdout.write("\n")
    else:
        stdout.write(
            f"turns       {usage.turns} / {budget.turns}\n"
            f"cache read  {usage.cache_read / 1e6:.2f}M / {budget.read_tokens / 1e6:.1f}M\n"
            f"context     first {usage.context_first / 1000:.0f}K -> now {usage.context_now / 1000:.0f}K\n"
            f"used        {ratio * 100:.0f}% ({band(ratio)})\n"
        )
    return exit_code(ratio)


def check_script_path(script: str) -> str:
    """The settings command puts the path inside double quotes so that ``$HOME`` still expands.
    Characters that would end or escape that quoting are refused. The same function, character for
    character, is in both hooks (each hook is a single file with no imports from this repository);
    a test keeps the copies identical."""
    if any(c in script for c in '"`\\'):
        raise ValueError(f"script path may not contain quotes, backticks or backslashes: {script!r}")
    return script


def settings_json(script: str) -> str:
    command = f'python3 "{check_script_path(script)}" hook'
    group = {"matcher": HOOK_MATCHER, "hooks": [{"type": "command", "command": command}]}
    return json.dumps({"hooks": {"PostToolUse": [group]}}, indent=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-run token budget for agent runs")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hook", help="PostToolUse hook entry point")
    report = sub.add_parser("report", help="print the budget used by one transcript")
    report.add_argument("--transcript", type=Path, required=True)
    report.add_argument("--json", action="store_true")
    install = sub.add_parser("settings-json", help="print the hook settings block")
    install.add_argument("--script", default="$HOME/.local/share/agent-hooks/run_budget.py")
    args = parser.parse_args(argv)
    if args.cmd == "hook":
        return run_hook(sys.stdin, sys.stdout, os.environ)
    if args.cmd == "report":
        try:
            budget = Budget.from_env(os.environ)
        except ValueError as exc:
            print(f"run-budget: {exc}", file=sys.stderr)
            return 4
        return run_report(args.transcript, budget, args.json, sys.stdout)
    try:
        print(settings_json(args.script))
    except ValueError as exc:
        print(f"run-budget: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
