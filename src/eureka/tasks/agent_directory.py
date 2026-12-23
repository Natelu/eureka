"""Execute checkpointed private contact and group lookups through the Gateway."""
from dataclasses import asdict, dataclass, field
import logging
from time import monotonic
from uuid import UUID

from eureka.agent.budget import MAX_AGENT_STEPS
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
from eureka.integrations.dingtalk.profile import ProfileCheck
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tools.gateway import (
    CONTACT_SEARCH_TOOL, GROUP_SEARCH_TOOL, ReadResult, search_org_contacts, search_visible_groups,
)
from eureka.workplace.entities import Candidate, Resolution

DIRECTORY_TOOL_IDS = frozenset({CONTACT_SEARCH_TOOL, GROUP_SEARCH_TOOL})
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ContactReadOutcome:
    result: ContactSearchResult = field(repr=False)
    credential_ref: UUID = field(repr=False)
    query_name: str = field(repr=False)


@dataclass(frozen=True)
class GroupReadOutcome:
    result: Resolution = field(repr=False)
    credential_ref: UUID = field(repr=False)
    enabled: bool = True


def execute_directory_tool(conn, lease, execution, proposal, *, oauth, dws_mcp, contact_enabled, group_enabled,
                           stream, question_cipher, step_no=1, step_limit=MAX_AGENT_STEPS):
    tool = proposal.tool_id
    contact = tool == CONTACT_SEARCH_TOOL
    query = (proposal.contact_query if contact else proposal.group_query) or ""
    ref = execution.credential_ref
    if contact and (not contact_enabled or not query):
        return ContactReadOutcome(ContactSearchResult(Resolution("denied")), ref, query), None
    if not contact and (not group_enabled or not query):
        return ReadResult(ProfileCheck("PermissionDenied")), None

    if stream is not None:
        stream.start_step(f"查询本组织通讯录：{query}" if contact else "查询本组织内部群")

    def observe():
        started = monotonic()
        if contact:
            job_filter = ({"expected_job_number": proposal.contact_job_number} if proposal.contact_job_number else {})
            result = search_org_contacts(conn, oauth, lease, query, dws_mcp=dws_mcp, expected_ref=ref,
                                         **job_filter).resolution
        else:
            result = search_visible_groups(conn, oauth, lease, query, dws_mcp=dws_mcp, credential_ref=ref)
        logger.info("directory_tool_finished", extra=log_fields(
            "agent_tool_result", tool_id=tool, step_id=step_no, tool_call_id=f"{lease.task_id}:{step_no}",
            outcome=result.status, elapsed_ms=int((monotonic() - started) * 1000),
        ))
        return result

    def encode(result):
        return {"tool": tool, "query": query, "resolution": asdict(result)}

    def decode(saved):
        if (saved.get("tool"), saved.get("query")) != (tool, query):
            return Resolution("unavailable")
        data = saved["resolution"]
        return Resolution(data["status"], tuple(Candidate(**item) for item in data["candidates"]))

    if execution.checkpoint is None:
        result = observe()
    else:
        result = checkpoint_observation(
            conn, lease, execution.principal, question_cipher, ref, step_no,
            observe, encode=encode, decode=decode, failed=Resolution, step_limit=step_limit,
        )
    outcome = ContactReadOutcome(ContactSearchResult(result), ref, query) if contact else GroupReadOutcome(result, ref)
    return outcome, stream
