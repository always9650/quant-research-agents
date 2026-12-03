import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpo import compare as cmp
from hpo import loop, prompt, proposal
from hpo.model import AnthropicModel, ModelError, RecordedModel
from hpo.space import PPO_SPACE
from hpo.trainer import BASE_PARAMS, RunResult, SimulatedTrainer
from hpo.trials import Trial, append, best, next_trial_id, saturated_regions, to_tsv

REPLIES = Path(__file__).parents[2] / "examples" / "hpo_replies.json"
BASE = {"sharpe": 0.5, "sortino": 0.6, "drawdown": 0.3, "winrate": 0.45}


def reply(change, stop=False, diagnosis="entropy 0.30, kl 0.010, explained variance 0.45", reason=None):
    return json.dumps(
        {
            "diagnosis": diagnosis,
            "change": change,
            "stop": stop,
            "reason": reason or "tests whether this parameter is the bottleneck",
        }
    )


# ── compare ────────────────────────────────────────────────────────────────
def test_compare_matches_the_published_formula():
    cand = {"sharpe": 0.6, "sortino": 0.66, "drawdown": 0.27, "winrate": 0.45}
    result = cmp.compare(BASE, cand, noise_floor=0.10)
    # 0.4*0.2 + 0.3*0.1 + 0.2*0.1 + 0.1*0 = 0.13
    assert result.improvement == pytest.approx(0.13)
    assert result.decision == "keep"
    assert cmp.compare(BASE, cand, noise_floor=0.2).decision == "noise"
    assert cmp.compare(BASE, {**BASE, "sharpe": 0.4}).decision == "refine"


def test_compare_needs_positive_sharpe_to_keep_and_floors_the_noise():
    cand = {"sharpe": 0.49, "sortino": 1.2, "drawdown": 0.1, "winrate": 0.6}
    assert cmp.compare(BASE, cand).decision == "noise"  # big gain elsewhere, Sharpe down
    assert cmp.compare(BASE, BASE, noise_floor=0.0).threshold == cmp.MIN_NOISE_FLOOR
    # near-zero baseline is divided by EPS, not by ~0
    assert cmp.standardized_delta(0.001, 0.051) == pytest.approx(1.0)
    with pytest.raises(ValueError, match="sharpe"):
        cmp.compare({}, {})


def test_compare_refuses_a_missing_metric_instead_of_dropping_its_term():
    # Without drawdown, a candidate that wiped out the account would lose its drawdown penalty
    without_drawdown = {k: v for k, v in BASE.items() if k != "drawdown"}
    with pytest.raises(ValueError, match="missing: drawdown"):
        cmp.compare(BASE, without_drawdown)
    with pytest.raises(ValueError, match="missing: sortino, winrate"):
        cmp.compare({"sharpe": 1.0, "drawdown": 0.2}, BASE)


def test_compare_cli(tmp_path, capsys):
    (tmp_path / "b.json").write_text(json.dumps(BASE))
    (tmp_path / "c.json").write_text(json.dumps({**BASE, "sharpe": 0.8}))
    assert cmp.main(["--baseline", str(tmp_path / "b.json"), "--candidate", str(tmp_path / "c.json")]) == 0
    assert capsys.readouterr().out.startswith("keep")
    assert (
        cmp.main(["--baseline", str(tmp_path / "b.json"), "--candidate", str(tmp_path / "c.json"), "--json"])
        == 0
    )
    assert json.loads(capsys.readouterr().out)["decision"] == "keep"
    (tmp_path / "bool.json").write_text(json.dumps({**BASE, "winrate": True}))
    assert cmp.main(["--baseline", str(tmp_path / "b.json"), "--candidate", str(tmp_path / "bool.json")]) == 2
    assert "expected a JSON object" in capsys.readouterr().err
    (tmp_path / "bad.json").write_text("[1]")
    assert cmp.main(["--baseline", str(tmp_path / "bad.json"), "--candidate", str(tmp_path / "c.json")]) == 2
    assert "expected a JSON object" in capsys.readouterr().err


