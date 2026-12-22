"""Targeted unit tests for calendar validation hints, free-slot finding, 3-button conflict cards, and reschedule flow."""
from datetime import date, datetime
import json
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from eureka.agent.loop_memory import LoopMemory
from eureka.agent.tool_feedback import validation_feedback
from eureka.integrations.dingtalk.calendar_freebusy import (
    AttendeeFreebusy, BusyInterval, FreebusyResult, find_free_slots,
)
from eureka.tasks.batch_selection import (
    BatchOption, CUSTOM_TIME_FIELD_NAME, FORM_FIELD_NAME, build_form_card_params, parse_stream_form_callback,
)
from eureka.tasks.calendar_request import parse_calendar_request
from eureka.tasks.calendar_reschedule import selected_reschedule_proposal
from eureka.tasks.confirmation_card import (
    ACTION_CANCEL, ACTION_CONFIRM, ACTION_RESCHEDULE, ConfirmationCardSpec,
    build_pending_card, parse_dingtalk_card_callback,
)
from eureka.tasks.pending_question import PendingQuestion
from eureka.tools.ask_user_question import UserQuestions
from eureka.tools.calendar_tools import CALENDAR_MEETING_PROPOSE, CALENDAR_MEETING_PROPOSE_WITH_BATCH

SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_calendar_propose_normalizes_flexible_iso_and_default_end():
    proposal = CALENDAR_MEETING_PROPOSE_WITH_BATCH.parse_arguments({
        "summary": "Eureka会议测试",
        "is_all_day": False,
        "start_at": "2026-12-22 15:00",
        "end_at": "2026-12-22T16:00+08:00",
        "online_meeting": True,
        "attendee_names": ["测试2组熊关越"],
    })
    parsed = parse_calendar_request(proposal.calendar_request)
    assert parsed["summary"] == "Eureka会议测试"
    assert parsed["start"] == datetime(2026, 12, 22, 15, 0, tzinfo=SHANGHAI)
    assert parsed["end"] == datetime(2026, 12, 22, 16, 0, tzinfo=SHANGHAI)
    assert parsed["online_meeting"] is True
    assert proposal.calendar_attendee_names == ("测试2组熊关越",)

    # Omitted end_at defaults to +30 min (matching tool description)
    default_end = CALENDAR_MEETING_PROPOSE_WITH_BATCH.parse_arguments({
        "summary": "快速同步",
        "is_all_day": False,
        "start_at": "2026-12-22T07:00:00Z",
    })
    parsed_default = parse_calendar_request(default_end.calendar_request)
    assert parsed_default["start"] == datetime(2026, 12, 22, 15, 0, tzinfo=SHANGHAI)
    assert parsed_default["end"] == datetime(2026, 12, 22, 15, 30, tzinfo=SHANGHAI)

    # Fractional seconds, compact offset +0800, single-digit hour, slash date
    variants = CALENDAR_MEETING_PROPOSE_WITH_BATCH.parse_arguments({
        "summary": "兼容格式测试",
        "is_all_day": False,
        "start_at": "2026/12/22 9:00:00.000 +0800",
        "end_at": "2026-12-22T10:00:00.000+0800",
    })
    parsed_v = parse_calendar_request(variants.calendar_request)
    assert parsed_v["start"] == datetime(2026, 12, 22, 9, 0, tzinfo=SHANGHAI)
    assert parsed_v["end"] == datetime(2026, 12, 22, 10, 0, tzinfo=SHANGHAI)


