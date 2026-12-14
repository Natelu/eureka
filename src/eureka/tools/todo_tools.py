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
from eureka.tools.gateway import TODO_LIST_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal
from eureka.workplace.query import parse_people_names


TODO_LIST_FUNCTION = "list_my_todos"
TODO_PROPOSE_FUNCTION = "propose_my_todo"
TODO_PROPOSE_TOOL = "workplace.todo.propose_task"
TODO_MANAGE_FUNCTION = "manage_my_todos"
TODO_MANAGE_TOOL = "workplace.todo.manage_tasks"
TODO_STATUS_FILTER = {"undone": False, "done": True, "all": None}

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


_TODO_STATUS_CHANGE = re.compile(
    r"^(?:请|麻烦)?(?:帮我|给我)?(?:把|将)?"
    r"(?:.{0,120}待办.{0,120}(?:标记为?|设为|改为|置为|更新为)(?:已?完成|未完成)"
    r"|(?:完成|重新打开|取消完成|勾选|取消勾选)(?:这条|那条|这个|那个|一条|一个)?待办)"
)


def is_todo_status_change_request(question: str) -> bool:
    """Identify explicit status mutations without treating completed-todo queries as writes."""
    return _TODO_STATUS_CHANGE.match(question.strip()) is not None


def _parse_todo_list_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or set(arguments.keys()) != {"status"}:
        raise ValueError("unexpected todo list arguments")
    status = arguments["status"]
    if not isinstance(status, str) or status not in TODO_STATUS_FILTER:
        raise ValueError("invalid todo list status")
    return ToolProposal(TODO_LIST_TOOL, todo_is_done=TODO_STATUS_FILTER[status])


