"""Unit tests for P2 (dynamic tool disclosure & unified read loop) and P3 (unified NL decision)."""
from datetime import date, datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import requests

from eureka.agent.planner import ChatPlanner, PlanningFailed
from eureka.agent.runtime import AgentState, ModelDecision, Observation, run_agent_loop
from eureka.agent.tool_availability import (
    WRITE_TOOL_IDS,
    disclose_group_chat_tools,
    disclose_group_followup_tools,
    disclose_loop_followup_tools,
    disclose_private_tools,
    disclose_tools,
)
from eureka.tools.ask_user_question import ASK, UserQuestions
from eureka.identity.authorization import Principal
from eureka.tasks.group_intent import GroupRequest
from eureka.tasks.model_tool_executors import ToolCapabilities
from eureka.tasks.request_context import RequestContext
from eureka.tools.calendar_tools import CALENDAR_PROPOSE_TOOL, CALENDAR_RANGE
from eureka.tools.todo_tools import TODO_LIST, TODO_MANAGE
from eureka.tools.gateway import (
    GROUP_DETAIL_TOOL,
    GROUP_MESSAGES_TOOL,
    GROUP_SEARCH_TOOL,
    MESSAGE_SEARCH_TOOL,
)
from eureka.tools.group_tools import (
    BOUND_GROUP_DETAIL,
    BOUND_GROUP_MESSAGES,
    BOUND_MESSAGE_SEARCH,
    GROUP_MESSAGES,
    GROUP_SEARCH,
    MESSAGE_SEARCH,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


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
    return RequestContext.from_private(lease, principal, question, received_at=datetime(2026, 12, 15, 10, 0, tzinfo=SHANGHAI))


def _group_ctx(question: str, *, quote: str = "") -> RequestContext:
    principal = Principal("T", "I", "user-A")
    lease = SimpleNamespace(
        tenant="T", installation="I", task_id=uuid4(),
        actor="user-A", conversation="cid-grp-1", kind="group", bot_user_ref="bot-1",
    )
    req = GroupRequest("route", "cid-grp-1", question=question, quote=quote, message_id="m-q1" if quote else "")
    return RequestContext.from_group(lease, principal, req, received_at=datetime(2026, 12, 15, 10, 0, tzinfo=SHANGHAI))


def test_progressive_tool_disclosure_private_step0_vs_step2_vs_group_chat():
    caps = _caps()

    # Step 0 private chat: GROUP_SEARCH and MESSAGE_SEARCH visible; raw GROUP_MESSAGES hidden!
    dm_ctx = _dm_ctx("总结下测试群这周的内容")
    step0 = disclose_tools(dm_ctx, caps)
    step0_names = {t.name for t in step0}
    assert GROUP_SEARCH.name in step0_names
    assert MESSAGE_SEARCH.name in step0_names
    assert GROUP_MESSAGES.name not in step0_names

    # Step 2 private chat AFTER GROUP_SEARCH verified one group: dynamically discloses bound group tools!
    state = AgentState(
        dm_ctx.question,
        remaining_steps=1,
        observations=(Observation("ok", True, (GROUP_SEARCH_TOOL, object())),),
    )
    step2 = disclose_tools(dm_ctx, caps, state)
    assert step2 == [BOUND_GROUP_MESSAGES, BOUND_GROUP_DETAIL, BOUND_MESSAGE_SEARCH]
    # Bound tools NEVER allow the model to specify group_name (server pins verified group_id).
    assert "group_name" not in BOUND_GROUP_MESSAGES.parameters["properties"]
    assert "group_name" not in BOUND_GROUP_DETAIL.parameters["properties"]
    assert "group_name" not in BOUND_MESSAGE_SEARCH.parameters["properties"]
    assert disclose_group_followup_tools(group_messages_enabled=False) == []

    # Group chat Step 0: source_group_id already known -> skips GROUP_SEARCH, discloses bound-group actions!
    grp_no_quote = disclose_tools(_group_ctx("总结昨天讨论"), caps)
    grp_names = {t["function"]["name"] for t in grp_no_quote}
    assert GROUP_SEARCH.name not in grp_names
    assert "summarize_group_history" in grp_names
    assert "search_group_messages" in grp_names
    assert "read_group_detail" in grp_names
    assert "handoff_to_private" in grp_names
    assert "summarize_quote" not in grp_names

    # Group chat WITH quote: progressively discloses summarize_quote!
    grp_with_quote = disclose_tools(_group_ctx("总结一下", quote="周五发版"), caps)
    assert "summarize_quote" in {t["function"]["name"] for t in grp_with_quote}

    # Private bound-group resume omits handoff_to_private.
    private_resume = disclose_group_chat_tools(has_quote=False, private=True)
    assert "handoff_to_private" not in {t["function"]["name"] for t in private_resume}


def test_bound_group_tools_reject_group_name_and_parse_summarize_flag():
    prop = BOUND_GROUP_MESSAGES.parse_arguments({
        "start_date": "2026-12-14", "end_date": "2026-12-15", "summarize": True,
    })
    assert prop.tool_id == GROUP_MESSAGES_TOOL
    assert prop.group_query is None
    assert prop.start_date == date(2026, 12, 14) and prop.end_date == date(2026, 12, 15)
    assert prop.group_summarize is True

    with pytest.raises(ValueError):
        BOUND_GROUP_MESSAGES.parse_arguments({
            "group_name": "其他群", "start_date": "2026-12-14", "end_date": "2026-12-15",
        })
    with pytest.raises(ValueError):
        BOUND_MESSAGE_SEARCH.parse_arguments({"keyword": "上线", "group_name": "其他群"})
    assert BOUND_GROUP_DETAIL.parse_arguments({}).tool_id == GROUP_DETAIL_TOOL
    assert BOUND_MESSAGE_SEARCH.parse_arguments({"keyword": "上线"}).tool_id == MESSAGE_SEARCH_TOOL


def test_planner_decide_unifies_private_group_and_followup_decisions(monkeypatch):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    caps = _caps()

    # 1. Private Step 0 -> CALL_TOOL (GROUP_SEARCH) for natural-language "总结下测试群这周的内容"
    monkeypatch.setattr(requests, "post", Mock(return_value=_streamed({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": GROUP_SEARCH.name, "arguments": '{"name":"测试群"}'},
        }]}}],
    })))
    dm_ctx = _dm_ctx("总结下测试群这周的内容")
    d1 = planner.decide(dm_ctx, caps=caps)
    assert d1.kind == "CALL_TOOL"
    assert d1.proposal.tool_id == GROUP_SEARCH_TOOL and d1.proposal.group_query == "测试群"

    # 2. Private Step 2 follow-up -> CALL_TOOL (BOUND_GROUP_MESSAGES with summarize=True)
    monkeypatch.setattr(requests, "post", Mock(return_value=_streamed({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {
                "name": BOUND_GROUP_MESSAGES.name,
                "arguments": '{"start_date":"2026-12-14","end_date":"2026-12-15","summarize":true}',
            },
        }]}}],
    })))
    state = AgentState(dm_ctx.question, remaining_steps=1, observations=(Observation("ok", True, (GROUP_SEARCH_TOOL, object())),))
    d2 = planner.decide(
        dm_ctx, state, caps=caps,
        observations={"resolved_group_name": "测试群", "today_beijing": "2026-12-15"},
        checkpoint=lambda dispatch, parse: parse(dispatch()),
    )
    assert d2.kind == "CALL_TOOL"
    assert d2.proposal.tool_id == GROUP_MESSAGES_TOOL
    assert d2.proposal.group_summarize is True

    # 3. Private Step 2 follow-up -> FINISH when model decides no further read needed
    monkeypatch.setattr(requests, "post", Mock(return_value=_streamed({
        "choices": [{"finish_reason": "stop", "message": {"content": "", "tool_calls": []}}],
    })))
    d_done = planner.decide(
        _dm_ctx("帮我找一下测试群"), state, caps=caps,
        observations={"resolved_group_name": "测试群"},
        checkpoint=lambda dispatch, parse: parse(dispatch()),
    )
    assert d_done.kind == "FINISH" and d_done.proposal is None

    # 4. Private Step 0 write tool -> PROPOSE_WRITE
    monkeypatch.setattr(requests, "post", Mock(return_value=_streamed({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {
                "name": "propose_my_calendar_event",
                "arguments": json.dumps({
                    "summary": "评审会", "is_all_day": False,
                    "start_at": "2026-12-16T15:00:00+08:00", "end_at": "2026-12-16T16:00:00+08:00",
                }, ensure_ascii=False),
            },
        }]}}],
    })))
    d_write = planner.decide(_dm_ctx("明天下午3点到4点建个评审会"), caps=caps)
    assert d_write.kind == "PROPOSE_WRITE" and d_write.proposal.tool_id == CALENDAR_PROPOSE_TOOL

    # 5. Group chat -> CALL_TOOL / CLARIFY / HANDOFF_PRIVATE / PROPOSE_WRITE via the SAME planner.decide()!
    for tool_name, arguments, expected_kind in [
        ("summarize_group_history", {"start_date": "2026-12-14", "end_date": "2026-12-15"}, "CALL_TOOL"),
        ("reply_in_group", {"reason": "greeting"}, "CLARIFY"),
        ("handoff_to_private", {"scope": "personal", "reason": "personal_data"}, "HANDOFF_PRIVATE"),
        ("schedule_whole_group_meeting", {}, "PROPOSE_WRITE"),
    ]:
        monkeypatch.setattr(planner._session, "post", Mock(return_value=Mock(
            status_code=200,
            json=lambda tn=tool_name, a=arguments: {"choices": [{"finish_reason": "tool_calls", "message": {
                "tool_calls": [{"type": "function", "function": {"name": tn, "arguments": json.dumps(a)}}],
            }}]},
        )))
        dg = planner.decide(_group_ctx("测试请求"), today=date(2026, 12, 15))
        assert dg.kind == expected_kind and dg.group_route is not None


