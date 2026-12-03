"""ClaudeCodeModel: the hpo model behind the Claude Code CLI. No test here starts ``claude``; the
runner is injected, and the default runner is exercised with a Python one-liner instead."""

import json
import subprocess
import sys

import pytest

from hpo import claude_code, loop
from hpo.claude_code import ClaudeCodeModel, Completed, child_env, render
from hpo.model import ModelError
from hpo.proposal import PROPOSAL_SCHEMA
from hpo.trainer import SimulatedTrainer

STOP = json.dumps(
    {
        "diagnosis": "entropy 0.30 and kl 0.010 are flat",
        "change": {},
        "stop": True,
        "reason": "every region looks mapped, time for the hold-out",
    }
)


def result(structured=None, **overrides):
    """A ``claude -p --output-format json`` result, shaped like the CLI's real output."""
    data = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "api_error_status": None,
        "stop_reason": "tool_use",
        "terminal_reason": "completed",
        "num_turns": 2,
        "result": json.dumps(structured) if structured is not None else "",
        "total_cost_usd": 0.02,
        "usage": {
            "input_tokens": 3,
            "output_tokens": 300,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 4000,
        },
        "modelUsage": {
            "claude-haiku-5-5": {"inputTokens": 1189, "outputTokens": 17, "costUSD": 0.0001},
            "claude-opus-5-5": {"inputTokens": 3, "outputTokens": 300, "costUSD": 0.0199},
        },
    }
    if structured is not None:
        data["structured_output"] = structured
    return {**data, **overrides}


