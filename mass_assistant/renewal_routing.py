"""Route public guidance and explicit requests to the mock RMV workflows."""

import json
import re
from uuid import uuid4

from langchain.agents.middleware import (
    AgentMiddleware,
    ExtendedModelResponse,
    ModelResponse,
    after_model,
    before_model,
)
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from mass_assistant.tools.auth_tool import AUTH_TOOL, PORTAL_LINK_PREFIX
from mass_assistant.tools.rmv_tools import (
    UNCONFIRMED_RENEWAL,
    rmv_get_draft,
    rmv_get_receipt,
    rmv_get_status_by_id,
)

_LICENSE = re.compile(r"\blic(?:en|n)[cs]e\b", re.IGNORECASE)
_RENEW = re.compile(r"\brenew(?:al|ing|ed|s)?\b", re.IGNORECASE)
_MASSACHUSETTS = re.compile(r"\b(?:Massachusetts|MA|RMV)\b", re.IGNORECASE)
_LICENSE_CLASS = re.compile(r"\bclass\s+(?:dm|d|m)\b", re.IGNORECASE)
_JURISDICTION = re.compile(r"\b(?:Massachusetts|MA|RMV|issuing state|issued (?:in|by))\b", re.IGNORECASE)
_QUESTION = re.compile(r"\b(?:how|where|when|can i|am i|is it possible)\b", re.IGNORECASE)
_PUBLIC_RENEWAL = re.compile(
    r"\b(?:how (?:do|can|should) i|what (?:do i need|documents|service)|can i|need to renew)\b|\brenew\s*\?\s*$",
    re.IGNORECASE,
)
_PRIVATE_RENEWAL = re.compile(
    r"\b(?:LIC\d+|for me|my (?:account|records?|licen[cs]e status)|check my|"
    r"sign(?:ed)? (?:me )?in|log(?:ged)? (?:me )?in|simulated|draft|receipt)\b",
    re.IGNORECASE,
)
_OTHER_AGENCY = re.compile(
    r"\b(?:MassHealth|Medicaid|Medicare|SNAP|TAFDC|EAEDC|unemployment|MassHire|"
    r"income tax|tax refund|MassTaxConnect|child support)\b",
    re.IGNORECASE,
)
_LICENSE_ID = re.compile(r"\bLIC[0-9]+\b", re.IGNORECASE)
_RECORD_LOOKUP = re.compile(
    r"(?:^|[.,;!?]\s+)(?:please\s+)?(?:(?:can|could|would) you\s+)?"
    r"(?:show|display|view|retrieve|look up|check)\s+(?!(?:me\s+)?(?:how|whether)\b)"
    r"[^.!?;]*?\b(LIC[0-9]+)\b",
    re.IGNORECASE,
)
_ADDITIONAL_ACTION = re.compile(
    r"\b(?:and|also)\s+(?:renew|prepare|submit|approve|reject|cancel)\b",
    re.IGNORECASE,
)
_DEMO_START = re.compile(
    r"^[ \t]*(?:(?:please|can you|could you)[ \t]+)?"
    r"(?P<action>start|prepare|begin|complete)[ \t]+(?:my|a|the)[ \t]+"
    r"(?:new[ \t]+)?(?:mock|simulated|demo)[ \t]+"
    r"(?:Massachusetts |RMV |Class [dm] |driver['’]s |driving |licen[cs]e )*renewal"
    r"(?:[ \t]+(?:draft|workflow))?(?:[ \t]+for mail delivery)?"
    r"(?:[ \t]+from [^.!?\n]{1,90}\bthrough [^.!?\n]{1,90})?[ \t]*[.!?]?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_RMV_LICENSE = re.compile(r"\b(?:licen[cs]e|class [dm]|Massachusetts|RMV)\b", re.IGNORECASE)
_DRAFT_ID = re.compile(r"\bDRAFT-[a-f0-9]+\b", re.IGNORECASE)
_RETRY_REQUEST = re.compile(
    r"\b(?:check|look up|verify|confirm|retry|try again|status|outcome|receipt|what happened|go through)\b",
    re.IGNORECASE,
)
_RETRY_CONTEXT = re.compile(r"\b(?:draft|outcome|receipt|retry|try again|it|this|that|what happened)\b", re.IGNORECASE)
_UNCONFIRMED_DRAFT = re.compile(
    re.escape(UNCONFIRMED_RENEWAL) + r" Check saved draft (DRAFT-[a-f0-9]+) for its outcome before attempting another renewal\.",
)
_UNSUPPORTED_START = re.compile(
    r"\b(?:don't|do not|without|cancel|reject|another resident|someone else|pickup|in[- ]person)\b",
    re.IGNORECASE,
)

_PREPARE_OWN_RENEWAL = (
    "Start a simulated mail-delivery renewal for the signed-in resident's own driver's license. "
    "Use rmv_prepare_renewal with no arguments first. The backend selects the resident's license. "
    "Present the saved draft and leave it pending for the resident's review."
)
_PUBLIC_GUIDANCE = (
    "Give public Massachusetts RMV renewal guidance using the reference documentation. "
    "Explain the options and use official RMV links where helpful. "
    "This request only asks for information. Do not offer the demo sign-in or claim to access an account. "
    "The resident's question follows:\n"
)
_GUIDANCE_CLARIFICATION = "What would you like to know about renewing a Massachusetts driver's license?"
_LOOKUP_LICENSE = "Read the protected mock license record by its license ID: "
_CHECK_RENEWAL_OUTCOME = "Recover the confirmed outcome of the saved mock renewal draft: "
_NO_CONFIRMED_RECEIPT = "I could not confirm a receipt for this saved renewal draft. No new renewal was submitted."


def _dispatch(tool_name, args):
    return {
        "messages": [AIMessage(content="", tool_calls=[{
            "name": tool_name, "args": args, "id": uuid4().hex,
        }])],
        "jump_to": "tools",
    }


@before_model(can_jump_to=["tools"])
def route_license_record_request(state, runtime):
    """Send explicit record requests to RMV before offering sign-in."""
    messages = state["messages"]
    if not messages or not isinstance(messages[-1], HumanMessage):
        return None
    text = messages[-1].text.strip()
    if _OTHER_AGENCY.search(text) or _ADDITIONAL_ACTION.search(text):
        return None
    request = _RECORD_LOOKUP.search(text)
    if not request or len({match.upper() for match in _LICENSE_ID.findall(text)}) != 1:
        return None
    return _dispatch("task", {
        "subagent_type": "rmv-specialist", "description": _LOOKUP_LICENSE + request[1].upper(),
    })


@before_model(can_jump_to=["tools"])
def check_requested_license_record(state, runtime):
    """Run the backend ownership check before issuing a portal link."""
    messages = state["messages"]
    if not messages or not isinstance(initial := messages[0], HumanMessage):
        return None
    if not initial.text.startswith(_LOOKUP_LICENSE):
        return None
    license_id = initial.text.removeprefix(_LOOKUP_LICENSE)
    if not _LICENSE_ID.fullmatch(license_id):
        return None
    if len(messages) == 1:
        return _dispatch(rmv_get_status_by_id.name, {"license_id": license_id})

    result = messages[-1]
    if not isinstance(result, ToolMessage) or result.name != rmv_get_status_by_id.name:
        return None
    try:
        lookup = json.loads(result.text)
    except ValueError:
        return None
    error = lookup.get("error") if isinstance(lookup, dict) else None
    if isinstance(error, dict) and error.get("code") == "UNAUTHENTICATED":
        # The service has already committed its get_status denial audit.
        return _dispatch(AUTH_TOOL.name, {})
    return None


@before_model(can_jump_to=["end", "tools"])
def route_renewal(state, runtime):
    messages = state["messages"]
    if not messages:
        return None
    latest = messages[-1]
    if isinstance(latest, ToolMessage):
        call = _rmv_task_call(latest, messages[:-1], single_call=True)
        description = call["args"].get("description", "") if call else ""
        if description.startswith(_PUBLIC_GUIDANCE):
            # This turn is informational. Deliver the specialist's answer without
            # putting the coordinator's account tools back into the loop.
            content = latest.text if latest.status == "success" else _GUIDANCE_CLARIFICATION
            return {"messages": [AIMessage(content=content)], "jump_to": "end"}
        if _outcome_draft(description) and not latest.text.startswith(PORTAL_LINK_PREFIX):
            content = latest.text if latest.status == "success" else _NO_CONFIRMED_RECEIPT
            return {"messages": [AIMessage(content=content)], "jump_to": "end"}
    if not isinstance(latest, HumanMessage):
        return None
    text = latest.text
    if _OTHER_AGENCY.search(text):
        # The coordinator can delegate separate questions about multiple agencies.
        return None

    if draft_id := _requested_uncertain_draft(text, messages[:-1]):
        return _dispatch("task", {"subagent_type": "rmv-specialist", "description": _CHECK_RENEWAL_OUTCOME + draft_id})

    request = _DEMO_START.search(text)
    has_draft = any(isinstance(message, AIMessage) and _DRAFT_ID.search(message.text) for message in messages[:-1])
    if (
        request and _RMV_LICENSE.search(request[0])
        and not _DRAFT_ID.search(text) and not _UNSUPPORTED_START.search(text)
        and (request["action"].lower() != "complete" or not has_draft)
    ):
        return _dispatch("task", {"subagent_type": "rmv-specialist", "description": _PREPARE_OWN_RENEWAL})

    if (
        _MASSACHUSETTS.search(text)
        and (_LICENSE.search(text) or _LICENSE_CLASS.search(text))
        and _RENEW.search(text)
        and _PUBLIC_RENEWAL.search(text)
        and not _PRIVATE_RENEWAL.search(text)
    ):
        return _dispatch("task", {"subagent_type": "rmv-specialist", "description": _PUBLIC_GUIDANCE + text})

    if (
        _LICENSE.search(text)
        and _RENEW.search(text)
        and _QUESTION.search(text)
        and not _JURISDICTION.search(text)
        and not any(
            isinstance(message, HumanMessage) and _JURISDICTION.search(message.text)
            and (_LICENSE.search(message.text) or _RENEW.search(message.text))
            for message in messages[:-1]
        )
    ):
        return {
            "messages": [AIMessage(content="Which state issued your driver's license? I can help with Massachusetts renewal rules.")],
            "jump_to": "end",
        }
    return None


def _outcome_draft(description):
    if description.startswith(_CHECK_RENEWAL_OUTCOME):
        return _DRAFT_ID.fullmatch(description.removeprefix(_CHECK_RENEWAL_OUTCOME))
    return None


def _requested_uncertain_draft(text, history):
    if not _RETRY_REQUEST.search(text) or _ADDITIONAL_ACTION.search(text):
        return None
    references = {reference.casefold() for reference in _DRAFT_ID.findall(text)}
    if len(references) > 1:
        return None
    if references:
        messages = reversed(history)
    elif _RETRY_CONTEXT.search(text) or _RENEW.search(text):
        # A reference-free "try again" only applies immediately after uncertainty.
        messages = history[-2:-1]
    else:
        return None
    for result in messages:
        if not isinstance(result, ToolMessage) or result.status != "success":
            continue
        match = _UNCONFIRMED_DRAFT.fullmatch(result.text)
        if match and (not references or match[1].casefold() in references) and _rmv_task_call(result, history, single_call=True):
            return match[1]
    return None


@before_model(can_jump_to=["end", "tools"])
def recover_renewal_receipt(state, runtime):
    """Check the saved draft and report an owned receipt without resubmitting."""
    messages = state["messages"]
    if not messages or not isinstance(initial := messages[0], HumanMessage):
        return None
    match = _outcome_draft(initial.text)
    if match is None:
        return None
    draft_id = match[0]
    if len(messages) == 1:
        return _dispatch(rmv_get_draft.name, {"draft_id": draft_id})

    result = messages[-1]
    if not isinstance(result, ToolMessage) or result.name not in {rmv_get_draft.name, rmv_get_receipt.name}:
        return None
    try:
        payload = json.loads(result.text)
    except ValueError:
        payload = {}
    data = payload.get("data") if isinstance(payload, dict) and payload.get("ok") is True else None
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict) and error.get("code") == "UNAUTHENTICATED":
        return _dispatch(AUTH_TOOL.name, {})

    reply = _NO_CONFIRMED_RECEIPT
    if isinstance(data, dict) and data.get("draft_id") == draft_id and data.get("receipt_id"):
        if result.name == rmv_get_draft.name and data.get("status") == "executed":
            return _dispatch(rmv_get_receipt.name, {"receipt_id": data["receipt_id"]})
        if (
            result.name == rmv_get_receipt.name
            and data.get("simulation") is True
            and data.get("payment_status") == "simulated_no_charge"
        ):
            reply = (
                f"Receipt ID: {data['receipt_id']}\n\n"
                f"License {data['license_id']} was renewed in the simulation. The new expiration date is {data['new_expires_on']}. "
                "No real application or payment was submitted."
            )
    return {"messages": [AIMessage(content=reply)], "jump_to": "end"}