def test_disclose_private_tools_no_longer_narrows_by_regex():
    # Even for "总结测试群讨论" or "找群：测试群", disclose_private_tools exposes ALL enabled capabilities
    # so the LLM makes the natural-language decision without regex pre-locking.
    tools = disclose_private_tools(
        calendar_enabled=True, group_search_enabled=True, group_messages_enabled=True,
        todo_read_enabled=True, todo_write_enabled=True, todo_manage_enabled=True,
    )
    names = {t.name for t in tools}
    assert {GROUP_SEARCH.name, MESSAGE_SEARCH.name, "check_my_chat_inbox",
            CALENDAR_RANGE.name, TODO_LIST.name, TODO_MANAGE.name} <= names
    assert "read_group_messages" not in names


def test_disclose_loop_followup_tools_adapts_to_verified_groups_and_docs():
    caps = _caps()

    # 1 verified group -> server-bound group tools + cross-domain reads + writes + clarify
    t1 = disclose_loop_followup_tools(caps, verified_group_count=1, verified_doc_count=0)
    names1 = {t.name for t in t1}
    assert {BOUND_GROUP_MESSAGES.name, BOUND_GROUP_DETAIL.name, MESSAGE_SEARCH.name,
            CALENDAR_RANGE.name, TODO_LIST.name, TODO_MANAGE.name, "ask_user_question"} <= names1
    assert "group_name" not in next(t for t in t1 if t.name == BOUND_GROUP_MESSAGES.name).parameters["properties"]

    # Multiple verified groups (e.g. from list_unread_chats) -> named GROUP_MESSAGES + GROUP_DETAIL unlocked!
    t2 = disclose_loop_followup_tools(caps, verified_group_count=3, verified_doc_count=2)
    names2 = {t.name for t in t2}
    assert GROUP_MESSAGES.name in names2
    assert "group_name" in next(t for t in t2 if t.name == GROUP_MESSAGES.name).parameters["properties"]
    assert "position" in next(t for t in t2 if t.name == "read_my_doc_content").parameters["properties"]


