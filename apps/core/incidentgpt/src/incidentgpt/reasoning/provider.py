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

import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

DEFAULT_MODEL = "claude-opus-5"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b-instruct"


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


class OllamaProvider:
    """Local, self-hosted adapter -- talks to a locally running Ollama
    server rather than a paid API. Exists so the reasoning stage can be
    exercised (and, once trained, run a fine-tuned model) at zero cost
    and with no credentials, per ADR-006's provider-agnostic interface.

    `to_ollama_tools`/`to_ollama_messages`/`from_ollama_response` are
    staticmethods, not private, because translating between Anthropic's
    tool/content-block shape and Ollama's OpenAI-style /api/chat shape
    is the one thing this adapter does that is worth testing on its own
    -- independent of whether a server is actually running.

    Never sets a content-bearing `raw` on the response it returns. That
    is deliberate: `ReasoningEngine._assistant_content()` only falls
    back to reconstructing a provider-neutral turn (from `text` and
    `tool_calls`) when `raw.content` is absent, which is the same path
    FakeProvider relies on. Setting `raw` to Ollama's own response dict
    would break that -- the engine would try to treat an Ollama-shaped
    dict as if it were an Anthropic SDK object on the next turn.
    """

    name = "ollama"

    def __init__(
        self,
        model: str = DEFAULT_OLLAMA_MODEL,
        base_url: str = DEFAULT_OLLAMA_URL,
        client: httpx.Client | None = None,
        # Local inference on a laptop GPU is slow to cold-start (the
        # model has to load into VRAM) and can spill into slower mixed
        # CPU/GPU inference under memory pressure -- 15s like the
        # telemetry clients use would time out on the very first call.
        timeout_seconds: float = 300.0,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._client = client
        self._timeout_seconds = timeout_seconds

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self._timeout_seconds)
        return self._client

    @staticmethod
    def to_ollama_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool["input_schema"],
                },
            }
            for tool in tools
        ]

    @staticmethod
    def to_ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Anthropic content blocks in, Ollama's flat role-based
        messages out. A plain string `content` (the first user turn,
        built by prompt.build_user_message) already matches Ollama's
        shape and passes through untouched."""
        translated: list[dict[str, Any]] = []
        for message in messages:
            content = message.get("content")
            if isinstance(content, str):
                translated.append(message)
                continue

            role = message.get("role")
            blocks = content or []

            if role == "assistant":
                text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                tool_calls = [
                    {"id": b["id"], "function": {"name": b["name"], "arguments": b["input"]}}
                    for b in blocks
                    if b.get("type") == "tool_use"
                ]
                entry: dict[str, Any] = {"role": "assistant", "content": text}
                if tool_calls:
                    entry["tool_calls"] = tool_calls
                translated.append(entry)
                continue

            # A user turn carrying tool_result blocks. Ollama has no
            # single message that carries several tool results the way
            # Anthropic's does, so each block becomes its own
            # role="tool" message -- order preserved, since it is the
            # order the engine issued the lookups in.
            for block in blocks:
                if block.get("type") != "tool_result":
                    continue
                text = block.get("content", "")
                if block.get("is_error"):
                    text = f"ERROR: {text}"
                translated.append(
                    {"role": "tool", "tool_call_id": block.get("tool_use_id"), "content": text}
                )
        return translated

    @staticmethod
    def from_ollama_response(data: dict[str, Any]) -> ProviderResponse:
        message = data.get("message", {})
        tool_calls = [
            ToolCall(
                # Observed present in practice, but generated rather
                # than trusted blindly -- ToolCall.id is required, and
                # guardrails/the engine key off it to match a
                # tool_result back to its call.
                id=call.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                name=call["function"]["name"],
                arguments=call["function"].get("arguments") or {},
            )
            for call in message.get("tool_calls", [])
        ]
        return ProviderResponse(
            tool_calls=tool_calls,
            text=message.get("content", "") or "",
            stop_reason=data.get("done_reason"),
            raw=None,
            usage={
                "prompt_tokens": data.get("prompt_eval_count"),
                "completion_tokens": data.get("eval_count"),
            },
        )

    def complete(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ProviderResponse:
        payload = {
            "model": self.model,
            "stream": False,
            "messages": [{"role": "system", "content": system}, *self.to_ollama_messages(messages)],
            "tools": self.to_ollama_tools(tools),
        }
        response = self._get_client().post(f"{self.base_url}/api/chat", json=payload)
        response.raise_for_status()
        return self.from_ollama_response(response.json())
