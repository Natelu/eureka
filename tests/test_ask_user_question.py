"""Synthetic model decisions for the generic interaction contract and calendar adapter."""
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from eureka.agent.planner import CALENDAR_ZONE, ChatPlanner, PlanningFailed
from eureka.tasks.pending_question import PendingQuestion
from eureka.tasks.request_context import RequestContext
from eureka.tools.ask_user_question import ASK, ASK_USER_QUESTION, ask_user_question
from eureka.tools.calendar_tools import CALENDAR_PROPOSE_TOOL
from eureka.tools.calendar_tools import CALENDAR_PROPOSE_FUNCTION
from eureka.identity.authorization import Principal

NOW = datetime(2026, 12, 15, 10, tzinfo=CALENDAR_ZONE)
CAPS = SimpleNamespace(calendar_write_enabled=True, meeting_invite_enabled=True)
ARGS = {"summary": "评审", "start_at": "2026-12-16T14:00:00+08:00", "end_at": "2026-12-16T15:00:00+08:00"}


def ask(*questions, tool=ASK_USER_QUESTION):
    return tool.parse_arguments({"known": [{"label": "主题", "value": "评审"}],
                                 "questions": list(questions)}).user_questions


def response(name, args):
    return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function", "function": {"name": name, "arguments": json.dumps(args)}
    }]}}]}


def resume(monkeypatch, result, *, answer="下午两点", caps=CAPS, asked=None):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture")
    ctx = RequestContext(Principal("T", "I", "A"), "dm", "private", answer, received_at=NOW)
    pending = PendingQuestion.start("明天和小李评审一小时", NOW, "task", asked or ask({"question": "几点合适？"}),
                                    business_tool=CALENDAR_PROPOSE_TOOL)

    def select(payload, instruction, tools, *, phase):
        data = json.loads(payload)
        assert data["request"] == pending.goal and data["current"]["answer"] == answer
        assert data["current"]["call_id"] == "task" and data["current"]["tool"] == ASK
        assert data["current"]["known"] == {"主题": "评审"}
        assert phase == "resume_question" and [t.name for t in tools] == [CALENDAR_PROPOSE_FUNCTION, ASK]
        return result

    monkeypatch.setattr(planner, "_request_selection", select)
    return planner.decide(ctx, caps=caps, pending_question=pending)


def test_dynamic_question_count_answers_and_history():
    first = ask({"question": "安排在哪一天？"}, {"question": "谁来参加？"})
    assert "安排在哪一天？" in first.render() and "谁来参加？" in first.render()
    assert first.selection("A") is None
    next_ask = ask({"question": "怎么开？", "options": ["线上", "线下"]})
    original = PendingQuestion.start("约人", NOW, "first", first, business_tool="example")
    latest = original.advance("明天，改成小陈参加", NOW + timedelta(minutes=1), "second", next_ask)
    assert latest.expires_at == original.expires_at and latest.evidence_key != original.evidence_key
    current = latest.context("B", NOW + timedelta(minutes=2))
    assert current["history"][0]["answer"] == "明天，改成小陈参加"
    assert current["current"]["selected"] == [{"label": "线下", "ref": None}]
    assert "小陈" not in repr(latest) and "评审" not in repr(first)


def test_candidates_are_bound_to_trusted_choices():
    candidates = {"1": "同名甲（研发）", "2": "同名甲（测试）"}
    tool = ask_user_question(candidates=candidates)
    candidates["1"] = "伪造"
    asked = ask({"question": "选择人员", "candidate_refs": ["2", "1"], "multi_select": True}, tool=tool)
    assert "伪造" not in asked.render()
    assert [s["ref"] for s in asked.selection("A，B")] == ["2", "1"]
    assert asked.selection("C") is None and asked.selection("A,A") is None
    for bad in ({"candidate_refs": ["3"]}, {"options": ["捏造人员"]}, {"candidate_refs": ["1", "1"]}):
        with pytest.raises(ValueError):
            ask({"question": "选择人员", **bad}, tool=tool)
    with pytest.raises(ValueError):
        ask({"question": "选择人员", "options": ["虚构"]}, tool=ask_user_question(candidates={}))