# ── proposal rules ─────────────────────────────────────────────────────────
def problems(text, saturated=frozenset()):
    return proposal.check(proposal.parse(text), BASE_PARAMS, PPO_SPACE, saturated)


def test_valid_single_and_coupled_changes():
    assert problems(reply({"learning_rate": 1e-4})) == []
    assert problems(reply({"batch_size": 2048, "n_steps": 16384})) == []
    assert problems(reply({}, stop=True)) == []


@pytest.mark.parametrize(
    "change, fragment",
    [
        ({"learning_rate": 1e-4, "ent_coef": 0.02}, "one parameter per step"),
        ({"learning_rate": 1e-2}, "outside"),
        ({"batch_size": 3000}, "not one of"),
        ({"learning_rate": 1e-5}, "already"),
        ({"momentum": 0.9}, "not a tunable parameter"),
        ({}, "change is empty"),
        ({"learning_rate": float("nan")}, "not a finite number"),
        ({"learning_rate": True}, "not a finite number"),
    ],
)
def test_rule_breaking_changes_are_refused(change, fragment):
    assert any(fragment in p for p in problems(reply(change))), problems(reply(change))


def test_saturated_regions_short_text_and_stop_with_change():
    assert any("saturated" in p for p in problems(reply({"learning_rate": 1e-4}), frozenset({"A"})))
    assert any("diagnosis" in p for p in problems(reply({"learning_rate": 1e-4}, diagnosis="ok")))
    assert any("reason" in p for p in problems(reply({"learning_rate": 1e-4}, reason="x")))
    assert any("empty change" in p for p in problems(reply({"learning_rate": 1e-4}, stop=True)))


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("not json", "not JSON"),
        ("[]", "JSON object"),
        ('{"change": {}}', "missing field"),
        (reply({})[:-1] + ', "extra": 1}', "unknown field"),
        ('{"diagnosis": "d", "change": [], "reason": "r", "stop": false}', "change must be an object"),
        ('{"diagnosis": "d", "change": {}, "reason": "r", "stop": "no"}', "stop must be"),
        (
            '{"diagnosis": ["entropy 0.30, kl 0.010"], "change": {}, "reason": "r", "stop": true}',
            "diagnosis must be a string",
        ),
    ],
)
def test_malformed_replies(text, fragment):
    with pytest.raises(proposal.InvalidProposal, match=fragment):
        proposal.parse(text)


# ── trial table ────────────────────────────────────────────────────────────
def trial(n, decision, region="A"):
    return Trial(n, {}, {}, {"sharpe": 0.1, "drawdown": 0.2}, decision, "d", "r", (region,))


def test_saturation_needs_three_non_crash_misses_in_a_row():
    table = (trial(1, "refine"), trial(2, "crash"), trial(3, "noise"))
    assert saturated_regions(table, PPO_SPACE) == frozenset()
    table = append(table, trial(4, "refine"))
    assert saturated_regions(table, PPO_SPACE) == {"A"}
    table = append(table, trial(5, "keep"))
    assert saturated_regions(table, PPO_SPACE) == frozenset()
    assert best(table).trial == 5 and next_trial_id(table) == 6 and next_trial_id(()) == 1


def test_trial_table_is_append_only_and_validated():
    with pytest.raises(ValueError, match="does not follow"):
        append((trial(2, "keep"),), trial(2, "keep"))
    with pytest.raises(ValueError, match="decision"):
        trial(1, "great")
    assert to_tsv((trial(1, "keep"),)).splitlines()[1].startswith("001\t{}")


# ── model adapters ─────────────────────────────────────────────────────────
def test_recorded_model_replays_and_runs_out():
    model = RecordedModel(["a"])
    assert model.complete("s", [{"role": "user", "content": "u"}]) == "a"
    with pytest.raises(ModelError, match="only 1"):
        model.complete("s", [])


class FakeClient:
    def __init__(self, response):
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.response = response

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def response(stop_reason="end_turn", text='{"x": 1}'):
    content = [SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)] if text else []
    return SimpleNamespace(stop_reason=stop_reason, content=content)


