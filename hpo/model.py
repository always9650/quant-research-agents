"""The model behind the loop: one interface, a recorded implementation for tests and the demo, and an
adapter for the Anthropic API.

The loop never imports an SDK. It calls :meth:`Model.complete` with the system prompt and the
conversation so far and gets text back, which keeps the agent logic testable without network or
credentials. :class:`AnthropicModel` is the adapter for the API. It is covered by tests with a
fake client only and has never run against the API (the one recorded run went through Claude
Code; see ``hpo/README.md``). The ``anthropic`` package is an optional dependency (the ``llm``
extra: ``uv run --extra llm python -m hpo.loop``), and is imported only when the adapter is built.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from hpo.proposal import PROPOSAL_SCHEMA

Message = dict[str, Any]
DEFAULT_MODEL = "claude-opus-5-5"
MODEL_ENV = "HPO_MODEL"


@dataclass(frozen=True)
class Usage:
    """Token counts summed over calls, as the API reports them in ``response.usage``."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def plus(self, usage: Any) -> Usage:
        """A new total with one response's ``usage`` added (missing or null fields count as 0)."""

        def get(name: str) -> int:
            return int(getattr(usage, name, 0) or 0)

        return Usage(
            self.calls + 1,
            self.input_tokens + get("input_tokens"),
            self.output_tokens + get("output_tokens"),
            self.cache_read_input_tokens + get("cache_read_input_tokens"),
            self.cache_creation_input_tokens + get("cache_creation_input_tokens"),
        )

    def summary(self) -> str:
        prompt_tokens = self.input_tokens + self.cache_read_input_tokens + self.cache_creation_input_tokens
        hit = self.cache_read_input_tokens / prompt_tokens if prompt_tokens else 0.0
        return (
            f"{self.calls} calls; input {self.input_tokens}, cache read {self.cache_read_input_tokens}, "
            f"cache write {self.cache_creation_input_tokens}, output {self.output_tokens} tokens; "
            f"cache hit {hit:.0%} of prompt tokens"
        )


class ModelError(RuntimeError):
    """The model could not produce a reply (refusal, truncation, API failure)."""


class Model(Protocol):
    def complete(self, system: str, messages: Sequence[Message]) -> str: ...


@dataclass
class RecordedModel:
    """Replays prepared replies in order and keeps every request it was sent, for assertions."""

    replies: Sequence[str]
    requests: list[tuple[str, tuple[Message, ...]]] = field(default_factory=list)

    @staticmethod
    def from_file(path: Path) -> RecordedModel:
        data = json.loads(path.read_text(encoding="utf-8"))
        return RecordedModel([r if isinstance(r, str) else json.dumps(r) for r in data["replies"]])

    def complete(self, system: str, messages: Sequence[Message]) -> str:
        if len(self.requests) >= len(self.replies):
            raise ModelError(f"recorded model has only {len(self.replies)} replies")
        self.requests.append((system, tuple(messages)))
        return self.replies[len(self.requests) - 1]


class AnthropicModel:
    """Claude through the Messages API, with the reply constrained to :data:`PROPOSAL_SCHEMA`.

    * Structured output (``output_config.format``) makes the server return JSON of the proposal's
      shape; :mod:`hpo.proposal` still checks the rules, which a schema cannot express.
    * The protocol is the system prompt and is marked for caching: it is the same on every step.
    * Server-side fallbacks (``fallbacks="default"``) re-run a refused request on a fallback model;
      a refusal that survives them, or a truncated reply, raises :class:`ModelError`.
    """

    backend = "api"
    billing = "Anthropic API, per token"

    def __init__(self, client: Any = None, model: str | None = None, effort: str = "high") -> None:
        self._api_errors: tuple[type[BaseException], ...] = ()
        if client is None:
            try:
                import anthropic  # optional dependency, imported only for the real adapter
            except ImportError as exc:
                raise ModelError(
                    "the anthropic package is not installed: run `uv sync --extra llm`, "
                    "or pass --replies to replay recorded replies"
                ) from exc

            client = anthropic.Anthropic()
            # The SDK already retries 408/409/429/5xx and connection errors; what reaches here failed.
            self._api_errors = (anthropic.APIError,)
        self.client = client
        self.model = model or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
        self.effort = effort
        # Totals and one record per call, for the run's transcript. Replaced, never appended to in place.
        self.usage = Usage()
        self.calls: tuple[dict[str, Any], ...] = ()

    def complete(self, system: str, messages: Sequence[Message]) -> str:
        try:
            response = self._create(system, messages)
        except self._api_errors as exc:
            raise ModelError(f"API call failed: {exc}") from exc
        self._record(messages, response)
        if response.stop_reason == "refusal":
            raise ModelError("the model declined the request")
        if response.stop_reason == "max_tokens":
            raise ModelError("the reply was cut off at max_tokens")
        texts = [b.text for b in response.content if getattr(b, "type", None) == "text"]
        if not texts:
            raise ModelError(f"no text in the reply (stop_reason={response.stop_reason})")
        return texts[0]

    def _record(self, messages: Sequence[Message], response: Any) -> None:
        usage = getattr(response, "usage", None)
        self.usage = self.usage.plus(usage)
        texts = [b.text for b in response.content if getattr(b, "type", None) == "text"]
        record = {
            "model": getattr(response, "model", self.model),  # differs from the request after a fallback
            "stop_reason": response.stop_reason,
            "usage": asdict(Usage().plus(usage)),
            "prompt": messages[-1]["content"] if messages else "",
            "reply": texts[0] if texts else "",
        }
        self.calls = (*self.calls, record)

    def _create(self, system: str, messages: Sequence[Message]) -> Any:
        return self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=list(messages),
            output_config={
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": PROPOSAL_SCHEMA},
            },
        )
