"""User-facing goals projected from the same request admission flags as office tools."""
from dataclasses import dataclass


@dataclass(frozen=True)
class CapabilitySpec:
    key: str
    admission: str
    summary: str
    help_example: str
    tools: tuple[str, ...]
    limit: str = ""


CAPABILITIES = (
    CapabilitySpec("calendar_read", "calendar_enabled", "查询个人日程", "📅 **日程**：今天有什么安排（含视频会议）？", ("list_my_calendar_events",)),
    CapabilitySpec("calendar_write", "calendar_write_enabled", "创建、修改、取消个人日程（需确认）", "📅 **日程操作**：新建、改期或取消日程", ("propose_my_calendar_event", "manage_my_calendar_events"), "写入前需确认"),
    CapabilitySpec("meeting_invite", "meeting_invite_enabled", "邀请、增删会议参会人（需确认）", "📅 **会议**：约同事开会、增删参会人", ("propose_my_calendar_event", "manage_my_calendar_events"), "需定位同事并确认写入"),
    CapabilitySpec("todo_read", "todo_read_enabled", "查询个人待办", "✅ **待办**：还有哪些待办没完成？", ("list_my_todos",)),
    CapabilitySpec("todo_write", "todo_write_enabled", "创建待办（需确认）", "✅ **待办操作**：创建待办", ("propose_my_todo",), "写入前需确认"),
    CapabilitySpec("todo_manage", "todo_manage_enabled", "管理待办（需确认）", "✅ **待办管理**：更新待办", ("manage_my_todos",), "写入前需确认"),
    CapabilitySpec("contacts", "contact_search_enabled", "搜索联系人及读取可见详情", "👤 **同事**：帮我找某位同事，查邮箱或部门", ("search_org_contacts", "get_org_contact_details"), "可见字段以当前授权结果为准"),
    CapabilitySpec("groups", "group_search_enabled", "搜索可见群聊", "💬 **群聊**：找项目群", ("search_visible_groups",)),
    CapabilitySpec("messages", "group_messages_enabled", "检索和总结可访问消息", "💬 **消息**：搜消息、总结讨论、查看未读和@我", ("search_group_messages",), "仅限可访问会话"),
    CapabilitySpec("documents", "doc_search_enabled", "搜索及读取可访问文档", "📄 **文档**：帮我找周报、读文档或找文件夹", ("search_my_docs", "read_my_doc_content"), "指定文件夹仅检索当前层级，知识库整库检索尚未核实"),
)


UNSUPPORTED_ROLES = "目前没有权威的部门负责人或总监查询能力，不能用直属主管替代。"


def admitted_capabilities(flags):
    """A positive admission describes an available attempt, never provider success."""
    return tuple(spec for spec in CAPABILITIES if getattr(flags, spec.admission, False))


def capability_summary(flags):
    doc_summary = getattr(flags, "doc_summary_enabled", False)
    return "；".join(
        "搜索、读取及总结可访问文档" if spec.key == "documents" and doc_summary else spec.summary
        for spec in admitted_capabilities(flags)
    ) or "无"


def capability_guidance(flags, tools):
    """Expose limits only for currently disclosed, admitted tool contracts."""
    names = {tool.name for tool in tools}
    limits = [spec.limit for spec in admitted_capabilities(flags)
              if spec.limit and names.intersection(spec.tools)]
    return " Current capability limits: " + "；".join(dict.fromkeys(limits)) if limits else ""
