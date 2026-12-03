"""Restart work that stopped on a usage limit, once the limit has reset, a few items per pass.

Background: when the model subscription's usage window is exhausted, running and newly started
agent runs fail with a quota (or rate-limit) error. The platform does not retry those, so the work
item just stops until somebody notices. This script runs every 15 minutes from a plain scheduler.
Because it is not an agent, it keeps running while the limit is exhausted; it therefore reads the
reset time from the error text ("resets 3:40pm (Asia/Taipei)") and waits until then.

Decision for each `todo` or `in_progress` item assigned to an agent (runs are newest first)::

    no runs                                              -> leave
    any run still active                                 -> leave (a rerun would start parallel work)
    latest run did not fail on quota / rate limit        -> leave
    the item was reassigned since that run               -> leave
    quota, reset time + grace not reached                -> cooling
    quota, no readable reset time, failed < guard min    -> cooling
    rate limit, failed < rate guard min                  -> cooling
    N consecutive runs that failed within seconds        -> gave up, list for a human
    otherwise                                            -> resume (subject to the per-pass cap)

The "gave up" rule exists for the case where the patrol keeps running but one model's weekly limit
keeps blocking a specific agent; without it the patrol would restart a doomed run every pass.

Usage::

    python -m patrol.quota_resume              # dry run: report only
    python -m patrol.quota_resume --apply      # restart, at most --max-resume per pass

Exit codes: 0 nothing to do or all actions succeeded; 1 dry run found work, an action failed, or
something gave up; 2 the issue list could not be read (this pass is invalid).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from patrol._common import (
    CLASS_QUOTA,
    CLASS_RATE,
    Row,
    add_common_args,
    report,
    run_class,
    schedule_from_args,
    tracker_from_args,
)
from patrol._priority import Schedule, select
from patrol.tracker import Issue, Run, Tracker, TrackerError

RESUME, DEFERRED, COOLING, GAVE_UP, FAILED = "resume", "deferred", "cooling", "gave_up", "failed"
QUIET = frozenset({"leave"})
RESET_GRACE = timedelta(minutes=2)
MAX_RESET_HORIZON = timedelta(days=8)  # weekly limits reset within a week; anything later is a misparse
_RESET = re.compile(
    r"resets\s+(?:(?P<mon>[A-Za-z]{3})[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+)?"
    r"(?P<hour>\d{1,2})(?::(?P<min>\d{2}))?\s*(?P<ampm>am|pm)\s*\((?P<tz>[A-Za-z_/+\-0-9]+)\)",
    re.IGNORECASE,
)
_MONTHS = {
    m: i
    for i, m in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1
    )
}


@dataclass(frozen=True)
class Config:
    quota_guard: timedelta = timedelta(minutes=30)
    rate_guard: timedelta = timedelta(minutes=10)
    fast_fail: timedelta = timedelta(seconds=120)
    max_fast_streak: int = 3


def _candidate(m: re.Match[str], anchor: datetime) -> datetime | None:
    try:
        tz = ZoneInfo(m["tz"])
    except (ZoneInfoNotFoundError, ValueError):
        return None
    hour = int(m["hour"]) % 12 + (12 if m["ampm"].lower() == "pm" else 0)
    local = anchor.astimezone(tz)
    try:
        if m["mon"]:
            month = _MONTHS.get(m["mon"].lower())
            if month is None:
                return None
            stamp = local.replace(
                month=month, day=int(m["day"]), hour=hour, minute=int(m["min"] or 0), second=0, microsecond=0
            )
            return stamp if stamp >= local else stamp.replace(year=stamp.year + 1)
        stamp = local.replace(hour=hour, minute=int(m["min"] or 0), second=0, microsecond=0)
    except ValueError:
        return None
    return stamp if stamp >= local else stamp + timedelta(days=1)


def reset_time(run: Run) -> datetime | None:
    """The reset moment written in the error text, anchored on the run's start; None if unreadable."""
    anchor = run.started_at or run.completed_at
    m = _RESET.search(run.error)
    if anchor is None or m is None:
        return None
    stamp = _candidate(m, anchor)
    if stamp is None or stamp - anchor > MAX_RESET_HORIZON:
        return None
    return stamp.astimezone(UTC)


def fast_streak(runs: Sequence[Run], fast_fail: timedelta) -> int:
    """How many of the newest runs, in a row, failed on quota within ``fast_fail`` of starting."""
    count = 0
    for run in runs:
        quick = (
            run.started_at is not None
            and run.completed_at is not None
            and run.completed_at - run.started_at <= fast_fail
        )
        if run.status != "failed" or run_class(run) not in (CLASS_QUOTA, CLASS_RATE) or not quick:
            break
        count += 1
    return count


