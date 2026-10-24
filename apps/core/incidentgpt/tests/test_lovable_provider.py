"""Specifies OpenAICompatibleProvider: the adapter for the Lovable AI gateway (ADR-009).

The worker and the replay harness reach Gemini Flash through the Lovable app's own `/api/reason`
route, which holds the gateway key and forwards an OpenAI chat-completions request. What this
adapter owns is the translation between the engine's one shared message shape (Anthropic content
blocks) and that wire format, and failing in a way the callers already understand: an HTTP error
is an `httpx.HTTPError` (a shadow failure event, or an excluded and retried replay trial), a
missing token is a loud configuration error that must not be recorded as a result.

Everything runs against a mocked transport, so nothing here needs the network or a key.
"""
from __future__ import annotations

import json

import httpx
import pytest

from incidentgpt.reasoning import shadow
from incidentgpt.reasoning.provider import (
    DEFAULT_LOVABLE_MODEL,
    LOVABLE_TOKEN_ENV,
    OpenAICompatibleProvider,
    ProviderConfigError,
    ProviderRefused,
)

TOOLS = [
    {
        "name": "submit_diagnosis",
        "description": "Record your final diagnosis.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["decision"],
            "properties": {
                "decision": {"type": "string", "enum": ["confirm_candidate", "abstain"]},
                "detail": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"note": {"type": "string"}},
                },
            },
        },
    }
]

OK_RESPONSE = {
    "choices": [
        {
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": "done", "tool_calls": None},
        }
    ],
    "usage": {"prompt_tokens": 11, "completion_tokens": 7},
}


def _provider(handler, token="secret-token", **kwargs):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenAICompatibleProvider(
        base_url="https://example.test/api/reason", token=token, client=client, **kwargs
    )


# --- identity -----------------------------------------------------------------------------

def test_the_identity_names_the_gateway_and_the_pinned_model():
    provider = OpenAICompatibleProvider(token="x")
    assert provider.name == "lovable-gateway"
    assert provider.model == DEFAULT_LOVABLE_MODEL == "google/gemini-3.8-flash"


# --- tools --------------------------------------------------------------------------------

def test_tools_become_function_tools_without_the_schema_keywords_gemini_rejects():
    (tool,) = OpenAICompatibleProvider.to_openai_tools(TOOLS)
    assert tool["type"] == "function"
    assert tool["function"]["name"] == "submit_diagnosis"
    assert tool["function"]["description"] == "Record your final diagnosis."
    schema = tool["function"]["parameters"]
    assert schema["required"] == ["decision"]
    assert schema["properties"]["decision"]["enum"] == ["confirm_candidate", "abstain"]
    # Gemini's function-schema dialect has no additionalProperties, at any depth.
    assert "additionalProperties" not in schema
    assert "additionalProperties" not in schema["properties"]["detail"]
    # ... and the engine's own schema object is left as it was.
    assert TOOLS[0]["input_schema"]["additionalProperties"] is False


# --- messages -----------------------------------------------------------------------------

def test_the_first_user_turn_passes_through_and_the_system_prompt_leads():
    out = OpenAICompatibleProvider.to_openai_messages("be brief", [{"role": "user", "content": "go"}])
    assert out == [{"role": "system", "content": "be brief"}, {"role": "user", "content": "go"}]


def test_an_assistant_tool_use_becomes_tool_calls_with_json_string_arguments():
    messages = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "call_1", "name": "get_logs", "input": {"minutes": 5}},
            ],
        },
    ]
    assistant = OpenAICompatibleProvider.to_openai_messages("s", messages)[2]
    assert assistant["role"] == "assistant"
    assert "content" not in assistant  # required only when there are no tool_calls
    (call,) = assistant["tool_calls"]
    assert call == {
        "id": "call_1",
        "type": "function",
        "function": {"name": "get_logs", "arguments": json.dumps({"minutes": 5})},
    }


def test_assistant_text_alongside_a_tool_use_is_kept():
    messages = [
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Checking."},
                {"type": "tool_use", "id": "c", "name": "t", "input": {}},
            ],
        }
    ]
    assistant = OpenAICompatibleProvider.to_openai_messages("s", messages)[1]
    assert assistant["content"] == "Checking."
    assert assistant["tool_calls"][0]["id"] == "c"


def test_each_tool_result_becomes_its_own_tool_message_in_order_and_errors_are_marked():
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "a", "content": "first"},
                {"type": "tool_result", "tool_use_id": "b", "content": "boom", "is_error": True},
            ],
        }
    ]
    out = OpenAICompatibleProvider.to_openai_messages("s", messages)[1:]
    assert out == [
        {"role": "tool", "tool_call_id": "a", "content": "first"},
        {"role": "tool", "tool_call_id": "b", "content": "ERROR: boom"},
    ]


# --- response -----------------------------------------------------------------------------

def test_a_tool_call_response_parses_its_json_string_arguments():
    data = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_9",
                            "type": "function",
                            "function": {"name": "submit_diagnosis", "arguments": '{"decision": "abstain"}'},
                        }
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 4},
    }
    response = OpenAICompatibleProvider.from_openai_response(data)
    (call,) = response.tool_calls
    assert (call.id, call.name, call.arguments) == ("call_9", "submit_diagnosis", {"decision": "abstain"})
    assert response.text == ""
    assert response.stop_reason == "tool_calls"
    assert response.usage == {"prompt_tokens": 3, "completion_tokens": 4}
    # Never a content-bearing raw, so the engine rebuilds the turn from text and tool_calls.
    assert response.raw is None


