"""Application-layer deferred tool loading via domain activation (inspired by DSH deferLoading)."""
from __future__ import annotations

from datetime import date
from functools import partial

from eureka.integrations.dingtalk.todo import _validate_due_time
from eureka.tools.proposals import ModelTool, ToolProposal

ENABLE_TOOLS_FUNCTION = "enable_tools"
ENABLE_TOOLS_TOOL = "agent.enable_tools"
MAX_DOMAINS_PER_CALL = 2

DOMAIN_ORDER: tuple[str, ...] = (
    "calendar",
    "todo",
    "messages",
    "docs",
    "contacts",
    "write_progress",
)

def loaded_tool_status(domains):
    labels = {"calendar": "日程", "todo": "待办", "messages": "消息", "docs": "文档",
              "contacts": "通讯录", "write_progress": "写入进度"}
    names = "、".join(labels[key] for key in domains if key in labels)
    return f"已加载{names}工具" if names else ""


DOMAIN_DESCRIPTIONS: dict[str, str] = {
    "calendar": "查询、新建、约会议、修改或取消本人的钉钉日程，按权限追加或移除参会人",
    "todo": "查询、新建、指派、修改、完成或删除本人的钉钉待办",
    "messages": "搜索可见群聊、搜索群消息、查看@我/未读会话、读取或总结群历史与群成员",
    "docs": "搜索、列出或读取本人可见的钉钉文档内容，支持指定文件夹内检索",
    "contacts": "查询本组织通讯录姓名及部门、查询已核验联系人的获准详情或组织关系",
    "write_progress": "仅当用户明确询问刚才提交的日程/待办确认卡或写入任务执行进度时使用",
}


def admitted_domains(caps) -> tuple[str, ...]:
    """Return capability domains admitted for the current requester in canonical order."""
    if caps is None:
        return ()
    enabled: list[str] = []
    if getattr(caps, "calendar_enabled", False) or getattr(caps, "calendar_write_enabled", False):
        enabled.append("calendar")
    if getattr(caps, "todo_read_enabled", False) or getattr(caps, "todo_write_enabled", False):
        enabled.append("todo")
    if getattr(caps, "group_search_enabled", False) or getattr(caps, "group_messages_enabled", False):
        enabled.append("messages")
    if getattr(caps, "doc_search_enabled", False):
        enabled.append("docs")
    if getattr(caps, "contact_search_enabled", False):
        enabled.append("contacts")
    if getattr(caps, "calendar_write_enabled", False) or getattr(caps, "todo_write_enabled", False):
        enabled.append("write_progress")
    return tuple(enabled)


# Optional on legacy checkpoints. Only the model can declare the requested outcomes;
# unlocking a domain does not by itself imply a task in that domain.
OBJECTIVES = {
    "calendar": ("calendar", "calendar_today", "calendar_write"),
    "todo": ("todos", "todos_undone", "todos_done", "todos_all", "todo_write"),
    "contacts": ("contacts", "contact_details"), "docs": ("document_search", "document"),
    "messages": ("groups", "messages", "unread", "mentions", "group_detail"),
    "write_progress": (),
}


_SCOPED_READS = {"calendar_today", "todos_all", "todos_done", "todos_undone"}


def _objective_schema(kinds):
    return {
        "type": "object", "required": ["kind"], "additionalProperties": False,
        "properties": {
            "kind": {"type": "string", "enum": kinds},
            "action": {"type": "string", "enum": ["read", "create", "update", "delete", "complete", "reopen", "add_attendees", "remove_attendees"],
                       "description": "Required for writes. Use delete for cancellation."},
            "audience": {"type": "string", "enum": ["self", "named", "named_self", "group"],
                         "description": "Required for create. named_self includes requester as a todo executor."},
            "targets": {"type": "array", "maxItems": 20, "items": {"type": "string"},
                        "description": "Exact requested colleague names or calendar group name. Omit for self."},
            "due_times": {"type": "array", "maxItems": 10, "items": {"type": ["string", "null"]},
                          "description": "Required for todo create. One ISO timestamp (+08:00) per item, "
                                         "null only for items with no stated date/time."},
            "quantity": {"type": "integer", "minimum": 1, "maximum": 10,
                         "description": "Number of items in this creation, not number of people."},
            "start_date": {"type": "string"}, "end_date": {"type": "string"},
            "requires": {"type": "array", "maxItems": 6, "items": {"type": "string", "enum": [
                k for k in kinds if not k.endswith("_write") and k not in _SCOPED_READS
            ]}, "description": "Only prerequisite read kinds needed to resolve this goal."},
        },
    }


