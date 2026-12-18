"""Model-facing tools for reading and proposing changes to the employee's todos."""

import re

from eureka.integrations.dingtalk.todo import (
    ALLOWED_PRIORITIES, ALLOWED_REQUEST_KEYS, parse_todo_request, serialize_todo_request,
)
from eureka.tools.gateway import TODO_LIST_TOOL
from eureka.tools.proposals import ModelTool, ToolProposal


TODO_LIST_FUNCTION = "list_my_todos"
TODO_PROPOSE_FUNCTION = "propose_my_todo"
TODO_PROPOSE_TOOL = "workplace.todo.propose_task"
TODO_STATUS_FILTER = {"undone": False, "done": True, "all": None}
TODO_DUE_FILTERS = ("any", "yesterday", "today", "tomorrow", "after_tomorrow", "last_week", "week", "next_week",
                    "overdue", "unknown")


_TODO_STATUS_CHANGE = re.compile(
    r"^(?:请|麻烦)?(?:帮我|给我)?(?:把|将)?"
    r"(?:.{0,120}待办.{0,120}(?:标记为?|设为|改为|置为|更新为)(?:已?完成|未完成)"
    r"|(?:完成|重新打开|取消完成|勾选|取消勾选)(?:这条|那条|这个|那个|一条|一个)?待办)"
)


def is_todo_status_change_request(question: str) -> bool:
    """Identify explicit status mutations without treating completed-todo queries as writes."""
    text = question.strip()
    return _TODO_STATUS_CHANGE.match(text) is not None and not text.rstrip("。？?").endswith(
        ("列出来", "有哪些", "有多少", "列一下", "列出"))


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
    "List the requester's own DingTalk todo tasks in the current organization. "
    "Use status='undone' by default when the user asks what todos they have; "
    "use 'done' for completed todos, or 'all' if they explicitly ask for both done and undone.",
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


def _parse_todo_proposal(arguments) -> ToolProposal:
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
    return ToolProposal(TODO_PROPOSE_TOOL, todo_subject=serialize_todo_request(normalized))


TODO_PROPOSE = ModelTool(
    TODO_PROPOSE_FUNCTION,
    TODO_PROPOSE_TOOL,
    "Prepare a confirmation draft to create a personal todo assigned ONLY to the requester "
    "(no other executors or participants). Call ONLY when the user gives a clear task title "
    "and does not ask to assign or involve other people. "
    "STRICT NO-GUESSING RULE: OMIT optional fields (description, due_time, priority) unless the user "
    "EXPLICITLY mentions them. Never copy or paraphrase subject into description, never invent a due_time, "
    "and never set priority unless the user explicitly states a priority/urgency level.",
    {
        "type": "object",
        "properties": {
            "subject": {"type": "string", "description": "Concise single-line personal todo title (1-120 chars)"},
            "description": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly provides extra notes/details beyond the title; otherwise OMIT."},
            "due_time": {"type": "string", "description": "OPTIONAL. Fill ONLY if user explicitly mentions a deadline/due date or time: ISO 8601 datetime with +08:00 offset, e.g. 2026-12-03T17:00:00+08:00 (use 23:59:00+08:00 only when a date is given without a specific clock time). Otherwise OMIT."},
            "priority": {"type": "integer", "enum": sorted(ALLOWED_PRIORITIES), "description": "OPTIONAL. Fill ONLY if user explicitly mentions priority/urgency: 10 (low/较低), 20 (normal/普通), 30 (high/urgent/较高/紧急), 40 (very urgent/非常紧急). Otherwise OMIT."},
        },
        "required": ["subject"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_parse_todo_proposal,
)


def _parse_filtered(arguments):
    if isinstance(arguments, dict) and set(arguments) == {"status"}:
        return _parse_todo_list_args(arguments)
    if not isinstance(arguments, dict) or set(arguments) != {"status", "due", "priority"}:
        raise ValueError("invalid todo filters")
    due, priority = arguments["due"], arguments["priority"]
    if due not in TODO_DUE_FILTERS or priority not in ("any", "high"):
        raise ValueError("invalid todo filters")
    base = _parse_todo_list_args({"status": arguments["status"]})
    if due == "overdue" and base.todo_is_done is not False:
        raise ValueError("overdue requires unfinished todos")
    return ToolProposal(TODO_LIST_TOOL, todo_is_done=base.todo_is_done, todo_due=due, todo_priority=priority)


FILTERED_TODOS = ModelTool(
    TODO_LIST.name, TODO_LIST.tool_id, "List own todos. Default undone, due any, priority any. Use exact due filter; never widen unsupported dates.",
    {"type": "object", "properties": {
        "status": TODO_LIST.parameters["properties"]["status"],
        "due": {"type": "string", "enum": list(TODO_DUE_FILTERS)},
        "priority": {"type": "string", "enum": ["any", "high"]},
    }, "required": ["status", "due", "priority"], "additionalProperties": False}, _parse_filtered,
)


def filtered_todo_request(question):
    """Only bind standalone filters, leaving creation, conditional and compound goals alone."""
    text = question.strip().rstrip("。？?")
    due_first = re.fullmatch(r"(今天|今日|明天|本周|这周)(?:我)?(?:有哪些|有什么|有多少)待办(?:事项)?到期", text)
    if due_first:
        text = due_first[1] + "到期的待办"
    elif re.fullmatch(r"(?:我)?(?:有哪些|哪些)待办(?:事项)?(?:已经|已)?逾期(?:了)?", text):
        text = "逾期的待办"
    match = re.fullmatch(
        r"(?:请)?(?:帮我)?(?:查一下|查询|查看|列出|看看|查|列一下|有哪些)?(?:我(?:的)?)?"
        r"(?P<due>今天到期|今日到期|明天到期|本周到期|这周到期|已?逾期|已?过期|没有截止时间|未设置截止时间)?的?"
        r"(?P<priority>高优先级|紧急)?的?(?P<status>未完成|已完成|全部)?的?待办(?:事项|任务)?"
        r"(?:有哪些|有什么|有多少|列表|吗)?", text,
    )
    if not match or not (match["due"] or match["priority"]):
        return None
    due = {"今天到期": "today", "今日到期": "today", "明天到期": "tomorrow", "本周到期": "week",
           "这周到期": "week", "没有截止时间": "unknown", "未设置截止时间": "unknown", None: "any"}.get(match["due"], "overdue")
    status = {"已完成": "done", "全部": "all"}.get(match["status"], "undone")
    if due == "overdue" and status != "undone":
        return None
    return {"due": due, "status": status, "priority": "high" if match["priority"] else "any"}
