"""Fixed, private reference lookups and personal calendar availability."""
from dataclasses import replace
from datetime import datetime, time, timedelta
import re

from eureka.agent.planner import CALENDAR_ZONE
from eureka.tasks.agent_calendar import _read_calendar
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tasks.agent_outcomes import OfficeNoticeOutcome
from eureka.tasks.agent_runtime import checkpoint_fixed_tool
from eureka.tasks.calendar_context import read_calendar_context
from eureka.tasks.group_history_summary import GroupHistoryOutcome, read_group_history
from eureka.tasks.message_context import read_message_context
from eureka.tasks.video_meetings import format_join, video_dates
from eureka.tools.calendar_tools import CALENDAR_RANGE
from eureka.tools.gateway_calendar import read_event_detail
from eureka.tools.gateway_messages import GroupMessagesOutcome
from eureka.tools.group_tools import GROUP_MESSAGES
from eureka.tools.office_queries import CALENDAR_DETAIL, MESSAGE_CONTEXT
from eureka.tools.video_meetings import VIDEO_JOIN, VIDEO_LIST

_PREFIX = r"(?:请)?(?:帮我)?(?:查一下|查看|看看|查询|看一下|找一下|找出|找)?(?:刚才的?|上一条的?)?"
_INDEX = r"第(?P<index>[1-9]|1[0-5]|[一二三四五六七八九十])"
_JOIN_ACTION = r"入会信息|入会链接|参会链接|会议链接|会议号|会议ID|怎么加入|怎么入会"
_DETAIL_ACTION = r"详情|参会人(?:员)?|地点|在哪里|谁参加|有哪些人参加"
_CONTEXT = re.compile(_PREFIX + _INDEX + r"条(?:消息)?的?(?:上下文|前后(?:的)?消息|前后说了什么)")
_JOIN = re.compile(_PREFIX + _INDEX + r"(?:场|个|条)(?:钉钉)?(?:视频会议|线上会议|在线会议|会议|日程|会)?"
                   rf"的?(?:{_JOIN_ACTION})")
_EVENT = re.compile(_PREFIX + _INDEX + r"(?:场|个|条)(?:视频会议|线上会议|在线会议|会议|会|日程)"
                    rf"的?(?:{_DETAIL_ACTION})")
_LIST_REFERENCE = re.compile(
    r"(?:请)?(?:回到|看|看看|再看|查看|查)?(?:刚才|刚刚|上一次)(?:的)?"
    r"(?:(?P<video>(?:钉钉)?(?:视频会议|线上会议|在线会议|视频会))|日程|日历)"
    rf"(?:(?:列表)?[，,的 ]*{_INDEX}(?:场|个|条)(?:会议|日程)?(?:的)?(?:(?P<join>{_JOIN_ACTION})|{_DETAIL_ACTION})?)?"
)
_SLOT = re.compile(_PREFIX + r"(今天|明天|后天)(上午|下午|晚上)?(?:我)?(?:帮我找|有(?:没有|哪些|什么)?|的|哪段时间有)?"
                   r"(?:一个|一段)?(半小时|一小时|两小时|\d{1,3}分钟)?的?(?:空闲时间|空档|空闲|空|时间段)(?:吗)?")


def _position(match):
    token = match["index"]
    return int(token) if token.isdecimal() else "零一二三四五六七八九十".index(token)


def neighbors(result, anchor):
    if result.status not in {"ok", "partial"}:
        return result
    rows = result.messages
    indices = [i for i, row in enumerate(rows) if row.resource_ref == anchor]
    if len(indices) != 1:
        return GroupMessagesOutcome("unavailable")
    index, = indices
    window = rows[max(0, index - 3):index + 4]
    if any(not row.occurred_at for row in window) or any(
        left.occurred_at >= right.occurred_at for left, right in zip(window, window[1:])
    ):
        return GroupMessagesOutcome("unavailable")
    return replace(result, messages=window, anchor=anchor)


def open_slots(events, start, end, minutes):
    """Subtract merged meeting intervals from a local, half-open window."""
    def local(value):
        return (value.astimezone(CALENDAR_ZONE) if isinstance(value, datetime)
                else datetime.combine(value, time.min, CALENDAR_ZONE))

    cursor = start
    gaps = []
    for left, right in sorted((local(event.start), local(event.end)) for event in events):
        if right <= cursor or left >= end:
            continue
        if left > cursor:
            gaps.append((cursor, left))
        cursor = max(cursor, right)
    if cursor < end:
        gaps.append((cursor, end))
    return [(a, b) for a, b in gaps if b - a >= timedelta(minutes=minutes)][:3]


