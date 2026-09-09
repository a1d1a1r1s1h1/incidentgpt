"""Provider-agnostic LLM interface (ADR-006).

The engine talks to this protocol, never to a vendor SDK directly, so
adding OpenAI or a local model later is a new adapter rather than a
rewrite of the reasoning logic. Provider comparison is Phase 2 work;
what matters now is that the seam exists and the engine sits behind it.

FakeProvider is not a mock of the SDK -- it implements the same
protocol with scripted turns, which is what lets the engine's tool
loop, guardrails, and retry path be tested deterministically without
spending money on every test run.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

DEFAULT_MODEL = "claude-opus-5"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ProviderResponse:
    """One assistant turn, normalized across providers."""

    tool_calls: list[ToolCall] = field(default_factory=list)
    text: str = ""
    stop_reason: str | None = None
    raw: Any = None
    usage: dict[str, Any] = field(default_factory=dict)


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ProviderResponse: ...


class ClaudeProvider:
    """Anthropic Messages API adapter."""

    name = "anthropic"

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        max_tokens: int = 8000,
        effort: str = "high",
        client: Any = None,
    ) -> None:
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            import anthropic

            # Zero-arg: resolves ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN,
            # or an `ant auth login` profile.
            self._client = anthropic.Anthropic()
        return self._client

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ProviderResponse:
        response = self._get_client().messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=messages,
            tools=tools,
            # Weighing competing hypotheses against conflicting evidence is
            # exactly the kind of work adaptive thinking is for.
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
        )

        tool_calls = [
            ToolCall(id=block.id, name=block.name, arguments=dict(block.input))
            for block in response.content
            if getattr(block, "type", None) == "tool_use"
        ]
        text = "".join(
            block.text for block in response.content if getattr(block, "type", None) == "text"
        )
        usage = {}
        if getattr(response, "usage", None) is not None:
            usage = {
                "input_tokens": getattr(response.usage, "input_tokens", None),
                "output_tokens": getattr(response.usage, "output_tokens", None),
            }

        return ProviderResponse(
            tool_calls=tool_calls,
            text=text,
            stop_reason=response.stop_reason,
            raw=response,
            usage=usage,
        )


class FakeProvider:
    """Replays scripted turns. Used to test the engine's control flow."""

    name = "fake"

    def __init__(self, turns: list[ProviderResponse], model: str = "fake-model") -> None:
        self._turns = list(turns)
        self.model = model
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ProviderResponse:
        self.calls.append({"system": system, "messages": list(messages), "tools": tools})
        if not self._turns:
            raise AssertionError("FakeProvider ran out of scripted turns")
        return self._turns.pop(0)