def test_run_agent_loop_chains_arbitrary_reads_and_stops_on_write_clarify_repeat_and_budget():
    from eureka.tools.proposals import ToolProposal

    calls = []

    def make_handler(status="ok"):
        def handler(decision, _state):
            calls.append((decision.tool_id, decision.action))
            return Observation(status, True, (decision.tool_id, f"obs-{len(calls)}"))
        return handler

    handlers = {
        "read.unread": make_handler("ok"),
        "read.group": make_handler("ok"),
    }
    write_prop = ToolProposal(CALENDAR_PROPOSE_TOOL, calendar_request="dummy")

    # 1. Read -> Read -> PROPOSE_WRITE exits immediately without executing write inside loop!
    next_steps = iter([
        ModelDecision("CALL_TOOL", proposal=ToolProposal("read.group")),
        ModelDecision("PROPOSE_WRITE", proposal=write_prop),
    ])
    out = run_agent_loop(
        AgentState("未读转日程", remaining_steps=4),
        ModelDecision("CALL_TOOL", proposal=ToolProposal("read.unread")),
        handlers,
        lambda _state: next(next_steps),
        write_tool_ids=WRITE_TOOL_IDS,
        clarify_tool_ids=frozenset({ASK}),
    )
    assert out.state.stop_reason == "propose_write"
    assert out.terminal_decision is not None and out.terminal_decision.proposal == write_prop
    assert [t for t, _ in calls] == ["read.unread", "read.group"]

    # 2. Read -> CLARIFY exits immediately with terminal clarify decision!
    calls.clear()
    clarify_prop = ToolProposal(ASK, user_questions=UserQuestions({}, [{"question": "选哪个群？", "options": ["A", "B"], "multi_select": False, "candidate_refs": [], "parameter": None}]))
    out_clarify = run_agent_loop(
        AgentState("总结未读群", remaining_steps=4),
        ModelDecision("CALL_TOOL", proposal=ToolProposal("read.unread")),
        handlers,
        lambda _state: ModelDecision("CLARIFY", proposal=clarify_prop),
        write_tool_ids=WRITE_TOOL_IDS,
        clarify_tool_ids=frozenset({ASK}),
    )
    assert out_clarify.state.stop_reason == "clarify"
    assert out_clarify.terminal_decision.proposal == clarify_prop
    assert len(calls) == 1

    # 3. Repeated action guard stops loop cleanly!
    calls.clear()
    same_prop = ToolProposal("read.unread")
    out_repeat = run_agent_loop(
        AgentState("未读", remaining_steps=4),
        ModelDecision("CALL_TOOL", proposal=same_prop),
        handlers,
        lambda _state: ModelDecision("CALL_TOOL", proposal=same_prop),
    )
    assert out_repeat.state.stop_reason == "repeated_action"
    assert len(calls) == 1

    # 4. Permission denied stops loop immediately without calling decide_next!
    decide_mock = Mock()
    out_denied = run_agent_loop(
        AgentState("未读", remaining_steps=4),
        ModelDecision("CALL_TOOL", proposal=ToolProposal("read.unread")),
        {"read.unread": make_handler("denied")},
        decide_mock,
    )
    assert out_denied.state.stop_reason == "denied"
    decide_mock.assert_not_called()