@pytest.mark.parametrize("off_menu", [False, True])
def test_calendar_feedback_repeated_missing_fields_limits_final_repair(monkeypatch, off_menu):
    from eureka.agent import planner
    from eureka.tools.ask_user_question import ASK_USER_QUESTION
    from eureka.tools.calendar_tools import CALENDAR_RANGE

    engine = planner.ChatPlanner("https://model.invalid/chat/completions", "fixture", "fixture", runtime_turns=True)
    tools = [CALENDAR_RANGE, CALENDAR_MEETING_PROPOSE, ASK_USER_QUESTION]
    seen = []

    def respond(question, prompt, offered, **kwargs):
        seen.append((prompt, offered))
        name = CALENDAR_MEETING_PROPOSE.name
        args = {"summary": "private-fixture"}
        if len(seen) == 3:
            args.update(is_all_day=False, start_at="2026-12-22T17:00:00+08:00",
                        end_at="2026-12-22T18:00:00+08:00", online_meeting=None, attendee_names=None)
            if off_menu:
                name, args = CALENDAR_RANGE.name, {"start_date": "2026-12-22", "end_date": "2026-12-22"}
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
            {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        ]}}]}

    monkeypatch.setattr(engine, "_request_selection", respond)
    def run():
        return engine._validated_selection("测试", "base", tools,
            lambda body: planner.parse_tool_proposal(body, planner.admitted_tools(*tools)), None)

    if off_menu:
        with pytest.raises(planner.ModelCallFailed):
            run()
    else:
        assert run().calendar_request
    assert len(seen) == 3 and seen[1][1] == tools and seen[2][1] == tools[1:]
    for prompt, _ in seen[1:]:
        assert "private-fixture" not in prompt and "personal todo" not in prompt
        errors = json.loads(prompt.split("Validation report: ")[-1])["errors"]
        assert {e["field"] for e in errors} == {"is_all_day", "start_at", "end_at", "online_meeting", "attendee_names"}
        assert "ISO 8601" in next(e["hint"] for e in errors if e["field"] == "start_at")


def test_calendar_validation_feedback_reports_specific_fields():
    cases = [
        ({"is_all_day": False, "start_at": "2026-12-22T15:00:00+08:00"}, "summary"),
        ({"summary": "测试", "is_all_day": False}, "start_at"),
        ({"summary": "测试", "is_all_day": False, "start_at": "明天下午3点"}, "start_at"),
        ({"summary": "测试", "is_all_day": False, "start_at": "2026-12-22T15:00:00+08:00", "end_at": "2026-12-22T14:00:00+08:00"}, "end_at"),
        ({"summary": "测试", "is_all_day": False, "start_date": "2026-12-22", "start_at": "2026-12-22T15:00:00+08:00"}, "start_date"),
    ]
    for args, expected_field in cases:
        with pytest.raises(ValueError) as exc_info:
            CALENDAR_MEETING_PROPOSE_WITH_BATCH.parse_arguments(args)
        fb = validation_feedback(CALENDAR_MEETING_PROPOSE_WITH_BATCH, args, exc_info.value)
        assert fb["errors"][0]["field"] == expected_field


def test_find_free_slots_excludes_busy_and_past():
    busy = [
        BusyInterval(datetime(2026, 12, 22, 9, 0, tzinfo=SHANGHAI), datetime(2026, 12, 22, 11, 0, tzinfo=SHANGHAI)),
        BusyInterval(datetime(2026, 12, 22, 15, 0, tzinfo=SHANGHAI), datetime(2026, 12, 22, 16, 30, tzinfo=SHANGHAI)),
    ]
    now_local = datetime(2026, 12, 22, 10, 30, tzinfo=SHANGHAI)
    slots = find_free_slots(busy, target_date=date(2026, 12, 22), duration_minutes=60, now_local=now_local, max_slots=5)
    assert slots
    for slot in slots:
        assert slot.start > now_local
        for b in busy:
            assert slot.end <= b.start or slot.start >= b.end
    # 11:00-12:00 and 13:30-14:30 should be picked, never overlapping 15:00-16:30
    starts = [(s.start.hour, s.start.minute) for s in slots]
    assert (11, 0) in starts
    assert (13, 30) in starts
    assert (15, 0) not in starts
    assert (16, 0) not in starts


def test_solo_freebusy_summary_line():
    res = FreebusyResult("ok", (AttendeeFreebusy("u1", "本人", "free"),))
    assert res.summary_line() == "已查忙闲：本人在该时段空闲"


