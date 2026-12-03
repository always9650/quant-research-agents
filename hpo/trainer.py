"""Training behind one interface, and a simulated trainer so that the loop runs in seconds.

In the research repository a step was a full PPO training run (hours on a GPU) followed by a
plotting script that summarised the curves. :class:`Trainer` is that step: configuration in,
evaluation metrics and curve statistics out. :class:`SimulatedTrainer` is **not** a model of the
real problem; it is a small, deterministic response surface with the same failure shapes the real
runs had (a learning rate too high blows the account up, too low never trades, an entropy
coefficient too low collapses into holding), so the loop's decisions can be exercised and tested.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol


@dataclass(frozen=True)
class RunResult:
    metrics: Mapping[str, float]  # sharpe, sortino, drawdown, winrate on the validation set
    curves: Mapping[str, float]  # summary of the training curves: entropy, kl, clip_fraction, ...
    crashed: bool


class Trainer(Protocol):
    def train(self, params: Mapping[str, float]) -> RunResult: ...


BASE_PARAMS: Mapping[str, float] = MappingProxyType(
    {
        "learning_rate": 1e-5,
        "n_steps": 8192,
        "batch_size": 1024,
        "ent_coef": 0.01,
        "clip_range": 0.2,
        "gamma": 0.99,
        "gae_lambda": 0.95,
        "max_grad_norm": 0.5,
        "vf_coef": 0.5,
    }
)


def _jitter(params: Mapping[str, float], scale: float) -> float:
    """Deterministic pseudo-noise in [-scale, scale], standing in for seed-to-seed variance."""
    key = repr(sorted(params.items())).encode()
    return (int(hashlib.sha256(key).hexdigest()[:8], 16) / 0xFFFFFFFF * 2 - 1) * scale


@dataclass(frozen=True)
class SimulatedTrainer:
    noise: float = 0.03

    def train(self, params: Mapping[str, float]) -> RunResult:
        lr_gap = math.log10(params["learning_rate"]) - math.log10(1e-4)
        ent = params["ent_coef"]
        vf = params["vf_coef"]
        entropy = max(0.02, 0.9 - 30 * max(0.0, 0.012 - ent) * 10 - 0.2 * max(0.0, lr_gap))
        kl = 0.01 * 10 ** max(0.0, lr_gap * 1.5)
        explained_variance = 0.2 + 0.5 * min(vf, 0.75) - 0.3 * max(0.0, vf - 0.75)
        crashed = lr_gap > 0.4  # learning rate well above 1e-4: KL spikes, the account blows up
        trades = 0.0 if lr_gap < -1.2 or ent < 0.008 else 120.0
        sharpe = (
            -1.0
            if crashed
            else 0.0
            if trades == 0
            else 1.2 - 0.6 * lr_gap**2 + 0.8 * (explained_variance - 0.45) - 8 * abs(ent - 0.015)
        )
        sharpe += 0.0 if crashed or trades == 0 else _jitter(params, self.noise)
        drawdown = 1.0 if crashed else max(0.05, 0.4 - 0.15 * sharpe)
        metrics = {
            "sharpe": round(sharpe, 4),
            "sortino": round(sharpe * 1.3, 4),
            "drawdown": round(drawdown, 4),
            "winrate": round(0.0 if trades == 0 else 0.45 + 0.05 * sharpe, 4),
        }
        curves = {
            "entropy_final": round(entropy, 4),
            "approx_kl_max": round(kl, 4),
            "clip_fraction_mean": round(min(0.6, 0.1 + 2 * kl), 4),
            "explained_variance_final": round(explained_variance, 4),
            "total_trades": trades,
        }
        return RunResult(MappingProxyType(metrics), MappingProxyType(curves), crashed)
