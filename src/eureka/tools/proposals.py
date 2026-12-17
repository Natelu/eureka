"""Model-facing tool definitions and validated proposals."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True)
class ToolProposal:
    tool_id: str
    start_date: date | None = None
    end_date: date | None = None
    calendar_request: str | None = None
    calendar_attendee_names: tuple[str, ...] = ()
    calendar_batch_create: tuple[str, ...] | None = None
    calendar_modify: dict | None = None
    todo_subject: str | None = None
    todo_is_done: bool | None = None
    contact_query: str | None = None
    contact_job_number: str | None = field(default=None, repr=False)
    group_query: str | None = None
    message_keyword: str | None = None
    message_sender: str | None = None
    document_keyword: str | None = None
    document_node: str | None = None
    conflicting_excerpts: tuple[str, str] | None = None
    message_labels: tuple[tuple[int, str], ...] = ()
    todo_due: str | None = None
    todo_priority: str | None = None
    position: int | None = None


@dataclass(frozen=True)
class ModelTool:
    name: str
    tool_id: str
    description: str
    parameters: dict
    parse_arguments: Callable[[object], ToolProposal] | None = None
    strict: bool = True

    def function_schema(self) -> dict:
        function = {
            "name": self.name,
            "description": self.description,
            "parameters": deepcopy(self.parameters),
        }
        if self.strict:
            function["strict"] = True
        return {"type": "function", "function": function}
