"""Carry the trusted origin and optional quoted message through the encrypted model question."""
from dataclasses import dataclass, field
from datetime import datetime
import json
import unicodedata
from typing import Literal
from uuid import UUID

QUOTE_WRITE_ACTIONS = ("quote_todo", "quote_meeting")
BOUND_WRITE_ACTIONS = (*QUOTE_WRITE_ACTIONS, "group_todo")
_PREFIX = "\x1equote-write:"


@dataclass(frozen=True)
class QuotedWrite:
    kind: Literal["todo", "calendar", "clarify"]
    text: str | None = field(repr=False)
    requested_at: datetime
    credential_ref: UUID | None = field(default=None, repr=False)
    quoted_at: datetime | None = None
    source_group: str | None = field(default=None, repr=False)
    clarification: dict | None = field(default=None, repr=False)
    group_name: str | None = field(default=None, repr=False)
    group_facts: dict | None = field(default=None, repr=False)


def clean_display_name(value) -> str | None:
    """A bounded callback display label; never an authoritative identity or instruction."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    value = unicodedata.normalize("NFKC", value).strip()
    if not 1 <= len(value) <= 24 or len(value.split()) > 3 or not any(c.isalpha() for c in value):
        return None
    if not all(c.isalnum() or c in " ·.-" for c in value):
        return None
    return value


def encode_question(question: str, quoted_write: QuotedWrite | None, *, sender_display_name=None) -> str:
    name = clean_display_name(sender_display_name)
    if quoted_write is None and name is None and not question.startswith(_PREFIX):
        return question
    quote = None
    if quoted_write is not None:
        quote = {
            "kind": quoted_write.kind,
            "text": quoted_write.text,
            "requested_at": quoted_write.requested_at.isoformat(),
            "credential_ref": str(quoted_write.credential_ref) if quoted_write.credential_ref else None,
            "quoted_at": quoted_write.quoted_at.isoformat() if quoted_write.quoted_at else None,
            "source_group": quoted_write.source_group,
            "clarification": quoted_write.clarification,
            "group_name": quoted_write.group_name,
            "group_facts": quoted_write.group_facts,
        }
    return _PREFIX + json.dumps({"question": question, "quote": quote, "sender_display_name": name}, ensure_ascii=False)


def decode_question(payload: str) -> tuple[str, QuotedWrite | None]:
    question, quote, _ = decode_request_question(payload)
    return question, quote


def decode_request_question(payload: str) -> tuple[str, QuotedWrite | None, str | None]:
    if not payload.startswith(_PREFIX):
        return payload, None, None
    try:
        data = json.loads(payload.removeprefix(_PREFIX))
        question, quote = data["question"], data["quote"]
        if not isinstance(question, str) or not 1 <= len(question.encode()) <= 2048:
            raise ValueError
        name = clean_display_name(data.get("sender_display_name"))
        if quote is None:
            return question, None, name
        kind, text = quote["kind"], quote["text"]
        requested_at = datetime.fromisoformat(quote["requested_at"])
        quoted_at = datetime.fromisoformat(quote["quoted_at"]) if quote.get("quoted_at") is not None else None
        source_group = quote.get("source_group")
        raw_ref = quote["credential_ref"]
        if (kind not in ("todo", "calendar", "clarify") or requested_at.utcoffset() is None
                or (quoted_at is not None and quoted_at.utcoffset() is None)):
            raise ValueError
        if text is None:
            if not source_group or quoted_at is not None:
                raise ValueError
        elif not isinstance(text, str) or not text.strip() or len(text) > 2500:
            raise ValueError
        if source_group is not None and (
            not isinstance(source_group, str) or not 1 <= len(source_group) <= 256
            or any(ch.isspace() or not ch.isprintable() for ch in source_group)
        ):
            raise ValueError
        group_name = quote.get("group_name")
        if group_name is not None and (not isinstance(group_name, str) or len(group_name) > 128):
            raise ValueError
        group_facts = quote.get("group_facts")
        if group_facts is not None and not isinstance(group_facts, dict):
            raise ValueError
        return question, QuotedWrite(
            kind, text, requested_at, UUID(raw_ref) if raw_ref else None,
            quoted_at=quoted_at, source_group=source_group,
            clarification=quote.get("clarification"),
            group_name=group_name,
            group_facts=group_facts,
        ), name
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("invalid quoted model question") from None
