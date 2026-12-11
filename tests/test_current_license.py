"""Normal agent requests select the authenticated resident's actual license."""

import json

import pytest
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from mass_assistant.auth import authenticate, create_user
from mass_assistant.sql.database import connect
from mass_assistant.sql.service import RMVService
from mass_assistant.tools.rmv_tools import (
    RMV_TOOLS,
    rmv_get_status,
    rmv_get_status_by_id,
    rmv_prepare_renewal,
)

PASSWORD = "Current license regression password 42!"


def tool_graph():
    builder = StateGraph(MessagesState)
    builder.add_node("tools", ToolNode(RMV_TOOLS))
    builder.add_edge(START, "tools")
    builder.add_edge("tools", END)
    return builder.compile()


def invoke_tool(graph, thread_id, name, arguments=None):
    message = AIMessage(content="", tool_calls=[{
        "name": name, "args": arguments or {}, "id": "current-license-call",
    }])
    result = graph.invoke(
        {"messages": [message]},
        config={"configurable": {"thread_id": thread_id}},
    )
    return json.loads(result["messages"][-1].content)


def test_only_specific_status_lookup_accepts_a_license_id():
    assert not rmv_get_status.tool_call_schema.model_json_schema()["properties"]
    assert set(rmv_get_status_by_id.tool_call_schema.model_json_schema()["properties"]) == {"license_id"}
    assert set(rmv_prepare_renewal.tool_call_schema.model_json_schema()["properties"]) == {"delivery_method"}


@pytest.mark.parametrize("resident_id,license_id", [("R001", "LIC1001"), ("R002", "LIC1002")])
def test_current_tools_resolve_owned_license_without_model_guessing(database_url, monkeypatch, resident_id, license_id):
    monkeypatch.setenv("DATABASE_URL", database_url)
    with connect(database_url) as connection:
        email = connection.execute("SELECT email FROM residents WHERE resident_id=%s", (resident_id,)).fetchone()["email"]
    create_user(email, PASSWORD, resident_id, database_url)
    thread_id = "current-license-" + resident_id
    assert authenticate(email, PASSWORD, database_url, thread_id=thread_id)
    graph = tool_graph()

    status = invoke_tool(graph, thread_id, "rmv_get_status")
    assert status["ok"]
    assert status["data"]["resident_id"] == resident_id
    assert [row["license_id"] for row in status["data"]["licenses"]] == [license_id]

    other_license = "LIC1002" if license_id == "LIC1001" else "LIC1001"
    invalid = invoke_tool(graph, thread_id, "rmv_get_status_by_id", {"license_id": resident_id})
    assert invalid["error"]["code"] == "INVALID_INPUT"
    denied = invoke_tool(graph, thread_id, "rmv_get_status_by_id", {"license_id": other_license})
    assert denied["error"]["code"] == "FORBIDDEN"
    assert denied["data"] is None
    draft = invoke_tool(graph, thread_id, "rmv_prepare_renewal")
    assert draft["ok"]
    assert draft["data"]["draft"]["resident_id"] == resident_id
    assert draft["data"]["draft"]["license_id"] == license_id
    with connect(database_url) as connection:
        saved = connection.execute("SELECT resident_id,license_id FROM renewal_drafts").fetchall()
        assert saved == [{"resident_id": resident_id, "license_id": license_id}]
        assert connection.execute(
            "SELECT entity_id FROM audit_events WHERE event_type = 'get_status' AND outcome = 'FORBIDDEN'"
        ).fetchone() == {"entity_id": other_license}
        assert connection.execute("SELECT count(*) AS n FROM approvals").fetchone()["n"] == 0
        assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 0


def test_current_tools_still_require_database_authentication(database_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", database_url)
    graph = tool_graph()
    for name in ("rmv_get_status", "rmv_prepare_renewal"):
        result = invoke_tool(graph, "unsigned-current-license", name)
        assert result["error"]["code"] == "UNAUTHENTICATED"
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM renewal_drafts").fetchone()["n"] == 0
        assert [row["outcome"] for row in connection.execute("SELECT outcome FROM audit_events ORDER BY event_id")] == ["UNAUTHENTICATED", "UNAUTHENTICATED"]


def test_current_service_preparation_matches_explicit_owned_license(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)
    current = service.prepare_renewal()
    assert current["ok"]
    explicit = service.prepare_renewal("LIC1001")
    assert explicit["ok"]
    assert current["data"]["draft_id"] == explicit["data"]["draft_id"]
    assert current["data"]["draft_hash"] == explicit["data"]["draft_hash"]
    assert current["data"]["draft"] == explicit["data"]["draft"]


def test_current_preparation_without_a_license_does_not_guess_another_resident(database_url, signed_in):
    with connect(database_url) as connection:
        connection.execute("DELETE FROM licenses WHERE resident_id='R001'")
    result = RMVService(database_url, session_token=signed_in).prepare_renewal()
    assert result["error"]["code"] == "NOT_FOUND"
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM renewal_drafts").fetchone()["n"] == 0
        assert connection.execute("SELECT resident_id,outcome FROM audit_events").fetchone() == {"resident_id": "R001", "outcome": "NOT_FOUND"}


def test_multiple_owned_licenses_require_selection_without_creating_a_draft(database_url, signed_in):
    with connect(database_url) as connection:
        connection.execute(
            "INSERT INTO licenses VALUES ('LIC1999','R001','DEMO-MA-1999','D','active','2026-11-05','online',1)"
        )
    result = RMVService(database_url, session_token=signed_in).prepare_renewal()
    assert result["error"]["code"] == "LICENSE_SELECTION_REQUIRED"
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM renewal_drafts").fetchone()["n"] == 0
        assert connection.execute("SELECT outcome FROM audit_events").fetchone()["outcome"] == "LICENSE_SELECTION_REQUIRED"
    # Trusted callers can still explicitly choose an owned license.
    explicit = RMVService(database_url, session_token=signed_in).prepare_renewal("LIC1001")
    assert explicit["ok"] and explicit["data"]["draft"]["license_id"] == "LIC1001"


def test_current_preparation_preserves_existing_eligibility_blockers(database_url):
    create_user("theo.bennett@example.test", PASSWORD, "R003", database_url)
    token = authenticate("theo.bennett@example.test", PASSWORD, database_url)
    result = RMVService(database_url, session_token=token).prepare_renewal()
    assert result["error"]["code"] == "NOT_ELIGIBLE"
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM renewal_drafts").fetchone()["n"] == 0
        assert connection.execute("SELECT resident_id,outcome FROM audit_events").fetchone() == {"resident_id": "R003", "outcome": "NOT_ELIGIBLE"}
