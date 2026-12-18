"""Narrow private read-only calendar scenes, using fixed Agent checkpoints."""
from datetime import date, datetime, time, timedelta
import re

from eureka.agent.planner import CALENDAR_ZONE, PlanningFailed
from eureka.tasks.agent_calendar import _read_calendar
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tasks.agent_outcomes import OfficeNoticeOutcome
from eureka.tasks.agent_runtime import checkpoint_fixed_tool
from eureka.tasks.calendar_context import read_calendar_context
from eureka.tools.calendar_tools import CALENDAR_RANGE
from eureka.tools.gateway_calendar import read_own_calendar_detail
from eureka.tools.proposals import ToolProposal

_PREFIX = r"(?:请)?(?:帮我)?(?:查一下|查看|看看|查询|看一下|找一下|找出|找)?"
_ORDINAL = r"第(?P<position>10|[1-9一二三四五六七八九十])"
_DETAIL = re.compile(
    _PREFIX + r"(?:(?:刚才|刚刚|上一条)(?:的)?(?:日程(?:列表)?[，,的 ]*)?)?"
    + _ORDINAL + r"(?:场|个|条)(?:会议|会|日程)的?"
    r"(?:详情|参会人(?:员)?|地点|在哪里|谁参加|有哪些人参加)"
)
_AVAILABILITY = re.compile(
    _PREFIX + r"(?P<day>今天|明天|后天)(?P<period>上午|下午|晚上)?(?:我)?"
    r"(?:有(?:没有|哪些|什么)?|的|哪段时间有)?(?:一个|一段)?"
    r"(?P<duration>半小时|一小时|两小时|[0-9]{1,3}分钟)?的?"
    r"(?:空闲时间(?:段)?|空档|空闲|空)(?:吗)?"
)
_DETAIL_TOOL = "workplace.calendar.displayed_event_detail"
_PERIODS = {None: (9, 18), "上午": (9, 12), "下午": (12, 18), "晚上": (18, 22)}
_DAY_OFFSETS = {"今天": 0, "明天": 1, "后天": 2}
_DURATIONS = {None: 30, "半小时": 30, "一小时": 60, "两小时": 120}


class CalendarSceneNotice(OfficeNoticeOutcome):
    """A stand-alone private result, never a model reference or marked-up provider instruction."""


def _scene(question):
    text = question.strip().rstrip("。？?")
    if match := _DETAIL.fullmatch(text):
        token = match["position"]
        return "detail", int(token) if token.isdecimal() else "零一二三四五六七八九十".index(token)
    if match := _AVAILABILITY.fullmatch(text):
        duration = match["duration"]
        minutes = _DURATIONS[duration] if duration in _DURATIONS else int(duration[:-2])
        return "availability", (_DAY_OFFSETS[match["day"]], _PERIODS[match["period"]], minutes)
    return None


def open_slots(events, start, end, minutes):
    """Subtract intervals from a half-open local window, failing closed on malformed data."""
    def local(value):
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.astimezone(CALENDAR_ZONE)
        if type(value) is date:
            return datetime.combine(value, time.min, CALENDAR_ZONE)
        raise ValueError("calendar boundary is not a local date or aware datetime")

    if start >= end:
        return []
    spans = []
    for event in events:
        if type(event.start) is not type(event.end):
            raise ValueError("inconsistent calendar boundaries")
        left, right = local(event.start), local(event.end)
        if left >= right:
            raise ValueError("empty calendar interval")
        if right > start and left < end:
            spans.append((max(start, left), min(end, right)))
    cursor, gaps = start, []
    for left, right in sorted(spans):
        if left > cursor:
            gaps.append((cursor, left))
        cursor = max(cursor, right)
    if cursor < end:
        gaps.append((cursor, end))
    return [(a, b) for a, b in gaps if b - a >= timedelta(minutes=minutes)][:3]


