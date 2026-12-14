"""Read one selected document and retain only the bounded private reply."""
from dataclasses import asdict, dataclass, field
import logging
import re
from time import monotonic
from uuid import UUID

from eureka.agent.budget import MAX_AGENT_STEPS
from eureka.agent.planner import PlanningFailed
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.todo import serialize_todo_request
from eureka.tasks.agent_model_steps import checkpoint_observation, take_followup
from eureka.tasks.agent_outcomes import OfficeNoticeOutcome, WriteHandoff
from eureka.tasks.agent_runtime import checkpoint_fixed_tool, require_tool_dispatch
from eureka.tasks.calendar_read_reply import MESSAGE_TODO_NOTICE
from eureka.tasks.document_jobs import document_title, parse_document_reference, read_document_reference
from eureka.tasks.leases import remaining_agent_seconds
from eureka.tools.document_tools import DOCUMENT_CONTENT, DOCUMENT_SEARCH
from eureka.tools.gateway_documents import read_document_content, recheck_document_reply, search_document_pilot
from eureka.workplace.query import name_key
from eureka.workplace.retrieval import Evidence, SearchResult, SearchScope

_INLINE_LINK = re.compile(r"!?\[([^\[\]\n]*)\]\([^\)\n]*\)")
_URL_OR_TAG = re.compile(r"https?://[^\s<>）。，；]+|<[^>\n]*>", re.IGNORECASE)
_HEADING = re.compile(r"^#{1,6}\s+")
_MAX_LINES = 6
_MAX_LINE_CHARS = 180
_NAMED_REQUEST = re.compile(
    r"^(?:请\s*)?(?:帮我\s*)?(?P<verb>总结|概括|梳理|读取|读一下)\s*"
    r"(?:《(?P<book>[^《》\r\n]{1,80})》|「(?P<quote>[^「」\r\n]{1,80})」"
    r"|(?P<plain>[^。！!？?\r\n]{1,80}?)文档)(?:的?正文|文档)?[。！!？?]?$"
)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DocumentPreview:
    status: str
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class DocumentReadOutcome:
    result: SearchResult = field(repr=False)
    credential_ref: UUID = field(repr=False)
    notice: str | None = None
    preview: str | None = field(default=None, repr=False)
    group_evidence: str | None = field(default=None, repr=False)
    directory_evidence: str | None = field(default=None, repr=False)


def format_document_preview(markdown, *, summarize, incomplete):
    lines = []
    fenced = None
    clipped = False
    for raw in markdown.splitlines():
        raw = raw.strip()
        fence = raw[:3]
        if fenced is not None:
            if fence == fenced:
                fenced = None
            continue
        if fence in {"```", "~~~"}:
            fenced = fence
            continue
        heading = _HEADING.match(raw)
        raw = _INLINE_LINK.sub(r"\1", _HEADING.sub("", raw))
        line = " ".join(_URL_OR_TAG.sub("", raw).split())
        if line and any(ch.isalnum() for ch in line):
            lines.append((heading is not None, line))
    if not lines:
        return "未取得可显示的文档文字。" if incomplete else "当前文档暂无可显示的文字。"
    if summarize:
        sections = []
        pending = None
        for is_heading, line in lines:
            if is_heading:
                if pending:
                    sections.append(pending)
                pending = line
            elif pending:
                sections.append(f"{pending} — {line}")
                pending = None
        if pending:
            sections.append(pending)
        selected = sections or [line for _, line in lines]
    else:
        selected = [line for _, line in lines]
    result = ["文档要点（原文摘录）" if summarize else "文档正文预览"]
    for line in selected[:_MAX_LINES]:
        if len(line) > _MAX_LINE_CHARS:
            line = line[:_MAX_LINE_CHARS] + "…"
            clipped = True
        result.append(f"• {line}")
    if incomplete or clipped or len(selected) > _MAX_LINES or len(selected) < len(lines):
        result.append("仅展示部分文字，完整内容请查看钉钉原文。")
    return "\n".join(result)


