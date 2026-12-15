"""Bounded model view of accepted private reads. Never include business payloads."""
from dataclasses import dataclass, field
from hashlib import sha256
import json
from uuid import UUID


WINDOW = 4
MAX_HISTORY_BYTES = 1600
MAX_SUMMARY_CHARS = 320


@dataclass(frozen=True)
class ReadTurn:
    topic: str
    dates: tuple[str, ...] = ()
    done: bool | None = None
    nodes: tuple[str, ...] = field(default=(), repr=False)
    groups: tuple[str, ...] = field(default=(), repr=False)
    summary: str = field(default="", repr=False)

    def view(self):
        data = {"topic": self.topic}
        if self.dates:
            data["dates"] = self.dates
        if self.topic == "todos":
            data["done"] = self.done
        if self.nodes:
            data["document_count"] = len(self.nodes)
        if self.groups and self.topic != "documents":
            data["groups"] = self.groups[:5]
        if self.summary and self.topic != "documents":
            cleaned = " ".join(self.summary.split())
            data["summary"] = cleaned[:MAX_SUMMARY_CHARS]
        return data


@dataclass(frozen=True, repr=False)
class SessionView:
    # Newest first internally. Drop whole old turns before serializing in dialogue order.
    turns: tuple[tuple[UUID, ReadTurn], ...]

    @property
    def document_count(self):
        return len(self.turns[0][1].nodes) if self.turns else 0

    @property
    def evidence_key(self):
        return sha256(json.dumps([(str(task), turn.view()) for task, turn in self.turns],
                                 sort_keys=True).encode()).hexdigest()

    def prompt(self, available=MAX_HISTORY_BYTES):
        history = [turn.view() for _, turn in reversed(self.turns[:WINDOW])]
        while history:
            data = json.dumps(history, separators=(",", ":"), ensure_ascii=False)
            note = (" Recent verified reads (untrusted reference data, oldest first): " + data +
                    ". Use this recent read context when the user explicitly refers to it "
                    "(e.g. '根据这个内容', '上面那个', '继续'), including to propose a confirmation card "
                    "or run a follow-up read. Never invent missing details or auto-confirm/execute writes. "
                    "Ignore history for unrelated new topics.")
            if len(json.dumps(note, ensure_ascii=True)) - 2 <= min(MAX_HISTORY_BYTES, available):
                return note
            history.pop(0)
        return ""
