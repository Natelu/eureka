from datetime import datetime
import json

import pytest

from eureka.tasks.calendar_request import parse_calendar_request, serialize_calendar_request
from eureka.tasks.meeting_draft import parse_draft_edit
from eureka.tools.gateway_meeting import revise_meeting_draft_request


def test_explicit_meeting_edit_grammar_never_claims_an_unscoped_answer():
    assert parse_draft_edit("下午4点") is None
    assert parse_draft_edit("把会议改成下午4点") is None
    assert parse_draft_edit("请把选人草稿改成下午4点").clock.isoformat() == "16:00:00"
    assert parse_draft_edit("选人卡提前15分钟").shift == -15
    assert parse_draft_edit("会议选人草稿添加参会人：李明、张三、李明").names == ("李明", "张三")
    for invalid in ("选人草稿改成下午16点", "选人草稿改成2027-02-30 16:00", "选人草稿发消息给李明"):
        with pytest.raises(ValueError):
            parse_draft_edit(invalid)


def test_revised_meeting_draft_preserves_request_and_rejects_past_or_unbounded_time():
    original = serialize_calendar_request({
        "summary": "Pilot", "location": "Room 12", "time_zone": "Asia/Shanghai",
        "start": "2027-01-01T15:30:00+08:00", "end": "2027-01-01T16:30:00+08:00",
    })
    now = datetime.fromisoformat("2027-01-01T14:00:00+08:00")
    edit = parse_draft_edit("选人草稿改为2027-01-03 09:15")
    changed = revise_meeting_draft_request(original, now=now, date=edit.date, clock=edit.clock)
    assert parse_calendar_request(changed)["end"].isoformat() == "2027-01-03T10:15:00+08:00"
    assert json.loads(changed)["location"] == "Room 12"
    for invalid in ({"shift": -120}, {"shift": 10081}, {"duration": 0}, {"duration": 721}):
        with pytest.raises(ValueError):
            revise_meeting_draft_request(original, now=now, **invalid)


def test_relative_edit_has_no_wake_word_and_composes_offsets():
    from eureka.tasks.meeting_draft import parse_relative_edit

    assert parse_relative_edit("日期提起1天，提前1h。").shift == -1500
    assert parse_relative_edit("日期提前 1 天，再提前 1 小时").shift == -1500
    assert parse_relative_edit("麻烦往后挪半小时吧").shift == 30
    assert parse_relative_edit("推迟1天，提前30分钟").shift == 1410
    assert parse_relative_edit("如果提前1小时会怎么样？") is None
    assert parse_relative_edit("查一下日期提前了没有") is None


def test_semantic_draft_tool_accepts_bounded_delta_not_extra_authority():
    from eureka.tools.meeting_edits import meeting_edit_tool

    tool = meeting_edit_tool("把开会时间改到四点，顺便加上张三")
    assert tool.parse_arguments({"clock": "16:00", "append_attendees": ["张三"]}).calendar_modify == {
        "clock": "16:00", "append_attendees": ["张三"],
    }
    for payload in ({"clock": "24:00"}, {"shift_minutes": True}, {"shift_minutes": -10081},
                    {"append_attendees": ["李四"]}, {"create": True}, {"calendar_id": "other"}):
        with pytest.raises(ValueError):
            tool.parse_arguments(payload)
