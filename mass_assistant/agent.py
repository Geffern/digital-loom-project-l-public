from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from deepagents import create_deep_agent
from dotenv import load_dotenv

from mass_assistant.auth_routing import preserve_portal_link, route_sign_in
from mass_assistant.model_config import make_model
from mass_assistant.privacy import RedactSSNsMiddleware
from mass_assistant.renewal_routing import (
    PublicRenewalGuidanceMiddleware,
    check_requested_license_record,
    prepare_requested_renewal,
    preserve_draft_reference,
    recover_renewal_receipt,
    report_unconfirmed_renewal,
    route_license_record_request,
    route_renewal,
)
from mass_assistant.tools.auth_tool import AUTH_TOOL
from mass_assistant.tools.rmv_tools import RMV_TOOLS

HERE = Path(__file__).resolve().parent
load_dotenv(HERE.parent / ".env")


@dataclass(frozen=True)
class SpecialistSpec:
    name: str
    description: str
    prompt_file: str
    doc_file: str | None = None
    tools: tuple[Any, ...] = ()


SPECIALIST_SPECS: tuple[SpecialistSpec, ...] = (
    SpecialistSpec(
        name="rmv-specialist",
        description=(
            "RMV services: driver's license status, eligibility, renewal drafts, "
            "simulated execution, receipts, and vehicle registration."
        ),
        prompt_file="prompts/rmv.md",
        doc_file="docs/rmv.md",
        tools=(AUTH_TOOL, *RMV_TOOLS),
    ),
    SpecialistSpec(
        name="masshealth-specialist",
        description=(
            "MassHealth coverage, eligibility, medical assistance, and Medicare "
            "cost-sharing questions and workflows."
        ),
        prompt_file="prompts/masshealth.md",
        doc_file="docs/masshealth.md",
        
    ),
    
    SpecialistSpec(
        name="dta-specialist",
        description=(
            "Department of Transitional Assistance (DTA): SNAP, TAFDC, EAEDC, "
            "emergency shelter resources, and workforce programs."
        ),
        prompt_file="prompts/dta.md",
        doc_file="docs/dta.md",
        
    ),
    SpecialistSpec(
        name="dua-specialist",
        description=(
            "Department of Unemployment Assistance (DUA): unemployment claims, "
            "benefits status, and MassHire Career Center support."
        ),
        prompt_file="prompts/dua.md",
        doc_file="docs/dua.md",
        
    ),
    SpecialistSpec(
        name="dor-specialist",
        description=(
            "Department of Revenue (DOR): state income tax filing, refunds, "
            "MassTaxConnect, and child support services."
        ),
        prompt_file="prompts/dor.md",
        doc_file="docs/dor.md",
        
    ),
    SpecialistSpec(
        name="css-specialist",
        description=(
            "Child Support Services (CSS) "
            "help parents and caregivers share the financial responsibility for their children by establishing parentage, and getting, changing, and fulfilling support orders."
        ),
        prompt_file="prompts/css.md",
        doc_file="docs/css.md",
        
    ),
)


def _read_optional(rel_path: str | None) -> str:
    if not rel_path:
        return ""
    path = HERE / rel_path
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _build_specialist(spec: SpecialistSpec, model: Any) -> dict[str, Any]:
    base_prompt = _read_optional(spec.prompt_file)
    scraped_doc = _read_optional(spec.doc_file)

    system_prompt = base_prompt
    if scraped_doc:
        system_prompt = (
            f"{base_prompt}\n\n"
            f"## Reference Documentation ({spec.doc_file})\n"
            "Answer policy questions from this reference first; use tools for live state/actions.\n\n"
            f"{scraped_doc}"
        )

    specialist = {
        "name": spec.name,
        "description": spec.description,
        "system_prompt": system_prompt,
        "tools": list(spec.tools),
        "model": model,
    }
    if spec.name == "rmv-specialist":
        specialist["middleware"] = [
            PublicRenewalGuidanceMiddleware(), prepare_requested_renewal, check_requested_license_record,
            recover_renewal_receipt, report_unconfirmed_renewal, route_sign_in, preserve_portal_link,
        ]
    return specialist


async def make_graph():
    """Build coordinator and all registered Massachusetts agency specialists."""
    return await build_graph()


async def build_graph(*, rmv_tools=tuple(RMV_TOOLS)):
    """Build the graph with the given RMV tools, defaulting to the application tools."""
    model = make_model()
    coordinator_prompt = _read_optional("prompts/coordinator.md")

    subagents = [
        _build_specialist(replace(spec, tools=(AUTH_TOOL, *rmv_tools)) if spec.name == "rmv-specialist" else spec, model)
        for spec in SPECIALIST_SPECS
    ]

    graph = create_deep_agent(
        model=model,
        tools=[AUTH_TOOL],
        middleware=[
            RedactSSNsMiddleware(), route_license_record_request, route_renewal, report_unconfirmed_renewal, route_sign_in,
            preserve_draft_reference, preserve_portal_link,
        ],
        system_prompt=coordinator_prompt,
        subagents=subagents,
        name="mass-resident-assistant",
    )
    return graph.with_config({"recursion_limit": 80})