def _parse_objective(item, allowed):
    if not isinstance(item, dict) or item.keys() - _objective_schema(allowed)["properties"].keys():
        raise ValueError("invalid goal fields")
    kind = item.get("kind")
    if not isinstance(kind, str) or kind not in allowed:
        raise ValueError("invalid goal kind")
    actions = {"calendar_write": ("create", "update", "delete", "add_attendees", "remove_attendees"),
               "todo_write": ("create", "update", "delete", "complete", "reopen")}
    action = item.get("action", "read")
    if action not in actions.get(kind, ("read",)):
        raise ValueError("invalid goal action")
    required = item.get("requires", [])
    if (not isinstance(required, list) or len(required) > 6
            or any(not isinstance(k, str) or k not in allowed or k.endswith("_write")
                   or k in _SCOPED_READS for k in required)):
        raise ValueError("invalid goal prerequisites")
    if {"start_date", "end_date"} & item.keys():
        if kind != "calendar" or not all(isinstance(item.get(k), str) for k in ("start_date", "end_date")):
            raise ValueError("invalid goal dates")
        if date.fromisoformat(item["start_date"]) > date.fromisoformat(item["end_date"]):
            raise ValueError("invalid goal dates")
    if "due_times" in item:
        dates = item["due_times"]
        if (kind != "todo_write" or action != "create" or not isinstance(dates, list)
                or len(dates) != item.get("quantity", 1) or len(dates) > 10):
            raise ValueError("invalid goal due_times")
        for value in dates:
            if value is not None:
                if not isinstance(value, str):
                    raise ValueError("invalid goal due_time")
                _validate_due_time(value)
    if action == "create":
        audience = item.get("audience")
        quantity = item.get("quantity", 1)
        targets = item.get("targets", [])
        if (audience not in ("self", "named", "named_self", "group")
                or audience == "named_self" and kind != "todo_write"
                or type(quantity) is not int or not 1 <= quantity <= 10
                or quantity > 1 and audience != "self"
                or not isinstance(targets, list) or len(targets) > 20
                or any(not isinstance(n, str) or not n.strip() or len(n) > 80 for n in targets)
                or audience in ("named", "named_self") and not targets
                or audience == "self" and targets):
            raise ValueError("invalid goal audience")
        return {**item, "quantity": quantity}
    if action in {"add_attendees", "remove_attendees"}:
        targets = item.get("targets")
        if (item.get("audience", "named") != "named" or "quantity" in item
                or not isinstance(targets, list) or not 1 <= len(targets) <= 10
                or any(not isinstance(n, str) or not n.strip() or len(n) > 80 for n in targets)):
            raise ValueError("invalid participant targets")
        return {**item, "action": action, "audience": "named"}
    if {"audience", "targets", "quantity"} & item.keys():
        raise ValueError("unexpected goal audience")
    return {**item, "action": action}


def _parse_enable_tools(arguments, *, allowed_domains: tuple[str, ...]) -> ToolProposal:
    if not isinstance(arguments, dict) or "domains" not in arguments or set(arguments) - {"domains", "objectives"}:
        raise ValueError("unexpected enable_tools arguments")
    raw = arguments.get("domains")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_DOMAINS_PER_CALL:
        raise ValueError("invalid enable_tools domains")
    allowed = set(allowed_domains)
    selected: list[str] = []
    for item in raw:
        if not isinstance(item, str) or item not in allowed:
            raise ValueError("unadmitted domain")
        if item not in selected:
            selected.append(item)
    objectives = arguments.get("objectives", [])
    if not isinstance(objectives, list) or len(objectives) > 8:
        raise ValueError("invalid objectives")
    allowed_items = {item for domain in allowed_domains for item in OBJECTIVES[domain]}
    # Additional domains may be unlocked later, but all goals come from the initial plan.
    plan = tuple(_parse_objective(item, allowed_items) for item in objectives)
    return ToolProposal(ENABLE_TOOLS_TOOL, enabled_domains=tuple(selected),
                        objectives=tuple(i["kind"] for i in plan), goal_plan=plan)


