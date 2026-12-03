"""Park work that stopped on a credential failure behind one escalation per machine, then release it.

Background: one machine's model credential expired and every run on it failed within seconds. None of
the existing patrols handled it (restarting on a usage limit deliberately excludes authentication:
without a new credential every restart fails again). Worse, the agent whose job was to tell the
human about stuck work lived on the same machine and failed with the same error: the escalation path
shared the fault. Research stood still for 11 hours. This script runs on a plain scheduler elsewhere
and uses no model, so it does not go down with the machine it reports on.

Decision for each open item (runs newest first)::

    any run active                                       -> leave
    already blocked with a declared dependency           -> leave (blocked_resume owns it)
    latest run did not fail on authentication            -> leave
    assignee is not an agent, or reassigned since        -> leave
    the same runtime has a later successful run          -> resume (credential has been replaced)
    failed less than --guard-minutes ago                 -> cooling (token refresh races)
    otherwise                                            -> park

A credential belongs to a machine, so one later success on the same runtime is enough evidence of
recovery; there is no need to probe each item.

Park: one escalation per broken runtime (marker ``auth:<runtime>``) assigned to a human; each victim
gets ``blocked_on: <escalation>`` and status ``blocked``. When the human replaces the credential and
closes the escalation, :mod:`patrol.blocked_resume` wakes the victims in priority order. No new
wake-up path is needed, and nothing is restarted while the credential is still bad. The victims get
no comment: a member's comment would wake an agent that cannot run.

Usage::

    python -m patrol.auth_escalate              # dry run
    python -m patrol.auth_escalate --apply

Exit codes: 0 nothing to do or all succeeded; 1 dry run found work or an action failed;
2 the issue list could not be read.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from patrol._common import (
    CLASS_AUTH,
    Row,
    add_common_args,
    report,
    run_class,
    schedule_from_args,
    tracker_from_args,
)
from patrol._escalate import MISSING_ASSIGNEE, Escalator, default_assignee
from patrol._priority import Schedule, select
from patrol.blocked_resume import BLOCKED_ON, BLOCKED_SINCE, NOT_BEFORE
from patrol.tracker import Issue, Run, Tracker, TrackerError

PARK, RESUME, COOLING, DEFERRED, FAILED = "park", "resume", "cooling", "deferred", "failed"
QUIET = frozenset({"leave"})
SUCCESS_STATUSES = frozenset({"completed", "succeeded"})


@dataclass(frozen=True)
class Verdict:
    verdict: str
    reason: str
    runtime_id: str | None = None


def latest_success(all_runs: Mapping[str, Sequence[Run]]) -> dict[str, datetime]:
    """Most recent start time of a successful run, per runtime, across every scanned item."""
    best: dict[str, datetime] = {}
    for runs in all_runs.values():
        for run in runs:
            if run.status in SUCCESS_STATUSES and run.runtime_id and run.started_at:
                best[run.runtime_id] = max(best.get(run.runtime_id, run.started_at), run.started_at)
    return best


def decide(
    issue: Issue, runs: Sequence[Run], recovered: Mapping[str, datetime], now: datetime, guard: timedelta
) -> Verdict:
    if any(r.is_active for r in runs):
        return Verdict("leave", "a run is active")
    if issue.status == "blocked" and (issue.metadata.get(BLOCKED_ON) or issue.metadata.get(NOT_BEFORE)):
        return Verdict("leave", "already waiting on a declared dependency")
    if not runs or runs[0].status != "failed" or run_class(runs[0]) != CLASS_AUTH:
        return Verdict("leave", "latest run did not fail on authentication")
    latest = runs[0]
    if not issue.assignee_is_agent or latest.agent_id != issue.assignee_id:
        return Verdict("leave", "not an agent, or reassigned since the failure")
    runtime = latest.runtime_id or "unknown-runtime"
    failed_start = latest.started_at or latest.completed_at or now
    if runtime in recovered and recovered[runtime] > failed_start:
        return Verdict(RESUME, f"runtime {runtime} has succeeded since", runtime)
    if now - (latest.completed_at or failed_start) < guard:
        return Verdict(COOLING, "just failed; a token refresh may still land", runtime)
    return Verdict(PARK, f"credential failure on runtime {runtime}", runtime)


def scan(tracker: Tracker, now: datetime, guard: timedelta) -> list[tuple[Issue, Verdict]]:
    open_items = [i for i in tracker.list_issues() if not i.is_closed]
    runs: dict[str, list[Run]] = {}
    failed: dict[str, str] = {}
    for issue in open_items:
        try:
            runs[issue.id] = tracker.list_runs(issue.id)
        except TrackerError as exc:
            failed[issue.id] = str(exc)
    recovered = latest_success(runs)
    return [
        (
            i,
            Verdict(FAILED, f"could not read runs: {failed[i.id]}")
            if i.id in failed
            else decide(i, runs[i.id], recovered, now, guard),
        )
        for i in open_items
    ]


def park(
    tracker: Tracker, victims: Sequence[Issue], runtime: str, apply: bool, now: datetime | None = None
) -> tuple[str, bool]:
    """Open (or reuse) the runtime's escalation and point every victim at it."""
    names = [v.identifier for v in victims]
    body = (
        f"Runs on runtime `{runtime}` fail on authentication. Replace the credential on that machine, "
        "then close this item; the parked items below are woken automatically in priority order.\n\n"
        + "\n".join(f"- {n}" for n in names)
    )
    result = Escalator(tracker, default_assignee(), apply).ensure(
        f"auth:{runtime}", f"[Ops] Credential failure on runtime {runtime}", body, names
    )
    if not apply or result.issue is None:
        return result.note, result.ok
    try:
        for victim in victims:
            tracker.set_metadata(victim.id, BLOCKED_ON, result.issue.identifier)
            if now is not None:
                tracker.set_metadata(victim.id, BLOCKED_SINCE, now.isoformat())
            tracker.set_status(victim.id, "blocked")
    except TrackerError as exc:
        return f"{result.note}; parking failed: {exc}", False
    return f"{result.note}; parked behind {result.issue.identifier}", result.ok


