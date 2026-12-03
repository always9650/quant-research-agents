from __future__ import annotations

from datetime import timedelta

import pytest

from patrol import auth_escalate as ae
from patrol import blocked_resume as br
from patrol.tracker import FakeTracker
from tests.patrol.factories import NOW, issue, run

AUTH = "agent_error.provider_auth_or_access"
GUARD = timedelta(minutes=15)


@pytest.fixture(autouse=True)
def _escalation_recipient(monkeypatch):
    monkeypatch.setenv("PATROL_ASSIGNEE", "a-human")


def auth_fail(minutes_ago: float = 60, runtime: str = "rt-1"):
    return run(reason=AUTH, runtime=runtime, started=NOW - timedelta(minutes=minutes_ago), seconds=6)


def ok_run():
    return run("completed", started=NOW - timedelta(minutes=5))


def test_decide_parks_cools_and_resumes():
    assert ae.decide(issue(1), [auth_fail()], {}, NOW, GUARD).verdict == ae.PARK
    assert ae.decide(issue(1), [auth_fail(5)], {}, NOW, GUARD).verdict == ae.COOLING
    recovered = {"rt-1": NOW - timedelta(minutes=10)}
    assert ae.decide(issue(1), [auth_fail()], recovered, NOW, GUARD).verdict == ae.RESUME
    other = {"rt-2": NOW - timedelta(minutes=10)}
    assert ae.decide(issue(1), [auth_fail()], other, NOW, GUARD).verdict == ae.PARK


def test_decide_leaves_declared_blocked_and_non_auth():
    declared = issue(1, status="blocked", meta={"blocked_on": "OPS-1"})
    assert ae.decide(declared, [auth_fail()], {}, NOW, GUARD).verdict == "leave"
    quota = run(reason="agent_error.provider_quota_limit")
    assert ae.decide(issue(1), [quota], {}, NOW, GUARD).verdict == "leave"
    assert ae.decide(issue(1, agent="agent-b"), [auth_fail()], {}, NOW, GUARD).verdict == "leave"
    assert ae.decide(issue(1), [auth_fail(), run("queued")], {}, NOW, GUARD).verdict == "leave"


def test_text_401_counts_when_unclassified():
    r = run(error="API Error: 401 authentication_error", started=NOW - timedelta(hours=1))
    assert ae.decide(issue(1), [r], {}, NOW, GUARD).verdict == ae.PARK


def test_one_escalation_per_runtime_and_victims_parked_behind_it():
    issues = [issue(1), issue(2), issue(3)]
    runs = {"id-1": [auth_fail()], "id-2": [auth_fail()], "id-3": [auth_fail(runtime="rt-2")]}
    fake = FakeTracker(issues, runs)
    rows, ok = ae.run_pass(fake, now=NOW, guard=GUARD, schedule=ae.Schedule(), limit=2, apply=True)
    assert ok
    created = [a for a in fake.actions if a[0] == "create"]
    assert len(created) == 2
    one, two = fake.issue("T-1"), fake.issue("T-2")
    assert one.status == two.status == "blocked"
    assert one.metadata["blocked_on"] == two.metadata["blocked_on"]
    assert one.metadata["blocked_since"] == NOW.isoformat()
    assert not any(a[0] == "comment" and a[1] in ("id-1", "id-2") for a in fake.actions)
    # A second pass leaves the parked items alone and opens nothing new
    ae.run_pass(fake, now=NOW, guard=GUARD, schedule=ae.Schedule(), limit=2, apply=True)
    assert len([a for a in fake.actions if a[0] == "create"]) == 2


def test_closing_the_escalation_lets_blocked_resume_wake_victims_in_batches():
    issues = [issue(n, priority=p) for n, p in ((1, "low"), (2, "high"), (3, "medium"))]
    fake = FakeTracker(issues, {i.id: [auth_fail()] for i in issues})
    ae.run_pass(fake, now=NOW, guard=GUARD, schedule=ae.Schedule(), limit=2, apply=True)
    ops = fake.issue("T-1").metadata["blocked_on"]
    fake.set_status(fake.issue(ops).id, "done")
    br.run_pass(fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(0))
    assert [a[1] for a in fake.actions if a[0] == "rerun"] == ["id-2", "id-3"]
    br.run_pass(fake, now=NOW, schedule=br.Schedule(), limit=2, apply=True, escalate_after=timedelta(0))
    assert [a[1] for a in fake.actions if a[0] == "rerun"][-1] == "id-1"


def test_recovery_on_runtime_resumes_without_escalation():
    fake = FakeTracker([issue(1), issue(2, status="done")], {"id-1": [auth_fail()], "id-2": [ok_run()]})
    rows, ok = ae.run_pass(fake, now=NOW, guard=GUARD, schedule=ae.Schedule(), limit=2, apply=True)
    # The done item is not scanned, so its success is not evidence; nothing resumes from closed items
    assert ok and rows[0].verdict == ae.PARK


def test_recovery_from_an_open_item_success():
    fake = FakeTracker([issue(1), issue(2)], {"id-1": [auth_fail()], "id-2": [ok_run()]})
    ae.run_pass(fake, now=NOW, guard=GUARD, schedule=ae.Schedule(), limit=2, apply=True)
    assert ("rerun", "id-1") in fake.actions
    assert not any(a[0] == "create" for a in fake.actions)


def test_main_exit_codes():
    fake = FakeTracker([issue(1)], {"id-1": [auth_fail()]})
    assert ae.main([], tracker=fake, now=NOW) == 1 and fake.actions == []
    assert ae.main([], tracker=FakeTracker(fail_on=frozenset({"list_issues"})), now=NOW) == 2
    assert ae.main([], tracker=FakeTracker(), now=NOW) == 0


def test_apply_refuses_to_start_without_a_recipient(monkeypatch, capsys):
    monkeypatch.delenv("PATROL_ASSIGNEE")
    fake = FakeTracker([issue(1)])
    assert ae.main(["--apply"], tracker=fake, now=NOW) == 2
    assert fake.actions == [] and "PATROL_ASSIGNEE" in capsys.readouterr().err


def test_bare_401_in_other_text_is_not_an_auth_failure():
    line = run(error="ValueError at line 401 of parser.py", started=NOW - timedelta(hours=1))
    assert ae.decide(issue(1), [line], {}, NOW, GUARD).verdict != ae.PARK
    http = run(error="HTTP 401 Unauthorized", started=NOW - timedelta(hours=1))
    assert ae.decide(issue(1), [http], {}, NOW, GUARD).verdict == ae.PARK
