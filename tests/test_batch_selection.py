"""Unit tests for native multi-select form cards, batch calendar tools, and multi-match routing."""
from model_http import streamed

from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from eureka.agent.planner import (
    CALENDAR_BATCH_CREATE_FUNCTION, CALENDAR_BATCH_CREATE_TOOL,
    CALENDAR_UPDATE_FUNCTION, CALENDAR_UPDATE_TOOL, ChatPlanner, PlanningFailed, parse_tool_proposal,
)
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
from eureka.integrations.dingtalk.calendar_freebusy import AttendeeFreebusy, BusyInterval, FreebusyResult
from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.tasks.batch_selection import (
    BatchOption, BatchSelectionSpec, FORM_CARD_TEMPLATE_ID,
    build_form_card_params, build_form_card_update, parse_stream_form_callback,
)
from eureka.tasks.calendar_request import parse_calendar_request, serialize_calendar_request
from eureka.tools.gateway import build_calendar_batch_create_spec, resolve_calendar_modification


def _make_sample_spec(*, default_all=False, kind="calendar_delete"):
    items = (
        BatchOption("opt_1", "10:00-11:00 评审会", serialize_calendar_request({
            "action": "delete", "event_id": "evt-0",
            "original_summary": "评审会", "original_time_text": "2026-12-04 10:00-11:00",
        })),
        BatchOption("opt_2", "14:00-15:00 周会", serialize_calendar_request({
            "action": "delete", "event_id": "evt-1",
            "original_summary": "周会", "original_time_text": "2026-12-04 14:00-15:00",
        })),
    )
    return BatchSelectionSpec(
        kind=kind, title="批量取消日程（共 2 项）",
        description="请勾选要取消的日程：", field_label="待取消日程",
        items=items, default_all=default_all,
    )


def test_build_form_card_params_uses_native_multi_checkbox_group():
    batch_id = uuid4()
    spec_unchecked = _make_sample_spec(default_all=False)
    params = build_form_card_params(batch_id, spec_unchecked)
    assert params["question_id"] == str(batch_id)
    assert params["card_status"] == "pending"
    assert params["form_btn_text"] == "待确认"
    assert "由 AI 代发" in params["question_desc"]
    form = json.loads(params["form"])
    field = form["fields"][0]
    assert field["type"] == "MULTI_CHECKBOX_GROUP"
    assert field["name"] == "selected_items"
    assert field["options"] == [
        {"value": "opt_1", "text": "10:00-11:00 评审会"},
        {"value": "opt_2", "text": "14:00-15:00 周会"},
    ]
    assert "defaultValue" not in field

    # Even if default_all=True is passed, defaultValue must stay omitted so DingTalk checkbox widget remains interactive.
    spec_create = _make_sample_spec(default_all=True, kind="calendar_create")
    params_create = build_form_card_params(batch_id, spec_create)
    assert "defaultValue" not in json.loads(params_create["form"])["fields"][0]

    upd = build_form_card_update(card_status="submitted", description="已完成 2/2", button_text="已完成")
    assert upd["card_status"] == "submitted" and "已完成 2/2" in upd["question_desc"] and "由 AI 代发" in upd["question_desc"]


@pytest.mark.parametrize("selected_value,expected", [
    (["0", "2"], ("0", "2")),
    ({"index": [0, 1], "value": ["0", "1"]}, ("0", "1")),
    ('["1"]', ("1",)),
    ("0", ("0",)),
])
def test_parse_stream_form_callback_supports_dingtalk_multi_select_shapes(selected_value, expected):
    batch_id = uuid4()
    payload = {
        "corpId": "T",
        "userId": "staff-a",
        "outTrackId": str(batch_id),
        "content": json.dumps({
            "cardPrivateData": {
                "actionIds": [str(batch_id)],
                "params": {"form": {"selected_items": selected_value}},
            },
        }),
    }
    parsed = parse_stream_form_callback(payload)
    assert parsed.corp_id == "T"
    assert parsed.batch_id == batch_id
    assert parsed.user_id == "staff-a"
    assert parsed.cancelled is False
    assert parsed.selected_indices == expected