def test_anthropic_adapter_sends_schema_cache_and_fallbacks(monkeypatch):
    monkeypatch.delenv("HPO_MODEL", raising=False)
    client = FakeClient(response())
    assert AnthropicModel(client).complete("protocol", [{"role": "user", "content": "u"}]) == '{"x": 1}'
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["fallbacks"] == "default"
    assert call["output_config"]["format"]["schema"] is proposal.PROPOSAL_SCHEMA
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    monkeypatch.setenv("HPO_MODEL", "other-model")
    assert AnthropicModel(FakeClient(response())).model == "other-model"


@pytest.mark.parametrize(
    "stop, text, fragment",
    [("refusal", "x", "declined"), ("max_tokens", "x", "cut off"), ("end_turn", "", "no text")],
)
def test_anthropic_adapter_raises_on_unusable_replies(stop, text, fragment):
    with pytest.raises(ModelError, match=fragment):
        AnthropicModel(FakeClient(response(stop, text))).complete("p", [])


# ── the loop ───────────────────────────────────────────────────────────────
def test_demo_run_end_to_end():
    model = RecordedModel.from_file(REPLIES)
    outcome = loop.run(model, SimulatedTrainer(), trials=10)
    assert [t.decision for t in outcome.table] == ["crash", "keep", "noise", "noise", "refine"]
    assert outcome.stopped_because == "model_stop" and outcome.rejected == 1
    assert outcome.baseline["learning_rate"] == pytest.approx(1e-4)
    # the refused two-parameter proposal went back to the model with the reason, and was not trained
    retry = model.requests[2][1]
    assert retry[-1]["role"] == "user" and "one parameter per step" in retry[-1]["content"]
    assert all(len(t.change) == 1 for t in outcome.table)
    # every step sees the protocol as its system prompt and the table so far
    assert all(system == prompt.system_prompt() for system, _ in model.requests)


def test_refused_proposals_are_kept_and_printed(capsys):
    model = RecordedModel.from_file(REPLIES)
    outcome = loop.run(model, SimulatedTrainer(), trials=10)
    (refusal,) = outcome.refusals
    assert refusal.before_trial == 2
    assert dict(refusal.change) == {"learning_rate": 1e-4, "clip_range": 0.15}
    assert any("one parameter per step" in p for p in refusal.problems)
    loop._print_outcome(model, outcome)
    out = capsys.readouterr().out
    assert "refused before 002: learning_rate=0.0001, clip_range=0.15" in out
    assert "one parameter per step" in out
    # printed in the order it happened: after trial 001, before trial 002
    lines = out.splitlines()
    refused = next(i for i, line in enumerate(lines) if line.startswith("refused before 002"))
    assert lines[refused - 1].startswith("001 ") and lines[refused + 1].startswith("002 ")
    # the start comes first; the start and the final baseline are labelled, not both called "baseline"
    assert lines[0].startswith("start: ")
    assert "start: learning_rate=1e-05," in out
    assert "final baseline (last keep): learning_rate=0.0001," in out
    assert dict(outcome.start) == dict(BASE_PARAMS)
    record = loop.transcript(model, outcome)
    assert record["refused"] == [
        {
            "before_trial": 2,
            "change": {"learning_rate": 1e-4, "clip_range": 0.15},
            "problems": list(refusal.problems),
        }
    ]
    assert "002\t" in model.requests[-1][1][0]["content"]


def test_loop_stops_after_repeated_invalid_proposals_and_on_budget():
    bad = reply({"learning_rate": 1e-4, "ent_coef": 0.02})
    outcome = loop.run(RecordedModel([bad] * 3), SimulatedTrainer(), trials=5, max_retries=2)
    assert outcome.stopped_because == "invalid_proposals" and outcome.rejected == 3 and outcome.table == ()
    outcome = loop.run(RecordedModel([reply({"learning_rate": 1e-4})]), SimulatedTrainer(), trials=1)
    assert outcome.stopped_because == "budget" and len(outcome.table) == 1


