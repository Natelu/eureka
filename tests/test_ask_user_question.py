"""Synthetic model decisions for the generic interaction contract and calendar adapter."""
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from eureka.agent.planner import CALENDAR_ZONE, ChatPlanner, PastMeetingTimeError, PlanningFailed
from eureka.agent.planner import parse_private_reply
from eureka.tasks.pending_question import PENDING_QUESTION_TTL, PendingQuestion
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
        assert phase in {"resume_question", "repair_tool"} and [t.name for t in tools] == [CALENDAR_PROPOSE_FUNCTION, ASK]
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


def test_social_reply_during_pending_question_keeps_original_question(monkeypatch):
    reply = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
        "reply": "在的，随时继续。", "kind": "conversation", "relation": "social",
    })}}]}
    decision = resume(monkeypatch, reply, answer="谢谢")
    assert decision.kind == "REPLY" and decision.dialogue_relation == "social"
    assert parse_private_reply(reply).reason == "conversation"
    legacy = {"choices": [{"finish_reason": "stop", "message": {"content": '{"reply":"谢谢"}'}}]}
    assert parse_private_reply(legacy).dialogue_relation is None


def test_task_picker_only_uses_signed_verified_task_choices():
    from eureka.tasks.question_card import _question

    task_id = __import__("uuid").uuid4()
    refs = {"Q1": "第一项任务", "Q2": "第二项任务"}
    asked = ask({"question": "继续哪个任务？", "candidate_refs": ["Q1", "Q2"]},
                tool=ask_user_question(candidates=refs))
    picker = PendingQuestion.start("第一个", NOW, task_id, asked, business_tool="task_choice")
    from dataclasses import replace
    picker = replace(picker, task_choices={"Q1": "task-1", "Q2": "task-2"})
    cipher = SimpleNamespace(open_meeting_clarification=lambda *args: picker.encode())
    item = _question(cipher, None, task_id, None)
    assert item["task_selector"] and item["candidate_refs"] == ["Q1", "Q2"]
    assert asked.selection("A") == [{"label": "第一项任务", "ref": "Q1"}]
    assert _question(SimpleNamespace(open_meeting_clarification=lambda *args: replace(
        picker, task_choices={"Q1": "task-1"}).encode()), None, task_id, None) is None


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
    from eureka.tools.doc_tools import DOC_READ
    assert "D2" in memory.labels() and "D1" not in memory.labels()
    read = memory.bind([DOC_READ])[0].parse_arguments
    assert memory.document_node(read({"position": 2})) == "node-2"
    assert memory.document_node(read({"query": "D2"})) == "node-2"
    with pytest.raises(ValueError):
        read({"position": 1})
    with pytest.raises(ValueError):
        memory.document_node(read({"query": "D1"}))


