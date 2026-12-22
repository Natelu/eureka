"""Reusable composition handlers for DWS Doc MCP document reads."""
from dataclasses import dataclass, field

from eureka.agent.budget import MAX_COMPOSED_READ_STEPS
from eureka.agent.runtime import Observation
from eureka.tasks.composed_read import ReadHandler
from eureka.tasks.document_content import DocumentPreview, execute_document_preview, search_document_for_agent
from eureka.tools.document_tools import DOCUMENT_CONTENT, DOCUMENT_SEARCH
from eureka.tools.gateway_documents import DocSearchOutcome


@dataclass(frozen=True)
class DocumentEvidence:
    search: DocSearchOutcome = field(repr=False)
    preview: DocumentPreview = field(repr=False)


def _candidates(result: DocSearchOutcome):
    return {
        "coverage": result.status,
        **{f"candidate_{index}": f"{item.node_id} {item.name[:120]}"
           for index, item in enumerate(result.items[:4], 1)},
    }


def document_read_handlers(conn, lease, execution, *, oauth, dws_mcp, cipher):
    def search(decision, state):
        keyword = decision.action.document_keyword or decision.action.doc_query
        result = search_document_for_agent(
            conn, lease, execution, keyword, oauth=oauth, dws_mcp=dws_mcp,
            question_cipher=cipher, step_no=len(state.observations) + 1, step_limit=MAX_COMPOSED_READ_STEPS,
        )
        return Observation(result.status, result.status in {"ok", "no_match"}, (DOCUMENT_SEARCH.tool_id, result))

    def read(decision, state):
        _, result = state.observations[-1].payload
        if result.status != "ok" or len(result.items) != 1 or result.items[0].node_id != decision.action.document_node:
            return Observation("unavailable", False, (DOCUMENT_CONTENT.tool_id, None))
        item, = result.items
        preview = execute_document_preview(
            conn, lease, execution, item, oauth=oauth, dws_mcp=dws_mcp, question_cipher=cipher,
            summarize=True, step_no=len(state.observations) + 1, step_limit=MAX_COMPOSED_READ_STEPS,
        )
        return Observation(preview.status, preview.status == "ok",
                           (DOCUMENT_CONTENT.tool_id, DocumentEvidence(result, preview)))

    return {
        DOCUMENT_SEARCH.tool_id: ReadHandler(
            DOCUMENT_SEARCH, search, _candidates,
            lambda state: not any(item.payload[0] == DOCUMENT_SEARCH.tool_id for item in state.observations),
        ),
        DOCUMENT_CONTENT.tool_id: ReadHandler(
            DOCUMENT_CONTENT, read,
            lambda evidence: {"document_excerpt": evidence.preview.text},
            lambda state: state.observations[-1].payload[0] == DOCUMENT_SEARCH.tool_id
            and state.observations[-1].status == "ok" and len(state.observations[-1].payload[1].items) == 1,
        ),
    }