class FakeRunner:
    """Records each call and answers with prepared results (dicts become JSON on stdout)."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    def __call__(self, argv, stdin, cwd, env, timeout):
        self.calls.append(
            {
                "argv": list(argv),
                "stdin": stdin,
                "cwd": cwd,
                "env": dict(env),
                "timeout": timeout,
                "cwd_entries": sorted(p.name for p in cwd.iterdir()),
                "system": _system_text(argv),
            }
        )
        out = self.outputs.pop(0)
        if isinstance(out, BaseException):
            raise out
        if isinstance(out, Completed):
            return out
        return Completed(0, json.dumps(out), "")


def _system_text(argv):
    path = argv[argv.index("--system-prompt-file") + 1]
    with open(path, encoding="utf-8") as f:
        return f.read()


def model(*outputs, **kwargs):
    runner = FakeRunner(*outputs)
    return ClaudeCodeModel(runner=runner, environ={"PATH": "/usr/bin"}, **kwargs), runner


# ── the command line ───────────────────────────────────────────────────────
def test_argv_turns_off_tools_and_local_configuration(monkeypatch):
    monkeypatch.delenv("HPO_MODEL", raising=False)
    m, runner = model(result(json.loads(STOP)))
    m.complete("the protocol", [{"role": "user", "content": "step 1"}])
    call = runner.calls[0]
    argv = call["argv"]
    assert argv[:2] == ["claude", "-p"]
    flags = dict(zip(argv, argv[1:], strict=False))
    assert flags["--tools"] == "" and flags["--output-format"] == "json"
    assert flags["--model"] == "claude-opus-5-5" and flags["--effort"] == "high"
    assert json.loads(flags["--json-schema"]) == PROPOSAL_SCHEMA
    for flag in (
        "--safe-mode",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
    ):
        assert flag in argv
    # the system prompt replaces Claude Code's default, from a file outside the empty working dir
    assert "--append-system-prompt" not in argv and call["system"] == "the protocol"
    assert call["cwd_entries"] == [] and call["stdin"] == "step 1"
    # nothing the model is shown travels as an argument that could be read as an option
    assert "step 1" not in argv and "the protocol" not in argv
    assert call["timeout"] == claude_code.DEFAULT_TIMEOUT_S


def test_model_and_effort_can_be_set(monkeypatch):
    monkeypatch.setenv("HPO_MODEL", "claude-sonnet-5-5")
    m, runner = model(result(json.loads(STOP)), effort="max", timeout=30)
    m.complete("p", [{"role": "user", "content": "u"}])
    flags = dict(zip(runner.calls[0]["argv"], runner.calls[0]["argv"][1:], strict=False))
    assert flags["--model"] == "claude-sonnet-5-5" and flags["--effort"] == "max"
    assert runner.calls[0]["timeout"] == 30


def test_child_env_drops_api_keys_and_the_parent_session():
    environ = {
        "PATH": "/usr/bin",
        "HOME": "/home/u",
        "ANTHROPIC_API_KEY": "k",
        "ANTHROPIC_AUTH_TOKEN": "t",
        "CLAUDECODE": "1",
        "CLAUDE_EFFORT": "low",
        "CLAUDE_CODE_SESSION_ID": "s",
        "CLAUDE_CODE_OAUTH_TOKEN": "o",
        "CLAUDE_CONFIG_DIR": "/c",
    }
    env = child_env(environ)
    assert env == {
        "PATH": "/usr/bin",
        "HOME": "/home/u",
        "CLAUDE_CODE_OAUTH_TOKEN": "o",
        "CLAUDE_CONFIG_DIR": "/c",
    }
    assert "ANTHROPIC_API_KEY" in environ  # the input is not changed


def test_render_keeps_one_turn_as_is_and_spells_out_a_retry():
    assert render([{"role": "user", "content": "step"}]) == "step"
    text = render(
        [
            {"role": "user", "content": "step"},
            {"role": "assistant", "content": '{"change": {"a": 1, "b": 2}}'},
            {"role": "user", "content": "That proposal breaks the protocol"},
        ]
    )
    assert text.index("step") < text.index('{"change"') < text.index("breaks the protocol")
    assert "your previous reply" in text.lower()
    with pytest.raises(ModelError, match="no messages"):
        render([])


# ── replies, usage and the record ──────────────────────────────────────────
def test_reply_is_the_structured_output_and_each_call_is_recorded():
    m, _ = model(result(json.loads(STOP)), result(json.loads(STOP)))
    reply = m.complete("p", [{"role": "user", "content": "step 1"}])
    assert json.loads(reply) == json.loads(STOP)
    m.complete("p", [{"role": "user", "content": "step 2"}])
    assert m.usage.calls == 2 and m.usage.cache_creation_input_tokens == 8000 and m.usage.output_tokens == 600
    first = m.calls[0]
    assert first["backend"] == "claude-code" and first["prompt"] == "step 1"
    assert json.loads(first["reply"]) == json.loads(STOP)
    # the model id comes from the reply (the model that wrote the answer), not from the request
    assert first["model"] == "claude-opus-5-5"
    assert set(first["models"]) == {"claude-haiku-5-5", "claude-opus-5-5"}
    assert first["stop_reason"] == "tool_use" and first["num_turns"] == 2
    assert first["api_equivalent_cost_usd"] == pytest.approx(0.02)
    assert m.api_equivalent_cost_usd == pytest.approx(0.04)
    assert "not what was charged" in m.billing


def test_a_retry_records_the_whole_prompt_the_cli_was_sent():
    m, _ = model(result(json.loads(STOP)))
    messages = [
        {"role": "user", "content": "step 1"},
        {"role": "assistant", "content": '{"change": {"a": 1, "b": 2}}'},
        {"role": "user", "content": "That proposal breaks the protocol"},
    ]
    m.complete("p", messages)
    assert m.calls[0]["prompt"] == render(messages)
    assert "step 1" in m.calls[0]["prompt"] and "breaks the protocol" in m.calls[0]["prompt"]


def test_without_structured_output_the_text_result_goes_to_the_checks():
    m, _ = model(result(None, result="not json at all"))
    assert m.complete("p", [{"role": "user", "content": "u"}]) == "not json at all"


@pytest.mark.parametrize(
    "output, fragment",
    [
        (
            result(None, is_error=True, api_error_status=404, result="issue with the selected model"),
            "selected model",
        ),
        (
            result(None, is_error=True, subtype="error_max_structured_output_retries", result=""),
            "error_max_structured_output_retries",
        ),
        (result(None, result=""), "no reply"),
        (Completed(1, "", "boom on stderr"), "boom on stderr"),
        (Completed(0, "{not json", ""), "not JSON"),
        (Completed(0, "[1, 2]", ""), "not a result object"),
        (FileNotFoundError("claude"), "install Claude Code"),
        (subprocess.TimeoutExpired(["claude"], 5), "timed out"),
        (PermissionError("denied"), "could not start"),
    ],
)
def test_unusable_runs_raise_model_error(output, fragment):
    m, _ = model(output)
    with pytest.raises(ModelError, match=fragment):
        m.complete("p", [{"role": "user", "content": "u"}])


def test_a_failed_call_is_still_recorded():
    m, _ = model(result(None, is_error=True, api_error_status=529, result="overloaded"))
    with pytest.raises(ModelError):
        m.complete("p", [{"role": "user", "content": "u"}])
    assert m.usage.calls == 1 and m.calls[0]["is_error"] is True


def test_missing_cli_is_reported_when_the_model_is_built(monkeypatch):
    monkeypatch.setattr(claude_code.shutil, "which", lambda name: None)
    with pytest.raises(ModelError, match="install Claude Code"):
        ClaudeCodeModel()
    monkeypatch.setattr(claude_code.shutil, "which", lambda name: "/bin/" + name)
    assert ClaudeCodeModel().cli == "claude"


def test_default_runner_runs_a_process_without_a_shell(tmp_path):
    code = "import os, sys; print(sys.stdin.read() + '|' + os.getcwd() + '|' + os.environ.get('ONLY', ''))"
    done = claude_code.run_subprocess([sys.executable, "-c", code], "in", tmp_path, {"ONLY": "x"}, 30)
    stdout = done.stdout.strip()
    assert done.returncode == 0 and stdout.startswith("in|") and stdout.endswith("|x")
    assert stdout.split("|")[1].endswith(tmp_path.name)


# ── the loop with this backend ─────────────────────────────────────────────
def test_loop_runs_and_writes_the_backend_into_the_transcript(tmp_path, monkeypatch, capsys):
    m, _ = model(result(json.loads(STOP)))
    seen = {}

    def build(replies, backend):
        seen["backend"] = backend
        return m

    monkeypatch.setattr(loop, "_build_model", build)
    out = tmp_path / "run.json"
    assert loop.main(["--backend", "claude-code", "--trials", "2", "--transcript", str(out)]) == 0
    data = json.loads(out.read_text())
    assert seen["backend"] == "claude-code"
    assert data["backend"] == "claude-code" and data["model"] == "claude-opus-5-5"
    assert data["stopped_because"] == "model_stop" and data["calls"][0]["backend"] == "claude-code"
    assert data["api_equivalent_cost_usd"] == pytest.approx(0.02) and "subscription" in data["billing"]
    assert "api-equivalent" in capsys.readouterr().out


def test_build_model_picks_the_backend(monkeypatch):
    monkeypatch.setattr(claude_code.shutil, "which", lambda name: "/bin/" + name)
    assert isinstance(loop._build_model(None, "claude-code"), ClaudeCodeModel)
    with pytest.raises(SystemExit):
        loop.main(["--backend", "claude-code", "--replies", "x.json"])


def test_loop_end_to_end_with_a_retry_through_the_cli():
    two = {
        "diagnosis": "kl 0.010 is low and entropy 0.30 is flat",
        "change": {"learning_rate": 1e-4, "clip_range": 0.3},
        "stop": False,
        "reason": "move both to see whether updates are too small",
    }
    m, runner = model(result(two), result(json.loads(STOP)))
    outcome = loop.run(m, SimulatedTrainer(), trials=3)
    assert outcome.rejected == 1 and outcome.stopped_because == "model_stop"
    retry_prompt = runner.calls[1]["stdin"]
    assert "one parameter per step" in retry_prompt and '"clip_range": 0.3' in retry_prompt