def test_richtext_message_multi_unread_and_message_session_memory():
    from types import SimpleNamespace
    from uuid import uuid4
    from eureka.agent.runtime import Observation
    from eureka.agent.session import ReadTurn, SessionView
    from eureka.integrations.dingtalk.inbound import _extract_message_text
    from eureka.tasks.agent_execution import _select_final_outcome
    from eureka.tasks.agent_outcomes import OfficeNoticeOutcome
    from eureka.tasks.group_history_summary import GroupHistoryOutcome
    from eureka.tasks.model_read_outcomes import ReadOutcome
    from eureka.tools.gateway_messages import (
        GROUP_MESSAGES_TOOL,
        UNREAD_CHATS_TOOL,
        GroupMessagesOutcome,
        UnreadChatsOutcome,
    )
    from eureka.workplace.retrieval import Evidence, SearchScope

    # 1. richText with pasted text extracts cleanly; image-only falls back to help
    assert _extract_message_text({
        "msgtype": "richText",
        "content": {"richText": [{"text": "熊关月：青橘项目明天早上9点开会排期"}]},
    }) == (True, "熊关月：青橘项目明天早上9点开会排期")
    assert _extract_message_text({
        "msgtype": "richText",
        "content": {"richText": [{"pictureDownloadCode": "abc"}]},
    }) == (False, None)

    # 2. Multi-group unread summary keeps EVERY summarized group (not just the last one!)
    today = date(2026, 12, 15)
    ref = uuid4()
    unread_raw = UnreadChatsOutcome(
        "ok",
        conversations=(
            SimpleNamespace(open_conversation_id="cid-1", title="测试群", single_chat=False, unread_count=2),
            SimpleNamespace(open_conversation_id="cid-2", title="测试2群", single_chat=False, unread_count=1),
        ),
    )
    unread_obs = Observation(
        "ok", True,
        (UNREAD_CHATS_TOOL, ReadOutcome(
            status="ok", ok_statuses=frozenset({"ok"}), template="template", group_kind="unread",
            credential_ref=ref, render=lambda ok: ("未读", "未读群聊：测试群、测试2群"), raw=unread_raw,
        )),
    )
    g1 = GroupHistoryOutcome(
        GroupMessagesOutcome(
            "ok", group_name="测试群", date_range=(today, today),
            messages=(Evidence(SearchScope("T", "I", "message", "cid-1"), "m1", title="张三", snippet="周五上线核对"),),
        ),
        ref, summarize=True,
    )
    g2 = GroupHistoryOutcome(
        GroupMessagesOutcome(
            "ok", group_name="测试2群", date_range=(today, today),
            messages=(Evidence(SearchScope("T", "I", "message", "cid-2"), "m2", title="熊关月", snippet="青橘项目明天早上9点开会排期"),),
        ),
        ref, summarize=True,
    )
    combined = _select_final_outcome(
        (unread_obs, Observation("ok", True, (GROUP_MESSAGES_TOOL, g1)), Observation("ok", True, (GROUP_MESSAGES_TOOL, g2))),
        ref,
    )
    assert isinstance(combined, OfficeNoticeOutcome) and combined.ok
    assert "测试群" in combined.message and "周五上线核对" in combined.message
    assert "测试2群" in combined.message and "青橘项目明天早上9点开会排期" in combined.message

    # 3. Short-term memory projects bounded group message summary (never doc titles/IDs)
    view = SessionView(((uuid4(), ReadTurn(
        "messages", dates=("2026-12-15", "2026-12-15"), groups=("测试2群",),
        summary="熊关月: 青橘项目明天早上9点开会排期",
    )),))
    prompt = view.prompt()
    assert "测试2群" in prompt and "青橘项目明天早上9点开会排期" in prompt
    doc_view = SessionView(((uuid4(), ReadTurn("documents", nodes=("node-1",), summary="secret-doc-body")),))
    assert "secret-doc-body" not in doc_view.prompt() and "node-1" not in doc_view.prompt()


