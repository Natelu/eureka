"""Format and stage C09 document search and C10 document content replies for the private requester."""
from datetime import datetime
import re
from zoneinfo import ZoneInfo

from eureka.tasks.contact_read_reply import stage_lookup_reply
from eureka.tasks.group_read_reply import TEMPLATE as GROUP_READ_TEMPLATE

MAX_DISPLAYED_DOCS = 10
MAX_DISPLAYED_KEYWORD_MATCHES = 3
MAX_CARD_DOC_EXCERPT_CHARS = 1500
SHANGHAI = ZoneInfo("Asia/Shanghai")
_EXCERPT_BREAKS = re.compile(
    r"\n[ \t]*\n+|(?<=[。！？])\s*(?=[^\s。！？…」』”’）】])|(?<=[.!?])\s+(?=[A-Z])"
)


def _escape_md_label(text: str) -> str:
    return text.replace("[", "［").replace("]", "］")


def _format_keyword_excerpt(text: str) -> str:
    parts = (" ".join(part.split()) for part in _EXCERPT_BREAKS.split(text))
    return "\n\n".join(f"“{part}”" for part in parts if part)


def _format_doc_line(item) -> str:
    title = _escape_md_label(item.name)
    label = f"[{title}]({item.doc_url})" if item.doc_url else title
    meta: list[str] = []
    if item.type_label:
        meta.append(item.type_label)
    if isinstance(item.updated_at, datetime):
        meta.append(item.updated_at.astimezone(SHANGHAI).strftime("%Y-%m-%d"))
    suffix = f"（{' · '.join(meta)}）" if meta else ""
    return f"• {label}{suffix}"


def format_doc_search_reply(outcome, *, authorized: bool) -> str:
    if not authorized:
        if outcome.status == "unavailable":
            return "暂时无法搜索钉钉文档，请稍后重试。"
        return "搜索钉钉文档需要有效的个人授权，请检查权限或发送 /authorize。"

    keyword = (outcome.keyword or "").strip()
    recent_mode = getattr(outcome, "recent_mode", "") or ""
    if outcome.status == "no_match" or (outcome.status == "ok" and not outcome.items):
        if keyword:
            return f"在你可见的钉钉文档中没有找到与「{keyword}」匹配的文档。"
        if recent_mode == "edited":
            return "暂未查到你最近编辑过的钉钉文档。"
        if recent_mode == "visited":
            return "暂未查到你最近访问过的钉钉文档。"
        return "在你可见的钉钉文档中暂未查到文档记录。"
    if outcome.status == "partial" and not outcome.items:
        return "文档搜索暂未返回完整结果，请补充更精确的关键词重试。"

    shown = outcome.items[:MAX_DISPLAYED_DOCS]
    total = len(outcome.items)
    count_hint = f"共 {total} 篇" if outcome.status == "ok" else f"已拉取 {total} 篇（部分结果）"
    if keyword:
        header = f"找到与「{keyword}」相关的可见文档（{count_hint}）："
    elif recent_mode == "edited":
        header = f"你最近编辑过的钉钉文档（{count_hint}）："
    elif recent_mode == "visited":
        header = f"你最近访问过的钉钉文档（{count_hint}）："
    else:
        header = f"你最近可见的钉钉文档（{count_hint}）："

    lines = [header]
    for item in shown:
        lines.append(_format_doc_line(item))

    if outcome.status == "partial":
        lines.append("当前仅显示部分搜索结果（超出单次分页上限），可补充更精确的关键词缩小范围。")
    elif total > MAX_DISPLAYED_DOCS:
        lines.append(f"仅展示前 {MAX_DISPLAYED_DOCS} 篇，如需查找其余文档请补充更具体的关键词。")

    if any(item.is_readable_markdown for item in shown):
        lines.append("如需阅读某篇在线文档的正文，可以直接说「读一下《文档标题》的内容」。")
    return "\n".join(lines)


def stage_doc_search_reply(conn, lease, principal, outcome, credential_ref, cipher):
    authorized = (
        outcome.status in {"ok", "no_match", "partial"}
        and cipher.credential_is_current(conn, principal, credential_ref)
    )
    message = format_doc_search_reply(outcome, authorized=authorized)
    stage_lookup_reply(
        conn, lease, principal, message, credential_ref if authorized else None,
        cipher, template=GROUP_READ_TEMPLATE,
    )


