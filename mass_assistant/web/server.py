"""Same-origin gateway between demo visitors and the private assistant API."""

import hmac
import json
import logging
import os
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from mass_assistant.auth import authenticate, get_thread_resident, logout_thread
from mass_assistant.sql.database import configured_database_url, connect
from mass_assistant.web.agent_client import AgentClient, AgentError, ApprovalConflict
from mass_assistant.web.sessions import DAILY_LIMIT, VisitorStore

ASSETS = Path(__file__).resolve().parent / "static"
COOKIE = "project_l_visitor"
MAX_MESSAGE_LENGTH = 2_000
MAX_REQUEST_BYTES = 12_000
LOG = logging.getLogger(__name__)


def _origin(value: str) -> str:
    parsed = urlsplit(value)
    allowed_http = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (parsed.scheme != "https" and not allowed_http) or not parsed.hostname or parsed.username:
        raise ValueError("WEB_ORIGIN must be an HTTPS origin or an HTTP loopback origin.")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("WEB_ORIGIN must contain only a scheme and authority.")
    return f"{parsed.scheme}://{parsed.netloc}"


async def _read_json(request: Request) -> dict:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected a JSON request.")
    parts = bytearray()
    async for chunk in request.stream():
        if len(parts) + len(chunk) > MAX_REQUEST_BYTES:
            raise HTTPException(413, "This request is too large.")
        parts.extend(chunk)
    try:
        body = json.loads(parts)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise HTTPException(400, "Invalid JSON request.") from exc
    if not isinstance(body, dict):
        raise HTTPException(400, "Invalid JSON request.")
    return body


def _summary_receipt(database_url: str, draft_id: str | None, resident_id: str | None):
    if not draft_id or not resident_id:
        return None
    with connect(database_url) as connection:
        record = connection.execute(
            "SELECT receipt_json FROM receipts WHERE draft_id = %s AND resident_id = %s",
            (draft_id, resident_id),
        ).fetchone()
    if not record:
        return None
    receipt = json.loads(record["receipt_json"])
    if receipt.get("simulation") is not True or receipt.get("payment_status") != "simulated_no_charge":
        return None
    return {key: receipt[key] for key in ("receipt_id", "new_expires_on", "payment_status", "delivery_method")}


