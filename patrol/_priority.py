"""Priority ordering, the optional daytime hold, and per-pass release caps.

Why a cap at all: after a usage limit resets, the naive move is to restart every interrupted run at
once. Each restarted run reloads its whole context, so a fleet-wide restart burned through the fresh
allowance within minutes and hit the limit again. Releasing at most N per pass (every 15 minutes),
highest priority first, spreads that reload cost out.

Why a daytime hold: the agents shared one model subscription with the human who ran them. During
the human's working hours only high-priority work starts; medium and low wait for the night window.
The hold is a switch (``daytime_hold``) because it was later paused when the allowance proved
sufficient, while the per-pass cap stayed.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from zoneinfo import ZoneInfo

_RANK = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
# Unlabelled or unknown priorities count as medium: better to wait for the night than to start by surprise
DEFAULT_RANK = _RANK["medium"]
IMMEDIATE_RANK = _RANK["high"]


def rank(priority: str | None) -> int:
    return _RANK.get((priority or "").strip().lower(), DEFAULT_RANK)


@dataclass(frozen=True)
class Schedule:
    """When non-urgent work may start. Times are wall-clock in ``tz``."""

    tz: ZoneInfo = ZoneInfo("Asia/Taipei")
    night_start: time = time(19, 0)
    night_end: time = time(8, 0)
    daytime_hold: bool = False

    def in_night(self, now: datetime) -> bool:
        local = now.astimezone(self.tz).time()
        return local >= self.night_start or local < self.night_end

    def starts_now(self, priority: str | None, now: datetime) -> bool:
        if not self.daytime_hold:
            return True
        return rank(priority) <= IMMEDIATE_RANK or self.in_night(now)


@dataclass(frozen=True)
class Selection[T]:
    released: tuple[T, ...]
    deferred: tuple[tuple[T, str], ...]  # (item, why it waits)


def select[T](
    items: Sequence[T],
    priority_of: Callable[[T], str | None],
    *,
    limit: int,
    now: datetime,
    schedule: Schedule,
) -> Selection[T]:
    """Pick at most ``limit`` items by priority (stable within a priority). ``limit < 0`` means no cap.

    Items held by the daytime rule do not take a slot: a held medium item must not block a high one.
    """
    held = [
        (item, "daytime: only high priority starts before the night window")
        for item in items
        if not schedule.starts_now(priority_of(item), now)
    ]
    held_ids = {id(item) for item, _ in held}
    eligible = sorted(
        (item for item in items if id(item) not in held_ids), key=lambda item: rank(priority_of(item))
    )
    cut = len(eligible) if limit < 0 else limit
    over = [(item, f"release cap of {limit} per pass reached") for item in eligible[cut:]]
    return Selection(released=tuple(eligible[:cut]), deferred=tuple(held + over))
