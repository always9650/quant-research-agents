"""Claude through the Claude Code CLI (``claude -p``), drawing on a Claude subscription instead of
API credits.

This is a second way to reach the same model as :class:`hpo.model.AnthropicModel`, not a
replacement for it. The two paths differ in what the model is sent and how the reply is held to the
schema; ``hpo/README.md`` lists the differences with their sources. In short:

* The protocol replaces Claude Code's system prompt (``--system-prompt-file``), but Claude Code
  still adds its own lines: an opening sentence, an environment block and account context.
* ``--json-schema`` makes Claude Code give the model a ``StructuredOutput`` tool and check its input
  against the schema; it is not the API's constrained decoding. :mod:`hpo.proposal` checks the reply
  either way.
* Built-in tools are off (``--tools ""``), customisations are off (``--safe-mode``), no MCP server is
  loaded, and each call runs in a new empty directory, so the model sees only the numbers sent here.
* Each call is a new session: the conversation (a step, or a step with refused replies) is written
  out as one prompt, so a run depends on nothing saved on the machine.
* ``total_cost_usd`` is Claude Code's estimate at API list prices. A subscription is not charged by
  it, so it is kept as ``api_equivalent_cost_usd``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hpo.model import DEFAULT_MODEL, MODEL_ENV, Message, ModelError, Usage
from hpo.proposal import PROPOSAL_SCHEMA

CLI = "claude"
BACKEND = "claude-code"
DEFAULT_TIMEOUT_S = 600.0
BILLING = (
    "Claude subscription through Claude Code (claude -p); api_equivalent_cost_usd is Claude Code's "
    "estimate at API list prices, not what was charged"
)
# With -p, Claude Code uses an API key whenever one is in the environment, which would bill the API.
API_KEY_VARS = frozenset({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"})
# Variables a parent Claude Code session sets (CLAUDE_EFFORT, CLAUDECODE, session ids). Inherited,
# they would make the child part of that session; the two kept here are login and config location.
PARENT_SESSION_PREFIXES = ("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_EFFORT", "CLAUDE_PID", "CLAUDE_AGENT_SDK")
KEEP_VARS = frozenset({"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR"})
FIXED_FLAGS = (
    "--output-format", "json",
    "--tools", "",  # no built-in tool: no file, shell or web access
    "--safe-mode",  # no CLAUDE.md, hooks, plugins, skills, MCP servers or other customisations
    "--strict-mcp-config",  # and no MCP server from any configuration file
    "--disable-slash-commands",
    "--no-session-persistence",  # nothing is saved, nothing can be resumed
)  # fmt: skip


@dataclass(frozen=True)
class Completed:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[Sequence[str], str, Path, Mapping[str, str], float], Completed]


def run_subprocess(
    argv: Sequence[str], stdin: str, cwd: Path, env: Mapping[str, str], timeout: float
) -> Completed:
    """Run ``argv`` without a shell, feeding ``stdin``; raises what :func:`subprocess.run` raises."""
    done = subprocess.run(
        list(argv), input=stdin, cwd=cwd, env=dict(env), capture_output=True, text=True,
        timeout=timeout, check=False,
    )  # fmt: skip
    return Completed(done.returncode, done.stdout, done.stderr)


def child_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The environment for ``claude``: no API key and nothing from a parent Claude Code session."""

    def keep(name: str) -> bool:
        if name in KEEP_VARS:
            return True
        return name not in API_KEY_VARS and not name.startswith(PARENT_SESSION_PREFIXES)

    return {k: v for k, v in environ.items() if keep(k)}


def render(messages: Sequence[Message]) -> str:
    """One prompt for a new session. A single message is sent as it is; a retry spells out the
    conversation, so the model sees its refused reply and the reasons, as it would through the API."""
    if not messages:
        raise ModelError("no messages to send")
    if len(messages) == 1:
        return str(messages[0]["content"])
    labels = {"user": "Message", "assistant": "Your previous reply"}
    parts = [f"### {labels.get(m['role'], m['role'])}\n{m['content']}" for m in messages]
    return "This step so far, in order. Answer the last message.\n\n" + "\n\n".join(parts)


