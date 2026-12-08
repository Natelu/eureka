"""Append-only per-task trajectory: the model-visible history plus sanitized audit metadata.

"Model visible == recorded": every message sent to the model is appended here first.
The trajectory lives only in worker memory for one task. `audit()` exposes counts,
tool names, statuses and the stop reason only — never office content or credentials —
so it is safe for structured logs.
"""
from dataclasses import dataclass, field

COMPACTED_NOTE = "[较早的工具结果已压缩以节省上下文；如需细节请重新调用工具]"


@dataclass(frozen=True)
class TrajectoryEvent:
    step: int
    kind: str  # model_turn | tool_result | policy_block | handoff | final_answer | stop
    tool: str = ""
    status: str = ""
    chars: int = 0


@dataclass
class Trajectory:
    messages: list[dict] = field(default_factory=list, repr=False)
    events: list[TrajectoryEvent] = field(default_factory=list)
    stop_reason: str = ""

    def start(self, system_prompt: str, question: str) -> None:
        if self.messages:
            raise ValueError("trajectory already started")
        self.messages.append({"role": "system", "content": system_prompt})
        self.messages.append({"role": "user", "content": question})

    def add_assistant(self, step: int, message: dict, *, tool_count: int) -> None:
        self.messages.append(message)
        self.events.append(TrajectoryEvent(step, "model_turn", status=f"tool_calls={tool_count}"))

    def add_tool_result(self, step: int, call_id: str, tool: str, status: str, content: str) -> None:
        self.messages.append({"role": "tool", "tool_call_id": call_id, "content": content})
        self.events.append(TrajectoryEvent(step, "tool_result", tool, status, len(content)))

    def add_user_note(self, content: str) -> None:
        self.messages.append({"role": "user", "content": content})

    def record(self, step: int, kind: str, *, tool: str = "", status: str = "", chars: int = 0) -> None:
        self.events.append(TrajectoryEvent(step, kind, tool, status, chars))

    def tool_chars(self) -> int:
        return sum(len(m.get("content") or "") for m in self.messages if m.get("role") == "tool")

    def compact(self, budget_chars: int, *, keep_recent: int = 2) -> int:
        """Shrink the oldest tool observations until the total fits the budget.

        Assistant/tool pairing (`tool_call_id`) and every `reasoning_content` stay intact,
        which keeps the history valid for DeepSeek thinking-mode tool calls.
        """
        tool_indexes = [i for i, m in enumerate(self.messages) if m.get("role") == "tool"]
        candidates = tool_indexes[:-keep_recent] if keep_recent else tool_indexes
        compacted = 0
        for index in candidates:
            if self.tool_chars() <= budget_chars:
                break
            content = self.messages[index].get("content") or ""
            if content == COMPACTED_NOTE:
                continue
            self.messages[index] = {**self.messages[index], "content": COMPACTED_NOTE}
            compacted += 1
        return compacted

    def tool_sequence(self) -> tuple[str, ...]:
        return tuple(e.tool for e in self.events if e.kind == "tool_result")

    def audit(self) -> dict:
        return {
            "steps": max((e.step for e in self.events), default=0),
            "tools": list(self.tool_sequence()),
            "tool_statuses": [e.status for e in self.events if e.kind == "tool_result"],
            "observation_chars": sum(e.chars for e in self.events if e.kind == "tool_result"),
            "policy_blocks": sum(1 for e in self.events if e.kind == "policy_block"),
            "stop_reason": self.stop_reason,
        }