def test_conflict_confirmation_card_shows_three_buttons_and_parses_reschedule():
    base_spec = ConfirmationCardSpec(
        task_command="calendar_write",
        tool="calendar.create",
        provider="dingtalk-open-api",
        title="请确认创建会议日程",
        subject="Eureka会议测试",
        details=("忙闲核验：存在冲突：本人（15:00-16:00 忙碌）",),
        notice="请在 5 分钟内确认。",
        confirm_command="/confirm-calendar",
        attention="⚠️ 有参会人存在时间冲突",
        reschedule_draft={"summary": "Eureka会议测试", "date": "2026-12-22", "duration_minutes": 60, "attendees": []},
    )
    card = build_pending_card(base_spec)
    actions = card["contents"][2]["actions"]
    assert [a["id"] for a in actions] == [ACTION_CONFIRM, ACTION_RESCHEDULE, ACTION_CANCEL]
    assert [a["label"]["text"] for a in actions] == ["强行确认", "换时间", "取消"]

    # Round-trip spec serialization preserves reschedule_draft
    restored = ConfirmationCardSpec.from_dict(base_spec.to_dict())
    assert restored.reschedule_draft == base_spec.reschedule_draft

    # Non-conflict card keeps 2 buttons
    no_conflict = ConfirmationCardSpec(
        task_command="calendar_write", tool="calendar.create", provider="dingtalk-open-api",
        title="请确认创建日程", subject="普通日程", details=(), notice="请在 5 分钟内确认。",
        confirm_command="/confirm-calendar",
    )
    two_actions = build_pending_card(no_conflict)["contents"][2]["actions"]
    assert [a["id"] for a in two_actions] == [ACTION_CONFIRM, ACTION_CANCEL]
    assert [a["label"]["text"] for a in two_actions] == ["确认执行", "取消"]

    # Callback parsing recognizes reschedule
    op_id = uuid4()
    cb = parse_dingtalk_card_callback({
        "corpId": "corp1",
        "outTrackId": str(op_id),
        "userId": "u1",
        "content": json.dumps({"cardPrivateData": {"actionIds": [ACTION_RESCHEDULE], "params": {"action": "reschedule"}}}),
    })
    assert cb.action == "reschedule"
    assert cb.operation_id == op_id


@pytest.mark.parametrize("params,reason", [
    ({"fromConfig": "private-fixture"}, "card_surface"),
    ({"form": "form_update"}, "form_update_marker"),
    ({}, "missing_form"),
])
def test_reschedule_non_submit_clicks_are_classified_without_values(params, reason):
    ignored = []
    assert parse_stream_form_callback({
        "userId": "A", "outTrackId": f"q{uuid4().hex}-{'A' * 22}", "content": {"params": params},
    }, on_ignored=ignored.append) is None
    assert ignored == [reason]


@pytest.mark.parametrize("cleared", [None, "", 0, {"value": "0"}])
def test_reschedule_cleared_picker_leaves_recommendation_selected(cleared):
    selected = "S0-" + "B" * 22
    callback = parse_stream_form_callback({
        "userId": "A", "outTrackId": f"q{uuid4().hex}-{'A' * 22}",
        "content": {"params": {"form": json.dumps({
            FORM_FIELD_NAME: selected, CUSTOM_TIME_FIELD_NAME: cleared,
        })}},
    })
    assert callback.custom_text is None and callback.selected_indices == (selected,)


def test_reschedule_form_card_renders_select_and_datetime_picker():
    batch_id = uuid4()
    spec = SimpleNamespace(
        title="请选择新的会议时间",
        description="已自动排除忙碌时间",
        field_label="推荐空闲时段（单选）",
        field_type="SELECT",
        items=(BatchOption("S0-token", "12-22 14:00–15:00（全员空闲）", "S0"),),
        custom_text_label="或点选其他时间（选填）",
        custom_text_placeholder="点击选择日期和时间",
        custom_field_type="DATETIME",
    )
    params = build_form_card_params(batch_id, spec)
    fields = json.loads(params["form"])["fields"]
    assert len(fields) == 2
    assert fields[0]["name"] == FORM_FIELD_NAME and fields[0]["type"] == "SELECT" and fields[0]["required"] is False
    assert fields[1]["name"] == CUSTOM_TIME_FIELD_NAME and fields[1]["type"] == "DATETIME" and fields[1]["required"] is False

    # String datetime callback
    parsed = parse_stream_form_callback({
        "corpId": "corp1",
        "userId": "u1",
        "outTrackId": str(batch_id),
        "content": json.dumps({
            "cardPrivateData": {
                "params": {
                    "form": {
                        FORM_FIELD_NAME: "",
                        CUSTOM_TIME_FIELD_NAME: "2026-12-23 10:00",
                    },
                },
            },
        }),
    })
    assert parsed is not None
    assert parsed.selected_indices == ()
    assert parsed.custom_text == "2026-12-23 10:00"

    # Epoch-ms datetime callback (2026-12-23 10:00:00 +08:00)
    epoch_ms = int(datetime(2026, 12, 23, 10, 0, tzinfo=SHANGHAI).timestamp() * 1000)
    parsed_ms = parse_stream_form_callback({
        "corpId": "corp1",
        "userId": "u1",
        "outTrackId": str(batch_id),
        "content": json.dumps({
            "cardPrivateData": {
                "params": {"form": {CUSTOM_TIME_FIELD_NAME: epoch_ms}},
            },
        }),
    })
    assert parsed_ms is not None
    assert parsed_ms.custom_text == "2026-12-23 10:00"


