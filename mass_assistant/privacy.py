"""Keep full SSNs out of agent context and new server-side chat inputs."""

import json
import re

from langchain.agents.middleware import AgentMiddleware
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request

_MASK = "[redacted SSN]"
_DASHED_SSN = re.compile(r"(?<!\w)[0-9]{3}[-–—][0-9]{2}[-–—][0-9]{4}(?!\w)")
_LABELLED_SSN = re.compile(
    r"\b(ssn|social security(?: number)?)((?:\s+(?:is|was))?\s*[:=]?\s*)"
    r"([0-9]{3}[ \t]?[0-9]{2}[ \t]?[0-9]{4})(?!\w)",
    re.IGNORECASE,
)
_CHAT_SUBMISSION = re.compile(
    r"(?:/threads/[^/]+)?/runs(?:/(?:wait|stream|batch|crons))?|/threads/[^/]+/state"
)


def _redact(value):
    if isinstance(value, str):
        return _LABELLED_SSN.sub(r"\1\2" + _MASK, _DASHED_SSN.sub(_MASK, value))
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    return value


def _chat_updates(state):
    updates = []
    for message in state["messages"]:
        changes = {}
        for field in (
            "content",
            "additional_kwargs",
            "tool_calls",
            "invalid_tool_calls",
        ):
            original = getattr(message, field, None)
            redacted = _redact(original)
            if redacted != original:
                changes[field] = redacted
        if changes:
            updates.append(message.model_copy(update=changes))
    return {"messages": updates} if updates else None


class RedactSSNsMiddleware(AgentMiddleware):
    """Also redact chat history for graph invocations that bypass HTTP."""

    def before_agent(self, state, runtime):
        return _chat_updates(state)

    async def abefore_agent(self, state, runtime):
        return _chat_updates(state)


def _redact_submission(payload):
    if isinstance(payload, list):
        return [_redact_submission(item) for item in payload]
    if isinstance(payload, dict):
        return {
            key: _redact(value) if key in {"input", "command", "values"} else value
            for key, value in payload.items()
        }
    return payload


class RedactChatSubmission:
    """Redact incoming chat data before the LangGraph server enqueues it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or not _CHAT_SUBMISSION.fullmatch(scope["path"].rstrip("/"))
        ):
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        content_type = (
            request.headers.get("content-type", "").partition(";")[0].strip().lower()
        )
        if content_type != "application/json" and not content_type.endswith("+json"):
            await self.app(scope, receive, send)
            return

        body = await request.body()
        try:
            parsed = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            parsed = None
        redacted = _redact_submission(parsed)
        if redacted != parsed:
            body = json.dumps(redacted, ensure_ascii=False).encode("utf-8")
            headers = [
                (key, value)
                for key, value in scope["headers"]
                if key != b"content-length"
            ]
            scope = {
                **scope,
                "headers": [*headers, (b"content-length", str(len(body)).encode())],
            }

        replayed = False

        async def receive_redacted():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, receive_redacted, send)


app = Starlette(middleware=[Middleware(RedactChatSubmission)])
