"""Model settings reach the provider's wire format without a connection."""

import json

import httpx
import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_openai import ChatOpenAI

from mass_assistant.model_config import make_model


def test_default_ollama_request_uses_local_tools_and_bounded_context():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={
            "model": "gemma4:12b", "message": {"role": "assistant", "content": "Ready"}, "done": True,
        })

    model = make_model({})
    with httpx.Client(base_url=model.base_url, transport=httpx.MockTransport(respond)) as client:
        model._client._client = client
        response = model.bind_tools([{
            "type": "function", "function": {"name": "get_status", "description": "Get mock status", "parameters": {"type": "object", "properties": {}}},
        }]).invoke([HumanMessage(content="Check my mock status")], stream=False)
    assert response.content == "Ready"
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "http://127.0.0.1:11434/api/chat"
    payload = json.loads(request.content)
    assert payload["model"] == "gemma4:12b"
    assert payload["think"] is False
    assert payload["options"]["num_ctx"] == 32768
    assert payload["options"]["temperature"] == 0
    assert payload["tools"][0]["function"]["name"] == "get_status"


def test_openai_luna_uses_stateless_responses_for_tools_and_replies(monkeypatch):
    requests = []
    outputs = [
        {"type": "function_call", "id": "fc_demo", "call_id": "call_demo", "name": "get_status", "arguments": "{}"},
        {
            "type": "message", "id": "msg_demo", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": "Your mock license is active.", "annotations": []}],
        },
    ]

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={
            "id": f"resp_{len(requests)}", "object": "response", "created_at": 0,
            "model": "gpt-6-luna", "status": "completed", "output": [outputs[len(requests) - 1]],
        })

    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.example.test/v1")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("mass_assistant.model_config.ChatOpenAI", lambda **kwargs: ChatOpenAI(http_client=client, **kwargs))
        model = make_model({"LLM_PROVIDER": "openai", "LLM_MODEL": "gpt-6-luna"})
        prompt = HumanMessage(content="Check my mock status")
        call = model.bind_tools([{
            "type": "function", "function": {"name": "get_status", "description": "Get mock status", "parameters": {"type": "object", "properties": {}}},
        }]).invoke([prompt])
        result = ToolMessage(content="Active", tool_call_id=call.tool_calls[0]["id"])
        reply = model.invoke([prompt, call, result])

    assert reply.text == "Your mock license is active."
    assert all(request.url.path == "/v1/responses" for request in requests)
    first, second = (json.loads(request.content) for request in requests)
    assert first["tools"][0]["name"] == "get_status"
    assert second["input"][-1] == {"type": "function_call_output", "call_id": "call_demo", "output": "Active"}
    assert all(body["reasoning"] == {"effort": "low"} and body["store"] is False for body in (first, second))
    assert all("previous_response_id" not in body for body in (first, second))


@pytest.mark.parametrize("setting,value", [
    ("OLLAMA_NUM_CTX", "0"), ("OLLAMA_NUM_CTX", "invalid"),
    ("OLLAMA_REQUEST_TIMEOUT", "181"), ("OLLAMA_THINK", "invalid"),
    ("OLLAMA_BASE_URL", "file:///tmp/ollama"),
])
def test_invalid_ollama_settings_fail_with_actionable_setting_name(setting, value):
    with pytest.raises(ValueError, match=setting):
        make_model({setting: value})
