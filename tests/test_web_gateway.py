"""Exercise the gateway with real PostgreSQL and a deterministic private graph."""

from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from mass_assistant.auth import get_thread_resident
from mass_assistant.demo_logins import seed_demo_logins
from mass_assistant.sql.database import connect, expand_demo_residents
from mass_assistant.sql.service import RMVService
from mass_assistant.web import server

ORIGIN = "http://127.0.0.1"


class LocalAgent:
    def __init__(self, database_url):
        self.database_url = database_url
        self.threads = {}

    async def create_thread(self):
        thread = str(uuid4())
        self.threads[thread] = {"messages": [], "approval": None}
        return thread

    async def get_chat(self, thread):
        return self.threads[thread]

    async def send_message(self, thread, message):
        chat = self.threads[thread]
        chat["messages"].append({"role": "user", "text": message})
        if message == "review":
            draft = RMVService(self.database_url, thread_id=thread).prepare_renewal()["data"]
            fields = "license_id", "fee_cents", "delivery_method", "new_expires_on"
            chat["approval"] = {"id": str(uuid4()), "draft_id": draft["draft_id"],
                                **{key: draft["draft"][key] for key in fields}}
            chat["draft_hash"] = draft["draft_hash"]
        return chat

    async def decide(self, thread, interrupt_id, decision):
        chat = self.threads[thread]
        assert chat["approval"]["id"] == interrupt_id
        service = RMVService(self.database_url, thread_id=thread)
        draft_id = chat["approval"]["draft_id"]
        if decision == "approve":
            result = service.approve_and_execute_renewal(draft_id, chat["draft_hash"])
        else:
            assert decision == "reject"
            result = service.reject_renewal(draft_id, chat["draft_hash"])
        assert result["ok"]
        chat["approval"] = None
        return chat

    async def close(self):
        pass


@pytest.fixture
def website(monkeypatch, database_url):
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("WEB_ORIGIN", ORIGIN)
    monkeypatch.setenv("WEB_SESSION_SECRET", "fixture-key-for-isolated-website-tests-abc")
    monkeypatch.delenv("WEB_INVITE_CODE", raising=False)
    monkeypatch.setattr(server, "AgentClient", lambda _: LocalAgent(database_url))
    return server.app


def _visitor(app):
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def test_private_visitor_draft_receipt_and_message_limit(website, database_url):
    with _visitor(website) as first, _visitor(website) as second:
        assert first.get("/api/session").json()["remaining"] == 20
        assert second.get("/api/session").json()["remaining"] == 20
        assert first.post("/api/chat", json={"message": "cross-origin"}, headers={"Origin": "https://example.org"}).status_code == 403
        assert first.post("/api/demo-sign-in", json={}).json()["signed_in"]
        assert second.post("/api/demo-sign-in", json={}).json()["signed_in"]

        for _ in range(19):
            assert first.post("/api/chat", json={"message": "guidance"}).status_code == 200
        paused = first.post("/api/chat", json={"message": "review"}).json()
        assert paused["remaining"] == 0
        assert paused["receipt"] is None
        review = paused["review"]
        assert review == first.get("/api/session").json()["review"]
        assert second.get("/api/session").json()["review"] is None

        decision = {"decision": "approve", "review_id": review["id"]}
        assert second.post("/api/decision", json=decision).status_code == 409
        approved = first.post("/api/decision", json=decision).json()
        assert approved["review"] is None
        assert approved["receipt"]["payment_status"] == "simulated_no_charge"
        assert approved["receipt"] == first.get("/api/session").json()["receipt"]
        assert second.get("/api/session").json()["receipt"] is None
        assert first.post("/api/decision", json=decision).status_code == 409
        assert first.post("/api/chat", json={"message": "over budget"}).status_code == 429

        signed_out = first.post("/api/sign-out", json={}).json()
        assert signed_out["messages"] == []
        assert signed_out["receipt"] is None
        assert not signed_out["signed_in"]
        assert signed_out["remaining"] == 0
        with connect(database_url) as connection:
            receipts = connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"]
            assert receipts == 1


def test_invite_mode_and_existing_fixture_bootstrap(website, database_url, monkeypatch):
    monkeypatch.setenv("WEB_INVITE_CODE", "invite-test-code")
    with _visitor(website) as browser:
        assert browser.get("/api/session").json()["access_required"]
        assert browser.post("/api/demo-sign-in", json={}).status_code == 403
        assert browser.post("/api/access", json={"code": "wrong"}).status_code == 403
        assert not browser.post("/api/access", json={"code": "invite-test-code"}).json()["access_required"]
        assert browser.post("/api/demo-sign-in", json={}).json()["signed_in"]

    result = seed_demo_logins("test-website-sign-in-password", database_url)
    assert len(result["accounts"]) == 30
    assert expand_demo_residents(database_url)["residents_total"] == 30