class PublicRenewalGuidanceMiddleware(AgentMiddleware):
    """Use the RMV reference material with no access to account tools."""

    @staticmethod
    def _is_public_guidance(request):
        messages = request.state["messages"]
        return bool(
            messages and isinstance(messages[0], HumanMessage)
            and messages[0].text.startswith(_PUBLIC_GUIDANCE)
        )

    @staticmethod
    def _answer_only(response):
        if isinstance(response, ExtendedModelResponse):
            response = response.model_response
        content = "\n\n".join(
            message.text.strip()
            for message in response.result
            if isinstance(message, AIMessage) and message.text.strip()
        )
        # Pass plain guidance back even if a provider returns an unsolicited tool call.
        return ModelResponse(result=[AIMessage(content=content or _GUIDANCE_CLARIFICATION)])

    def wrap_model_call(self, request, handler):
        if self._is_public_guidance(request):
            return self._answer_only(handler(request.override(tools=[], tool_choice=None)))
        return handler(request)

    async def awrap_model_call(self, request, handler):
        if self._is_public_guidance(request):
            return self._answer_only(await handler(request.override(tools=[], tool_choice=None)))
        return await handler(request)


@before_model(can_jump_to=["tools"])
def prepare_requested_renewal(state, runtime):
    messages = state["messages"]
    if len(messages) == 1 and isinstance(messages[0], HumanMessage) and messages[0].text == _PREPARE_OWN_RENEWAL:
        # The ordinary tool still checks the current thread's sign-in and eligibility.
        return _dispatch("rmv_prepare_renewal", {})
    return None


