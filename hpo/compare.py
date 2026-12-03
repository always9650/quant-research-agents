"""Compare a candidate run with the baseline, normalised so that a gain inside the noise is noise.

Ported from the comparison tool the research agent ran after every trial. The original read the
metrics from TensorBoard event files at the step with the best validation Sharpe; this version takes
the metrics as a mapping (or a JSON file), so it runs without the training stack. The formula and
the thresholds are unchanged; the original's special case for a campaign's first two trials (Sharpe
alone) is left out:

    delta_hat(m)  = (candidate - baseline) / max(|baseline|, 0.05)
    improvement   = 0.40 * delta_hat(sharpe) + 0.30 * delta_hat(sortino)
                  + 0.20 * (-delta_hat(drawdown)) + 0.10 * delta_hat(winrate)
    keep          if improvement > max(noise_floor, 0.05) and delta_hat(sharpe) > 0
    noise         if improvement > 0 otherwise
    refine        if improvement <= 0

Why a tool and not the model: the protocol forbids computing this by hand. An agent asked to judge
"is this better" from two tables talks itself into small gains; one trial scored a high Sharpe while
the account lost everything. A fixed formula with a noise floor removes that judgement from the model.

The noise floor is an input, not something this module measures. In the original research it was
the seed-to-seed spread of the baseline, measured by re-running the baseline with other seeds;
``hpo.loop`` does not re-run anything to estimate it and uses the value it is given (default 0.10),
and its simulated trainer stands in for seed noise with a fixed, deterministic jitter.

All four weighted metrics are required in both runs; a missing one is an error, not a skipped term.

Usage:
    python -m hpo.compare --baseline base.json --candidate cand.json [--noise-floor 0.10] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

EPS = 0.05
MIN_NOISE_FLOOR = 0.05
WEIGHTS = MappingProxyType({"sharpe": 0.40, "sortino": 0.30, "drawdown": 0.20, "winrate": 0.10})
# Drawdown is stored as a positive fraction; a smaller drawdown is an improvement.
LOWER_IS_BETTER = frozenset({"drawdown"})


@dataclass(frozen=True)
class Comparison:
    deltas: Mapping[str, float]
    contributions: Mapping[str, float]
    improvement: float
    threshold: float
    decision: str  # keep | noise | refine

    def summary(self) -> str:
        return (
            f"{self.decision} (improvement={self.improvement:+.3f}, threshold={self.threshold:.3f}, "
            f"delta_hat_sharpe={self.deltas.get('sharpe', 0.0):+.3f})"
        )


def standardized_delta(base: float, cand: float) -> float:
    return (cand - base) / max(abs(base), EPS)


def compare(
    baseline: Mapping[str, float], candidate: Mapping[str, float], noise_floor: float = 0.10
) -> Comparison:
    """Weighted, standardised improvement of ``candidate`` over ``baseline`` and the decision."""
    # Every weighted metric is required: dropping one would silently remove its term (a missing
    # drawdown would remove the drawdown penalty) without re-weighting the rest.
    missing = sorted(k for k in WEIGHTS if k not in baseline or k not in candidate)
    if missing:
        raise ValueError(f"both runs need every weighted metric; missing: {', '.join(missing)}")
    deltas = {k: standardized_delta(baseline[k], candidate[k]) for k in WEIGHTS}
    contributions = {k: WEIGHTS[k] * (-d if k in LOWER_IS_BETTER else d) for k, d in deltas.items()}
    improvement = sum(contributions.values())
    threshold = max(noise_floor, MIN_NOISE_FLOOR)
    if improvement > threshold and deltas["sharpe"] > 0:
        decision = "keep"
    elif improvement > 0:
        decision = "noise"
    else:
        decision = "refine"
    return Comparison(
        MappingProxyType(deltas), MappingProxyType(contributions), improvement, threshold, decision
    )


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _load(path: Path) -> dict[str, float]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    # bool is a subclass of int: JSON true must not be read as 1.0
    if not isinstance(data, dict) or not all(_is_number(v) for v in data.values()):
        raise ValueError(f"{path}: expected a JSON object of metric name -> number")
    return {str(k): float(v) for k, v in data.items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Noise-normalised comparison of two runs")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument(
        "--noise-floor",
        type=float,
        default=0.10,
        help="seed-to-seed spread of the baseline, measured elsewhere (default 0.10)",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = compare(_load(args.baseline), _load(args.candidate), args.noise_floor)
    except ValueError as exc:
        print(f"compare: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(
            json.dumps(
                {
                    **result.__dict__,
                    "deltas": dict(result.deltas),
                    "contributions": dict(result.contributions),
                }
            )
        )
    else:
        print(result.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
