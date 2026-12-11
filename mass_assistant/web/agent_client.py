"""Private LangGraph client and browser-safe chat snapshots."""

from __future__ import annotations

import re
from typing import Literal, TypedDict

import httpx
from langgraph_sdk import get_client

from mass_assistant.privacy import _redact
from mass_assistant.sql.service import digest
from mass_assistant.tools.auth_tool import PORTAL_LINK_PREFIX

Role = Literal["user", "assistant"]
Decision = Literal["approve", "reject"]

_MAX_MESSAGES = 50
_MAX_MESSAGE_CHARS = 16_000
_ROLES: dict[str, Role] = {
    "human": "user",
    "user": "user",
    "ai": "assistant",
    "assistant": "assistant",
}
_ACTION = "rmv_execute_renewal"
_DECISIONS = ("approve", "reject")
_PORTAL_LINK = re.compile(
    r"""https?://[^\s<>()\[\]"']+[?&]request=[^\s<>()\[\]"']+""", re.IGNORECASE
)
_PRIVATE_LINK = re.compile(
    r"""https?://(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/\s<>()\[\]"']|$)[^\s<>()\[\]"']*""",
    re.IGNORECASE,
)
_CAPABILITY_PARAM = re.compile(
    r"\b(?:request|session[_-]?token|auth[_-]?token)\s*=\s*[A-Za-z0-9_-]{16,}",
    re.IGNORECASE,
)
_WEBSITE_SIGN_IN = "Use this website’s sign-in form to access your demo account."


class ChatMessage(TypedDict):
    role: Role
    text: str


class Approval(TypedDict):
    id: str
    draft_id: str
    license_id: str
    fee_cents: int
    delivery_method: str
    new_expires_on: str


class ChatSnapshot(TypedDict):
    messages: list[ChatMessage]
    approval: Approval | None


class AgentError(RuntimeError):
    """A private agent failure safe to report to the browser."""


class ApprovalConflict(AgentError):
    """The requested review is missing, stale, or already being decided."""


def _safe_text(text: str) -> str:
    text = _PORTAL_LINK.sub("[sign-in link removed]", text)
    text = _PRIVATE_LINK.sub("[private link removed]", text)
    return _redact(_CAPABILITY_PARAM.sub("[sign-in token removed]", text))


def _chat_messages(messages: list) -> list[ChatMessage]:
    public: list[ChatMessage] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = _ROLES.get(str(message.get("type") or message.get("role")))
        if not role or message.get("tool_calls") or message.get("invalid_tool_calls"):
            continue
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                block["text"]
                for block in content
                if isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            )
        if not isinstance(content, str) or not content.strip():
            continue
        if role == "assistant" and (portal := _PORTAL_LINK.search(content)):
            before_link = content[: portal.start()]
            before_instructions, marker, _ = before_link.rpartition(PORTAL_LINK_PREFIX)
            if not marker:
                before_instructions = before_link.rpartition("\n\n")[0]
            content = f"{before_instructions.rstrip()}\n\n{_WEBSITE_SIGN_IN}".strip()
        public.append(
            {"role": role, "text": _safe_text(content).strip()[:_MAX_MESSAGE_CHARS]}
        )
    return public[-_MAX_MESSAGES:]


