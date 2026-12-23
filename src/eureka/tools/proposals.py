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
    video_meeting_position: int | None = None
    calendar_request: str | None = None
    calendar_attendee_names: tuple[str, ...] = ()
    calendar_attendee_group_name: str | None = None
    calendar_batch_create: tuple[str, ...] | None = None
    calendar_modify: dict | None = None
    todo_subject: str | None = None
    todo_executor_names: tuple[str, ...] = ()
    todo_include_self: bool = False
    todo_assign_source_group: bool = False
    todo_is_done: bool | None = None
    todo_due_after: date | None = None
    todo_due_before: date | None = None
    todo_due: str = "any"
    todo_priority: str = "any"
    todo_display_limit: int | None = None
    todo_titles_only: bool = False
    todo_batch_create: tuple[str, ...] | None = None
    todo_manage: dict | None = None
    contact_query: str | None = None
    contact_job_number: str | None = field(default=None, repr=False)
    group_query: str | None = None
    group_summarize: bool = False
    message_keyword: str | None = None
    message_sender: str | None = None
    unread_count: int | None = None
    unread_exclude_muted: bool = False
    doc_query: str | None = None
    doc_folder: str | None = None
    recent_doc_position: int | None = None
    doc_extensions: tuple[str, ...] = ()
    doc_recent_mode: str | None = None
    doc_content_keyword: str | None = None
    doc_summarize: bool = False
    doc_summary_focus: str | None = None
    calendar_invite_source_group: bool = False
    document_keyword: str | None = None
    document_node: str | None = None
    conflicting_excerpts: tuple[str, str] | None = None
    progress_scope: str | None = None
    previous_message: int | None = None
    previous_message_subject: str | None = None
    previous_message_due_time: int | None = None
    previous_calendar: bool = False
    user_questions: object | None = field(default=None, repr=False)
    message_labels: tuple[tuple[int, str], ...] = ()
    enabled_domains: tuple[str, ...] = ()
    discovered_tool: str | None = None
    remaining_outcomes: tuple[str, ...] | None = field(default=None, compare=False)
    objectives: tuple[str, ...] = ()
    goal_plan: tuple[dict, ...] = field(default=(), repr=False)
    context_ref: str | None = None
    presentation: str | None = field(default=None, compare=False)
    contact_detail_fields: tuple[str, ...] = ()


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
