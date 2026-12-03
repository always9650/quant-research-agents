"""Checks on the one recorded run of the loop on a real model (``docs/data/hpo-claude-code-run.json``).

The record is evidence, so these tests check that it is what it says: the replies, replayed through
the same loop and simulated trainer, reproduce every prompt, trial and decision in it; the token
totals add up; and every number a diagnosis cites was in front of the model (its prompt or the
protocol) or is arithmetic on those numbers.

The number check is a filter, not a proof. A number is accepted when it is within rounding of a value
in front of the model, and the prompts hold many values (the table carries every earlier diagnosis),
so an invented number can match by chance: across the eight calls, 17-28% of the two-decimal values
0.01-0.99 would pass, and 2-6% of the three-decimal values 0.001-0.999.
"""

import csv
import json
import re
from itertools import product
from pathlib import Path

import pytest

from hpo import loop, prompt
from hpo.claude_code import render
from hpo.model import RecordedModel
from hpo.trainer import SimulatedTrainer

RECORD = Path(__file__).parents[2] / "docs" / "data" / "hpo-claude-code-run.json"
NUMBER = re.compile(r"(?<![A-Za-z_])[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?", re.IGNORECASE)


@pytest.fixture(scope="module")
def record():
    return json.loads(RECORD.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def replay(record):
    model = RecordedModel([c["reply"] for c in record["calls"]])
    outcome = loop.run(model, SimulatedTrainer(), len(record["trials"]))
    return model, outcome


def numbers(text):
    return [m.group() for m in NUMBER.finditer(text)]


def test_record_is_a_claude_code_run_on_one_model(record):
    assert record["backend"] == "claude-code"
    assert len(record["calls"]) == len(record["trials"]) == 8
    assert {c["model"] for c in record["calls"]} == {record["model"]}
    assert all(set(c["models"]) == {record["model"]} for c in record["calls"])
    assert all(c["subtype"] == "success" and not c["is_error"] for c in record["calls"])


def test_usage_and_cost_totals_add_up(record):
    calls = record["calls"]
    for key, total in record["usage"].items():
        assert total == sum(c["usage"][key] for c in calls), key
    assert record["api_equivalent_cost_usd"] == pytest.approx(
        sum(c["api_equivalent_cost_usd"] for c in calls)
    )


def test_replaying_the_replies_reproduces_the_run(record, replay):
    model, outcome = replay
    assert outcome.stopped_because == record["stopped_because"]
    assert outcome.rejected == record["rejected_before_training"]
    assert dict(outcome.baseline) == record["baseline"]
    got = [(t.trial, dict(t.change), t.decision, t.metrics["sharpe"]) for t in outcome.table]
    want = [(t["trial"], t["change"], t["decision"], t["sharpe"]) for t in record["trials"]]
    assert got == want


def test_the_model_was_shown_exactly_the_recorded_prompts(record, replay):
    model, _ = replay
    system = prompt.system_prompt()
    for (sent_system, messages), call in zip(model.requests, record["calls"], strict=True):
        assert sent_system == system
        assert render(messages) == call["prompt"]


def _tolerance(token):
    decimals = len(token.split(".")[1]) if "." in token and "e" not in token.lower() else 0
    return 0.5 * 10**-decimals if decimals else 1e-12


def _derived(user_prompt):
    """Arithmetic a diagnosis may report: the change in Sharpe, or in drawdown, between two trials in
    the table ("+0.041"), and the ratio of two learning rates in the prompt ("a 10x range")."""
    lines = [line for line in user_prompt.splitlines() if re.match(r"\d{3}\t", line)]
    rows = list(csv.reader(lines, delimiter="\t"))
    out = set()
    for column in (3, 4):  # sharpe, drawdown: differences within one column only
        values = [float(r[column]) for r in rows]
        out |= {abs(a - b) for a, b in product(values, repeat=2)}
    # Learning rates are the only values below 1e-3 in a prompt; the starting one (1e-5) appears only
    # in the text of earlier diagnoses, which is part of the prompt too.
    rates = [abs(float(n)) for n in numbers(user_prompt) if 0 < abs(float(n)) < 1e-3]
    return out | {a / b for a, b in product(rates, repeat=2)}


def test_every_number_in_a_diagnosis_was_in_front_of_the_model(record):
    protocol = prompt.system_prompt()
    shown_by_protocol = {abs(float(n)) for n in numbers(protocol)}
    unexplained = {}
    for i, (call, trial) in enumerate(zip(record["calls"], record["trials"], strict=True), 1):
        shown = {abs(float(n)) for n in numbers(call["prompt"])} | shown_by_protocol
        derived = _derived(call["prompt"])
        for token in numbers(trial["diagnosis"]):
            v, tol = abs(float(token)), _tolerance(token)
            if any(abs(v - s) <= max(tol, 1e-9 * s) for s in shown):
                continue
            if any(abs(v - d) <= tol for d in derived):
                continue
            unexplained.setdefault(i, []).append(token)
    assert unexplained == {}


@pytest.mark.parametrize("invented", [" Entropy was 0.37.", " KL reached 0.083.", " Sharpe moved by 0.25."])
def test_the_number_check_catches_an_invented_number(record, invented):
    altered = json.loads(json.dumps(record))
    altered["trials"][2]["diagnosis"] += invented
    with pytest.raises(AssertionError):
        test_every_number_in_a_diagnosis_was_in_front_of_the_model(altered)
