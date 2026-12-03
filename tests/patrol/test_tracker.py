from __future__ import annotations

import json

import pytest

from patrol.tracker import CliTracker, FakeTracker, TrackerError, issue_from_json, run_from_json
from tests.patrol.factories import issue


def recording_runner(responses: dict[str, str] | None = None, rc: int = 0):
    calls: list[list[str]] = []

    def runner(args):
        calls.append(list(args))
        key = " ".join(args[1:3])
        return rc, (responses or {}).get(key, "{}"), "boom" if rc else ""

    return runner, calls


# Shape of ``issue list --output json`` as the platform CLI prints it (fields trimmed to the ones the
# adapter reads, plus a few it must ignore). The CLI caps --limit at 100 and pages with --offset.
def cli_page(ids: range, *, has_more: bool, offset: int) -> str:
    rows = [
        {
            "id": f"uuid-{n}",
            "identifier": f"T-{n}",
            "number": n,
            "title": f"item {n}",
            "status": "blocked",
            "priority": "high",
            "assignee_type": "agent",
            "assignee_id": "agent-a",
            "updated_at": "2026-01-05T13:00:00.123456Z",
            "metadata": {"blocked_on": "T-0"},
            "labels": [],
            "properties": {},
            "stage": None,
        }
        for n in ids
    ]
    return json.dumps({"issues": rows, "has_more": has_more, "limit": 100, "offset": offset, "total": 150})


def test_cli_list_pages_through_has_more_with_limit_at_most_100():
    calls: list[list[str]] = []

    def runner(args):
        calls.append(list(args))
        offset = int(args[args.index("--offset") + 1])
        if offset == 0:
            return 0, cli_page(range(1, 101), has_more=True, offset=0), ""
        return 0, cli_page(range(101, 151), has_more=False, offset=offset), ""

    found = CliTracker(cli="tracker", runner=runner).list_issues(status="blocked", metadata=("k", "v"))
    assert len(found) == 150 and found[-1].identifier == "T-150"
    assert [c[c.index("--offset") + 1] for c in calls] == ["0", "100"]
    assert all(int(c[c.index("--limit") + 1]) <= 100 for c in calls)
    assert calls[0] == [
        "tracker",
        "issue",
        "list",
        "--limit",
        "100",
        "--offset",
        "0",
        "--status",
        "blocked",
        "--metadata",
        "k=v",
        "--output",
        "json",
    ]
    first = found[0]
    assert first.assignee_is_agent and first.metadata["blocked_on"] == "T-0"
    assert first.updated_at is not None and first.updated_at.tzinfo is not None


def test_cli_list_stops_on_empty_page_even_if_has_more():
    runner, calls = recording_runner({"issue list": json.dumps({"issues": [], "has_more": True})})
    assert CliTracker(cli="tracker", runner=runner).list_issues() == []
    assert len(calls) == 1


def test_cli_status_change_never_starts_a_run():
    runner, calls = recording_runner()
    CliTracker(cli="tracker", runner=runner).set_status("u1", "todo")
    assert calls[0][-1] == "--no-start"


def test_cli_error_raises_tracker_error():
    runner, _ = recording_runner(rc=1)
    with pytest.raises(TrackerError, match="exit 1"):
        CliTracker(cli="tracker", runner=runner).rerun("u1")


def test_cli_non_json_raises():
    runner, _ = recording_runner({"issue runs": "not json"})
    with pytest.raises(TrackerError, match="non-JSON"):
        CliTracker(cli="tracker", runner=runner).list_runs("u1")


def test_cli_reads_env_default(monkeypatch):
    monkeypatch.setenv("TRACKER_CLI", "other-cli")
    assert CliTracker().cli == "other-cli"


def test_cli_without_a_name_refuses(monkeypatch):
    # No silent default: on a machine with the platform CLI installed, a bare dry run would
    # otherwise read the real tracker.
    monkeypatch.delenv("TRACKER_CLI", raising=False)
    with pytest.raises(TrackerError, match="--cli or set TRACKER_CLI"):
        CliTracker()


def test_patrol_without_a_cli_exits_before_any_call(monkeypatch, capsys):
    from patrol import blocked_resume

    monkeypatch.delenv("TRACKER_CLI", raising=False)
    monkeypatch.setattr("sys.argv", ["/home/someone/checkout/patrol/blocked_resume.py"])
    with pytest.raises(SystemExit) as exc:
        blocked_resume.main([])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "--cli or set TRACKER_CLI" in err
    # the prefix is the script's name, not the absolute path python -m puts in sys.argv[0]
    assert err.startswith("blocked_resume.py: ") and "/home/someone" not in err


def test_json_parsers_tolerate_missing_fields():
    assert issue_from_json({"id": "x"}).identifier == "x"
    parsed = run_from_json({"status": "failed", "started_at": "2026-01-01T00:00:00Z"})
    assert parsed.started_at is not None and parsed.started_at.tzinfo is not None


def test_fake_replaces_rather_than_mutates():
    original = issue(1)
    fake = FakeTracker([original])
    fake.set_metadata("id-1", "k", "v")
    assert "k" not in original.metadata
    assert fake.issue("T-1").metadata["k"] == "v"
    with pytest.raises(TypeError):
        fake.issue("T-1").metadata["k"] = "x"  # type: ignore[index]


def test_fake_failure_injection():
    fake = FakeTracker([issue(1)], fail_on=frozenset({"rerun"}))
    with pytest.raises(TrackerError):
        fake.rerun("id-1")


def test_cli_create_issue_assigns_by_id_not_by_name():
    runner, calls = recording_runner({"issue create": '{"id": "new-1", "status": "todo"}'})
    created = CliTracker(cli="tracker", runner=runner).create_issue(
        title="t", body="b", assignee="0000-uuid", priority="high"
    )
    assert created.id == "new-1"
    argv = calls[-1]
    assert "--assignee-id" in argv and argv[argv.index("--assignee-id") + 1] == "0000-uuid"
    assert "--assignee" not in argv
