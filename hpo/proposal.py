"""The model's reply: parse it, and refuse it before training if it breaks the protocol.

The protocol states its rules in prose (one variable per step, stay inside the ranges, do not
return to a saturated region, give a reason). A coding agent reading prose follows them most of the
time. Here every rule is a check on the parsed reply, and a reply that fails is sent back to the
model with the reasons, so a broken step costs one model call instead of one training run.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from hpo.space import SearchSpace

# JSON schema sent to the API as the structured output format, and checked again here (a recorded
# or non-API model gets no guarantee from the server).
PROPOSAL_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "diagnosis": {"type": "string", "description": "What the last run's curves show, citing numbers"},
        "change": {
            "type": "object",
            "description": "Parameter name -> new value. One parameter, or one declared coupled pair",
            "additionalProperties": {"type": "number"},
        },
        "reason": {"type": "string", "description": "Why this change tests the diagnosis"},
        "stop": {"type": "boolean", "description": "True to stop exploring and ask for a hold-out check"},
    },
    "required": ["diagnosis", "change", "reason", "stop"],
    "additionalProperties": False,
}
MIN_TEXT = 20  # a diagnosis or reason shorter than this is not one


@dataclass(frozen=True)
class Proposal:
    diagnosis: str
    change: Mapping[str, float]
    reason: str
    stop: bool


class InvalidProposal(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = tuple(problems)


def parse(text: str) -> Proposal:
    """Parse the model's text into a :class:`Proposal` (shape only; rules are in :func:`check`)."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise InvalidProposal([f"reply is not JSON: {exc}"]) from exc
    if not isinstance(data, dict):
        raise InvalidProposal(["reply must be a JSON object"])
    problems = [f"missing field {k!r}" for k in PROPOSAL_SCHEMA["required"] if k not in data]  # type: ignore[union-attr]
    extra = set(data) - set(PROPOSAL_SCHEMA["properties"])  # type: ignore[arg-type]
    problems += [f"unknown field {k!r}" for k in sorted(extra)]
    change = data.get("change", {})
    if not isinstance(change, dict):
        problems.append("change must be an object")
        change = {}
    if not isinstance(data.get("stop", False), bool):
        problems.append("stop must be true or false")
    for key in ("diagnosis", "reason"):
        if key in data and not isinstance(data[key], str):
            problems.append(f"{key} must be a string")
    if problems:
        raise InvalidProposal(problems)
    return Proposal(
        diagnosis=str(data["diagnosis"]).strip(),
        change=MappingProxyType(dict(change)),
        reason=str(data["reason"]).strip(),
        stop=data["stop"],
    )


def check(
    proposal: Proposal,
    current: Mapping[str, float],
    space: SearchSpace,
    saturated: frozenset[str],
    tried: Sequence[Mapping[str, float]] = (),
) -> list[str]:
    """Every protocol rule the proposal breaks; empty means it may be trained.

    ``tried`` is the full configuration of every trial so far. A proposal that would train one of
    them again is refused: a repeat cannot add information, and a repeated crash would spend a
    training run on a known failure (crashes do not count towards saturation, so nothing else
    stops it)."""
    problems: list[str] = []
    if len(proposal.diagnosis) < MIN_TEXT:
        problems.append("diagnosis is missing or too short; cite the numbers you read")
    if len(proposal.reason) < MIN_TEXT:
        problems.append("reason is missing or too short; say what the change tests")
    if proposal.stop:
        return problems + (["stop=true must come with an empty change"] if proposal.change else [])
    names = set(proposal.change)
    unknown = sorted(names - set(space.params))
    problems += [f"{n} is not a tunable parameter" for n in unknown]
    if len(names) > 2 or (len(names) == 2 and frozenset(names) not in space.coupled):
        problems.append(f"change {sorted(names)}: one parameter per step (or one declared coupled pair)")
    if not names:
        problems.append("change is empty; propose a step or set stop=true")
    for name in sorted(names - set(unknown)):
        value = proposal.change[name]
        issue = space.params[name].check(value)
        if issue:
            problems.append(issue)
        elif name in current and math.isclose(current[name], value):
            problems.append(f"{name} is already {value}; a step must change something")
        region = space.region_of(name)
        if region in saturated:
            problems.append(f"{name} is in region {region}, which is saturated")
    if not unknown and names:
        candidate = {**current, **proposal.change}
        for params in tried:
            if set(params) == set(candidate) and all(math.isclose(params[k], candidate[k]) for k in params):
                problems.append("this configuration was already trained; propose a different step")
                break
    return problems
