"""Unit tests for Option A: application-layer domain deferred tool loading (`enable_tools`)."""
from datetime import datetime
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import requests

from eureka.agent.loop_memory import LoopMemory
from eureka.agent.planner import ChatPlanner
from eureka.agent.tool_availability import (
    disclose_deferred_step0_tools,
    disclose_loop_followup_tools,
    disclose_private_tools,
    domain_guidance,
)
from eureka.identity.authorization import Principal
from eureka.tasks.model_tool_executors import ToolCapabilities
from eureka.tasks.pending_question import PendingQuestion
from eureka.tasks.request_context import RequestContext
from eureka.tools.ask_user_question import ASK_USER_QUESTION
from eureka.tools.domain_tools import (
    ENABLE_TOOLS_FUNCTION,
    ENABLE_TOOLS_TOOL,
    admitted_domains,
    enable_tools_tool,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _caps(**overrides) -> ToolCapabilities:
    defaults = dict(
        calendar_enabled=True,
        calendar_write_enabled=True,
        todo_read_enabled=True,
        todo_write_enabled=True,
        todo_manage_enabled=True,
        todo_mcp_enabled=False,
        dws_mcp_enabled=True,
        contact_search_enabled=True,
        group_search_enabled=True,
        group_messages_enabled=True,
        doc_search_enabled=True,
        meeting_invite_enabled=True,
        form_card_enabled=True,
    )
    defaults.update(overrides)
    return ToolCapabilities(**defaults)


def _dm_ctx(question: str) -> RequestContext:
    principal = Principal("T", "I", "user-A")
    lease = SimpleNamespace(
        tenant="T", installation="I", task_id=uuid4(),
        actor="user-A", conversation="dm-A", kind="private", bot_user_ref="bot-1",
    )
    return RequestContext.from_private(
        lease, principal, question, received_at=datetime(2026, 12, 16, 10, 0, tzinfo=SHANGHAI),
    )


def _streamed(payload: dict):
    text = json.dumps(payload, ensure_ascii=False)
    return Mock(
        status_code=200,
        headers={"content-type": "application/json"},
        text=text,
        iter_content=Mock(side_effect=lambda **_: iter([text.encode("utf-8")])),
        json=Mock(return_value=payload),
        close=Mock(),
    )


def test_from_env_enables_deferred_tools_by_default_and_respects_kill_switch(monkeypatch):
    monkeypatch.setenv("MODEL_CHAT_COMPLETIONS_URL", "https://model.invalid/v1/chat/completions")
    monkeypatch.setenv("MODEL_NAME", "test-model")
    monkeypatch.setenv("MODEL_API_KEY", "test-key")
    monkeypatch.delenv("EUREKA_DEFERRED_TOOLS_ENABLED", raising=False)
    assert ChatPlanner.from_env().deferred_tools is True

    monkeypatch.setenv("EUREKA_DEFERRED_TOOLS_ENABLED", "0")
    assert ChatPlanner.from_env().deferred_tools is False


def test_admitted_domains_and_enable_tools_validation():
    full = _caps()
    assert admitted_domains(full) == ("calendar", "todo", "messages", "docs", "contacts", "write_progress")

    cal_only = _caps(
        calendar_enabled=True, calendar_write_enabled=False,
        todo_read_enabled=False, todo_write_enabled=False, todo_manage_enabled=False,
        dws_mcp_enabled=False, contact_search_enabled=False, group_search_enabled=False,
        group_messages_enabled=False, doc_search_enabled=False, meeting_invite_enabled=False,
    )
    assert admitted_domains(cal_only) == ("calendar",)
    # Single-domain user skips the extra enable_tools hop.
    assert disclose_deferred_step0_tools(cal_only) is None

    # Multi-domain user gets only enable_tools + ask_user_question on Step 0.
    step0 = disclose_deferred_step0_tools(full)
    assert step0 is not None
    assert [t.name for t in step0] == [ENABLE_TOOLS_FUNCTION, "ask_user_question"]

    tool = enable_tools_tool(("messages", "calendar"))
    prop = tool.parse_arguments({"domains": ["messages", "calendar"]})
    assert prop.tool_id == ENABLE_TOOLS_TOOL and prop.enabled_domains == ("messages", "calendar")
    # Deduplicates repeated valid entries
    assert tool.parse_arguments({"domains": ["messages", "messages"]}).enabled_domains == ("messages",)

    for bad in (
        {},
        {"domains": []},
        {"domains": ["docs"]},
        {"domains": ["messages", "calendar", "todo"]},
        {"domains": ["messages"], "extra": 1},
    ):
        with pytest.raises(ValueError):
            tool.parse_arguments(bad)


def test_step0_deferred_prompt_slims_schema_dramatically(monkeypatch):
    caps = _caps()
    ctx = _dm_ctx("看看测试群今天聊了什么")
    captured = {}

    def fake_post(url, *, json, **kwargs):
        captured["payload"] = json
        return _streamed({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": ENABLE_TOOLS_FUNCTION, "arguments": '{"domains":["messages"],"objectives":[{"kind":"messages"}]}'},
        }]}}]})

    monkeypatch.setattr(requests, "post", fake_post)
    deferred_planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "k", deferred_tools=True)
    decision = deferred_planner.decide(ctx, caps=caps)
    assert decision.kind == "CALL_TOOL"
    assert decision.tool_id == ENABLE_TOOLS_TOOL
    assert decision.proposal.enabled_domains == ("messages",)
    assert [t["function"]["name"] for t in captured["payload"]["tools"]] == [ENABLE_TOOLS_FUNCTION, "ask_user_question"]

    # Compare raw serialized size against eager Step-0 schema dump.
    deferred_bytes = len(json.dumps(captured["payload"]["tools"], ensure_ascii=False))
    eager_bytes = len(json.dumps([t.function_schema() for t in disclose_private_tools(**caps.to_planner_kwargs())], ensure_ascii=False))
    assert deferred_bytes * 4 < eager_bytes


