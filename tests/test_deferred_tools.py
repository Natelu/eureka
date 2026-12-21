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


def test_from_env_defaults_to_runtime_and_preserves_explicit_legacy_modes(monkeypatch):
    monkeypatch.setenv("MODEL_CHAT_COMPLETIONS_URL", "https://model.invalid/v1/chat/completions")
    monkeypatch.setenv("MODEL_NAME", "test-model")
    monkeypatch.setenv("MODEL_API_KEY", "test-key")
    monkeypatch.delenv("EUREKA_DEFERRED_TOOLS_ENABLED", raising=False)
    assert ChatPlanner.from_env().runtime_turns is True
    assert ChatPlanner.from_env().deferred_tools is False
    monkeypatch.setenv("EUREKA_DEFERRED_TOOLS_ENABLED", "1")
    assert ChatPlanner.from_env().runtime_turns is False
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
        "list_my_calendar_events", "list_my_video_meetings", "get_my_video_meeting_join_info",
        "propose_my_calendar_event", "manage_my_calendar_events",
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



def test_runtime_initial_read_uses_exact_admitted_snapshot(monkeypatch):
    from eureka.agent.planner import ModelCallFailed

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", runtime_turns=True)
    ctx = _dm_ctx("我今天有什么日程？")
    captured = []

    def fake_post(url, *, json, **kwargs):
        captured.append(json)
        return _streamed({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": "list_my_calendar_events",
                "arguments": '{"start_date":"2026-12-16","end_date":"2026-12-16"}'},
        }]}}]})

    monkeypatch.setattr(requests, "post", fake_post)
    single = _caps(group_search_enabled=False, group_messages_enabled=False, contact_search_enabled=False,
                   todo_read_enabled=False, todo_write_enabled=False, doc_search_enabled=False)
    decision = planner.decide(ctx, caps=single)
    assert decision.kind == "CALL_TOOL" and len(captured) == 1
    names = {item["function"]["name"] for item in captured[0]["tools"]}
    assert {"list_my_calendar_events", "propose_my_calendar_event", "manage_my_calendar_events", "plan_task", "ask_user_question"} <= names
    assert "enable_tools" not in names and "list_my_video_meetings" not in names
    with pytest.raises(ModelCallFailed):
        planner.decide(ctx, caps=_caps(calendar_enabled=False))
    assert len(captured) == 4
    assert "invalid_or_unavailable_call" in captured[-1]["messages"][0]["content"]


def test_runtime_registry_keeps_goal_evidence_and_variant_scoped():
    from eureka.agent.turn import assemble_turn
    from eureka.tasks.goal_controller import register_plan

    caps = _caps()
    first = assemble_turn(caps, {}, initial=True)
    plan = next(t for t in first.tools if t.name == "plan_task")
    memory = LoopMemory()
    register_plan(memory, plan.parse_arguments({"objectives": [
        {"kind": "calendar_today"},
        {"kind": "todo_write", "action": "create", "audience": "self",
         "due_times": [None], "requires": ["messages"]},
    ]}))

    def names():
        return {t.name for t in assemble_turn(caps, memory.facts, group_count=1).tools}

    assert names() == {"list_my_calendar_events", "ask_user_question"}
    memory.facts.update(goal_evidence={"1": "calendar"}, read_scopes={"1": "calendar_today"},
                        prerequisite_evidence={"O1": ["messages"]})
    assert "propose_my_todo" not in names()
    tools = {t.name: t for t in assemble_turn(caps, memory.facts, group_count=1).tools}
    assert "group_name" not in tools["read_group_messages"].parameters["properties"]
    memory.facts["prerequisite_evidence"]["O2"] = ["messages"]
    assert "propose_my_todo" in names() and "manage_my_todos" not in names()
    memory.facts["goal_evidence"]["-2"] = "todo_write"
    assert names() == {"ask_user_question"}


def _catalog(tools):
    search = tools.get("tool_search")
    return set(search.parameters["properties"]["name"]["enum"]) if search else set()


