from __future__ import annotations

import re
import time

import httpx
from pydantic import ValidationError

from decant.models import DistillResult, TerseDistillResult

MAX_MARKDOWN_CHARS = 80_000

_PROMPT_TEMPLATE = """\
You are extracting information from a web page to help answer a research question.

QUESTION:
{question}

PAGE CONTENT (markdown):
---
{markdown}
---

Return ONLY a JSON object with this exact schema:

{{
  "answer": "<direct answer to the question in 1-3 sentences, or null if the page does not answer it>",
  "page_topic": "<one sentence describing what this page is about>",
  "findings": [
    {{
      "quote": "<verbatim text from the page, up to 200 words per quote>",
      "context": "<the section heading or surrounding context>",
      "relevance": "high" | "medium" | "low"
    }}
  ]
}}

RULES:
- Quotes must be verbatim. Do not paraphrase, do not edit for length other than truncating with an ellipsis if needed.
- Maximum 8 findings.
- If the page does not answer the question, set "answer" to null. Still include up to 3 tangentially relevant findings if any exist.
- Do not invent content not present in the page.
- Output ONLY the JSON object. No commentary, no markdown fences.
"""

_TERSE_PROMPT_TEMPLATE = """\
You are extracting information from a web page to help answer a research question.

QUESTION:
{question}

PAGE CONTENT (markdown):
---
{markdown}
---

Return ONLY a JSON object with this exact schema:

{{
  "answer": "<direct answer to the question in 1-3 sentences, or null if the page does not answer it>",
  "page_topic": "<one sentence describing what this page is about>",
  "findings": [
    {{
      "context": "<the section heading or surrounding context where the supporting text lives>",
      "relevance": "high" | "medium" | "low"
    }}
  ]
}}

RULES:
- Answer concisely. Do not include source passages — the caller has opted out of verbatim quotes.
- Each finding points at WHERE on the page the answer is grounded (section/heading), not WHAT it says.
- Maximum 8 findings.
- If the page does not answer the question, set "answer" to null. Still include up to 3 tangentially relevant findings if any exist.
- Do not invent content not present in the page.
- Output ONLY the JSON object. No commentary, no markdown fences.
"""


class OllamaUnavailableError(Exception):
    """Could not reach the configured LLM host (Ollama or OpenAI-compatible)."""


class OllamaTimeoutError(Exception):
    """The chat request exceeded the configured timeout."""


class OllamaBadJsonError(Exception):
    """Model returned non-JSON or schema-incompatible JSON after one retry."""


def truncate(markdown: str, limit: int = MAX_MARKDOWN_CHARS) -> tuple[str, bool]:
    if len(markdown) <= limit:
        return markdown, False
    return markdown[:limit], True


def build_prompt(question: str, markdown: str, terse: bool = False) -> str:
    template = _TERSE_PROMPT_TEMPLATE if terse else _PROMPT_TEMPLATE
    return template.format(question=question, markdown=markdown)


_THINK_RE = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)


def openai_base_url(host: str) -> str:
    """Normalize an OpenAI-compatible host to its `/v1` base.

    Accepts `http://localhost:8000` or `http://localhost:8000/v1` (with or
    without a trailing slash) so users can paste whichever their server's
    docs show.
    """
    base = host.rstrip("/")
    return base if base.endswith("/v1") else f"{base}/v1"


def auth_headers(api_key: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def _build_request(
    provider: str, host: str, model: str, prompt: str, schema: dict
) -> tuple[str, dict]:
    messages = [{"role": "user", "content": prompt}]
    if provider == "openai":
        return f"{openai_base_url(host)}/chat/completions", {
            "model": model,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "distill_result", "schema": schema},
            },
            "stream": False,
        }
    return f"{host.rstrip('/')}/api/chat", {
        "model": model,
        "messages": messages,
        "format": schema,
        "stream": False,
    }


def _extract_content(provider: str, payload: dict) -> str:
    if provider == "openai":
        choices = payload.get("choices") or [{}]
        content = (choices[0].get("message") or {}).get("content") or ""
        # Some servers inline reasoning-model output as <think>...</think>
        # ahead of the JSON instead of splitting it into reasoning_content.
        return _THINK_RE.sub("", content, count=1)
    return payload.get("message", {}).get("content", "")


async def distill(
    client: httpx.AsyncClient,
    host: str,
    model: str,
    question: str,
    markdown: str,
    timeout_s: int,
    terse: bool = False,
    provider: str = "ollama",
    api_key: str | None = None,
) -> tuple[DistillResult | TerseDistillResult, int, bool]:
    """Ask the configured LLM for findings and validate the response schema.

    `provider="ollama"` POSTs to Ollama's native `/api/chat` with the schema in
    `format`. `provider="openai"` POSTs to `<host>/v1/chat/completions` with the
    schema in `response_format` (json_schema), for OpenAI-compatible servers.

    Returns (result, elapsed_ms, truncated). When terse=True, the response is
    constrained to TerseDistillResult (no verbatim quotes). Retries once on
    validation failure with the same payload, since (per spec) schema-
    constrained generation should make malformed JSON very rare.
    """
    md, truncated = truncate(markdown)
    result_cls = TerseDistillResult if terse else DistillResult
    url, body = _build_request(
        provider,
        host,
        model,
        build_prompt(question, md, terse),
        result_cls.model_json_schema(),
    )
    headers = auth_headers(api_key)

    start = time.monotonic()
    last_err: ValidationError | None = None
    for _ in range(2):
        try:
            r = await client.post(url, json=body, headers=headers, timeout=timeout_s)
        except httpx.TimeoutException as e:
            raise OllamaTimeoutError(str(e)) from e
        except httpx.HTTPError as e:
            raise OllamaUnavailableError(str(e)) from e

        if r.status_code >= 400:
            raise OllamaUnavailableError(f"HTTP {r.status_code}: {r.text[:200]}")

        try:
            content = _extract_content(provider, r.json())
        except ValueError as e:
            raise OllamaUnavailableError(f"non-JSON response from {url}: {e}") from e
        try:
            result = result_cls.model_validate_json(content)
            elapsed_ms = int((time.monotonic() - start) * 1000)
            return result, elapsed_ms, truncated
        except ValidationError as e:
            last_err = e
            continue

    raise OllamaBadJsonError(str(last_err))