def execute_document_preview(conn, lease, execution, item, *, oauth, pilot, dws_mcp, question_cipher, summarize,
                             step_no=1, checkpoint=None, step_limit=MAX_AGENT_STEPS, decision_checked=False):
    if not pilot.allows_node(item.resource_ref):
        return DocumentPreview("denied")
    if not decision_checked:
        checkpoint_fixed_tool(checkpoint or execution.checkpoint, DOCUMENT_CONTENT, {"node_id": item.resource_ref})

    def observe():
        started = monotonic()
        with conn.transaction():
            deadline = started + min(35, remaining_agent_seconds(conn, lease))
        outcome = read_document_content(
            conn, oauth, execution.principal, item, pilot=pilot, dws_mcp=dws_mcp,
            expected_ref=execution.credential_ref, deadline=deadline,
        )
        logger.info("document_content_read", extra=log_fields(
            "agent_tool_result", tool_id=DOCUMENT_CONTENT.tool_id, step_id=step_no,
            tool_call_id=f"{lease.task_id}:{step_no}", outcome=outcome.status,
            elapsed_ms=int((monotonic() - started) * 1000),
        ))
        if outcome.status not in {"ok", "partial"}:
            return DocumentPreview(outcome.status)
        return DocumentPreview(outcome.status, format_document_preview(
            outcome.markdown, summarize=summarize, incomplete=outcome.status == "partial",
        ))

    return checkpoint_observation(
        conn, lease, execution.principal, question_cipher, execution.credential_ref,
        step_no, observe, encode=asdict, decode=lambda data: DocumentPreview(**data), failed=DocumentPreview,
        step_limit=step_limit,
    )


def search_document_for_agent(conn, lease, execution, keyword, *, oauth, pilot, question_cipher,
                              step_no=1, step_limit=MAX_AGENT_STEPS):
    """Share one retrieval checkpoint across ordinary search and named-document workflows."""
    principal = execution.principal
    scope = SearchScope(*principal.scope[:2], "document", pilot.workspace)

    def observe():
        started = monotonic()
        result = search_document_pilot(
            conn, oauth, principal, keyword, admitted=True,
            pilot_actor=pilot.actor, workspace=pilot.workspace, expected_ref=execution.credential_ref,
            **({"allowed_nodes": pilot.allowed_nodes} if pilot.allowed_nodes is not None else {}),
        )
        if any(item.scope != scope for item in result.items):
            return SearchResult("unavailable")
        logger.info("document_search", extra=log_fields(
            "agent_tool_result", tool_id=DOCUMENT_SEARCH.tool_id, step_id=step_no,
            tool_call_id=f"{lease.task_id}:{step_no}", outcome=result.status,
            elapsed_ms=int((monotonic() - started) * 1000),
        ))
        return result

    def encode(result):
        return {
            "tool": DOCUMENT_SEARCH.tool_id, "workspace": pilot.workspace, "keyword": keyword,
            "status": result.status, "items": [[item.resource_ref, item.title] for item in result.items],
        }

    def decode(saved):
        if (saved.get("tool"), saved.get("workspace"), saved.get("keyword")) != (
            DOCUMENT_SEARCH.tool_id, pilot.workspace, keyword,
        ):
            return SearchResult("unavailable")
        if any(not pilot.allows_node(ref) for ref, _ in saved["items"]):
            return SearchResult("denied")
        return SearchResult(saved["status"], tuple(Evidence(scope, ref, title=title) for ref, title in saved["items"]))

    if execution.checkpoint is None:
        return observe()
    return checkpoint_observation(
        conn, lease, principal, question_cipher, execution.credential_ref, step_no,
        observe, encode=encode, decode=decode, failed=SearchResult, step_limit=step_limit,
    )


def candidate_notice(result, dws_mcp, checkpoint):
    if not result.items or dws_mcp is None or not dws_mcp.document_url or checkpoint is None:
        return None
    return {"ok": "select_document", "partial": "select_document_partial"}.get(result.status)


