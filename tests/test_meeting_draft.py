from datetime import datetime
import json

import pytest

from eureka.agent.planner import ChatPlanner, PlanningFailed
from eureka.tasks.draft_update import DraftUpdate
from eureka.tasks.meeting_draft import MeetingDraft, ZONE
from eureka.tasks.quoted_write import QuotedWrite

NOW = datetime(2026, 12, 15, 10, tzinfo=ZONE)
DRAFT = MeetingDraft({"summary": "产品评审"}, "trusted-group")


def change(**values):
    return DraftUpdate("update", values)


def test_draft_merges_partial_fields_and_replaces_old_audience():
    draft = DRAFT.update(change(start="15:00", duration_minutes=60, location="会议室",
                                attendee_scope="named", attendee_names=["小明"]), True)
    assert draft.prompt().endswith("请补充日期。可分次回复、修改或取消。")
    assert "小明" in draft.prompt() and "会议室" in draft.prompt()
    revised = draft.update(DraftUpdate("update", {"day": "2026-12-16", "attendee_scope": "current_group",
                                                 "end": "16:30"}, ("location",)), True)
    assert revised.prompt() is None
    assert not {"duration_minutes", "location", "attendee_names"} & revised.fields.keys()
    proposal = revised.proposal(True, NOW)
    assert proposal.calendar_invite_source_group and not proposal.calendar_attendee_names
    assert "16:30" in proposal.calendar_request
    assert "trusted-group" not in repr(revised) and "产品评审" not in repr(revised)


def test_all_day_and_midnight_duration():
    draft = DRAFT.update(change(day="2026-12-16", is_all_day=True, attendee_scope="organizer_only"), False)
    assert draft.prompt() is None and "2026-12-17" in draft.proposal(False, NOW).calendar_request
    timed = draft.update(change(start="23:45", duration_minutes=30), False)
    assert "2026-12-17T00:15" in timed.proposal(False, NOW).calendar_request


@pytest.mark.parametrize("fields", [
    {"source_group": "other"}, {"day": "2026-02-30"}, {"start": "24:00"}, {"duration_minutes": True},
    {"end": "12:00", "duration_minutes": 30}, {"attendee_scope": "everyone"},
    {"attendee_scope": "organizer_only", "attendee_names": ["小明"]}, {"summary": "x\ny"},
    {"attendee_names": [1]}, {"is_all_day": True, "start": "12:00"}, {"reminder_minutes": -1},
])
def test_invalid_fields_never_change_draft(fields):
    with pytest.raises(ValueError):
        DRAFT.update(change(**fields), True)
    assert DRAFT.fields == {"summary": "产品评审"}


def test_revoked_invite_pilot_and_past_time():
    with pytest.raises(ValueError):
        DRAFT.update(change(attendee_scope="named", attendee_names=["小明"]), False)
    with pytest.raises(ValueError):
        DRAFT.update(change(day="2026-12-15", start="09:00", end="10:00",
                            attendee_scope="organizer_only"), True).proposal(True, NOW)


@pytest.mark.parametrize("action", ["cancel", "new_request", "update"])
def test_continuation_exposes_only_patch_and_no_group_id(monkeypatch, action):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture")
    question = {"cancel": "算了", "new_request": "明天有什么日程", "update": "明天下午3点"}[action]

    def complete(messages, tools, **kwargs):
        assert kwargs["tool_choice"] == "required" and len(tools) == 1
        assert "trusted-group" not in json.dumps(messages)
        assert json.loads(messages[1]["content"]) == {"previous": DRAFT.fields, "reply": question}
        return response({"action": action})

    monkeypatch.setattr(planner, "_post_chat_completions", complete)
    patch = planner.update_meeting_draft(question, DRAFT, NOW, meeting_invite_enabled=True)
    assert patch.action == action
    if action != "update":
        with pytest.raises(ValueError):
            patch.merge(DRAFT.fields)


def response(args):
    return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function", "function": {"name": "update_meeting_draft", "arguments": json.dumps(args)}
    }]}}]}


@pytest.mark.parametrize("args", [
    {"action": "cancel", "changes": {"start": "15:00"}}, {"action": "update", "changes": {"source_group": "x"}},
    {"action": "update", "clear": ["summary"], "changes": {"summary": "x"}}, {"action": "dispatch"},
])
def test_invalid_model_update_fails_closed(monkeypatch, args):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture")
    monkeypatch.setattr(planner, "_post_chat_completions", lambda *a, **k: response(args))
    with pytest.raises(PlanningFailed):
        planner.update_meeting_draft("修改", DRAFT, NOW, meeting_invite_enabled=True)
    quote = QuotedWrite("calendar", "测试", NOW, source_group="trusted-group")
    assert planner.plan_quoted_write("创建会议", quote) is None