class Website:
    def __init__(self, database_url: str, agent: AgentClient, store: VisitorStore, *, origin: str, secret: str,
                 invite_code: str, proxy_ip: str):
        self.database_url = database_url
        self.agent = agent
        self.store = store
        self.origin = _origin(origin)
        self.secure = self.origin.startswith("https://")
        self.invite_code = invite_code
        self.invite_digest = hmac.digest(secret.encode(), ("invite:" + invite_code).encode(), "sha256").hex()
        self.proxy_ip = str(ip_address(proxy_ip)) if proxy_ip else None

    def client_ip(self, request: Request) -> str:
        if request.client is None:
            return "unknown"
        address = request.client.host
        if address == self.proxy_ip:
            address = request.headers.get("x-project-l-client-ip", address)
        try:
            return str(ip_address(address))
        except ValueError:
            return "unknown"

    def allow_origin(self, request: Request) -> None:
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "Open the demo directly to continue.")
        if request.method == "POST" and request.headers.get("origin") != self.origin:
            raise HTTPException(403, "Open the demo directly to continue.")

    def requires_access(self, visitor) -> bool:
        return bool(self.invite_code and visitor.access_digest != self.invite_digest)

    async def snapshot(self, visitor, chat=None) -> dict:
        remaining = await self.store.remaining(visitor)
        if self.requires_access(visitor):
            return {"messages": [], "signed_in": False, "remaining": remaining, "limit": DAILY_LIMIT,
                    "review": None, "receipt": None, "access_required": True}
        receipt = await run_in_threadpool(_summary_receipt, self.database_url, visitor.pending_receipt, visitor.resident_id)
        if chat is None and visitor.thread_id:
            chat = await self.agent.get_chat(visitor.thread_id)
        return {"messages": chat["messages"] if chat else [], "signed_in": bool(visitor.resident_id),
                "remaining": remaining, "limit": DAILY_LIMIT,
                "review": chat["approval"] if chat and visitor.resident_id else None,
                "receipt": receipt, "access_required": False}

    async def with_session(self, request: Request, action: Callable[..., Awaitable[dict]]) -> JSONResponse:
        self.allow_origin(request)
        token = request.cookies.get(COOKIE)
        visitor = await self.store.lookup(token) if token else None
        new_cookie = None
        if visitor is None:
            if request.method != "GET" and action != self.sign_out:
                raise HTTPException(401, "Your demo session expired. Reload the page to continue.")
            visitor, new_cookie = await self.store.create(self.client_ip(request))
        async with self.store.lock(visitor) as visitor:
            if self.requires_access(visitor) and action not in {self.session, self.access, self.sign_out}:
                raise HTTPException(403, "Enter the demo access code to continue.")
            if visitor.resident_id and not self.requires_access(visitor):
                resident = await run_in_threadpool(get_thread_resident, visitor.thread_id, self.database_url)
                if resident != visitor.resident_id:
                    visitor = await self.store.rotate_thread(visitor)
            body = await _read_json(request) if request.method == "POST" else {}
            result = await action(request, visitor, body)
        response = JSONResponse(result)
        if new_cookie:
            response.set_cookie(COOKIE, new_cookie, max_age=7 * 86400, httponly=True, secure=self.secure,
                                samesite="lax", path="/")
        return response

    async def session(self, request, visitor, body):
        return await self.snapshot(visitor)

    async def ensure_thread(self, visitor):
        if visitor.thread_id:
            return visitor
        return await self.store.set_thread(visitor, await self.agent.create_thread())

    async def chat(self, request, visitor, body):
        message = body.get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_LENGTH:
            raise HTTPException(400, f"Enter a message of up to {MAX_MESSAGE_LENGTH:,} characters.")
        if visitor.thread_id and (await self.agent.get_chat(visitor.thread_id))["approval"]:
            raise HTTPException(409, "Approve or reject the saved draft before sending a new message.")
        if not await self.store.consume_message(visitor, self.client_ip(request)):
            raise HTTPException(429, "The chat limit was reached. You can still approve a saved draft or view a receipt.")
        visitor = await self.ensure_thread(visitor)
        chat = await self.agent.send_message(visitor.thread_id, message.strip())
        if visitor.resident_id:
            resident = await run_in_threadpool(get_thread_resident, visitor.thread_id, self.database_url)
            if resident != visitor.resident_id:
                return await self.snapshot(await self.store.rotate_thread(visitor))
        return await self.snapshot(visitor, chat)

    async def sign_in(self, request, visitor, body):
        email, password = body.get("email"), body.get("password")
        if not isinstance(email, str) or not isinstance(password, str) or not email.strip() or len(email) > 254 or not password or len(password) > 256:
            raise HTTPException(400, "Enter your demo email and password.")
        if visitor.resident_id:
            raise HTTPException(409, "Sign out before switching to another demo account.")
        if not await self.store.consume_login(visitor, self.client_ip(request)):
            raise HTTPException(429, "Too many sign-in attempts. Try again later.")
        visitor = await self.ensure_thread(visitor)
        token = await run_in_threadpool(
            authenticate, email, password, self.database_url, thread_id=visitor.thread_id,
        )
        if not token:
            raise HTTPException(401, "The demo email or password was incorrect.")
        resident = await run_in_threadpool(get_thread_resident, visitor.thread_id, self.database_url)
        if not resident:
            raise HTTPException(401, "Unable to sign in to this demo account.")
        return await self.snapshot(await self.store.set_resident(visitor, resident))

    async def demo_sign_in(self, request, visitor, body):
        if visitor.resident_id:
            return await self.snapshot(visitor)
        if not await self.store.consume_login(visitor, self.client_ip(request)):
            raise HTTPException(429, "Too many sign-in attempts. Try again later.")
        visitor = await self.ensure_thread(visitor)
        return await self.snapshot(await self.store.provision_demo(visitor))

    async def sign_out(self, request, visitor, body):
        if visitor.thread_id:
            await run_in_threadpool(logout_thread, visitor.thread_id, self.database_url)
        return await self.snapshot(await self.store.rotate_thread(visitor))

    async def decision(self, request, visitor, body):
        decision, review_id = body.get("decision"), body.get("review_id")
        if decision not in ("approve", "reject") or not isinstance(review_id, str) or len(review_id) > 100:
            raise HTTPException(400, "Choose Approve or Reject on the current saved draft.")
        if not visitor.resident_id or not visitor.thread_id:
            raise HTTPException(403, "Sign in to review your draft.")
        chat = await self.agent.get_chat(visitor.thread_id)
        review = chat["approval"]
        if not review or review["id"] != review_id:
            raise HTTPException(409, "This review is no longer pending. Reload to see its status.")
        if decision == "approve":
            visitor = await self.store.set_pending_receipt(visitor, review["draft_id"])
        try:
            chat = await self.agent.decide(visitor.thread_id, review_id, decision)
        except AgentError:
            receipt = await run_in_threadpool(_summary_receipt, self.database_url, visitor.pending_receipt, visitor.resident_id)
            if receipt is None or decision != "approve":
                raise
            chat = {"messages": chat["messages"], "approval": None}
        return await self.snapshot(visitor, chat)

    async def access(self, request, visitor, body):
        if not self.requires_access(visitor):
            return await self.snapshot(visitor)
        code = body.get("code")
        if not isinstance(code, str) or len(code) > 200:
            raise HTTPException(400, "Enter the demo access code.")
        if not await self.store.consume_login(visitor, self.client_ip(request)):
            raise HTTPException(429, "Too many access attempts. Try again later.")
        if not hmac.compare_digest(code.encode(), self.invite_code.encode()):
            raise HTTPException(403, "The demo access code was incorrect.")
        return await self.snapshot(await self.store.authorize(visitor, self.invite_digest))