def test_parse_stream_form_callback_handles_cancel_and_rejects_malformed():
    batch_id = uuid4()
    cancel_payload = {
        "corpId": "T",
        "userId": "staff-a",
        "content": json.dumps({
            "cardPrivateData": {
                "actionIds": [str(batch_id)],
                "params": {"user_cancel": True},
            },
        }),
    }
    parsed = parse_stream_form_callback(cancel_payload)
    assert parsed.cancelled is True
    assert parsed.batch_id == batch_id
    assert parsed.selected_indices == ()

    # Non-business lifecycle callbacks (no form and no user_cancel) return None cleanly
    assert parse_stream_form_callback({"userId": "staff-a", "outTrackId": str(batch_id), "content": "{}"}) is None

    for bad in (
        "not-a-dict",
        {"userId": "staff-a", "outTrackId": "not-a-uuid", "content": "{}"},
        {"userId": "", "outTrackId": str(batch_id), "content": "{}"},
    ):
        with pytest.raises(ValueError):
            parse_stream_form_callback(bad)


def test_robot_replies_send_and_update_form_card(monkeypatch):
    replies = RobotReplies("app-id", "app-sec", "robot-code")
    monkeypatch.setattr(replies, "_token", lambda: "app-token")

    ok_resp = Mock(status_code=200, json=lambda: {"result": {"deliverResults": [{"success": True}]}})
    post = Mock(return_value=ok_resp)
    monkeypatch.setattr("eureka.integrations.dingtalk.reply.requests.post", post)

    status, receipt = replies.send_form_card(
        "staff-a",
        out_track_id="batch-1",
        template_id=FORM_CARD_TEMPLATE_ID,
        card_param_map={"card_status": "pending"},
    )
    assert (status, receipt) == ("ACCEPTED", None)
    body = post.call_args.kwargs["json"]
    assert body["cardTemplateId"] == FORM_CARD_TEMPLATE_ID
    assert body["callbackType"] == "STREAM"
    assert body["imRobotOpenSpaceModel"] == {"supportForward": False}
    assert body["openSpaceId"] == "dtv1.card//IM_ROBOT.staff-a"
    assert body["imRobotOpenDeliverModel"]["robotCode"] == "robot-code"

    fail_deliver = Mock(status_code=200, json=lambda: {"result": {"deliverResults": [{"success": False}]}})
    monkeypatch.setattr("eureka.integrations.dingtalk.reply.requests.post", Mock(return_value=fail_deliver))
    assert replies.send_form_card(
        "staff-a", out_track_id="batch-2", template_id=FORM_CARD_TEMPLATE_ID, card_param_map={"a": "b"},
    ) == ("FAILED", None)

    put = Mock(return_value=Mock(status_code=200))
    monkeypatch.setattr("eureka.integrations.dingtalk.reply.requests.put", put)
    assert replies.update_form_card(out_track_id="batch-1", card_param_map={"card_status": "submitted"}) == "ACCEPTED"
    assert put.call_args.kwargs["json"]["cardUpdateOptions"] == {"updateCardDataByKey": True}


