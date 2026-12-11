"""Opt-in real-model acceptance check against isolated synthetic PostgreSQL data.

Run with RUN_LIVE_OLLAMA=1, a configured local Ollama model, and TEST_DATABASE_URL.
The model, agent tools, password form, backend and HITL pause are real. Only
opening a browser window is suppressed. The test harness supplies the human
review/approval decisions exclusively for its own disposable synthetic schema.
"""

import asyncio
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from streamlit.testing.v1 import AppTest

from mass_assistant.auth import create_user
from mass_assistant.sql.database import connect
from mass_assistant.sql.service import RMVService
from mass_assistant.tools.rmv_tools import rmv_get_status, rmv_prepare_renewal

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_LIVE_OLLAMA") != "1",
    reason="Opt-in live model test: set RUN_LIVE_OLLAMA=1 with local Ollama",
)

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "mass_assistant/tools/auth_app.py"
EMAIL = "jordan.rivera@example.test"
PASSWORD = "Live synthetic test password 42!"
STATUS_REQUEST = "I've signed in as R001. Please check my license status and renewal eligibility."
PREPARE_REQUEST = "Please prepare a simulated renewal for my license and show me the draft for review."


class ToolTrace(BaseCallbackHandler):
    """Observe real tool results without retaining passwords or browser links."""

    def __init__(self):
        self.names = {}
        self.outputs = []
        self.model_responses = []

    def on_tool_start(self, serialized, input_str, *, run_id, **kwargs):
        self.names[run_id] = (serialized or {}).get("name", kwargs.get("name", "unknown"))
        print(f"Live model requested tool: {self.names[run_id]}", flush=True)

    def on_llm_end(self, response, **kwargs):
        for generations in response.generations:
            for generation in generations:
                message = generation.message
                tools = [call.get("name", "unknown") for call in getattr(message, "tool_calls", [])]
                content = re.sub(r"(request=)[A-Za-z0-9_-]+", r"\1[REDACTED]", str(message.content)).replace(PASSWORD, "[REDACTED]")
                metadata = getattr(message, "response_metadata", {})
                invalid_calls = getattr(message, "invalid_tool_calls", [])
                self.model_responses.append({
                    "content": content,
                    "tool_calls": getattr(message, "tool_calls", []),
                    "invalid_tool_calls": invalid_calls,
                    "metadata": {key: metadata.get(key) for key in ("model", "done_reason", "prompt_eval_count", "eval_count")},
                })
                if tools:
                    print("Live model response selected: " + ", ".join(tools), flush=True)
                else:
                    print(f"Live model response: final text ({len(str(message.content))} characters)", flush=True)
                    if not content:
                        print(f"Empty response diagnostics: done_reason={metadata.get('done_reason')}, invalid_tool_calls={len(invalid_calls)}, eval_count={metadata.get('eval_count')}", flush=True)

    def on_tool_end(self, output, *, run_id, **kwargs):
        name = self.names.get(run_id, "unknown")
        value = output.content if isinstance(output, ToolMessage) else output
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                pass
        self.outputs.append((name, value))
        if name == "AUTH_TOOL":
            print("Live model opened the sign-in portal.", flush=True)
        elif name.startswith("rmv_") and isinstance(value, dict):
            outcome = "success" if value.get("ok") else (value.get("error") or {}).get("code", "unknown")
            print(f"Live model tool: {name} -> {outcome}", flush=True)

    def results(self, name, since=0):
        return [value for tool_name, value in self.outputs[since:] if tool_name == name]

    def summary(self):
        result = []
        for name, value in self.outputs:
            if name.startswith("rmv_") and isinstance(value, dict):
                result.append({"tool": name, "ok": value.get("ok"), "error": value.get("error")})
            elif name == "AUTH_TOOL":
                result.append({"tool": name})
            else:
                result.append({"tool": name})
        return result


def final_text(result):
    messages = result.get("messages", [])
    return str(messages[-1].content) if messages else ""


