"""The thin interface between the patrol scripts and the work-tracking platform.

The organisation ran on a third-party platform (Multica) that exposes issues, agent runs and
per-issue metadata through a CLI. Every patrol script talks to it only through :class:`Tracker`,
so that

* the decision logic never sees CLI flags or JSON shapes, and
* tests run against :class:`FakeTracker` with no network, no platform and no subprocess.

:class:`CliTracker` is the production adapter. The executable must be named (``--cli`` or the
``TRACKER_CLI`` environment variable), so that a different CLI with the same verbs can be dropped in
and so that a dry run on a machine with the platform CLI installed never reads the real tracker by
accident. There is no silent default.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
from typing import Protocol

DEFAULT_CLI = "multica"  # the conventional name; only cron_guard and the allow-list fall back to it
CLI_ENV = "TRACKER_CLI"
CLOSED_STATUSES = frozenset({"done", "cancelled"})
ACTIVE_RUN_STATUSES = frozenset({"queued", "dispatched", "running", "waiting_local_directory"})
# The platform CLI rejects pages larger than 100 and reports ``has_more``; the patrol must read every
# page, or work items past the first page are silently skipped and de-duplication lookups miss.
PAGE_SIZE = 100

Runner = Callable[[Sequence[str]], tuple[int, str, str]]


class TrackerError(RuntimeError):
    """A tracker call failed. Callers decide whether that invalidates the whole patrol pass."""


def _frozen(mapping: Mapping[str, str] | None) -> Mapping[str, str]:
    return MappingProxyType(dict(mapping or {}))


@dataclass(frozen=True)
class Issue:
    id: str
    identifier: str
    title: str
    status: str
    priority: str | None = None
    assignee_id: str | None = None
    assignee_is_agent: bool = False
    updated_at: datetime | None = None
    metadata: Mapping[str, str] = field(default_factory=lambda: _frozen(None))

    @property
    def is_closed(self) -> bool:
        return self.status in CLOSED_STATUSES


@dataclass(frozen=True)
class Run:
    id: str
    agent_id: str | None
    runtime_id: str | None
    status: str
    failure_reason: str = ""
    error: str = ""
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_RUN_STATUSES


class Tracker(Protocol):
    """The minimum the patrol needs. Runs are always returned newest first."""

    def list_issues(
        self, *, status: str | None = None, metadata: tuple[str, str] | None = None
    ) -> list[Issue]: ...
    def get_issue(self, ref: str) -> Issue: ...
    def list_runs(self, issue_id: str) -> list[Run]: ...
    def set_status(self, issue_id: str, status: str) -> None: ...
    def set_metadata(self, issue_id: str, key: str, value: str) -> None: ...
    def delete_metadata(self, issue_id: str, key: str) -> None: ...
    def add_comment(self, issue_id: str, body: str) -> None: ...
    def create_issue(self, *, title: str, body: str, assignee: str, priority: str) -> Issue: ...
    def rerun(self, issue_id: str) -> None: ...


# ── production adapter ───────────────────────────────────────────────────────
def _subprocess_runner(args: Sequence[str]) -> tuple[int, str, str]:
    try:
        done = subprocess.run(list(args), capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 255, "", f"{type(exc).__name__}: {exc}"
    return done.returncode, done.stdout, done.stderr


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def issue_from_json(data: Mapping[str, object]) -> Issue:
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    return Issue(
        id=str(data["id"]),
        identifier=str(data.get("identifier") or data["id"]),
        title=str(data.get("title") or ""),
        status=str(data.get("status") or ""),
        priority=data.get("priority") if isinstance(data.get("priority"), str) else None,
        assignee_id=data.get("assignee_id") if isinstance(data.get("assignee_id"), str) else None,
        assignee_is_agent=data.get("assignee_type") == "agent",
        updated_at=parse_time(data.get("updated_at")),
        metadata=_frozen({str(k): str(v) for k, v in meta.items()}),  # type: ignore[union-attr]
    )


def run_from_json(data: Mapping[str, object]) -> Run:
    return Run(
        id=str(data.get("id") or ""),
        agent_id=data.get("agent_id") if isinstance(data.get("agent_id"), str) else None,
        runtime_id=data.get("runtime_id") if isinstance(data.get("runtime_id"), str) else None,
        status=str(data.get("status") or ""),
        failure_reason=str(data.get("failure_reason") or ""),
        error=str(data.get("error") or ""),
        started_at=parse_time(data.get("started_at")),
        completed_at=parse_time(data.get("completed_at")),
    )


@dataclass(frozen=True)
class CliTracker:
    """Adapter over the platform CLI. ``runner`` is injectable so tests can check the argv."""

    cli: str = field(default_factory=lambda: os.environ.get(CLI_ENV, ""))
    runner: Runner = _subprocess_runner

    def __post_init__(self) -> None:
        if not self.cli:
            raise TrackerError(f"no tracker CLI named: pass --cli or set {CLI_ENV}")

    def _call(self, *args: str) -> str:
        rc, out, err = self.runner([self.cli, *args])
        if rc != 0:
            raise TrackerError(f"{self.cli} {' '.join(args[:2])} exit {rc}: {(err or out).strip()[:300]}")
        return out

    def _json(self, *args: str) -> object:
        out = self._call(*args, "--output", "json")
        try:
            return json.loads(out)
        except ValueError as exc:
            raise TrackerError(f"{self.cli} {' '.join(args[:2])} returned non-JSON") from exc

    def list_issues(
        self, *, status: str | None = None, metadata: tuple[str, str] | None = None
    ) -> list[Issue]:
        filters: list[str] = []
        if status:
            filters += ["--status", status]
        if metadata:
            filters += ["--metadata", f"{metadata[0]}={metadata[1]}"]
        found: list[Issue] = []
        offset = 0
        while True:
            data = self._json("issue", "list", "--limit", str(PAGE_SIZE), "--offset", str(offset), *filters)
            rows = data.get("issues", []) if isinstance(data, dict) else data
            page = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
            found += [issue_from_json(r) for r in page]
            if not page or not (isinstance(data, dict) and data.get("has_more")):
                return found
            # advance by what this page returned, as the CLI documents for --offset
            offset += len(page)

    def get_issue(self, ref: str) -> Issue:
        data = self._json("issue", "get", ref)
        if not isinstance(data, dict):
            raise TrackerError(f"issue get {ref}: unexpected payload")
        return issue_from_json(data)

    def list_runs(self, issue_id: str) -> list[Run]:
        # Not paged, unlike list_issues: the platform's ``issue runs`` has no --limit or --offset and
        # returns every run of the issue
        data = self._json("issue", "runs", issue_id)
        rows = data.get("runs", []) if isinstance(data, dict) else data
        return [run_from_json(row) for row in rows if isinstance(row, dict)]

    def set_status(self, issue_id: str, status: str) -> None:
        # --no-start: changing state must never start a run by itself; the patrol decides that
        self._call("issue", "status", issue_id, status, "--no-start")

    def set_metadata(self, issue_id: str, key: str, value: str) -> None:
        self._call("issue", "metadata", "set", issue_id, "--key", key, "--value", value, "--type", "string")

    def delete_metadata(self, issue_id: str, key: str) -> None:
        self._call("issue", "metadata", "delete", issue_id, "--key", key)

    def add_comment(self, issue_id: str, body: str) -> None:
        self._call("issue", "comment", "add", issue_id, "--content", body)

    def create_issue(self, *, title: str, body: str, assignee: str, priority: str) -> Issue:
        data = self._json(
            "issue",
            "create",
            "--title",
            title,
            "--description",
            body,
            "--priority",
            priority,
            # By id: names are matched loosely, and names that are prefixes of each other collide.
            "--assignee-id",
            assignee,
        )
        if not isinstance(data, dict) or not data.get("id"):
            raise TrackerError("issue create returned no id")
        return issue_from_json(data)

    def rerun(self, issue_id: str) -> None:
        """Re-enqueue the item's *current* assignment as a fresh run.

        Depends on the ``issue rerun`` verb, which the platform CLI marks deprecated in favour of
        ``rerun-task <run-id>``. The two differ: ``rerun-task`` repeats a specific past run (and its
        agent, even after a reassignment), while the patrol wants whoever is assigned now. Keep the
        verb in this one place so it can be swapped when the platform removes it.
        """
        self._call("issue", "rerun", issue_id)


# ── in-memory fake for tests ─────────────────────────────────────────────────
class FakeTracker:
    """In-memory tracker. Holds state (it is a fake platform) but never mutates an Issue in place.

    ``actions`` records every write as a tuple so tests can assert on exactly what the patrol did.
    ``fail_on`` names methods that should raise :class:`TrackerError`, to exercise error paths.
    """

    def __init__(
        self,
        issues: Sequence[Issue] = (),
        runs: Mapping[str, Sequence[Run]] | None = None,
        fail_on: frozenset[str] = frozenset(),
    ) -> None:
        self._issues: dict[str, Issue] = {i.id: i for i in issues}
        self._runs: dict[str, list[Run]] = {k: list(v) for k, v in (runs or {}).items()}
        self._fail_on = fail_on
        self._next = 1
        self.actions: list[tuple[str, ...]] = []

    def _check(self, name: str) -> None:
        if name in self._fail_on:
            raise TrackerError(f"fake failure: {name}")

    def _resolve(self, ref: str) -> Issue:
        for issue in self._issues.values():
            if ref in (issue.id, issue.identifier):
                return issue
        raise TrackerError(f"no such issue: {ref}")

    def issue(self, ref: str) -> Issue:
        return self._resolve(ref)

    def list_issues(
        self, *, status: str | None = None, metadata: tuple[str, str] | None = None
    ) -> list[Issue]:
        self._check("list_issues")
        return [
            i
            for i in self._issues.values()
            if (status is None or i.status == status)
            and (metadata is None or i.metadata.get(metadata[0]) == metadata[1])
        ]

    def get_issue(self, ref: str) -> Issue:
        self._check("get_issue")
        return self._resolve(ref)

    def list_runs(self, issue_id: str) -> list[Run]:
        self._check("list_runs")
        return list(self._runs.get(issue_id, []))

    def _replace(self, issue_id: str, **changes: object) -> None:
        self._issues[issue_id] = replace(self._resolve(issue_id), **changes)  # type: ignore[arg-type]

    def set_status(self, issue_id: str, status: str) -> None:
        self._check("set_status")
        self._replace(issue_id, status=status)
        self.actions.append(("status", issue_id, status))

    def set_metadata(self, issue_id: str, key: str, value: str) -> None:
        self._check("set_metadata")
        meta = {**self._resolve(issue_id).metadata, key: value}
        self._replace(issue_id, metadata=_frozen(meta))
        self.actions.append(("meta_set", issue_id, key, value))

    def delete_metadata(self, issue_id: str, key: str) -> None:
        self._check("delete_metadata")
        meta = {k: v for k, v in self._resolve(issue_id).metadata.items() if k != key}
        self._replace(issue_id, metadata=_frozen(meta))
        self.actions.append(("meta_delete", issue_id, key))

    def add_comment(self, issue_id: str, body: str) -> None:
        self._check("add_comment")
        self.actions.append(("comment", issue_id, body))

    def create_issue(self, *, title: str, body: str, assignee: str, priority: str) -> Issue:
        self._check("create_issue")
        issue = Issue(
            id=f"new-{self._next}",
            identifier=f"OPS-{self._next}",
            title=title,
            status="todo",
            priority=priority,
            assignee_id=assignee,
        )
        self._next += 1
        self._issues[issue.id] = issue
        self.actions.append(("create", issue.id, title, body))
        return issue

    def rerun(self, issue_id: str) -> None:
        self._check("rerun")
        self._runs[issue_id] = [
            Run(
                id=f"rerun-{issue_id}",
                agent_id=self._resolve(issue_id).assignee_id,
                runtime_id=None,
                status="queued",
            ),
            *self._runs.get(issue_id, []),
        ]
        self.actions.append(("rerun", issue_id))
