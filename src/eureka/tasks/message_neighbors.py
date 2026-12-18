"""Read a bounded window around an exact, recently displayed group message."""
from dataclasses import replace
from datetime import datetime
import re

from eureka.tasks.agent_outcomes import OfficeNoticeOutcome
from eureka.tasks.agent_runtime import checkpoint_fixed_tool, require_tool_dispatch
from eureka.tasks.calendar_read_reply import PRIVATE_NOTICE
from eureka.tasks.group_history_summary import GroupHistoryOutcome, read_group_history
from eureka.tasks.group_messages_reply import SHANGHAI
from eureka.tasks.message_context import read_message_context
from eureka.tools.group_tools import GROUP_MESSAGES
from eureka.tools.proposals import ModelTool, ToolProposal
from eureka.workplace.retrieval import SearchScope

_POSITION = re.compile(
    r"(?:请)?(?:帮我)?(?:查一下|查看|看看|查询|看一下|看|找一下)?(?:刚才的?|上一轮的?)?"
    r"第\s*([1-9]|1[0-5]|十[一二三四五]?|[一二三四五六七八九])\s*"
    r"(?:条(?:消息)?|个消息)的?(?:上下文|前后(?:的)?消息|前后说了什么)(?:是什么)?"
)
_TOOL = "workplace.messages.read_context"


def requested_position(question):
    match = _POSITION.fullmatch(question.strip().rstrip("。？?！!"))
    if not match:
        return None
    token = match[1]
    digits = "零一二三四五六七八九"
    if token.isdecimal():
        return int(token)
    if token.startswith("十"):
        return 10 + (digits.index(token[1]) if len(token) == 2 else 0)
    return digits.index(token)


def _parse(data):
    if not isinstance(data, dict) or data.keys() != {"position"} or type(data["position"]) is not int:
        raise ValueError("expected only the displayed message position")
    if not 1 <= data["position"] <= 15:
        raise ValueError("invalid displayed message position")
    return ToolProposal(_TOOL, previous_message=data["position"])


# Only the exact local follow-up can select this tool; the model cannot guess provider identifiers.
MESSAGE_NEIGHBORS = ModelTool(
    "read_message_context", _TOOL, "Read same-day neighbors of a displayed group message.",
    {"type": "object", "properties": {"position": {"type": "integer", "minimum": 1, "maximum": 15}},
     "required": ["position"], "additionalProperties": False}, _parse,
)


def bounded_neighbors(result, *, anchor, group_ref, principal, day):
    """Reject wrong scope/date or conflicting anchors before projecting any message text."""
    if result.status not in {"ok", "partial"}:
        return result
    rows = result.messages
    expected = SearchScope(principal.tenant, principal.installation, "message", group_ref)
    if result.date_range != (day, day) or any(
        row.scope != expected or not isinstance(row.occurred_at, datetime)
        or row.occurred_at.utcoffset() is None or row.occurred_at.astimezone(SHANGHAI).date() != day
        for row in rows
    ):
        return replace(result, status="unavailable", group_candidates=(), messages=())
    indices = [i for i, row in enumerate(rows) if row.resource_ref == anchor]
    if not indices:
        return replace(result, status="no_match" if result.status == "ok" else "partial", messages=())
    if len(indices) > 1:
        return replace(result, status="unavailable", messages=())
    index, = indices
    window = rows[max(0, index - 3):index + 4]
    if (len({row.resource_ref for row in window}) != len(window)
            or any(left.occurred_at >= right.occurred_at for left, right in zip(window, window[1:]))):
        return replace(result, status="unavailable", messages=())
    return replace(result, messages=window, context_anchor=anchor)


def read_message_neighbors(conn, lease, execution, cipher, *, position, enabled, oauth,
                           dws_mcp, question_cipher, stream):
    ref = execution.credential_ref

    def notice(text, *, ok=False):
        return OfficeNoticeOutcome(text, ref, ok=ok, template=PRIVATE_NOTICE), stream

    if not enabled:
        return notice("群消息读取缺少有效授权，请检查权限。")
    require_tool_dispatch(conn, lease, execution, cipher)
    context = read_message_context(conn, lease, execution, cipher, position=position, for_neighbors=True)
    if not context:
        return notice("上一条回复没有可用的群消息编号，请重新查询后再指定。")
    group_ref, anchor = context["group_ref"], context["message_id"]
    approved = dws_mcp.composed_group_ref if dws_mcp and dws_mcp.composed_read_enabled else None
    if approved and approved != group_ref:
        return notice("这条消息不在当前允许读取的群内。")
    if execution.checkpoint is not None:
        checkpoint_fixed_tool(execution.checkpoint, MESSAGE_NEIGHBORS, {"position": position})
    proposal = GROUP_MESSAGES.parse_arguments(context["arguments"])
    if stream is not None:
        stream.start_step("读取原群当天的相邻消息")
    # Resolve visibility again by name and demand the same conversation ID; never pivot to another group.
    history = read_group_history(conn, lease, execution, proposal, oauth=oauth, dws_mcp=dws_mcp,
                                 question_cipher=question_cipher, expected_group_ref=group_ref)
    result = bounded_neighbors(history, anchor=anchor, group_ref=group_ref, principal=execution.principal,
                               day=proposal.start_date)
    if result.status == "no_match":
        return notice("在原群当日记录里没有找到所选消息，请重新搜索后再试。", ok=True)
    if result.status == "partial" and not result.messages:
        return notice("原群当日记录没有读全，暂时无法核实所选消息的前后内容。")
    if result.status not in {"ok", "partial"}:
        return notice("无法核验所选消息所在的群或当天记录，请重新搜索后再试。")
    return GroupHistoryOutcome(result, ref), stream
