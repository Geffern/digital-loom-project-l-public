"""Check identity propagation through the actual coordinator/specialist graph."""

import asyncio
import json

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import Field

from mass_assistant.auth import authenticate
from mass_assistant.renewal_routing import (
    preserve_draft_reference,
    report_unconfirmed_renewal,
)
from mass_assistant.sql.database import connect
from mass_assistant.sql.service import RMVService


class ScriptedModel(FakeMessagesListChatModel):
    observed: list[dict] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        for message in messages:
            if isinstance(message, ToolMessage) and message.name in {"rmv_get_status", "rmv_prepare_renewal"}:
                self.observed.append(json.loads(message.content))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def test_unconfirmed_submission_reaches_the_resident_without_model_synthesis():
    message = "The renewal outcome is unconfirmed. Check saved draft DRAFT-abc for its outcome before attempting another renewal."
    tool_result = ToolMessage(
        content=json.dumps({"error": {"code": "SUBMISSION_UNCERTAIN", "message": message}}),
        name="rmv_execute_renewal", tool_call_id="renewal",
    )
    specialist = report_unconfirmed_renewal.before_model({"messages": [tool_result]}, None)
    assert specialist["jump_to"] == "end"
    assert specialist["messages"][0].text == message

    delegation = AIMessage(content="", tool_calls=[{
        "name": "task", "id": "rmv-task", "args": {"subagent_type": "rmv-specialist"},
    }])
    task_result = ToolMessage(content=message, name="task", tool_call_id="rmv-task")
    coordinator = report_unconfirmed_renewal.before_model({"messages": [delegation, task_result]}, None)
    assert coordinator["jump_to"] == "end"
    assert coordinator["messages"][0].text == message


@pytest.mark.parametrize("request_text", [
    "Please check the outcome for that same renewal draft {draft_id} before submitting anything again.",
    "Could you try again?",
])
def test_retry_recovers_the_exact_owned_receipt_without_another_submission(database_url, signed_in, monkeypatch, request_text):
    from mass_assistant import agent

    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setattr(agent, "make_model", lambda: ScriptedModel(responses=[]))
    thread_id = "recover-after-uncertain-renewal"
    assert authenticate(
        "jordan.rivera@example.test", "Correct horse battery staple 42!", database_url, thread_id=thread_id,
    )
    service = RMVService(database_url, thread_id=thread_id)
    proposal = service.prepare_renewal()["data"]
    draft_id, draft_hash = proposal["draft_id"], proposal["draft_hash"]
    receipt = service.approve_and_execute_renewal(draft_id, draft_hash)["data"]
    assert service.record_submission_uncertainty(draft_id, draft_hash)["ok"]

    uncertainty = (
        f"The renewal outcome is unconfirmed. Check saved draft {draft_id} for its outcome before attempting another renewal."
    )

    async def run():
        graph = await agent.make_graph()
        return await graph.ainvoke({"messages": [
            HumanMessage(content="Complete my saved renewal."),
            AIMessage(content="", tool_calls=[{
                "name": "task", "id": "prior-renewal", "args": {
                    "subagent_type": "rmv-specialist", "description": "Review the saved renewal.",
                },
            }]),
            ToolMessage(content=uncertainty, name="task", tool_call_id="prior-renewal"),
            AIMessage(content=uncertainty),
            HumanMessage(content=request_text.format(draft_id=draft_id)),
        ]}, config={"configurable": {"thread_id": thread_id}})

    result = asyncio.run(run())
    assert not result.get("__interrupt__")
    reply = result["messages"][-1].text
    assert reply.startswith(f"Receipt ID: {receipt['receipt_id']}")
    assert receipt["license_id"] in reply
    assert receipt["new_expires_on"] in reply

    with connect(database_url) as connection:
        audit = connection.execute("SELECT event_type, entity_id FROM audit_events ORDER BY event_id").fetchall()
        assert audit[-2:] == [
            {"event_type": "get_draft", "entity_id": draft_id},
            {"event_type": "get_receipt", "entity_id": receipt["receipt_id"]},
        ]
        assert sum(row["event_type"] == "approve_and_execute_renewal" for row in audit) == 1
        assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 1
        assert connection.execute("SELECT version FROM licenses WHERE license_id='LIC1001'").fetchone()["version"] == 2


