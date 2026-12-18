"""Results exchanged between office workflows and the task worker."""
from dataclasses import dataclass, field
from uuid import UUID

from eureka.tasks.batch_selection import BatchSelectionSpec
from eureka.tasks.calendar_read_reply import TEMPLATE as CALENDAR_READ_REPLY
from eureka.tasks.meeting_clarification import PendingMeeting


@dataclass(frozen=True)
class WriteHandoff:
    kind: str
    payload: str = field(repr=False)
    credential_ref: UUID = field(repr=False)
    pilot: object = field(repr=False)


@dataclass(frozen=True)
class BatchHandoff:
    spec: BatchSelectionSpec = field(repr=False)
    credential_ref: UUID = field(repr=False)
    pilot: object = field(repr=False)
    replaces: UUID | None = None


@dataclass(frozen=True)
class OfficeNoticeOutcome:
    message: str = field(repr=False)
    credential_ref: UUID = field(repr=False)
    ok: bool = True
    template: str = CALENDAR_READ_REPLY
    pending_meeting: PendingMeeting | None = field(default=None, repr=False)
