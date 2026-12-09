from __future__ import annotations

import json

import httpx
import pytest

from decant.distill import (
    OllamaBadJsonError,
    OllamaTimeoutError,
    OllamaUnavailableError,
    build_prompt,
    distill,
    openai_base_url,
    truncate,
)


def _valid_chat_response() -> dict:
    return {
        "message": {
            "content": json.dumps(
                {
                    "answer": "Yes.",
                    "page_topic": "A page about things.",
                    "findings": [],
                }
            )
        }
    }


@pytest.mark.asyncio
async def test_distill_happy_path():
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json=_valid_chat_response())
    )
    async with httpx.AsyncClient(transport=transport) as client:
        result, ms, trunc = await distill(
            client, "http://x", "qwen3:32b", "Q?", "md", timeout_s=10
        )
    assert result.answer == "Yes."
    assert result.page_topic == "A page about things."
    assert result.findings == []
    assert ms >= 0
    assert trunc is False


@pytest.mark.asyncio
async def test_distill_sends_format_schema():
    captured: dict = {}

    def handler(req):
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json=_valid_chat_response())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await distill(client, "http://x", "qwen3:32b", "Q?", "md", timeout_s=10)
    assert captured["body"]["format"]["type"] == "object"
    assert "answer" in captured["body"]["format"]["properties"]
    assert captured["body"]["stream"] is False


@pytest.mark.asyncio
async def test_distill_retries_once_on_bad_json_then_raises():
    calls = 0

    def handler(req):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"message": {"content": "not-json"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OllamaBadJsonError):
            await distill(client, "http://x", "q", "Q?", "md", timeout_s=10)
    assert calls == 2  # one initial attempt + one retry


@pytest.mark.asyncio
async def test_distill_recovers_on_retry():
    calls = 0

    def handler(req):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"message": {"content": "not-json"}})
        return httpx.Response(200, json=_valid_chat_response())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result, _, _ = await distill(
            client, "http://x", "q", "Q?", "md", timeout_s=10
        )
    assert result.answer == "Yes."
    assert calls == 2


@pytest.mark.asyncio
async def test_distill_unavailable_on_connect_error():
    def handler(req):
        raise httpx.ConnectError("nope")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OllamaUnavailableError):
            await distill(client, "http://x", "q", "Q?", "md", timeout_s=10)


@pytest.mark.asyncio
async def test_distill_timeout():
    def handler(req):
        raise httpx.ReadTimeout("slow")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OllamaTimeoutError):
            await distill(client, "http://x", "q", "Q?", "md", timeout_s=10)


@pytest.mark.asyncio
async def test_distill_unavailable_on_4xx():
    def handler(req):
        return httpx.Response(503, text="down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OllamaUnavailableError):
            await distill(client, "http://x", "q", "Q?", "md", timeout_s=10)


def test_truncate_passthrough():
    md = "abc"
    out, trunc = truncate(md, limit=10)
    assert out == "abc"
    assert trunc is False


def test_truncate_cuts():
    out, trunc = truncate("a" * 100, limit=10)
    assert len(out) == 10
    assert trunc is True


def test_build_prompt_includes_question_and_markdown():
    p = build_prompt("How many?", "this is the page")
    assert "How many?" in p
    assert "this is the page" in p
    assert "verbatim" in p.lower()


def test_build_prompt_terse_drops_quote_schema_field():
    """Terse prompt must not advertise a `quote` field in the schema example —
    that's the field we're asking the model NOT to produce."""
    p = build_prompt("How many?", "this is the page", terse=True)
    assert "How many?" in p
    assert "this is the page" in p
    assert '"quote"' not in p


def _valid_terse_chat_response() -> dict:
    return {
        "message": {
            "content": json.dumps(
                {
                    "answer": "Yes.",
                    "page_topic": "A page about things.",
                    "findings": [{"context": "Intro", "relevance": "high"}],
                }
            )
        }
    }


@pytest.mark.asyncio
async def test_distill_terse_uses_terse_schema():
    captured: dict = {}

    def handler(req):
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json=_valid_terse_chat_response())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await distill(
            client, "http://x", "qwen3:32b", "Q?", "md", timeout_s=10, terse=True
        )
    schema_text = json.dumps(captured["body"]["format"])
    assert "quote" not in schema_text


