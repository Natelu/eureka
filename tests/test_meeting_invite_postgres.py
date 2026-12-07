"""PostgreSQL end-to-end integration tests for C12 freebusy + C13 multi-attendee meetings."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from alembic import command
from alembic.config import Config
import psycopg
import pytest

from eureka.agent.planner import CALENDAR_PROPOSE_TOOL, ToolProposal
from eureka.apps.card_callback import CardCallbackSettings, card_callback_router
from eureka.apps.oauth_callback import OAuthSettings
from eureka.apps.write_pilot import WritePilot
from eureka.identity.authorization import Principal, begin_authorization, complete_authorization
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.calendar import OwnCalendarSource
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL, DEFAULT_CALENDAR_MCP_URL, DEFAULT_CONTACT_MCP_URL, DwsMcpSettings,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.batch_selection import ParsedFormCallback, handle_batch_form_callback
from eureka.tasks.calendar_request import serialize_calendar_request
from eureka.tasks.delivery import deliver_one
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.profile_check import process_model_query
from eureka.tools.gateway import run_calendar_batch_pilot, run_calendar_pilot

REDIRECT = "https://test.invalid/callbacks/dingtalk/oauth"
ACTOR_A = Principal("T", "I", "A")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_meeting"), cleanup_mode="stop")
    try:
        uri = server.get_uri()
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", uri)
            cfg = Config("alembic.ini")
            command.upgrade(cfg, "head")
            # Verify 0034 downgrade/upgrade round-trip explicitly.
            command.downgrade(cfg, "0033_contact_read_reply")
            command.upgrade(cfg, "head")
            yield uri
            with psycopg.connect(uri) as conn:
                conn.execute("TRUNCATE installations CASCADE")
            command.downgrade(cfg, "base")
    finally:
        server.cleanup()


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute("TRUNCATE installations CASCADE")
        connection.execute("INSERT INTO installations VALUES ('T', 'I', true)")
        yield connection


def _cipher(byte=b"m"):
    return CredentialCipher(b64encode(byte * 32).decode())


def _json_resp(payload, *, status=200):
    text = json.dumps(payload, ensure_ascii=False)
    return Mock(
        status_code=status,
        headers={"content-type": "application/json"},
        text=text,
        iter_content=Mock(return_value=iter([text.encode("utf-8")])),
        json=Mock(return_value=payload),
        close=Mock(),
    )


def _mcp_resp(req_id, inner):
    return _json_resp({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps(inner, ensure_ascii=False)}]},
    })


def _grant_actor(conn, principal: Principal, cipher: CredentialCipher, *, access="tok-a"):
    task_id = receive(conn, InboundEvent(
        principal.tenant, principal.installation, f"auth-{uuid4().hex[:8]}",
        principal.actor, "dm-A", "private", "authorize",
    ))
    state = begin_authorization(conn, principal, task_id, REDIRECT)
    ref = uuid4()
    exp = datetime.now(timezone.utc) + timedelta(hours=2)
    complete_authorization(
        conn, principal, state, REDIRECT, ref, exp,
        sealed_token=cipher.seal(principal, ref, access),
    )
    return ref


def _confirm_card_via_callback(database, binding, card_cb, sent_cards):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    card = sent_cards[-1]
    token = card["callback_url"].rsplit("/", 1)[-1]
    updated_cards = []
    app = FastAPI()
    app.include_router(card_callback_router(
        card_cb,
        card_updater=SimpleNamespace(
            update_confirmation_card=lambda *, card_biz_id, card_data: (
                updated_cards.append((card_biz_id, card_data)) or "ACCEPTED"
            ),
        ),
    ))
    client = TestClient(app)
    resp = client.post(
        f"/callbacks/dingtalk/card/{token}",
        json={
            "corpId": binding.tenant_id,
            "userId": "A",
            "outTrackId": card["card_biz_id"],
            "content": json.dumps({"cardPrivateData": {"actionIds": ["eureka_confirm"]}}),
        },
    )
    assert resp.status_code == 200
    assert updated_cards


def test_meeting_invite_unique_attendees_dws_freebusy_card_and_attendee_readback(conn, database, monkeypatch):
    import requests

    binding = StreamBinding("T", "I", "bot")
    oauth_cipher = _cipher(b"1")
    q_cipher = _cipher(b"2")
    cal_cipher = _cipher(b"3")
    oauth = OAuthSettings(binding, REDIRECT, "app-id", "app-sec", database, oauth_cipher)
    pilot = WritePilot("A", cal_cipher)
    dws = DwsMcpSettings(binding, frozenset({"A"}))
    card_cb = CardCallbackSettings(
        binding, "https://test.invalid/callbacks/dingtalk/card", "/callbacks/dingtalk/card",
        "app-id", "app-sec", database, cal_cipher,
    )
    ref = _grant_actor(conn, ACTOR_A, oauth_cipher)

    # Mock calendar binding resolver so tests stay self-contained
    def fake_resolve_own_cal(db_conn, principal, cipher, cid, csec, *, admitted):
        if not admitted:
            return None
        return OwnCalendarSource(
            principal, "union-self", "primary", "tok-a",
            lambda: oauth_cipher.credential_is_current(db_conn, principal, ref), ref,
        )

    import eureka.tools.gateway as gw
    monkeypatch.setattr(gw, "resolve_own_calendar", fake_resolve_own_cal)

    # Track DingTalk HTTP calls
    posted_events = []
    readback_calls = {"n": 0}

    def fake_get(url, *, headers=None, **kwargs):
        if url == DEFAULT_ADMISSION_URL:
            return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})
        if url.endswith("/events/ev-meeting-1"):
            readback_calls["n"] += 1
            # 1st readback simulates missing王芳 (incomplete attendee list) -> must NOT verify!
            if readback_calls["n"] == 1:
                attendees_returned = [
                    {"id": "union-self", "self": True},
                    {"id": "u-liming", "self": False},
                ]
            else:
                attendees_returned = [
                    {"id": "union-self", "self": True},
                    {"id": "u-liming", "self": False},
                    {"id": "u-wangfang", "self": False},
                ]
            return _json_resp({
                "id": "ev-meeting-1",
                "summary": "项目评审会",
                "isAllDay": False,
                "start": {"dateTime": "2026-12-08T15:00:00+08:00", "timeZone": "Asia/Shanghai"},
                "end": {"dateTime": "2026-12-08T16:00:00+08:00", "timeZone": "Asia/Shanghai"},
                "attendees": attendees_returned,
            })
        raise AssertionError(f"unexpected GET {url}")

    def fake_post(url, *, headers=None, json=None, params=None, **kwargs):
        if url == DEFAULT_CONTACT_MCP_URL:
            req_id = json["id"]
            tool = json["params"]["name"]
            args = json["params"]["arguments"]
            if tool == "get_current_user_profile":
                return _mcp_resp(req_id, {"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
            if tool == "search_user_by_key_word":
                kw = args["keyWord"]
                return _mcp_resp(req_id, {"userId": ["s-liming"] if kw == "李明" else ["s-wangfang"]})
            if tool == "get_user_info_by_user_ids":
                uid = args["user_id_list"][0]
                if uid == "s-liming":
                    return _mcp_resp(req_id, {"success": True, "result": [
                        {"orgEmployeeModel": {"orgUserId": "s-liming", "orgUserName": "李明", "depts": [{"deptName": "研发一部"}]}},
                    ]})
                return _mcp_resp(req_id, {"success": True, "result": [
                    {"orgEmployeeModel": {"orgUserId": "s-wangfang", "orgUserName": "王芳", "depts": [{"deptName": "产品部"}]}},
                ]})
        if url.endswith("/v1.0/oauth2/accessToken"):
            return _json_resp({"accessToken": "app-tok"})
        if url == "https://oapi.dingtalk.com/topapi/v2/user/get":
            sid = json["userid"]
            return _json_resp({"errcode": 0, "result": {"unionid": "u-liming" if sid == "s-liming" else "u-wangfang"}})
        if url == DEFAULT_CALENDAR_MCP_URL:
            assert json["params"]["name"] == "query_busy_status"
            assert json["params"]["arguments"]["userIds"] == ["A", "s-liming", "s-wangfang"]
            return _mcp_resp(json["id"], {
                "success": True,
                "result": [
                    {"userId": "A", "roomId": None, "error": None, "scheduleItems": []},
                    {"userId": "s-liming", "roomId": None, "error": None, "scheduleItems": []},
                    {"userId": "s-wangfang", "roomId": None, "error": None, "scheduleItems": []},
                ],
            })
        if url.endswith("/calendars/primary/events"):
            posted_events.append(json)
            return _json_resp({"id": "ev-meeting-1"})
        raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)

    base_req = serialize_calendar_request({
        "summary": "项目评审会", "is_all_day": False,
        "start": "2026-12-08T15:00:00+08:00", "end": "2026-12-08T16:00:00+08:00", "time_zone": "Asia/Shanghai",
    })
    planner = SimpleNamespace(
        plan_tool=lambda q, **kw: ToolProposal(
            CALENDAR_PROPOSE_TOOL, calendar_request=base_req, calendar_attendee_names=("李明", "王芳"),
        ) if kw.get("meeting_invite_enabled") else None,
    )

    sent_cards = []
    updated_cards = []
    ai_card_events = []
    sender = SimpleNamespace(
        start_ai_card=lambda emp, **kw: ai_card_events.append(("start", emp, kw)) or "ACCEPTED",
        stream_ai_card=lambda **kw: ai_card_events.append(("stream", kw)) or "ACCEPTED",
        finish_ai_card=lambda **kw: ai_card_events.append(("finish", kw)) or "ACCEPTED",
        send_confirmation_card=lambda emp, *, card_biz_id, card_data, callback_url: (
            sent_cards.append({"emp": emp, "card_biz_id": card_biz_id, "card_data": card_data, "callback_url": callback_url})
            or ("ACCEPTED", "rcpt-card-1")
        ),
        update_confirmation_card=lambda *, card_biz_id, card_data: (
            updated_cards.append({"card_biz_id": card_biz_id, "card_data": card_data}) or "ACCEPTED"
        ),
        send_calendar_confirmation=lambda emp, msg: ("ACCEPTED", "fb"),
        send_calendar_verified=lambda emp: ("ACCEPTED", "v"),
    )

    # 1. Receive natural language meeting request -> streams official AI card live steps -> hands off calendar_write
    task_id = receive(conn, InboundEvent("T", "I", "m-1", "A", "dm-A", "private", "model_query"),
                      question="明天下午3点约李明和王芳开项目评审会", cipher=q_cipher)
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, calendar_pilot=pilot, dws_mcp=dws, form_card_enabled=True,
        ai_card_sender=sender,
    ) == task_id
    assert ai_card_events[0][0] == "start"
    assert ai_card_events[0][2]["out_track_id"] == f"ai-{task_id}"
    assert "理解需求" in ai_card_events[0][2]["initial_content"]
    stream_contents = [ev[1]["content"] for ev in ai_card_events if ev[0] == "stream"]
    assert any("通讯录查找参会人（1/2）：李明" in c for c in stream_contents)
    assert any("通讯录查找参会人（2/2）：王芳" in c for c in stream_contents)
    assert any("核验参会人身份（2 人）" in c for c in stream_contents)
    assert any("查询参会人忙闲（本人、李明、王芳）" in c for c in stream_contents)
    assert ai_card_events[-1][0] == "finish"
    assert ai_card_events[-1][1]["failed"] is False
    assert "所有参会人均空闲" in ai_card_events[-1][1]["content"]

    # 2. Calendar pilot prepares confirmation card with attendees + honest 403 freebusy warning
    assert run_calendar_pilot(conn, oauth, pilot) is not None
    assert deliver_one(
        conn, "T", "I", sender,
        calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor="A",
        oauth=oauth, card_callback=card_cb,
    ) is True
    assert len(sent_cards) == 1
    card_md = json.dumps(sent_cards[0]["card_data"], ensure_ascii=False)
    assert "请确认创建会议日程" in card_md
    assert "李明（研发一部）" in card_md
    assert "王芳（产品部）" in card_md
    assert "已查忙闲：所有参会人在该时段均空闲" in card_md
    assert len(posted_events) == 0  # ZERO write before confirmation!

    # 3. User confirms on StandardCard -> Worker creates event with attendees -> 1st readback misses 王芳 -> retries -> 2nd readback verifies full attendee list!
    _confirm_card_via_callback(database, binding, card_cb, sent_cards)
    assert run_calendar_pilot(conn, oauth, pilot) is not None
    assert len(posted_events) == 1
    assert posted_events[0]["attendees"] == [{"id": "u-liming"}, {"id": "u-wangfang"}]
    assert readback_calls["n"] == 1
    # Still VERIFYING because 1st readback was missing u-wangfang!
    assert conn.execute("SELECT status FROM write_operations").fetchone()[0] == "VERIFYING"

    # Advance job availability for 2nd readback attempt (zero duplicate POST!)
    conn.execute("UPDATE jobs SET available_at = clock_timestamp() - interval '1 second'")
    assert run_calendar_pilot(conn, oauth, pilot) is not None
    assert len(posted_events) == 1  # Strictly single dispatch!
    assert readback_calls["n"] == 2
    assert conn.execute("SELECT status FROM write_operations").fetchone()[0] == "VERIFIED"

    # Terminal delivery refreshes confirmation card in place with attendee-verified label
    assert deliver_one(
        conn, "T", "I", sender,
        calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor="A",
        oauth=oauth, card_callback=card_cb,
    ) is True
    assert len(updated_cards) == 1
    assert "参会人名单" in json.dumps(updated_cards[0]["card_data"], ensure_ascii=False)


def test_meeting_invite_homonym_disambiguation_form_card_then_busy_warning(conn, database, monkeypatch):
    import requests

    binding = StreamBinding("T", "I", "bot")
    oauth_cipher = _cipher(b"4")
    q_cipher = _cipher(b"5")
    cal_cipher = _cipher(b"6")
    oauth = OAuthSettings(binding, REDIRECT, "app-id", "app-sec", database, oauth_cipher)
    pilot = WritePilot("A", cal_cipher)
    dws = DwsMcpSettings(binding, frozenset({"A"}))
    card_cb = CardCallbackSettings(
        binding, "https://test.invalid/callbacks/dingtalk/card", "/callbacks/dingtalk/card",
        "app-id", "app-sec", database, cal_cipher,
    )
    ref = _grant_actor(conn, ACTOR_A, oauth_cipher)

    def fake_resolve_own_cal(db_conn, principal, cipher, cid, csec, *, admitted):
        return OwnCalendarSource(
            principal, "union-self", "primary", "tok-a",
            lambda: oauth_cipher.credential_is_current(db_conn, principal, ref), ref,
        )

    import eureka.tools.gateway as gw
    monkeypatch.setattr(gw, "resolve_own_calendar", fake_resolve_own_cal)

    def fake_get(url, *, headers=None, **kwargs):
        if url == DEFAULT_ADMISSION_URL:
            return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})
        raise AssertionError(f"unexpected GET {url}")

    def fake_post(url, *, headers=None, json=None, params=None, **kwargs):
        if url == DEFAULT_CONTACT_MCP_URL:
            req_id = json["id"]
            tool = json["params"]["name"]
            if tool == "get_current_user_profile":
                return _mcp_resp(req_id, {"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
            if tool == "search_user_by_key_word":
                return _mcp_resp(req_id, {"userId": ["s-lm-rd", "s-lm-ops"]})
            if tool == "get_user_info_by_user_ids":
                return _mcp_resp(req_id, {"success": True, "result": [
                    {"orgEmployeeModel": {"orgUserId": "s-lm-rd", "orgUserName": "李明", "depts": [{"deptName": "研发一部"}]}},
                    {"orgEmployeeModel": {"orgUserId": "s-lm-ops", "orgUserName": "李明", "depts": [{"deptName": "运营部"}]}},
                ]})
        if url.endswith("/v1.0/oauth2/accessToken"):
            return _json_resp({"accessToken": "app-tok"})
        if url == "https://oapi.dingtalk.com/topapi/v2/user/get":
            return _json_resp({"errcode": 0, "result": {"unionid": "u-lm-rd"}})
        if url == DEFAULT_CALENDAR_MCP_URL:
            assert json["params"]["name"] == "query_busy_status"
            assert json["params"]["arguments"]["userIds"] == ["A", "s-lm-rd"]
            # Return 200 showing 研发一部李明 has a 15:00-15:30 conflict!
            return _mcp_resp(json["id"], {
                "success": True,
                "result": [
                    {"userId": "A", "roomId": None, "error": None, "scheduleItems": []},
                    {
                        "userId": "s-lm-rd", "roomId": None, "error": None,
                        "scheduleItems": [
                            {"start": {"date": None, "dateTime": "2026-12-08T15:00:00+08:00"}, "end": {"date": None, "dateTime": "2026-12-08T15:30:00+08:00"}, "status": "BUSY"},
                        ],
                    },
                ],
            })
        raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)

    base_req = serialize_calendar_request({
        "summary": "需求对齐会", "is_all_day": False,
        "start": "2026-12-08T15:00:00+08:00", "end": "2026-12-08T16:00:00+08:00", "time_zone": "Asia/Shanghai",
    })
    planner = SimpleNamespace(
        plan_tool=lambda q, **kw: ToolProposal(
            CALENDAR_PROPOSE_TOOL, calendar_request=base_req, calendar_attendee_names=("李明",),
        ),
    )

    sent_form_cards = []
    updated_form_cards = []
    sent_confirm_cards = []
    sender = SimpleNamespace(
        send_form_card=lambda emp, *, out_track_id, template_id, card_param_map: (
            sent_form_cards.append({"out_track_id": out_track_id, "params": card_param_map}) or ("ACCEPTED", None)
        ),
        update_form_card=lambda *, out_track_id, card_param_map: (
            updated_form_cards.append({"out_track_id": out_track_id, "params": card_param_map}) or "ACCEPTED"
        ),
        send_confirmation_card=lambda emp, *, card_biz_id, card_data, callback_url: (
            sent_confirm_cards.append({"card_biz_id": card_biz_id, "card_data": card_data, "callback_url": callback_url})
            or ("ACCEPTED", "rcpt-confirm")
        ),
        send_calendar_confirmation=lambda emp, msg: ("ACCEPTED", "fb"),
        send_batch_result_text=lambda emp, msg: ("ACCEPTED", "txt"),
    )

    # 1. Two 李明 found -> stages meeting_attendees FormCard (ZERO write yet)
    task_id = receive(conn, InboundEvent("T", "I", "m-homonym", "A", "dm-A", "private", "model_query"),
                      question="明天下午3点约李明开需求对齐会", cipher=q_cipher)
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, calendar_pilot=pilot, dws_mcp=dws, form_card_enabled=True,
    ) == task_id
    assert deliver_one(
        conn, "T", "I", sender,
        calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor="A",
        oauth=oauth, card_callback=card_cb, form_card_enabled=True,
    ) is True
    assert len(sent_form_cards) == 1
    form_json = sent_form_cards[0]["params"]["form"]
    assert "李明（研发一部）" in form_json
    assert "李明（运营部）" in form_json

    # 2. User picks opt_1 (李明·研发一部) on the FormCard via Stream callback
    batch_id = uuid4().__class__(sent_form_cards[0]["out_track_id"])
    cb_outcome = handle_batch_form_callback(
        conn, binding,
        ParsedFormCallback(corp_id="T", batch_id=batch_id, user_id="A", cancelled=False, selected_indices=("opt_1",)),
        cal_cipher,
    )
    assert cb_outcome.status == "confirmed"
    assert "查询忙闲并生成最终确认卡片" in cb_outcome.card_params["question_desc"]

    # 3. Worker runs meeting_attendees batch -> streams FormCard % progress + checks DWS MCP freebusy -> hands off calendar_write
    assert run_calendar_batch_pilot(conn, oauth, pilot, dws_mcp=dws, sender=sender) is not None
    # 4. Worker prepares final StandardCard confirmation showing selected attendee + busy conflict!
    assert run_calendar_pilot(conn, oauth, pilot) is not None
    while deliver_one(
        conn, "T", "I", sender,
        calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor="A",
        oauth=oauth, card_callback=card_cb, form_card_enabled=True,
    ):
        pass
    assert len(updated_form_cards) == 4  # 3 real step updates + final 已完成 update
    assert "核验参会人身份（1 人）" in updated_form_cards[0]["params"]["question_desc"]
    assert "查询参会人忙闲（本人、李明）" in updated_form_cards[1]["params"]["question_desc"]
    assert "生成会议确认卡片" in updated_form_cards[2]["params"]["question_desc"]
    assert updated_form_cards[3]["params"]["form_btn_text"] == "已完成"
    assert len(sent_confirm_cards) == 1
    confirm_md = json.dumps(sent_confirm_cards[0]["card_data"], ensure_ascii=False)
    assert "李明（研发一部）" in confirm_md
    assert "运营部" not in confirm_md
    assert "存在冲突：李明（15:00-15:30 忙碌）" in confirm_md