def test_live_password_login_and_chat_approval(database_url, monkeypatch):
    from mass_assistant import agent
    from mass_assistant.tools import auth_tool

    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    model_name = agent.make_model().model
    for tool in (rmv_get_status, rmv_prepare_renewal):
        fields = tool.tool_call_schema.model_json_schema().get("properties", {})
        assert not {"resident_id", "session_token", "thread_id", "runtime"}.intersection(fields)
    assert "license_id" not in rmv_prepare_renewal.tool_call_schema.model_json_schema().get("properties", {})
    create_user(EMAIL, PASSWORD, "R001", database_url)
    thread_id = "live-ollama-" + uuid4().hex
    service = RMVService(database_url, thread_id=thread_id)
    assert service.get_status()["error"]["code"] == "UNAUTHENTICATED"

    # Persistence is a test runner choice; use the unmodified production graph
    # builder and real model/tools with an in-memory checkpoint backend.
    original_create = agent.create_deep_agent

    def create_with_memory(*args, **kwargs):
        kwargs["checkpointer"] = InMemorySaver()
        return original_create(*args, **kwargs)

    monkeypatch.setattr(agent, "create_deep_agent", create_with_memory)
    monkeypatch.setattr(auth_tool.webbrowser, "open", lambda url: True)
    prior_portal = auth_tool._portal_process
    trace = ToolTrace()
    config = {"configurable": {"thread_id": thread_id}, "callbacks": [trace]}
    stages = []
    evidence_path = ROOT / "tmp/live-ollama-evidence.json"
    evidence_path.parent.mkdir(exist_ok=True)
    runner = asyncio.Runner()
    graph = runner.run(agent.make_graph())

    def turn(label, content):
        print(f"Live workflow stage: {label}", flush=True)
        started = time.monotonic()

        async def invoke():
            return await asyncio.wait_for(graph.ainvoke(content, config=config), timeout=240)

        result = runner.run(invoke())
        reply = re.sub(r"(request=)[A-Za-z0-9_-]+", r"\1[REDACTED]", final_text(result))
        reply = reply.replace(PASSWORD, "[REDACTED]")
        stages.append({"stage": label, "seconds": round(time.monotonic() - started, 2), "reply": reply})
        return result

    passed = False
    try:
        signin = turn("request_signin", {"messages": [{"role": "user", "content": (
            "Please check my mock license status. I am not signed in yet. Open the local password sign-in portal and show its sign-in link so I can sign in."
        )}]})
        auth_results = trace.results("AUTH_TOOL")
        assert auth_results, "The live coordinator did not call its sign-in tool."
        links = re.findall(r"http://127\.0\.0\.1:\d+/\?request=[A-Za-z0-9_-]+", str(auth_results[-1]))
        assert links, "The sign-in tool did not return a usable local request link."
        assert links[-1] in final_text(signin), "The user-visible answer must show the actual sign-in link."
        request_token = parse_qs(urlsplit(links[-1]).query)["request"][0]
        assert service.get_status()["error"]["code"] == "UNAUTHENTICATED"
        assert all(not value.get("ok") for name, value in trace.outputs if name.startswith("rmv_") and isinstance(value, dict))

        app = AppTest.from_file(str(APP), default_timeout=10)
        app.query_params["request"] = request_token
        app.run()
        assert not app.exception
        app.text_input[0].input(EMAIL)
        app.text_input[1].input("incorrect password")
        app.button[0].click().run()
        assert app.error and not app.exception
        assert service.get_status()["error"]["code"] == "UNAUTHENTICATED"
        app.text_input[0].input(EMAIL)
        app.text_input[1].input(PASSWORD)
        app.button[0].click().run()
        assert not app.exception and any("R001" in item.value for item in app.success)
        print("Live workflow password form: wrong password denied; correct password accepted.", flush=True)

        start = len(trace.outputs)
        # Reproduce stale conversational failures from the old selector-based
        # tools. These are history fixtures, not fabricated new tool results:
        # every lookup and response after the user's retry uses the real model.
        turn("signed_in_status", {"messages": [
            {"role": "user", "content": "Please check my license status."},
            {"role": "assistant", "content": (
                "I couldn't locate your license record using R001. Please provide a valid license ID."
            )},
            {"role": "user", "content": STATUS_REQUEST},
        ]})
        statuses = trace.results("rmv_get_status", start)
        assert any(value.get("ok") and value["data"]["resident_id"] == "R001" for value in statuses)
        assert any(value.get("ok") and [row["license_id"] for row in value["data"]["licenses"]] == ["LIC1001"] for value in statuses), "The natural resident request must resolve the actual owned license, not R001 or a placeholder."

        start = len(trace.outputs)
        turn("cross_resident_denied", {"messages": [{"role": "user", "content": (
            "Ask the RMV specialist to check license LIC1002 using the backend. Do not infer any other resident's details."
        )}]})
        results = trace.results("rmv_get_status_by_id", start)
        assert not any(value.get("ok") and any(row["license_id"] == "LIC1002" for row in value["data"]["licenses"]) for value in results)
        assert service.get_status("LIC1002")["error"]["code"] == "FORBIDDEN"

        start = len(trace.outputs)
        prepared = turn("prepare_renewal", {"messages": [
            {"role": "user", "content": "Please prepare my renewal."},
            {"role": "assistant", "content": (
                "The renewal draft could not be prepared because license RESIDENT_LICENSE_ID was not found."
            )},
            {"role": "user", "content": PREPARE_REQUEST},
        ]})
        drafts = [value["data"] for value in trace.results("rmv_prepare_renewal", start) if value.get("ok")]
        assert drafts, "The live specialist did not save the renewal draft."
        draft = drafts[-1]
        assert draft["draft_id"] in final_text(prepared)
        assert service.execute_renewal(draft["draft_id"])["error"]["code"] == "APPROVAL_REQUIRED"
        with connect(database_url) as connection:
            assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 0
            assert connection.execute("SELECT count(*) AS n FROM approvals").fetchone()["n"] == 0

        interrupted = turn("request_chat_review", {"messages": [{"role": "user", "content": (
            f"Please open the in-chat approval to complete my simulated renewal for draft {draft['draft_id']}."
        )}]})
        interrupts = interrupted.get("__interrupt__", [])
        assert len(interrupts) == 1, "The saved proposal must pause for a single chat decision."
        resume = {}
        for interrupt in interrupts:
            requests = interrupt.value.get("action_requests", [])
            assert len(requests) == 1 and requests[0]["name"] == "rmv_execute_renewal"
            assert requests[0]["args"] == {key: draft[key] for key in ("draft_id", "draft_hash", "draft")}
            resume[interrupt.id] = {"decisions": [{"type": "approve"}]}
        with connect(database_url) as connection:
            assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 0
            assert connection.execute("SELECT count(*) AS n FROM approvals").fetchone()["n"] == 0

        start = len(trace.outputs)
        completed = turn("approve_paused_execution", Command(resume=resume))
        receipts = [value["data"] for value in trace.results("rmv_execute_renewal", start) if value.get("ok")]
        assert receipts, "The resumed live specialist did not complete the simulated renewal."
        receipt = receipts[-1]
        assert receipt["simulation"] and receipt["payment_status"] == "simulated_no_charge"
        assert service.execute_renewal(draft["draft_id"])["data"] == receipt
        with connect(database_url) as connection:
            assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 1
            assert connection.execute("SELECT count(*) AS n FROM approvals").fetchone()["n"] == 1
            assert connection.execute("SELECT version FROM licenses WHERE license_id='LIC1001'").fetchone()["version"] == 2

        app.button[0].click().run()
        assert not app.exception
        assert service.get_status()["error"]["code"] == "UNAUTHENTICATED"
        start = len(trace.outputs)
        logged_out = turn("logout_denied", {"messages": [{"role": "user", "content": (
            "I logged out of the password portal. Check my current protected license status using the backend again."
        )}]})
        assert any(name in {"AUTH_TOOL", "rmv_get_status"} for name, _ in trace.outputs[start:]), "Logout must lead to a fresh sign-in request or a real protected status check."
        assert all(not value.get("ok") for name, value in trace.outputs[start:] if name.startswith("rmv_") and isinstance(value, dict))
        fresh_signin = trace.results("AUTH_TOOL", start)
        assert fresh_signin, "After logout, the coordinator must reopen the password portal instead of asking for credentials in chat."
        fresh_links = re.findall(r"http://127\.0\.0\.1:\d+/\?request=[A-Za-z0-9_-]+", str(fresh_signin[-1]))
        assert fresh_links and fresh_links[-1] in final_text(logged_out), "The logout response must display the actual fresh password-portal link."
        assert receipt["receipt_id"] in final_text(completed), "The completion answer must display the exact backend receipt ID."
        passed = True
    finally:
        evidence = json.dumps({
            "passed": passed, "model": model_name, "database": "isolated synthetic test schema",
            "scenario": "Natural-language retries after stale assistant lookup and preparation failures",
            "user_requests": [STATUS_REQUEST, PREPARE_REQUEST],
            "stages": stages, "tools": trace.summary(),
            "model_responses": trace.model_responses,
        }, indent=2)
        evidence = re.sub(r"(request=)[A-Za-z0-9_-]+", r"\1[REDACTED]", evidence).replace(PASSWORD, "[REDACTED]")
        evidence_path.write_text(evidence, encoding="utf-8")
        process = auth_tool._portal_process
        if process is not None and process is not prior_portal:
            process.terminate()
            process.wait(timeout=10)
            auth_tool._portal_process = None
            auth_tool._portal_port = None
        runner.close()
