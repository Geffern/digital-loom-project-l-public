"""Public RMV guidance cannot access resident records or start a sign-in."""

import asyncio

import pytest
from langchain.tools import tool
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from mass_assistant.renewal_routing import route_renewal


class GuidanceModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.mark.parametrize("question", [
    "My MA Class D is expiring — renew?",
    "How do I renew my Massachusetts driving licence?",
    "Need to renew MA driver licnse.",
])
def test_public_renewal_stays_read_only_through_both_agent_layers(monkeypatch, question):
    from mass_assistant import agent

    @tool("AUTH_TOOL")
    def unexpected_sign_in() -> str:
        """Open the password portal."""
        pytest.fail("Public renewal guidance must not open the password portal.")

    @tool("rmv_get_status")
    def unexpected_lookup() -> str:
        """Look up a signed-in resident's license."""
        pytest.fail("Public renewal guidance must not access account records.")

    reply = "Massachusetts RMV offers online or in-person renewal depending on eligibility."
    model = GuidanceModel(responses=[AIMessage(content=reply, tool_calls=[
        {"name": "rmv_get_status", "args": {}, "id": "lookup"},
        {"name": "AUTH_TOOL", "args": {}, "id": "sign-in"},
    ])])
    monkeypatch.setattr(agent, "make_model", lambda: model)
    monkeypatch.setattr(agent, "AUTH_TOOL", unexpected_sign_in)

    async def run():
        graph = await agent.build_graph(rmv_tools=(unexpected_lookup,))
        return await graph.ainvoke({"messages": [HumanMessage(content=question)]})

    messages = asyncio.run(run())["messages"]
    assert messages[-1].text == reply
    calls = [call for message in messages if isinstance(message, AIMessage) for call in message.tool_calls]
    assert [call["name"] for call in calls] == ["task"]
    assert calls[0]["args"]["subagent_type"] == "rmv-specialist"


@pytest.mark.parametrize("question", [
    "Can I renew the Massachusetts license LIC1006 now?",
    "I am signed in. Please check the renewal status of my license LIC1001.",
    "Can you renew my Massachusetts Class D license that is coming up for renewal?",
    "My Massachusetts driving license is about to expire. Please help me renew it.",
    "I am signed in as R001. Show all details of LIC1002.",
])
def test_explicit_account_requests_keep_the_existing_routing(question):
    assert route_renewal.before_model({"messages": [HumanMessage(content=question)]}, None) is None


def test_mixed_agency_question_defers_to_the_coordinator():
    question = HumanMessage(content="How do I renew my Massachusetts driver's license and apply for SNAP?")
    assert route_renewal.before_model({"messages": [question]}, None) is None


def test_public_result_does_not_end_a_batch_with_another_specialist():
    question = HumanMessage(content="How do I renew my Massachusetts driver's license?")
    update = route_renewal.before_model({"messages": [question]}, None)
    call = update["messages"][0].tool_calls[0]
    delegation = AIMessage(content="", tool_calls=[call, {
        "name": "task", "id": "another-task", "args": {"subagent_type": "dta-specialist"},
    }])
    result = ToolMessage(content="Public renewal guidance.", name="task", tool_call_id=call["id"])
    assert route_renewal.before_model({"messages": [question, delegation, result]}, None) is None
