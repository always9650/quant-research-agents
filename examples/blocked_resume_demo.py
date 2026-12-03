"""One pass of the dependency patrol against an in-memory tracker.

Run from the repository root: ``python -m examples.blocked_resume_demo``. No platform, no network.

Three blocked items: one whose dependency has closed (woken), one whose dependency is still open
(left waiting), and one with no declaration at all (left for a person, never auto-released).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from patrol._common import report
from patrol._priority import Schedule
from patrol.blocked_resume import run_pass
from patrol.tracker import FakeTracker, Issue, _frozen

NOW = datetime(2026, 1, 5, 14, 0, tzinfo=UTC)


def item(n: int, status: str, meta: dict[str, str] | None = None) -> Issue:
    return Issue(
        id=f"id-{n}",
        identifier=f"T-{n}",
        title=f"item {n}",
        status=status,
        priority="high",
        assignee_id="agent-a",
        assignee_is_agent=True,
        updated_at=NOW - timedelta(hours=2),
        metadata=_frozen(meta),
    )


def main() -> None:
    tracker = FakeTracker(
        [
            item(1, "done"),
            item(2, "in_progress"),
            item(10, "blocked", {"blocked_on": "T-1"}),
            item(11, "blocked", {"blocked_on": "T-1, T-2"}),
            item(12, "blocked"),
        ]
    )
    rows, _ = run_pass(
        tracker, now=NOW, schedule=Schedule(), limit=2, apply=True, escalate_after=timedelta(hours=24)
    )
    report(rows, as_json=False)
    print("\nwrites:")
    for action in tracker.actions:
        print("  ", action)


if __name__ == "__main__":
    main()