def _pending_review(state: dict) -> Approval | None:
    # LangGraph can report the same interrupt on the thread, task, and child state.
    interrupts = {}
    states = [state]
    while states:
        snapshot = states.pop()
        interrupts.update(
            {item["id"]: item["value"] for item in snapshot.get("interrupts", [])}
        )
        for task in snapshot.get("tasks", []):
            interrupts.update(
                {item["id"]: item["value"] for item in task.get("interrupts", [])}
            )
            if isinstance(task.get("state"), dict):
                states.append(task["state"])
    if not interrupts:
        return None
    if len(interrupts) != 1:
        raise AgentError("The assistant returned an unsupported review request.")

    interrupt_id, review = next(iter(interrupts.items()))
    actions = review["action_requests"]
    configs = review["review_configs"]
    if len(actions) != 1 or len(configs) != 1:
        raise AgentError("The assistant returned an unsupported review request.")

    action, config = actions[0], configs[0]
    if (
        action["name"] != _ACTION
        or config["action_name"] != _ACTION
        or set(config["allowed_decisions"]) != set(_DECISIONS)
    ):
        raise AgentError("The assistant returned an unsupported review request.")

    args = action["args"]
    draft = args["draft"]
    fee_cents = draft["fee_cents"]
    if (
        draft["simulation"] is not True
        or draft["action"] != "renew_license"
        or args["draft_hash"] != digest(draft)
        or type(fee_cents) is not int
        or fee_cents < 0
        or not all(
            isinstance(value, str) and value
            for value in (
                interrupt_id,
                args["draft_id"],
                draft["license_id"],
                draft["delivery_method"],
                draft["new_expires_on"],
            )
        )
    ):
        raise AgentError("The assistant returned an invalid renewal draft.")

    return {
        "id": interrupt_id,
        "draft_id": args["draft_id"],
        "license_id": draft["license_id"],
        "fee_cents": fee_cents,
        "delivery_method": draft["delivery_method"],
        "new_expires_on": draft["new_expires_on"],
    }


class AgentClient:
    """Call the private agent using thread IDs selected by the web server."""

    def __init__(self, base_url: str):
        self._sdk = get_client(url=base_url, api_key=None)

    async def close(self) -> None:
        await self._sdk.aclose()

    async def create_thread(self) -> str:
        try:
            thread = await self._sdk.threads.create()
            thread_id = thread["thread_id"]
            if isinstance(thread_id, str) and thread_id:
                return thread_id
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            pass
        raise AgentError("The assistant could not open a chat.")

    async def get_chat(self, thread_id: str) -> ChatSnapshot:
        try:
            state = await self._sdk.threads.get_state(thread_id, subgraphs=True)
            messages = (state.get("values") or {}).get("messages") or []
            return {
                "messages": _chat_messages(messages),
                "approval": _pending_review(state),
            }
        except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError):
            raise AgentError("The assistant could not load this chat.") from None

    async def send_message(self, thread_id: str, message: str) -> ChatSnapshot:
        # Normal messages must not abandon or compete with a pending review.
        if (await self.get_chat(thread_id))["approval"] is not None:
            raise ApprovalConflict(
                "Review the pending draft before sending another message."
            )
        await self._run(
            thread_id,
            input={"messages": [{"role": "user", "content": _safe_text(message)}]},
        )
        return await self.get_chat(thread_id)

    async def decide(
        self, thread_id: str, interrupt_id: str, decision: Decision
    ) -> ChatSnapshot:
        if decision not in _DECISIONS:
            raise ApprovalConflict("Choose Approve or Reject.")
        approval = (await self.get_chat(thread_id))["approval"]
        if approval is None or approval["id"] != interrupt_id:
            raise ApprovalConflict(
                "That review is no longer pending. Refresh the chat."
            )
        await self._run(
            thread_id,
            command={"resume": {interrupt_id: {"decisions": [{"type": decision}]}}},
        )
        return await self.get_chat(thread_id)

    async def _run(
        self, thread_id: str, *, input: dict | None = None, command: dict | None = None
    ) -> None:
        try:
            result = await self._sdk.runs.wait(
                thread_id=thread_id,
                assistant_id="agent",
                input=input,
                command=command,
                strict_resume=True if command else None,
                multitask_strategy="reject",
                durability="sync",
                raise_error=False,
            )
        except httpx.HTTPStatusError as error:
            if error.response is not None and error.response.status_code == 409:
                raise ApprovalConflict(
                    "Another chat request is in progress. Refresh the chat."
                ) from None
            raise AgentError(
                "The assistant could not complete this request. Refresh the chat."
            ) from None
        except (httpx.HTTPError, ValueError):
            raise AgentError(
                "The assistant could not complete this request. Refresh the chat."
            ) from None
        if not isinstance(result, dict) or "__error__" in result:
            error = result.get("__error__") if isinstance(result, dict) else None
            if (
                command
                and isinstance(error, dict)
                and error.get("error") == "UnknownInterruptError"
            ):
                raise ApprovalConflict(
                    "That review is no longer pending. Refresh the chat."
                )
            raise AgentError(
                "The assistant could not complete this request. Refresh the chat."
            )