def test_agent_resume_uses_verified_facts_time_guard_and_excludes_read_progress(monkeypatch):
    from eureka.agent.loop_memory import LoopMemory
    from eureka.tasks.model_tool_executors import ToolCapabilities

    caps = ToolCapabilities(
        calendar_enabled=True, calendar_write_enabled=True, todo_read_enabled=True,
        todo_write_enabled=True, todo_manage_enabled=True, todo_mcp_enabled=False,
        dws_mcp_enabled=True, contact_search_enabled=True, group_search_enabled=True,
        group_messages_enabled=True, doc_search_enabled=True, meeting_invite_enabled=True,
        form_card_enabled=True,
    )
    memory = LoopMemory(
        facts={"step_1_hits": "[1] [测试群] 同事甲: 今天下午讨论青柠项目灰度方案"},
        permissions=tuple(sorted(k for k, v in caps.to_planner_kwargs().items() if v)),
    )
    memory.record_group("cid-1", "测试群")
    asked_at = datetime(2026, 12, 15, 17, 38, tzinfo=CALENDAR_ZONE)
    answered_at = datetime(2026, 12, 15, 18, 6, tzinfo=CALENDAR_ZONE)
    pending = PendingQuestion.start(
        "查一下群里关于灰度的消息并和发消息的人约会", asked_at, "task-1",
        ask({"question": "什么时候开会？"}), business_tool="agent",
    )
    assert pending.expires_at == asked_at + PENDING_QUESTION_TTL
    assert answered_at < pending.expires_at

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture")
    ctx = RequestContext(Principal("T", "I", "A"), "dm", "private", "明天下午3点半，主题用A", received_at=answered_at)
    seen = {}

    def select_ok(payload, instruction, tools, *, phase):
        seen["payload"] = json.loads(payload)
        seen["instruction"] = instruction
        seen["tools"] = [t.name for t in tools]
        return response(CALENDAR_PROPOSE_FUNCTION, {
            "summary": "青柠项目灰度方案评审",
            "is_all_day": False,
            "start_at": "2026-12-16T15:30:00+08:00",
            "end_at": "2026-12-16T16:30:00+08:00",
            "attendee_names": ["同事甲"],
        })

    monkeypatch.setattr(planner, "_request_selection", select_ok)
    decision = planner.decide(ctx, caps=caps, pending_question=pending, loop_memory=memory)
    assert decision.kind == "PROPOSE_WRITE"
    assert decision.proposal.calendar_attendee_names == ("同事甲",)
    assert "read_write_progress" not in seen["tools"]
    assert "2026-12-15T18:06:00+08:00" in seen["instruction"]
    assert seen["payload"]["observations"]["now_beijing"] == "2026-12-15T18:06:00+08:00"

    # Past start_at raises PastMeetingTimeError (subclass of PlanningFailed)
    monkeypatch.setattr(planner, "_request_selection", lambda *a, **kw: response(CALENDAR_PROPOSE_FUNCTION, {
        "summary": "青柠项目灰度方案评审",
        "is_all_day": False,
        "start_at": "2026-12-15T15:30:00+08:00",
        "end_at": "2026-12-15T16:30:00+08:00",
        "attendee_names": ["同事甲"],
    }))
    with pytest.raises(PastMeetingTimeError):
        planner.decide(ctx, caps=caps, pending_question=pending, loop_memory=memory)

    # Fabricated attendee not in request/replies/verified memory is still rejected
    monkeypatch.setattr(planner, "_request_selection", lambda *a, **kw: response(CALENDAR_PROPOSE_FUNCTION, {
        "summary": "青柠项目灰度方案评审",
        "is_all_day": False,
        "start_at": "2026-12-16T15:30:00+08:00",
        "end_at": "2026-12-16T16:30:00+08:00",
        "attendee_names": ["虚构人员"],
    }))
    with pytest.raises(PlanningFailed):
        planner.decide(ctx, caps=caps, pending_question=pending, loop_memory=memory)


def test_ask_user_question_normalizes_refs_nulls_and_verified_option_labels():
    from eureka.agent.loop_memory import LoopMemory

    memory = LoopMemory()
    memory.contacts["C1"] = ["uid-1", "同事甲", "测试部"]
    memory.contacts["C2"] = ["uid-2", "同事甲", "人事部"]
    bound_tool = memory.bind([ASK_USER_QUESTION])[0]

    # 1. Formatted ref labels like 'C1 · ...' normalize to bare 'C1' and null optionals are accepted
    parsed_refs = bound_tool.parse_arguments({
        "known": None,
        "questions": [{
            "question": "请问您指的是哪位同事甲？",
            "parameter": None,
            "multi_select": None,
            "options": None,
            "candidate_refs": ["C1 · 同事甲 (测试部)", "C2 · 同事甲 (人事部)"],
        }],
    }).user_questions
    assert parsed_refs.questions[0]["candidate_refs"] == ["C1", "C2"]
    assert [s["ref"] for s in parsed_refs.selection("A")] == ["C1"]

    # 2. Exact verified candidate labels placed in options bind to verified candidate_refs
    parsed_opts = bound_tool.parse_arguments({
        "questions": [{
            "question": "请问要查哪位同事？",
            "parameter": "contact",
            "options": ["同事甲（测试部）", "同事甲（人事部）"],
        }],
    }).user_questions
    assert parsed_opts.questions[0]["candidate_refs"] == ["C1", "C2"]
    assert [s["ref"] for s in parsed_opts.selection("B")] == ["C2"]

    # 3. Fabricated contact options are still strictly rejected
    with pytest.raises(ValueError):
        bound_tool.parse_arguments({
            "questions": [{
                "question": "请问要查哪位同事？",
                "parameter": "contact",
                "options": ["同事甲（测试部）", "伪造同事（研发）"],
            }],
        })

    # 4. Longer Chinese preference options (up to 80 chars) are allowed
    long_opt = "仍按发送人姓名在聊天记录中搜索（我会补充具体关键词，如项目名称、评审方案、灰度进展、发布计划或上线时间等）"
    assert 48 < len(long_opt) <= 80
    pref = ASK_USER_QUESTION.parse_arguments({
        "questions": [{"question": "如何继续？", "options": [long_opt, "指定群聊"]}],
    }).user_questions
    assert pref.questions[0]["options"][0] == long_opt