def test_selected_reschedule_proposal_picks_slot_datetime_or_falls_through():
    asked = UserQuestions(
        known=[{"label": "主题", "value": "Eureka会议测试"}],
        questions=[{
            "question": "空闲时段（勾选一项）",
            "parameter": "reschedule_time",
            "multi_select": False,
            "options": ["12-22 14:00–15:00（全员空闲）", "12-22 16:30–17:30（全员空闲）"],
            "candidate_refs": ["T1", "T2"],
        }],
    )
    memory = LoopMemory()
    memory.facts["reschedule_draft"] = {
        "summary": "Eureka会议测试",
        "duration_minutes": 60,
        "time_zone": "Asia/Shanghai",
        "online_meeting": True,
        "attendees": [{"name": "熊关越"}],
        "slots": [
            {"start": "2026-12-22T14:00:00+08:00", "end": "2026-12-22T15:00:00+08:00"},
            {"start": "2026-12-22T16:30:00+08:00", "end": "2026-12-22T17:30:00+08:00"},
        ],
    }
    now = datetime(2026, 12, 21, 15, 30, tzinfo=SHANGHAI)
    previous = PendingQuestion.start(
        "创建日程「Eureka会议测试」", now,
        uuid4(), asked, business_tool="agent",
    )

    picked = selected_reschedule_proposal(previous, "B", memory, now=now)
    assert picked is not None
    req = parse_calendar_request(picked.calendar_request)
    assert req["start"] == datetime(2026, 12, 22, 16, 30, tzinfo=SHANGHAI)
    assert req["end"] == datetime(2026, 12, 22, 17, 30, tzinfo=SHANGHAI)
    assert req["online_meeting"] is True
    assert picked.calendar_attendee_names == ("熊关越",)

    # Concrete DATETIME picker value rebuilds deterministically
    picked_dt = selected_reschedule_proposal(previous, "2026-12-23 10:00", memory, now=now)
    assert picked_dt is not None
    req_dt = parse_calendar_request(picked_dt.calendar_request)
    assert req_dt["start"] == datetime(2026, 12, 23, 10, 0, tzinfo=SHANGHAI)
    assert req_dt["end"] == datetime(2026, 12, 23, 11, 0, tzinfo=SHANGHAI)

    # Past time raises PastMeetingTimeError immediately; free-form natural language falls through to LLM
    from eureka.agent.planner import PastMeetingTimeError
    with pytest.raises(PastMeetingTimeError):
        selected_reschedule_proposal(previous, "2026-12-21 10:00", memory, now=now)
    assert selected_reschedule_proposal(previous, "后天上午10点", memory, now=now) is None


def test_assemble_turn_keeps_write_tools_after_contact_read_completes():
    from eureka.agent.turn import assemble_turn

    caps = SimpleNamespace(
        calendar_enabled=True,
        calendar_write_enabled=True,
        todo_read_enabled=True,
        todo_write_enabled=True,
        todo_manage_enabled=True,
        contact_search_enabled=True,
        group_search_enabled=True,
        group_messages_enabled=True,
        doc_search_enabled=True,
        meeting_invite_enabled=True,
        form_card_enabled=True,
    )
    # After search_org_contacts finished with objectives=["contacts"], pending_outcomes() is ().
    # Write tools must remain available so post-disambiguation meeting creation can proceed.
    facts = {
        "objectives": ["contacts"],
        "goal_evidence": {"2": "contacts"},
        "discovered_tools": ["search_org_contacts"],
    }
    turn = assemble_turn(caps, facts, initial=True)
    tool_names = {tool.name for tool in turn.tools}
    assert "propose_my_calendar_event" in tool_names
    assert "propose_my_todo" in tool_names
    cal_tool = next(t for t in turn.tools if t.name == "propose_my_calendar_event")
    req_fields = set(cal_tool.parameters.get("required", ()))
    assert {"summary", "is_all_day", "start_at", "end_at", "online_meeting", "attendee_names"} <= req_fields
    assert "events" not in cal_tool.parameters["properties"]
    # Null optional fields pass cleanly on single-event proposal
    null_ok = cal_tool.parse_arguments({
        "summary": "纯单人会",
        "is_all_day": False,
        "start_at": "2026-12-22T15:00:00+08:00",
        "end_at": "2026-12-22T16:00:00+08:00",
        "online_meeting": None,
        "attendee_names": None,
    })
    assert null_ok.calendar_attendee_names == ()

    # When a declared read is still pending ahead of a write, writes still wait.
    pending_facts = {
        "objectives": ["calendar", "calendar_write"],
        "goal_evidence": {},
    }
    pending_turn = assemble_turn(caps, pending_facts, initial=False)
    pending_names = {tool.name for tool in pending_turn.tools}
    assert "propose_my_calendar_event" not in pending_names
    assert "list_my_calendar_events" in pending_names