def test_seeded_credentials_bind_only_the_visitors_existing_chat(website, database_url):
    password = "synthetic-website-test-password"
    seed_demo_logins(password, database_url)
    email = "jordan.rivera@example.test"

    with _visitor(website) as first, _visitor(website) as second:
        assert first.get("/api/session").status_code == 200
        assert second.get("/api/session").status_code == 200
        guest = first.post("/api/chat", json={"message": "guidance"}).json()
        with connect(database_url) as connection:
            thread_id = connection.execute(
                "SELECT thread_id FROM web_visitors WHERE thread_id IS NOT NULL",
            ).fetchone()["thread_id"]

        assert first.post("/api/sign-in", json={"email": email, "password": "wrong-password"}).status_code == 401
        assert first.get("/api/session").json() == guest
        assert get_thread_resident(thread_id, database_url) is None

        signed_in = first.post("/api/sign-in", json={"email": email, "password": password})
        assert signed_in.status_code == 200
        assert signed_in.json()["signed_in"]
        assert signed_in.json()["messages"] == guest["messages"]
        assert password not in signed_in.text
        assert get_thread_resident(thread_id, database_url) == "R001"
        review = first.post("/api/chat", json={"message": "review"}).json()["review"]
        assert review["license_id"] == "LIC1001"
        other = second.get("/api/session").json()
        assert not other["signed_in"]
        assert other["messages"] == []
        assert other["review"] is None

        signed_out = first.post("/api/sign-out", json={}).json()
        assert not signed_out["signed_in"]
        assert signed_out["messages"] == []
        assert signed_out["review"] is None
        assert get_thread_resident(thread_id, database_url) is None


@pytest.mark.parametrize("expired", [False, True], ids=["missing-cookie", "expired-visitor"])
def test_sign_out_recovers_without_an_active_visitor(website, database_url, expired):
    with _visitor(website) as browser:
        if expired:
            assert browser.get("/api/session").status_code == 200
            assert browser.post("/api/demo-sign-in", json={}).json()["signed_in"]
            with connect(database_url) as connection:
                connection.execute("UPDATE web_visitors SET expires_at = CURRENT_TIMESTAMP")
        old_cookie = browser.cookies.get(server.COOKIE)

        assert browser.post("/api/chat", json={"message": "guidance"}).status_code == 401
        assert browser.post("/api/sign-out", json={}, headers={"Origin": "https://example.org"}).status_code == 403
        assert browser.cookies.get(server.COOKIE) == old_cookie

        signed_out = browser.post("/api/sign-out", json={})
        assert signed_out.status_code == 200
        assert signed_out.json() == {
            "messages": [], "signed_in": False, "remaining": 20, "limit": 20,
            "review": None, "receipt": None, "access_required": False,
        }
        assert browser.cookies[server.COOKIE] != old_cookie
        assert browser.post("/api/chat", json={"message": "guidance"}).status_code == 200


def test_sign_out_clears_the_private_thread_when_invite_changes(website, database_url, monkeypatch):
    monkeypatch.setenv("WEB_INVITE_CODE", "old-invite")
    with _visitor(website) as browser:
        assert browser.get("/api/session").json()["access_required"]
        assert not browser.post("/api/access", json={"code": "old-invite"}).json()["access_required"]
        assert browser.post("/api/demo-sign-in", json={}).json()["signed_in"]
        assert browser.post("/api/chat", json={"message": "review"}).json()["review"]
        old_cookie = browser.cookies[server.COOKIE]
        with connect(database_url) as connection:
            thread_id = connection.execute("SELECT thread_id FROM web_visitors").fetchone()["thread_id"]
        assert get_thread_resident(thread_id, database_url)

    monkeypatch.setenv("WEB_INVITE_CODE", "new-invite")
    with _visitor(website) as browser:
        browser.cookies.set(server.COOKIE, old_cookie)
        gated = browser.get("/api/session").json()
        assert gated["access_required"]
        assert gated["messages"] == []
        assert gated["review"] is None
        assert browser.post("/api/chat", json={"message": "guidance"}).status_code == 403

        signed_out = browser.post("/api/sign-out", json={})
        assert signed_out.status_code == 200
        assert signed_out.json() == gated
        assert browser.cookies[server.COOKIE] == old_cookie
        assert get_thread_resident(thread_id, database_url) is None

        unlocked = browser.post("/api/access", json={"code": "new-invite"}).json()
        assert not unlocked["access_required"]
        assert not unlocked["signed_in"]
        assert unlocked["messages"] == []
        assert unlocked["review"] is None
        assert unlocked["receipt"] is None
        assert unlocked["remaining"] == gated["remaining"] == 19


def test_rejecting_a_pending_review_at_the_limit_never_renews(website, database_url):
    with _visitor(website) as browser:
        assert browser.get("/api/session").status_code == 200
        assert browser.post("/api/demo-sign-in", json={}).json()["signed_in"]
        for _ in range(19):
            assert browser.post("/api/chat", json={"message": "guidance"}).status_code == 200
        paused = browser.post("/api/chat", json={"message": "review"}).json()
        review = paused["review"]
        assert paused["remaining"] == 0
        assert browser.post("/api/chat", json={"message": "guidance"}).status_code == 409

        decision = {"decision": "reject", "review_id": review["id"]}
        rejected = browser.post("/api/decision", json=decision)
        assert rejected.status_code == 200
        assert rejected.json()["review"] is None
        assert rejected.json()["receipt"] is None
        assert rejected.json()["remaining"] == 0
        assert browser.post("/api/decision", json=decision).status_code == 409
        assert browser.post("/api/chat", json={"message": "guidance"}).status_code == 429

    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 0
        assert connection.execute("SELECT count(*) AS n FROM approvals").fetchone()["n"] == 0
        version = connection.execute(
            "SELECT version FROM licenses WHERE license_id = %s", (review["license_id"],),
        ).fetchone()["version"]
        assert version == 1
        event = connection.execute(
            "SELECT outcome FROM audit_events WHERE event_type = 'reject_renewal' AND entity_id = %s",
            (review["draft_id"],),
        ).fetchone()
        assert event["outcome"] == "success"