def test_candidate_scope_rejects_missing_or_misleading_parameter_and_wrong_kind():
    from eureka.agent.loop_memory import LoopMemory
    memory = LoopMemory(docs=[["node", "Review"]], contacts={"C1": ["uid", "Alex", "QA"]})
    tool = memory.bind([ASK_USER_QUESTION])[0]
    for fields in ({"options": ["Fake", "Invented"]}, {"parameter": "other", "options": ["Fake"]},
                   {"parameter": "start_at", "options": ["Fake"]},
                   {"parameter": "contact", "candidate_refs": ["D1"]},
                   {"candidate_refs": ["C1", "D1"]}, {"candidate_refs": ["C1 · Fake"]}):
        with pytest.raises(ValueError):
            ask({"question": "Choose", **fields}, tool=tool)


def test_selected_contact_is_revalidated_by_staff_id_before_drafting():
    from eureka.agent.loop_memory import LoopMemory
    from eureka.identity.authorization import Principal
    from eureka.tools.gateway_contacts import resolve_named_staff
    from eureka.workplace.entities import Candidate, Resolution

    memory = LoopMemory(contacts={"C1": ["id-a", "Alex", "IT"], "C2": ["id-b", "Alex", "QA"]})
    asked = ask({"question": "Which colleague?", "candidate_refs": ["C1", "C2"]},
                tool=memory.bind([ASK_USER_QUESTION])[0])
    memory.select(asked, "B")
    restored = LoopMemory(**memory.snapshot())
    assert restored.contact_name("C2") == "Alex"
    assert "id-b" not in str(restored.project())
    first = Candidate("T", "I", "person", "id-a", "Alex", "IT")
    second = Candidate("T", "I", "person", "id-b", "Alex", "QA")
    def resolve(status, *candidates):
        return resolve_named_staff(None, Principal("T", "I", "A"), ("Alex",),
                                   lookup=lambda *_: Resolution(status, candidates),
                                   selected_staff=restored.contact_bindings())
    assert resolve("clarify", second, first).staff == [{"staff_id": "id-b", "name": "Alex", "hint": "QA"}]
    assert resolve("resolved", first).error == "denied"
    assert resolve("partial", second).error == "denied"
    assert resolve("resolved", Candidate("T", "other", "person", "id-b", "Alex")).error == "denied"


def test_selection_supports_chinese_ordinals_refs_and_guards_free_text():
    from eureka.agent.loop_memory import LoopMemory

    memory = LoopMemory(contacts={"C1": ["id-1", "熊关越", "2组 · 测试"], "C2": ["id-2", "熊关越", "人事专员"]})
    single = ask({"question": "请问要查哪一位？", "candidate_refs": ["C1", "C2"]},
                 tool=memory.bind([ASK_USER_QUESTION])[0])
    for reply in ("A", "选A", "选 A", "第一位", "我要查第一位", "第1位", "第一个", "查第一", "1", "C1", "我要查C1", "就第一位吧"):
        sel = single.selection(reply)
        assert sel is not None and [s["ref"] for s in sel] == ["C1"], f"failed on {reply!r}"
    for reply in ("B", "选B项", "第二位", "我要查第二位", "第2个", "2", "C2"):
        sel = single.selection(reply)
        assert sel is not None and [s["ref"] for s in sel] == ["C2"], f"failed on {reply!r}"
    for free_text in ("下午3点半", "明天3点开会", "第一位，下午3点", "第一位，第二位", "第9位", "3", "C3"):
        assert single.selection(free_text) is None, f"unexpectedly matched {free_text!r}"

    multi = ask({"question": "要查哪几位？", "candidate_refs": ["C1", "C2"], "multi_select": True},
                tool=memory.bind([ASK_USER_QUESTION])[0])
    assert [s["ref"] for s in multi.selection("第一位，第二位")] == ["C1", "C2"]
    assert [s["ref"] for s in multi.selection("C1、C2")] == ["C1", "C2"]


