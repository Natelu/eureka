"""Look up unfinished todos only after confirming a free afternoon."""
from datetime import datetime, time, timedelta
from functools import partial
import re

from eureka.agent.planner import CALENDAR_ZONE, PlanningFailed
from eureka.agent.runtime import DecisionContext
from eureka.tasks.agent_model_steps import checkpoint_observation, take_followup
from eureka.tasks.agent_runtime import checkpoint_fixed_tool
from eureka.tasks.todo_read_reply import format_todo_reply
from eureka.tools.gateway import CALENDAR_RANGE_TOOL, CALENDAR_TODAY_TOOL, read_calendar_range, read_todo_list
from eureka.tools.todo_tools import TODO_LIST

_REQUEST = re.compile(r"(?:请|帮我)?(?:查(?:一下|看)?(?:我|本人)?(?:今天)?下午(?:的日程)?[，, ]*)?"
                      r"(?:如果|若)?(?:今天)?下午(?:没(?:有)?(?:安排|会|会议|日程)|有空|空闲)(?:的话)?[，, ]*"
                      r"(?:就|再|才)?(?:帮我)?(?:列(?:出|一下)?|查(?:一下|看)?)(?:我(?:的)?|本人(?:的)?)?未完成(?:的)?待办[。！!？?]?")


def is_conditional_todo(question):
    return _REQUEST.fullmatch(question.strip()) is not None


def execute_conditional_todo(conn, lease, execution, proposal, *, oauth, calendar_actor, todo_actor,
                             dws_mcp, question_cipher, planner, model_followup, stream):
    day = execution.received_at.astimezone(CALENDAR_ZONE).date()
    today_proposal = (proposal.tool_id == CALENDAR_TODAY_TOOL
                      or (proposal.tool_id == CALENDAR_RANGE_TOOL
                          and proposal.start_date == proposal.end_date == day))
    if not today_proposal:
        return "当前无法完成下午日程和待办的组合查询，请核对权限或分别查询两项。", False

    def calendar():
        return read_calendar_range(conn, oauth, lease, day, day, pilot_actor=calendar_actor,
                                   expected_ref=execution.credential_ref)

    def todos():
        return read_todo_list(conn, oauth, lease, is_done=False, pilot_actor=todo_actor, dws_mcp=dws_mcp,
                              expected_ref=execution.credential_ref)

    decide = partial(
        planner.select_read_tool, DecisionContext(execution.question, {"afternoon_calendar": "free"}), (TODO_LIST,),
        guidance="The afternoon calendar query is complete. If the request calls for unfinished todos under "
                 "this condition, call list_my_todos with status undone. Otherwise stop.",
        phase="todo_followup",
    ) if model_followup else None
    afternoon = "今天下午" if day == datetime.now(CALENDAR_ZONE).date() else f"{day.isoformat()} 下午"
    stream.start_step(f"核对{afternoon}的本人日历")
    return run_conditional_todo(
        conn, lease, execution.principal, question_cipher, execution.credential_ref, day=day, afternoon=afternoon,
        read_calendar=calendar, read_todos=todos, decide=decide,
        on_todo=lambda: stream.start_step("查询本人未完成待办"),
    )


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


def run_conditional_todo(conn, lease, principal, cipher, credential_ref, *, day, afternoon, read_calendar, read_todos,
                         decide, on_todo):
    def observe(step, call):
        return checkpoint_observation(
            conn, lease, principal, cipher, credential_ref, step, call,
            encode=lambda value: value, decode=lambda saved: saved,
            failed=lambda status: {"status": status},
        )

    observation = observe(1, lambda: {"status": afternoon_status(read_calendar(), day), "day": day.isoformat()})
    status = observation["status"] if observation.get("day") == day.isoformat() else "unavailable"
    if status == "busy":
        return f"{afternoon}已有日程安排，本次未查询待办。", True
    if status != "free":
        return f"无法确认{afternoon}是否空闲，本次未查询待办。", False
    checkpoint = take_followup(conn, lease, principal, cipher, credential_ref, model_dispatch=decide is not None)
    try:
        proposal = None
        if checkpoint:
            proposal = (decide(checkpoint=checkpoint) if decide
                        else checkpoint_fixed_tool(checkpoint, TODO_LIST, {"status": "undone"}))
    except PlanningFailed:
        proposal = None
    if proposal is None or proposal.tool_id != TODO_LIST.tool_id or proposal.todo_is_done is not False:
        return f"{afternoon}没有日程安排，未能完成待办查询。", False

    def get_todo():
        on_todo()
        result = read_todos()
        ok = result.status in {"ok", "no_match", "partial"}
        return {"status": result.status, "reply": format_todo_reply(result, authorized=ok, is_done=False)}

    todo = observe(2, get_todo)
    if "reply" not in todo:
        return f"{afternoon}没有日程安排，未能完成待办查询。", False
    return f"{afternoon}没有日程安排。\n\n{todo['reply']}", todo["status"] in {"ok", "no_match", "partial"}