class ClaudeCodeModel:
    """The :class:`hpo.model.Model` interface over ``claude -p``; ``runner`` is injectable for tests."""

    backend = BACKEND
    billing = BILLING

    def __init__(
        self,
        runner: Runner | None = None,
        model: str | None = None,
        effort: str = "high",
        timeout: float = DEFAULT_TIMEOUT_S,
        cli: str = CLI,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        if runner is None:
            if shutil.which(cli) is None:
                raise ModelError(_not_found(cli))
            runner = run_subprocess
        self.runner = runner
        self.cli = cli
        self.model = model or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
        self.effort = effort
        self.timeout = timeout
        self.environ = dict(os.environ if environ is None else environ)
        # Totals and one record per call; replaced, never changed in place.
        self.usage = Usage()
        self.api_equivalent_cost_usd = 0.0
        self.calls: tuple[dict[str, Any], ...] = ()

    def argv(self, system_file: Path) -> list[str]:
        return [
            self.cli, "-p", *FIXED_FLAGS,
            "--model", self.model,
            "--effort", self.effort,
            "--json-schema", json.dumps(PROPOSAL_SCHEMA),
            "--system-prompt-file", str(system_file),
        ]  # fmt: skip

    def complete(self, system: str, messages: Sequence[Message]) -> str:
        prompt = render(messages)
        with tempfile.TemporaryDirectory(prefix="hpo-claude-code-") as root:
            system_file = Path(root) / "system.md"
            system_file.write_text(system, encoding="utf-8")
            work = Path(root) / "work"  # the model's working directory: empty
            work.mkdir()
            done = self._run(self.argv(system_file), prompt, work)
        data = _decode(done)
        self._record(messages, data)
        if data.get("is_error"):
            raise ModelError(_error_text(data, done))
        reply = _reply(data)
        if not reply:
            raise ModelError(f"no reply in the result (subtype={data.get('subtype')})")
        return reply

    def _run(self, argv: list[str], prompt: str, work: Path) -> Completed:
        try:
            return self.runner(argv, prompt, work, child_env(self.environ), self.timeout)
        except FileNotFoundError as exc:
            raise ModelError(_not_found(self.cli)) from exc
        except subprocess.TimeoutExpired as exc:
            raise ModelError(f"claude -p timed out after {self.timeout:g} s") from exc
        except OSError as exc:
            raise ModelError(f"could not start {self.cli}: {exc}") from exc

    def _record(self, messages: Sequence[Message], data: Mapping[str, Any]) -> None:
        usage = SimpleNamespace(**(data.get("usage") or {}))
        cost = data.get("total_cost_usd")
        self.usage = self.usage.plus(usage)
        self.api_equivalent_cost_usd += float(cost or 0.0)
        model_usage = data.get("modelUsage") or {}
        record = {
            "backend": BACKEND,
            "model": _answering_model(model_usage),
            "models": {name: _model_line(u) for name, u in model_usage.items()},
            "stop_reason": data.get("stop_reason"),
            "subtype": data.get("subtype"),
            "is_error": bool(data.get("is_error")),
            "num_turns": data.get("num_turns"),
            "usage": asdict(Usage().plus(usage)),
            "api_equivalent_cost_usd": cost,
            "prompt": render(messages) if messages else "",  # exactly what went to the CLI
            "reply": _reply(data),
        }
        self.calls = (*self.calls, record)


def _decode(done: Completed) -> Mapping[str, Any]:
    try:
        data = json.loads(done.stdout)
    except ValueError as exc:
        if done.returncode != 0:
            raise ModelError(f"claude -p exited {done.returncode}: {_tail(done.stderr)}") from exc
        raise ModelError(f"claude -p output is not JSON: {_tail(done.stdout)}") from exc
    if not isinstance(data, dict):
        raise ModelError("claude -p output is not a result object")
    return data


def _reply(data: Mapping[str, Any]) -> str:
    structured = data.get("structured_output")
    if structured is not None:
        return json.dumps(structured)
    return str(data.get("result") or "")


def _answering_model(model_usage: Mapping[str, Any]) -> str | None:
    """The model that wrote the answer: the one with the most output tokens. Claude Code also makes
    small calls on another model (seen in ``modelUsage``), which are kept but not the answer."""
    if not model_usage:
        return None
    return max(model_usage, key=lambda name: int((model_usage[name] or {}).get("outputTokens") or 0))


def _model_line(u: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens", "costUSD")
    return {k: u.get(k) for k in keys if k in u}


def _error_text(data: Mapping[str, Any], done: Completed) -> str:
    detail = data.get("result") or _tail(done.stderr) or "no detail"
    status = data.get("api_error_status")
    return f"claude -p failed ({data.get('subtype')}, api status {status}): {detail}"


def _not_found(cli: str) -> str:
    return f"{cli} not found: install Claude Code and log in with a subscription (check: {cli} auth status)"


def _tail(text: str, limit: int = 500) -> str:
    return text.strip()[-limit:]