def test_followup_step_includes_current_beijing_time_and_guards_read_write_progress(monkeypatch):
    from eureka.tools.context_tools import READ_PROGRESS

    assert "NEVER call for fragmented replies" in READ_PROGRESS.description
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    caps = _caps()
    captured = []

    def fake_post(url, *, json, **kwargs):
        captured.append(json["messages"][0]["content"])
        return _streamed({"choices": [{"finish_reason": "stop", "message": {"content": "", "tool_calls": []}}]})

    monkeypatch.setattr(requests, "post", fake_post)
    now = datetime(2026, 12, 15, 17, 38, tzinfo=SHANGHAI)
    principal = Principal("T", "I", "user-A")
    lease = SimpleNamespace(
        tenant="T", installation="I", task_id=uuid4(),
        actor="user-A", conversation="dm-A", kind="private", bot_user_ref="bot-1",
    )
    ctx = RequestContext.from_private(lease, principal, "下午3.30，主题用A", received_at=now)
    planner.decide(ctx, caps=caps)
    assert "read_write_progress ONLY" in captured[-1]

    state = AgentState(ctx.question, remaining_steps=2, observations=(Observation("ok", True, (MESSAGE_SEARCH_TOOL, object())),))
    planner.decide(
        ctx, state, caps=caps,
        observations={"now_beijing": now.isoformat(), "today_beijing": "2026-12-15"},
        checkpoint=lambda dispatch, parse: parse(dispatch()),
    )
    assert "2026-12-15T17:38:00+08:00" in captured[-1]


@pytest.mark.parametrize("recover", [True, False])
def test_unified_loop_retries_dynamic_question_or_pauses(monkeypatch, recover):
    from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
    from eureka.tasks.agent_directory import ContactReadOutcome
    from eureka.tasks.agent_execution import execute_unified_agent_loop
    from eureka.tools.gateway import CONTACT_SEARCH_TOOL
    from eureka.tools.proposals import ToolProposal
    from eureka.workplace.entities import Candidate, Resolution

    ref = uuid4()
    contact_out = ContactReadOutcome(
        ContactSearchResult(Resolution("clarify", (
            Candidate("T", "I", "person", "uid-1", "同事甲", "测试部"),
            Candidate("T", "I", "person", "uid-2", "同事甲", "人事部"),
        ))),
        ref, "同事甲",
    )
    monkeypatch.setattr(
        "eureka.tasks.agent_execution.execute_directory_tool",
        lambda *a, **kw: (contact_out, None),
    )
    monkeypatch.setattr(
        "eureka.tasks.agent_execution.take_followup",
        lambda *a, **kw: (lambda dispatch, parse: parse(dispatch())),
    )

    from eureka.agent.planner import InvalidToolProposal, ModelCallFailed

    class FailingPlanner:
        def decide(self, *a, **kw):
            if kw["phase"] == "repair_question" and recover:
                from eureka.agent.runtime import ModelDecision
                only, = kw["tools"]
                assert only.name == "ask_user_question"
                return ModelDecision("CLARIFY", proposal=only.parse_arguments({
                    "questions": [{"question": "Which team sent the update?", "candidate_refs": ["C1", "C2"]}],
                }))
            raise InvalidToolProposal("invalid model tool proposal")

    asked_proposals = []

    def ask(proposal):
        asked_proposals.append(proposal)
        return ("asked", None)

    ctx = _dm_ctx("同事甲")
    execution = SimpleNamespace(
        principal=ctx.principal, credential_ref=ref, received_at=ctx.received_at,
        checkpoint=object(),
    )
    def run():
        return execute_unified_agent_loop(
            None, None, execution, ctx, ToolProposal(CONTACT_SEARCH_TOOL, contact_query="同事甲"),
            caps=_caps(), oauth=None, dws_mcp=None, calendar_actor=None, calendar_pilot=None,
            todo_pilot=None, todo_mcp=None, question_cipher=None, planner=FailingPlanner(),
            stream=None, dispatch=lambda *a, **kw: (None, None), ask=ask,
            message_search_outcome_factory=lambda *a, **kw: None,
        )

    if not recover:
        with pytest.raises(ModelCallFailed) as error:
            run()
        assert error.value.outcome == "invalid_proposal" and not asked_proposals
        return
    res, _ = run()
    assert res == "asked" and len(asked_proposals) == 1
    q = asked_proposals[0].user_questions
    assert "Which team sent the update?" in q.render()
    assert q.questions[0]["candidate_refs"] == ["C1", "C2"]
    assert "测试部" in q.render() and "人事部" in q.render()