def test_domain_scoped_followup_disclosure_isolates_unrelated_tools():
    caps = _caps()

    # Only 'messages' unlocked: NO calendar, todo, docs, contacts, or read_write_progress!
    msg_tools = disclose_loop_followup_tools(
        caps, unlocked_domains=["messages"], allow_enable_tools=True,
    )
    msg_names = {t.name for t in msg_tools}
    assert {"search_visible_groups", "search_group_messages", "check_my_chat_inbox",
            "ask_user_question", ENABLE_TOOLS_FUNCTION} == msg_names
    assert "read_write_progress" not in msg_names
    assert "propose_my_calendar_event" not in msg_names
    assert "propose_my_todo" not in msg_names

    # Remaining enable_tools enum excludes already-unlocked 'messages'.
    enable_tool = next(t for t in msg_tools if t.name == ENABLE_TOOLS_FUNCTION)
    remaining_enum = enable_tool.parameters["properties"]["domains"]["items"]["enum"]
    assert "messages" not in remaining_enum
    assert set(remaining_enum) == {"calendar", "todo", "docs", "contacts", "write_progress"}

    # Domain guidance only includes messages guidance, not calendar/todo/write_progress rules.
    hint = domain_guidance(["messages"], caps)
    assert "search_visible_groups" in hint
    assert "read_write_progress" not in hint
    assert "propose_my_calendar_event" not in hint

    # Explicitly unlocking 'write_progress' exposes read_write_progress cleanly.
    prog_tools = disclose_loop_followup_tools(
        caps, unlocked_domains=["write_progress"], allow_enable_tools=True,
    )
    assert "read_write_progress" in {t.name for t in prog_tools}


def test_resume_question_preserves_unlocked_domains_and_legacy_loop_memory(monkeypatch):
    caps = _caps()
    # Legacy snapshot without `unlocked_domains` restores cleanly.
    legacy = LoopMemory.restore({
        "facts": {"today_beijing": "2026-12-16"},
        "groups": {},
        "docs": [],
        "contacts": {},
        "remaining": 5,
        "permissions": list(sorted(k for k, v in caps.to_planner_kwargs().items() if v)),
    }, caps)
    assert legacy.unlocked_domains == []

    # Resuming with unlocked_domains=['calendar'] exposes ONLY calendar + ask + enable_tools(remaining).
    memory = LoopMemory(
        unlocked_domains=["calendar"],
        permissions=tuple(sorted(k for k, v in caps.to_planner_kwargs().items() if v)),
    )
    asked = ASK_USER_QUESTION.parse_arguments({"questions": [{"question": "几点开会？"}]}).user_questions
    now = datetime(2026, 12, 16, 10, 0, tzinfo=SHANGHAI)
    pending = PendingQuestion.start("明天约会", now, "task-1", asked, business_tool="agent")
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "k", deferred_tools=True)
    seen_tools = []

    def fake_select(payload, rules, tools, *, phase):
        seen_tools.extend(t.name for t in tools)
        return {"choices": [{"finish_reason": "stop", "message": {"content": "CANCEL"}}]}

    monkeypatch.setattr(planner, "_request_selection", fake_select)
    dec = planner.decide(_dm_ctx("取消"), caps=caps, pending_question=pending, loop_memory=memory)
    assert dec.reason == "CANCEL"
    assert set(seen_tools) == {
        "list_my_calendar_events", "propose_my_calendar_event", "manage_my_calendar_events",
        "ask_user_question", ENABLE_TOOLS_FUNCTION,
    }
    assert "read_write_progress" not in seen_tools and "propose_my_todo" not in seen_tools

    # Resuming when Step 0 asked a question BEFORE unlocking any domain exposes only enable_tools + ask_user_question.
    seen_tools.clear()
    dec2 = planner.decide(_dm_ctx("取消"), caps=caps, pending_question=pending, loop_memory=legacy)
    assert dec2.reason == "CANCEL"
    assert seen_tools == [ENABLE_TOOLS_FUNCTION, "ask_user_question"]


