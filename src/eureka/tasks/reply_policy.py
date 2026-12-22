"""Conversation reply-audience and privacy boundary policy shared across chat adapters."""
import json
from typing import Literal

from eureka.tasks.group_intent import contains_hard_pii
from eureka.tasks.request_context import RequestContext

ALL_PUBLIC_GROUPS = "*"
ReplyAudience = Literal["private", "group", "handoff_private"]


def parse_public_groups(value) -> frozenset[str]:
    if value is None or not str(value).strip() or str(value).strip() == ALL_PUBLIC_GROUPS:
        return frozenset({ALL_PUBLIC_GROUPS})
    groups = json.loads(value)
    if not isinstance(groups, list) or any(
        not isinstance(item, str) or not 1 <= len(item) <= 256 or any(c.isspace() for c in item)
        for item in groups
    ):
        raise ValueError("invalid group interaction conversation policy")
    return frozenset(groups) if groups else frozenset({ALL_PUBLIC_GROUPS})


def group_allows_public_reply(group_id: str, public_groups) -> bool:
    return bool(public_groups) and (ALL_PUBLIC_GROUPS in public_groups or group_id in public_groups)


def evaluate_reply_audience(
    ctx: RequestContext,
    *,
    public_groups=(),
    contains_personal_data: bool = False,
    reply_text: str | None = None,
) -> ReplyAudience:
    """Decide whether a result can reply in place or must hand off to private chat."""
    if ctx.is_private:
        return "private"
    if contains_personal_data:
        return "handoff_private"
    if not ctx.source_group_id or not group_allows_public_reply(ctx.source_group_id, public_groups):
        return "handoff_private"
    if reply_text is not None and contains_hard_pii(reply_text):
        return "handoff_private"
    return "group"