def test_a_missing_call_id_is_generated_and_unparseable_arguments_become_empty():
    data = {
        "choices": [
            {
                "message": {
                    "tool_calls": [{"function": {"name": "t", "arguments": "{not json"}}],
                }
            }
        ]
    }
    (call,) = OpenAICompatibleProvider.from_openai_response(data).tool_calls
    assert call.id.startswith("call_") and len(call.id) > 5
    assert call.arguments == {}


def test_a_response_with_no_choices_is_an_error_not_an_empty_answer():
    with pytest.raises(ValueError, match="no choices"):
        OpenAICompatibleProvider.from_openai_response({"choices": []})


# --- the call -----------------------------------------------------------------------------

def test_complete_posts_the_request_with_a_bearer_token_and_returns_the_parsed_turn():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=OK_RESPONSE)

    response = _provider(handler).complete("sys", [{"role": "user", "content": "go"}], TOOLS)

    assert seen["url"] == "https://example.test/api/reason"
    assert seen["auth"] == "Bearer secret-token"
    assert seen["body"]["model"] == DEFAULT_LOVABLE_MODEL
    assert seen["body"]["messages"][0] == {"role": "system", "content": "sys"}
    assert seen["body"]["tools"][0]["function"]["name"] == "submit_diagnosis"
    assert seen["body"]["temperature"] == 0
    assert response.text == "done"
    assert response.usage == {"prompt_tokens": 11, "completion_tokens": 7}


def test_no_tools_means_no_tools_key():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=OK_RESPONSE)

    _provider(handler).complete("sys", [{"role": "user", "content": "go"}], [])
    assert "tools" not in seen["body"]


def test_a_missing_token_is_a_configuration_error_and_sends_nothing(monkeypatch):
    monkeypatch.delenv(LOVABLE_TOKEN_ENV, raising=False)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=OK_RESPONSE)

    provider = OpenAICompatibleProvider(
        base_url="https://example.test/api/reason",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(ProviderConfigError, match=LOVABLE_TOKEN_ENV):
        provider.complete("s", [{"role": "user", "content": "go"}], [])
    assert calls == []
    # Not an httpx error: a replay must stop on it, not record every trial as a failed request.
    assert not issubclass(ProviderConfigError, httpx.HTTPError)


def test_the_token_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv(LOVABLE_TOKEN_ENV, "from-env")
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=OK_RESPONSE)

    provider = OpenAICompatibleProvider(
        base_url="https://example.test/api/reason",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    provider.complete("s", [{"role": "user", "content": "go"}], [])
    assert seen["auth"] == "Bearer from-env"


@pytest.mark.parametrize("status", [401, 402, 429, 500])
def test_an_error_status_is_an_httpx_error_that_names_the_status_and_body_but_not_the_token(status):
    def handler(request):
        return httpx.Response(status, json={"error": "out of credits"})

    with pytest.raises(httpx.HTTPStatusError) as caught:
        _provider(handler, token="secret-token").complete("s", [{"role": "user", "content": "go"}], [])
    message = str(caught.value)
    assert str(status) in message and "out of credits" in message
    assert "secret-token" not in message


@pytest.mark.parametrize("status", [401, 402, 403, 429])
def test_a_refusal_that_is_not_about_one_request_is_marked_as_such(status):
    """A wrong token, no credits or a rate limit will refuse the next request too. The worker stops on
    these instead of marking every incident failed (two failures end an incident's retries for good)."""
    def handler(request):
        return httpx.Response(status, json={"error": "refused"})

    with pytest.raises(ProviderRefused) as caught:
        _provider(handler).complete("s", [{"role": "user", "content": "go"}], [])
    assert isinstance(caught.value, httpx.HTTPStatusError)  # a replay still records it as a failed request
    assert caught.value.response.status_code == status


@pytest.mark.parametrize("status", [400, 404, 500, 502])
def test_other_errors_are_failures_of_that_request_only(status):
    def handler(request):
        return httpx.Response(status, json={"error": "broken"})

    with pytest.raises(httpx.HTTPStatusError) as caught:
        _provider(handler).complete("s", [{"role": "user", "content": "go"}], [])
    assert not isinstance(caught.value, ProviderRefused)


# --- wiring into the worker ----------------------------------------------------------------

def test_the_worker_accepts_the_lovable_provider_and_builds_it(monkeypatch):
    monkeypatch.setenv(LOVABLE_TOKEN_ENV, "t")
    settings = shadow.settings_from_env(
        {"INCIDENTGPT_REASONING": "shadow", "INCIDENTGPT_LLM_PROVIDER": "lovable"}
    )
    assert settings.provider == "lovable"
    built = shadow.build_provider(settings)
    assert isinstance(built, OpenAICompatibleProvider)
    assert built.model == DEFAULT_LOVABLE_MODEL


def test_the_worker_can_pin_another_flash_model_and_point_at_another_url():
    settings = shadow.settings_from_env(
        {
            "INCIDENTGPT_REASONING": "shadow",
            "INCIDENTGPT_LLM_PROVIDER": "lovable",
            "INCIDENTGPT_LLM_MODEL": "google/gemini-3.1-flash-lite",
            "INCIDENTGPT_LOVABLE_URL": "https://other.test/api/reason",
        }
    )
    built = shadow.build_provider(settings)
    assert built.model == "google/gemini-3.1-flash-lite"
    assert built.base_url == "https://other.test/api/reason"


def test_an_unknown_provider_is_still_refused():
    with pytest.raises(ValueError, match="INCIDENTGPT_LLM_PROVIDER"):
        shadow.settings_from_env({"INCIDENTGPT_LLM_PROVIDER": "nonsense"})