def test_resolve_solo_calendar_proposal_opens_transaction_for_profile_subject(monkeypatch):
    from contextlib import contextmanager
    from eureka.tools import gateway, gateway_meeting
    from eureka.tools.gateway_meeting import resolve_solo_calendar_proposal

    in_tx = {"active": False}

    class _FakeConn:
        @contextmanager
        def transaction(self):
            in_tx["active"] = True
            try:
                yield
            finally:
                in_tx["active"] = False

    def _fake_subject(_conn, _lease):
        assert in_tx["active"] is True
        return "u1"

    fake_source = SimpleNamespace(
        credential_ref="cred-1",
        access_token="tok",
        grant_is_current=lambda: True,
    )
    monkeypatch.setattr(gateway, "profile_subject", _fake_subject)
    monkeypatch.setattr(gateway, "resolve_own_calendar", lambda *a, **k: fake_source)
    monkeypatch.setattr(
        gateway,
        "query_freebusy_dws_mcp",
        lambda **kw: FreebusyResult("ok", (
            AttendeeFreebusy("u1", "本人", "busy", (
                BusyInterval(datetime(2026, 12, 22, 17, 0, tzinfo=SHANGHAI),
                             datetime(2026, 12, 22, 17, 30, tzinfo=SHANGHAI)),
            )),
        )),
    )
    req_text = "2026-12-22T17:00:00+08:00 2026-12-22T18:00:00+08:00 Asia/Shanghai 测试会"
    lease = SimpleNamespace(tenant="t1", installation="i1")
    oauth = SimpleNamespace(cipher=object(), client_id="cid", client_secret="csec")
    dws_mcp = SimpleNamespace(allows=lambda _p: True)

    out = resolve_solo_calendar_proposal(
        _FakeConn(), oauth, lease, req_text,
        pilot_actor="u1", dws_mcp=dws_mcp, expected_ref="cred-1",
    )
    parsed = parse_calendar_request(out)
    assert parsed["freebusy_note"].startswith("存在冲突：本人")


def test_prepare_calendar_confirmation_builds_reschedule_draft_from_string_plan_times(monkeypatch):
    from eureka.identity.authorization import Principal
    from eureka.integrations.dingtalk.calendar_write import calendar_write_plan
    from eureka.tasks import calendar_confirmation

    captured = {}
    principal = Principal("t1", "i1", "u1")
    source = SimpleNamespace(
        principal=principal,
        calendar_user_id="union-1",
        primary_calendar_id="primary",
        grant_is_current=lambda: True,
    )
    plan = calendar_write_plan(
        source,
        summary="测试会",
        start=datetime(2026, 12, 22, 17, 0, tzinfo=SHANGHAI),
        end=datetime(2026, 12, 22, 18, 0, tzinfo=SHANGHAI),
        time_zone="Asia/Shanghai",
    )
    lease = SimpleNamespace(tenant="t1", installation="i1", task_id=uuid4())
    monkeypatch.setattr(calendar_confirmation, "_require_owner", lambda *_a: ("u1", "conv1", "private", "calendar_write"))
    monkeypatch.setattr(calendar_confirmation, "offer_write", lambda *_a: SimpleNamespace(operation_id=uuid4(), nonce="n"))
    monkeypatch.setattr(
        calendar_confirmation,
        "store_confirmation_card_message",
        lambda _conn, _lease, _p, _offer, spec, _cipher, *, template: captured.setdefault("spec", spec),
    )

    calendar_confirmation.prepare_calendar_confirmation(
        object(), lease, source, plan, uuid4(), object(),
        preview_context={"freebusy_note": "存在冲突：本人（17:00-17:30 忙碌）"},
    )
    spec = captured["spec"]
    assert spec.attention == "⚠️ 本人在该时段存在时间冲突"
    assert spec.reschedule_draft["summary"] == "测试会"
    assert spec.reschedule_draft["date"] == "2026-12-22"
    assert spec.reschedule_draft["duration_minutes"] == 60


