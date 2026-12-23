"""Typed presentation metadata for encrypted private outbox messages.

Text is literal by default. Only our model reply contract grants bounded emphasis;
only authorized document result formatters attach exact, allowlisted link pairs.
No model, external text or provider field controls the presentation mode.
"""
import json
import re
from urllib.parse import urlsplit

_PREFIX = "\x1ereureka-response-v1:"
_UNSAFE_URL = re.compile(r"[\s\[\]()<>\\`*|]")


def safe_document_link(url):
    if not isinstance(url, str) or not 1 <= len(url) <= 2048 or not url.isprintable() or _UNSAFE_URL.search(url):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        return (parts.scheme == "https" and (host == "dingtalk.com" or host.endswith(".dingtalk.com"))
                and parts.username is None and parts.password is None and parts.port in (None, 443))
    except ValueError:
        return False


class ReplyContent(str):
    """Compatibility with legacy text callers; formatting is explicit metadata."""
    def __new__(cls, text, *, emphasis=False, links=()):
        obj = super().__new__(cls, text)
        obj.emphasis = emphasis is True
        obj.links = tuple((label, url) for label, url in links
                          if isinstance(label, str) and 1 <= len(label) <= 254
                          and label.isprintable() and "[" not in label and "]" not in label
                          and safe_document_link(url))[:20]
        return obj


def encode_reply_content(text):
    if not isinstance(text, ReplyContent) and not text.startswith(_PREFIX):
        return text
    return _PREFIX + json.dumps({
        "text": str(text), "emphasis": getattr(text, "emphasis", False),
        "links": getattr(text, "links", ()),
    }, ensure_ascii=False)


def decode_reply_content(payload):
    if not payload.startswith(_PREFIX):
        return payload
    try:
        data = json.loads(payload.removeprefix(_PREFIX))
        if set(data) != {"text", "emphasis", "links"} or not isinstance(data["text"], str):
            raise ValueError
        if type(data["emphasis"]) is not bool or not isinstance(data["links"], list):
            raise ValueError
        return ReplyContent(data["text"], emphasis=data["emphasis"], links=data["links"])
    except (TypeError, ValueError, KeyError):
        # Do not show a private serialization envelope or its metadata.
        return "本条回复格式无法解析，请重新发起请求。"