TODO_LIST = ModelTool(
    TODO_LIST_FUNCTION,
    TODO_LIST_TOOL,
    "Read-only query: list the requester's own DingTalk todo tasks in the current organization. "
    "Use status='undone' by default when the user asks what todos they have; "
    "use 'done' for completed todos, or 'all' if they explicitly ask for both done and undone. "
    "Use ONLY to view/check todos; NEVER call this before completing, updating, or deleting a todo "
    "(call manage_my_todos directly instead).",
    {
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "enum": ["undone", "done", "all"],
                "description": "Completion filter: 'undone', 'done', or 'all'.",
            },
        },
        "required": ["status"],
        "additionalProperties": False,
    },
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
    if not isinstance(arguments, dict):
        raise ValueError("unexpected todo proposal arguments")
    if "items" in arguments and arguments["items"] is not None:
        if set(arguments.keys()) != {"items"}:
            raise ValueError("todo batch items cannot be combined with top-level item fields")
        items = arguments["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH_ITEMS:
            raise ValueError("todo batch create requires 1 to 10 items")
        parsed = tuple(_parse_single_todo_item(item) for item in items)
        if len(parsed) == 1:
            return ToolProposal(TODO_PROPOSE_TOOL, todo_subject=parsed[0])
        return ToolProposal(TODO_PROPOSE_TOOL, todo_batch_create=parsed)
    return ToolProposal(TODO_PROPOSE_TOOL, todo_subject=_parse_single_todo_item(arguments))


_TODO_ITEM_PROPERTIES = {
    "subject": {"type": "string", "description": "Concise single-line personal todo title (1-120 chars)"},
    "description": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly provides extra notes/details beyond the title; otherwise OMIT."},
    "due_time": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly mentions a deadline/due date or time: ISO 8601 datetime with +08:00 offset, e.g. 2026-12-03T17:00:00+08:00 (use 23:59:00+08:00 only when a date is given without a specific clock time). Otherwise OMIT."},
    "priority": {"type": "integer", "enum": sorted(ALLOWED_PRIORITIES), "description": "OPTIONAL. Fill ONLY if user explicitly mentions priority/urgency: 10 (low/较低), 20 (normal/普通), 30 (high/urgent/较高/紧急), 40 (very urgent/非常紧急). Otherwise OMIT."},
}

_TODO_ITEM_SCHEMA = {
    "type": "object",
    "properties": _TODO_ITEM_PROPERTIES,
    "required": ["subject"],
    "additionalProperties": False,
}

TODO_PROPOSE = ModelTool(
    TODO_PROPOSE_FUNCTION,
    TODO_PROPOSE_TOOL,
    "Prepare a confirmation draft to create a personal todo assigned ONLY to the requester "
    "(no other executors or participants). Call ONLY when the user gives a clear task title "
    "and does not ask to assign or involve other people. "
    "STRICT NO-GUESSING RULE: OMIT optional fields (description, due_time, priority) unless the user "
    "EXPLICITLY mentions them. Never copy or paraphrase subject into description, never invent a due_time, "
    "and never set priority unless the user explicitly states a priority/urgency level.",
    _TODO_ITEM_SCHEMA,
    strict=False,
    parse_arguments=_parse_todo_proposal,
)

TODO_PROPOSE_WITH_BATCH = ModelTool(
    TODO_PROPOSE_FUNCTION,
    TODO_PROPOSE_TOOL,
    "Prepare a confirmation card to create ONE personal todo or a native multi-select card to batch-create "
    f"2 to {MAX_BATCH_ITEMS} personal todos assigned ONLY to the requester (no other executors or participants). "
    "For ONE todo: provide `subject` (plus optional `description`, `due_time`, `priority`) and OMIT `items`. "
    "For MULTIPLE todos in one message (e.g. '帮我建两个待办：周五提交周报、下周一准备压测'): provide ONLY `items` "
    "and OMIT top-level `subject`. Call ONLY when clear task title(s) are given and no other people are assigned. "
    "STRICT NO-GUESSING RULE: OMIT optional fields (description, due_time, priority) unless explicitly mentioned.",
    {
        "type": "object",
        "properties": {
            **_TODO_ITEM_PROPERTIES,
            "items": {
                "type": "array",
                "minItems": 2,
                "maxItems": MAX_BATCH_ITEMS,
                "items": _TODO_ITEM_SCHEMA,
                "description": (
                    f"OPTIONAL. Use ONLY when creating 2 to {MAX_BATCH_ITEMS} personal todos in one request; "
                    "do not combine with top-level subject/description/due_time/priority."
                ),
            },
        },
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_todo_proposal,
)


def todo_assignment_tool(*, group_bound: bool = False, form_card_enabled: bool = False) -> ModelTool:
    """Extend single-todo creation with an explicitly selected assignment scope."""
    base = TODO_PROPOSE_WITH_BATCH if form_card_enabled and not group_bound else TODO_PROPOSE
    scopes = ["self", "named", "current_group"] if group_bound else ["self", "named"]
    fields = {
        **base.parameters["properties"],
        "executor_scope": {"type": "string", "enum": scopes},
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
        if "items" in arguments:
            return _parse_todo_proposal(arguments)
        scope = arguments.get("executor_scope")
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

    description = (
        "Draft one todo with a clear title and the intended executors. Set executor_scope='named' for named "
        "colleagues, and include_self=true only when the requester should also do the task. Use self for a "
        "requester-only todo. Always provide executor_scope for a single todo. Keep the title and optional "
        "notes, deadline and priority faithful to the request. "
        "If recipients are unclear or unsupported, call no tool. Never replace missing executors with the requester. "
    )
    if group_bound:
        description += "For everyone in the source group, select current_group."
    if base is TODO_PROPOSE_WITH_BATCH:
        description += "Use only items for multiple requester-only todos. Assignment fields are for one todo."
    parameters = {**base.parameters, "properties": fields}
    if base is TODO_PROPOSE:
        parameters["required"] = ["subject", "executor_scope"]
    return replace(base, description=description, parse_arguments=parse, parameters=parameters)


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
