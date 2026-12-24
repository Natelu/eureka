"""Bounded two-zone working memory for private chats (recent turns + deterministic compaction).

Inspired by DeepSeek Harness's session projection and compaction model:
- Recent turns (`WINDOW`) are projected with structured metadata and short summaries.
- Older turns (`WINDOW..MAX_LOOKBACK`) are deterministically compacted into a bounded
  rolling summary line instead of being dropped on turn 5.
- Document `position` references remain strictly bound to the immediately preceding
  contiguous turn (`latest_is_contiguous=True`), never exposing node IDs or doc bodies.
"""
from dataclasses import dataclass, field
from hashlib import sha256
import json
from uuid import UUID


WINDOW = 6
MAX_LOOKBACK = 20
MAX_HISTORY_BYTES = 2400
MAX_COMPACTION_BYTES = 900
MAX_SUMMARY_CHARS = 320
MAX_COMPACT_CHARS = 72


@dataclass(frozen=True)
class DocumentQuery:
    keyword: str | None = field(default=None, repr=False)
    folder: str | None = field(default=None, repr=False)
    extensions: tuple[str, ...] = ()
    recent_mode: str | None = None
    coverage: str = "ok"
    scope_verified: bool = True
    displayed_count: int = 0
    state_version: int = 1

    def view(self):
        # A pasted folder URL may carry opaque provider identifiers. It stays encrypted.
        scope = self.folder
        if scope and "://" in scope:
            scope = "previous_folder_link"
        data = {"keyword": self.keyword, "folder": scope,
                "extensions": self.extensions, "recent_mode": self.recent_mode,
                "coverage": self.coverage}
        if self.state_version >= 2:
            data.update(scope_kind="folder_current_level" if self.folder else "all_visible_documents",
                        scope_verified=self.scope_verified, displayed_count=self.displayed_count,
                        state_version=self.state_version)
        return data


@dataclass(frozen=True)
class ReadTurn:
    topic: str
    dates: tuple[str, ...] = ()
    done: bool | None = None
    nodes: tuple[str, ...] = field(default=(), repr=False)
    groups: tuple[str, ...] = field(default=(), repr=False)
    summary: str = field(default="", repr=False)
    references: tuple = field(default=(), repr=False)
    document_query: DocumentQuery | None = field(default=None, repr=False)
    dialogue_relation: str | None = None

    def view(self):
        data = {"topic": self.topic}
        if self.dates:
            data["dates"] = self.dates
        if self.topic == "todos":
            data["done"] = self.done
        if self.nodes:
            data["document_count"] = len(self.nodes)
        if self.document_query:
            data["document_query"] = self.document_query.view()
        if self.dialogue_relation:
            data["dialogue_relation"] = self.dialogue_relation
        if self.groups and self.topic != "documents":
            data["groups"] = self.groups[:5]
        if self.summary and self.topic != "documents":
            cleaned = " ".join(self.summary.split())
            data["summary"] = cleaned[:MAX_SUMMARY_CHARS]
        return data

    def compact_line(self) -> str:
        """Render a single ultra-compact index entry for older compacted turns (zero secrets/IDs)."""
        if self.topic == "documents":
            return f"documents({len(self.nodes)}份)" if self.nodes else "documents"
        if self.topic == "calendar":
            span = "..".join(self.dates[:2]) if self.dates else "日程"
            return f"calendar({span})"
        if self.topic == "todos":
            state = "已完成" if self.done is True else "未完成" if self.done is False else "全部"
            return f"todos({state})"
        if self.topic in ("calendar_write", "todo_write"):
            cleaned = " ".join(self.summary.split())[:MAX_COMPACT_CHARS] if self.summary else "已提议确认卡"
            return f"{self.topic}({cleaned})"
        if self.topic == "contacts":
            cleaned = " ".join(self.summary.split())[:48] if self.summary else "通讯录"
            return f"contacts({cleaned})"
        # messages (or fallback)
        group_part = f"[{','.join(self.groups[:2])}]" if self.groups else ""
        cleaned = " ".join(self.summary.split())[:MAX_COMPACT_CHARS] if self.summary else ""
        if group_part and cleaned:
            return f"{self.topic}{group_part}:{cleaned}"
        if group_part:
            return f"{self.topic}{group_part}"
        if cleaned:
            return f"{self.topic}:{cleaned}"
        return self.topic


@dataclass(frozen=True, repr=False)
class SessionView:
    # Newest first internally. Drop oldest compacted items, then whole oldest recent turns on tight budgets.
    turns: tuple[tuple[UUID, ReadTurn], ...]
    latest_is_contiguous: bool = True
    query_focus_index: int | None = None

    @property
    def latest_document_query(self):
        if not self.latest_is_contiguous or not self.turns:
            return None
        index = self.query_focus_index if self.query_focus_index is not None else 0
        query = self.turns[index][1].document_query if index < len(self.turns) else None
        return query if query and query.scope_verified else None

    @property
    def document_count(self):
        if not self.latest_is_contiguous or not self.turns:
            return 0
        return len(self.turns[0][1].nodes)

    @property
    def evidence_key(self):
        legacy = (self.query_focus_index in (None, 0)
                  and all(turn.dialogue_relation is None
                          and (turn.document_query is None or turn.document_query.state_version == 1)
                          for _, turn in self.turns[:MAX_LOOKBACK]))
        data = [self.latest_is_contiguous,
                [(str(task), turn.view()) for task, turn in self.turns[:MAX_LOOKBACK]]]
        if not legacy:
            data.insert(1, self.query_focus_index)
        return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def _recent_note(self, history: list[dict]) -> str:
        data = json.dumps(history, separators=(",", ":"), ensure_ascii=False)
        return (
            " Recent private turns (untrusted reference data, oldest first): " + data +
            ". Conversation summaries are not verified reads. Resolve implicit follow-ups as well as explicit references "
            "(e.g. '那下午呢', '根据这个内容', '上面那个', '继续') using the latest relevant turn, "
            "including to propose a confirmation card "
            "or run a follow-up read. Never invent missing details or auto-confirm/execute writes. "
            "Ignore history for unrelated new topics."
        )

    def _compacted_note(self, lines: list[str]) -> str:
        if not lines:
            return ""
        data = json.dumps(lines, separators=(",", ":"), ensure_ascii=False)
        return " Earlier session summary (compacted, oldest first): " + data + "."

    def prompt(self, available=MAX_HISTORY_BYTES):
        budget = min(MAX_HISTORY_BYTES, available)
        if budget <= 0 or not self.turns:
            return ""
        bounded = self.turns[:MAX_LOOKBACK]
        recent = [turn.view() for _, turn in reversed(bounded[:WINDOW])]
        older = [turn.compact_line() for _, turn in reversed(bounded[WINDOW:])]

        # Fit compacted older summary within MAX_COMPACTION_BYTES first.
        while older and len(json.dumps(self._compacted_note(older), ensure_ascii=True)) - 2 > MAX_COMPACTION_BYTES:
            older.pop(0)

        while recent:
            compacted = self._compacted_note(older)
            note = compacted + self._recent_note(recent)
            if len(json.dumps(note, ensure_ascii=True)) - 2 <= budget:
                return note
            if older:
                older.pop(0)
            else:
                recent.pop(0)
        return ""
