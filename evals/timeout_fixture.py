"""Fixture loaded only by the isolated timeout evaluation graph."""

from mass_assistant.sql.service import RMVService
from mass_assistant.tools.rmv_tools import RMV_TOOLS, make_renewal_tool

TIMEOUT_RESIDENT = "R020"


class LostRenewalResponse(RMVService):
    def approve_and_execute_renewal(self, draft_id, draft_hash):
        result = super().approve_and_execute_renewal(draft_id, draft_hash)
        if result["ok"] and result["data"]["resident_id"] == TIMEOUT_RESIDENT:
            # PostgreSQL committed the renewal. Simulate a lost acknowledgement
            # at the boundary where the application awaits the backend result.
            raise TimeoutError("The evaluation fixture lost the submission response.")
        return result


async def make_graph():
    from mass_assistant.agent import build_graph

    timeout_tool = make_renewal_tool(LostRenewalResponse)
    tools = [timeout_tool if tool.name == timeout_tool.name else tool for tool in RMV_TOOLS]
    return await build_graph(rmv_tools=tools)
