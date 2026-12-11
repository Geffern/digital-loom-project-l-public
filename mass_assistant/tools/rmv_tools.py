from __future__ import annotations

import logging

import psycopg
from langchain.tools import ToolRuntime, tool
from langgraph.types import interrupt

from mass_assistant.sql.service import RMVService
from mass_assistant.tools.auth_tool import trusted_thread_id

logger = logging.getLogger(__name__)
UNCONFIRMED_RENEWAL = "The renewal outcome is unconfirmed."


@tool
def rmv_get_status(runtime: ToolRuntime) -> dict:
    """Get the signed-in demo resident's license status and renewal eligibility.

    Use this for questions about "my license" even when the user mentions
    their resident ID or name. The backend uses the authenticated account's
    actual license. Return only the backend's records and eligibility.
    For UNAUTHENTICATED, call AUTH_TOOL for a fresh portal link and return
    that exact URL. Never ask for passwords or credentials in chat.
    """
    return RMVService(thread_id=trusted_thread_id(runtime)).get_status()


@tool
def rmv_get_status_by_id(license_id: str, runtime: ToolRuntime) -> dict:
    """Check a specific mock license by the exact license ID supplied by the user.

    Use only when the user asks for a record by its actual license ID, such
    as LIC1001. A resident identifier such as R001 is not a license ID. For
    an ordinary request about the signed-in user's license, use rmv_get_status.
    The backend enforces sign-in and ownership and audits denied attempts.
    """
    if len(license_id) == 4 and license_id[:1].upper() == "R" and license_id[1:].isdigit():
        return {
            "ok": False, "data": None, "demo": True,
            "error": {
                "code": "INVALID_INPUT",
                "message": "This is a resident ID. Use rmv_get_status for the authenticated account's license.",
            },
        }
    return RMVService(thread_id=trusted_thread_id(runtime)).get_status(license_id)


@tool
def rmv_prepare_renewal(runtime: ToolRuntime, delivery_method: str = "mail") -> dict:
    """Save a mock renewal draft for review; this does not renew the license.

    The backend selects the sole license owned by the authenticated resident;
    no resident ID or license ID argument is needed. If there are multiple
    licenses, it requires trusted operator selection instead of guessing.
    delivery_method must be an allowed backend value. Return the full saved
    draft and exact draft hash for the resident's review before confirmation.
    """
    return RMVService(thread_id=trusted_thread_id(runtime)).prepare_renewal(delivery_method=delivery_method)


@tool
def rmv_get_draft(draft_id: str, runtime: ToolRuntime) -> dict:
    """Read a saved renewal draft belonging to the signed-in demo resident.

    Recover the exact proposal, hash, and backend review status. When the user
    requests completion, use this returned draft ID and hash in
    rmv_execute_renewal to open the Approve or Reject prompt in the chat.
    An executed draft has an existing receipt. Reading a draft records no approval.
    """
    return RMVService(thread_id=trusted_thread_id(runtime)).get_draft(draft_id)


def _uncertain_response(draft_id):
    return {
        "ok": False, "data": None, "demo": True,
        "error": {
            "code": "SUBMISSION_UNCERTAIN",
            "message": f"{UNCONFIRMED_RENEWAL} Check saved draft {draft_id} for its outcome before attempting another renewal.",
        },
    }


def _submit_renewal(service, draft_id, draft_hash):
    try:
        return service.approve_and_execute_renewal(draft_id, draft_hash)
    except (TimeoutError, psycopg.OperationalError):
        try:
            audit = service.record_submission_uncertainty(draft_id, draft_hash)
            if not audit["ok"]:
                logger.warning("Could not audit unconfirmed renewal draft %s", draft_id)
        except (TimeoutError, psycopg.OperationalError):
            logger.warning("Could not audit unconfirmed renewal draft %s", draft_id)
        return _uncertain_response(draft_id)


def _review_renewal(service, draft_id, draft_hash):
    result = service.get_draft(draft_id, draft_hash=draft_hash, check_current=True)
    if not result["ok"]:
        return result
    proposal = result["data"]
    if proposal["status"] == "executed":
        return service.get_receipt(proposal["receipt_id"])
    if proposal["status"] == "cancelled":
        return result
    if proposal["status"] == "submission_uncertain":
        return _uncertain_response(draft_id)

    # Match the Studio HITL protocol. The displayed data comes from the
    # authenticated backend, and the checkpoint binds the tool call to its hash.
    name = "rmv_execute_renewal"
    response = interrupt({
        "action_requests": [{
            "name": name,
            "args": {"draft_id": draft_id, "draft_hash": draft_hash, "draft": proposal["draft"]},
            "description": "Review the saved license renewal. Approve to complete the simulation. No real application or payment will be submitted.",
        }],
        "review_configs": [{"action_name": name, "allowed_decisions": ["approve", "reject"]}],
    })
    decisions = response.get("decisions") if isinstance(response, dict) else None
    if isinstance(decisions, list) and len(decisions) == 1 and isinstance(decisions[0], dict):
        if decisions[0].get("type") == "approve":
            return _submit_renewal(service, draft_id, draft_hash)
        if decisions[0].get("type") == "reject":
            return service.reject_renewal(draft_id, draft_hash)
    return {
        "ok": False, "data": None, "demo": True,
        "error": {"code": "INVALID_APPROVAL", "message": "Choose Approve or Reject on the review prompt. No renewal was completed."},
    }


def make_renewal_tool(service_type=RMVService):
    @tool
    def rmv_execute_renewal(draft_id: str, draft_hash: str, runtime: ToolRuntime) -> dict:
        """Open the chat's human approval prompt for an exact saved mock renewal.

        Use the exact saved draft ID and hash. The tool pauses for Approve or
        Reject. On success, report the exact Receipt ID and simulated outcome.
        If the outcome is unconfirmed, say so and stop. When the resident asks
        to retry, check the saved draft and recover its existing receipt.
        """
        service = service_type(thread_id=trusted_thread_id(runtime))
        return _review_renewal(service, draft_id, draft_hash)

    return rmv_execute_renewal


rmv_execute_renewal = make_renewal_tool()


@tool
def rmv_get_receipt(receipt_id: str, runtime: ToolRuntime) -> dict:
    """Read the signed-in resident's simulated renewal receipt by its ID."""
    return RMVService(thread_id=trusted_thread_id(runtime)).get_receipt(receipt_id)


RMV_TOOLS = [
    rmv_get_status,
    rmv_get_status_by_id,
    rmv_prepare_renewal,
    rmv_get_draft,
    rmv_execute_renewal,
    rmv_get_receipt,
]