@pytest.mark.asyncio
async def test_distill_terse_returns_terse_result():
    from decant.models import TerseDistillResult

    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json=_valid_terse_chat_response())
    )
    async with httpx.AsyncClient(transport=transport) as client:
        result, _, _ = await distill(
            client, "http://x", "qwen3:32b", "Q?", "md", timeout_s=10, terse=True
        )
    assert isinstance(result, TerseDistillResult)
    assert result.findings[0].context == "Intro"
    assert not hasattr(result.findings[0], "quote")


# ---------------------------------------------------------------------------
# provider="openai" (OpenAI-compatible servers: oMLX, LM Studio, vLLM, ...)
# ---------------------------------------------------------------------------


def _openai_response(content: str) -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


_VALID_JSON = json.dumps(
    {"answer": "Yes.", "page_topic": "A page about things.", "findings": []}
)


@pytest.mark.parametrize(
    "host,expected",
    [
        ("http://localhost:8000", "http://localhost:8000/v1"),
        ("http://localhost:8000/", "http://localhost:8000/v1"),
        ("http://localhost:8000/v1", "http://localhost:8000/v1"),
        ("http://localhost:8000/v1/", "http://localhost:8000/v1"),
    ],
)
def test_openai_base_url_normalizes(host, expected):
    assert openai_base_url(host) == expected


@pytest.mark.asyncio
async def test_distill_openai_request_shape():
    captured: dict = {}

    def handler(req):
        captured["url"] = str(req.url)
        captured["headers"] = req.headers
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json=_openai_response(_VALID_JSON))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result, _, _ = await distill(
            client,
            "http://localhost:8000/v1",
            "Qwen3-8B-4bit",
            "Q?",
            "md",
            timeout_s=10,
            provider="openai",
            api_key="sk-local",
        )
    assert result.answer == "Yes."
    assert captured["url"] == "http://localhost:8000/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer sk-local"
    body = captured["body"]
    assert "format" not in body
    assert body["stream"] is False
    rf = body["response_format"]
    assert rf["type"] == "json_schema"
    assert "answer" in rf["json_schema"]["schema"]["properties"]


@pytest.mark.asyncio
async def test_distill_openai_no_auth_header_without_key():
    captured: dict = {}

    def handler(req):
        captured["headers"] = req.headers
        return httpx.Response(200, json=_openai_response(_VALID_JSON))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await distill(
            client, "http://x", "m", "Q?", "md", timeout_s=10, provider="openai"
        )
    assert "authorization" not in captured["headers"]


@pytest.mark.asyncio
async def test_distill_openai_strips_leading_think_block():
    content = "<think>\nreasoning here\n</think>\n\n" + _VALID_JSON
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json=_openai_response(content))
    )
    async with httpx.AsyncClient(transport=transport) as client:
        result, _, _ = await distill(
            client, "http://x", "m", "Q?", "md", timeout_s=10, provider="openai"
        )
    assert result.answer == "Yes."


@pytest.mark.asyncio
async def test_distill_openai_terse_schema_has_no_quote():
    captured: dict = {}
    terse = json.dumps(
        {
            "answer": "Yes.",
            "page_topic": "t",
            "findings": [{"context": "Intro", "relevance": "high"}],
        }
    )

    def handler(req):
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json=_openai_response(terse))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await distill(
            client,
            "http://x",
            "m",
            "Q?",
            "md",
            timeout_s=10,
            terse=True,
            provider="openai",
        )
    assert "quote" not in json.dumps(captured["body"]["response_format"])


@pytest.mark.asyncio
async def test_distill_openai_bad_json_retries_then_raises():
    calls = 0

    def handler(req):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_openai_response("not-json"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OllamaBadJsonError):
            await distill(
                client, "http://x", "m", "Q?", "md", timeout_s=10, provider="openai"
            )
    assert calls == 2


@pytest.mark.asyncio
async def test_distill_openai_unavailable_on_401():
    transport = httpx.MockTransport(
        lambda req: httpx.Response(401, json={"error": "bad key"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(OllamaUnavailableError):
            await distill(
                client, "http://x", "m", "Q?", "md", timeout_s=10, provider="openai"
            )
