"""Model-facing tools for reading and proposing changes to the employee's todos.

To keep the top-level tool surface compact and cohesive, todo writes are aggregated into:
- ``propose_my_todo``: create 1 personal todo (or 2..10 via ``items`` when form cards are enabled)
- ``manage_my_todos``: complete, reopen, update, or delete one or multiple existing todos
"""
from dataclasses import replace
from datetime import date
import re


from eureka.integrations.dingtalk.todo import (
    ALLOWED_MUTATION_ACTIONS, ALLOWED_PRIORITIES, ALLOWED_REQUEST_KEYS, MAX_TODO_EXECUTORS,
    _validate_due_time, parse_todo_request, serialize_todo_request,
)
from eureka.tasks.batch_selection import MAX_BATCH_ITEMS
from eureka.tasks.todo_read_reply import MAX_TODO_DISPLAY
from eureka.tools.gateway import TODO_LIST_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal
from eureka.workplace.query import parse_people_names


TODO_LIST_FUNCTION = "list_my_todos"
TODO_PROPOSE_FUNCTION = "propose_my_todo"
TODO_PROPOSE_TOOL = "workplace.todo.propose_task"
TODO_MANAGE_FUNCTION = "manage_my_todos"
TODO_MANAGE_TOOL = "workplace.todo.manage_tasks"
TODO_STATUS_FILTER = {"undone": False, "done": True, "all": None}
TODO_DUE_FILTERS = ("any", "today", "tomorrow", "week", "overdue", "unknown")
TODO_PRIORITY_FILTERS = ("any", "high")
_SMALL_NUMBERS = {digit: index for index, digit in enumerate("零一二三四五六七八九")}
_SMALL_NUMBERS.update({"〇": 0, "两": 2, "十": 10})
_SMALL_NUMBERS.update({f"十{digit}": 10 + number for digit, number in _SMALL_NUMBERS.items() if 1 <= number <= 9})
_TODO_DISPLAY_COUNT = re.compile(
    r"(?:最多(?:只)?(?:列出?|显示|展示)?|只(?:列出?|显示|展示)|(?:列出?|显示|展示)?前)\s*"
    r"([0-9０-９]{1,4}|十[一二三四五六七八九]?|[零〇一二两三四五六七八九])\s*[条项](\s*(?:待办)?标题)?"
)

_DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TITLE_QUOTES = "《》「」『』“”\"'‘’"
_ALLOWED_MANAGE_KEYS = frozenset({
    "action",
    "target_keyword",
    "target_status",
    "target_priority",
    "target_due_after",
    "target_due_before",
    "new_subject",
    "new_due_time",
    "new_priority",
})
_UPDATE_CHANGE_KEYS = frozenset({"new_subject", "new_due_time", "new_priority"})


def _strip_quotes(value: str) -> str:
    stripped = value.strip()
    unquoted = stripped.strip(_TITLE_QUOTES).strip()
    return unquoted or stripped


_ALLOWED_LIST_KEYS = frozenset({"status", "due", "priority", "due_after", "due_before",
                                "display_limit", "titles_only"})


def bind_todo_display(proposal, question):
    """Apply literal display constraints without restricting provider pagination."""
    if proposal.tool_id != TODO_LIST_TOOL or "待办" not in question:
        return proposal
    matches = list(_TODO_DISPLAY_COUNT.finditer(question))
    if len(matches) != 1:
        return proposal
    raw, titles = matches[0].groups()
    limit = int(raw) if raw.isdecimal() else _SMALL_NUMBERS[raw]
    return replace(proposal, todo_display_limit=min(limit, MAX_TODO_DISPLAY),
                   todo_titles_only=proposal.todo_titles_only or bool(titles))


def _parse_optional_iso_date(raw, label: str) -> date | None:
    if raw in (None, ""):
        return None
    return date.fromisoformat(_parse_iso_date(raw, label))