@pytest.mark.parametrize("content_blocks", [False, True])
def test_coordinator_keeps_the_draft_reference_from_the_rmv_specialist(content_blocks):
    delegation = AIMessage(content="", tool_calls=[{
        "name": "task", "id": "rmv-task", "args": {"subagent_type": "rmv-specialist"},
    }])
    result = ToolMessage(content="Draft ID: DRAFT-abc", name="task", tool_call_id="rmv-task")
    original_text = "I prepared the draft for review."
    reasoning = {"type": "reasoning", "encrypted_content": "original-content"}
    content = [reasoning, {"type": "text", "text": original_text}] if content_blocks else original_text
    reply = AIMessage(content=content, id="coordinator-message")
    update = preserve_draft_reference.after_model({"messages": [delegation, result, reply]}, None)
    assert update["messages"][0].text.endswith("Draft ID: DRAFT-abc")
    assert update["messages"][0].id == reply.id
    if content_blocks:
        assert update["messages"][0].content[0] == reasoning


@pytest.mark.parametrize("signed_in_chat", [True, False])
def test_specialist_uses_same_runtime_chat(database_url, signed_in, monkeypatch, signed_in_chat):
    from mass_assistant import agent

    monkeypatch.setenv("DATABASE_URL", database_url)
    if signed_in_chat:
        authenticate("jordan.rivera@example.test", "Correct horse battery staple 42!", database_url, thread_id="graph-chat")
    model = ScriptedModel(responses=[
        AIMessage(content="", tool_calls=[{
            "name": "task", "args": {"description": "Get the resident's mock license status", "subagent_type": "rmv-specialist"}, "id": "delegate",
        }]),
        AIMessage(content="", tool_calls=[{"name": "rmv_get_status", "args": {}, "id": "status"}]),
        AIMessage(content="The backend status was checked."),
        AIMessage(content="The specialist has finished."),
    ])
    monkeypatch.setattr(agent, "make_model", lambda: model)

    async def run():
        graph = await agent.make_graph()
        return await graph.ainvoke(
            {"messages": [{"role": "user", "content": "Check my mock license"}]},
            config={"configurable": {"thread_id": "graph-chat"}},
        )

    asyncio.run(run())
    assert model.observed, "The actual specialist must reach the protected backend"
    result = model.observed[-1]
    if signed_in_chat:
        assert result["ok"] and result["data"]["resident_id"] == "R001"
    else:
        assert result["error"]["code"] == "UNAUTHENTICATED"


def test_public_renewal_question_with_no_issuing_state_clarifies_without_model(monkeypatch):
    from mass_assistant import agent

    monkeypatch.setattr(agent, "make_model", lambda: ScriptedModel(responses=[]))

    async def run():
        graph = await agent.make_graph()
        return await graph.ainvoke({"messages": [{
            "role": "user", "content": "My license is expiring soon. Can I renew it online?",
        }]})

    messages = asyncio.run(run())["messages"]
    assert len(messages) == 2
    assert "Which state issued your driver's license?" in messages[-1].content
    assert not messages[-1].tool_calls


@pytest.mark.parametrize("signed_in_chat", [True, False])
def test_start_mock_renewal_resolves_the_license_from_the_trusted_thread(
    database_url, signed_in, monkeypatch, signed_in_chat,
):
    from mass_assistant import agent

    monkeypatch.setenv("DATABASE_URL", database_url)
    thread = "graph-renewal"
    if signed_in_chat:
        authenticate("jordan.rivera@example.test", "Correct horse battery staple 42!", database_url, thread_id=thread)
    model = ScriptedModel(responses=[
        AIMessage(content="The specialist checked the renewal draft result."),
        AIMessage(content="The renewal draft result is available."),
    ])
    monkeypatch.setattr(agent, "make_model", lambda: model)

    async def run():
        graph = await agent.make_graph()
        return await graph.ainvoke(
            {"messages": [{"role": "user", "content": (
                "I signed in through the local password portal for this chat.\n\n"
                "Complete a simulated Massachusetts Class D renewal from the initial question "
                "through confirmation and receipt."
            )}]},
            config={"configurable": {"thread_id": thread}},
        )

    asyncio.run(run())
    assert model.observed, "The specialist should prepare a draft through the protected tool"
    result = model.observed[-1]
    if signed_in_chat:
        assert result["ok"] and result["data"]["draft"]["license_id"] == "LIC1001"
    else:
        assert result["error"]["code"] == "UNAUTHENTICATED"
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS count FROM renewal_drafts").fetchone()["count"] == int(signed_in_chat)
        assert connection.execute("SELECT count(*) AS count FROM approvals").fetchone()["count"] == 0
        assert connection.execute("SELECT count(*) AS count FROM receipts").fetchone()["count"] == 0
