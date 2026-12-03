"""Wake a blocked work item once everything it declared it was waiting for is closed.

Background: the platform has no cross-item subscription. A staged sub-item closing wakes its parent,
but two sibling items waiting on each other had no path back: their dependency merged and nothing
woke them, for five days. Waiting is therefore *declared* in metadata and checked by this script:

* ``blocked_on``: identifiers of the items being waited on, comma or space separated (or a JSON list).
  If any part is unreadable the whole declaration is rejected: honouring only the readable part
  would wake the item while the rest are still open.
* ``not_before``: ``YYYY-MM-DD`` (midnight, local time) or an ISO timestamp (naive = local time).
  An unreadable value never wakes the item; starting early would defeat the reservation.

Decision for each ``blocked`` item::

    any run active                                -> leave
    assignee is not an agent                      -> human (a person cannot be rerun)
    nothing declared, or the declaration is bad   -> undeclared
    not_before in the future                      -> waiting
    a dependency cannot be found                  -> unknown
    a dependency is still open                    -> waiting
    the same closed dependencies already woke it  -> stale (the agent re-blocked on them)
    otherwise                                     -> unblock (subject to the per-pass cap)

Undeclared and stale items are **not** released automatically. A blocked item without a declaration
is waiting for a person or for a local job, and a rerun fixes neither: in one incident the real
cause was an expired credential, and automatic release would only have burned a doomed run every
15 minutes. After ``--escalate-after-hours`` they are escalated to a human as one work item.

How long an item has been stuck is read from ``blocked_since`` (an ISO timestamp). Whoever blocks
an item may write it (the credential patrol does when it parks items). When it is missing, the
item's ``updated_at`` is used for that pass and, with ``--apply``, written back as
``blocked_since``, so a later comment or field edit does not restart the clock. Waking an item
clears ``blocked_since`` together with the declaration; whoever unblocks an item by hand should
delete it too, because the patrol cannot see state changes made outside the tracker.

Unblock steps (after re-reading the item): clear the declaration, set ``todo`` without starting,
comment, rerun only if no run started, then record which dependencies woke it. Clearing the
declaration before starting the run means a new declaration written by the woken agent is never
erased by this script. If the rerun fails and no run exists, the item is put back as it was.

Usage::

    python -m patrol.blocked_resume              # dry run
    python -m patrol.blocked_resume --apply

Exit codes: 0 nothing to do or all succeeded; 1 dry run found work, an action failed, or something
is escalated; 2 the blocked list could not be read.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from patrol._common import Row, add_common_args, report, schedule_from_args, tracker_from_args
from patrol._escalate import MISSING_ASSIGNEE, Escalator, default_assignee
from patrol._priority import Schedule, select
from patrol.tracker import Issue, Run, Tracker, TrackerError

BLOCKED_ON, NOT_BEFORE, WOKEN = "blocked_on", "not_before", "blocked_woken"
BLOCKED_SINCE = "blocked_since"
UNBLOCK, WAITING, UNDECLARED, STALE, UNKNOWN = "unblock", "waiting", "undeclared", "stale", "unknown"
HUMAN, DEFERRED, FAILED = "human", "deferred", "failed"
QUIET = frozenset({"leave", WAITING})
ESCALATION_MARKER = "blocked-undeclared"
_REF = re.compile(r"^(?:[A-Z][A-Z0-9]*-\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")


def parse_refs(raw: str) -> tuple[str, ...] | None:
    """Identifiers in a ``blocked_on`` value, in order; None if empty or any part is unreadable."""
    text = raw.strip()
    try:
        parts = json.loads(text) if text.startswith("[") else re.split(r"[,\s]+", text)
    except ValueError:
        return None
    refs = [str(p).strip() for p in parts if str(p).strip()]
    if not refs or not all(_REF.match(r) for r in refs):
        return None
    return tuple(dict.fromkeys(refs))


def parse_not_before(raw: str, tz: ZoneInfo) -> datetime | None:
    text = raw.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return datetime.combine(datetime.fromisoformat(text).date(), time(0), tz)
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=tz)


@dataclass(frozen=True)
class Verdict:
    verdict: str
    reason: str
    refs: tuple[str, ...] = ()


def decide(
    issue: Issue, runs: Sequence[Run], deps: Mapping[str, Issue | None], now: datetime, tz: ZoneInfo
) -> Verdict:
    if any(r.is_active for r in runs):
        return Verdict("leave", "a run is active")
    if not issue.assignee_is_agent:
        return Verdict(HUMAN, "assignee is not an agent")
    raw_refs, raw_nb = issue.metadata.get(BLOCKED_ON, ""), issue.metadata.get(NOT_BEFORE, "")
    refs = parse_refs(raw_refs) if raw_refs else ()
    not_before = parse_not_before(raw_nb, tz) if raw_nb else None
    if refs is None or (raw_nb and not_before is None) or (not refs and not raw_nb):
        return Verdict(UNDECLARED, "no readable blocked_on / not_before")
    if not_before is not None and now < not_before:
        return Verdict(WAITING, f"not before {not_before.isoformat(timespec='minutes')}", refs)
    missing = [r for r in refs if deps.get(r) is None]
    if missing:
        return Verdict(UNKNOWN, f"cannot find {', '.join(missing)}", refs)
    still_open = [r for r in refs if not deps[r].is_closed]  # type: ignore[union-attr]
    if still_open:
        return Verdict(WAITING, f"waiting on {', '.join(still_open)}", refs)
    if refs and issue.metadata.get(WOKEN) == ",".join(refs):
        return Verdict(STALE, "re-blocked on dependencies that already woke it", refs)
    return Verdict(UNBLOCK, f"{', '.join(refs) or 'reservation'} satisfied", refs)


def _deps(tracker: Tracker, issue: Issue, cache: dict[str, Issue | None]) -> dict[str, Issue | None]:
    refs = parse_refs(issue.metadata.get(BLOCKED_ON, "")) or ()
    for ref in refs:
        if ref not in cache:
            try:
                cache[ref] = tracker.get_issue(ref)
            except TrackerError:
                cache[ref] = None
    return {r: cache[r] for r in refs}


def scan(tracker: Tracker, now: datetime, tz: ZoneInfo) -> list[tuple[Issue, Verdict]]:
    cache: dict[str, Issue | None] = {}
    out = []
    for issue in tracker.list_issues(status="blocked"):
        try:
            runs = tracker.list_runs(issue.id)
            out.append((issue, decide(issue, runs, _deps(tracker, issue, cache), now, tz)))
        except TrackerError as exc:
            out.append((issue, Verdict(FAILED, f"could not read runs: {exc}")))
    return out


def restore(tracker: Tracker, issue_id: str, declared: Mapping[str, str], exc: TrackerError) -> str:
    """Put a half-woken item back to blocked with its declaration. Best effort: report what failed."""
    try:
        if any(r.is_active for r in tracker.list_runs(issue_id)):
            return f"partly failed but a run is active, left as is: {exc}"
        # declaration first: it is what lets the next pass find the item again
        for key, value in declared.items():
            tracker.set_metadata(issue_id, key, value)
        tracker.set_status(issue_id, "blocked")
    except TrackerError as again:
        return f"wake failed ({exc}) and restore failed ({again}); check this item by hand"
    return f"wake failed, restored: {exc}"


def wake(tracker: Tracker, issue: Issue, v: Verdict) -> str | None:
    """Unblock one item. Returns None on success or a reason on failure / skip."""
    fresh = tracker.get_issue(issue.id)
    if fresh.status != "blocked" or any(
        fresh.metadata.get(k) != issue.metadata.get(k) for k in (BLOCKED_ON, NOT_BEFORE)
    ):
        return "changed since the scan; next pass will look again"
    # blocked_since goes with the declaration: a later, unrelated block must start a new clock
    declared = {k: issue.metadata[k] for k in (BLOCKED_ON, NOT_BEFORE, BLOCKED_SINCE) if k in issue.metadata}
    try:
        for key in declared:
            tracker.delete_metadata(issue.id, key)
        tracker.set_status(issue.id, "todo")
        tracker.add_comment(
            issue.id,
            f"[wake] patrol: {v.reason}. Cleared {', '.join(declared)} and set "
            "todo. Check the premise still holds before continuing; if still "
            "blocked, declare again and set blocked.",
        )
        if not any(r.is_active for r in tracker.list_runs(issue.id)):
            tracker.rerun(issue.id)
    except TrackerError as exc:
        # Any step can fail. Without the declaration the item would read as "undeclared" next pass and
        # wait a day for a human, so put it back exactly as it was unless a run actually started.
        return restore(tracker, issue.id, declared, exc)
    if v.refs:
        try:
            tracker.set_metadata(issue.id, WOKEN, ",".join(v.refs))
        except TrackerError as exc:
            # The item is awake and its run started; losing this marker only weakens the "stale"
            # check, so it is a warning, not a failed wake.
            print(
                f"blocked_resume: {issue.identifier} woke, but recording {WOKEN} failed: {exc}",
                file=sys.stderr,
            )
    return None


def stuck_since(issue: Issue) -> datetime | None:
    """``blocked_since`` metadata if readable, else ``updated_at`` (see the module docstring)."""
    raw = issue.metadata.get(BLOCKED_SINCE, "")
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None
    except ValueError:
        stamp = None
    if stamp is not None and stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp or issue.updated_at


def freeze_clock(tracker: Tracker, scanned: Sequence[tuple[Issue, Verdict]]) -> None:
    """Write ``blocked_since`` on stuck items that lack it. Best effort: a failure only means the
    clock may restart once more."""
    for issue, v in scanned:
        if v.verdict in (UNDECLARED, STALE) and BLOCKED_SINCE not in issue.metadata and issue.updated_at:
            try:
                tracker.set_metadata(issue.id, BLOCKED_SINCE, issue.updated_at.isoformat())
            except TrackerError as exc:
                print(
                    f"blocked_resume: could not record {BLOCKED_SINCE} on {issue.identifier}: {exc}",
                    file=sys.stderr,
                )


def escalate(
    tracker: Tracker,
    rows: Sequence[Row],
    stuck_since: Mapping[str, datetime | None],
    now: datetime,
    after: timedelta,
    apply: bool,
) -> Row | None:
    if after <= timedelta(0):
        return None
    overdue = [
        r
        for r in rows
        if r.verdict in (UNDECLARED, STALE) and (stuck_since.get(r.issue_id) or now) <= now - after
    ]
    if not overdue:
        return None
    lines = "\n".join(f"- {r.identifier}: {r.verdict} ({r.reason})" for r in overdue)
    body = (
        f"These items have been blocked for more than {after} with nothing a script can wait on. "
        f"They are waiting on a person or on a local job; read their last comment.\n\n{lines}"
    )
    result = Escalator(tracker, default_assignee(), apply).ensure(
        ESCALATION_MARKER,
        "[Ops] Blocked items with no declared dependency",
        body,
        [r.identifier for r in overdue],
    )
    return Row("-", "escalation", "escalated" if result.ok else FAILED, result.note)


def run_pass(
    tracker: Tracker, *, now: datetime, schedule: Schedule, limit: int, apply: bool, escalate_after: timedelta
) -> tuple[list[Row], bool]:
    scanned = scan(tracker, now, schedule.tz)
    chosen = select(
        [s for s in scanned if s[1].verdict == UNBLOCK],
        lambda s: s[0].priority,
        limit=limit,
        now=now,
        schedule=schedule,
    )
    deferred = {id(s): why for s, why in chosen.deferred}
    rows, ok = [], True
    for entry in scanned:
        issue, v = entry
        verdict, reason = v.verdict, v.reason
        if id(entry) in deferred:
            verdict, reason = DEFERRED, f"{reason}; {deferred[id(entry)]}"
        elif verdict == UNBLOCK and apply:
            try:
                error = wake(tracker, issue, v)
            except TrackerError as exc:
                error = str(exc)
            if error:
                verdict, reason, ok = FAILED, error, False
        rows.append(Row(issue.id, issue.identifier, verdict, reason, issue.priority))
    if apply and escalate_after > timedelta(0):
        freeze_clock(tracker, scanned)
    extra = escalate(tracker, rows, {i.id: stuck_since(i) for i, _ in scanned}, now, escalate_after, apply)
    if extra is not None:
        rows.append(extra)
        ok = ok and extra.verdict != FAILED
    return rows, ok


def exit_code(rows: Sequence[Row], ok: bool, apply: bool) -> int:
    verdicts = {r.verdict for r in rows}
    if not ok or verdicts & {FAILED, "escalated"}:
        return 1
    return 1 if (not apply and UNBLOCK in verdicts) else 0


def main(
    argv: Sequence[str] | None = None, *, tracker: Tracker | None = None, now: datetime | None = None
) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m patrol.blocked_resume", description=__doc__.split("\n")[0]
    )
    add_common_args(parser)
    parser.add_argument("--max-wake", type=int, default=2, help="wakes per pass; -1 for no cap")
    parser.add_argument("--escalate-after-hours", type=float, default=24, help="0 disables escalation")
    args = parser.parse_args(argv)
    if args.apply and args.escalate_after_hours > 0 and default_assignee() is None:
        print(
            f"blocked_resume: {MISSING_ASSIGNEE}; refusing to act without someone to escalate to",
            file=sys.stderr,
        )
        return 2
    tracker = tracker or tracker_from_args(args)
    try:
        rows, ok = run_pass(
            tracker,
            now=now or datetime.now(UTC),
            schedule=schedule_from_args(args),
            limit=args.max_wake,
            apply=args.apply,
            escalate_after=timedelta(hours=args.escalate_after_hours),
        )
    except TrackerError as exc:
        print(f"blocked_resume: cannot list blocked items: {exc}", file=sys.stderr)
        return 2
    report(rows, as_json=args.json, quiet=QUIET)
    return exit_code(rows, ok, args.apply)


if __name__ == "__main__":
    sys.exit(main())
