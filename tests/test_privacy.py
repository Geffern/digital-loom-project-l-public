"""Verify SSN redaction at chat submission and before model inference."""

import asyncio
import json

import httpx
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route

from mass_assistant.privacy import RedactChatSubmission

_SYNTHETIC_SSN = "-".join(("000", "00", "0000"))


def test_chat_api_redacts_submission_without_changing_approval_metadata():
    async def inspect(request):
        body = await request.body()
        assert int(request.headers["content-length"]) == len(body)
        return JSONResponse(await request.json())

    application = Starlette(
        routes=[
            Route("/threads/demo/runs/wait", inspect, methods=["POST"]),
            Route("/runs/batch", inspect, methods=["POST"]),
        ],
        middleware=[Middleware(RedactChatSubmission)],
    )
    payload = {
        "input": {
            "messages": [
                {"role": "user", "content": f"SSN: {_SYNTHETIC_SSN}. How do I renew?"}
            ]
        },
        "command": {
            "resume": {"decisions": [{"type": "approve", "draft_id": "DRAFT-123"}]}
        },
        "assistant_id": "agent",
    }
    expected = {
        **payload,
        "input": {
            "messages": [
                {"role": "user", "content": "SSN: [redacted SSN]. How do I renew?"}
            ]
        },
    }
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url="http://test"
        ) as client:
            response = await client.post("/threads/demo/runs/wait", json=payload)
            assert response.json() == expected
            response = await client.post(
                "/runs/batch", json=[payload, {"assistant_id": "agent"}]
            )
            assert response.json() == [expected, {"assistant_id": "agent"}]

    asyncio.run(run())


def test_model_and_returned_chat_state_get_redacted_history(monkeypatch):
    from mass_assistant import agent

    compact_ssn = _SYNTHETIC_SSN.replace("-", "")
    prompt = f"My SSN is {compact_ssn}. Do I need it to learn the renewal requirements?"
    model_inputs = []

    class CheckedModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            serialized = json.dumps(
                [message.model_dump(mode="json") for message in messages]
            )
            model_inputs.append(serialized)
            assert _SYNTHETIC_SSN not in serialized
            assert compact_ssn not in serialized
            assert "Do I need it to learn the renewal requirements?" in serialized
            return super()._generate(
                messages, stop=stop, run_manager=run_manager, **kwargs
            )

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            return self._generate(messages, stop=stop, **kwargs)

    create_agent = agent.create_deep_agent
    monkeypatch.setattr(
        agent,
        "create_deep_agent",
        lambda **kwargs: create_agent(checkpointer=InMemorySaver(), **kwargs),
    )
    monkeypatch.setattr(
        agent,
        "make_model",
        lambda: CheckedModel(
            responses=[AIMessage(content="Public guidance does not require your SSN.")]
        ),
    )

    async def run():
        graph = await agent.make_graph()
        config = {"configurable": {"thread_id": "ssn-redaction"}}
        result = await graph.ainvoke(
            {
                "messages": [
                    HumanMessage(content=f"I previously shared {_SYNTHETIC_SSN}"),
                    AIMessage(
                        content="I can help.",
                        additional_kwargs={"reasoning_content": _SYNTHETIC_SSN},
                    ),
                    HumanMessage(content=prompt),
                ],
            },
            config,
        )
        state = await graph.aget_state(config)
        for messages in (result["messages"], state.values["messages"]):
            serialized = json.dumps(
                [message.model_dump(mode="json") for message in messages]
            )
            assert _SYNTHETIC_SSN not in serialized
            assert compact_ssn not in serialized
            assert "[redacted SSN]" in serialized

    asyncio.run(run())
    assert model_inputs, "The provider must receive the public guidance request."
