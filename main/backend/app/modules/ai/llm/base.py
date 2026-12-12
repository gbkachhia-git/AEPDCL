"""Provider-neutral LLM types and interface.

Every AI feature must have a deterministic path: callers check ``provider.available`` (False for the ``none`` provider)
and fall back. ``LLMUnavailable`` is raised when a call is attempted on an unavailable provider; any other provider
failure raises ``LLMError``. Nothing here may be required for the application to start.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


class LLMError(RuntimeError):
    """The provider was reachable/configured but the call failed (HTTP error, bad payload, timeout …)."""


class LLMUnavailable(LLMError):
    """No provider is configured (``ai.provider = none``) or its configuration is incomplete."""


@dataclass
class ChatMessage:
    role: str  # system | user | assistant | tool
    content: str | None = None
    tool_calls: list["ToolCall"] | None = None  # assistant → tools
    tool_call_id: str | None = None  # tool result → which call
    name: str | None = None


@dataclass
class ToolSpec:
    """JSON-schema described tool (OpenAI "function" format)."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: float = 0.0
    raw: dict[str, Any] | None = None
    finish_reason: str | None = None


class LLMProvider(ABC):
    name: str = "none"
    model: str = ""
    available: bool = False

    @abstractmethod
    def chat(
        self,
        messages: list[ChatMessage],
        *,
        tools: list[ToolSpec] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        timeout: float | None = None,
        purpose: str = "chat",
    ) -> LLMResult: ...

    def complete(self, prompt: str, *, system: str | None = None, **kw: Any) -> str:
        msgs = ([ChatMessage("system", system)] if system else []) + [ChatMessage("user", prompt)]
        return self.chat(msgs, **kw).text

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        """Return one vector per text, or None when the provider has no embedding endpoint."""
        return None

    def test_connection(self) -> dict[str, Any]:
        """Cheap round-trip used by `/ai/llm/test`; never raises."""
        return {"ok": False, "provider": self.name, "model": self.model, "detail": "no provider configured"}

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "model": self.model, "available": self.available}