class FlatTrainer:
    """Every run scores the same, so every step is noise and regions saturate."""

    def train(self, params):
        return RunResult({"sharpe": 0.5, "sortino": 0.6, "drawdown": 0.3, "winrate": 0.45}, {}, False)


def test_loop_stops_when_every_region_is_saturated():
    steps = [("learning_rate", v) for v in (2e-5, 3e-5, 4e-5)] + [
        ("batch_size", v) for v in (512, 2048, 4096)
    ]
    steps += [("gamma", v) for v in (0.95, 0.97, 0.98)] + [("ent_coef", v) for v in (0.02, 0.03, 0.04)]
    steps += [("vf_coef", v) for v in (0.3, 0.75, 1.0)]
    model = RecordedModel([reply({k: v}) for k, v in steps])
    outcome = loop.run(model, FlatTrainer(), trials=50)
    assert outcome.stopped_because == "all_saturated" and len(outcome.table) == 15
    assert "A, B, C, D" in model.requests[-1][1][0]["content"]


def test_loop_cli(capsys, tmp_path):
    assert loop.main(["--replies", str(REPLIES), "--trials", "8"]) == 0
    out = capsys.readouterr().out
    assert "002  learning_rate=0.0001" in out and "stopped: model_stop" in out
    assert loop.main(["--replies", str(tmp_path / "missing.json")]) == 2
    with pytest.raises(SystemExit):
        loop.main(["--replies", str(REPLIES), "--trials", "0"])


def test_anthropic_adapter_wraps_api_errors():
    class Boom(Exception):
        pass

    client = FakeClient(None)
    client.beta.messages.create = lambda **_: (_ for _ in ()).throw(Boom("503"))
    model = AnthropicModel(client)
    model._api_errors = (Boom,)
    with pytest.raises(ModelError, match="API call failed: 503"):
        model.complete("p", [])


# Review r6: a crashed configuration was trained again and again.
def test_loop_refuses_to_train_a_configuration_twice():
    crash = reply({"learning_rate": 3e-4})
    lower = reply({"learning_rate": 1e-4})
    model = RecordedModel([crash, crash, lower])
    outcome = loop.run(model, SimulatedTrainer(), trials=2, max_retries=2)
    assert [t.decision for t in outcome.table][:2] == ["crash", "keep"]
    assert outcome.rejected == 1
    assert "already trained" in model.requests[2][1][-1]["content"]


def test_check_refuses_the_starting_configuration_and_known_trials():
    p = proposal.parse(reply({"learning_rate": 1e-4}))
    tried = [{**BASE_PARAMS, "learning_rate": 1e-4}]
    assert any("already trained" in x for x in proposal.check(p, BASE_PARAMS, PPO_SPACE, frozenset(), tried))
    assert proposal.check(p, BASE_PARAMS, PPO_SPACE, frozenset(), [dict(BASE_PARAMS)]) == []
    # Moving back to the starting value is a change from the current trial, but a repeat of trial 0.
    current = {**BASE_PARAMS, "learning_rate": 1e-4}
    back = proposal.parse(reply({"learning_rate": BASE_PARAMS["learning_rate"]}))
    problems = proposal.check(back, current, PPO_SPACE, frozenset(), [dict(BASE_PARAMS), current])
    assert any("already trained" in x for x in problems)


def test_param_needs_a_range_or_choices():
    from hpo.space import Param

    bad_cases = (
        dict(),
        dict(low=1.0, high=1.0),
        dict(low=0.1, high=0.2, choices=(1.0,)),
        dict(low=0.1, choices=(1.0,)),
        dict(high=0.2, choices=(1.0,)),
        dict(low=0.1),
        dict(high=0.2),
    )
    for bad in bad_cases:
        with pytest.raises(ValueError, match="either low < high or choices"):
            Param("x", **bad)