def test_robot_replies_recall_private_messages(monkeypatch):
    from eureka.integrations.dingtalk import reply as reply_mod
    from eureka.integrations.dingtalk.reply import RobotReplies

    calls = []

    class _Resp:
        def __init__(self, code, data):
            self.status_code = code
            self._data = data

        def json(self):
            return self._data

    def _fake_post(url, *, json=None, headers=None, **_kw):
        calls.append((url, json, headers))
        return _Resp(200, {"successResult": json["processQueryKeys"], "failedResult": {}})

    monkeypatch.setattr(reply_mod.requests, "post", _fake_post)
    client = RobotReplies("cid", "csec", "robot-1")
    monkeypatch.setattr(client, "_token", lambda: "tok-1")

    assert client.recall_private_messages(["pqk-1"]) is True
    assert calls[0][0].endswith("/v1.0/robot/otoMessages/batchRecall")
    assert calls[0][1] == {"robotCode": "robot-1", "processQueryKeys": ["pqk-1"]}
    assert client.recall_private_messages([]) is False

    monkeypatch.setattr(reply_mod.requests, "post", lambda *_a, **_k: _Resp(403, {}))
    assert client.recall_private_messages(["pqk-1"]) is False


def test_meeting_draft_edit_supports_pending_confirmation_card_and_recalls_old(monkeypatch):
    from eureka.identity.authorization import Principal
    from eureka.tasks import meeting_draft
    from eureka.tools.meeting_edits import meeting_edit_tool

    # 1. meeting_edit_tool supports append_attendees + summary + online_meeting
    tool = meeting_edit_tool("额外邀请熊关越，改成视频会议")
    prop = tool.parse_arguments({"append_attendees": ["熊关越"], "online_meeting": True})
    assert prop.calendar_modify == {"append_attendees": ["熊关越"], "online_meeting": True}

    # 2. handle_meeting_draft_edit edits WAITING calendar.create confirmation card & recalls old card
    op_id, task_id = uuid4(), uuid4()
    recalled = []
    cancelled = []
    resolved_calls = []

    monkeypatch.setattr(meeting_draft, "pending_meeting_selections", lambda *_a, **_k: ())
    monkeypatch.setattr(meeting_draft, "require_tool_dispatch", lambda *_a, **_k: None)
    monkeypatch.setattr(
        meeting_draft,
        "pending_calendar_confirmation",
        lambda *_a, **_k: {
            "operation_id": op_id,
            "task_id": task_id,
            "conversation": "conv-1",
            "raw_request": "2026-12-22T17:00:00+08:00 2026-12-22T18:00:00+08:00 Asia/Shanghai 冲突测试",
            "attendees": [],
            "process_query_key": "pqk-old-1",
        },
    )
    monkeypatch.setattr(
        meeting_draft,
        "_cancel_superseded_confirmation",
        lambda _conn, _p, _conv, oid, tid: (cancelled.append((oid, tid)) or True),
    )
    monkeypatch.setattr(
        meeting_draft,
        "_interpret_edit",
        lambda *_a, **_k: meeting_draft.DraftEdit(names=("熊关越",), online_meeting=True),
    )
    monkeypatch.setattr(
        meeting_draft,
        "resolve_meeting_proposal",
        lambda _conn, _oauth, _lease, revised, names, **_k: (
            resolved_calls.append((revised, names)),
            ("proposal", revised),
        )[1],
    )

    execution = SimpleNamespace(
        principal=Principal("t1", "i1", "u1"),
        credential_ref=uuid4(),
        received_at=datetime(2026, 12, 21, 17, 20, tzinfo=SHANGHAI),
    )
    caps = SimpleNamespace(calendar_write_enabled=True, meeting_invite_enabled=True, form_card_enabled=True)
    pilot = SimpleNamespace(actor="u1", cipher=object())
    planner = SimpleNamespace(select_read_tool=lambda *a, **k: None)
    sender = SimpleNamespace(recall_private_messages=lambda keys: recalled.extend(keys) or True)

    outcome, _ = meeting_draft.handle_meeting_draft_edit(
        object(), object(), execution, object(), "额外邀请熊关越",
        caps=caps, pilot=pilot, oauth=object(), dws_mcp=object(),
        planner=planner, checkpoint=object(), sender=sender,
    )
    assert outcome.kind == "calendar"
    assert cancelled == [(op_id, task_id)]
    assert recalled == ["pqk-old-1"]
    assert resolved_calls[0][1] == ("熊关越",)
    revised_parsed = parse_calendar_request(resolved_calls[0][0])
    assert revised_parsed["summary"] == "冲突测试"
    assert revised_parsed["online_meeting"] is True


