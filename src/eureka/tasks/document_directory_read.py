"""Compose visible DWS Doc MCP documents and organization directory evidence."""
from dataclasses import replace
import re

from eureka.agent.budget import MAX_COMPOSED_READ_STEPS
from eureka.agent.runtime import Observation
from eureka.tasks.agent_directory import execute_directory_tool
from eureka.tasks.composed_read import ReadHandler, execute_composed_read
from eureka.tasks.contact_read_reply import COMPOSED_DOCUMENT_DIRECTORY, format_contact_reply
from eureka.tasks.document_content import DocumentReadOutcome
from eureka.tasks.document_read_handlers import DocumentEvidence, document_read_handlers
from eureka.tools.document_tools import DOCUMENT_CONTENT, DOCUMENT_SEARCH
from eureka.tools.profile_tools import CONTACT_VERIFY_FROM_EVIDENCE
from eureka.tools.proposals import ToolProposal

_JOB_LABEL = re.compile(r"(?:工号|员工编号)\s*[:：]?\s*([^\s,，。;；、）)]+)")


def _supports_contact(excerpt, name, job_number):
    for line in excerpt.splitlines():
        for match in _JOB_LABEL.finditer(line):
            # The employee name must appear before the identifier in the same evidence line.
            prefix = line[:match.start()].rstrip(" （(，,")
            boundary = len(prefix) - len(name) - 1
            if (match[1] == job_number and prefix.endswith(name)
                    and (boundary < 0 or not prefix[boundary].isalnum())):
                return True
    return False


def execute_document_directory_read(conn, lease, execution, initial, *, oauth, dws_mcp, cipher, planner):
    contact = CONTACT_VERIFY_FROM_EVIDENCE
    handlers = document_read_handlers(conn, lease, execution, oauth=oauth, dws_mcp=dws_mcp, cipher=cipher)

    def lookup(decision, state):
        evidence = state.observations[-1].payload[1]
        proposal = decision.action
        if not _supports_contact(evidence.preview.text, proposal.contact_query, proposal.contact_job_number):
            return Observation("unavailable", False, (contact.tool_id, None))
        outcome, _ = execute_directory_tool(
            conn, lease, execution, proposal, oauth=oauth, dws_mcp=dws_mcp, contact_enabled=True,
            group_enabled=False, stream=None, question_cipher=cipher, step_no=len(state.observations) + 1,
            step_limit=MAX_COMPOSED_READ_STEPS,
        )
        return Observation(outcome.result.status, outcome.result.status in {"resolved", "no_match"},
                           (contact.tool_id, outcome))

    handlers[contact.tool_id] = ReadHandler(
        contact, lookup, lambda _: {},
        lambda state: state.observations[-1].status == "ok"
        and isinstance(state.observations[-1].payload[1], DocumentEvidence)
        and bool(_JOB_LABEL.search(state.observations[-1].payload[1].preview.text)),
    )
    keyword = initial.document_keyword or initial.doc_query
    initial_doc = ToolProposal(DOCUMENT_SEARCH.tool_id, document_keyword=keyword)
    state = execute_composed_read(conn, lease, execution, cipher, planner, initial_doc, handlers)
    _, search = state.observations[0].payload
    notice = None
    if len(search.items) > 1:
        notice = "select_document_partial" if search.status == "partial" else "select_document"
    result = DocumentReadOutcome(
        search.status, search.items, execution.credential_ref, notice,
        group_kind=COMPOSED_DOCUMENT_DIRECTORY,
    )
    for tool_id, outcome in (item.payload for item in state.observations[1:]):
        if tool_id == DOCUMENT_CONTENT.tool_id and outcome is not None:
            if outcome.preview.status == "denied":
                return DocumentReadOutcome("denied", (), execution.credential_ref,
                                           group_kind=COMPOSED_DOCUMENT_DIRECTORY)
            if outcome.preview.status in {"ok", "partial"}:
                contains_identity_hint = bool(_JOB_LABEL.search(outcome.preview.text))
                result = replace(result, status=outcome.preview.status, items=search.items,
                                 notice="directory_evidence_unverified" if contains_identity_hint else None,
                                 preview=None if contains_identity_hint else outcome.preview.text)
        elif tool_id == contact.tool_id:
            if outcome is None:
                return replace(result, notice="directory_evidence_unverified", preview=None)
            authorized = outcome.result.status in {"resolved", "clarify", "no_match", "partial"}
            directory = format_contact_reply(outcome.result, authorized=authorized, query_name=outcome.query_name)
            return replace(result, notice=None, preview=None, directory_evidence=directory)
    return result
