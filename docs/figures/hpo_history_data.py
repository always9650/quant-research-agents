"""Read the hyperparameter-agent history from a checkout of `quant-research`.

Pure functions, no plotting, so that the counts behind the figures can be tested without
matplotlib. Everything is read from `autoresearch/` at run time; nothing here embeds trial rows.
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

# (category, short label, path under autoresearch/), in the order the figures draw them.
TRIAL_TABLES: tuple[tuple[str, str, str], ...] = (
    ("PPO hyperparameters", "PPO 1", "btcusdt_1min_PPO/results.tsv"),
    ("PPO hyperparameters", "PPO 2", "btcusdt_1min_tagV2_5_1_baseline/results.tsv"),
    ("Network architecture", "Net 1", "btcusdt_1min_PPO_Network/network_results.tsv"),
    ("Network architecture", "Net 2", "btcusdt_1min_PPO_Network2/network_results.tsv"),
    ("Network architecture", "Net 3", "btcusdt_1min_PPO_Network3/network_results.tsv"),
    ("Reward design", "Rew 1", "btcusdt_1min_longShort/feedback_results.tsv"),
    ("Reward design", "Rew 2", "btcusdt_1min_nocost/feedback_results.tsv"),
    ("Reward design", "Rew 3", "btcusdt_1min_tagV2_5_1_baseline/feedback_results.tsv"),
    ("Data preprocessing", "Data 1", "btcusdt_1min_realtime_dataprocessor_v2/data_results.tsv"),
    ("Data preprocessing", "Data 2", "btcusdt_1min_realtime_dataprocessor_v2_fix_data/data_results.tsv"),
)
BUG_LOG = "btcusdt_1min/bug_log.tsv"

DECISION_GROUPS = ("keep", "iterate", "crash", "stop")
_STOP_WORDS = ("saturate", "noise", "stop", "void", "noop", "break-even", "dead_code")
VERDICT_GROUPS = ("Go", "NoGo", "GateFail", "GREY", "TrialWord", "None")
_NO_VERDICT = ("", "null", "~")


@dataclass(frozen=True)
class Trial:
    category: str
    campaign: str
    trial: str
    sharpe: float
    drawdown: float
    lr: float | None
    decision: str


def _is_blank(row: dict[str, str | None]) -> bool:
    return not any((value or "").strip() for value in row.values() if isinstance(value, str))


def read_rows(path: Path) -> list[dict[str, str]]:
    """Non-empty rows of a tab-separated table; blank lines are not trials."""
    if not path.is_file():
        raise FileNotFoundError(f"missing table: {path}")
    with path.open(encoding="utf-8", newline="") as handle:
        return [row for row in csv.DictReader(handle, delimiter="\t") if not _is_blank(row)]


def _float(text: str | None, default: float | None = None) -> float | None:
    text = (text or "").strip()
    return float(text) if text else default


def load_trials(autoresearch: Path) -> list[Trial]:
    trials: list[Trial] = []
    for category, campaign, rel in TRIAL_TABLES:
        for row in read_rows(autoresearch / rel):
            trials.append(
                Trial(
                    category=category,
                    campaign=campaign,
                    trial=row["trial"].strip(),
                    sharpe=_float(row["sharpe"], 0.0),
                    drawdown=_float(row["drawdown"], 0.0),
                    lr=_float(row.get("lr")),
                    decision=(row.get("decision") or "").strip(),
                )
            )
    return trials


def decision_group(decision: str) -> str:
    """Fold the free-form decision labels into four groups."""
    word = decision.strip().lower()
    if word.startswith(("keep", "baseline")):
        return "keep"
    if word.startswith(("crash", "overfit")):
        return "crash"
    if word.startswith(_STOP_WORDS):
        return "stop"
    return "iterate"


def find_trial(trials: list[Trial], campaign: str, trial: str) -> Trial:
    for item in trials:
        if item.campaign == campaign and item.trial == trial:
            return item
    raise LookupError(f"trial {trial} not found in {campaign}")


@dataclass(frozen=True)
class Bug:
    bug_id: str
    anomaly_type: str
    commit: str | None
    status: str = ""


def load_bugs(autoresearch: Path) -> list[Bug]:
    bugs = []
    for row in read_rows(autoresearch / BUG_LOG):
        match = re.search(r"commit\s+([0-9a-f]{7,40})", row.get("proposed_fix") or "")
        bugs.append(
            Bug(
                row["bug_id"].strip(),
                row["anomaly_type"].strip(),
                match and match.group(1),
                (row.get("status") or "").strip(),
            )
        )
    return bugs


def verdict_group(verdict: object) -> str:
    """The campaign-level verdicts Go / NoGo / GateFail / GREY as written; "None" when no verdict
    was written; "TrialWord" for anything else. The schema lets the verdict field take the
    trial-level decision words too (Keep, Refine, Converge, Noise, Crash: did one step beat the
    baseline), and one campaign wrote free text; none of those says whether the campaign passed."""
    text = str(verdict).strip() if verdict is not None else ""
    if text in VERDICT_GROUPS[:4]:
        return text
    return "None" if text in _NO_VERDICT else "TrialWord"


_FIELD = re.compile(r"^(family|verdict):\s*(.*?)\s*(?:#.*)?$")


def read_campaign(path: Path) -> dict[str, str]:
    """`family` and `verdict` from a campaign.yaml (top-level scalars; no YAML dependency)."""
    fields: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _FIELD.match(line)
        if match and match.group(1) not in fields:
            fields[match.group(1)] = match.group(2).strip("'\"")
    return fields


def load_verdicts(autoresearch: Path) -> Counter[tuple[str, str]]:
    """(family, verdict group) -> number of campaigns."""
    counts: Counter[tuple[str, str]] = Counter()
    for path in sorted(autoresearch.rglob("campaign.yaml")):
        fields = read_campaign(path)
        family = fields.get("family") or "unknown"
        if family in ("null", "~"):
            family = "unknown"
        counts[(family, verdict_group(fields.get("verdict")))] += 1
    return counts
