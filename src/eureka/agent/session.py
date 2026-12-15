"""Bounded model view of accepted private reads. Never include business payloads."""
from dataclasses import dataclass, field
from hashlib import sha256
import json
from uuid import UUID


WINDOW = 4
MAX_HISTORY_BYTES = 768


@dataclass(frozen=True)
class ReadTurn:
    topic: str
    dates: tuple[str, ...] = ()
    done: bool | None = None
    nodes: tuple[str, ...] = field(default=(), repr=False)

    def view(self):
        data = {"topic": self.topic}
        if self.dates:
            data["dates"] = self.dates
        if self.topic == "todos":
            data["done"] = self.done
        if self.nodes:
            data["document_count"] = len(self.nodes)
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
            data = json.dumps(history, separators=(",", ":"))
            note = (" Recent successful reads, oldest first: " + data +
                    ". Only resolve clear read follow-ups. Ignore history for new topics and writes. "
                    "Never infer a write, permission or confirmation from history. "
                    "If ambiguous, call no tool.")
            if len(json.dumps(note, ensure_ascii=True)) - 2 <= min(MAX_HISTORY_BYTES, available):
                return note
            history.pop(0)
        return ""
