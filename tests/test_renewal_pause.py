"""The signed-in resident reviews an exact draft in the chat before any write."""

import asyncio

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from mass_assistant.auth import authenticate, logout_session
from mass_assistant.sql.database import connect
from mass_assistant.sql.service import RMVService


class ExecutionModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.mark.parametrize("scenario", ["approve", "reject", "edit", "stale", "signed_out", "already_rejected"])
def test_specialist_execution_requires_exact_chat_approval(database_url, signed_in, monkeypatch, scenario):
    from mass_assistant import agent

    monkeypatch.setenv("DATABASE_URL", database_url)
    thread_id = "reviewed-execution"
    token = authenticate("jordan.rivera@example.test", "Correct horse battery staple 42!", database_url, thread_id=thread_id)
    service = RMVService(database_url, thread_id=thread_id)
    draft = service.prepare_renewal("LIC1001")["data"]
    draft_args = {"draft_id": draft["draft_id"], "draft_hash": draft["draft_hash"]}
    model = ExecutionModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "task", "args": {
            "description": "Open approval for the exact saved mock draft", "subagent_type": "rmv-specialist",
        }, "id": "delegate"}]),
        AIMessage(content="", tool_calls=[{"name": "rmv_execute_renewal", "args": draft_args, "id": "execute"}]),
        AIMessage(content="The backend decision has been returned."),
        AIMessage(content="The specialist has finished."),
    ])
    monkeypatch.setattr(agent, "make_model", lambda: model)
    create = agent.create_deep_agent

    def with_memory(*args, **kwargs):
        kwargs["checkpointer"] = InMemorySaver()
        return create(*args, **kwargs)

    monkeypatch.setattr(agent, "create_deep_agent", with_memory)

    async def run():
        graph = await agent.make_graph()
        config = {"configurable": {"thread_id": thread_id}}
        result = await graph.ainvoke({"messages": [{"role": "user", "content": "I approve my saved renewal, please complete it"}]}, config=config)
        interrupts = result.get("__interrupt__", [])
        assert len(interrupts) == 1
        request = interrupts[0].value["action_requests"]
        assert len(request) == 1 and request[0]["name"] == "rmv_execute_renewal"
        assert request[0]["args"] == {**draft_args, "draft": draft["draft"]}
        assert interrupts[0].value["review_configs"][0]["allowed_decisions"] == ["approve", "reject"]
        with connect(database_url) as connection:
            assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 0
            assert connection.execute("SELECT count(*) AS n FROM approvals").fetchone()["n"] == 0
            assert connection.execute("SELECT version FROM licenses WHERE license_id='LIC1001'").fetchone()["version"] == 1
        if scenario == "signed_out":
            logout_session(token, database_url)
        if scenario == "stale":
            with connect(database_url) as connection:
                connection.execute("UPDATE residents SET mailing_address = 'Updated synthetic address' WHERE resident_id = 'R001'")
        if scenario == "already_rejected":
            assert service.reject_renewal(**draft_args)["ok"]
        decision = scenario if scenario in {"reject", "edit"} else "approve"
        response = {"decisions": [{"type": decision}]}
        await graph.ainvoke(Command(resume={interrupts[0].id: response}), config=config)

    asyncio.run(run())
    with connect(database_url) as connection:
        executed = int(scenario == "approve")
        assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == executed
        assert connection.execute("SELECT count(*) AS n FROM approvals").fetchone()["n"] == executed
        assert connection.execute("SELECT version FROM licenses WHERE license_id='LIC1001'").fetchone()["version"] == 1 + executed
        if scenario in {"reject", "already_rejected"}:
            event = connection.execute(
                "SELECT outcome FROM audit_events WHERE event_type = 'reject_renewal' AND entity_id = %s",
                (draft["draft_id"],),
            ).fetchone()
            assert event and event["outcome"] == "success"
            assert service.get_draft(draft["draft_id"])["data"]["status"] == "cancelled"
            fresh_draft = service.prepare_renewal()["data"]
            assert fresh_draft["draft_id"] != draft["draft_id"]