def office_query(conn, lease, execution, *, oauth, cipher, question_cipher, dws_mcp, group_enabled,
                 calendar_actor, calendar_enabled, stream):
    text = execution.question.strip().rstrip("。？?")
    ref = execution.credential_ref
    if match := _CONTEXT.fullmatch(text):
        position = _position(match)
        if not group_enabled:
            return GroupHistoryOutcome(GroupMessagesOutcome("denied"), ref), None
        ctx = read_message_context(conn, lease, execution, cipher, position=position, for_neighbors=True)
        day = ctx.get("hit_day") if ctx else None
        if ctx and ctx.get("from_history"):
            day = ctx["arguments"]["start_date"]
        if not day:
            return OfficeNoticeOutcome("没有可用的群消息编号，请重新查询后再指定。", ref, ok=False), None
        checkpoint_fixed_tool(execution.checkpoint, MESSAGE_CONTEXT, {"position": position})
        proposal = GROUP_MESSAGES.parse_arguments({"group_name": ctx["arguments"]["group_name"],
                                                   "start_date": day, "end_date": day})
        stream.start_step("读取原群当天的相邻消息")
        result = read_group_history(conn, lease, execution, proposal, oauth=oauth, dws_mcp=dws_mcp,
                                    question_cipher=question_cipher, expected_group_ref=ctx["group_ref"])
        return GroupHistoryOutcome(neighbors(result, ctx["message_id"]), ref), stream

    now = execution.received_at.astimezone(CALENDAR_ZONE)
    try:
        dates = video_dates(text, now.date())
    except ValueError:
        return OfficeNoticeOutcome("请提供有效的视频会议日期。", ref, ok=False), None
    scoped_event = _LIST_REFERENCE.fullmatch(text)
    join = _JOIN.fullmatch(text) if scoped_event is None else scoped_event["join"]
    event = scoped_event or join or _EVENT.fullmatch(text)
    slot = _SLOT.fullmatch(text)
    if not event and not slot and not dates:
        return None
    if not calendar_enabled:
        return OfficeNoticeOutcome("当前无法读取本人日历。", ref, ok=False), None
    if dates:
        start, end = dates
        proposal = checkpoint_fixed_tool(execution.checkpoint, VIDEO_LIST,
                                         {"start_date": start.isoformat(), "end_date": end.isoformat()})
        return _read_calendar(conn, lease, execution, proposal, oauth=oauth, reader=calendar_actor,
                              stream=stream, question_cipher=question_cipher)
    if event:
        list_kind = None
        if scoped_event:
            list_kind = "video" if scoped_event["video"] else "calendar"
            if scoped_event["index"] is None:
                return OfficeNoticeOutcome("请告诉我想查看列表中的第几场会议或第几条日程。", ref, ok=False), None
        pos = _position(event)
        context = read_calendar_context(conn, lease, execution.principal, ref, cipher,
                                        for_display=True, list_kind=list_kind)
        refs = context.get("displayed_refs", ()) if context else ()
        if pos > len(refs) or pos > 10:
            return OfficeNoticeOutcome("没有对应的日程编号，请先查询日程。", ref, ok=False), None
        checkpoint_fixed_tool(execution.checkpoint, VIDEO_JOIN if join else CALENDAR_DETAIL, {"position": pos})
        detail = checkpoint_observation(
            conn, lease, execution.principal, question_cipher, ref, 1,
            lambda: read_event_detail(conn, oauth, lease, refs[pos - 1], pilot_actor=calendar_actor, expected_ref=ref,
                                      include_join=bool(join)),
            encode=lambda data: {"event": refs[pos - 1], "detail": data, "join": bool(join)},
            decode=lambda saved: saved["detail"] if (
                saved.get("event") == refs[pos - 1] and saved.get("join", False) == bool(join)
            ) else {"status": "unavailable"},
            failed=lambda status: {"status": status},
        )
        if detail["status"] != "ok":
            return OfficeNoticeOutcome("未能核实该场日程，请刷新日历或检查授权。", ref, ok=False), None
        if join:
            return OfficeNoticeOutcome(format_join(detail), ref), None
        names = "、".join(detail["names"]) or "未取得姓名"
        return OfficeNoticeOutcome(
            f"{detail['title']}（{detail['time']}）\n地点：{detail['location'] or '未取得'}"
            f"\n可见参会人（最多十条，可能不完整）：{names}", ref), None

    day = now.date() + timedelta(days=("今天", "明天", "后天").index(slot[1]))
    hours = {None: (9, 18), "上午": (9, 12), "下午": (12, 18), "晚上": (18, 22)}[slot[2]]
    minutes = {"半小时": 30, "一小时": 60, "两小时": 120, None: 30}.get(slot[3])
    if minutes is None:
        minutes = int(slot[3][:-2])
    if not 1 <= minutes <= 540:
        return OfficeNoticeOutcome("请指定 1 到 540 分钟的时间段。", ref, ok=False), None
    start, end = [datetime.combine(day, time(hour), CALENDAR_ZONE) for hour in hours]
    proposal = checkpoint_fixed_tool(execution.checkpoint, CALENDAR_RANGE,
                                     {"start_date": day.isoformat(), "end_date": day.isoformat()})
    outcome, _ = _read_calendar(conn, lease, execution, proposal, oauth=oauth, reader=calendar_actor,
                                stream=stream, question_cipher=question_cipher)
    if outcome.result.status not in {"ok", "no_match"}:
        return OfficeNoticeOutcome("日历不可用或读取不完整，无法确认空档。", ref, ok=False), stream
    rounded = now.replace(second=0, microsecond=0)
    if rounded < now:
        rounded += timedelta(minutes=1)
    gaps = open_slots(outcome.result.events, max(start, rounded), end, minutes)
    windows = "、".join(f"{a:%H:%M}–{b:%H:%M}" for a, b in gaps) or "未找到符合条件的时段"
    return OfficeNoticeOutcome(f"{day} {start:%H:%M}–{end:%H:%M}（北京时间），本人主日历剩余时段中"
                               f"至少 {minutes} 分钟的空档（最多三段）：{windows}。", ref), stream