def test_unified_loop_doc_read_projects_keyword_matches_for_model(monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace
    from uuid import uuid4
    from eureka.agent.loop_memory import LoopMemory
    from eureka.integrations.dingtalk.dws_docs import DocKeywordMatch, DwsDocItem
    from eureka.tasks.agent_execution import execute_unified_agent_loop
    from eureka.tasks.model_read_outcomes import doc_read_outcome
    from eureka.tasks.model_tool_executors import ToolCapabilities
    from eureka.tasks.request_context import RequestContext
    from eureka.tools.doc_tools import DOC_READ
    from eureka.tools.gateway_documents import DocReadOutcome

    caps = ToolCapabilities(
        calendar_enabled=False, calendar_write_enabled=False, todo_read_enabled=False,
        todo_write_enabled=False, todo_manage_enabled=False, todo_mcp_enabled=False,
        dws_mcp_enabled=True, contact_search_enabled=False, group_search_enabled=False,
        group_messages_enabled=False, doc_search_enabled=True, meeting_invite_enabled=False,
        form_card_enabled=False,
    )
    cred_ref = uuid4()
    raw = DocReadOutcome(
        status="ok",
        query="抗概念漂移系统.pdf",
        doc=DwsDocItem(node_id="n-pdf", name="抗概念漂移系统.pdf", extension="pdf"),
        content="封面 摘要 引言",
        content_keyword="概念漂移",
        keyword_matches=(DocKeywordMatch("…提出抗概念漂移的自适应检测框架…", page_number=12),),
    )
    seen_obs = {}

    class _FinishPlanner:
        deferred_tools = False

        def decide(self, ctx, state=None, *, observations=None, **kwargs):
            seen_obs.update(observations or {})
            return ModelDecision("FINISH")

    monkeypatch.setattr("eureka.tasks.agent_execution.take_followup", lambda *a, **kw: (lambda d, p: p(d())))
    lease = SimpleNamespace(tenant="T", installation="I", task_id=uuid4(), kind="private", actor="A", conversation="dm-A", bot_user_ref=None)
    execution = SimpleNamespace(
        principal=Principal("T", "I", "A"), credential_ref=cred_ref,
        received_at=datetime(2026, 12, 16, 16, 0, tzinfo=SHANGHAI), checkpoint=object(),
    )
    ctx = RequestContext.from_private(lease, execution.principal, "在抗概念漂移系统.pdf里找概念漂移")
    proposal = DOC_READ.parse_arguments({"query": "抗概念漂移系统.pdf", "keyword": "概念漂移"})
    outcome, _ = execute_unified_agent_loop(
        None, lease, execution, ctx, proposal,
        caps=caps, oauth=None, dws_mcp=None, calendar_actor=None, calendar_pilot=None,
        todo_pilot=None, todo_mcp=None, question_cipher=None, planner=_FinishPlanner(),
        stream=None, dispatch=lambda p, **kw: (doc_read_outcome(raw, cred_ref), None),
        ask=lambda p: None, message_search_outcome_factory=lambda *a: None,
        memory=LoopMemory(),
    )
    assert outcome.raw is raw
    assert seen_obs["step_1_doc_title"] == "抗概念漂移系统.pdf"
    assert seen_obs["step_1_doc_content_keyword"] == "概念漂移"
    assert seen_obs["step_1_doc_match_count"] == 1
    assert "抗概念漂移的自适应检测框架" in seen_obs["step_1_doc_matches"]



def test_goal_review_rejects_partial_forged_or_unfinished_evidence():
    import json
    from eureka.agent.planner import IncompleteGoal, validate_completion
    from eureka.agent.runtime import Observation
    from eureka.tasks.agent_execution import CALENDAR_RANGE_TOOL, TODO_LIST_TOOL, ENABLE_TOOLS_TOOL, goal_evidence

    evidence = goal_evidence((
        Observation("ok", True, (ENABLE_TOOLS_TOOL, None)),
        Observation("partial", False, (TODO_LIST_TOOL, object())),
        Observation("denied", True, (TODO_LIST_TOOL, object())),
        Observation("no_match", True, (CALENDAR_RANGE_TOOL, object())),
    ), offset=2)
    assert evidence == {"6": "calendar"}
    valid = {"completed": ["R6"], "remaining": []}
    decision = validate_completion(json.dumps(valid), "查日程", evidence)
    assert decision.kind == "FINISH" and json.loads(decision.review) == valid
    for bad in [
        {**valid, "remaining": ["待办"]},
        {**valid, "completed": []},
        *[{**valid, "completed": [key]} for key in ("R3", "R4", "R5", "R7", True, 6, "W1")],
        {**valid, "completed": ["R6", "R6"]},
        {**valid, "extra": "untrusted"},
    ]:
        with pytest.raises(IncompleteGoal):
            validate_completion(json.dumps(bad), "查日程", evidence)
    with pytest.raises(IncompleteGoal):
        validate_completion('{"completed":["R6"],"remaining":["x"],"remaining":[]}', "查日程", evidence)


def test_unified_loop_repairs_invalid_business_tool_proposal_without_forcing_question(monkeypatch):
    from dataclasses import replace
    from eureka.tasks.agent_execution import execute_unified_agent_loop
    from eureka.tools.domain_tools import ENABLE_TOOLS_TOOL
    from eureka.tools.proposals import ToolProposal
    from eureka.tools.todo_tools import TODO_PROPOSE_TOOL

    ref = uuid4()
    monkeypatch.setattr(
        "eureka.tasks.agent_execution.take_followup",
        lambda *a, **kw: (lambda dispatch, parse: parse(dispatch())),
    )

    seen = []

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture", deferred_tools=True)

    def choose(payload, prompt, tools, *, phase):
        seen.append((phase, [t.name for t in tools], prompt))
        args = {"subject": "联调测试清理", "due_time": "2026-12-18T17:00:00+08:00"}
        if phase == "repair_tool":
            assert "propose_my_todo" in seen[-1][1]
            assert "unexpected_fields" in prompt and "secret_fixture" not in prompt
        else:
            args.update(executor_scope="secret_fixture")
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": "propose_my_todo", "arguments": json.dumps(args)},
        }]}}]}

    monkeypatch.setattr(planner, "_request_selection", choose)
    dispatched = []
    asked = []
    ctx = _dm_ctx("先帮我建一个明天下午5点截止的测试待办联调测试清理")
    execution = SimpleNamespace(
        principal=ctx.principal, credential_ref=ref, received_at=ctx.received_at, checkpoint=object(),
    )
    caps = replace(_caps(), todo_write_enabled=True, contact_search_enabled=True, form_card_enabled=True)
    res, _ = execute_unified_agent_loop(
        None, None, execution, ctx, ToolProposal(ENABLE_TOOLS_TOOL, enabled_domains=("todo",)),
        caps=caps, oauth=None, dws_mcp=None, calendar_actor=None, calendar_pilot=None,
        todo_pilot=None, todo_mcp=None, question_cipher=None, planner=planner,
        stream=None, dispatch=lambda p, **kw: (dispatched.append(p) or "queued", None),
        ask=lambda p: (asked.append(p) or "asked", None),
        message_search_outcome_factory=lambda *a, **kw: None,
    )
    assert res == "queued"
    assert len(dispatched) == 1 and dispatched[0].tool_id == TODO_PROPOSE_TOOL
    assert not asked
    assert [phase for phase, _, _ in seen] == ["unified_agent_step", "repair_tool"]