def format_doc_read_reply(outcome, *, authorized: bool) -> str:
    if not authorized:
        if outcome.status == "unavailable":
            return "暂时无法读取文档正文，请稍后重试。"
        return "读取文档正文需要有效的个人授权，请检查权限或发送 /authorize。"

    query = (outcome.query or "").strip()
    if outcome.status == "no_match":
        return f"在你可见的钉钉文档中没有找到与「{query}」匹配的文档，请核对文档标题后重试。"

    if outcome.status == "clarify":
        lines = [f"找到多篇与「{query}」匹配的可见文档，请提供更完整的文档标题后重试："]
        for item in outcome.candidates[:MAX_DISPLAYED_DOCS]:
            lines.append(_format_doc_line(item))
        if len(outcome.candidates) > MAX_DISPLAYED_DOCS:
            lines.append(f"仅展示前 {MAX_DISPLAYED_DOCS} 篇候选文档，请补充更精确的标题。")
        return "\n".join(lines)

    if outcome.status == "unsupported_type":
        doc = outcome.doc
        title = _escape_md_label(doc.name) if doc is not None else query
        type_label = doc.type_label if doc is not None else "该类型文件"
        has_link = bool(doc is not None and doc.doc_url)
        doc_ref = f"[{title}]({doc.doc_url})" if has_link else f"「{title}」"
        view_tip = "你可以点击链接在钉钉中查看。" if has_link else "请在钉钉文档或钉盘中打开查看。"
        return (
            f"已定位到 {doc_ref}（{type_label}），但当前仅支持读取钉钉在线文档（adoc）及 "
            f"PDF / Word（docx）/ TXT / Markdown 文件正文，暂不支持直接解析{type_label}内容。{view_tip}"
        )

    if outcome.status == "file_too_large":
        doc = outcome.doc
        title = _escape_md_label(doc.name) if doc is not None else query
        type_label = doc.type_label if doc is not None else "文件"
        has_link = bool(doc is not None and doc.doc_url)
        doc_ref = f"[{title}]({doc.doc_url})" if has_link else f"「{title}」"
        view_tip = "你可以点击链接在钉钉中查看。" if has_link else "请在钉钉文档或钉盘中打开查看。"
        return f"已定位到 {doc_ref}（{type_label}），但文件超过 8 MB 解析上限，暂不支持直接读取。{view_tip}"

    if outcome.status == "empty_text":
        doc = outcome.doc
        title = _escape_md_label(doc.name) if doc is not None else query
        type_label = doc.type_label if doc is not None else "文件"
        has_link = bool(doc is not None and doc.doc_url)
        doc_ref = f"[{title}]({doc.doc_url})" if has_link else f"「{title}」"
        view_tip = "你可以点击链接在钉钉中查看。" if has_link else "请在钉钉文档或钉盘中打开查看。"
        return f"已打开 {doc_ref}（{type_label}），但未能提取到可选文字（可能是扫描版图片文件或正文为空）。{view_tip}"

    if outcome.status == "not_found":
        return f"未能读取「{query}」的内容（文档可能已被移动、删除或无权查看）。"

    doc = outcome.doc
    title = doc.name if doc is not None else query
    doc_url = doc.doc_url if doc is not None else ""
    header = f"文档「{title}」"
    if doc_url:
        header = f"{header} · [打开原文档]({doc_url})"

    content = (outcome.content or "").strip()
    if not content:
        return f"{header}\n\n当前文档正文为空。"

    content_kw = (getattr(outcome, "content_keyword", "") or "").strip()
    if content_kw:
        matches = getattr(outcome, "keyword_matches", ()) or ()
        if not matches:
            note = "（注意：文档较长，仅在扫描范围内检索。）" if outcome.truncated else ""
            return f"{header}\n\n在文档正文中未找到包含「{content_kw}」的片段。{note}"
        shown = matches[:MAX_DISPLAYED_KEYWORD_MATCHES]
        blocks = [header, f"关键词「{content_kw}」 · 展示 {len(shown)} 条匹配片段"]
        for idx, match in enumerate(shown, 1):
            page = f" · PDF 第 {match.page_number} 页" if match.page_number is not None else ""
            blocks.extend((f"【片段 {idx}{page}】", _format_keyword_excerpt(match.snippet)))
        if len(matches) > len(shown):
            blocks.append("另有匹配片段未展示。")
        if outcome.truncated:
            end_tip = "点击上方链接查看原文档" if doc_url else "在钉钉中打开原文件查看"
            blocks.append(f"（文档较长，仅在扫描范围内检索，完整内容请{end_tip}。）")
        return "\n\n".join(blocks)

    display_truncated = outcome.truncated or len(content) > MAX_CARD_DOC_EXCERPT_CHARS
    excerpt = content[:MAX_CARD_DOC_EXCERPT_CHARS].rstrip() if len(content) > MAX_CARD_DOC_EXCERPT_CHARS else content
    lines = [header, "", excerpt]
    if display_truncated:
        end_tip = "点击上方链接查看原文档" if doc_url else "在钉钉中打开原文件查看"
        lines.extend((
            "",
            f"…（正文较长，已截断展示前 {MAX_CARD_DOC_EXCERPT_CHARS} 字，完整内容请{end_tip}。）",
        ))
    return "\n".join(lines)


def stage_doc_read_reply(conn, lease, principal, outcome, credential_ref, cipher):
    ok_statuses = {"ok", "clarify", "no_match", "unsupported_type", "file_too_large", "empty_text", "not_found"}
    authorized = (
        outcome.status in ok_statuses
        and cipher.credential_is_current(conn, principal, credential_ref)
    )
    message = format_doc_read_reply(outcome, authorized=authorized)
    stage_lookup_reply(
        conn, lease, principal, message, credential_ref if authorized else None,
        cipher, template=GROUP_READ_TEMPLATE,
    )