# ── usage and transcript (r6 review: the adapter dropped the API's token counts) ──
def test_usage_adds_responses_and_treats_missing_fields_as_zero():
    from hpo.model import Usage

    first = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=None)
    second = SimpleNamespace(
        input_tokens=10, output_tokens=5, cache_read_input_tokens=900, cache_creation_input_tokens=0
    )
    total = Usage().plus(first).plus(second).plus(None)
    assert (total.calls, total.input_tokens, total.output_tokens, total.cache_read_input_tokens) == (
        3,
        110,
        25,
        900,
    )
    assert "cache hit 89% of prompt tokens" in total.summary()
    assert "cache hit 0%" in Usage().summary()


def test_anthropic_adapter_records_each_call_and_its_usage():
    usage = SimpleNamespace(
        input_tokens=50, output_tokens=7, cache_read_input_tokens=4000, cache_creation_input_tokens=0
    )
    reply_obj = SimpleNamespace(**vars(response()), usage=usage, model="claude-opus-5-5")
    model = AnthropicModel(FakeClient(reply_obj))
    model.complete("p", [{"role": "user", "content": "step 1"}])
    model.complete("p", [{"role": "user", "content": "step 2"}])
    assert model.usage.calls == 2 and model.usage.cache_read_input_tokens == 8000
    assert [c["prompt"] for c in model.calls] == ["step 1", "step 2"]
    assert model.calls[0]["reply"] == '{"x": 1}' and model.calls[0]["usage"]["output_tokens"] == 7
    # a refusal is still recorded: it was billed
    refused = AnthropicModel(FakeClient(SimpleNamespace(**vars(response("refusal", "")), usage=usage)))
    with pytest.raises(ModelError):
        refused.complete("p", [])
    assert refused.usage.calls == 1 and refused.calls[0]["stop_reason"] == "refusal"


def test_loop_writes_a_transcript(tmp_path, capsys):
    out = tmp_path / "run.json"
    assert loop.main(["--replies", str(REPLIES), "--trials", "8", "--transcript", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["model"] == "RecordedModel" and data["usage"] is None and data["calls"] == []
    assert [t["decision"] for t in data["trials"]] == ["crash", "keep", "noise", "noise", "refine"]
    assert data["rejected_before_training"] == 1 and all(t["diagnosis"] for t in data["trials"])
    assert "transcript:" in capsys.readouterr().out
    assert loop.main(["--replies", str(REPLIES), "--transcript", str(tmp_path / "missing" / "x.json")]) == 2


def test_transcript_of_an_api_run_carries_calls_and_usage():
    usage = SimpleNamespace(input_tokens=1, output_tokens=1)
    model = AnthropicModel(
        FakeClient(SimpleNamespace(**vars(response(text=reply({}, stop=True))), usage=usage))
    )
    data = loop.transcript(model, loop.run(model, SimulatedTrainer(), trials=3))
    assert data["model"] == "claude-opus-5-5" and data["effort"] == "high"
    assert data["stopped_because"] == "model_stop" and data["usage"]["calls"] == 1 and len(data["calls"]) == 1


def test_a_failed_api_run_still_writes_the_calls_it_paid_for(tmp_path, monkeypatch, capsys):
    usage = SimpleNamespace(input_tokens=3, output_tokens=2)
    model = AnthropicModel(FakeClient(SimpleNamespace(**vars(response("max_tokens", "x")), usage=usage)))
    monkeypatch.setattr(loop, "_build_model", lambda replies, backend: model)
    out = tmp_path / "run.json"
    assert loop.main(["--trials", "2", "--transcript", str(out)]) == 2
    data = json.loads(out.read_text())
    assert "cut off" in data["error"] and data["usage"]["calls"] == 1 and data["trials"] == []
    assert "cut off" in capsys.readouterr().err


def test_missing_anthropic_package_is_a_model_error_with_the_fix(monkeypatch, capsys):
    import sys

    monkeypatch.setitem(sys.modules, "anthropic", None)  # makes `import anthropic` raise ImportError
    with pytest.raises(ModelError, match="uv sync --extra llm"):
        AnthropicModel()
    assert loop.main(["--trials", "1"]) == 2
    assert "uv sync --extra llm" in capsys.readouterr().err
