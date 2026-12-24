"""Format C09 document search and C10 document content replies for the private requester."""
import re
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from eureka.tasks.ai_card_stream import escape_card_markdown, numbered, result_count
from eureka.tasks.reply_content import ReplyContent


MAX_DISPLAYED_DOCS = 10
MAX_DISPLAYED_KEYWORD_MATCHES = 3
MAX_CARD_DOC_EXCERPT_CHARS = 1500
KEYWORD_MATCH_SEPARATOR = "\n\n────────────\n\n"
SHANGHAI = ZoneInfo("Asia/Shanghai")
_EXCERPT_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_EXCERPT_HTML_RE = re.compile(r"</?(?:span|font|div|p|strong|em|b|i|u|sub|sup|mark)(?:\s+[^>\n]{0,160})?>", re.IGNORECASE)
_EXCERPT_MD_ESCAPE_RE = re.compile(r"\\([+\-._*#~`!])")


def _clean_excerpt_text(text: str) -> str:
    """Strip noisy DingTalk adoc inline HTML and redundant escapes for plain-text previews."""
    cleaned = _EXCERPT_BR_RE.sub("\n", text)
    cleaned = _EXCERPT_HTML_RE.sub("", cleaned)
    cleaned = _EXCERPT_MD_ESCAPE_RE.sub(r"\1", cleaned)
    return cleaned.strip()


def _escape_md_label(text: str) -> str:
    return text.replace("[", "［").replace("]", "］")


def _keyword_location(match) -> str:
    if match.page_number is not None:
        return f" · PDF 第 {match.page_number} 页"
    if match.slide_number is not None:
        return f" · 第 {match.slide_number} 张幻灯片"
    if match.sheet_name:
        name = "".join(char if char.isprintable() else " " for char in match.sheet_name)
        return f" · 工作表「{_escape_md_label(name)}」"
    return ""


def _format_doc_line(item) -> str:
    title = _escape_md_label(item.name)
    label = f"[{title}]({item.doc_url})" if item.doc_url else title
    meta: list[str] = []
    if item.type_label:
        meta.append(item.type_label)
    if isinstance(item.updated_at, datetime):
        meta.append(item.updated_at.astimezone(SHANGHAI).strftime("%Y-%m-%d"))
    suffix = f"（{' · '.join(meta)}）" if meta else ""
    return f"{label}{suffix}"


def format_doc_search_reply(outcome, *, authorized: bool) -> str:
    text = _format_doc_search_reply(outcome, authorized=authorized)
    if not authorized:
        return text
    links = [(_escape_md_label(item.name), item.doc_url)
             for item in outcome.items[:MAX_DISPLAYED_DOCS] if item.doc_url]
    return ReplyContent(text, links=links)


