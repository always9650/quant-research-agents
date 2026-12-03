"""The trial table: one row per trial, and the saturation rule that decides when to stop exploring.

In the research repository the table was a TSV the agent appended to by hand after every trial.
Here a trial is a frozen record and the table is a tuple; appending returns a new table.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from hpo.space import SearchSpace

DECISIONS = frozenset({"keep", "noise", "refine", "crash"})
# Three refine-or-noise results in a row inside one region mark it saturated. Crashes do not count:
# a crash says the step was too large, not that the region is exhausted.
SATURATION_RUN = 3
COLUMNS = ("trial", "change", "params", "sharpe", "drawdown", "decision", "diagnosis", "reason")


@dataclass(frozen=True)
class Trial:
    trial: int
    change: Mapping[str, float]  # only the parameters that moved in this step
    params: Mapping[str, float]  # the full configuration that was trained
    metrics: Mapping[str, float]
    decision: str
    diagnosis: str  # the model's reading of the curves, with numbers
    reason: str  # why this change was chosen, written before training
    regions: tuple[str, ...] = field(default=())

    def __post_init__(self) -> None:
        if self.decision not in DECISIONS:
            raise ValueError(f"decision {self.decision!r} not in {sorted(DECISIONS)}")


def append(table: tuple[Trial, ...], trial: Trial) -> tuple[Trial, ...]:
    if table and trial.trial <= table[-1].trial:
        raise ValueError(f"trial {trial.trial} does not follow {table[-1].trial}")
    return (*table, trial)


def next_trial_id(table: tuple[Trial, ...]) -> int:
    return table[-1].trial + 1 if table else 1


def saturated_regions(table: Iterable[Trial], space: SearchSpace) -> frozenset[str]:
    """Regions whose last ``SATURATION_RUN`` non-crash trials were all refine or noise."""
    by_region: dict[str, list[str]] = {r: [] for r in space.regions}
    for trial in table:
        if trial.decision == "crash":
            continue
        for region in trial.regions:
            by_region[region].append(trial.decision)
    return frozenset(
        region
        for region, decisions in by_region.items()
        if len(decisions) >= SATURATION_RUN
        and all(d in ("refine", "noise") for d in decisions[-SATURATION_RUN:])
    )


def best(table: Iterable[Trial]) -> Trial | None:
    """The latest kept trial: the baseline the next step is compared against."""
    kept = [t for t in table if t.decision == "keep"]
    return kept[-1] if kept else None


def to_tsv(table: Iterable[Trial]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, delimiter="\t", lineterminator="\n")
    writer.writerow(COLUMNS)
    for t in table:
        writer.writerow(
            (
                f"{t.trial:03d}",
                json.dumps(dict(t.change), sort_keys=True),
                json.dumps(dict(t.params), sort_keys=True),
                f"{t.metrics.get('sharpe', float('nan')):.3f}",
                f"{t.metrics.get('drawdown', float('nan')):.3f}",
                t.decision,
                t.diagnosis,
                t.reason,
            )
        )
    return out.getvalue()


def frozen(mapping: Mapping[str, float]) -> Mapping[str, float]:
    return MappingProxyType(dict(mapping))