def test_resume_contact_disambiguation_finishes_deterministically(monkeypatch):
    from eureka.agent.loop_memory import LoopMemory
    from eureka.tasks.model_tool_executors import ToolCapabilities

    caps = ToolCapabilities(
        calendar_enabled=False, calendar_write_enabled=False, todo_read_enabled=False,
        todo_write_enabled=False, todo_manage_enabled=False, todo_mcp_enabled=False,
        dws_mcp_enabled=True, contact_search_enabled=True, group_search_enabled=False,
        group_messages_enabled=True, doc_search_enabled=False, meeting_invite_enabled=False,
        form_card_enabled=False,
    )
    memory = LoopMemory(
        contacts={"C1": ["id-1", "熊关越", "2组 · 测试"], "C2": ["id-2", "熊关越", "人事专员"]},
        unlocked_domains=["contacts"],
        permissions=tuple(sorted(k for k, v in caps.to_planner_kwargs().items() if v)),
    )
    asked = ask({"question": "通讯录里有两位「熊关越」，请问要查哪一位？", "candidate_refs": ["C1", "C2"]},
                tool=memory.bind([ASK_USER_QUESTION])[0])
    pending = PendingQuestion.start("查一下通讯录里的熊关越", NOW, "task-c", asked, business_tool="agent")
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", deferred_tools=True)

    # 1. A prose stop must be corrected to an explicit decision for the verified candidate.
    mem1 = LoopMemory.restore(memory.snapshot(), caps)
    mem1.select(asked, "我要查第一位")
    assert mem1.facts["selected_candidates"] == ["C1"]
    responses = iter(["已选中第一位。", "DONE C1"])
    monkeypatch.setattr(planner, "_request_selection", lambda *a, **kw: {
        "choices": [{"finish_reason": "stop", "message": {"content": next(responses)}}]
    })
    ctx1 = RequestContext(Principal("T", "I", "A"), "dm", "private", "我要查第一位", received_at=NOW)
    d1 = planner.decide(ctx1, caps=caps, pending_question=pending, loop_memory=mem1)
    assert d1.kind == "FINISH" and d1.reason == "DONE C1"

    # 2. A non-ordinal reply must first resolve to a verified choice before accepting DONE.
    mem2 = LoopMemory.restore(memory.snapshot(), caps)
    mem2.select(asked, "2组那个")
    monkeypatch.setattr(planner, "_request_selection", lambda *a, **kw: {
        "choices": [{"finish_reason": "stop", "message": {"content": "DONE C1"}}]
    })
    ctx2 = RequestContext(Principal("T", "I", "A"), "dm", "private", "2组那个", received_at=NOW)
    d2 = planner.decide(ctx2, caps=caps, pending_question=pending, loop_memory=mem2)
    assert d2.kind == "FINISH" and d2.reason == "DONE C1"

    # 3. Unverified ref "DONE C99" is strictly rejected
    monkeypatch.setattr(planner, "_request_selection", lambda *a, **kw: {
        "choices": [{"finish_reason": "stop", "message": {"content": "DONE C99"}}]
    })
    with pytest.raises(PlanningFailed):
        planner.decide(ctx2, caps=caps, pending_question=pending, loop_memory=mem2)

    # 4. Cross-domain task (contacts + messages) with prose reply is still rejected so message search isn't dropped
    mem3 = LoopMemory.restore(memory.snapshot(), caps)
    mem3.unlock_domains(["messages"])
    mem3.select(asked, "第一位")
    monkeypatch.setattr(planner, "_request_selection", lambda *a, **kw: {
        "choices": [{"finish_reason": "stop", "message": {"content": "已为您选中第一位。"}}]
    })
    with pytest.raises(PlanningFailed):
        planner.decide(ctx1, caps=caps, pending_question=pending, loop_memory=mem3)