def _format_doc_search_reply(outcome, *, authorized: bool) -> str:
    if not authorized:
        if outcome.status == "unavailable":
            return "暂时无法搜索钉钉文档，请稍后重试。"
        return "搜索钉钉文档需要有效的个人授权，请检查权限或发送 /authorize。"

    keyword = (outcome.keyword or "").strip()
    if getattr(outcome, "folder", ""):
        scope = f"「{outcome.folder}」"
        if outcome.folder_issue:
            reason = {"ambiguous": "找到多个同名文件夹", "missing": "未找到可确认的同名文件夹",
                      "incomplete": "文件夹搜索结果不完整"}[outcome.folder_issue]
            return f"{scope}：{reason}，无法确定检索范围。可用钉钉文件夹链接精确定位。"
        title = f"{scope} 内名称或正文包含「{keyword}」的文件" if keyword else f"{scope} 的内容"
        count = result_count(len(outcome.items), "项", partial=outcome.status == "partial" or bool(outcome.unchecked))
        lines = [f"{title}（仅当前层） · {count}"]
        lines.extend(numbered(i, _format_doc_line(item)) for i, item in enumerate(outcome.items[:MAX_DISPLAYED_DOCS], 1))
        if not outcome.items:
            lines.append("已检查的范围内没有匹配文件。" if keyword else "暂未列出符合条件的项目。")
        if len(outcome.items) > MAX_DISPLAYED_DOCS:
            lines.append(f"仅展示前 {MAX_DISPLAYED_DOCS} 项。")
        if outcome.unchecked:
            lines.append(f"有 {outcome.unchecked} 个文件正文未能完整检查，结果可能不全。")
        if outcome.status == "partial":
            lines.append("本次检索未覆盖全部内容，可提供更具体的文档链接。")
        return "\n".join(lines)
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
    count_hint = result_count(total, "篇", partial=outcome.status == "partial")
    if keyword:
        header = f"找到与「{keyword}」相关的可见文档（{count_hint}）："
    elif recent_mode == "edited":
        header = f"你最近编辑过的钉钉文档（{count_hint}）："
    elif recent_mode == "visited":
        header = f"你最近访问过的钉钉文档（{count_hint}）："
    else:
        header = f"你最近可见的钉钉文档（{count_hint}）："

    lines = [header]
    for number, item in enumerate(shown, 1):
        lines.append(numbered(number, _format_doc_line(item)))

    if outcome.status == "partial" and total > MAX_DISPLAYED_DOCS:
        lines.append(f"当前仅有部分搜索结果，仅展示已找到的前 {MAX_DISPLAYED_DOCS} 篇；可补充关键词或文件夹缩小范围。")
    elif outcome.status == "partial":
        lines.append("当前仅有部分搜索结果，可补充更精确的关键词或文件夹缩小范围。")
    elif total > MAX_DISPLAYED_DOCS:
        lines.append(f"仅展示前 {MAX_DISPLAYED_DOCS} 篇，如需查找其余文档请补充更具体的关键词。")

    if any(item.is_readable_markdown for item in shown):
        lines.append("如需阅读某篇在线文档的正文，可以直接说「读一下《文档标题》的内容」。")
        if outcome.status == "ok":
            lines.append("也可以直接回复「读第一份」或指定其他编号。")
    return "\n".join(lines)


def format_doc_read_reply(outcome, *, authorized: bool) -> str:
    text = _format_doc_read_reply(outcome, authorized=authorized)
    if not authorized:
        return text
    links = [(_escape_md_label(item.name), item.doc_url)
             for item in getattr(outcome, "candidates", ())[:MAX_DISPLAYED_DOCS] if item.doc_url]
    if outcome.doc is not None and outcome.doc.doc_url:
        links.extend([(_escape_md_label(outcome.doc.name), outcome.doc.doc_url),
                      ("打开原文档", outcome.doc.doc_url)])
    has_summary = (
        outcome.status == "ok"
        and not (getattr(outcome, "content_keyword", "") or "").strip()
        and getattr(getattr(outcome, "summary", None), "markdown", "")
    )
    if has_summary:
        return ReplyContent(text, emphasis=True, links=links, markdown=True)
    return ReplyContent(text, links=links)