def enable_tools_tool(available_domains: tuple[str, ...] | list[str], *, additional=False) -> ModelTool:
    """Build a requester-scoped `enable_tools` contract listing only currently locked admitted domains."""
    domains = tuple(d for d in DOMAIN_ORDER if d in available_domains)
    kinds = [o for d in domains for o in OBJECTIVES[d]]
    plan_fields = {} if additional or not kinds else {"objectives": {
        "type": "array", "maxItems": 8, "items": _objective_schema(kinds),
        "description": "All outcomes in execution order, including later domains. Use [] only for write progress.",
    }}
    catalog_lines = "; ".join(f"{name}({DOMAIN_DESCRIPTIONS[name]})" for name in domains)
    return ModelTool(
        ENABLE_TOOLS_FUNCTION,
        ENABLE_TOOLS_TOOL,
        "Unlock full tool schemas for 1-2 capability domains needed to fulfill the user's request "
        "(purely local, no external API call). You may select 2 domains for cross-domain tasks "
        "(e.g. ['messages', 'calendar'] to find a message and schedule a meeting). "
        f"Available domains: {catalog_lines}.",
        {
            "type": "object",
            "properties": {
                **plan_fields,
                "domains": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_DOMAINS_PER_CALL,
                    "items": {"type": "string", "enum": list(domains)},
                    "description": "1 to 2 capability domain names to unlock for the next step.",
                },
            },
            "required": ["domains", *plan_fields],
            "additionalProperties": False,
        },
        parse_arguments=partial(_parse_enable_tools, allowed_domains=domains),
        strict=False,
    )


ENABLE_TOOLS_CANONICAL = enable_tools_tool(DOMAIN_ORDER)


PLAN_TOOL = "agent.plan_task"
SEARCH_TOOL = "agent.tool_search"
PLANNING_TOOLS = frozenset({PLAN_TOOL, ENABLE_TOOLS_TOOL})
LOCAL_TOOLS = PLANNING_TOOLS | {SEARCH_TOOL}


def tool_search(names):
    """Only names from the current filtered catalog can be requested."""
    catalog = tuple(sorted(names))

    def parse(args):
        if not isinstance(args, dict) or set(args) != {"name"} or args["name"] not in catalog:
            raise ValueError("unavailable tool")
        return ToolProposal(SEARCH_TOOL, discovered_tool=args["name"])

    return ModelTool(
        "tool_search", SEARCH_TOOL,
        "Load one listed tool by name, then call it separately. Use for deferred reads, "
        "explicit write status checks or requested changes. Loading performs no business action.",
        {"type": "object", "required": ["name"], "additionalProperties": False,
         "properties": {"name": {"type": "string", "enum": list(catalog)}}},
        parse_arguments=parse,
    )


def _parse_plan(arguments, *, kinds):
    if not isinstance(arguments, dict) or set(arguments) != {"objectives"}:
        raise ValueError("expected only objectives")
    raw = arguments["objectives"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 8:
        raise ValueError("invalid task plan")
    plan = tuple(_parse_objective(item, kinds) for item in raw)
    return ToolProposal(PLAN_TOOL, objectives=tuple(i["kind"] for i in plan), goal_plan=plan)


def plan_task_tool(kinds):
    """Describe outcomes only. The runtime owns tool selection and admission."""
    kinds = tuple(sorted(kinds))
    item = _objective_schema(list(kinds))
    for field in ("start_date", "end_date"):
        item["properties"][field]["description"] = (
            "ONLY for kind=calendar. Supply both dates even for one day. Omit for calendar_today and writes."
        )
    return ModelTool(
        "plan_task", PLAN_TOOL,
        "Optional plan for dependent steps. Include all requested outcomes, even prior reads. For simple reads supply only kind. "
        "Dates only on calendar, in pairs. Creation fields only for action=create. No external action.",
        {"type": "object", "additionalProperties": False, "required": ["objectives"],
         "properties": {"objectives": {"type": "array", "minItems": 1, "maxItems": 8,
                                       "items": item}}},
        parse_arguments=partial(_parse_plan, kinds=kinds), strict=False,
    )