def test_chat_planner_disable_thinking_env_and_request_payload(monkeypatch):
    from unittest.mock import Mock
    import json as _json

    monkeypatch.setenv("MODEL_CHAT_COMPLETIONS_URL", "https://model.invalid/v1/chat/completions")
    monkeypatch.setenv("MODEL_NAME", "DeepSeek-V4.1-Flash-1017")
    monkeypatch.setenv("MODEL_API_KEY", "fixture-key")
    monkeypatch.delenv("EUREKA_MODEL_DISABLE_THINKING", raising=False)
    assert ChatPlanner.from_env().disable_thinking is False

    monkeypatch.setenv("EUREKA_MODEL_DISABLE_THINKING", "1")
    planner = ChatPlanner.from_env()
    assert planner.disable_thinking is True

    captured = []
    body = _json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}).encode("utf-8")

    def fake_post(url, *, json, **kwargs):
        captured.append(json)
        return Mock(
            status_code=200,
            headers={"Content-Length": str(len(body))},
            iter_content=Mock(return_value=iter([body])),
            close=Mock(),
        )

    monkeypatch.setattr("eureka.agent.planner.requests.post", fake_post)
    planner._request_selection("你好", "system", [])
    assert captured[-1]["chat_template_kwargs"] == {"enable_thinking": False}

    planner_default = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "k", disable_thinking=False)
    planner_default._request_selection("你好", "system", [])
    assert "chat_template_kwargs" not in captured[-1]



