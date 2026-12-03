"""Contract test for ``AnthropicModel`` against the real Anthropic SDK, without the network.

The other tests give ``AnthropicModel`` a fake client, so they cannot tell whether the SDK accepts
the arguments ``_create`` passes (``betas``, ``fallbacks``, ``output_config``). Here the real SDK
builds and sends the request to an in-process HTTP transport, which records it and answers with a
canned reply. Skipped unless the ``llm`` extra is installed (``uv sync --extra llm``); CI runs it in
its own job.
"""

import json

import pytest

anthropic = pytest.importorskip("anthropic")
httpx = pytest.importorskip("httpx2")  # the HTTP client the SDK is built on

from hpo.model import AnthropicModel, ModelError  # noqa: E402

REPLY = {"diagnosis": "entropy 0.30", "change": {"learning_rate": 1e-4}, "stop": False, "reason": "r"}


def _message(stop_reason="end_turn", text=None):
    text = json.dumps(REPLY) if text is None else text
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


def _model(answer):
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json=answer)

    client = anthropic.Anthropic(
        api_key="test-key", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    return AnthropicModel(client=client, model="claude-opus-5-5"), sent


def test_the_sdk_accepts_and_sends_every_argument_create_passes():
    model, sent = _model(_message())
    reply = model.complete("the protocol", [{"role": "user", "content": "state"}])
    assert json.loads(reply) == REPLY
    (request,) = sent
    body = json.loads(request.content)
    assert request.url.path == "/v1/messages"
    assert "server-side-fallback-2026-07-01" in request.headers["anthropic-beta"]
    assert body["fallbacks"] == "default"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["output_config"]["effort"] == "high"
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert model.usage.summary()  # the SDK's usage object was read


def test_a_refusal_from_the_sdk_is_a_model_error():
    model, _ = _model(_message(stop_reason="refusal", text=""))
    with pytest.raises(ModelError, match="declined"):
        model.complete("the protocol", [{"role": "user", "content": "state"}])
