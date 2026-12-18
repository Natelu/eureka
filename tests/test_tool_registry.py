import json
import logging
from dataclasses import replace
from unittest.mock import Mock

import pytest

from eureka.agent.planner import ChatPlanner, PlanningFailed, parse_tool_proposal
from eureka.agent.runtime import DecisionContext
from eureka.tasks.agent_runtime import checkpoint_fixed_tool
from eureka.tools import registry as r


def initial(**changes):
    settings = dict(
        lookup_kind=None, source=None, meeting=False, scoped_summary=False, conditional_calendar=False,
        calendar_enabled=True, calendar_write_enabled=True, meeting_invite_enabled=True, form_card_enabled=True,
        todo_read_enabled=True, todo_write_enabled=True, contact_search_enabled=True, group_search_enabled=True,
        group_messages_enabled=True, document_search_enabled=True,
    )
    return r.initial_snapshot(**(settings | changes))


def call(tool, arguments):
    return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function", "function": {"name": tool.name, "arguments": json.dumps(arguments)},
    }]}}]}


@pytest.mark.parametrize(("flags", "expected"), [
    ({"source": "news"}, ()),
    ({"source": "documents", "document_search_enabled": False}, ()),
    ({"source": "documents"}, (r.DOCUMENT_SEARCH,)),
    ({"source": "messages"}, (r.MESSAGE_SEARCH,)),
    ({"lookup_kind": "person"}, (r.CONTACT_SEARCH,)),
    ({"lookup_kind": "group"}, (r.GROUP_SEARCH,)),
    ({"conditional_calendar": True}, (r.CALENDAR_RANGE,)),
    ({"meeting": True, "meeting_invite_enabled": False}, (r.CALENDAR_PROPOSE,)),
    ({"meeting": True}, (r.CALENDAR_MEETING_PROPOSE,)),
    ({"meeting": True, "calendar_write_enabled": False}, ()),
])
def test_initial_disclosure(flags, expected):
    step = initial(**flags)
    assert step.tools == expected
    assert (r.CALENDAR_FUNCTION in step.allowed) == (r.CALENDAR_RANGE in expected)
    assert r.CALENDAR_FUNCTION not in {tool.name for tool in step.tools}
    with pytest.raises(TypeError):
        step.allowed["extra"] = r.DOCUMENT_CONTENT


def test_shadow_matches_read_only_request_and_preserves_legacy_alias():
    full = initial()
    reads = initial(calendar_write_enabled=False, todo_write_enabled=False)
    assert full.read_only == reads.tools
    assert r.CALENDAR_TODAY_TOOL in full.read_ids
    assert r.CALENDAR_UPDATE in full.tools
    assert not any(t in full.tools for t in (r.DOCUMENT_CONTENT, r.GROUP_MESSAGE_LABELS, r.REPORT_EXCERPT_CONFLICT))


@pytest.mark.parametrize(("phase", "tools"), [
    ("initial", (r.DOCUMENT_CONTENT,)),
    ("read_decision", (r.MESSAGE_SEARCH,)),
    ("message_followup", (r.SCOPED_SEARCH, r.REFERENCE_SEARCH)),
    ("read_decision", (r.TODO_PROPOSE,)),
    ("fixed", (r.CALENDAR_UPDATE,)),
    ("todo_followup", (r.REPORT_EXCERPT_CONFLICT,)),
    ("read_decision", (replace(r.DOCUMENT_SEARCH, description="unregistered"),)),
])
def test_invalid_phase_variant_or_duplicate_fails_closed(phase, tools):
    with pytest.raises(ValueError):
        r.snapshot(phase, tools)


@pytest.mark.parametrize("tool", [r.SCOPED_SEARCH, r.REFERENCE_SEARCH, r.COMPOSED_SEARCH])
def test_narrow_search_rejects_scope_fields_even_if_blank(tool):
    phase = "read_decision" if tool is r.COMPOSED_SEARCH else "message_followup"
    step = r.snapshot(phase, (tool,))
    args = {"keyword": "decision-reference"}
    assert parse_tool_proposal(call(tool, args), step.allowed).message_keyword == args["keyword"]
    for key in ("sender_name", "start_date", "end_date", "group_name"):
        with pytest.raises(PlanningFailed):
            parse_tool_proposal(call(tool, args | {key: ""}), step.allowed)
    if tool is r.REFERENCE_SEARCH:
        with pytest.raises(PlanningFailed):
            parse_tool_proposal(call(tool, {"keyword": "changed"}), step.allowed)


