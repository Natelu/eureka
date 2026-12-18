"""Resolve bounded read continuations. Never replay free text or previous permissions."""
from datetime import timedelta
import re

from eureka.agent.planner import CALENDAR_ZONE
from eureka.tasks.agent_calendar import CalendarReadOutcome, _read_calendar
from eureka.tasks.agent_outcomes import OfficeNoticeOutcome
from eureka.tasks.agent_runtime import checkpoint_fixed_tool
from eureka.tasks.agent_todo import TodoReadOutcome, execute_todo_read
from eureka.tasks.conversation_store import latest_delivered_turn
from eureka.tools.calendar_tools import CALENDAR_RANGE
from eureka.tools.todo_tools import FILTERED_TODOS
from eureka.tools.video_meetings import VIDEO_LIST

# Closed vocabulary: calendar descriptions, links, names and provider content never enter memory.
_PERIOD = r"昨天|今天|明天|后天|上周|本周|这周|下周"
_FOLLOW = re.compile(
    rf"(?:那|那么|换成|再查一下|再看一下|再查|再看)?(?P<period>{_PERIOD})(?:的)?(?:呢|怎么样|还有吗)?"
)
_WEEKDAY = re.compile(r"(?:那|再查|再看|换成)(上周|这周|本周|下周)([一二三四五六日天])(?:的)?(?:呢|有什么安排)?")
_TODO = re.compile(r"(?:那|只看|再查|换成)?(已完成|未完成|高优先级|逾期)(?:的)?呢")
_CLARIFY = "你想继续查日程、视频会议还是待办？请补充查询对象和时间。"


def summarize(result):
    """Project the effective read and outcome into a closed vocabulary."""
    if (isinstance(result, CalendarReadOutcome) and result.date_range
            and result.result.status in {"ok", "no_match", "partial"}):
        data = result.result
        return {"topic": "video" if data.video_only else "calendar",
                "dates": [day.isoformat() for day in result.date_range],
                "status": data.status, "count": len(data.events)}
    if isinstance(result, TodoReadOutcome) and result.result.status in {"ok", "no_match", "partial"}:
        return {"topic": "todo", "done": result.is_done, "due": result.due, "priority": result.priority,
                "status": result.result.status, "count": len(result.result.items)}
    return None


def _dates(period, today):
    if period.endswith("周"):
        monday = today - timedelta(days=today.weekday()) + timedelta(
            weeks={"上周": -1, "下周": 1}.get(period, 0))
        return monday, monday + timedelta(days=6)
    day = today + timedelta(days={"昨天": -1, "今天": 0, "明天": 1, "后天": 2}[period])
    return day, day


def _todo_args(turn, period, change):
    status = {True: "done", False: "undone", None: "all"}[turn["done"]]
    due, priority = turn["due"], turn["priority"]
    if period:
        due = {"今天": "today", "明天": "tomorrow", "后天": "after_tomorrow", "昨天": "yesterday",
               "本周": "week", "这周": "week", "下周": "next_week", "上周": "last_week"}[period]
    if change in ("已完成", "未完成"):
        status = "done" if change == "已完成" else "undone"
        if due == "overdue" and status == "done":
            return None
    elif change == "逾期":
        status, due = "undone", "overdue"
    elif change == "高优先级":
        priority = "high"
    return {"status": status, "due": due, "priority": priority}


def continue_read(conn, lease, execution, *, cipher, question_cipher, oauth, stream,
                  calendar_actor, todo_enabled, todo_actor, todo_mcp, dws_mcp):
    text = execution.question.strip().rstrip("？?。！!")
    period = _FOLLOW.fullmatch(text)
    change = _TODO.fullmatch(text)
    weekday = _WEEKDAY.fullmatch(text)
    if not (period or change or weekday):
        return None

    def notice(message=_CLARIFY):
        return OfficeNoticeOutcome(message, execution.credential_ref, ok=False), None

    turn = latest_delivered_turn(conn, lease, execution, cipher)
    if turn is None:
        return notice()
    if turn["topic"] == "todo":
        if not todo_enabled:
            return notice("当前无法查询本人待办。")
        if weekday:
            return notice("请指定今天、明天或整周等待办截止范围。")
        args = _todo_args(turn, period["period"] if period else None, change[1] if change else None)
        if args is None:
            return notice()
        proposal = checkpoint_fixed_tool(execution.checkpoint, FILTERED_TODOS, args)
        return execute_todo_read(conn, lease, execution, proposal, oauth=oauth, pilot_actor=todo_actor,
                                 todo_mcp=todo_mcp, dws_mcp=dws_mcp, enabled=True, stream=stream,
                                 question_cipher=question_cipher)
    if change or turn["topic"] not in ("calendar", "video"):
        return notice()
    if calendar_actor is None:
        return notice("当前无法读取本人日历。")
    today = execution.received_at.astimezone(CALENDAR_ZONE).date()
    tool = VIDEO_LIST if turn["topic"] == "video" else CALENDAR_RANGE
    if weekday:
        monday, _ = _dates(weekday[1], today)
        day = monday + timedelta(days="一二三四五六日".index(weekday[2].replace("天", "日")))
        dates = [day.isoformat()] * 2
    else:
        dates = [day.isoformat() for day in _dates(period["period"], today)]
    start, end = dates
    proposal = checkpoint_fixed_tool(execution.checkpoint, tool, {"start_date": start, "end_date": end})
    return _read_calendar(conn, lease, execution, proposal, oauth=oauth, reader=calendar_actor,
                          stream=stream, question_cipher=question_cipher)