def run_pass(
    tracker: Tracker, *, now: datetime, guard: timedelta, schedule: Schedule, limit: int, apply: bool
) -> tuple[list[Row], bool]:
    scanned = scan(tracker, now, guard)
    chosen = select(
        [s for s in scanned if s[1].verdict == RESUME],
        lambda s: s[0].priority,
        limit=limit,
        now=now,
        schedule=schedule,
    )
    deferred = {id(s): why for s, why in chosen.deferred}
    by_runtime: dict[str, list[Issue]] = defaultdict(list)
    rows, ok = [], True
    for entry in scanned:
        issue, v = entry
        verdict, reason = v.verdict, v.reason
        if id(entry) in deferred:
            verdict, reason = DEFERRED, f"{reason}; {deferred[id(entry)]}"
        elif verdict == RESUME and apply:
            try:
                tracker.rerun(issue.id)
            except TrackerError as exc:
                verdict, reason, ok = FAILED, f"rerun failed: {exc}", False
        elif verdict == PARK:
            by_runtime[v.runtime_id or "unknown-runtime"].append(issue)
        rows.append(Row(issue.id, issue.identifier, verdict, reason, issue.priority))
    for runtime, victims in by_runtime.items():
        note, parked = park(tracker, victims, runtime, apply, now)
        ok = ok and parked
        rows.append(Row("-", f"auth:{runtime}", "escalated" if parked else FAILED, note))
    return rows, ok


def exit_code(rows: Sequence[Row], ok: bool, apply: bool) -> int:
    verdicts = {r.verdict for r in rows}
    if not ok or FAILED in verdicts:
        return 1
    return 1 if (not apply and verdicts & {PARK, RESUME}) else 0


def main(
    argv: Sequence[str] | None = None, *, tracker: Tracker | None = None, now: datetime | None = None
) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m patrol.auth_escalate", description=__doc__.split("\n")[0]
    )
    add_common_args(parser)
    parser.add_argument("--max-resume", type=int, default=2, help="restarts per pass; -1 for no cap")
    parser.add_argument("--guard-minutes", type=float, default=15)
    args = parser.parse_args(argv)
    if args.apply and default_assignee() is None:
        print(
            f"auth_escalate: {MISSING_ASSIGNEE}; refusing to act without someone to escalate to",
            file=sys.stderr,
        )
        return 2
    tracker = tracker or tracker_from_args(args)
    try:
        rows, ok = run_pass(
            tracker,
            now=now or datetime.now(UTC),
            guard=timedelta(minutes=args.guard_minutes),
            schedule=schedule_from_args(args),
            limit=args.max_resume,
            apply=args.apply,
        )
    except TrackerError as exc:
        print(f"auth_escalate: cannot list issues: {exc}", file=sys.stderr)
        return 2
    report(rows, as_json=args.json, quiet=QUIET)
    return exit_code(rows, ok, args.apply)


if __name__ == "__main__":
    sys.exit(main())