def test_question_card_dual_selection_prefers_datetime_picker(monkeypatch):
    from contextlib import contextmanager
    from eureka.tasks import question_card
    from eureka.tasks.batch_selection import ParsedFormCallback

    queued = []

    class _FakeConn:
        @contextmanager
        def transaction(self):
            yield

        def execute(self, *_a, **_k):
            return None

    class _FakeCipher:
        def question_card_token(self, _p, _tid, label):
            return ("A" * 22)

        def credential_is_current(self, *_a):
            return True

    batch_id = uuid4()
    monkeypatch.setattr(question_card, "_row", lambda *_a, **_k: ("u1", "conv1", uuid4(), b"sealed", None, True, "ACCEPTED"))
    monkeypatch.setattr(question_card, "_lock_active_installation", lambda *_a: True)
    monkeypatch.setattr(question_card.memory_clear, "lock_context_scope", lambda *_a: None)
    monkeypatch.setattr(question_card.memory_clear, "context_task_current", lambda *_a: True)
    monkeypatch.setattr(question_card, "_receive", lambda _c, _ev, *, question, **_k: (queued.append(question), uuid4())[1])

    cb = ParsedFormCallback(
        corp_id="t1", batch_id=batch_id, user_id="u1", cancelled=False,
        selected_indices=(f"S0-{'A'*22}",), question_proof="A" * 22,
        out_track_id=f"q{batch_id.hex}-{'A'*22}", custom_text="2026-12-23 10:00",
    )
    binding = SimpleNamespace(tenant_id="t1", installation_id="i1")
    outcome = question_card.handle_question_form_callback(_FakeConn(), binding, cb, _FakeCipher())
    assert outcome.status == "submitted"
    assert queued == ["2026-12-23 10:00"]


def test_plan_to_calendar_request_converts_utc_plan_times_to_local_zone():
    from eureka.integrations.dingtalk.calendar_write import calendar_write_plan
    from eureka.tasks.meeting_draft import _plan_to_calendar_request
    from eureka.tools.meeting_edits import meeting_edit_tool

    source = SimpleNamespace(calendar_user_id="union-1", primary_calendar_id="primary")
    plan = calendar_write_plan(
        source,
        summary="冲突测试",
        start=datetime(2026, 12, 22, 17, 0, tzinfo=SHANGHAI),
        end=datetime(2026, 12, 22, 18, 0, tzinfo=SHANGHAI),
        time_zone="Asia/Shanghai",
    )
    # calendar_write_plan stores start/end in UTC (+00:00) while time_zone is Asia/Shanghai
    assert plan.arguments["start"].endswith("+00:00")
    raw = _plan_to_calendar_request(plan.arguments)
    assert raw is not None
    parsed = parse_calendar_request(raw)
    assert parsed["start"] == datetime(2026, 12, 22, 17, 0, tzinfo=SHANGHAI)
    assert parsed["end"] == datetime(2026, 12, 22, 18, 0, tzinfo=SHANGHAI)

    # meeting_edit_tool ignores explicit None values for unchanged optional fields
    tool = meeting_edit_tool("给该会议邀请熊关越")
    prop = tool.parse_arguments({
        "append_attendees": ["熊关越"],
        "date": None,
        "clock": None,
        "shift_minutes": None,
        "duration_minutes": None,
        "summary": None,
        "online_meeting": None,
    })
    assert prop.calendar_modify == {"append_attendees": ["熊关越"]}