def test_batch_create_and_offset_update_tool_parsing():
    allowed = {
        CALENDAR_BATCH_CREATE_FUNCTION: CALENDAR_BATCH_CREATE_TOOL,
        CALENDAR_UPDATE_FUNCTION: CALENDAR_UPDATE_TOOL,
    }
    body = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function",
        "function": {
            "name": CALENDAR_BATCH_CREATE_FUNCTION,
            "arguments": json.dumps({"events": [
                {
                    "summary": "评审会", "is_all_day": False,
                    "start_at": "2026-12-04T10:00:00+08:00", "end_at": "2026-12-04T11:00:00+08:00",
                    "location": "A会议室",
                },
                {
                    "summary": "周会", "is_all_day": False,
                    "start_at": "2026-12-04T14:00:00+08:00", "end_at": "2026-12-04T15:00:00+08:00",
                    "online_meeting": True,
                },
            ]}),
        },
    }]}}]}
    proposal = parse_tool_proposal(body, allowed)
    assert proposal.tool_id == CALENDAR_BATCH_CREATE_TOOL
    assert len(proposal.calendar_batch_create) == 2
    spec = build_calendar_batch_create_spec(proposal.calendar_batch_create)
    assert spec.kind == "calendar_create" and spec.default_all is False
    assert [item.index for item in spec.items] == ["opt_1", "opt_2"]
    assert "评审会（A会议室）" in spec.items[0].label
    assert "周会（线上会议）" in spec.items[1].label

    # Single item inside batch create gracefully downgrades to single propose tool
    single_body = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function",
        "function": {
            "name": CALENDAR_BATCH_CREATE_FUNCTION,
            "arguments": json.dumps({"events": [{
                "summary": "单条会", "is_all_day": False,
                "start_at": "2026-12-04T10:00:00+08:00", "end_at": "2026-12-04T10:30:00+08:00",
            }]}),
        },
    }]}}]}
    single_prop = parse_tool_proposal(single_body, allowed)
    assert single_prop.tool_id == "workplace.calendar.propose_event"
    assert single_prop.calendar_request is not None

    # Update with offset_minutes
    offset_body = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function",
        "function": {
            "name": CALENDAR_UPDATE_FUNCTION,
            "arguments": json.dumps({
                "target_start_date": "2026-12-04", "target_end_date": "2026-12-04",
                "offset_minutes": 60,
            }),
        },
    }]}}]}
    upd_prop = parse_tool_proposal(offset_body, allowed)
    assert upd_prop.tool_id == CALENDAR_UPDATE_TOOL
    assert upd_prop.calendar_modify["offset_minutes"] == 60

    # Combining offset_minutes with new_start_at is rejected
    bad_offset = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function",
        "function": {
            "name": CALENDAR_UPDATE_FUNCTION,
            "arguments": json.dumps({
                "target_start_date": "2026-12-04", "target_end_date": "2026-12-04",
                "offset_minutes": 60, "new_start_at": "2026-12-04T15:00:00+08:00",
            }),
        },
    }]}}]}
    with pytest.raises(PlanningFailed):
        parse_tool_proposal(bad_offset, allowed)


