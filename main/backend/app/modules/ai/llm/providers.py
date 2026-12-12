"""Concrete providers: ``none`` (default), ``openai_compatible`` (OpenAI, vLLM, LM Studio, llama.cpp server, Azure-style
gateways …) and ``ollama`` (native /api/chat). Plain httpx, no vendor SDKs, retries with backoff on 429/5xx/timeouts.
API keys are only ever sent in the Authorization header and never logged."""
from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

from .base import ChatMessage, LLMError, LLMProvider, LLMResult, LLMUnavailable, ToolCall, ToolSpec

log = logging.getLogger("ai.llm")


class NoneProvider(LLMProvider):
    name = "none"
    model = ""
    available = False

    def chat(self, messages, **kw) -> LLMResult:  # noqa: ANN001
        raise LLMUnavailable("No LLM provider configured (ai.provider = none) — deterministic mode")

    def describe(self) -> dict[str, Any]:
        return {"provider": "none", "model": "", "available": False, "mode": "deterministic"}


def _msg_to_openai(m: ChatMessage) -> dict[str, Any]:
    d: dict[str, Any] = {"role": m.role}
    if m.content is not None:
        d["content"] = m.content
    if m.tool_calls:
        d["tool_calls"] = [
            {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
            for tc in m.tool_calls
        ]
        d.setdefault("content", None)
    if m.tool_call_id:
        d["tool_call_id"] = m.tool_call_id
    if m.name:
        d["name"] = m.name
    return d


class _HttpProvider(LLMProvider):
    available = True

    def __init__(self, base_url: str, model: str, api_key: str = "", temperature: float = 0.1,
                 timeout: float = 60.0, retries: int = 2, transport: httpx.BaseTransport | None = None):
        self.base_url = (base_url or "").rstrip("/")
        self.model = model
        self._api_key = api_key or ""
        self.temperature = temperature
        self.timeout = timeout
        self.retries = retries
        self._transport = transport

    # -- plumbing -------------------------------------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self._api_key:
            h["Authorization"] = f"Bearer {self._api_key}"
        return h

    def _post(self, path: str, body: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        if not self.base_url:
            raise LLMUnavailable("ai.base_url is not configured")
        url = f"{self.base_url}{path}"
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                with httpx.Client(timeout=timeout or self.timeout, transport=self._transport) as c:
                    r = c.post(url, json=body, headers=self._headers())
                if r.status_code in (429, 500, 502, 503, 504) and attempt < self.retries:
                    time.sleep(min(2 ** attempt * 0.5, 4))
                    last = LLMError(f"HTTP {r.status_code}")
                    continue
                if r.status_code >= 400:
                    raise LLMError(f"HTTP {r.status_code} from LLM endpoint: {r.text[:300]}")
                return r.json()
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = e
                if attempt < self.retries:
                    time.sleep(min(2 ** attempt * 0.5, 4))
                    continue
                raise LLMError(f"LLM endpoint unreachable: {type(e).__name__}: {e}") from e
            except ValueError as e:  # bad JSON
                raise LLMError(f"LLM endpoint returned invalid JSON: {e}") from e
        raise LLMError(f"LLM call failed: {last}")

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "model": self.model, "available": bool(self.base_url and self.model), "base_url": self.base_url}

    def test_connection(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            res = self.chat([ChatMessage("user", "Reply with the single word: pong")], max_tokens=8, temperature=0, purpose="connection_test")
            return {"ok": True, "provider": self.name, "model": res.model or self.model,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "reply": res.text[:60]}
        except LLMError as e:
            return {"ok": False, "provider": self.name, "model": self.model, "detail": str(e)[:300]}


class OpenAICompatProvider(_HttpProvider):
    """POST {base_url}/chat/completions  (base_url normally ends in /v1)."""

    name = "openai_compatible"

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None, json_mode=False, timeout=None, purpose="chat") -> LLMResult:  # noqa: ANN001
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [_msg_to_openai(m) for m in messages],
            "temperature": self.temperature if temperature is None else temperature,
        }
        if max_tokens:
            body["max_tokens"] = max_tokens
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}} for t in tools]
            body["tool_choice"] = "auto"
        t0 = time.perf_counter()
        data = self._post("/chat/completions", body, timeout)
        try:
            ch = data["choices"][0]
            msg = ch["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"unexpected LLM response shape: {str(data)[:200]}") from e
        calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {"_raw": fn.get("arguments")}
            calls.append(ToolCall(id=tc.get("id") or f"call_{len(calls)}", name=fn.get("name", ""), arguments=args))
        usage = data.get("usage") or {}
        return LLMResult(
            text=(msg.get("content") or ""), tool_calls=calls, model=data.get("model") or self.model,
            tokens_in=usage.get("prompt_tokens"), tokens_out=usage.get("completion_tokens"),
            latency_ms=(time.perf_counter() - t0) * 1000, raw=None, finish_reason=ch.get("finish_reason"),
        )

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        if not texts:
            return []
        try:
            data = self._post("/embeddings", {"model": self.model, "input": texts})
            return [d["embedding"] for d in sorted(data["data"], key=lambda d: d.get("index", 0))]
        except (LLMError, KeyError, TypeError):
            return None  # no embedding endpoint → callers fall back to BM25 only


class OllamaProvider(_HttpProvider):
    """Ollama native API: POST {base_url}/api/chat  (base_url e.g. http://localhost:11434)."""

    name = "ollama"

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None, json_mode=False, timeout=None, purpose="chat") -> LLMResult:  # noqa: ANN001
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content or ""} for m in messages],
            "stream": False,
            "options": {"temperature": self.temperature if temperature is None else temperature},
        }
        if max_tokens:
            body["options"]["num_predict"] = max_tokens
        if json_mode:
            body["format"] = "json"
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}} for t in tools]
        t0 = time.perf_counter()
        data = self._post("/api/chat", body, timeout)
        msg = data.get("message") or {}
        calls = [
            ToolCall(id=f"call_{i}", name=(tc.get("function") or {}).get("name", ""), arguments=(tc.get("function") or {}).get("arguments") or {})
            for i, tc in enumerate(msg.get("tool_calls") or [])
        ]
        return LLMResult(
            text=msg.get("content") or "", tool_calls=calls, model=data.get("model") or self.model,
            tokens_in=data.get("prompt_eval_count"), tokens_out=data.get("eval_count"),
            latency_ms=(time.perf_counter() - t0) * 1000, finish_reason=data.get("done_reason"),
        )

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        if not texts:
            return []
        try:
            data = self._post("/api/embed", {"model": self.model, "input": texts})
            return data["embeddings"]
        except (LLMError, KeyError, TypeError):
            return None
