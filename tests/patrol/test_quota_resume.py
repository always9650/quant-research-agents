from __future__ import annotations

from datetime import UTC, datetime, timedelta

from patrol import quota_resume as qr
from patrol._common import run_class
from patrol.tracker import FakeTracker
from tests.patrol.factories import NOW, issue, run

QUOTA = "agent_error.provider_quota_limit"
CFG = qr.Config()


def test_run_class_reads_text_only_when_unclassified():
    assert run_class(run(reason=QUOTA)) == "quota"
    assert run_class(run(reason="agent_error.unknown", error="You're out of extra usage")) == "quota"
    assert run_class(run(reason="agent_error.idle_watchdog", error="usage limit")) is None
    assert run_class(run(error="Failed to authenticate: usage limit reached")) == "quota"
    assert run_class(run(error="API Error: 429")) == "rate"


def test_reset_time_is_read_from_the_error_text():
    started = datetime(2026, 1, 5, 6, 0, tzinfo=UTC)  # 14:00 in Taipei
    r = run(error="limit reached · resets 3:40pm (Asia/Taipei)", started=started)
    assert qr.reset_time(r) == datetime(2026, 1, 5, 7, 40, tzinfo=UTC)


def test_reset_time_rolls_to_next_day_and_handles_dates():
    started = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)  # 17:00 in Taipei, after 3pm
    assert qr.reset_time(run(error="resets 3pm (Asia/Taipei)", started=started)).day == 6
    weekly = run(error="resets Jan 9, 4pm (UTC)", started=started)
    assert qr.reset_time(weekly) == datetime(2026, 1, 9, 16, 0, tzinfo=UTC)
    assert qr.reset_time(run(error="resets 3pm (Not/AZone)", started=started)) is None


def test_decide_cools_until_reset_then_resumes():
    started = NOW - timedelta(minutes=30)
    reset_in_future = run(reason=QUOTA, error="resets 11:30pm (Asia/Taipei)", started=started, seconds=900)
    assert qr.decide(issue(1), [reset_in_future], NOW, CFG)[0] == qr.COOLING
    later = NOW + timedelta(hours=2)
    assert qr.decide(issue(1), [reset_in_future], later, CFG)[0] == qr.RESUME


def test_decide_without_reset_time_waits_guard():
    r = run(reason=QUOTA, started=NOW - timedelta(minutes=20), seconds=60)
    assert qr.decide(issue(1), [r], NOW, CFG)[0] == qr.COOLING
    assert qr.decide(issue(1), [r], NOW + timedelta(minutes=40), CFG)[0] == qr.RESUME


def test_decide_leaves_active_reassigned_and_other_failures():
    failed = run(reason=QUOTA, started=NOW - timedelta(hours=2))
    assert qr.decide(issue(1), [run("running"), failed], NOW, CFG)[0] == "leave"
    assert qr.decide(issue(1, agent="agent-b"), [failed], NOW, CFG)[0] == "leave"
    assert qr.decide(issue(1), [run(reason="agent_error.idle_watchdog")], NOW, CFG)[0] == "leave"
    assert qr.decide(issue(1), [], NOW, CFG)[0] == "leave"


def test_gives_up_after_consecutive_fast_refusals():
    refusals = [run(reason=QUOTA, started=NOW - timedelta(hours=h), seconds=5) for h in (1, 2, 3)]
    assert qr.decide(issue(1), refusals, NOW, CFG)[0] == qr.GAVE_UP
    mixed = [refusals[0], run(reason=QUOTA, started=NOW - timedelta(hours=2), seconds=3000), refusals[2]]
    assert qr.decide(issue(1), mixed, NOW, CFG)[0] == qr.RESUME


def _fleet() -> FakeTracker:
    old = NOW - timedelta(hours=3)
    issues = [
        issue(1, priority="low"),
        issue(2, priority="high"),
        issue(3, priority="medium"),
        issue(4, is_agent=False),
        issue(5, status="done"),
    ]
    runs = {i.id: [run(reason=QUOTA, started=old)] for i in issues}
    return FakeTracker(issues, runs)


def test_pass_restarts_highest_priority_first_within_cap():
    fake = _fleet()
    rows, ok = qr.run_pass(fake, now=NOW, cfg=CFG, schedule=qr.Schedule(), limit=2, apply=True)
    assert ok
    assert [a for a in fake.actions if a[0] == "rerun"] == [("rerun", "id-2"), ("rerun", "id-3")]
    assert {r.identifier: r.verdict for r in rows}["T-1"] == qr.DEFERRED
    assert "T-4" not in {r.identifier for r in rows}


def test_dry_run_touches_nothing_and_exits_1(capsys):
    fake = _fleet()
    assert qr.main([], tracker=fake, now=NOW) == 1
    assert fake.actions == []
    assert "resume" in capsys.readouterr().out


def test_rerun_failure_is_reported():
    fake = FakeTracker(
        [issue(1)],
        {"id-1": [run(reason=QUOTA, started=NOW - timedelta(hours=3))]},
        fail_on=frozenset({"rerun"}),
    )
    assert qr.main(["--apply"], tracker=fake, now=NOW) == 1


def test_list_failure_exits_2():
    assert qr.main([], tracker=FakeTracker(fail_on=frozenset({"list_issues"})), now=NOW) == 2


def test_scan_lists_only_open_work_statuses():
    calls: list[str | None] = []

    class Recording(FakeTracker):
        def list_issues(self, *, status=None, metadata=None):
            calls.append(status)
            return super().list_issues(status=status, metadata=metadata)

    qr.scan(Recording(), NOW, qr.Config())
    assert calls == list(qr.SCAN_STATUSES)
    assert None not in calls