@pytest.mark.parametrize("question, reply", [
    ("谢谢，辛苦了", "不客气，有事随时找我。"),
    ("你能帮我做什么", "我可以协助查询日程、待办和群消息。"),
    ("你能直接控制服务器吗", "我不能直接控制服务器。"),
])
def test_private_conversation_reply_is_first_class(monkeypatch, question, reply):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "key", runtime_turns=True)
    http = Mock(return_value=_streamed({
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"reply": reply})}}],
    }))
    monkeypatch.setattr(requests, "post", http)
    decision = planner.decide(_dm_ctx(question), caps=_caps())
    assert decision.kind == "REPLY" and decision.reply == reply
    assert decision.proposal is None and decision.tool_id is None
    http.assert_called_once()
    prompt = http.call_args.kwargs["json"]["messages"][0]["content"]
    assert "You are Eureka" in prompt and "No invented business facts" in prompt
    assert "call NO tool" in prompt


@pytest.mark.parametrize("content", [
    "untrusted model text", "", '{"reply":""}', '{"reply":42}', '{"reply":"x","tool":"write"}',
    '{"reply":"a","reply":"b"}', '{"completed":["R1"],"remaining":[]}',
])
def test_private_reply_does_not_reinterpret_old_or_unvalidated_stops(content):
    from eureka.agent.planner import parse_private_reply
    assert parse_private_reply({"choices": [{"finish_reason": "stop", "message": {"content": content}}]}) is None


