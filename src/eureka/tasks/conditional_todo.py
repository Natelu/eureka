"""Look up unfinished todos only after confirming a free afternoon."""
from datetime import datetime, time, timedelta
import re

from eureka.agent.planner import CALENDAR_ZONE, PlanningFailed, parse_tool_proposal
from eureka.tasks.agent_model_steps import checkpoint_observation, take_followup
from eureka.tasks.todo_read_reply import format_todo_reply
from eureka.tools.todo_tools import TODO_LIST

_REQUEST = re.compile(r"(?:请|帮我)?(?:查(?:一下|看)?(?:我|本人)?(?:今天)?下午(?:的日程)?[，, ]*)?"
                      r"(?:如果|若)?(?:今天)?下午(?:没(?:有)?(?:安排|会|会议|日程)|有空|空闲)(?:的话)?[，, ]*"
                      r"(?:就|再|才)?(?:帮我)?(?:列(?:出|一下)?|查(?:一下|看)?)(?:我(?:的)?|本人(?:的)?)?未完成(?:的)?待办[。！!？?]?")


def is_conditional_todo(question):
    return _REQUEST.fullmatch(question.strip()) is not None


def afternoon_status(result, day):
    if result.status not in {"ok", "no_match", "partial"}:
        return result.status
    start = datetime.combine(day, time(12), CALENDAR_ZONE)
    end = datetime.combine(day + timedelta(days=1), time.min, CALENDAR_ZONE)
    for event in result.events:
        if isinstance(event.start, datetime) and isinstance(event.end, datetime):
            if event.start < end and event.end > start:
                return "busy"
        elif event.start <= day < event.end:
            return "busy"
    return "partial" if result.status == "partial" else "free"


def _fixed_todo_step(checkpoint):
    def dispatch():
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": TODO_LIST.name, "arguments": '{"status":"undone"}'},
        }]}}]}

    return checkpoint(dispatch, lambda body: parse_tool_proposal(body, {TODO_LIST.name: TODO_LIST.tool_id}))


def run_conditional_todo(conn, lease, principal, cipher, credential_ref, *, day, read_calendar, read_todos,
                         decide, on_todo):
    def observe(step, call):
        return checkpoint_observation(
            conn, lease, principal, cipher, credential_ref, step, call,
            encode=lambda value: value, decode=lambda saved: saved,
            failed=lambda status: {"status": status},
        )

    observation = observe(1, lambda: {"status": afternoon_status(read_calendar(), day), "day": day.isoformat()})
    status = observation["status"]
    if status == "busy":
        return "今天下午已有日程安排，本次未查询待办。", True
    if status != "free" or observation.get("day") != day.isoformat():
        return "无法确认今天下午是否空闲，本次未查询待办。", False
    checkpoint = take_followup(conn, lease, principal, cipher, credential_ref)
    try:
        proposal = (decide(checkpoint=checkpoint) if decide else _fixed_todo_step(checkpoint)) if checkpoint else None
    except PlanningFailed:
        proposal = None
    if proposal is None or proposal.tool_id != TODO_LIST.tool_id or proposal.todo_is_done is not False:
        return "今天下午没有日程安排，未能完成待办查询。", False

    def get_todo():
        on_todo()
        result = read_todos()
        ok = result.status in {"ok", "no_match", "partial"}
        return {"status": result.status, "reply": format_todo_reply(result, authorized=ok, is_done=False)}

    todo = observe(2, get_todo)
    if "reply" not in todo:
        return "今天下午没有日程安排，未能完成待办查询。", False
    return f"今天下午没有日程安排。\n\n{todo['reply']}", todo["status"] in {"ok", "no_match", "partial"}
