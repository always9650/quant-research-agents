"""The search space the agent may move in, and the regions used to decide when to stop.

The values are the PPO playbook's ranges (``protocol.md``). They live in code so that a proposal
outside them is rejected before any training starts, instead of relying on the model to remember
the table.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True)
class Param:
    name: str
    low: float | None = None
    high: float | None = None
    choices: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        has_bound = self.low is not None or self.high is not None
        if bool(self.choices) == has_bound:
            raise ValueError(f"{self.name}: give either low < high or choices, not both or neither")
        if has_bound and (self.low is None or self.high is None or not self.low < self.high):
            raise ValueError(f"{self.name}: give either low < high or choices, with both bounds set")

    def check(self, value: object) -> str | None:
        """Why ``value`` is not allowed for this parameter, or None."""
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            return f"{self.name}: {value!r} is not a finite number"
        if self.choices:
            return (
                None if value in self.choices else f"{self.name}: {value} is not one of {list(self.choices)}"
            )
        if not self.low <= value <= self.high:  # type: ignore[operator]
            return f"{self.name}: {value} is outside {self.low}..{self.high}"
        return None


@dataclass(frozen=True)
class SearchSpace:
    params: Mapping[str, Param]
    # Region name -> parameters in it. Saturation is decided per region, not per parameter, because
    # coupled parameters (batch size and rollout length) answer the same question.
    regions: Mapping[str, tuple[str, ...]]
    # Pairs that may move together in one step, with a stated argument (for example batch size with
    # rollout length, so that the number of mini-batches per update stays the same).
    coupled: frozenset[frozenset[str]]

    def region_of(self, name: str) -> str:
        for region, names in self.regions.items():
            if name in names:
                return region
        raise KeyError(name)


def _space() -> SearchSpace:
    params = (
        Param("learning_rate", 1e-6, 5e-4),  # searched on a log scale by convention
        Param("n_steps", choices=(4096, 8192, 16384, 32768)),
        Param("batch_size", choices=(512, 1024, 2048, 4096, 8192)),
        Param("ent_coef", 0.005, 0.05),
        Param("clip_range", 0.1, 0.3),
        Param("gamma", 0.95, 0.999),
        Param("gae_lambda", 0.9, 0.99),
        Param("max_grad_norm", 0.3, 1.0),
        Param("vf_coef", choices=(0.3, 0.5, 0.75, 1.0)),
    )
    regions = {
        "A": ("learning_rate",),
        "B": ("batch_size", "n_steps"),
        "C": ("gamma", "gae_lambda"),
        "D": ("ent_coef", "clip_range"),
        "E": ("max_grad_norm", "vf_coef"),
    }
    coupled = frozenset({frozenset({"batch_size", "n_steps"}), frozenset({"gamma", "gae_lambda"})})
    return SearchSpace(MappingProxyType({p.name: p for p in params}), MappingProxyType(regions), coupled)


PPO_SPACE = _space()