def _format_doc_read_reply(outcome, *, authorized: bool) -> str:
    if not authorized:
        if outcome.status == "unavailable":
            return {
                "metadata": "暂时无法获取文档信息，请稍后重试。",
                "download": "文件下载未完成，暂时无法检索正文，请稍后重试。",
                "parse": "文件已下载，但未能解析正文。请检查文件格式或加密状态。",
                "content": "钉钉文档正文接口暂不可用，请稍后重试。",
                "invalid_response": "未能核实返回的文档内容，请检查链接或稍后重试。",
            }.get(getattr(outcome, "failure_stage", ""), "暂时无法读取文档正文，请稍后重试。")
        return "读取文档正文需要有效的个人授权，请检查权限或发送 /authorize。"

    query = (outcome.query or "").strip()
    if outcome.status == "no_match":
        return f"在你可见的钉钉文档中没有找到与「{query}」匹配的文档，请核对文档标题后重试。"
    if outcome.status == "partial":
        return f"「{query}」的搜索范围未查完。请发来文档链接或补充更完整的标题。"

    if outcome.status == "clarify":
        if outcome.clarify_reason == "multiple_titles":
            heading = f"找到多篇标题与「{query}」相同的可见文档。"
        elif outcome.clarify_reason == "body_only_fallback":
            heading = f"钉钉返回了与「{query}」相关的候选。请确认要读的文档。"
        else:
            count = "多篇" if len(outcome.candidates) > 1 else "一篇"
            heading = f"找到{count}与「{query}」标题相近的可见文档。"
        count = result_count(len(outcome.candidates), "篇", partial=outcome.search_incomplete)
        lines = [f"{heading}（{count}）"]
        if outcome.search_incomplete:
            lines.append("目前仅查看了部分搜索结果。")
        for i, item in enumerate(outcome.candidates[:MAX_DISPLAYED_DOCS], 1):
            lines.append(numbered(i, _format_doc_line(item)))
        if len(outcome.candidates) > MAX_DISPLAYED_DOCS:
            lines.append(f"仅展示前 {MAX_DISPLAYED_DOCS} 篇候选文档。")
        lines.append("请把目标文档的链接发给我，或补充更完整的标题。")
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
            f"PDF / Word（docx）/ PPT（pptx）/ Excel（xlsx）/ TXT / Markdown 文件正文，"
            f"暂不支持直接解析{type_label}内容。{view_tip}"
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
    content_kw = (getattr(outcome, "content_keyword", "") or "").strip()
    if content_kw:
        matches = getattr(outcome, "keyword_matches", ()) or ()
        search_truncated = outcome.search_truncated
        if not matches:
            scope = "已扫描的正文范围内" if search_truncated else "文档正文中"
            return f"{header}\n\n在{scope}未找到包含「{content_kw}」的片段。"
        shown = matches[:MAX_DISPLAYED_KEYWORD_MATCHES]
        match_blocks: list[str] = []
        for idx, match in enumerate(shown, 1):
            snippet = " ".join(match.snippet.split())
            match_blocks.append(f"【第 {idx} 处{_keyword_location(match)}】\n\n“{snippet}”")
        blocks = [header, f"关键词「{content_kw}」 · 展示 {len(shown)} 条匹配片段",
                  KEYWORD_MATCH_SEPARATOR.join(match_blocks)]
        if len(matches) > len(shown):
            blocks.append("另有匹配片段未展示。")
        if search_truncated:
            end_tip = "点击上方链接查看原文档" if doc_url else "在钉钉中打开原文件查看"
            blocks.append(f"（文档较长，仅在扫描范围内检索，完整内容请{end_tip}。）")
        return "\n\n".join(blocks)

    if not content:
        return f"{header}\n\n当前文档正文为空。"

    summary = getattr(outcome, "summary", None)
    if summary is not None and getattr(summary, "markdown", ""):
        summary_header = f"文档总结「{title}」"
        if doc_url:
            summary_header = f"{summary_header} · [打开原文档]({doc_url})"
        blocks = [summary_header]
        focus_label = (getattr(summary, "focus", "") or getattr(outcome, "summary_focus", "") or "").strip()
        if focus_label:
            blocks.append(f"关注点：{focus_label}")
        blocks.append(summary.markdown.strip())
        blocks.append(f"（{summary.coverage_note()}）")
        return "\n\n".join(blocks)

    cleaned_content = _clean_excerpt_text(content)
    display_truncated = outcome.truncated or len(cleaned_content) > MAX_CARD_DOC_EXCERPT_CHARS
    excerpt = (
        cleaned_content[:MAX_CARD_DOC_EXCERPT_CHARS].rstrip()
        if len(cleaned_content) > MAX_CARD_DOC_EXCERPT_CHARS
        else cleaned_content
    )
    lines = [header]
    if getattr(outcome, "summary_failed", False):
        lines.extend(("", "暂时无法生成文档摘要，以下先展示文档前段原文预览："))
    lines.extend(("", excerpt))
    if display_truncated:
        end_tip = "点击上方链接查看原文档" if doc_url else "在钉钉中打开原文件查看"
        lines.extend((
            "",
            f"…（正文较长，已截断展示前 {len(excerpt)} 字，完整内容请{end_tip}。）",
        ))
    return "\n".join(lines)