def test_parse_stream_form_callback_reads_latest_rotated_fields_after_in_place_reset():
    from eureka.tasks.batch_selection import RESET_TIME_FIELD
    from eureka.tasks.question_card import question_reset_source
    from eureka.tasks.inbox import QUESTION_RESET_EVENT_PREFIX

    selected_new = "S0-" + "B" * 22
    reset_tok = "R" * 22
    track = f"q{uuid4().hex}-{'A' * 22}"

    # Highest generation field wins even if DingTalk retains stale old-generation keys
    cb = parse_stream_form_callback({
        "userId": "A",
        "outTrackId": track,
        "content": {"params": {"form": json.dumps({
            FORM_FIELD_NAME: "S1-" + "C" * 22,
            f"{FORM_FIELD_NAME}_r2": selected_new,
            CUSTOM_TIME_FIELD_NAME: "2026-12-22 18:00",
            f"{CUSTOM_TIME_FIELD_NAME}_r2": "",
        })}},
    })
    assert cb.selected_indices == (selected_new,)
    assert cb.custom_text is None
    assert cb.reset_token is None

    # Rotated reset checkbox also parses cleanly
    cb_reset = parse_stream_form_callback({
        "userId": "A",
        "outTrackId": track,
        "content": {"params": {"form": json.dumps({
            f"{RESET_TIME_FIELD}_r10": [reset_tok],
        })}},
    })
    assert cb_reset.reset_token == reset_tok

    tid = uuid4()
    assert question_reset_source(f"{QUESTION_RESET_EVENT_PREFIX}{tid}:abcdef123456") == tid
    assert question_reset_source(f"{QUESTION_RESET_EVENT_PREFIX}{tid}:not-hex!") is None
    assert question_reset_source("model-question-choice:" + str(tid)) is None


def test_emotion_reaction_marks_processing_then_completed(monkeypatch):
    from eureka.integrations.dingtalk import reply as reply_mod

    calls = []

    class _Resp:
        status_code = 200

    def _fake_post(url, *, headers, json, allow_redirects, timeout):
        calls.append((url, json["emotionName"], json["textEmotion"]["text"]))
        return _Resp()

    sender = reply_mod.RobotReplies("cid", "csec", "rob1")
    monkeypatch.setattr(sender, "_token", lambda: "tok")
    monkeypatch.setattr(reply_mod.requests, "post", _fake_post)

    assert sender.mark_received("cid-1", "msg-1") is True
    assert sender.mark_completed("cid-1", "msg-1") is True
    assert calls == [
        ("https://api.dingtalk.com/v1.0/robot/emotion/reply", "处理中", "处理中"),
        ("https://api.dingtalk.com/v1.0/robot/emotion/recall", "处理中", "处理中"),
        ("https://api.dingtalk.com/v1.0/robot/emotion/reply", "已完成", "已完成"),
    ]


def test_deliver_read_sends_private_notice_instead_of_truncating_in_form_card(monkeypatch):
    from eureka.tasks import delivery_handlers
    from eureka.tasks.calendar_read_reply import MESSAGE_TODO_NOTICE

    sent = []
    updated = []
    sender = SimpleNamespace(
        update_form_card=lambda **kw: (updated.append(kw), "ACCEPTED")[1],
        send_calendar_read_result=lambda dest, msg: (sent.append((dest, msg)), ("ACCEPTED", "pqk-1"))[1],
    )
    ctx = SimpleNamespace(
        conn=object(),
        principal=SimpleNamespace(tenant="T", installation="I", actor="A"),
        task_id=uuid4(),
        template=MESSAGE_TODO_NOTICE,
        kind="private",
        destination="A",
        form_card_enabled=True,
        question_card_cipher=object(),
        sender=sender,
    )
    monkeypatch.setattr(delivery_handlers, "question_result_track", lambda *_a, **_k: "q-track-1")
    msg = "• 主题：吃午饭2\n• 时长：30 分钟\n请问您想改到什么时间？"
    result = delivery_handlers._deliver_read(ctx, lambda *_a, **_k: msg, "send_calendar_read_result")
    assert result == ("ACCEPTED", "pqk-1")
    assert updated == []
    assert sent == [("A", msg)]