def test_read_discovery_preserves_objectives_and_rechecks_context():
    from eureka.agent.turn import assemble_turn

    def available(facts, caps=None, **context):
        return {t.name: t for t in assemble_turn(caps or _caps(), facts, initial=True, **context).tools}

    first = available({})
    expected = {"search_org_contacts", "search_visible_groups", "search_my_docs",
                "read_my_doc_content", "check_my_chat_inbox", "read_write_progress"}
    assert expected <= _catalog(first) and not expected.intersection(first)
    assert "read_group_detail" not in _catalog(first)
    assert "read_group_detail" in _catalog(available({}, group_count=1))
    facts = {"discovered_tools": ["check_my_chat_inbox", "search_my_docs"]}
    loaded = available(facts)
    assert not set(facts["discovered_tools"]).intersection(_catalog(loaded))
    assert "search_my_docs" in loaded and "read_my_doc_content" in _catalog(loaded)
    inbox = loaded["check_my_chat_inbox"]
    assert "remaining" in inbox.parameters["required"]
    assert inbox.parse_arguments({"kind": "unread", "remaining": ["todos_undone"]}).remaining_outcomes == (
        "todos_undone",
    )
    for scoped in (available(facts, _caps(doc_search_enabled=False)), available(facts, folder_searched=True)):
        assert not {"search_my_docs", "read_my_doc_content"}.intersection(set(scoped) | _catalog(scoped))


def test_runtime_rejects_unadmitted_plan_and_scoped_folder_expansion():
    from eureka.agent.turn import assemble_turn
    from eureka.tasks.read_registry import bind_read_handlers

    caps = _caps(todo_write_enabled=False, calendar_write_enabled=False)
    initial = assemble_turn(caps, {}, initial=True)
    plan = next(t for t in initial.tools if t.name == "plan_task")
    with pytest.raises(ValueError):
        plan.parse_arguments({"objectives": [{"kind": "todo_write", "action": "delete"}]})
    with pytest.raises(ValueError):
        bind_read_handlers({"external.write": lambda: None})
    turn = assemble_turn(caps, {"goal_evidence": {"1": "document_search"}}, folder_searched=True)
    names = {t.name for t in turn.tools}
    assert "ask_user_question" in names and "list_my_todos" in names
    catalog = _catalog({t.name: t for t in turn.tools})
    assert "search_org_contacts" in catalog
    assert not (names | catalog).intersection({"search_my_docs", "read_my_doc_content"})
    assert "document" not in next(t for t in turn.tools if t.name == "plan_task").parameters[
        "properties"]["objectives"]["items"]["properties"]["kind"]["enum"]


def test_runtime_message_summary_distinguishes_no_match_and_partial():
    from eureka.tasks.group_messages_reply import group_card_summary

    assert group_card_summary("ok", [], "已定位相关消息") == "未找到相关消息"
    assert group_card_summary("partial", True, "已定位相关消息") == "消息查询结果不完整"


def test_runtime_resume_and_after_write_use_first_unfinished_objective(monkeypatch):
    from eureka.agent.turn import assemble_turn
    from eureka.tasks.goal_controller import register_plan

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", runtime_turns=True)
    caps = _caps()
    memory = LoopMemory.restore(None, caps)
    plan = next(t for t in assemble_turn(caps, {}, initial=True).tools if t.name == "plan_task")
    register_plan(memory, plan.parse_arguments({"objectives": [
        {"kind": "todo_write", "action": "create", "audience": "self", "due_times": [None]},
        {"kind": "calendar_today"},
    ]}))
    ctx = _dm_ctx("取消")
    asked = ASK_USER_QUESTION.parse_arguments({"questions": [{"question": "待办内容？"}]}).user_questions
    pending = PendingQuestion.start("创建待办，然后看日程", ctx.received_at, "task-1", asked, business_tool="agent")
    snapshots = []

    def select(payload, rules, tools, *, phase):
        snapshots.append({t.name for t in tools})
        if phase == "after_write":
            return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function", "function": {"name": "list_my_calendar_events",
                    "arguments": '{"start_date":"2026-12-16","end_date":"2026-12-16"}'},
            }]}}]}
        return {"choices": [{"finish_reason": "stop", "message": {"content": "CANCEL"}}]}

    monkeypatch.setattr(planner, "_request_selection", select)
    assert planner.decide(ctx, caps=caps, pending_question=pending, loop_memory=memory).reason == "CANCEL"
    assert "propose_my_todo" in snapshots[0] and "list_my_calendar_events" not in snapshots[0]
    memory.facts["verified_writes"] = [{"step": -1, "kind": "todo_write"}]
    assert planner.after_write(ctx, pending, memory, caps, None).kind == "CALL_TOOL"
    assert snapshots[1] == {"list_my_calendar_events", "ask_user_question"}
    with pytest.raises(PermissionError):
        LoopMemory.restore(memory.snapshot(), _caps(todo_write_enabled=False))