def _parse_todo_list_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or "status" not in arguments or not set(arguments.keys()) <= _ALLOWED_LIST_KEYS:
        raise ValueError("unexpected todo list arguments")
    status = arguments["status"]
    if not isinstance(status, str) or status not in TODO_STATUS_FILTER:
        raise ValueError("invalid todo list status")
    due = "any" if arguments.get("due") is None else arguments.get("due")
    priority = "any" if arguments.get("priority") is None else arguments.get("priority")
    if not isinstance(due, str) or due not in TODO_DUE_FILTERS:
        raise ValueError("invalid todo list filter")
    if not isinstance(priority, str) or priority not in TODO_PRIORITY_FILTERS:
        raise ValueError("invalid todo list filter")
    if due == "overdue" and status != "undone":
        raise ValueError("overdue requires unfinished todos")
    due_after = _parse_optional_iso_date(arguments.get("due_after"), "due_after")
    due_before = _parse_optional_iso_date(arguments.get("due_before"), "due_before")
    if due_after is not None and due_before is not None and due_after > due_before:
        raise ValueError("invalid todo due date range")
    display_limit = arguments.get("display_limit")
    titles_only = arguments.get("titles_only", False)
    if display_limit is not None and (type(display_limit) is not int or not 0 <= display_limit <= MAX_TODO_DISPLAY):
        raise ValueError("invalid todo display limit")
    if type(titles_only) is not bool:
        raise ValueError("invalid todo titles_only")
    return ToolProposal(
        TODO_LIST_TOOL,
        todo_is_done=TODO_STATUS_FILTER[status],
        todo_due_after=due_after,
        todo_due_before=due_before,
        todo_due=due,
        todo_priority=priority,
        todo_display_limit=display_limit,
        todo_titles_only=titles_only,
    )


TODO_LIST = ModelTool(
    TODO_LIST_FUNCTION,
    TODO_LIST_TOOL,
    "List requester's todos (status='undone' default, 'done', or 'all'). "
    "Use due (any/today/tomorrow/week/overdue/unknown) and priority (any/high) for relative deadline or urgent filters, "
    "or inclusive Beijing YYYY-MM-DD due_after/due_before for explicit dates. "
    "overdue requires status='undone'. Set display_limit for a requested number of rows (clamp to 15), "
    "or 0 for count only. Set titles_only when the user asks for titles without details. "
    "Read-only; call manage_my_todos directly for changes.",
    {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["undone", "done", "all"]},
            "due": {"type": "string", "enum": list(TODO_DUE_FILTERS)},
            "priority": {"type": "string", "enum": list(TODO_PRIORITY_FILTERS)},
            "due_after": {"type": ["string", "null"], "description": "Inclusive Beijing due date start (YYYY-MM-DD), or null."},
            "due_before": {"type": ["string", "null"], "description": "Inclusive Beijing due date end (YYYY-MM-DD), or null."},
            "display_limit": {"type": "integer", "minimum": 0, "maximum": MAX_TODO_DISPLAY},
            "titles_only": {"type": "boolean"},
        },
        "required": ["status"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_todo_list_args,
)


def _parse_single_todo_item(arguments) -> str:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(ALLOWED_REQUEST_KEYS):
        raise ValueError("unexpected todo proposal arguments")
    subject = arguments.get("subject")
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("invalid todo subject")
    payload: dict = {"subject": subject.strip()}
    if arguments.get("description") not in (None, ""):
        desc = arguments["description"]
        if not isinstance(desc, str) or not desc.strip():
            raise ValueError("invalid todo description")
        payload["description"] = desc.strip()
    if arguments.get("due_time") not in (None, ""):
        due = arguments["due_time"]
        if isinstance(due, str):
            due = due.strip()
        payload["due_time"] = due
    if arguments.get("priority") is not None:
        prio = arguments["priority"]
        if type(prio) is not int or prio not in ALLOWED_PRIORITIES:
            raise ValueError("invalid todo priority")
        payload["priority"] = prio
    normalized = parse_todo_request(serialize_todo_request(payload))
    return serialize_todo_request(normalized)


def _parse_todo_proposal(arguments) -> ToolProposal:
    return ToolProposal(TODO_PROPOSE_TOOL, todo_subject=_parse_single_todo_item(arguments))