@pytest.mark.parametrize(("goal", "wrong", "reason"), [
    ({"kind": "todo_write", "action": "create", "audience": "self", "due_times": ["2027-01-02T18:00:00+08:00"]},
     ("propose_my_todo", {"subject": "周报"}), "wrong_due_time"),
    ({"kind": "todo_write", "action": "create", "audience": "self", "quantity": 2,
      "due_times": [None, "2027-01-02T18:00:00+08:00"]},
     ("propose_my_todo_batch", {"items": [{"subject": "周报"}, {"subject": "月报"}]}), "wrong_due_time"),
    ({"kind": "todo_write", "action": "create", "audience": "named", "targets": ["张三"]},
     ("propose_my_todo", {"subject": "周报"}), "wrong_audience"),
    ({"kind": "todo_write", "action": "create", "audience": "named", "targets": ["张三"]},
     ("propose_assigned_todo", {"subject": "周报", "executor_names": ["李四"]}), "wrong_recipients"),
    ({"kind": "calendar_write", "action": "create", "audience": "named", "targets": ["张三"]},
     ("propose_my_calendar_event", {"summary": "周报", "is_all_day": False,
      "start_at": "2027-01-01T10:00:00+08:00", "end_at": "2027-01-01T11:00:00+08:00"}), "wrong_audience"),
    ({"kind": "todo_write", "action": "create", "audience": "self", "quantity": 2},
     ("propose_my_todo", {"subject": "周报"}), "wrong_quantity"),
    ({"kind": "todo_write", "action": "delete"},
     ("propose_my_todo", {"subject": "周报"}), "wrong_action"),
    ({"kind": "calendar", "start_date": "2026-12-17", "end_date": "2026-12-17"},
     ("list_my_calendar_events", {"start_date": "2026-12-18", "end_date": "2026-12-18"}), "wrong_date_range"),
    ({"kind": "document", "requires": ["document_search"]},
     ("list_my_todos", {"status": "undone"}), "wrong_tool"),
])
def test_goal_mismatch_is_repaired_before_checkpoint(monkeypatch, goal, wrong, reason):
    from eureka.agent.planner import DecisionContext
    from eureka.tasks.goal_controller import register_plan

    def call(name, args):
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": name, "arguments": json.dumps(args)},
        }]}}]}

    caps = _caps()
    memory = LoopMemory()
    enable = enable_tools_tool(admitted_domains(caps))
    register_plan(memory, enable.parse_arguments({"domains": ["todo", "calendar"], "objectives": [goal]}))
    register_plan(memory, enable.parse_arguments({"domains": ["docs"], "objectives": [{"kind": "todos"}]}))
    assert memory.facts["objectives"] == [goal["kind"]]
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", deferred_tools=True)
    correction = (("propose_assigned_todo", {"subject": "周报", "executor_names": ["张三"]})
                  if goal.get("targets") and goal["kind"] == "todo_write"
                  else ("ask_user_question", {"questions": [{"question": "请补充所需信息"}]}))
    model = Mock(side_effect=[call(*wrong), call(*correction)])
    monkeypatch.setattr(planner, "_request_selection", model)
    saved = []

    def checkpoint(dispatch, parse):
        decision = parse(dispatch())
        saved.append(decision)
        return decision

    tools = disclose_loop_followup_tools(caps, verified_group_count=0, allow_writes=True, allow_clarify=True)
    decision = planner.select_read_tool(DecisionContext("测试", memory.project()), tools,
                                        checkpoint=checkpoint, completion_goal="测试", allow_actions=True,
                                        require_exact_tool=False, now=_dm_ctx("测试").received_at)
    assert saved == [decision] and model.call_count == 2
    retry = model.call_args_list[1]
    assert retry.kwargs["phase"] == "repair_tool"
    report = json.loads(retry.args[1].split("Validation report: ")[-1])
    assert report["errors"][0]["reason"] == reason
    assert "张三" not in str(report) and "李四" not in str(report)
    if correction[0] == "propose_assigned_todo":
        assert decision.todo_executor_names == ("张三",)
    else:
        assert decision.user_questions




def test_todo_plan_requires_one_deadline_decision_per_item():
    from eureka.agent.planner import InvalidToolProposal, _guard_goal

    enable = enable_tools_tool(admitted_domains(_caps()))
    goal = {"kind": "todo_write", "action": "create", "audience": "self"}
    def plan(item):
        return enable.parse_arguments({"domains": ["todo"], "objectives": [item]})

    body = {"choices": [{"message": {"tool_calls": [{"function": {"name": "enable_tools"}}]}}]}
    with pytest.raises(InvalidToolProposal) as error:
        _guard_goal(plan(goal), {}, None, body)
    assert error.value.detail == "missing_due_times"
    for invalid in ([], [None, None], ["not-a-time"], [False]):
        with pytest.raises(ValueError):
            plan(dict(goal, due_times=invalid))
    _guard_goal(plan(dict(goal, due_times=[None])), {}, None, body)


def test_prerequisite_read_is_not_evidence_for_post_write_goal():
    from eureka.agent.goal_policy import goal_conflict, next_objective
    from eureka.tasks.goal_controller import register_plan
    from eureka.tools.calendar_tools import CALENDAR_RANGE
    from eureka.tools.todo_tools import TODO_PROPOSE

    memory = LoopMemory()
    enable = enable_tools_tool(("todo", "calendar"))
    first = {"kind": "todo_write", "action": "create", "audience": "self", "requires": ["calendar"]}
    register_plan(memory, enable.parse_arguments({
        "domains": ["todo", "calendar"], "objectives": [first, {"kind": "calendar"}],
    }))
    read = CALENDAR_RANGE.parse_arguments({"start_date": "2026-12-17", "end_date": "2026-12-17"})
    assert goal_conflict(read, memory.facts, read.start_date) is None
    memory.remember_read(2, "calendar", "O1:key", "fixture", "prerequisite")
    memory.facts["verified_writes"] = [{"kind": "todo_write", "step": -1}]
    facts = {**memory.project(), "goal_evidence": memory.evidence()}
    assert next_objective(facts)[0] == "O2"
    assert goal_conflict(TODO_PROPOSE.parse_arguments({"subject": "测试"}), facts, read.start_date)["reason"] == "wrong_tool"
    assert goal_conflict(read, facts, read.start_date) is None
    with pytest.raises(ValueError):
        enable.parse_arguments({"domains": ["todo"], "objectives": [{**first, "requires": ["calendar_write"]}]})