def draft_document_todo(conn, lease, execution, *, position, oauth, document_pilot, todo_pilot, cipher):
    ref = execution.credential_ref

    def notice(message):
        return OfficeNoticeOutcome(message, ref, ok=False, template=MESSAGE_TODO_NOTICE)

    if document_pilot is None or todo_pilot is None:
        return notice("从文档创建个人待办需要文档查询和待办创建权限。")
    result = read_document_reference(conn, lease, execution, document_pilot, position=position)
    if result is None:
        return notice("找不到该编号的文档。请在此单聊重新搜索，再按回复中的编号加入待办。")
    item, = result.items
    try:
        require_tool_dispatch(conn, lease, execution, cipher)
    except PlanningFailed:
        return notice("本次未能完成文档权限核验，请重新搜索后再试。")
    checked = recheck_document_reply(conn, oauth, execution.principal, item.scope, ref, (item,))
    if checked != (item,):
        return notice("未能确认你仍可查看这份文档，请检查权限或重新搜索。")
    prefix = "跟进文档："
    title = document_title(item.title, max_chars=120 - len(prefix))
    payload = serialize_todo_request({
        "subject": f"{prefix}{title}",
        "description": f"来源：钉钉知识库文档《{title}》\n文档节点：{item.resource_ref}",
    })
    return WriteHandoff("todo", payload, ref, todo_pilot)


def execute_document_request(conn, lease, execution, *, oauth, pilot, dws_mcp, question_cipher):
    reference = parse_document_reference(execution.question)
    named = _NAMED_REQUEST.fullmatch(execution.question.strip()) if reference is None and pilot is not None else None
    if reference is None and named is None:
        return None
    ref = execution.credential_ref
    if pilot is None:
        return DocumentReadOutcome(SearchResult("denied"), ref)
    can_read = dws_mcp is not None and dws_mcp.document_url and execution.checkpoint is not None
    step_no, checkpoint = 1, execution.checkpoint
    if reference is not None:
        position, action = reference
        result = read_document_reference(conn, lease, execution, pilot, position=position)
        if result is None:
            return DocumentReadOutcome(SearchResult("unavailable"), ref, "reference_missing")
        if action is None:
            return DocumentReadOutcome(result, ref)
    else:
        keyword = (named["book"] or named["quote"] or named["plain"]).strip()
        action = "summary" if named["verb"] in {"总结", "概括", "梳理"} else "content"
        if checkpoint is None:
            return None
        proposal = checkpoint_fixed_tool(checkpoint, DOCUMENT_SEARCH, {"keyword": keyword})
        result = search_document_for_agent(conn, lease, execution, proposal.document_keyword, oauth=oauth, pilot=pilot,
                                           question_cipher=question_cipher)
        if not result.items:
            return DocumentReadOutcome(result, ref)
        title = name_key(result.items[0].title)
        if result.status != "ok" or len(result.items) != 1 or title not in {name_key(keyword), name_key(keyword + "文档")}:
            return DocumentReadOutcome(result, ref, candidate_notice(result, dws_mcp, checkpoint))
        if can_read:
            step_no = 2
            checkpoint = take_followup(
                conn, lease, execution.principal, question_cipher, ref, model_dispatch=False,
                document_workspace=pilot.workspace,
            )
    if not can_read or checkpoint is None:
        return DocumentReadOutcome(result if named is not None else SearchResult("unavailable"),
                                   ref, "content_unavailable")
    try:
        preview = execute_document_preview(
            conn, lease, execution, result.items[0], oauth=oauth, pilot=pilot, dws_mcp=dws_mcp,
            question_cipher=question_cipher, summarize=action == "summary", step_no=step_no, checkpoint=checkpoint,
        )
    except PlanningFailed:
        if named is None:
            raise
        return DocumentReadOutcome(result, ref, "content_unavailable")
    if preview.status == "denied":
        return DocumentReadOutcome(SearchResult("denied"), ref)
    if preview.status not in {"ok", "partial"}:
        return DocumentReadOutcome(result if named is not None else SearchResult("unavailable"),
                                   ref, "content_unavailable")
    return DocumentReadOutcome(SearchResult(preview.status, result.items), ref, preview=preview.text)
