"""Content-free semantic runtime activity events; no IM or database dependency."""
from contextlib import contextmanager
from contextvars import ContextVar

_SINK = ContextVar("agent_activity_sink", default=None)

PHASES = {
    "received": "收到", "understand": "理解请求", "resume": "理解补充",
    "discover": "定位工具", "plan": "规划下一步", "repair": "校正参数",
    "calendar": "查询日程", "todo": "查询待办", "people": "查询联系人",
    "group": "定位群聊", "messages": "搜索消息", "docs": "搜索文档",
    "document": "读取文档", "verify": "核对结果", "auth": "核验授权",
    "prepare": "生成操作方案", "organize": "整理结果", "found_docs": "找到文档",
    "partial_result": "结果不完整", "no_match": "暂未找到", "needs_clarify": "核对候选项",
}


@contextmanager
def activity_sink(sink):
    token = _SINK.set(sink)
    try:
        yield
    finally:
        _SINK.reset(token)


def report_phase(phase, count=None):
    sink = _SINK.get()
    if sink is not None and phase in PHASES:
        safe_count = count if type(count) is int and 0 <= count <= 9999 else None
        sink(phase, safe_count)


def report_model_phase(phase):
    if phase == "initial":
        report_phase("understand")
    elif phase in {"resume_question", "resume_interrupted"}:
        report_phase("resume")
    elif "repair" in phase:
        report_phase("repair")
    elif "review" in phase:
        report_phase("verify")
    else:
        report_phase("plan")


def report_step_label(label):
    # Existing stream labels may contain employee names, source text or search
    # keywords. Only fixed semantic categories cross this boundary.
    if not isinstance(label, str):
        return
    for prefix, phase in (
        ("校正", "repair"), ("核验个人授权", "auth"),
        ("查询本人", "calendar"), ("核实所选的本人主日历", "calendar"),
        ("核验视频会议", "calendar"), ("查询本组织及个人待办", "todo"),
        ("查询本组织通讯录", "people"), ("核验并读取本人可见的联系人", "people"),
        ("查询本组织内部群", "group"), ("查询群详情", "group"),
        ("读取群历史消息", "messages"), ("读取原群", "messages"),
        ("查询未读会话", "messages"), ("在文档中检索", "document"), ("在", "messages"),
        ("搜索可见文档", "docs"), ("搜索文档", "docs"), ("检索文档", "docs"),
        ("核对文件夹", "docs"), ("列出文件夹", "docs"), ("查询最近", "docs"),
        ("正在定位文档", "docs"), ("正在读取并解析", "document"),
        ("已读取", "document"), ("正在分 ", "document"),
        ("已完成全部章节", "organize"), ("总结已生成", "organize"),
        ("读取文档", "document"), ("核验", "verify"),
    ):
        if label.startswith(prefix):
            if prefix == "在":
                if "搜索消息" not in label and "查询 @ 你的消息" not in label:
                    continue
            report_phase(phase)
            return


def observe_event(event, fields):
    if _SINK.get() is None:
        return
    tool = fields.get("tool_id")
    if event in {"agent_tool_decision", "private_dialogue_decision"}:
        if tool == "agent.tool_search":
            report_phase("discover")
        elif tool in {"ask_user_question"}:
            report_phase("prepare")
        elif isinstance(tool, str) and tool.startswith(("workplace.calendar.", "workplace.todo.")) and any(
            marker in tool for marker in ("manage", "propose")
        ):
            report_phase("prepare")
        else:
            report_phase("plan")
    elif event == "agent_tool_result":
        outcome = fields.get("outcome")
        count = fields.get("item_count")
        if tool == "workplace.docs.search" and outcome in {"ok", "partial"} and type(count) is int and count > 0:
            report_phase("found_docs", count)
        elif outcome in {"partial", "group_partial"}:
            report_phase("partial_result")
        elif outcome == "no_match":
            report_phase("no_match")
        elif outcome == "clarify":
            report_phase("needs_clarify")
        else:
            report_phase("verify")
    elif event == "agent_loop_finished":
        report_phase("organize")
