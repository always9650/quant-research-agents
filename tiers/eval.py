"""Evaluate a tier classifier against the tiers pull requests were actually reviewed at.

Dataset: ``tiers/data/tier_dataset.jsonl``, one pull request per line::

    {"id": "P0123", "repo_kind": "research", "paths": ["modules/train.py", ...], "label": "A"}

``label`` is the tier the pull request was handled as: S if the human reviewed it (or a reviewer
refused it as S), otherwise the highest tier a reviewer wrote at the top of a review report. How
the dataset was built and its limits are in ``tiers/README.md``.

Metrics:

* **accuracy**: share of pull requests where the classifier's tier equals the label.
* **S missed**: labelled S, classified lower. These would have been merged without the human,
  so this is reported on its own and should be zero for a classifier that is allowed to route.
* **under / over**: classified lower / higher than the label. Under is the risky direction (a
  weaker review than the change needed); over only costs review time.

Usage::

    python -m tiers.eval                                # rule classifier on the bundled dataset
    python -m tiers.eval --show 10                      # also print 10 disagreements
    python -m tiers.eval --json                         # machine-readable result
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from tiers.classify import PROFILE_SETS, RANK, TIERS, Classifier, Example, RuleClassifier

DATASET = Path(__file__).resolve().parent / "data" / "tier_dataset.jsonl"


@dataclass(frozen=True)
class Labelled:
    id: str
    example: Example
    label: str


@dataclass(frozen=True)
class Miss:
    id: str
    repo_kind: str
    label: str
    predicted: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Result:
    classifier: str
    n: int
    correct: int
    s_total: int
    s_missed: int
    under: int
    over: int
    confusion: dict[str, dict[str, int]]
    misses: tuple[Miss, ...] = field(default=())

    @property
    def accuracy(self) -> float:
        return self.correct / self.n if self.n else 0.0


def load(path: Path = DATASET) -> list[Labelled]:
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            if d["label"] not in RANK:
                raise ValueError(f"unknown label {d['label']!r}")
            rows.append(Labelled(d["id"], Example(d["repo_kind"], tuple(d["paths"])), d["label"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{path}:{n}: {exc}") from exc
    return rows


def evaluate(classifier: Classifier, data: Iterable[Labelled]) -> Result:
    confusion: dict[str, Counter] = {t: Counter() for t in TIERS}
    misses: list[Miss] = []
    n = correct = under = over = s_total = s_missed = 0
    for row in data:
        decision = classifier.classify(row.example)
        n += 1
        confusion[row.label][decision.tier] += 1
        s_total += row.label == "S"
        delta = RANK[decision.tier] - RANK[row.label]
        if delta == 0:
            correct += 1
            continue
        under += delta < 0
        over += delta > 0
        s_missed += row.label == "S"
        misses.append(Miss(row.id, row.example.repo_kind, row.label, decision.tier, decision.reasons))
    return Result(
        classifier=classifier.name,
        n=n,
        correct=correct,
        s_total=s_total,
        s_missed=s_missed,
        under=under,
        over=over,
        confusion={t: dict(confusion[t]) for t in TIERS if confusion[t]},
        misses=tuple(misses),
    )


def render(result: Result, show: int = 0) -> str:
    lines = [
        f"classifier {result.classifier}: {result.n} pull requests",
        f"  accuracy   {result.correct}/{result.n} = {result.accuracy:.1%}",
        f"  S missed   {result.s_missed}/{result.s_total}",
        f"  under      {result.under}   (classified lower than reviewed: weaker review than needed)",
        f"  over       {result.over}   (classified higher: costs review time only)",
        "  confusion (rows = label, columns = predicted)",
        "         " + "".join(f"{t:>6}" for t in TIERS),
    ]
    for label, row in result.confusion.items():
        lines.append(f"    {label:>4} " + "".join(f"{row.get(t, 0):>6}" for t in TIERS))
    for miss in result.misses[:show]:
        lines.append(f"  {miss.id} {miss.repo_kind}: label {miss.label}, predicted {miss.predicted}")
        lines += [f"      {r}" for r in miss.reasons[:3]]
    return "\n".join(lines)


def main(argv: list[str] | None = None, classifier: Classifier | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate a review-tier classifier.")
    ap.add_argument("dataset", nargs="?", type=Path, default=DATASET)
    ap.add_argument(
        "--show", type=int, default=None, help="disagreements to list (text: default 0; --json: default all)"
    )
    ap.add_argument("--json", action="store_true")
    ap.add_argument(
        "--profile",
        choices=list(PROFILE_SETS),
        default="current",
        help="fail-open: the live-service rule before it failed closed, to reproduce its misses",
    )
    args = ap.parse_args(argv)
    try:
        data = load(args.dataset)
    except (OSError, ValueError) as exc:
        print(f"tiers.eval: {exc}", file=sys.stderr)
        return 2
    result = evaluate(classifier or RuleClassifier(PROFILE_SETS[args.profile]), data)
    if args.json:
        out = asdict(result) | {"accuracy": result.accuracy}
        if args.show is not None:
            out["misses"] = out["misses"][: args.show]
        print(json.dumps(out, indent=2))
    else:
        print(render(result, args.show or 0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
