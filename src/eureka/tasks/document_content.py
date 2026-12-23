"""Read DWS Doc MCP documents inside bounded Agent Loop steps and render private replies."""
from dataclasses import asdict, dataclass, field
import logging
import re
from time import monotonic
from uuid import UUID

from eureka.agent.budget import MAX_AGENT_STEPS
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.dws_docs import DwsDocItem
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tasks.contact_read_reply import COMPOSED_GROUP_DOCUMENTS
from eureka.tools.document_tools import DOCUMENT_CONTENT, DOCUMENT_SEARCH
from eureka.tools.gateway_documents import DocSearchOutcome, read_my_doc, search_my_docs

_INLINE_LINK = re.compile(r"!?\[([^\[\]\n]*)\]\([^\)\n]*\)")
_URL_OR_TAG = re.compile(r"https?://[^\s<>）。，；]+|<[^>\n]*>", re.IGNORECASE)
_HEADING = re.compile(r"^#{1,6}\s+")
_MAX_LINES = 6
_MAX_LINE_CHARS = 180
_MAX_CANDIDATES = 4

MESSAGES = {
    "ok": "找到了以下可见的钉钉文档。",
    "partial": "以下是已核验的部分文档结果，查询范围尚未覆盖完整。",
    "no_match": "在当前可见的钉钉文档中，没有找到匹配的文档。",
    "denied": "本次文档查询缺少有效的个人授权或文档权限。请先检查权限或发送 /authorize。",
    "unavailable": "本次文档查询暂时无法完成，请稍后重试。",
    "select_document": "找到多篇候选文档，请直接告知文档标题或链接让我读取具体内容。",
    "select_document_partial": "以下是已核验的部分候选文档，请告知具体文档标题或链接以便继续读取。",
    "directory_evidence_unverified": "已找到来源文档，暂时无法用其中的身份线索核验部门。",
    "composition_document_denied": "文档部分因权限限制无法查证。上述群消息仅作线索。",
}

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DocumentPreview:
    status: str
    text: str = field(default="", repr=False)


@dataclass(frozen=True)
class DocumentReadOutcome:
    status: str
    items: tuple[DwsDocItem, ...] = field(default=(), repr=False)
    credential_ref: UUID | None = field(default=None, repr=False)
    notice: str | None = None
    preview: str | None = field(default=None, repr=False)
    group_evidence: str | None = field(default=None, repr=False)
    directory_evidence: str | None = field(default=None, repr=False)
    group_kind: str = COMPOSED_GROUP_DOCUMENTS


def document_title(title: str, *, max_chars: int = 120) -> str:
    cleaned = "".join(character if character.isprintable() else " " for character in title)
    return cleaned[:max_chars].strip() or "未命名文档"


def format_document_preview(markdown: str, *, summarize: bool, incomplete: bool) -> str:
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


def format_composed_document_reply(outcome: DocumentReadOutcome, *, authorized: bool) -> str:
    if not authorized:
        return MESSAGES["denied"] if outcome.status == "denied" else MESSAGES["unavailable"]
    status_key = outcome.notice or outcome.status
    lines = [MESSAGES.get(status_key, MESSAGES["unavailable"])]
    for number, item in enumerate(outcome.items, 1):
        lines.append(f"• 〔{number}〕{document_title(item.name)}（节点 {item.node_id}）")
    rendered = "\n".join(lines)
    if outcome.preview:
        rendered += "\n\n" + outcome.preview
    if outcome.directory_evidence:
        rendered += "\n\n" + outcome.directory_evidence
    return f"{outcome.group_evidence}\n\n{rendered}" if outcome.group_evidence else rendered


def execute_document_preview(conn, lease, execution, item: DwsDocItem, *, oauth, dws_mcp, question_cipher,
                             summarize: bool, step_no: int = 1, step_limit: int = MAX_AGENT_STEPS) -> DocumentPreview:
    if dws_mcp is None or not dws_mcp.allows_doc_search(execution.principal):
        return DocumentPreview("denied")

    def observe():
        started = monotonic()
        res = read_my_doc(
            conn, oauth, lease, item.node_id, dws_mcp=dws_mcp, credential_ref=execution.credential_ref,
        )
        outcome_status = (
            ("partial" if res.truncated else "ok")
            if res.status == "ok"
            else ("denied" if res.status == "denied" else "unavailable")
        )
        logger.info("document_content_read", extra=log_fields(
            "agent_tool_result", tool_id=DOCUMENT_CONTENT.tool_id, step_id=step_no,
            tool_call_id=f"{lease.task_id}:{step_no}", outcome=outcome_status,
            elapsed_ms=int((monotonic() - started) * 1000),
        ))
        if outcome_status not in {"ok", "partial"}:
            return DocumentPreview(outcome_status)
        return DocumentPreview(outcome_status, format_document_preview(
            res.content, summarize=summarize, incomplete=outcome_status == "partial",
        ))

    return checkpoint_observation(
        conn, lease, execution.principal, question_cipher, execution.credential_ref,
        step_no, observe, encode=asdict, decode=lambda data: DocumentPreview(**data), failed=DocumentPreview,
        step_limit=step_limit,
    )


def search_document_for_agent(conn, lease, execution, keyword: str, *, oauth, dws_mcp, question_cipher,
                              step_no: int = 1, step_limit: int = MAX_AGENT_STEPS) -> DocSearchOutcome:
    """Search visible DingTalk documents via DWS Doc MCP with observation checkpointing."""
    principal = execution.principal
    if dws_mcp is None or not dws_mcp.allows_doc_search(principal):
        return DocSearchOutcome("denied", keyword)

    def observe():
        started = monotonic()
        result = search_my_docs(
            conn, oauth, lease, keyword, dws_mcp=dws_mcp, credential_ref=execution.credential_ref,
        )
        files = tuple(item for item in result.items if item.node_type != "folder")[:_MAX_CANDIDATES]
        status = result.status
        if status == "ok" and not files:
            status = "no_match"
        bounded = DocSearchOutcome(status, keyword, items=files)
        logger.info("document_search", extra=log_fields(
            "agent_tool_result", tool_id=DOCUMENT_SEARCH.tool_id, step_id=step_no,
            tool_call_id=f"{lease.task_id}:{step_no}", outcome=bounded.status,
            elapsed_ms=int((monotonic() - started) * 1000),
        ))
        return bounded

    def encode(result: DocSearchOutcome):
        return {
            "tool": DOCUMENT_SEARCH.tool_id,
            "keyword": keyword,
            "status": result.status,
            "items": [[item.node_id, item.name, item.extension, item.doc_url] for item in result.items],
        }

    def decode(saved):
        if (saved.get("tool"), saved.get("keyword")) != (DOCUMENT_SEARCH.tool_id, keyword):
            return DocSearchOutcome("unavailable", keyword)
        items = tuple(
            DwsDocItem(node_id=ref, name=name, extension=ext, doc_url=url)
            for ref, name, ext, url in saved["items"]
        )
        return DocSearchOutcome(saved["status"], keyword, items=items)

    if execution.checkpoint is None:
        return observe()
    return checkpoint_observation(
        conn, lease, principal, question_cipher, execution.credential_ref, step_no,
        observe, encode=encode, decode=decode, failed=lambda status: DocSearchOutcome(status, keyword),
        step_limit=step_limit,
    )
