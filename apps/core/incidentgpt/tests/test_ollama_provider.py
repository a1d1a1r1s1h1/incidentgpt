"""Specifies OllamaProvider: a local, self-hosted adapter behind the
same LLMProvider protocol ClaudeProvider implements.

ReasoningEngine builds and re-sends its conversation in Anthropic's
own content-block shape -- `_assistant_content()` only reconstructs a
provider-neutral shape when a response's `raw` carries no Anthropic-
style `.content` (the same thing that lets FakeProvider work without
an SDK object at all). OllamaProvider deliberately never sets a
content-bearing `raw`, so it rides that same reconstruction path
rather than needing the engine to know two message formats. What this
adapter actually owns is translating between that one shared shape and
Ollama's own OpenAI-style /api/chat wire format -- covered here as
pure functions, plus one end-to-end call against a mocked transport so
nothing here depends on a real Ollama server being up.
"""
from __future__ import annotations

import json

import httpx

from incidentgpt.reasoning.provider import OllamaProvider, ProviderResponse, ToolCall
from incidentgpt.reasoning import schemas

ANTHROPIC_TOOLS = [
    {
        "name": "submit_diagnosis",
        "description": "Record your final diagnosis.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["decision"],
            "properties": {"decision": {"type": "string", "enum": ["confirm_candidate", "abstain"]}},
        },
    }
]


# --- tool schema translation -----------------------------------------------------

def test_anthropic_tool_schema_becomes_ollama_function_schema():
    ollama_tools = OllamaProvider.to_ollama_tools(ANTHROPIC_TOOLS)
    assert ollama_tools == [
        {
            "type": "function",
            "function": {
                "name": "submit_diagnosis",
                "description": "Record your final diagnosis.",
                "parameters": ANTHROPIC_TOOLS[0]["input_schema"],
            },
        }
    ]


def test_the_real_reasoning_tool_schemas_translate_without_raising():
    """Not a snapshot of the exact shape -- schemas.py can evolve --
    just a guarantee that whatever it currently defines survives the
    translation, since a KeyError here would surface only when a real
    reasoning turn runs, not when this module is tested in isolation."""
    ollama_tools = OllamaProvider.to_ollama_tools(schemas.TOOLS)
    names = {tool["function"]["name"] for tool in ollama_tools}
    assert names == {"submit_diagnosis", "get_evidence"}


# --- message translation -----------------------------------------------------

def test_a_plain_string_user_turn_passes_through_unchanged():
    messages = [{"role": "user", "content": "Diagnose this incident."}]
    assert OllamaProvider.to_ollama_messages(messages) == messages


def test_an_assistant_turn_with_text_and_a_tool_call_becomes_tool_calls():
    messages = [
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Looking at the evidence."},
                {"type": "tool_use", "id": "t1", "name": "get_evidence", "input": {"evidence_ref": "k8s_resource_event:1"}},
            ],
        }
    ]
    translated = OllamaProvider.to_ollama_messages(messages)
    assert translated == [
        {
            "role": "assistant",
            "content": "Looking at the evidence.",
            "tool_calls": [
                {
                    "id": "t1",
                    "function": {"name": "get_evidence", "arguments": {"evidence_ref": "k8s_resource_event:1"}},
                }
            ],
        }
    ]


def test_a_tool_result_turn_becomes_a_tool_role_message():
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "5 OOM kills.", "is_error": False}
            ],
        }
    ]
    translated = OllamaProvider.to_ollama_messages(messages)
    assert translated == [{"role": "tool", "tool_call_id": "t1", "content": "5 OOM kills."}]


def test_a_rejected_diagnosis_tool_result_is_marked_as_an_error():
    """The guardrails' correction message is sent back as an
    `is_error` tool_result -- that has to survive translation, or a
    rejected diagnosis would look like an ordinary answer to the
    model on retry."""
    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t1",
                    "content": "You cited an evidence id that does not exist.",
                    "is_error": True,
                }
            ],
        }
    ]
    translated = OllamaProvider.to_ollama_messages(messages)
    assert translated[0]["content"].startswith("ERROR: ")
    assert "does not exist" in translated[0]["content"]


def test_multiple_tool_results_in_one_turn_become_multiple_tool_messages():
    """The engine deliberately sends every pending tool result in one
    user turn (see engine.py's own comment on why); Ollama has no
    equivalent of one message carrying several tool results, so this
    has to fan out to one role="tool" message per result."""
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "a", "is_error": False},
                {"type": "tool_result", "tool_use_id": "t2", "content": "b", "is_error": False},
            ],
        }
    ]
    translated = OllamaProvider.to_ollama_messages(messages)
    assert len(translated) == 2
    assert [m["tool_call_id"] for m in translated] == ["t1", "t2"]


# --- response parsing -----------------------------------------------------

def test_a_tool_call_response_is_parsed_into_a_tool_call_with_dict_arguments():
    """Ollama returns arguments already parsed as a JSON object, unlike
    the string-encoded arguments some other APIs return -- this pins
    that assumption so a future Ollama change that stringifies them
    fails a test here, not silently inside guardrails.validate()."""
    response = OllamaProvider.from_ollama_response(
        {
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_1", "function": {"name": "submit_diagnosis", "arguments": {"decision": "abstain"}}}
                ],
            },
            "done_reason": "stop",
        }
    )
    assert response.tool_calls == [ToolCall(id="call_1", name="submit_diagnosis", arguments={"decision": "abstain"})]
    assert response.text == ""
    assert response.stop_reason == "stop"


def test_a_missing_tool_call_id_gets_a_generated_one_rather_than_crashing():
    response = OllamaProvider.from_ollama_response(
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "submit_diagnosis", "arguments": {}}}
        ]}}
    )
    assert response.tool_calls[0].id


def test_a_plain_text_response_has_no_tool_calls():
    response = OllamaProvider.from_ollama_response({"message": {"role": "assistant", "content": "Thinking..."}})
    assert response.tool_calls == []
    assert response.text == "Thinking..."


def test_response_raw_never_carries_an_anthropic_shaped_content_attribute():
    """This is what lets _assistant_content() reconstruct a clean turn
    on the next call instead of trying to reuse an Ollama-shaped raw
    response as if it were Anthropic's."""
    response = OllamaProvider.from_ollama_response({"message": {"role": "assistant", "content": "ok"}})
    assert getattr(response.raw, "content", None) is None


# --- end-to-end against a mocked transport (no real Ollama server needed) -----------------------------------------------------

def test_complete_posts_to_the_chat_endpoint_and_returns_a_provider_response():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "call_1", "function": {"name": "submit_diagnosis", "arguments": {"decision": "abstain"}}}
                    ],
                },
                "done_reason": "stop",
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OllamaProvider(model="qwen2.5:7b-instruct", client=client)

    response = provider.complete(
        system="You are a diagnostician.",
        messages=[{"role": "user", "content": "Diagnose this."}],
        tools=ANTHROPIC_TOOLS,
    )

    assert captured["url"].endswith("/api/chat")
    assert captured["body"]["model"] == "qwen2.5:7b-instruct"
    assert captured["body"]["messages"][0] == {"role": "system", "content": "You are a diagnostician."}
    assert captured["body"]["messages"][1] == {"role": "user", "content": "Diagnose this."}
    assert captured["body"]["stream"] is False
    assert response.tool_calls[0].name == "submit_diagnosis"


def test_provider_identifies_itself_and_its_model():
    provider = OllamaProvider(model="qwen2.5:7b-instruct")
    assert provider.name == "ollama"
    assert provider.model == "qwen2.5:7b-instruct"