def test_resolve_calendar_modification_returns_batch_spec_when_form_card_enabled(monkeypatch):
    principal = Principal("T", "I", "A")
    events = (
        CalendarEvent(
            "evt-1",
            datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc),
            "架构评审",
        ),
        CalendarEvent(
            "evt-2",
            datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 4, 7, 0, tzinfo=timezone.utc),
            "多人全员会",
        ),
        CalendarEvent(
            "evt-3",
            datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc),
            "需求同步",
        ),
    )
    details = {
        "evt-1": {"id": "evt-1", "summary": "架构评审", "attendees": [{"self": True}], "organizer": {"self": True},
                  "start": {"dateTime": "2026-12-04T10:00:00+08:00", "timeZone": "Asia/Shanghai"}},
        "evt-2": {"id": "evt-2", "summary": "多人全员会", "isAllDay": False,
                  "attendees": [{"self": True}, {"self": False, "id": "invited"}],
                  "organizer": {"self": True},
                  "start": {"dateTime": "2026-12-04T14:00:00+08:00", "timeZone": "Asia/Shanghai"},
                  "end": {"dateTime": "2026-12-04T15:00:00+08:00", "timeZone": "Asia/Shanghai"}},
        "evt-3": {"id": "evt-3", "summary": "需求同步", "attendees": [{"self": True}], "organizer": {"self": True},
                  "start": {"dateTime": "2026-12-04T16:00:00+08:00", "timeZone": "Asia/Shanghai"}},
    }
    fake_source = Mock()
    fake_source.list_events.return_value = CalendarResult("ok", events=events)

    class _FakeConn:
        def transaction(self):
            class _Ctx:
                def __enter__(self_inner): return None
                def __exit__(self_inner, *args): return False
            return _Ctx()

    oauth = SimpleNamespace(
        binding=SimpleNamespace(tenant_id="T", installation_id="I"),
        cipher=Mock(), client_id="cid", client_secret="sec",
    )
    lease = SimpleNamespace(tenant="T", installation="I", actor="A")
    monkeypatch.setattr("eureka.tools.gateway.profile_subject", lambda _c, _l: "A")
    monkeypatch.setattr("eureka.tools.gateway.resolve_own_calendar", lambda *a, **kw: fake_source)
    monkeypatch.setattr("eureka.tools.gateway.fetch_calendar_event_detail", lambda _s, eid: details[eid])

    # Without form_card_enabled -> text notice
    kind_off, text_off = resolve_calendar_modification(
        _FakeConn(), oauth, lease,
        {"action": "delete", "target_start_date": "2026-12-04", "target_end_date": "2026-12-04"},
        pilot_actor="A", form_card_enabled=False,
    )
    assert kind_off == "notice" and "架构评审" in text_off and "需求同步" in text_off

    # The organizer can cancel the multi-attendee meeting from the same selection card.
    kind_del, spec_del = resolve_calendar_modification(
        _FakeConn(), oauth, lease,
        {"action": "delete", "target_start_date": "2026-12-04", "target_end_date": "2026-12-04"},
        pilot_actor="A", form_card_enabled=True,
    )
    assert kind_del == "batch" and isinstance(spec_del, BatchSelectionSpec)
    assert spec_del.kind == "calendar_delete" and spec_del.default_all is False
    assert len(spec_del.items) == 3
    assert "取消通知" in spec_del.description
    assert "另有 1 位参会人" in spec_del.items[1].label
    assert parse_calendar_request(spec_del.items[1].request_json)["meeting_guard"]["count"] == 1

    kind_shift, spec_shift = resolve_calendar_modification(
        _FakeConn(), oauth, lease,
        {"action": "update", "target_start_date": "2026-12-04", "target_end_date": "2026-12-04", "offset_minutes": 60},
        pilot_actor="A", form_card_enabled=True,
    )
    assert kind_shift == "batch" and len(spec_shift.items) == 3
    meeting = parse_calendar_request(spec_shift.items[1].request_json)
    assert meeting["meeting_guard"]["count"] == 1 and meeting["start"].hour == 15 and meeting["end"].hour == 16
    assert "保留参会人" in spec_shift.description

    details["evt-2"]["attendees"] = [
        {"self": True},
        {"self": False, "id": "invited", "displayName": "测试同事甲"},
        {"self": False, "id": "free-invitee", "displayName": "测试同事乙"},
    ]
    fake_source.principal = principal
    fake_source.access_token = "synthetic-token"
    staff = Mock(return_value={"invited": "staff-1", "free-invitee": "staff-2"})
    monkeypatch.setattr("eureka.tools.gateway_calendar.resolve_attendee_staff_ids", staff)
    query = Mock(return_value=FreebusyResult("ok", (
        AttendeeFreebusy("staff-1", "测试同事甲", "busy", (BusyInterval(
            datetime(2026, 12, 4, 7, 30, tzinfo=timezone.utc), datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc),
        ),)),
        AttendeeFreebusy("staff-2", "测试同事乙", "free"),
    )))
    monkeypatch.setattr("eureka.tools.gateway.query_freebusy_dws_mcp", query)
    kind_warn, spec_warn = resolve_calendar_modification(
        _FakeConn(), oauth, lease,
        {"action": "update", "target_start_date": "2026-12-04", "target_end_date": "2026-12-04", "offset_minutes": 60},
        pilot_actor="A", form_card_enabled=True, dws_mcp=Mock(allows=Mock(return_value=True)),
    )
    assert kind_warn == "batch"
    warning = spec_warn.items[1]
    assert warning.label.startswith("⚠️ ") and "测试同事甲" in warning.label and "测试同事乙" not in warning.label
    assert "另有 1 人空闲" in parse_calendar_request(warning.request_json)["freebusy_note"]
    assert query.call_args.kwargs["start"] == datetime(2026, 12, 4, 7, 0, tzinfo=timezone.utc)
    assert query.call_args.kwargs["end"] == datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)
    assert staff.call_args.args[2] == ["invited", "free-invitee"]

    query.return_value = FreebusyResult("ok", (
        AttendeeFreebusy("staff-1", "测试同事甲", "free"), AttendeeFreebusy("staff-2", "测试同事乙", "free"),
    ))
    kind_free, spec_free = resolve_calendar_modification(
        _FakeConn(), oauth, lease,
        {"action": "update", "target_start_date": "2026-12-04", "target_end_date": "2026-12-04", "offset_minutes": 60},
        pilot_actor="A", form_card_enabled=True, dws_mcp=Mock(allows=Mock(return_value=True)),
    )
    assert kind_free == "batch"
    assert spec_free.items[1].label.endswith("其他参会人有空") and "测试同事" not in spec_free.items[1].label
    assert parse_calendar_request(spec_free.items[1].request_json)["freebusy_note"] == "已查忙闲：其他参会人在新时段均有空"

    # The organizer can change time and location together while retaining the meeting guard.
    kind_upd, spec_upd = resolve_calendar_modification(
        _FakeConn(), oauth, lease,
        {"action": "update", "target_start_date": "2026-12-04", "target_end_date": "2026-12-04",
         "offset_minutes": 60, "new_location": "B会议室"},
        pilot_actor="A", form_card_enabled=True,
    )
    assert kind_upd == "batch" and spec_upd.kind == "calendar_update"
    assert [item.index for item in spec_upd.items] == ["opt_1", "opt_2", "opt_3"]
    updated_meeting = parse_calendar_request(spec_upd.items[1].request_json)
    assert updated_meeting["meeting_guard"]["count"] == 2
    assert updated_meeting["location"] == "B会议室" and updated_meeting["start"].hour == 15
    req0 = parse_calendar_request(spec_upd.items[0].request_json)
    assert req0["start"].hour == 11 and req0["end"].hour == 12 and req0["location"] == "B会议室"
    assert "→ 11:00-12:00 B会议室" in spec_upd.items[0].label

    details["evt-2"]["organizer"]["self"] = False
    for action in ("delete", "update"):
        status, spec = resolve_calendar_modification(
            _FakeConn(), oauth, lease,
            {"action": action, "target_start_date": "2026-12-04", "target_end_date": "2026-12-04",
             "offset_minutes": 60},
            pilot_actor="A", form_card_enabled=True,
        )
        assert status == "batch" and len(spec.items) == 2 and "已自动跳过 1 条" in spec.description

    monkeypatch.setattr("eureka.tools.gateway.fetch_calendar_event_detail", lambda _s, _eid: None)
    status, notice = resolve_calendar_modification(
        _FakeConn(), oauth, lease,
        {"action": "update", "target_start_date": "2026-12-04", "target_end_date": "2026-12-04", "offset_minutes": 60},
        pilot_actor="A", form_card_enabled=True,
    )
    assert status == "notice" and "暂时无法核实这些日程的详情" in notice


