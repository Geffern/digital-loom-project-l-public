"""Exercise the actual Streamlit form and LangGraph runtime identity bridge."""

import json
from pathlib import Path

from langchain_core.messages import AIMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from streamlit.testing.v1 import AppTest

from mass_assistant.auth import create_login_request, create_user
from mass_assistant.sql.service import RMVService
from mass_assistant.tools.rmv_tools import RMV_TOOLS

APP = Path(__file__).resolve().parents[1] / "mass_assistant" / "tools" / "auth_app.py"
EMAIL = "jordan.rivera@example.test"
PASSWORD = "Correct horse battery staple 42!"


def test_streamlit_password_form_signs_in_and_logout_revokes_chat(database_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", database_url)
    create_user(EMAIL, PASSWORD, "R001", database_url)
    request = create_login_request("portal-thread", database_url)
    app = AppTest.from_file(str(APP))
    app.query_params["request"] = request
    app.run()
    assert not app.exception
    app.text_input[0].input(EMAIL)
    app.text_input[1].input("incorrect password")
    app.button[0].click().run()
    assert not app.exception
    assert app.error
    assert RMVService(database_url, thread_id="portal-thread").get_status()["error"]["code"] == "UNAUTHENTICATED"

    app.text_input[0].input(EMAIL)
    app.text_input[1].input(PASSWORD)
    app.button[0].click().run()
    assert not app.exception
    assert any("R001" in result.value for result in app.success)
    assert RMVService(database_url, thread_id="portal-thread").get_status()["ok"]
    assert not app.text_input  # The successful rerun removes password entry.

    app.button[0].click().run()
    assert not app.exception
    assert RMVService(database_url, thread_id="portal-thread").get_status()["error"]["code"] == "UNAUTHENTICATED"


def test_rmv_tool_schemas_do_not_allow_model_supplied_identity():
    for tool in RMV_TOOLS:
        properties = tool.tool_call_schema.model_json_schema().get("properties", {})
        assert not {"runtime", "resident_id", "session_token", "thread_id"}.intersection(properties), tool.name


def test_langgraph_tool_node_uses_runtime_thread_signin(database_url, monkeypatch):
    from mass_assistant.auth import complete_login

    monkeypatch.setenv("DATABASE_URL", database_url)
    create_user(EMAIL, PASSWORD, "R001", database_url)
    request = create_login_request("runtime-thread", database_url)
    complete_login(request, EMAIL, PASSWORD, database_url)
    builder = StateGraph(MessagesState)
    builder.add_node("tools", ToolNode(RMV_TOOLS))
    builder.add_edge(START, "tools")
    builder.add_edge("tools", END)
    node = builder.compile()
    message = AIMessage(content="", tool_calls=[{"name": "rmv_get_status", "args": {}, "id": "lookup"}])
    result = node.invoke({"messages": [message]}, config={"configurable": {"thread_id": "runtime-thread"}})
    payload = json.loads(result["messages"][-1].content)
    assert payload["ok"]
    assert payload["data"]["resident_id"] == "R001"
    other = node.invoke({"messages": [message]}, config={"configurable": {"thread_id": "other-runtime-thread"}})
    assert json.loads(other["messages"][-1].content)["error"]["code"] == "UNAUTHENTICATED"