async def _home(request):
    return FileResponse(ASSETS / "index.html", media_type="text/html", headers={"cache-control": "no-cache"})


async def _health(request):
    return JSONResponse({"ok": True})


async def _error(request, error):
    return JSONResponse({"error": error.detail}, status_code=error.status_code)


def _endpoint(action_name):
    async def run(request):
        site = request.app.state.site
        try:
            return await site.with_session(request, getattr(site, action_name))
        except ApprovalConflict as exc:
            raise HTTPException(409, "This review is no longer pending. Reload to see its status.") from exc
        except (AgentError, psycopg.Error) as exc:
            LOG.warning("Demo %s failed (%s)", action_name, type(exc).__name__)
            raise HTTPException(503, "The demo is temporarily unavailable. Try again shortly.") from exc
    return run


@asynccontextmanager
async def _lifespan(app):
    database_url = configured_database_url()
    secret = os.environ["WEB_SESSION_SECRET"]
    if len(secret) < 32:
        raise ValueError("WEB_SESSION_SECRET must contain at least 32 characters.")
    agent = AgentClient(os.environ.get("AGENT_API_URL", "http://127.0.0.1:2024"))
    store = VisitorStore(database_url, secret)
    try:
        await store.initialize()
        app.state.site = Website(
            database_url, agent, store, origin=os.environ["WEB_ORIGIN"], secret=secret,
            invite_code=os.environ.get("WEB_INVITE_CODE", ""), proxy_ip=os.environ.get("WEB_PROXY_IP", ""),
        )
        yield
    finally:
        await agent.close()


app = Starlette(
    lifespan=_lifespan, exception_handlers={HTTPException: _error},
    routes=[Route("/", _home), Route("/healthz", _health), Route("/api/session", _endpoint("session")),
            *[Route(f"/api/{path}", _endpoint(name), methods=["POST"]) for path, name in (
                ("chat", "chat"), ("sign-in", "sign_in"), ("demo-sign-in", "demo_sign_in"),
                ("sign-out", "sign_out"), ("decision", "decision"), ("access", "access"),
            )], Mount("/assets", StaticFiles(directory=ASSETS))],
)


async def security_headers(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.app.state.site.secure:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


app.add_middleware(BaseHTTPMiddleware, dispatch=security_headers)