def test_calendar_overview_review_requires_verified_coverage():
    from eureka.agent.planner import IncompleteGoal, validate_completion
    data = {"completed": ["R1"], "remaining": [], "requested": ["calendar"],
            "presentation": "calendar_overview"}
    decision = validate_completion(json.dumps(data), "今天忙不忙", {"1": "calendar"},
                                   require_coverage=True, allow_calendar_overview=True)
    assert decision.presentation == "calendar_overview"
    assert json.loads(decision.review) == data
    with pytest.raises(IncompleteGoal):
        validate_completion(json.dumps(data), "今天忙不忙", {}, require_coverage=True,
                            allow_calendar_overview=True)
    with pytest.raises(IncompleteGoal):
        validate_completion(json.dumps(data), "今天忙不忙", {"1": "calendar"}, require_coverage=True)


def test_calendar_overview_uses_verified_intervals_without_double_counting():
    from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
    from eureka.tasks.calendar_read_reply import format_calendar_reply
    from datetime import timedelta
    day = date(2026, 12, 22)
    start = datetime(2026, 12, 22, 9, tzinfo=SHANGHAI)
    events = (CalendarEvent("ref1", start, start + timedelta(hours=2), "会议一"),
              CalendarEvent("ref2", start + timedelta(hours=1), start + timedelta(hours=3), "会议二"),
              CalendarEvent("ref3", day, day + timedelta(days=1), "全天事项"))
    result = CalendarResult("ok", events)
    kwargs = {"date_range": (day, day), "today": day, "presentation": "calendar_overview"}
    body = format_calendar_reply(result, authorized=True, **kwargs)
    assert "3小时0分钟" in body and "全天" in body and "会议一" in body
    assert "其他日历" in body
    assert "合计占用" not in format_calendar_reply(result, authorized=False, **kwargs)
    assert "合计占用" not in format_calendar_reply(CalendarResult("partial", events), authorized=True, **kwargs)


def test_reply_presentation_does_not_change_business_read_identity():
    from dataclasses import asdict, replace
    from hashlib import sha256
    from eureka.agent.goal_policy import read_identity
    from eureka.tools.proposals import ToolProposal
    action = ToolProposal(GROUP_SEARCH_TOOL, group_query="测试群")
    old_data = asdict(action)
    for key in ("remaining_outcomes", "discovered_tool", "todo_display_limit", "todo_titles_only", "presentation", "contact_detail_fields"):
        old_data.pop(key)
    expected = sha256(json.dumps(old_data, sort_keys=True, default=str).encode()).hexdigest()
    assert read_identity(action, date(2026, 12, 22))[0] == expected
    assert read_identity(replace(action, presentation="calendar_overview"), date(2026, 12, 22))[0] == expected


@pytest.mark.parametrize("first", ["不客气", "", '{"unknown":1}'])
def test_invalid_first_reply_is_repaired_not_converted_to_finish(monkeypatch, first):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "key", runtime_turns=True)
    responses = [
        {"choices": [{"finish_reason": "stop", "message": {"content": first}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": '```json\n{"reply":"不客气。"}\n```'}}]},
    ]
    post = Mock(side_effect=[_streamed(body) for body in responses])
    monkeypatch.setattr(requests, "post", post)
    decision = planner.decide(_dm_ctx("谢谢"), caps=_caps())
    assert decision.kind == "REPLY" and decision.reply == "不客气。"
    assert post.call_count == 2
    assert "invalid_reply" in post.call_args.kwargs["json"]["messages"][0]["content"]