def test_runtime_preserves_create_deadline_guard(monkeypatch):
    from eureka.agent.planner import ModelCallFailed

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", runtime_turns=True)
    bad = {"objectives": [{"kind": "todo_write", "action": "create", "audience": "self"}]}
    request = Mock(return_value={"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function", "function": {"name": "plan_task", "arguments": json.dumps(bad)},
    }]}}]})
    monkeypatch.setattr(planner, "_request_selection", request)
    with pytest.raises(ModelCallFailed):
        planner.decide(_dm_ctx("明天交报告"), caps=_caps())
    assert request.call_count == 3


def test_multi_domain_can_read_first_without_forcing_a_plan(monkeypatch):
    def call(name, **args):
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": name, "arguments": json.dumps(args)},
        }]}}]}

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", runtime_turns=True)
    model = Mock(return_value=call("list_my_calendar_events", start_date="2026-12-16",
                                   end_date="2026-12-16", remaining=["todos_undone"]))
    monkeypatch.setattr(planner, "_request_selection", model)
    saved = []

    def checkpoint(dispatch, parse):
        decision = parse(dispatch())
        saved.append(decision)
        return decision

    decision = planner.decide(_dm_ctx("先查我今天的日程，再列出我还没完成的待办。"), caps=_caps(),
                              checkpoint=checkpoint)
    names = {t.name for t in model.call_args.args[2]}
    assert names == {
        "ask_user_question",
        "list_my_calendar_events", "list_my_todos", "search_group_messages",
        "propose_my_calendar_event", "manage_my_calendar_events",
        "propose_my_todo", "manage_my_todos",
        "plan_task", "tool_search",
    }
    assert saved == [decision.proposal] and model.call_count == 1
    assert decision.proposal.remaining_outcomes == ("todos_undone",)


def test_deferred_catalog_is_request_scoped_and_never_unlocks_permissions():
    from eureka.agent.turn import assemble_turn

    def tools(caps, facts):
        return {t.name: t for t in assemble_turn(caps, facts).tools}

    initial = tools(_caps(), {})
    assert "propose_my_calendar_event" in initial and "manage_my_calendar_events" in initial
    assert "propose_my_todo" in initial and "manage_my_todos" in initial
    assert "propose_assigned_todo" not in initial and "search_my_docs" not in initial
    search = initial["tool_search"]
    proposal = search.parse_arguments({"name": "propose_assigned_todo"})
    with pytest.raises(ValueError):
        search.parse_arguments({"name": "arbitrary"})
    facts = {"discovered_tools": [proposal.discovered_tool]}
    loaded = tools(_caps(), facts)
    assert "propose_assigned_todo" in loaded and "search_my_docs" not in loaded
    assert "propose_assigned_todo" not in tools(_caps(todo_write_enabled=False), facts)
    reads = _catalog(tools(_caps(), {"objectives": ["calendar_today", "todos_undone"]}))
    assert "search_my_docs" in reads and not any(n.startswith(("manage_", "propose_")) for n in reads)