@pytest.mark.parametrize("args", [
    {}, {"questions": []}, {"questions": [{}]}, {"questions": [{"question": " "} ]},
    {"questions": [{"question": "x", "candidate_refs": ["unknown"]}]},
    {"questions": [{"question": "x", "options": ["y", "y"]}]},
    {"questions": [{"question": "x", "multi_select": "false"}]},
    {"questions": [{"question": "x", "source_group": "other"}]},
    {"questions": [{"question": "x"}], "credential_ref": "other"},
    {"questions": [{"question": "x"}], "known": [{"label": "person", "value": "x\ny"}]},
    {"questions": [{"question": str(i)} for i in range(7)]},
    {"questions": [{"question": "x"}, {"question": "x"}]},
])
def test_reject_invalid_interactions(args):
    with pytest.raises(ValueError):
        ASK_USER_QUESTION.parse_arguments(args)


@pytest.mark.parametrize("control", ["CANCEL", "NEW_REQUEST"])
def test_stop_without_dispatch(monkeypatch, control):
    decision = resume(monkeypatch, {"choices": [{"finish_reason": "stop", "message": {"content": control}}]})
    assert decision.reason == control and decision.proposal is None


def test_resume_to_question_or_existing_tool(monkeypatch):
    more = resume(monkeypatch, response(ASK, {"questions": [{"question": "需要哪些设备？"}]}))
    assert more.kind == "CLARIFY" and "需要哪些设备" in more.proposal.user_questions.render()
    decision = resume(monkeypatch, response(CALENDAR_PROPOSE_FUNCTION, {**ARGS, "attendee_names": ["小李"]}))
    assert decision.kind == "PROPOSE_WRITE" and decision.proposal.calendar_attendee_names == ("小李",)
    with pytest.raises(PlanningFailed):
        resume(monkeypatch, response(CALENDAR_PROPOSE_FUNCTION, ARGS),
               caps=SimpleNamespace(calendar_write_enabled=False))


@pytest.mark.parametrize("name, args", [
    ("propose_my_todo", {"subject": "other"}), ("manage_my_calendar_events", {}),
    (CALENDAR_PROPOSE_FUNCTION, {**ARGS, "attendee_names": ["虚构同事"]}),
    (CALENDAR_PROPOSE_FUNCTION, {**ARGS, "source_group": "other"}),
    (CALENDAR_PROPOSE_FUNCTION, {**ARGS, "end_at": ARGS["start_at"]}),
    (CALENDAR_PROPOSE_FUNCTION, {**ARGS, "start_at": "2026-12-14T10:00:00+08:00"}),
    (CALENDAR_PROPOSE_FUNCTION, {"events": [ARGS, ARGS]}),
])
def test_never_expand_allowed_action_or_people(monkeypatch, name, args):
    with pytest.raises(PlanningFailed):
        resume(monkeypatch, response(name, args))


def test_end_time_option_binds_end_instead_of_start(monkeypatch):
    asked = ask({"question": "何时结束？", "parameter": "end_at", "options": ["14:30", "15:00"]})
    assert resume(monkeypatch, response(CALENDAR_PROPOSE_FUNCTION, ARGS), answer="B", asked=asked).kind == "PROPOSE_WRITE"
    with pytest.raises(PlanningFailed):
        resume(monkeypatch, response(CALENDAR_PROPOSE_FUNCTION, ARGS), answer="A", asked=asked)


def test_loop_memory_bind_allows_preference_options_and_narrows_docs():
    from eureka.agent.loop_memory import LoopMemory

    memory = LoopMemory()
    memory.record_group("cid-1", "测试群")
    memory.docs.extend([["node-1", "周报"], ["node-2", "评审方案"]])
    bound_tool = memory.bind([ASK_USER_QUESTION])[0]

    # Non-entity preference options are allowed even when verified candidates exist
    time_q = ask({"question": "几点开会？", "parameter": "start_at", "options": ["14:00", "15:00"]}, tool=bound_tool)
    assert time_q.questions[0]["options"] == ["14:00", "15:00"]

    # Entity parameters still forbid fabricated options while allowing verified candidate_refs
    with pytest.raises(ValueError):
        ask({"question": "找哪位？", "parameter": "attendee_names", "options": ["虚构同事"]}, tool=bound_tool)
    with pytest.raises(ValueError):
        ask({"question": "选哪个？", "candidate_refs": ["D1"], "options": ["14:00"]}, tool=bound_tool)

    doc_q = ask({"question": "查看哪份文档？", "candidate_refs": ["D1", "D2"]}, tool=bound_tool)
    memory.select(doc_q, "B")
    assert memory.docs == [["node-2", "评审方案"]]
    assert memory.facts["selected_candidates"] == ["D2"]
