"""Resolve the active provider from `app_settings` (+ env fallbacks) and wrap it with per-call auditing.

    from app.modules.ai.llm import get_provider
    llm = get_provider()
    if llm.available:
        text = llm.complete("…", purpose="nlq_sql")

Settings (docs/05 §5): ai.provider = none | openai_compatible | ollama · ai.base_url · ai.model · ai.temperature ·
ai.api_key (secret; env LLM_API_KEY is used when the setting is empty). `get_provider()` never raises and never
blocks startup — misconfiguration yields the `none` provider with a reason in `describe()`.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from typing import Any

from app.core import settings_service as ss

from .base import ChatMessage, LLMError, LLMProvider, LLMResult, LLMUnavailable, ToolSpec
from .providers import NoneProvider, OllamaProvider, OpenAICompatProvider

log = logging.getLogger("ai.llm")

_lock = threading.Lock()
_override: LLMProvider | None = None  # tests / programmatic injection
_cache: tuple[tuple, LLMProvider] | None = None


class AuditedProvider(LLMProvider):
    """Delegates to a real provider and records one `llm_calls` row per call (prompt HASH only)."""

    def __init__(self, inner: LLMProvider):
        self.inner = inner
        self.name = inner.name
        self.model = inner.model
        self.available = inner.available

    def chat(self, messages: list[ChatMessage], *, tools: list[ToolSpec] | None = None, purpose: str = "chat", **kw: Any) -> LLMResult:
        h = hashlib.sha256("\n".join(f"{m.role}:{m.content or ''}" for m in messages).encode()).hexdigest()
        t0 = time.perf_counter()
        try:
            res = self.inner.chat(messages, tools=tools, purpose=purpose, **kw)
            _audit(self, purpose, h, (time.perf_counter() - t0) * 1000, "ok", None, res.tokens_in, res.tokens_out)
            return res
        except LLMError as e:
            _audit(self, purpose, h, (time.perf_counter() - t0) * 1000, "error", str(e), None, None)
            raise

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        return self.inner.embed(texts)

    def test_connection(self) -> dict[str, Any]:
        return self.inner.test_connection()

    def describe(self) -> dict[str, Any]:
        return self.inner.describe()


def _audit(p: LLMProvider, purpose: str, h: str, ms: float, status: str, err: str | None, tin, tout) -> None:
    try:
        from app.core.db import session_scope
        from app.modules.ai.models import LlmCall

        with session_scope() as db:
            db.add(LlmCall(provider=p.name, model=p.model, purpose=purpose, prompt_hash=h, latency_ms=round(ms, 1),
                           status=status, error=(err or "")[:500] or None, tokens_in=tin, tokens_out=tout))
    except Exception:  # auditing must never break an AI feature
        log.debug("llm audit failed", exc_info=True)


def set_provider_override(p: LLMProvider | None) -> None:
    """Force a provider (tests, or an embedding application). Pass None to return to settings-driven resolution."""
    global _override
    with _lock:
        _override = p


def get_provider() -> LLMProvider:
    global _cache
    with _lock:
        if _override is not None:
            return _override
    kind = str(ss.get_setting("ai.provider", "none") or "none").lower()
    if kind not in ("openai_compatible", "ollama"):
        return NoneProvider()
    base = str(ss.get_setting("ai.base_url", "") or "")
    model = str(ss.get_setting("ai.model", "") or "")
    key = str(ss.get_setting("ai.api_key", "") or os.environ.get("LLM_API_KEY", ""))
    temp = float(ss.get_setting("ai.temperature", 0.1) or 0.1)
    if not base or not model:
        return NoneProvider()  # incomplete configuration → deterministic mode
    sig = (kind, base, model, key, temp)
    with _lock:
        if _cache and _cache[0] == sig:
            return _cache[1]
        cls = OllamaProvider if kind == "ollama" else OpenAICompatProvider
        p: LLMProvider = AuditedProvider(cls(base, model, key, temp))
        _cache = (sig, p)
        return p


def mode_label(p: LLMProvider | None = None) -> str:
    p = p or get_provider()
    return f"LLM: {p.model}" if p.available else "Deterministic engine"