def test_replay_fixed_scope_and_label_indices():
    def replay(dispatch, parse, **kwargs):
        return parse(call(r.MESSAGE_SEARCH, {"keyword": "fixture"}))

    assert checkpoint_fixed_tool(replay, r.MESSAGE_SEARCH, {"keyword": "fixture"}).message_keyword == "fixture"
    with pytest.raises(PlanningFailed):
        checkpoint_fixed_tool(replay, r.MESSAGE_SEARCH, {"keyword": "changed"})
    body = call(r.GROUP_MESSAGE_LABELS, {"labels": [{"index": 2, "label": "action"}]})
    assert parse_tool_proposal(body, r.label_snapshot(2).allowed).message_labels == ((2, "action"),)
    with pytest.raises(PlanningFailed):
        parse_tool_proposal(body, r.label_snapshot(1).allowed)


def test_shadow_counts_without_extra_dispatch_or_sensitive_logs(caplog, monkeypatch):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture-key")
    request = Mock(return_value=call(r.TODO_PROPOSE, {"subject": "private-subject"}))
    monkeypatch.setattr(planner, "_request_selection", request)
    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        assert planner.plan_tool("private-question", todo_write_enabled=True).tool_id == r.TODO_PROPOSE.tool_id
    request.assert_called_once()
    event, = [rec.agent_event for rec in caplog.records if hasattr(rec, "agent_event")]
    assert event["event"] == "agent_read_shadow" and event["would_exclude"]
    assert event["candidate_count"] == 1 and "private" not in str(event)
    with pytest.raises(PlanningFailed):
        planner.select_read_tool(DecisionContext("x"), [r.TODO_PROPOSE], phase="initial", checkpoint=Mock())
    request.assert_called_once()


@pytest.mark.parametrize("args", [{"staff_id": "other"}, {"clock": "15:60"}, {"shift_minutes": True},
                                  {"duration_minutes": 0}, {"date": "2026-02-29"}, {"append": []},
                                  {"clock": "12:00", "shift_minutes": 10}])
def test_draft_edit_rejects_invalid_delta(args):
    with pytest.raises(ValueError):
        r.EDIT_DRAFT.parse_arguments(args)
    with pytest.raises(PlanningFailed):
        parse_tool_proposal(call(r.EDIT_DRAFT, {"append": ["测试甲"]}), initial().allowed)


def test_draft_time_preserves_duration_and_video_across_midnight():
    from datetime import datetime
    from eureka.tools.gateway_meeting import revised_request
    raw = json.dumps({"summary": "合成", "time_zone": "Asia/Shanghai", "is_all_day": False,
                      "start": "2026-12-31T23:45:00+08:00", "end": "2027-01-01T00:15:00+08:00",
                      "online_meeting": True})
    now = datetime.fromisoformat("2026-12-31T20:00:00+08:00")
    revised = json.loads(revised_request(raw, {"shift_minutes": 30}, now))
    assert revised["start"] == "2027-01-01T00:15:00+08:00"
    assert revised["end"] == "2027-01-01T00:45:00+08:00"
    assert revised["online_meeting"]
    with pytest.raises(ValueError):
        revised_request(raw, {"clock": "12:00"}, now)


def test_contextual_scope_and_language_boundaries():
    from eureka.tasks.calendar_context import refers_to_calendar_query
    from eureka.tasks.meeting_clarification import missing_meeting_time
    from eureka.tools.todo_tools import is_todo_status_change_request
    assert not is_todo_status_change_request("把待办里标记为已完成的列出来")
    assert not refers_to_calendar_query("刚才那场会议不要改期")
    assert not missing_meeting_time("帮我约半小时后开会")
    assert r.EDIT_DRAFT not in initial(draft=True, calendar_write_enabled=False).tools
    assert r.EDIT_DRAFT not in initial(draft=True, lookup_kind="person").tools
    assert r.VIDEO_LIST not in r.contextual_snapshot(initial(calendar_enabled=False)).tools
    assert r.FILTERED_TODOS not in r.contextual_snapshot(initial(todo_read_enabled=False)).tools
