"""What the model is shown at each step.

The system prompt is the protocol (``protocol.md``) and does not change during a campaign, so it is
cached by the API. The per-step message carries the state: the trial table, the current baseline,
the last run's training curves as numbers, and which regions are saturated.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from hpo.space import SearchSpace
from hpo.trials import Trial, to_tsv

PROTOCOL_PATH = Path(__file__).with_name("protocol.md")
OUTPUT_RULES = (
    "Reply with one JSON object: diagnosis (what the last run's curves show, citing numbers), change "
    "(parameter -> new value; one parameter, or one declared coupled pair), reason (what the change "
    "tests), stop (true only to stop exploring and ask for a hold-out check, with an empty change)."
)


def system_prompt(protocol_path: Path = PROTOCOL_PATH) -> str:
    return protocol_path.read_text(encoding="utf-8") + "\n\n" + OUTPUT_RULES


def step_message(
    table: tuple[Trial, ...],
    current: Mapping[str, float],
    curves: Mapping[str, float],
    space: SearchSpace,
    saturated: frozenset[str],
) -> str:
    ranges = {name: list(p.choices) if p.choices else [p.low, p.high] for name, p in space.params.items()}
    coupled = sorted(sorted(pair) for pair in space.coupled)
    return "\n\n".join(
        (
            "## Trial table so far\n" + (to_tsv(table) if table else "(no trials yet)"),
            "## Current baseline configuration\n" + json.dumps(dict(current), sort_keys=True),
            "## Last run, training curves (summary statistics)\n" + json.dumps(dict(curves), sort_keys=True),
            "## Search space\n" + json.dumps(ranges, sort_keys=True),
            "## Coupled pairs that may move together\n" + json.dumps(coupled),
            "## Saturated regions (do not propose changes here)\n"
            + (", ".join(sorted(saturated)) or "none")
            + "\nRegions: "
            + json.dumps({k: list(v) for k, v in space.regions.items()}),
        )
    )


def retry_message(problems: list[str]) -> str:
    return (
        "That proposal breaks the protocol and was not trained:\n- "
        + "\n- ".join(problems)
        + "\nPropose again."
    )
