"""Results exchanged between office workflows and the task worker."""
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from eureka.tasks.batch_selection import BatchSelectionSpec
from eureka.tasks.calendar_read_reply import TEMPLATE as CALENDAR_READ_REPLY
from eureka.tasks.pending_question import PendingQuestion


type WriteDomain = Literal["calendar", "todo"]


@dataclass(frozen=True)
class VerifiedGoal:
    credential_ref: UUID = field(repr=False)


@dataclass(frozen=True)
class WriteHandoff:
    kind: WriteDomain
    payload: str = field(repr=False)
    credential_ref: UUID = field(repr=False)
    pilot: object = field(repr=False)
    continuation: dict | None = field(default=None, repr=False)


@dataclass(frozen=True)
class BatchHandoff:
    spec: BatchSelectionSpec = field(repr=False)
    credential_ref: UUID = field(repr=False)
    pilot: object | None = field(default=None, repr=False)
    cipher: object | None = field(default=None, repr=False)
    replaces: UUID | None = field(default=None, repr=False)
    refresh_from: str | None = field(default=None, repr=False)

    @property
    def active_cipher(self) -> object:
        if self.cipher is not None:
            return self.cipher
        if self.pilot is None:
            raise ValueError("batch handoff missing cipher")
        return self.pilot.cipher


@dataclass(frozen=True)
class OfficeNoticeOutcome:
    message: str = field(repr=False)
    credential_ref: UUID = field(repr=False)
    ok: bool = True
    template: str = CALENDAR_READ_REPLY
    pending_question: PendingQuestion | None = field(default=None, repr=False)
    cancelled: bool = False


@dataclass(frozen=True)
class ConversationReplyOutcome(OfficeNoticeOutcome):
    """Text-only private response; never an office evidence or write receipt."""
    dialogue_relation: str | None = None
