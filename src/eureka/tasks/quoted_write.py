"""Carry a bound quoted message through the existing encrypted model question."""
from dataclasses import dataclass, field
from datetime import datetime
import json
import re
from typing import Literal
from uuid import UUID

QUOTE_WRITE_ACTIONS = ("quote_todo", "quote_meeting")
_PREFIX = "\x1equote-write:"
_EVERYONE_ATTENDS = re.compile(
    r"(?:^|[，,。；;：:\n])\s*(?:本群|群里)?(?:的)?(?:所有人|全员|全体成员|全群(?:成员)?)"
    r"(?:都|均)?(?:参加|参会|出席)\s*(?=$|[，,。；;！!\n])"
)
_EXPLICIT_ATTENDEE_OVERRIDE = re.compile(
    r"(?:只|仅)(?:安排|邀请|请|叫|约|拉|给|让|需|要)?(?:我(?:自己)?|本人)"
    r"|(?:不|不要|不用|无需|不必)(?:再)?(?:邀请|叫|拉)(?:其他人|任何人|所有人|全群|群成员)"
    r"|(?:只|仅|改成|改为|换成)(?:邀请|请|叫|约|拉)"
)


@dataclass(frozen=True)
class QuotedWrite:
    kind: Literal["todo", "calendar"]
    text: str = field(repr=False)
    requested_at: datetime
    credential_ref: UUID | None = field(default=None, repr=False)
    quoted_at: datetime | None = None
    source_group: str | None = field(default=None, repr=False)


def invites_source_group(question: str, quote: str, *, selected: bool, named_attendees: tuple[str, ...]) -> bool:
    if _EVERYONE_ATTENDS.search(question):
        return True
    if _EXPLICIT_ATTENDEE_OVERRIDE.search(question):
        return False
    if selected:
        return True
    if named_attendees and all(name in question for name in named_attendees):
        return False
    return bool(_EVERYONE_ATTENDS.search(quote))


def encode_question(question: str, quoted_write: QuotedWrite | None) -> str:
    if quoted_write is None and not question.startswith(_PREFIX):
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
        }
    return _PREFIX + json.dumps({"question": question, "quote": quote}, ensure_ascii=False)


def decode_question(payload: str) -> tuple[str, QuotedWrite | None]:
    if not payload.startswith(_PREFIX):
        return payload, None
    try:
        data = json.loads(payload.removeprefix(_PREFIX))
        question, quote = data["question"], data["quote"]
        if not isinstance(question, str) or not 1 <= len(question.encode()) <= 2048:
            raise ValueError
        if quote is None:
            return question, None
        kind, text = quote["kind"], quote["text"]
        requested_at = datetime.fromisoformat(quote["requested_at"])
        quoted_at = datetime.fromisoformat(quote["quoted_at"]) if quote.get("quoted_at") is not None else None
        source_group = quote.get("source_group")
        raw_ref = quote["credential_ref"]
        if (kind not in ("todo", "calendar") or not isinstance(text, str)
                or not text.strip() or len(text) > 2500 or requested_at.utcoffset() is None
                or (quoted_at is not None and quoted_at.utcoffset() is None)):
            raise ValueError
        if source_group is not None and (
            not isinstance(source_group, str) or not 1 <= len(source_group) <= 256
            or any(ch.isspace() or not ch.isprintable() for ch in source_group)
        ):
            raise ValueError
        return question, QuotedWrite(kind, text, requested_at, UUID(raw_ref) if raw_ref else None,
                                     quoted_at=quoted_at, source_group=source_group)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("invalid quoted model question") from None
