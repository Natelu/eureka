"""Unified server-built request context shared by private and group chat adapters."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from eureka.agent.conversation import ConversationContext
from eureka.identity.authorization import Principal

ConversationKind = Literal["private", "group"]


@dataclass(frozen=True)
class RequestContext:
    """Trusted identity and conversation scope derived strictly from persisted events."""

    principal: Principal
    conversation_id: str
    conversation_kind: ConversationKind
    question: str = field(repr=False)
    source_group_id: str | None = None
    quoted_message: str | None = field(default=None, repr=False)
    quoted_message_id: str | None = None
    bot_user_ref: str | None = None
    received_at: datetime | None = None
    trigger_message_id: str | None = None
    trigger_open_message_id: str | None = None
    conversation: ConversationContext | None = field(default=None, repr=False, compare=False)
    sender_display_name: str | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self.conversation_kind not in ("private", "group"):
            raise ValueError("invalid conversation kind")
        if not isinstance(self.conversation_id, str) or not self.conversation_id.strip():
            raise ValueError("conversation_id is required")
        if self.conversation_kind == "group" and self.source_group_id != self.conversation_id:
            raise PermissionError("group context source_group_id must match conversation_id")

    @property
    def tenant_id(self) -> str:
        return self.principal.tenant

    @property
    def installation_id(self) -> str:
        return self.principal.installation

    @property
    def user_id(self) -> str:
        return self.principal.actor

    @property
    def is_private(self) -> bool:
        return self.conversation_kind == "private"

    @property
    def is_group(self) -> bool:
        return self.conversation_kind == "group"

    @property
    def has_bound_group(self) -> bool:
        return bool(self.source_group_id)

    @property
    def bot_dm_conversation_id(self) -> str | None:
        return self.conversation_id if self.is_private else None

    @classmethod
    def from_private(
        cls,
        lease,
        principal: Principal,
        question: str,
        *,
        received_at: datetime | None = None,
        quoted_write=None,
        sender_display_name: str | None = None,
    ) -> "RequestContext":
        if lease.kind != "private" or lease.actor != principal.actor:
            raise PermissionError("private request context requires the original private requester")
        return cls(
            principal=principal,
            conversation_id=lease.conversation,
            conversation_kind="private",
            question=question,
            source_group_id=quoted_write.source_group if quoted_write is not None else None,
            quoted_message=quoted_write.text if quoted_write is not None else None,
            bot_user_ref=lease.bot_user_ref,
            received_at=received_at,
            sender_display_name=sender_display_name,
        )

    @classmethod
    def from_group(
        cls,
        lease,
        principal: Principal,
        group_request,
        *,
        received_at: datetime | None = None,
    ) -> "RequestContext":
        if lease.actor != principal.actor or lease.kind not in ("private", "group"):
            raise PermissionError("group request context requires the original requester")
        if lease.kind == "group" and group_request.group != lease.conversation:
            raise PermissionError("group request does not match its original conversation")
        return cls(
            principal=principal,
            conversation_id=lease.conversation,
            conversation_kind=lease.kind,
            question=group_request.question,
            source_group_id=group_request.group or None,
            quoted_message=group_request.quote or None,
            quoted_message_id=group_request.message_id or None,
            bot_user_ref=lease.bot_user_ref or group_request.bot_user_ref,
            received_at=received_at,
            trigger_message_id=group_request.trigger_message_id or None,
            trigger_open_message_id=group_request.trigger_open_message_id or None,
        )