@before_model(can_jump_to=["end"])
def report_unconfirmed_renewal(state, runtime):
    """Pass the trusted unconfirmed outcome through both agent layers."""
    messages = state["messages"]
    if not messages or not isinstance(result := messages[-1], ToolMessage):
        return None
    if result.name == "rmv_execute_renewal":
        try:
            data = json.loads(result.text)
        except ValueError:
            return None
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict) and error.get("code") == "SUBMISSION_UNCERTAIN":
            return {"messages": [AIMessage(content=error["message"])], "jump_to": "end"}
    if result.text.startswith(UNCONFIRMED_RENEWAL) and _rmv_task_call(result, messages[:-1]):
        return {"messages": [AIMessage(content=result.text)], "jump_to": "end"}
    return None


def _rmv_task_call(result, history, *, single_call=False):
    if result.name != "task":
        return None
    return next(
        (
            call
            for message in reversed(history)
            if isinstance(message, AIMessage) and (not single_call or len(message.tool_calls) == 1)
            for call in message.tool_calls
            if call["id"] == result.tool_call_id and call["args"].get("subagent_type") == "rmv-specialist"
        ),
        None,
    )


@after_model
def preserve_draft_reference(state, runtime):
    """Carry a specialist's draft reference through coordinator synthesis."""
    messages = state["messages"]
    if len(messages) < 2 or not isinstance(response := messages[-1], AIMessage):
        return None
    if response.tool_calls or "RMV-DEMO-" in response.text:
        return None
    result = messages[-2]
    if not isinstance(result, ToolMessage) or not _rmv_task_call(result, messages[:-2]):
        return None
    references = set(_DRAFT_ID.findall(result.text))
    if len(references) != 1:
        return None
    draft_id = references.pop()
    if draft_id not in response.text:
        suffix = f"\n\nDraft ID: {draft_id}"
        content = (
            [*response.content, {"type": "text", "text": suffix}]
            if isinstance(response.content, list)
            else f"{response.text.rstrip()}{suffix}".strip()
        )
        return {"messages": [response.model_copy(update={"content": content})]}
    return None
