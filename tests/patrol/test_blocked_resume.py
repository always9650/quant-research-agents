from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from patrol import blocked_resume as br
from patrol._escalate import MARKER_KEY
from patrol.tracker import FakeTracker
from tests.patrol.factories import NOW, issue, run

TZ = ZoneInfo("Asia/Taipei")


def blocked(n: int, **meta: str):
    return issue(n, status="blocked", meta=meta, updated_at=NOW - timedelta(hours=1))


def test_parse_refs_all_or_nothing():
    assert br.parse_refs("T-1, T-2 T-1") == ("T-1", "T-2")
    assert br.parse_refs('["T-1","T-3"]') == ("T-1", "T-3")
    assert br.parse_refs("T-1, PR 4") is None
    assert br.parse_refs("") is None


def test_parse_not_before_date_and_naive_time_are_local():
    assert br.parse_not_before("2026-01-06", TZ).utcoffset() == timedelta(hours=8)
    assert br.parse_not_before("2026-01-06T19:00", TZ).hour == 19
    assert br.parse_not_before("next year", TZ) is None


def test_waits_until_every_dependency_is_closed():
    dep_open, dep_done = issue(2, status="in_progress"), issue(3, status="done")
    item = blocked(1, blocked_on="T-2,T-3")
    v = br.decide(item, [], {"T-2": dep_open, "T-3": dep_done}, NOW, TZ)
    assert v.verdict == br.WAITING and "T-2" in v.reason
    closed = {"T-2": issue(2, status="done"), "T-3": dep_done}
    assert br.decide(item, [], closed, NOW, TZ).verdict == br.UNBLOCK


def test_not_before_alone_and_combined():
    future = (NOW + timedelta(hours=1)).isoformat()
    assert br.decide(blocked(1, not_before=future), [], {}, NOW, TZ).verdict == br.WAITING
    past = (NOW - timedelta(minutes=1)).isoformat()
    assert br.decide(blocked(1, not_before=past), [], {}, NOW, TZ).verdict == br.UNBLOCK
    both = blocked(1, not_before=future, blocked_on="T-2")
    assert br.decide(both, [], {"T-2": issue(2, status="done")}, NOW, TZ).verdict == br.WAITING


def test_undeclared_unknown_stale_human_and_active():
    assert br.decide(blocked(1), [], {}, NOW, TZ).verdict == br.UNDECLARED
    assert br.decide(blocked(1, not_before="soon"), [], {}, NOW, TZ).verdict == br.UNDECLARED
    assert br.decide(blocked(1, blocked_on="T-9"), [], {"T-9": None}, NOW, TZ).verdict == br.UNKNOWN
    stale = blocked(1, blocked_on="T-2", blocked_woken="T-2")
    assert br.decide(stale, [], {"T-2": issue(2, status="done")}, NOW, TZ).verdict == br.STALE
    human = issue(1, status="blocked", is_agent=False, meta={"blocked_on": "T-2"})
    assert br.decide(human, [], {}, NOW, TZ).verdict == br.HUMAN
    assert br.decide(blocked(1, blocked_on="T-2"), [run("running")], {}, NOW, TZ).verdict == "leave"


def test_wake_clears_declaration_sets_todo_reruns_and_records():
    fake = FakeTracker([blocked(1, blocked_on="T-2"), issue(2, status="done")])
    rows, ok = br.run_pass(
        fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(0)
    )
    assert ok and rows[0].verdict == br.UNBLOCK
    kinds = [a[0] for a in fake.actions]
    assert kinds == ["meta_delete", "status", "comment", "rerun", "meta_set"]
    woken = fake.issue("T-1")
    assert woken.status == "todo" and "blocked_on" not in woken.metadata
    assert woken.metadata["blocked_woken"] == "T-2"


def test_failed_rerun_restores_the_declaration():
    fake = FakeTracker([blocked(1, blocked_on="T-2"), issue(2, status="done")], fail_on=frozenset({"rerun"}))
    rows, ok = br.run_pass(
        fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(0)
    )
    assert not ok and rows[0].verdict == br.FAILED
    restored = fake.issue("T-1")
    assert restored.status == "blocked" and restored.metadata["blocked_on"] == "T-2"


def test_failed_status_change_restores_the_declaration():
    # the declaration is deleted before the status change; if that change fails it must come back,
    # or the item reads as undeclared next pass and waits a day for a human
    fake = FakeTracker(
        [blocked(1, blocked_on="T-2"), issue(2, status="done")], fail_on=frozenset({"set_status"})
    )
    rows, ok = br.run_pass(
        fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(0)
    )
    assert not ok and rows[0].verdict == br.FAILED
    restored = fake.issue("T-1")
    assert restored.status == "blocked" and restored.metadata["blocked_on"] == "T-2"


def test_restore_reports_when_it_also_fails():
    fake = FakeTracker([blocked(1, blocked_on="T-2")], fail_on=frozenset({"set_status", "set_metadata"}))
    note = br.restore(fake, "id-1", {"blocked_on": "T-2"}, br.TrackerError("first"))
    assert "restore failed" in note and "by hand" in note


def test_wake_cap_follows_priority():
    items = [
        issue(n, status="blocked", priority=p, meta={"blocked_on": "T-9"})
        for n, p in ((1, "low"), (2, "high"), (3, "medium"))
    ]
    fake = FakeTracker([*items, issue(9, status="done")])
    br.run_pass(fake, now=NOW, schedule=br.Schedule(), limit=1, apply=True, escalate_after=timedelta(0))
    assert [a[1] for a in fake.actions if a[0] == "rerun"] == ["id-2"]


