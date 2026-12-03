"""Test data builders for the patrol tests (no fixtures, so they import like any module)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from patrol.tracker import Issue, Run, _frozen

# 2026-01-05 is a Monday; 14:00 UTC is 22:00 in Asia/Taipei (night window)
NOW = datetime(2026, 1, 5, 14, 0, tzinfo=UTC)
# 03:00 UTC is 11:00 in Asia/Taipei (daytime)
DAY = datetime(2026, 1, 5, 3, 0, tzinfo=UTC)


def issue(
    n: int,
    *,
    status: str = "todo",
    priority: str | None = "medium",
    agent: str = "agent-a",
    is_agent: bool = True,
    meta: dict[str, str] | None = None,
    updated_at: datetime | None = None,
) -> Issue:
    return Issue(
        id=f"id-{n}",
        identifier=f"T-{n}",
        title=f"item {n}",
        status=status,
        priority=priority,
        assignee_id=agent,
        assignee_is_agent=is_agent,
        updated_at=updated_at,
        metadata=_frozen(meta),
    )


def run(
    status: str = "failed",
    *,
    agent: str = "agent-a",
    runtime: str = "rt-1",
    reason: str = "",
    error: str = "",
    started: datetime | None = None,
    seconds: float = 600,
) -> Run:
    started = started or NOW - timedelta(hours=1)
    return Run(
        id=f"run-{started.isoformat()}-{status}",
        agent_id=agent,
        runtime_id=runtime,
        status=status,
        failure_reason=reason,
        error=error,
        started_at=started,
        completed_at=started + timedelta(seconds=seconds),
    )