def _parse_todo_batch(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or set(arguments) != {"items"}:
        raise ValueError("expected only todo batch items")
    items = arguments["items"]
    if not isinstance(items, list) or not 2 <= len(items) <= MAX_BATCH_ITEMS:
        raise ValueError("invalid todo batch size")
    return ToolProposal(TODO_PROPOSE_TOOL, todo_batch_create=tuple(_parse_single_todo_item(i) for i in items))


_TODO_ITEM_PROPERTIES = {
    "subject": {"type": "string", "description": "Concise single-line personal todo title (1-120 chars)"},
    "description": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly provides extra notes/details beyond the title; otherwise OMIT."},
    "due_time": {
        "type": ["string", "null"],
        "description": (
            "ISO 8601 datetime with +08:00 offset (e.g. 2026-12-18T17:00:00+08:00; use 23:59:00+08:00 "
            "if only a date is given) whenever the user mentions any deadline, due date, or time "
            "(resolve relative dates like 明天下午5点/周五前 against current Beijing time); otherwise null."
        ),
    },
    "priority": {"type": "integer", "enum": sorted(ALLOWED_PRIORITIES), "description": "OPTIONAL. Fill ONLY if user explicitly mentions priority/urgency: 10 (low/较低), 20 (normal/普通), 30 (high/urgent/较高/紧急), 40 (very urgent/非常紧急). Otherwise OMIT."},
}

_TODO_ITEM_SCHEMA = {
    "type": "object",
    "properties": _TODO_ITEM_PROPERTIES,
    "required": ["subject", "due_time"],
    "additionalProperties": False,
}

TODO_PROPOSE = ModelTool(
    TODO_PROPOSE_FUNCTION,
    TODO_PROPOSE_TOOL,
    "Prepare a confirmation draft to create a personal todo assigned ONLY to the requester "
    "(no other executors or participants). Call ONLY when the user gives a clear task title "
    "and does not ask to assign or involve other people. "
    "ALWAYS fill `due_time` when the user states any deadline/date/time (resolve relative dates against "
    "current Beijing time), or set `due_time` to null when no deadline is mentioned. "
    "OMIT `description` and `priority` unless explicitly stated; never copy subject into description or invent unmentioned values.",
    _TODO_ITEM_SCHEMA,
    strict=False,
    parse_arguments=_parse_todo_proposal,
)

TODO_BATCH = ModelTool(
    "propose_my_todo_batch", TODO_PROPOSE_TOOL,
    "Draft multiple requester-only todos for a multi-select confirmation. Never assign other people.",
    {"type": "object", "required": ["items"], "additionalProperties": False, "properties": {
        "items": {"type": "array", "minItems": 2, "maxItems": MAX_BATCH_ITEMS, "items": _TODO_ITEM_SCHEMA},
    }},
    parse_arguments=_parse_todo_batch, strict=False,
)


def todo_assignment_tool(*, group_bound: bool = False) -> ModelTool:
    """Only source-bound group flows can choose the original group's audience."""
    base = TODO_PROPOSE
    scopes = ["self", "named", "current_group"]
    fields = {
        **base.parameters["properties"],
        "executor_names": {
            "type": "array", "minItems": 1, "maxItems": MAX_TODO_EXECUTORS,
            "items": {"type": "string"}, "description": "Required only for named scope. Use colleague names.",
        },
        "include_self": {
            "type": "boolean", "description": "Only for named scope, when the requester is also an executor.",
        },
    }

    def parse(arguments) -> ToolProposal:
        if not isinstance(arguments, dict) or not arguments.keys() <= fields.keys():
            raise ValueError("unexpected todo assignment arguments")
        scope = arguments.get("executor_scope") if group_bound else "named"
        if scope not in scopes:
            raise ValueError("invalid todo executor scope")
        names = parse_people_names(arguments.get("executor_names"), max_people=MAX_TODO_EXECUTORS)
        include_self = arguments.get("include_self", False)
        if (type(include_self) is not bool or (scope == "named") != bool(names)
                or scope != "named" and {"executor_names", "include_self"} & arguments.keys()):
            raise ValueError("todo executor scope conflicts with the listed names")
        item = {key: value for key, value in arguments.items() if key in ALLOWED_REQUEST_KEYS}
        return replace(_parse_todo_proposal(item), todo_executor_names=names, todo_include_self=include_self,
                       todo_assign_source_group=scope == "current_group")

    if not group_bound:
        return replace(
            base, name="propose_assigned_todo", parse_arguments=parse,
            description="Draft one todo assigned to named colleagues. Provide executor_names. "
                        "Use include_self only when the requester also participates. Never substitute self.",
            parameters={**base.parameters, "properties": fields, "required": ["subject", "due_time", "executor_names"]},
        )
    fields["executor_scope"] = {
        "type": "string", "enum": scopes,
        "description": "Required. Use current_group only for everyone in the source group.",
    }
    description = ("Draft one todo. Use self for requester, named with executor_names for colleagues, "
                   "current_group only for everyone in the source group. Never guess recipients.")
    parameters = {**base.parameters, "properties": fields, "required": ["subject", "due_time", "executor_scope"]}
    return replace(base, description=description, parse_arguments=parse, parameters=parameters)


TODO_ASSIGNED = todo_assignment_tool()


def todo_creation_tools(contact_search_enabled, form_card_enabled):
    tools = [TODO_PROPOSE]
    if contact_search_enabled:
        tools.append(TODO_ASSIGNED)
    if form_card_enabled:
        tools.append(TODO_BATCH)
    return tools


def _parse_iso_date(raw, label: str) -> str:
    if not isinstance(raw, str) or not _DATE_TEXT.fullmatch(raw.strip()):
        raise ValueError(f"invalid {label}")
    parsed = date.fromisoformat(raw.strip())
    if not 2000 <= parsed.year <= 2100:
        raise ValueError(f"{label} out of bounds")
    return parsed.isoformat()


def _parse_todo_manage(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or not set(arguments.keys()).issubset(_ALLOWED_MANAGE_KEYS):
        raise ValueError("unexpected todo manage arguments")
    action = arguments.get("action")
    if not isinstance(action, str) or action not in ALLOWED_MUTATION_ACTIONS:
        raise ValueError("invalid todo manage action")

    spec: dict = {"action": action}
    if arguments.get("target_keyword") not in (None, ""):
        raw_kw = arguments["target_keyword"]
        if not isinstance(raw_kw, str):
            raise ValueError("invalid target_keyword")
        cleaned = _strip_quotes(raw_kw)
        if not cleaned or len(cleaned) > 120 or not cleaned.isprintable():
            raise ValueError("invalid target_keyword")
        spec["target_keyword"] = cleaned

    if arguments.get("target_status") not in (None, ""):
        st = arguments["target_status"]
        if not isinstance(st, str) or st not in TODO_STATUS_FILTER:
            raise ValueError("invalid target_status")
        spec["target_status"] = st

    if arguments.get("target_priority") is not None:
        prio = arguments["target_priority"]
        if type(prio) is not int or prio not in ALLOWED_PRIORITIES:
            raise ValueError("invalid target_priority")
        spec["target_priority"] = prio

    if arguments.get("target_due_after") not in (None, ""):
        spec["target_due_after"] = _parse_iso_date(arguments["target_due_after"], "target_due_after")
    if arguments.get("target_due_before") not in (None, ""):
        spec["target_due_before"] = _parse_iso_date(arguments["target_due_before"], "target_due_before")
    if "target_due_after" in spec and "target_due_before" in spec:
        if spec["target_due_after"] > spec["target_due_before"]:
            raise ValueError("target_due_after must not be after target_due_before")

    has_change_field = any(arguments.get(k) not in (None, "") for k in _UPDATE_CHANGE_KEYS)
    if action != "update":
        if has_change_field:
            raise ValueError("new_* update fields are only allowed when action='update'")
        return ToolProposal(TODO_MANAGE_TOOL, todo_manage=spec)

    changes = 0
    if arguments.get("new_subject") not in (None, ""):
        raw_subj = arguments["new_subject"]
        if not isinstance(raw_subj, str):
            raise ValueError("invalid new_subject")
        cleaned_subj = _strip_quotes(raw_subj)
        if not cleaned_subj or len(cleaned_subj) > 120 or not cleaned_subj.isprintable():
            raise ValueError("invalid new_subject")
        spec["new_subject"] = cleaned_subj
        changes += 1
    if arguments.get("new_due_time") not in (None, ""):
        raw_due = arguments["new_due_time"]
        spec["new_due_time"] = _validate_due_time(raw_due.strip() if isinstance(raw_due, str) else raw_due)
        changes += 1
    if arguments.get("new_priority") is not None:
        prio = arguments["new_priority"]
        if type(prio) is not int or prio not in ALLOWED_PRIORITIES:
            raise ValueError("invalid new_priority")
        spec["new_priority"] = prio
        changes += 1
    if changes == 0:
        raise ValueError("todo update requires at least one of new_subject, new_due_time, or new_priority")
    return ToolProposal(TODO_MANAGE_TOOL, todo_manage=spec)


TODO_MANAGE = ModelTool(
    TODO_MANAGE_FUNCTION,
    TODO_MANAGE_TOOL,
    "DIRECTLY prepare a confirmation card or multi-select batch card to complete, reopen, update, or delete "
    "one or multiple existing personal todos of the requester. NEVER call list_my_todos first — the server "
    "automatically searches visible todos, enforces safety checks, and shows a confirmation or selectable card. "
    "Use action='complete' to mark todo(s) done (e.g. '把提交周报标记完成', '批量勾掉几个待办'); "
    "action='reopen' to mark completed todo(s) undone again ('把周报待办重新标为未完成'); "
    "action='update' to change title, due_time, or priority ('把周报待办截止时间改到明天下午5点', '把压测待办优先级改成紧急'); "
    "action='delete' to delete todo(s) ('删除测试待办', '批量删掉几个测试待办'). "
    "Omit target_keyword when the user refers generically to todos ('把未完成待办选几个完成' / '把今天到期的待办延期到明天'). "
    "For action='update', provide ONLY the field(s) explicitly requested to change.",
    {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["complete", "reopen", "update", "delete"],
                "description": "Operation to perform on matched existing todo(s).",
            },
            "target_keyword": {
                "type": "string",
                "description": "OPTIONAL. Concise title keyword to match target todo(s); OMIT for generic requests like '几个待办'/'所有未完成待办'.",
            },
            "target_status": {
                "type": "string",
                "enum": ["undone", "done", "all"],
                "description": "OPTIONAL. Status filter for matching targets (server defaults to 'undone' for complete/update/delete and 'done' for reopen).",
            },
            "target_priority": {
                "type": "integer",
                "enum": sorted(ALLOWED_PRIORITIES),
                "description": "OPTIONAL. Filter target todo(s) by current priority: 10 (低), 20 (普通), 30 (紧急), 40 (非常紧急).",
            },
            "target_due_after": {
                "type": "string",
                "description": "OPTIONAL. Inclusive Beijing lower bound YYYY-MM-DD on target todo due date.",
            },
            "target_due_before": {
                "type": "string",
                "description": "OPTIONAL. Inclusive Beijing upper bound YYYY-MM-DD on target todo due date.",
            },
            "new_subject": {
                "type": "string",
                "description": "OPTIONAL (ONLY for action='update'). New todo title (1-120 chars) if explicitly requested.",
            },
            "new_due_time": {
                "type": "string",
                "description": "OPTIONAL (ONLY for action='update'). New deadline ISO 8601 datetime with +08:00 offset, e.g. 2026-12-10T17:00:00+08:00.",
            },
            "new_priority": {
                "type": "integer",
                "enum": sorted(ALLOWED_PRIORITIES),
                "description": "OPTIONAL (ONLY for action='update'). New priority: 10 (低), 20 (普通), 30 (紧急), 40 (非常紧急).",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_todo_manage,
)
