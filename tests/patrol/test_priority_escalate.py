from __future__ import annotations

from patrol._escalate import ITEMS_KEY, MARKER_KEY, Escalator, default_assignee, normalise, serialise
from patrol._priority import Schedule, rank, select
from patrol.tracker import FakeTracker
from tests.patrol.factories import DAY, NOW, issue


def test_rank_orders_and_defaults_unknown_to_medium():
    assert rank("urgent") < rank("high") < rank("medium") < rank("low")
    assert rank(None) == rank("bogus") == rank("medium")


def test_select_caps_by_priority_and_is_stable():
    items = [("a", "low"), ("b", "high"), ("c", "medium"), ("d", "high")]
    chosen = select(items, lambda x: x[1], limit=2, now=NOW, schedule=Schedule())
    assert [x[0] for x in chosen.released] == ["b", "d"]
    assert [x[0] for x, _ in chosen.deferred] == ["c", "a"]


def test_select_negative_limit_means_no_cap():
    items = [("a", "low"), ("b", "high")]
    assert len(select(items, lambda x: x[1], limit=-1, now=NOW, schedule=Schedule()).released) == 2


def test_daytime_hold_defers_non_high_without_taking_a_slot():
    held = Schedule(daytime_hold=True)
    items = [("m", "medium"), ("h", "high")]
    day = select(items, lambda x: x[1], limit=1, now=DAY, schedule=held)
    assert [x[0] for x in day.released] == ["h"]
    assert "daytime" in day.deferred[0][1]
    night = select(items, lambda x: x[1], limit=2, now=NOW, schedule=held)
    assert len(night.released) == 2


def test_escalator_dry_run_opens_nothing():
    fake = FakeTracker()
    result = Escalator(fake, "owner", apply=False).ensure("m1", "t", "b", ["T-1"])
    assert result.issue is None and fake.actions == []


def test_escalator_creates_then_reuses_and_appends_only_new_items():
    fake = FakeTracker()
    esc = Escalator(fake, "owner", apply=True)
    first = esc.ensure("m1", "title", "body", ["T-1"])
    assert first.ok and first.issue is not None
    created = fake.issue(first.issue.id)
    assert created.metadata[MARKER_KEY] == "m1" and created.metadata[ITEMS_KEY] == "T-1"
    again = esc.ensure("m1", "title", "body", ["T-1", "T-2"])
    assert again.issue is not None and again.issue.id == first.issue.id
    comments = [a for a in fake.actions if a[0] == "comment"]
    assert len(comments) == 1 and "T-2" in comments[0][2] and "T-1" not in comments[0][2]
    esc.ensure("m1", "title", "body", ["T-1", "T-2"])
    assert len([a for a in fake.actions if a[0] == "comment"]) == 1


def test_escalator_does_not_reuse_a_closed_item():
    fake = FakeTracker([issue(9, status="done", meta={MARKER_KEY: "m1"})])
    result = Escalator(fake, "owner", apply=True).ensure("m1", "t", "b")
    assert result.issue is not None and result.issue.id != "id-9"


def test_escalator_lookup_failure_still_opens_and_says_so():
    fake = FakeTracker(fail_on=frozenset({"list_issues"}))
    result = Escalator(fake, "owner", apply=True).ensure("m1", "t", "body")
    assert result.issue is not None
    assert "duplicate check failed" in fake.actions[0][3]


def test_escalator_reports_marker_write_failure():
    fake = FakeTracker(fail_on=frozenset({"set_metadata"}))
    result = Escalator(fake, "owner", apply=True).ensure("m1", "t", "b")
    assert not result.ok and "could not record" in result.note


def test_normalise_and_serialise_cap():
    assert normalise(" a,  b ") == "a b"
    long = [f"T-{i:05d}" for i in range(2000)]
    out = serialise(long)
    assert len(out.encode()) <= 6000 and out.endswith("T-01999")


def test_no_recipient_fails_loudly_instead_of_using_a_placeholder(monkeypatch):
    monkeypatch.delenv("PATROL_ASSIGNEE", raising=False)
    assert default_assignee() is None
    monkeypatch.setenv("PATROL_ASSIGNEE", "  ")
    assert default_assignee() is None
    fake = FakeTracker()
    result = Escalator(fake, None, apply=True).ensure("m1", "t", "b")
    assert not result.ok and "PATROL_ASSIGNEE" in result.note
    assert fake.actions == []