_MAX_PREVIEW = 480
_INLINE_DOC_LINK = re.compile(r"!?\[([^\]\n]*)\]\([^\n)]*\)")
_BARE_URL = re.compile(r"https?://[^\s<>]+", re.I)


def _card_literal(text: str) -> str:
    clean = "".join(ch if ch.isprintable() else " " for ch in text)
    clean = _INLINE_DOC_LINK.sub(r"\1", clean)
    clean = _BARE_URL.sub("［原文链接］", clean)
    return escape_card_markdown(" ".join(clean.split()))


def _original_link(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
    except ValueError:
        return None
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
            or not (host == "dingtalk.com" or host.endswith(".dingtalk.com"))
            or any(not ch.isprintable() or ch.isspace() for ch in url)):
        return None
    return f"[打开原文档]({url.replace('(', '%28').replace(')', '%29')})"


def format_doc_read_card_reply(outcome, *, authorized: bool) -> str:
    """Scannable AI-card preview. Never render document markup or imply a generated summary."""
    if not authorized or outcome.status != "ok":
        return escape_card_markdown(format_doc_read_reply(outcome, authorized=authorized))

    doc = outcome.doc
    title = _card_literal(doc.name if doc is not None else outcome.query or "未命名文档")
    blocks = [f"**{title or '未命名文档'}**"]
    if doc is not None and (kind := _card_literal(doc.type_label or "")):
        blocks.append(kind)

    needle = (outcome.content_keyword or "").strip()
    summary = getattr(outcome, "summary", None)
    if not needle and summary is not None and getattr(summary, "markdown", ""):
        focus_label = (getattr(summary, "focus", "") or getattr(outcome, "summary_focus", "") or "").strip()
        if focus_label:
            blocks.append(f"**关注点**：{_card_literal(focus_label)}")
        blocks.append(summary.markdown.strip())
        blocks.append(f"_{_card_literal(summary.coverage_note())}_")
        if doc is not None and (link := _original_link(doc.doc_url or "")):
            blocks.append(link)
        return "\n\n".join(blocks)

    if needle:
        matches = outcome.keyword_matches or ()
        lines = [f"**关键词匹配：{_card_literal(needle)}**"]
        for i, match in enumerate(matches[:MAX_DISPLAYED_KEYWORD_MATCHES], 1):
            snippet = " ".join(match.snippet.split())
            clipped = snippet[:220].rstrip() + ("…" if len(snippet) > 220 else "")
            location = _card_literal(_keyword_location(match))
            lines.append(f"- **第 {i} 处{' ' + location if location else ''}**：{_card_literal(clipped)}")
        if not matches:
            lines.append("已扫描的正文范围内没有匹配片段。")
        elif len(matches) > MAX_DISPLAYED_KEYWORD_MATCHES:
            lines.append("另有匹配片段未展示。")
        blocks.append("\n".join(lines))
        if outcome.search_truncated:
            blocks.append("仅检索了部分正文，结果可能不全。")
    else:
        raw = (outcome.content or "").strip()
        preview = []
        remaining = _MAX_PREVIEW
        clipped = bool(outcome.truncated)
        for line in raw.splitlines():
            clean = re.sub(r"^\s{0,3}(?:#{1,6}|>)\s+", "", line).strip()
            if not clean:
                continue
            if remaining <= 0 or len(preview) == 5:
                clipped = True
                break
            if len(clean) > remaining:
                clean = clean[:remaining].rstrip() + "…"
                clipped = True
            remaining -= len(clean)
            preview.append(_card_literal(clean))
        if preview:
            prefix = "暂时无法生成文档摘要，以下为" if getattr(outcome, "summary_failed", False) else ""
            blocks.append(f"**{prefix}正文预览（非摘要）**\n\n" + "\n\n".join(preview))
        else:
            blocks.append("未取得可展示的正文。")
        if clipped:
            blocks.append("仅展示部分原文。")

    if doc is not None and (link := _original_link(doc.doc_url or "")):
        blocks.append(link)
    return "\n\n".join(blocks)
