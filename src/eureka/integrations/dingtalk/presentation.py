"""DingTalk presentation-only attribution, separate from business content."""
import re

from eureka.agent.context_usage import context_usage_visual_label

AI_SIGNATURE = "由 AI 代发"
STANDARD_AI_SIGNATURE = "由 AI 发送"
# DingTalk card Markdown supports themed color tokens and auxiliary font size.
# Native sampleText and the shared form template cannot carry this Markdown safely.
AI_SIGNATURE_MARKDOWN = f"<font color=common_level3_base_color size=12>{AI_SIGNATURE}</font>"


def attribution_component():
    """A separate, subordinate StandardCard element after the content and actions."""
    return {"type": "markdown", "text": AI_SIGNATURE_MARKDOWN, "id": "eureka_ai_attribution"}


def plain_attribution(text):
    """Retain explicit AI attribution without a blank paragraph or duplicate legacy footer."""
    text = text.rstrip()
    while text.endswith("\n" + AI_SIGNATURE):
        text = text.removesuffix("\n" + AI_SIGNATURE).rstrip()
    if text == AI_SIGNATURE:
        return text
    return f"{text}\n{AI_SIGNATURE}" if text else AI_SIGNATURE


# Ordinary robot Markdown is not the card Markdown renderer: avoid HTML styles and
# provider-supplied markup. Only our own headings, status markers and AI note render.
_URL = re.compile(r"https?://[^\s<>\[\]`*\\|!，。；、！？”’]+", re.IGNORECASE)
_MARKUP = re.compile(r"([\\`*_\[\]<>!~&#|()])")
_LEGACY_ESCAPED = re.compile(r"\\([\\`*_\[\]<>!~&#|()])")


def _literal_markdown(value):
    # Some existing domain formatters already escaped card text; normalize to one layer.
    value = _LEGACY_ESCAPED.sub(r"\1", value)
    parts, end = [], 0
    for match in _URL.finditer(value):
        parts.append(_MARKUP.sub(r"\\\1", value[end:match.start()]))
        # Keep the original visible URL, including query parameters. Do not hide the
        # destination behind provider-controlled link text or permit image/link markup.
        parts.append(match.group())
        end = match.end()
    parts.append(_MARKUP.sub(r"\\\1", value[end:]))
    return "".join(parts)


_RICH_SPAN = re.compile(r"\[([^\]\n]{1,254})\]\((https://[^\s()<>]+)\)|\*\*([^*\n]{1,100})\*\*")
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_MD_BULLET = re.compile(r"^([ ]{0,4})[-*]\s+(.+)$")
_MD_ORDERED = re.compile(r"^([ ]{0,4})(\d+\.)\s+(.+)$")
_MD_QUOTE = re.compile(r"^>\s*(.+)$")


def _render_line(value, *, emphasis=False, links=()):
    if not (emphasis or links):
        return _literal_markdown(value)
    parts, end = [], 0
    for match in _RICH_SPAN.finditer(value):
        label, url, bold = match.groups()
        if label is not None and (label, url) in links:
            rendered = "[" + _MARKUP.sub(r"\\\1", label) + "](" + url + ")"
        elif bold is not None and emphasis:
            rendered = "**" + _MARKUP.sub(r"\\\1", bold) + "**"
        else:
            continue
        parts.extend((_literal_markdown(value[end:match.start()]), rendered))
        end = match.end()
    parts.append(_literal_markdown(value[end:]))
    return "".join(parts)


def _render_markdown_blocks(body, *, emphasis=False, links=()):
    """Render server-sanitized Markdown structure while keeping all external markup escaped."""
    blocks = []
    list_buf = []

    def flush_list():
        if list_buf:
            blocks.append("\n".join(list_buf))
            list_buf.clear()

    for raw in body.splitlines():
        if not raw.strip():
            flush_list()
            continue
        if m := _MD_HEADING.match(raw):
            flush_list()
            blocks.append(f"{m.group(1)} {_render_line(m.group(2), emphasis=emphasis, links=links)}")
        elif m := _MD_BULLET.match(raw):
            list_buf.append(f"{m.group(1)}- {_render_line(m.group(2), emphasis=emphasis, links=links)}")
        elif m := _MD_ORDERED.match(raw):
            list_buf.append(f"{m.group(1)}{m.group(2)} {_render_line(m.group(3), emphasis=emphasis, links=links)}")
        elif m := _MD_QUOTE.match(raw):
            flush_list()
            blocks.append(f"> {_render_line(m.group(1), emphasis=emphasis, links=links)}")
        else:
            flush_list()
            blocks.append(_render_line(raw, emphasis=emphasis, links=links))
    flush_list()
    return blocks


def rich_reply(text, *, title="Eureka", structured=False, status=None):
    """Return the sampleMarkdown contract. Literal data is the default; typed spans opt in.

    Formatting falls back to common Markdown syntax, without unverified HTML colors.
    Status is selected by the already-authorized delivery method, never parsed from text.
    """
    body = text.rstrip()
    # Accept old/new attribution from legacy stored replies but never trust it as metadata.
    while body.splitlines() and body.splitlines()[-1].strip() in {
        AI_SIGNATURE, STANDARD_AI_SIGNATURE, f"*{AI_SIGNATURE}*", f"*{STANDARD_AI_SIGNATURE}*"
    }:
        body = "\n".join(body.splitlines()[:-1]).rstrip()
    emphasis = getattr(text, "emphasis", False)
    links = getattr(text, "links", ())
    if getattr(text, "markdown", False):
        lines = _render_markdown_blocks(body, emphasis=emphasis, links=links)
    else:
        lines = [_render_line(line, emphasis=emphasis, links=links)
                 for line in body.splitlines() if line.strip()]
    if structured and lines and not lines[0].startswith("#"):
        lines[0] = "**" + lines[0] + "**"
    if status:
        lines.insert(0, "**" + status + "**")
    usage = context_usage_visual_label()
    # Markdown block quote creates a subdued, indented auxiliary area without
    # changing message type or relying on undocumented HTML/font attributes.
    # This is a badge-like footer inside the robot bubble, not a native badge.
    lines.append(f"> *{STANDARD_AI_SIGNATURE}*" + (f" · {usage}" if usage else ""))
    return {"title": title, "text": "\n\n".join(lines)}