def test_duplicate_read_repaired_before_checkpoint_and_shared_limit(monkeypatch):
    from eureka.agent.runtime import DecisionContext
    from eureka.agent.planner import ModelCallFailed
    from eureka.agent.goal_policy import read_identity
    from eureka.tools.calendar_tools import CALENDAR_RANGE

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", runtime_turns=True)
    args = {"start_date": "2026-12-19", "end_date": "2026-12-19"}
    today = _dm_ctx("明天").received_at.date()
    key = read_identity(CALENDAR_RANGE.parse_arguments(args), today)[0]
    duplicate = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function", "function": {"name": CALENDAR_RANGE.name, "arguments": json.dumps(args)},
    }]}}]}
    stop = {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
    model = Mock(side_effect=[duplicate, stop, duplicate])
    monkeypatch.setattr(planner, "_request_selection", model)
    with pytest.raises(ModelCallFailed):
        planner.select_read_tool(DecisionContext("查明天", {"goal_evidence": {"1": "calendar"}}),
                                 [CALENDAR_RANGE], checkpoint=None, today=today, completed_reads={key},
                                 completion_goal="查明天")
    assert model.call_count == 3
    assert "repeated_action" in model.call_args_list[1].args[1]
    assert "remaining_or_missing" in model.call_args_list[2].args[1]
    assert key not in str(model.call_args_list)


def test_runtime_repairs_extraneous_read_fields_and_one_sided_date(monkeypatch):
    def response(first, second):
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": "plan_task",
                "arguments": json.dumps({"objectives": [first, second]})},
        }]}}]}

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", runtime_turns=True)
    model = Mock(side_effect=[
        response({"kind": "calendar_today", "start_date": "2026-12-16", "quantity": 1, "targets": ["private"]},
                 {"kind": "todos_undone", "quantity": 1, "targets": []}),
        response({"kind": "calendar", "start_date": "2026-12-16"}, {"kind": "todos_undone"}),
        response({"kind": "calendar_today"}, {"kind": "todos_undone"}),
    ])
    monkeypatch.setattr(planner, "_request_selection", model)
    result = planner.decide(_dm_ctx("先查今天日程，再列出没完成的待办"), caps=_caps())
    assert result.proposal.objectives == ("calendar_today", "todos_undone")
    feedback = model.call_args_list[1].args[1].split("Validation report: ")[1]
    assert "objectives[0].start_date" in feedback and "objectives[1].targets" in feedback
    assert "private" not in feedback and "2026-12-16" not in feedback
    assert "objectives[0].end_date" in model.call_args_list[2].args[1]


def test_direct_outcome_guards_do_not_grant_writes_on_partial_results():
    from eureka.agent.goal_policy import goal_conflict
    from eureka.agent.turn import assemble_turn
    from eureka.tools.todo_tools import TODO_LIST

    facts = {"objectives": ["calendar_today", "todos_undone", "todo_write"],
             "goal_evidence": {"1": "calendar"}, "read_scopes": {"1": "calendar_today"}}
    def tools():
        return {t.name: t for t in assemble_turn(_caps(), facts).tools}

    assert "list_my_todos" in tools()
    assert not any(n.startswith(("manage_", "propose_")) for n in set(tools()) | _catalog(tools()))
    assert goal_conflict(TODO_LIST.parse_arguments({"status": "all"}), facts, None)["reason"] == "wrong_todo_filter"
    assert goal_conflict(TODO_LIST.parse_arguments({"status": "undone"}), facts, None) is None
    facts["goal_evidence"]["2"] = "todos"
    facts["read_scopes"]["2"] = "todos_undone"
    assert "propose_my_todo" in tools() and "propose_assigned_todo" in _catalog(tools())
    facts["discovered_tools"] = ["propose_assigned_todo"]
    assert "propose_assigned_todo" in tools()
    facts["goal_evidence"].pop("1")
    assert "propose_my_todo" not in set(tools()) | _catalog(tools())


def test_goal_continuation_snapshot_projects_online_meeting_and_skips_last_planned_write():
    from types import SimpleNamespace
    from eureka.tasks import goal_continuation as gc
    from eureka.tasks.agent_outcomes import WriteHandoff
    from eureka.tasks.pending_question import PendingQuestion

    memory = LoopMemory(facts={
        "objectives": ["calendar_write"],
        "goal_plan": {"O1": {"kind": "calendar_write", "action": "update"}},
    })
    handoff = WriteHandoff(
        "calendar",
        json.dumps({"action": "update", "summary": "Eureka换卡验收", "online_meeting": True, "location": "会议室A"}),
        uuid4(),
        SimpleNamespace(actor="A"),
    )
    assert gc.needs_continuation(memory, handoff) is False

    unplanned = LoopMemory()
    assert gc.needs_continuation(unplanned, handoff) is True
    pending = PendingQuestion.start(
        "把明天的会议改成视频会议", datetime(2026, 12, 21, 15, 0, tzinfo=SHANGHAI), uuid4(), None, business_tool="agent",
    )
    snap = gc.snapshot(pending, unplanned, handoff)
    assert snap["action"]["online_meeting"] == "True"
    assert snap["action"]["location"] == "会议室A"
