"""Verify the browser-safe adapter through LangGraph SDK HTTP requests."""

import asyncio
import json

import httpx
import pytest
from langgraph_sdk.client import LangGraphClient

from mass_assistant.sql.service import digest
from mass_assistant.web import agent_client

_THREAD = "5d5c0826-c6a8-4616-aa3f-85dd5fabf26a"
_REVIEW_ID = "test-approval-interrupt"
_DRAFT = {
    "simulation": True,
    "action": "renew_license",
    "license_id": "LIC1001",
    "delivery_method": "mail",
    "fee_cents": 5000,
    "new_expires_on": "2031-10-22",
    "mailing_address": "Synthetic address",
}
_DRAFT_ID = "DRAFT-test"
_PORTAL_TOKEN = "test-one-time-portal-capability"
_SSN = "-".join(("000", "00", "0000"))


def _install_fake_api(monkeypatch, handler):
    def get_client(*, url, api_key):
        assert api_key is None
        return LangGraphClient(
            httpx.AsyncClient(base_url=url, transport=httpx.MockTransport(handler))
        )

    monkeypatch.setattr(agent_client, "get_client", get_client)


def test_snapshot_filters_messages_and_resumes_the_exact_nested_review(monkeypatch):
    payloads = []
    state = {"values": {"messages": []}, "tasks": []}
    review = {
        "id": _REVIEW_ID,
        "value": {
            "action_requests": [
                {
                    "name": "rmv_execute_renewal",
                    "args": {
                        "draft_id": _DRAFT_ID,
                        "draft_hash": digest(_DRAFT),
                        "draft": _DRAFT,
                    },
                }
            ],
            "review_configs": [
                {
                    "action_name": "rmv_execute_renewal",
                    "allowed_decisions": ["approve", "reject"],
                }
            ],
        },
    }

    def handle(request):
        if request.url.path == "/threads":
            return httpx.Response(200, json={"thread_id": _THREAD})
        if request.url.path == f"/threads/{_THREAD}/state":
            assert request.url.params.get("subgraphs", "").lower() == "true"
            return httpx.Response(200, json=state)
        assert request.url.path == f"/threads/{_THREAD}/runs/wait"
        payloads.append(payload := json.loads(request.content))
        if "input" in payload:
            user = payload["input"]["messages"][0]["content"]
            assert _SSN not in user and _PORTAL_TOKEN not in user
            state["values"]["messages"] = [
                {"type": "human", "content": user},
                {"type": "tool", "content": "private tool output"},
                {
                    "type": "ai",
                    "content": "private tool call",
                    "tool_calls": [{"name": "private"}],
                },
                {
                    "type": "ai",
                    "content": [
                        {"type": "reasoning", "reasoning": "private reasoning"},
                        {"type": "text", "text": "Review your draft."},
                    ],
                    "additional_kwargs": {
                        "reasoning_content": "more private reasoning"
                    },
                },
                {
                    "type": "ai",
                    "content": "The backend denied this license lookup because this chat is signed out. "
                    "It will check ownership when you retry after signing in.\n\n"
                    f"Sign in through [the local password portal](http://127.0.0.1:8501/?request={_PORTAL_TOKEN}). "
                    "The link expires in 10 minutes. Then return here and ask me to continue.",
                },
            ]
            state["tasks"] = [
                {"interrupts": [review], "state": {"interrupts": [review]}}
            ]
        else:
            state["tasks"] = []
        return httpx.Response(200, json=state["values"])

    _install_fake_api(monkeypatch, handle)

    async def run():
        client = agent_client.AgentClient("http://private-agent:2024")
        try:
            thread = await client.create_thread()
            message = f"My SSN is {_SSN}. Remove http://localhost:8501/?request={_PORTAL_TOKEN}"
            chat = await client.send_message(thread, message)
            assert chat["messages"] == [
                {
                    "role": "user",
                    "text": "My SSN is [redacted SSN]. Remove [sign-in link removed]",
                },
                {"role": "assistant", "text": "Review your draft."},
                {
                    "role": "assistant",
                    "text": "The backend denied this license lookup because this chat is signed out. "
                    "It will check ownership when you retry after signing in.\n\n"
                    "Use this website’s sign-in form to access your demo account.",
                },
            ]
            assert chat["approval"] == {
                "id": _REVIEW_ID,
                "draft_id": _DRAFT_ID,
                "license_id": "LIC1001",
                "delivery_method": "mail",
                "fee_cents": 5000,
                "new_expires_on": "2031-10-22",
            }
            with pytest.raises(agent_client.ApprovalConflict):
                await client.send_message(thread, "approve")
            with pytest.raises(agent_client.ApprovalConflict):
                await client.decide(thread, "stale-review", "approve")
            assert (await client.decide(thread, _REVIEW_ID, "approve"))[
                "approval"
            ] is None
            with pytest.raises(agent_client.ApprovalConflict):
                await client.decide(thread, _REVIEW_ID, "approve")
        finally:
            await client.close()

    asyncio.run(run())
    assert len(payloads) == 2
    assert payloads[1]["assistant_id"] == "agent"
    assert payloads[1]["strict_resume"] is True
    assert payloads[1]["multitask_strategy"] == "reject"
    assert payloads[1]["command"] == {
        "resume": {_REVIEW_ID: {"decisions": [{"type": "approve"}]}}
    }


def test_upstream_failure_details_are_safe(monkeypatch):
    def handle(request):
        return httpx.Response(
            502, json={"detail": f"private upstream details {_PORTAL_TOKEN}"}
        )

    _install_fake_api(monkeypatch, handle)

    async def run():
        client = agent_client.AgentClient("http://private-agent:2024")
        try:
            with pytest.raises(
                agent_client.AgentError, match="could not load this chat"
            ) as raised:
                await client.get_chat(_THREAD)
            assert _PORTAL_TOKEN not in str(raised.value)
        finally:
            await client.close()

    asyncio.run(run())