def decide(issue: Issue, runs: Sequence[Run], now: datetime, cfg: Config) -> tuple[str, str]:
    if not runs:
        return "leave", "no runs"
    if any(r.is_active for r in runs):
        return "leave", "a run is active"
    latest = runs[0]
    kind = run_class(latest)
    if latest.status != "failed" or kind not in (CLASS_QUOTA, CLASS_RATE):
        return "leave", "latest run did not fail on a usage limit"
    if latest.agent_id != issue.assignee_id:
        return "leave", "reassigned since the failed run"
    failed_at = latest.completed_at or latest.started_at or now
    if kind == CLASS_QUOTA:
        reset = reset_time(latest)
        if reset is not None and now < reset + RESET_GRACE:
            return COOLING, f"limit resets at {reset.isoformat(timespec='minutes')}"
        if reset is None and now - failed_at < cfg.quota_guard:
            return COOLING, "no reset time in the error; waiting the minimum guard"
    elif now - failed_at < cfg.rate_guard:
        return COOLING, "rate limited; waiting the guard"
    if fast_streak(runs, cfg.fast_fail) >= cfg.max_fast_streak:
        return GAVE_UP, f"{cfg.max_fast_streak} runs in a row were refused at start; needs a human"
    return RESUME, f"{kind} limit has passed"


# A usage limit interrupts runs on items that are being worked on or about to be. Listing only these
# statuses keeps each pass proportional to the open work, not to the whole history of the workspace.
SCAN_STATUSES = ("todo", "in_progress")


def scan(tracker: Tracker, now: datetime, cfg: Config) -> list[tuple[Issue, str, str]]:
    """Pure reading. A failure to list issues propagates; a failure on one item is recorded and skipped."""
    out: list[tuple[Issue, str, str]] = []
    candidates = [i for status in SCAN_STATUSES for i in tracker.list_issues(status=status)]
    for issue in candidates:
        if issue.is_closed or not issue.assignee_is_agent:
            continue
        try:
            verdict, reason = decide(issue, tracker.list_runs(issue.id), now, cfg)
        except TrackerError as exc:
            verdict, reason = FAILED, f"could not read runs: {exc}"
        out.append((issue, verdict, reason))
    return out


def run_pass(
    tracker: Tracker, *, now: datetime, cfg: Config, schedule: Schedule, limit: int, apply: bool
) -> tuple[list[Row], bool]:
    """Scan, cap, and (with ``apply``) rerun. Returns the report rows and whether everything succeeded."""
    scanned = scan(tracker, now, cfg)
    resumable = [s for s in scanned if s[1] == RESUME]
    chosen = select(resumable, lambda s: s[0].priority, limit=limit, now=now, schedule=schedule)
    deferred = {id(s): why for s, why in chosen.deferred}
    rows, ok = [], True
    for entry in scanned:
        issue, verdict, reason = entry
        if id(entry) in deferred:
            verdict, reason = DEFERRED, f"{reason}; {deferred[id(entry)]}"
        elif verdict == RESUME and apply:
            try:
                tracker.rerun(issue.id)
            except TrackerError as exc:
                verdict, reason, ok = FAILED, f"rerun failed: {exc}", False
        rows.append(Row(issue.id, issue.identifier, verdict, reason, issue.priority))
    return rows, ok


def exit_code(rows: Sequence[Row], ok: bool, apply: bool) -> int:
    verdicts = {r.verdict for r in rows}
    if not ok or GAVE_UP in verdicts or FAILED in verdicts:
        return 1
    return 1 if (not apply and RESUME in verdicts) else 0


def main(
    argv: Sequence[str] | None = None, *, tracker: Tracker | None = None, now: datetime | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="python -m patrol.quota_resume", description=__doc__.split("\n")[0])
    add_common_args(parser)
    parser.add_argument("--max-resume", type=int, default=2, help="restarts per pass; -1 for no cap")
    parser.add_argument("--quota-guard-minutes", type=float, default=30)
    parser.add_argument("--rate-guard-minutes", type=float, default=10)
    args = parser.parse_args(argv)
    cfg = Config(
        quota_guard=timedelta(minutes=args.quota_guard_minutes),
        rate_guard=timedelta(minutes=args.rate_guard_minutes),
    )
    tracker = tracker or tracker_from_args(args)
    try:
        rows, ok = run_pass(
            tracker,
            now=now or datetime.now(UTC),
            cfg=cfg,
            schedule=schedule_from_args(args),
            limit=args.max_resume,
            apply=args.apply,
        )
    except TrackerError as exc:
        print(f"quota_resume: cannot list issues: {exc}", file=sys.stderr)
        return 2
    report(rows, as_json=args.json, quiet=QUIET)
    return exit_code(rows, ok, args.apply)


if __name__ == "__main__":
    sys.exit(main())