def test_resume_question_instructs_enable_tools_when_no_domains_unlocked(monkeypatch):
    from eureka.agent.loop_memory import LoopMemory
    from eureka.tasks.model_tool_executors import ToolCapabilities
    from eureka.tools.domain_tools import ENABLE_TOOLS_TOOL

    caps = ToolCapabilities(
        calendar_enabled=True, calendar_write_enabled=False, todo_read_enabled=False,
        todo_write_enabled=False, todo_manage_enabled=False, todo_mcp_enabled=False,
        dws_mcp_enabled=True, contact_search_enabled=True, group_search_enabled=False,
        group_messages_enabled=False, doc_search_enabled=True, meeting_invite_enabled=False,
        form_card_enabled=False,
    )
    memory = LoopMemory(permissions=tuple(sorted(k for k, v in caps.to_planner_kwargs().items() if v)))
    asked = ask({"question": "要在团队文件里搜索什么关键词？"})
    pending = PendingQuestion.start("在团队文件中搜索", NOW, "task-doc", asked, business_tool="agent")
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", deferred_tools=True)
    seen = {}

    def select(payload, instruction, tools, *, phase):
        seen["instruction"] = instruction
        seen["tools"] = [t.name for t in tools]
        return response("enable_tools", {"domains": ["docs"], "objectives": [{"kind": "document_search"}]})

    monkeypatch.setattr(planner, "_request_selection", select)
    ctx = RequestContext(Principal("T", "I", "A"), "dm", "private", "概念偏移", received_at=NOW)
    decision = planner.decide(ctx, caps=caps, pending_question=pending, loop_memory=memory)
    assert decision.kind == "CALL_TOOL" and decision.tool_id == ENABLE_TOOLS_TOOL
    assert decision.proposal.enabled_domains == ("docs",)
    assert "enable_tools" in seen["instruction"] and "enable_tools" in seen["tools"]


def test_multi_question_compact_letter_selection_binds_exact_labels():
    two = ask(
        {"question": "群待办的主题是否需要更明确的表述？", "options": ["吃疯狂星期四", "明天晚上6点吃疯狂星期四"]},
        {"question": "截止时间按明天晚上6点设置吗？", "options": ["2026-12-17 18:00", "其他时间"]},
    )
    for reply in ("AA", "aa", "A A", "A,A", "A，A", "1A 2A", "1.A 2.A", "第1题A 第2题A"):
        sel = two.selection(reply)
        assert sel is not None and len(sel) == 2, f"failed on {reply!r}"
        assert [s["label"] for s in sel] == ["吃疯狂星期四", "2026-12-17 18:00"]
        assert [s["choice"] for s in sel] == ["A", "A"]
    sel_ba = two.selection("BA")
    assert [s["label"] for s in sel_ba] == ["明天晚上6点吃疯狂星期四", "2026-12-17 18:00"]
    for bad in ("A", "AAA", "AC", "1A 1B", "吃疯狂星期四"):
        assert two.selection(bad) is None, f"unexpectedly matched {bad!r}"


def test_message_todo_tool_supports_optional_subject_and_due_time():
    from eureka.integrations.dingtalk.dws_messages import MessageSearchHit
    from eureka.integrations.dingtalk.todo import parse_todo_request
    from eureka.tasks.message_todo import draft_message_todo
    from eureka.tools.context_tools import MESSAGE_TODO
    from eureka.tools.gateway import MessageSearchOutcome

    p = MESSAGE_TODO.parse_arguments({
        "position": 1,
        "subject": "吃疯狂星期四",
        "due_time": "2026-12-17T18:00:00+08:00",
    })
    assert p.previous_message == 1
    assert p.previous_message_subject == "吃疯狂星期四"
    assert isinstance(p.previous_message_due_time, int)

    hit = MessageSearchHit(
        open_message_id="m-1", open_conversation_id="cid-1", conversation_title="测试群",
        single_chat=False, sender="熊关越", occurred_at=NOW, snippet="明天晚上6点吃疯狂星期四",
    )
    outcome = MessageSearchOutcome("ok", keyword="疯狂星期四", group_name="测试群", group_ref="cid-1", hits=(hit,))
    raw_req = draft_message_todo(outcome, subject=p.previous_message_subject, due_time=p.previous_message_due_time)
    parsed = parse_todo_request(raw_req)
    assert parsed["subject"] == "吃疯狂星期四"
    assert parsed["due_time"] == p.previous_message_due_time
    assert "出处：测试群" in parsed["description"] and "明天晚上6点吃疯狂星期四" in parsed["description"]





def test_reject_repeated_or_missing_choices_without_blocking_free_text():
    for text in ("请选择以下选项。", "请提供具体信息。" * 4):
        with pytest.raises(ValueError):
            ASK_USER_QUESTION.parse_arguments({"questions": [{"question": text}]})
    for item in ({"question": "请补充具体内容？"},
                 {"question": "请选择以下选项。", "options": ["今天", "明天"]}):
        assert ASK_USER_QUESTION.parse_arguments({"questions": [item]}).user_questions
