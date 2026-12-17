"""Application-layer deferred tool loading via domain activation (inspired by DSH deferLoading)."""
from __future__ import annotations

from functools import partial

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
    "calendar": "查询、新建、约会议、修改或取消本人的钉钉日程",
    "todo": "查询、新建、指派、修改、完成或删除本人的钉钉待办",
    "messages": "搜索可见群聊、搜索群消息、查看@我/未读会话、读取或总结群历史与群成员",
    "docs": "搜索、列出或读取本人可见的钉钉文档内容，支持指定文件夹内检索",
    "contacts": "查询本组织通讯录中的同事姓名、部门、职位等信息",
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
    "contacts": ("contacts",), "docs": ("document_search", "document"),
    "messages": ("groups", "messages", "unread", "mentions", "group_detail"),
    "write_progress": (),
}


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
    allowed_items = {item for domain in selected for item in OBJECTIVES[domain]}
    if (not isinstance(objectives, list) or len(objectives) > 8
            or any(not isinstance(item, str) or item not in allowed_items for item in objectives)):
        raise ValueError("invalid objectives")
    return ToolProposal(ENABLE_TOOLS_TOOL, enabled_domains=tuple(selected), objectives=tuple(objectives))


def enable_tools_tool(available_domains: tuple[str, ...] | list[str]) -> ModelTool:
    """Build a requester-scoped `enable_tools` contract listing only currently locked admitted domains."""
    domains = tuple(d for d in DOMAIN_ORDER if d in available_domains)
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
                "objectives": {
                    "type": "array", "maxItems": 8,
                    "items": {"type": "string", "enum": [o for d in domains for o in OBJECTIVES[d]] or ["none"]},
                    "description": "List explicit requested outcomes in order, excluding prerequisite lookups. "
                                   "Use [] for conditional, ambiguous or unsupported plans. For today's agenda and "
                                   "unfinished tasks use calendar_today and todos_undone.",
                },
                "domains": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_DOMAINS_PER_CALL,
                    "items": {"type": "string", "enum": list(domains)},
                    "description": "1 to 2 capability domain names to unlock for the next step.",
                },
            },
            "required": ["domains", "objectives"],
            "additionalProperties": False,
        },
        parse_arguments=partial(_parse_enable_tools, allowed_domains=domains),
        strict=False,
    )


ENABLE_TOOLS_CANONICAL = enable_tools_tool(DOMAIN_ORDER)