def _detail_checkpoint(checkpoint, position):
    def reject_legacy(_):
        raise PlanningFailed("displayed calendar detail requires its original fixed workflow")
    checkpoint(
        lambda: ToolProposal(_DETAIL_TOOL), reject_legacy,
        fixed_action={"tool_id": _DETAIL_TOOL, "arguments": {"position": position}},
    )


def read_calendar_scene(conn, lease, execution, *, oauth, cipher, question_cipher,
                        calendar_actor, calendar_enabled, stream):
    scene = _scene(execution.question)
    if scene is None:
        return None
    kind, parameters = scene
    ref = execution.credential_ref
    if not calendar_enabled:
        return CalendarSceneNotice("当前未获得本人主日历的读取权限。", ref, ok=False), None
    if kind == "detail":
        position = parameters
        _detail_checkpoint(execution.checkpoint, position)
        context = read_calendar_context(conn, lease, execution.principal, ref, cipher)
        refs = context.get("displayed_refs", ()) if context else ()
        if position > len(refs):
            return CalendarSceneNotice("没有可用的对应日程编号，请重新查询本人日程后再指定。", ref, ok=False), None
        target = refs[position - 1]
        if stream is not None:
            stream.start_step("核实所选的本人主日历日程")

        def observe():
            return read_own_calendar_detail(conn, oauth, lease, target, pilot_actor=calendar_actor, expected_ref=ref)

        detail = checkpoint_observation(
            conn, lease, execution.principal, question_cipher, ref, 1, observe,
            encode=lambda value: {"kind": "calendar_detail", "target": target, "detail": value},
            decode=lambda saved: saved["detail"] if (
                saved.get("kind") == "calendar_detail" and saved.get("target") == target
            ) else {"status": "unavailable"},
            failed=lambda status: {"status": status},
        )
        if detail["status"] != "ok":
            return CalendarSceneNotice("未能核实该场日程，请刷新日历或检查授权。", ref, ok=False), stream
        names = "、".join(detail["names"]) or "未取得姓名"
        return CalendarSceneNotice(
            f"{detail['title'] or '未命名日程'}（{detail['time']}，北京时间）\n"
            f"地点：{detail['location'] or '未取得'}\n可见参会人（最多十条，可能不完整）：{names}", ref,
        ), stream

    offset, hours, minutes = parameters
    if not 1 <= minutes <= 540:
        return CalendarSceneNotice("请指定 1 到 540 分钟的时段。", ref, ok=False), None
    now = execution.received_at.astimezone(CALENDAR_ZONE)
    day = now.date() + timedelta(days=offset)
    start, end = [datetime.combine(day, time(hour), CALENDAR_ZONE) for hour in hours]
    rounded = now.replace(second=0, microsecond=0)
    current = max(start, rounded if rounded == now else rounded + timedelta(minutes=1))
    if current >= end:
        return CalendarSceneNotice(f"{day} 的这个时段已结束（北京时间）。", ref), None
    proposal = checkpoint_fixed_tool(execution.checkpoint, CALENDAR_RANGE,
                                     {"start_date": day.isoformat(), "end_date": day.isoformat()})
    outcome, _ = _read_calendar(conn, lease, execution, proposal, oauth=oauth, reader=calendar_actor,
                                stream=stream, question_cipher=question_cipher)
    unavailable = CalendarSceneNotice("日历不可用或读取不完整，无法确认空档。", ref, ok=False)
    if outcome.result.status not in {"ok", "no_match"}:
        return unavailable, stream
    try:
        gaps = open_slots(outcome.result.events, current, end, minutes)
    except (ValueError, OverflowError):
        return unavailable, stream
    windows = "、".join(f"{a:%H:%M}–{b:%H:%M}" for a, b in gaps) or "未找到符合条件的时段"
    return CalendarSceneNotice(
        f"{day} {current:%H:%M}–{end:%H:%M}（北京时间），本人主日历内至少 {minutes} 分钟"
        f"的空档（最多三段）：{windows}。", ref,
    ), stream
