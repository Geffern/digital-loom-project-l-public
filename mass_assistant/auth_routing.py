"""Return a freshly issued sign-in link without model rewriting."""

import json
import re
from uuid import uuid4

from langchain.agents.middleware import after_model, before_model
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.config import get_config

from mass_assistant.tools.auth_tool import (
    AUTH_TOOL,
    PORTAL_LINK_PREFIX,
    active_portal_url,
)

_SIGN_IN_REQUEST = re.compile(
    r"(?:please\s+)?(?:sign (?:me )?in|i (?:want|need|would like) to sign in|"
    r"open (?:the )?(?:local )?(?:password )?(?:sign[- ]in )?portal(?: for this chat)?)"
    r"(?:\s+please)?[.!?]?",
    re.IGNORECASE,
)
_REQUEST_URL = re.compile(r"https?://[^\s()<>\[\]]+/\?request=[A-Za-z0-9_%+\-]+")
_LOOKUP_DENIAL = (
    "The backend denied this license lookup because this chat is signed out. "
    "It will check ownership when you retry after signing in.\n\n"
)


def _latest_tool_batch(messages):
    first = len(messages)
    while first and isinstance(messages[first - 1], ToolMessage):
        first -= 1
    if first == len(messages) or not first or not isinstance(request := messages[first - 1], AIMessage):
        return []
    calls = {call["id"]: call for call in request.tool_calls}
    return [(calls.get(result.tool_call_id), result) for result in messages[first:]]


def _is_portal_response(call, result):
    if not call or call["name"] != result.name:
        return False
    return result.name == AUTH_TOOL.name or (
        result.name == "task"
        and call["args"].get("subagent_type") == "rmv-specialist"
        and result.text.removeprefix(_LOOKUP_DENIAL).startswith(PORTAL_LINK_PREFIX)
    )


def _thread_id():
    return get_config().get("configurable", {}).get("thread_id")


def _denied_license_lookup(messages):
    if len(messages) < 3 or not isinstance(lookup := messages[-3], ToolMessage):
        return False
    if lookup.name not in {"rmv_get_status", "rmv_get_status_by_id"}:
        return False
    try:
        result = json.loads(lookup.text)
    except ValueError:
        return False
    error = result.get("error") if isinstance(result, dict) else None
    return isinstance(error, dict) and error.get("code") == "UNAUTHENTICATED"


@before_model(can_jump_to=["end", "tools"])
def route_sign_in(state, runtime):
    messages = state["messages"]
    if not messages:
        return None
    if isinstance(messages[-1], HumanMessage) and _SIGN_IN_REQUEST.fullmatch(messages[-1].text.strip()):
        return {
            "messages": [AIMessage(content="", tool_calls=[{
                "name": AUTH_TOOL.name, "args": {}, "id": uuid4().hex,
            }])],
            "jump_to": "tools",
        }

    batch = _latest_tool_batch(messages)
    if len(batch) != 1 or not _is_portal_response(*batch[0]):
        return None
    _, result = batch[0]
    reply = result.text
    portal = reply.removeprefix(_LOOKUP_DENIAL)
    if portal.startswith(PORTAL_LINK_PREFIX):
        if not active_portal_url(portal, _thread_id()):
            reply = "This sign-in link is unavailable. Ask me to open a fresh link for this chat."
        elif result.name == AUTH_TOOL.name and _denied_license_lookup(messages):
            reply = _LOOKUP_DENIAL + reply
    return {"messages": [AIMessage(content=reply)], "jump_to": "end"}


@after_model
def preserve_portal_link(state, runtime):
    """Keep other answers in a batch while displaying the exact portal link."""
    messages = state["messages"]
    if not messages or not isinstance(reply := messages[-1], AIMessage) or reply.tool_calls:
        return None
    batch = _latest_tool_batch(messages[:-1])
    if len(batch) < 2:
        return None
    thread_id = _thread_id()
    for call, result in reversed(batch):
        if not _is_portal_response(call, result):
            continue
        url = active_portal_url(result.text.removeprefix(_LOOKUP_DENIAL), thread_id)
        if url:
            text = _REQUEST_URL.sub(lambda _: url, reply.text)
            if url not in text:
                text = f"{text.rstrip()}\n\n{result.text}".strip()
            if text == reply.text:
                return None
            content = text
            if isinstance(reply.content, list):
                content = [
                    *(block for block in reply.content if isinstance(block, dict) and block.get("type") != "text"),
                    {"type": "text", "text": text},
                ]
            return {"messages": [reply.model_copy(update={"content": content})]}
    return None
