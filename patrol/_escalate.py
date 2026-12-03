"""Hand a failure the machines cannot fix to a human, as one de-duplicated work item.

Design reasons, each learned from an incident:

* **Escalate by opening a work item, never by commenting on the victims.** The patrol acts with a
  human member's token, and a member's comment wakes the assigned agent. The victims are exactly
  the agents that cannot run right now, so a comment would only burn one more doomed run.
* **One open item per fault.** Each escalation carries a marker in its metadata. Before opening a
  new one the patrol looks for an open item with the same marker and reuses it. A closed one is not
  reused: if the fault comes back, a human should see a fresh item.
* **A failed lookup still opens an item, and says so.** A lookup error used to look the same as
  "nothing found". Missing an alarm costs more than a duplicate, so the item is opened with a note.
* **New victims are appended once.** The open item remembers which work items it has already listed,
  so a growing fault is visible without reposting the same list every pass. Items are normalised
  before storage (commas and stray whitespace once made the same item look new on every pass, and
  the list overflowed the metadata size limit).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass

from patrol.tracker import Issue, Tracker, TrackerError

MARKER_KEY = "escalation_marker"
ITEMS_KEY = "escalation_items"
ASSIGNEE_ENV = "PATROL_ASSIGNEE"
DEFAULT_PRIORITY = "high"
# Metadata values on the platform are capped at 8 KB; leave room for other keys
MAX_ITEMS_BYTES = 6000


MISSING_ASSIGNEE = f"{ASSIGNEE_ENV} is not set (the id of the human who receives escalations)"


def default_assignee() -> str | None:
    """Escalations go to a human. Assigning a member does not start a run; assigning an agent would.

    There is deliberately no fallback name: a placeholder would make every escalation fail on the
    real platform, and only at the moment it is needed.
    """
    return (os.environ.get(ASSIGNEE_ENV) or "").strip() or None


def normalise(item: str) -> str:
    return " ".join(item.replace(",", " ").split())


def recorded_items(issue: Issue) -> tuple[str, ...]:
    raw = issue.metadata.get(ITEMS_KEY, "")
    return tuple(dict.fromkeys(p for p in (normalise(x) for x in raw.split(",")) if p))


def serialise(items: Sequence[str]) -> str:
    """Comma-join, dropping the oldest entries until it fits. A dropped live victim is re-reported later."""
    kept = list(items)
    while kept and len(",".join(kept).encode()) > MAX_ITEMS_BYTES:
        kept = kept[1:]
    return ",".join(kept)


@dataclass(frozen=True)
class Escalation:
    issue: Issue | None
    note: str
    ok: bool = True


@dataclass(frozen=True)
class Escalator:
    tracker: Tracker
    assignee: str | None
    apply: bool = False

    def find(self, marker: str) -> tuple[Issue | None, str | None]:
        """(open item with this marker or None, lookup error or None). Not found and failed differ."""
        try:
            found = self.tracker.list_issues(metadata=(MARKER_KEY, marker))
        except TrackerError as exc:
            return None, str(exc)
        return next((i for i in found if not i.is_closed), None), None

    def note_new_items(self, issue: Issue, items: Sequence[str]) -> tuple[tuple[str, ...], str | None]:
        """Comment once about victims not yet listed. Metadata is updated only after the comment lands."""
        known = recorded_items(issue)
        new = tuple(i for i in dict.fromkeys(map(normalise, items)) if i and i not in known)
        if not new or not self.apply:
            return new, None
        try:
            self.tracker.add_comment(issue.id, f"[patrol] Same fault, newly affected: {', '.join(new)}")
            self.tracker.set_metadata(issue.id, ITEMS_KEY, serialise([*known, *new]))
        except TrackerError as exc:
            return new, str(exc)
        return new, None

    def ensure(self, marker: str, title: str, body: str, items: Sequence[str] = ()) -> Escalation:
        existing, lookup_error = self.find(marker)
        if existing is not None:
            new, error = self.note_new_items(existing, items)
            extra = f"; added {', '.join(new)}" if new else ""
            return Escalation(existing, f"reused {existing.identifier}{extra}", ok=error is None)
        if lookup_error is not None:
            body += (
                f"\n\n> The duplicate check failed (`{lookup_error}`), so this may duplicate "
                "an existing escalation."
            )
        if not self.apply:
            return Escalation(None, f"would open an escalation (marker {marker})")
        return self._create(marker, title, body, items)

    def _create(self, marker: str, title: str, body: str, items: Sequence[str]) -> Escalation:
        if not self.assignee:
            return Escalation(None, f"cannot open the escalation: {MISSING_ASSIGNEE}", ok=False)
        try:
            issue = self.tracker.create_issue(
                title=title, body=body, assignee=self.assignee, priority=DEFAULT_PRIORITY
            )
        except TrackerError as exc:
            return Escalation(None, f"create failed: {exc}", ok=False)
        try:
            self.tracker.set_metadata(issue.id, MARKER_KEY, marker)
            clean = [n for n in dict.fromkeys(map(normalise, items)) if n]
            if clean:
                self.tracker.set_metadata(issue.id, ITEMS_KEY, serialise(clean))
        except TrackerError as exc:
            # The item exists and a human can see it, but the next pass will not find it: say so loudly
            return Escalation(
                issue, f"opened {issue.identifier} but could not record the marker: {exc}", ok=False
            )
        return Escalation(issue, f"opened {issue.identifier}")