def test_undeclared_is_escalated_once_after_threshold(monkeypatch):
    monkeypatch.setenv("PATROL_ASSIGNEE", "owner")
    old = issue(1, status="blocked", updated_at=NOW - timedelta(hours=30))
    young = issue(2, status="blocked", updated_at=NOW - timedelta(hours=1))
    fake = FakeTracker([old, young])
    for _ in range(2):
        rows, _ = br.run_pass(
            fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(hours=24)
        )
    created = [a for a in fake.actions if a[0] == "create"]
    assert len(created) == 1 and "T-1" in created[0][3] and "T-2" not in created[0][3]
    assert fake.list_issues(metadata=(MARKER_KEY, br.ESCALATION_MARKER))
    assert all(a[1] != "id-1" for a in fake.actions if a[0] in ("rerun", "status"))
    assert rows[-1].verdict == "escalated"


def test_main_dry_run_and_list_failure():
    fake = FakeTracker([blocked(1, blocked_on="T-2"), issue(2, status="done")])
    assert br.main(["--escalate-after-hours", "0"], tracker=fake, now=NOW) == 1
    assert fake.actions == []
    assert br.main([], tracker=FakeTracker(fail_on=frozenset({"list_issues"})), now=NOW) == 2


def test_main_apply_needs_an_escalation_recipient(monkeypatch):
    monkeypatch.delenv("PATROL_ASSIGNEE", raising=False)
    fake = FakeTracker([blocked(1, blocked_on="T-2"), issue(2, status="done")])
    assert br.main(["--apply"], tracker=fake, now=NOW) == 2
    assert fake.actions == []


def test_blocked_since_drives_the_clock_and_is_frozen_on_first_sight(monkeypatch):
    monkeypatch.setenv("PATROL_ASSIGNEE", "owner")
    # recently touched, but blocked for 30 hours according to its declaration
    old = issue(
        1,
        status="blocked",
        updated_at=NOW - timedelta(hours=1),
        meta={br.BLOCKED_SINCE: (NOW - timedelta(hours=30)).isoformat()},
    )
    fresh = issue(2, status="blocked", updated_at=NOW - timedelta(hours=2))
    fake = FakeTracker([old, fresh])
    rows, _ = br.run_pass(
        fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(hours=24)
    )
    created = [a for a in fake.actions if a[0] == "create"]
    assert len(created) == 1 and "T-1" in created[0][3] and "T-2" not in created[0][3]
    frozen = fake.get_issue("id-2").metadata[br.BLOCKED_SINCE]
    assert frozen == (NOW - timedelta(hours=2)).isoformat()
    assert br.BLOCKED_SINCE in fake.get_issue("id-1").metadata


def test_stuck_since_falls_back_to_updated_at():
    item = issue(1, status="blocked", updated_at=NOW, meta={br.BLOCKED_SINCE: "not a time"})
    assert br.stuck_since(item) == NOW
    naive = issue(2, status="blocked", meta={br.BLOCKED_SINCE: "2026-01-01T00:00:00"})
    assert br.stuck_since(naive).tzinfo is not None


def test_woken_marker_failure_is_a_warning_not_a_failed_wake(capsys):
    fake = FakeTracker(
        [blocked(1, blocked_on="T-2"), issue(2, status="done")], fail_on=frozenset({"set_metadata"})
    )
    rows, ok = br.run_pass(
        fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(0)
    )
    assert ok and [r.verdict for r in rows] == ["unblock"]
    assert ("rerun", "id-1") in [a[:2] for a in fake.actions]
    assert "recording blocked_woken failed" in capsys.readouterr().err


def test_apply_without_escalation_needs_no_recipient(monkeypatch):
    monkeypatch.delenv("PATROL_ASSIGNEE", raising=False)
    fake = FakeTracker([blocked(1, blocked_on="T-2"), issue(2, status="done")])
    assert br.main(["--apply", "--escalate-after-hours", "0"], tracker=fake, now=NOW) == 0
    assert any(a[0] == "rerun" for a in fake.actions)


def test_wake_clears_blocked_since_so_a_new_block_starts_a_new_clock(monkeypatch):
    monkeypatch.setenv("PATROL_ASSIGNEE", "owner")
    since = (NOW - timedelta(days=5)).isoformat()
    item = issue(1, status="blocked", meta={"blocked_on": "T-2", br.BLOCKED_SINCE: since})
    fake = FakeTracker([item, issue(2, status="done")])
    rows, ok = br.run_pass(
        fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(hours=24)
    )
    assert ok and rows[0].verdict == br.UNBLOCK
    woken = fake.issue("T-1")
    assert woken.status == "todo" and br.BLOCKED_SINCE not in woken.metadata
    # blocked again ten minutes ago, without a declaration: not stuck long enough to escalate
    again = issue(1, status="blocked", updated_at=NOW - timedelta(minutes=10), meta=dict(woken.metadata))
    fake2 = FakeTracker([again])
    br.run_pass(
        fake2, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(hours=24)
    )
    assert not [a for a in fake2.actions if a[0] == "create"]


def test_failed_wake_restores_blocked_since():
    since = (NOW - timedelta(days=5)).isoformat()
    item = issue(1, status="blocked", meta={"blocked_on": "T-2", br.BLOCKED_SINCE: since})
    fake = FakeTracker([item, issue(2, status="done")], fail_on=frozenset({"rerun"}))
    rows, ok = br.run_pass(
        fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(0)
    )
    assert not ok and fake.issue("T-1").metadata[br.BLOCKED_SINCE] == since
