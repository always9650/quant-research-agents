"""Pieces shared by the patrol command lines: arguments, run classification, and the report."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from zoneinfo import ZoneInfo

from patrol._priority import Schedule
from patrol.tracker import CliTracker, Run, TrackerError

CLASS_QUOTA = "quota"
CLASS_RATE = "rate"
CLASS_AUTH = "auth"

# failure_reason values look like "agent_error.provider_quota_limit"; compare the last segment only
_REASON_CLASS = {
    "provider_quota_limit": CLASS_QUOTA,
    "provider_capacity_or_rate_limit": CLASS_RATE,
    "provider_auth_or_access": CLASS_AUTH,
}
# The raw error text is consulted only when the platform did not classify the failure. A usage-limit
# message once arrived as "unknown", the patrol ignored it, and the work sat still for five days.
_UNCLASSIFIED = frozenset({"", "unknown"})
_QUOTA_TEXT = re.compile(
    r"out of (?:extra )?usage|usage limit|hit your (?:\w+ )?limit|\b\d+-hour limit\b", re.IGNORECASE
)
_RATE_TEXT = re.compile(r"\bAPI Error: (?:429|529)\b|\b(?:rate_limit|overloaded)_error\b")
_AUTH_TEXT = re.compile(
    r"authentication_error|OAuth (?:access )?token|Failed to authenticate"
    r"|Re-authenticate|\b(?:HTTP|status|API Error:?)\s*401\b",
    re.IGNORECASE,
)


def run_class(run: Run) -> str | None:
    """quota / rate / auth / None. An explicit platform classification is never overturned by text."""
    reason = run.failure_reason.rsplit(".", 1)[-1]
    if reason not in _UNCLASSIFIED:
        return _REASON_CLASS.get(reason)
    # Usage-limit messages can start with "Failed to authenticate"; quota wins so a run waiting for a
    # reset is not parked behind a credential escalation
    if _QUOTA_TEXT.search(run.error):
        return CLASS_QUOTA
    if _RATE_TEXT.search(run.error):
        return CLASS_RATE
    if _AUTH_TEXT.search(run.error):
        return CLASS_AUTH
    return None


@dataclass(frozen=True)
class Row:
    """One line of a patrol report."""

    issue_id: str
    identifier: str
    verdict: str
    reason: str
    priority: str | None = None


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--apply", action="store_true", help="act; without it, only report (dry run)")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    parser.add_argument(
        "--cli",
        default=None,
        help="tracker CLI executable (default: $TRACKER_CLI; required, there is no fallback)",
    )
    parser.add_argument("--tz", default="Asia/Taipei", help="time zone of the night window")
    parser.add_argument(
        "--daytime-hold", action="store_true", help="only high priority starts outside the night window"
    )


def tracker_from_args(args: argparse.Namespace) -> CliTracker:
    """The tracker the command line names; exits with status 2 before any call when none is named."""
    try:
        return CliTracker(cli=args.cli) if args.cli else CliTracker()
    except TrackerError as exc:
        # the script's name, not sys.argv[0] as given: that is an absolute path under ``python -m``
        print(f"{os.path.basename(sys.argv[0])}: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


def schedule_from_args(args: argparse.Namespace) -> Schedule:
    return Schedule(tz=ZoneInfo(args.tz), daytime_hold=args.daytime_hold)


def report(rows: Sequence[Row], *, as_json: bool, quiet: frozenset[str] = frozenset()) -> None:
    """Print the rows that need attention; verdicts in ``quiet`` are only counted."""
    if as_json:
        json.dump([asdict(r) for r in rows], sys.stdout, ensure_ascii=False, indent=1)
        print()
        return
    loud = [r for r in rows if r.verdict not in quiet]
    for r in loud:
        print(f"{r.verdict:<12} {r.identifier:<12} {r.priority or '-':<7} {r.reason}")
    print(f"{len(rows)} checked, {len(loud)} listed")