def test_planner_advertises_batch_create_only_when_form_card_enabled(monkeypatch):
    from eureka.agent.planner import CALENDAR_MANAGE_FUNCTION, CALENDAR_PROPOSE_FUNCTION

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "k")
    captured = []

    def fake_post(_url, **kwargs):
        captured.append({t["function"]["name"]: t["function"]["parameters"]["properties"] for t in kwargs["json"]["tools"]})
        return streamed(Mock(status_code=200, json=lambda: {
            "choices": [{"finish_reason": "stop", "message": {"content": ""}}],
        }))

    monkeypatch.setattr("eureka.agent.planner.requests.post", fake_post)
    planner.plan_tool("帮我建两个日程", calendar_enabled=True, calendar_write_enabled=True, form_card_enabled=False)
    planner.plan_tool("帮我建两个日程", calendar_enabled=True, calendar_write_enabled=True, form_card_enabled=True)
    # Single-event creation stays narrow. Batch creation has its own discoverable tool.
    assert set(captured[0]) == {"list_my_calendar_events", CALENDAR_PROPOSE_FUNCTION, CALENDAR_MANAGE_FUNCTION}
    assert set(captured[1]) == {"list_my_calendar_events", CALENDAR_PROPOSE_FUNCTION, CALENDAR_MANAGE_FUNCTION}
    assert "events" not in captured[0][CALENDAR_PROPOSE_FUNCTION]
    assert "events" not in captured[1][CALENDAR_PROPOSE_FUNCTION]

    from eureka.agent.turn import assemble_turn
    from eureka.tasks.model_tool_executors import ToolCapabilities

    for enabled in (False, True):
        caps = ToolCapabilities(
            calendar_enabled=True, calendar_write_enabled=True, form_card_enabled=enabled,
            todo_read_enabled=False, todo_write_enabled=False, todo_manage_enabled=False,
            todo_mcp_enabled=False, dws_mcp_enabled=False, contact_search_enabled=False,
            group_search_enabled=False, group_messages_enabled=False, doc_search_enabled=False,
            meeting_invite_enabled=False,
        )
        turn = assemble_turn(caps, {"discovered_tools": [CALENDAR_BATCH_CREATE_FUNCTION]})
        contracts = {tool.name: tool.parameters for tool in turn.tools}
        assert (CALENDAR_BATCH_CREATE_FUNCTION in contracts) is enabled
        if enabled:
            assert "events" in contracts[CALENDAR_BATCH_CREATE_FUNCTION]["required"]
