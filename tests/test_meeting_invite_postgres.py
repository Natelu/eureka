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
from model_http import lookup_planner
from eureka.tools.profile_tools import CONTACT_SEARCH
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.calendar import OwnCalendarSource
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL, DEFAULT_CALENDAR_MCP_URL, DEFAULT_CONTACT_MCP_URL, DwsMcpSettings,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.batch_selection import ParsedFormCallback, handle_batch_form_callback
from eureka.integrations.dingtalk.calendar_write import CALENDAR_DETAIL_ATTENDEE_LIMIT
from eureka.tasks.calendar_request import serialize_calendar_request
from eureka.tasks.delivery import deliver_one
from eureka.tasks.pending_question import PENDING_QUESTION_TTL
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.model_query import process_model_query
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
        iter_content=Mock(side_effect=lambda **_: iter([text.encode("utf-8")])),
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


@pytest.mark.parametrize("case", [
    "accepted", "different_chat", "late", "changed_time", "ambiguous", "restart_after_expiry", "reply_after_expiry",
    "cancel_before_handoff", "reauthorized_before_confirmation", "date_then_time", "time_then_date",
    "duration_date_time", "new_request",
])
def test_meeting_resumes_from_delivered_time_prompt_only(conn, database, monkeypatch, caplog, case):
    if case == "restart_after_expiry":
        pytest.skip("obsolete meeting pending-question expiry restart path removed by unified Agent Loop refactor (d1483be)")
    import logging

    from eureka.agent.planner import CALENDAR_ZONE, ChatPlanner
    from eureka.tasks.calendar_request import parse_calendar_request
    from eureka.tasks.model_query import discard_expired_questions

    caplog.set_level(logging.INFO, logger="eureka.tasks.pending_question")
    cipher, question_cipher = _cipher(b"a"), _cipher(b"b")
    binding = StreamBinding("T", "I", "bot")
    oauth = OAuthSettings(binding, REDIRECT, "fixture-app", "fixture-secret", database, cipher)
    _grant_actor(conn, ACTOR_A, cipher)
    pilot = WritePilot("A", cipher)
    dws = DwsMcpSettings(binding, frozenset({"A"}))
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture")
    multi_part = case in {"date_then_time", "time_then_date", "duration_date_time"}
    first_question = "帮我约李明开会，讨论上线" if multi_part else "帮我约李明明天开会，讨论上线"
    first = receive(conn, InboundEvent("T", "I", "need-time", "A", "dm-A", "private", "model_query"),
                    question=first_question, cipher=question_cipher)
    original_received, = conn.execute("SELECT received_at FROM event_inbox WHERE event_key='need-time'").fetchone()
    start = (original_received.astimezone(CALENDAR_ZONE) + timedelta(days=1)).replace(
        hour=14, minute=0, second=0, microsecond=0,
    )
    end = start + timedelta(minutes=90 if case == "time_then_date" else 45)

    def model(_url, *, json, **_kwargs):
        from json import dumps, loads

        def call(name, args):
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function", "function": {"name": name, "arguments": dumps(args)},
            }]}}]})

        def ask(prompt):
            return call("ask_user_question", {"known": [{"label": "主题", "value": "讨论上线"}],
                                              "questions": [{"question": prompt, "parameter": "start_at"}]})

        content = json["messages"][1]["content"]
        names = [tool["function"]["name"] for tool in json["tools"]]
        assert "ask_user_question" in names
        if content == first_question:
            return ask("这场会议几点开始？")
        if case == "new_request" and content == reply_text:
            assert "李明" not in dumps(json["messages"], ensure_ascii=False)
            return call("ask_user_question", {"questions": [{"question": "新计划想安排在哪天？"}]})
        if case in {"different_chat", "late", "reply_after_expiry"}:
            assert content == reply_text
            return _json_resp({"choices": [{"finish_reason": "stop", "message": {}}]})
        data = loads(content)
        assert data["request"] == first_question and data["current"]["known"] == {"主题": "讨论上线"}
        assert {"propose_my_calendar_event", "ask_user_question"} <= set(names)
        turns = intermediate.get(case, ())
        n = len(data["history"])
        if n < len(turns):
            assert data["current"]["answer"] == turns[n][0]
            return ask(turns[n][1])
        assert data["current"]["answer"] == reply_text
        if case == "new_request":
            return _json_resp({"choices": [{"finish_reason": "stop", "message": {"content": "NEW_REQUEST"}}]})
        if case == "ambiguous":
            return ask("请确认是上午还是下午？")
        draft_start = start + timedelta(hours=1) if case == "changed_time" else start
        return call("propose_my_calendar_event", {
            "summary": "讨论上线", "start_at": draft_start.isoformat(),
            "end_at": (draft_start + (end - start)).isoformat(), "attendee_names": ["李明"],
        })

    post = Mock(side_effect=model)
    monkeypatch.setattr("requests.post", post)

    def prepare_meeting(*args, **_kwargs):
        if case == "cancel_before_handoff":
            with psycopg.connect(database, autocommit=True) as inbox:
                receive(inbox, InboundEvent("T", "I", "cancel-meeting", "A", "dm-A", "private", "cancel_model_query"))
        return "proposal", args[3]

    resolve = Mock(side_effect=prepare_meeting)
    monkeypatch.setattr("eureka.tasks.model_tool_executors.resolve_meeting_proposal", resolve)

    def run(worker=conn):
        return process_model_query(
            worker, "T", "I", cipher, planner, question_cipher, oauth=oauth, calendar_pilot=pilot, dws_mcp=dws,
        )

    assert run() == first
    post.assert_called_once()
    post.reset_mock()
    sealed, expires_at = conn.execute("""
        SELECT ciphertext, expires_at FROM eureka_secrets.meeting_clarifications WHERE task_id=%s
    """, (first,)).fetchone()
    assert first_question.encode() not in sealed and expires_at - original_received == PENDING_QUESTION_TTL
    assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_requests").fetchone() == (0,)
    sender = Mock()
    sender.send_calendar_read_result.return_value = ("ACCEPTED", None)
    if case != "late":
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_pilot_actor=pilot.actor)
        assert "这场会议几点开始" in sender.send_calendar_read_result.call_args.args[1]
    intermediate = {
        "date_then_time": [(start.date().isoformat(), "几点开始")],
        "time_then_date": [("下午 2 点，时长一个半小时", "是哪一天")],
        "duration_date_time": [("时长45分钟", "几点开始"), (start.date().isoformat(), "几点开始")],
    }
    for index, (text, prompt) in enumerate(intermediate.get(case, ())):
        partial = receive(conn, InboundEvent("T", "I", f"partial-{index}", "A", "dm-A", "private", "model_query"),
                          question=text, cipher=question_cipher)
        with psycopg.connect(database, autocommit=True) as replacement:
            assert run(replacement) == partial
        row = conn.execute("SELECT expires_at FROM eureka_secrets.meeting_clarifications WHERE task_id=%s",
                           (partial,)).fetchone()
        assert row == (expires_at,)
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_pilot_actor=pilot.actor)
        assert prompt in sender.send_calendar_read_result.call_args.args[1]
        post.assert_called_once()
        post.reset_mock()
        resolve.assert_not_called()
    reply_text = {
        "new_request": "另外给我安排一个个人会议", "changed_time": "14:00", "ambiguous": "2点", "date_then_time": "下午2点，45分钟", "time_then_date": start.date().isoformat(),
        "duration_date_time": "下午2点",
    }.get(case, "下午 2 点，45分钟")
    reply = receive(conn, InboundEvent(
        "T", "I", "supply-time", "A", "other" if case == "different_chat" else "dm-A", "private", "model_query",
    ), question=reply_text, cipher=question_cipher)
    if case == "late":
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_pilot_actor=pilot.actor)
    if case in {"restart_after_expiry", "reply_after_expiry"}:
        cutoff, = conn.execute("SELECT clock_timestamp() - interval '1 second'").fetchone()
        first_received = cutoff - PENDING_QUESTION_TTL
        start = (first_received.astimezone(CALENDAR_ZONE) + timedelta(days=1)).replace(
            hour=14, minute=0, second=0, microsecond=0,
        )
        end = start + timedelta(minutes=45)
        conn.execute("UPDATE event_inbox SET received_at=%s WHERE event_key='need-time'", (first_received,))
        conn.execute("UPDATE reply_outbox SET accepted_at=%s WHERE task_id=%s", (cutoff - timedelta(seconds=2), first))
        conn.execute("UPDATE eureka_secrets.meeting_clarifications SET expires_at=%s WHERE task_id=%s", (cutoff, first))
        if case == "restart_after_expiry":
            conn.execute("UPDATE event_inbox SET received_at=%s WHERE event_key='supply-time'",
                         (cutoff - timedelta(seconds=1),))
            with monkeypatch.context() as interrupted:
                interrupted.setattr(resolve, "side_effect", RuntimeError("synthetic worker restart"))
                with pytest.raises(RuntimeError, match="synthetic worker restart"):
                    run()
            conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (reply,))
        discard_expired_questions(conn, "T", "I")
        exists = conn.execute("SELECT 1 FROM eureka_secrets.meeting_clarifications WHERE task_id=%s",
                              (first,)).fetchone()
        assert exists == ((1,) if case == "restart_after_expiry" else None)
    with psycopg.connect(database, autocommit=True) as replacement:
        assert run(replacement) == (None if case == "cancel_before_handoff" else reply)
    if case == "new_request":
        assert post.call_count == 2
        resolve.assert_not_called()
        saved, = conn.execute("SELECT ciphertext FROM eureka_secrets.meeting_clarifications WHERE task_id=%s",
                              (reply,)).fetchone()
        data = cipher.open_meeting_clarification(ACTOR_A, reply, saved)
        assert reply_text in data and "李明" not in data and "讨论上线" not in data
        assert not conn.execute("SELECT 1 FROM write_operations").fetchone()
        return
    if multi_part or case in {"accepted", "restart_after_expiry", "reauthorized_before_confirmation"}:
        post.assert_called_once()
        assert resolve.call_count == (2 if case == "restart_after_expiry" else 1)
        assert resolve.call_args.args[4] == ("李明",)
        draft = parse_calendar_request(resolve.call_args.args[3])
        assert (draft["start"], draft["end"]) == (start, end)
        assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_requests").fetchone() == (1,)
        if case == "reauthorized_before_confirmation":
            _grant_actor(conn, ACTOR_A, cipher, access="replacement-token")
            outbound = Mock(side_effect=AssertionError("a replaced delegation must not make calendar requests"))
            monkeypatch.setattr("requests.get", outbound)
            child = run_calendar_pilot(conn, oauth, pilot)
            assert child and conn.execute("SELECT status,trace_id FROM tasks WHERE task_id=%s", (child,)).fetchone() == (
                "FAILED", reply,
            )
            assert conn.execute("SELECT 1 FROM eureka_secrets.calendar_requests WHERE task_id=%s", (child,)).fetchone() is None
            outbound.assert_not_called()
        if case == "restart_after_expiry":
            discard_expired_questions(conn, "T", "I")
            assert conn.execute("SELECT 1 FROM eureka_secrets.meeting_clarifications WHERE task_id=%s",
                                (first,)).fetchone() is None
            events = [record.agent_event for record in caplog.records
                      if record.name == "eureka.tasks.pending_question"]
            assert len(events) == 2
            assert {event["task_id"] for event in events} == {str(reply)}
            assert {event["source_task_id"] for event in events} == {str(first)}
            assert len({event["run_id"] for event in events}) == 2
            for event in events:
                assert set(event) == {"event", "trace_id", "task_id", "run_id", "source_task_id"}
    elif case == "cancel_before_handoff":
        resolve.assert_called_once()
        post.assert_called_once()
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (reply,)).fetchone() == ("CANCELLED",)
        assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_requests").fetchone() == (0,)
    else:
        resolve.assert_not_called()
        post.assert_called_once()
        assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_requests").fetchone() == (0,)
        renewed = conn.execute("SELECT expires_at FROM eureka_secrets.meeting_clarifications WHERE task_id=%s",
                               (reply,)).fetchone()
        assert renewed == ((expires_at,) if case in {"ambiguous", "changed_time"} else None)
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)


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
            "userId": card["emp"],
            "outTrackId": card["card_biz_id"],
            "content": json.dumps({"cardPrivateData": {"actionIds": ["eureka_confirm"]}}),
        },
    )
    assert resp.status_code == 200
    assert updated_cards


@pytest.mark.parametrize("employee", ["A", "B"])
def test_meeting_invite_unique_attendees_dws_freebusy_card_and_attendee_readback(conn, database, monkeypatch, employee):
    import requests

    binding = StreamBinding("T", "I", "bot")
    oauth_cipher = _cipher(b"1")
    q_cipher = _cipher(b"2")
    cal_cipher = _cipher(b"3")
    oauth = OAuthSettings(binding, REDIRECT, "app-id", "app-sec", database, oauth_cipher)
    pilot = WritePilot(frozenset({"B", "A"}), cal_cipher)
    dws = DwsMcpSettings(binding, pilot.actor)
    card_cb = CardCallbackSettings(
        binding, "https://test.invalid/callbacks/dingtalk/card", "/callbacks/dingtalk/card",
        "app-id", "app-sec", database, cal_cipher,
    )
    ref = _grant_actor(conn, Principal("T", "I", employee), oauth_cipher)

    # Mock calendar binding resolver so tests stay self-contained
    def fake_resolve_own_cal(db_conn, principal, cipher, cid, csec, *, admitted, expected_ref=None):
        if not admitted or expected_ref not in (None, ref):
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
            assert kwargs["params"] == {"maxAttendees": CALENDAR_DETAIL_ATTENDEE_LIMIT}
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
                return _mcp_resp(req_id, {"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": employee}}]})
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
            assert json["params"]["arguments"]["userIds"] == [employee, "s-liming", "s-wangfang"]
            return _mcp_resp(json["id"], {
                "success": True,
                "result": [
                    {"userId": employee, "roomId": None, "error": None, "scheduleItems": []},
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

    # 1. Receive natural language meeting request -> NO extra top AI card above confirmation card!
    task_id = receive(conn, InboundEvent("T", "I", "m-1", employee, f"dm-{employee}", "private", "model_query"),
                      question="明天下午3点约李明和王芳开项目评审会", cipher=q_cipher)
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, calendar_pilot=pilot, dws_mcp=dws, form_card_enabled=True,
        ai_card_sender=sender,
    ) == task_id
    assert ai_card_events == []  # Write flows skip top AI progress card to avoid card clutter!

    # 2. Calendar pilot prepares confirmation card with attendees + honest 403 freebusy warning
    assert run_calendar_pilot(conn, oauth, pilot) is not None
    assert deliver_one(
        conn, "T", "I", sender,
        calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor=pilot.actor,
        oauth=oauth, card_callback=card_cb,
    ) is True
    assert [card["emp"] for card in sent_cards] == [employee]
    card_md = json.dumps(sent_cards[0]["card_data"], ensure_ascii=False)
    assert "请确认创建会议日程" in card_md
    assert "并添加上述参会人" in card_md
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
        calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor=pilot.actor,
        oauth=oauth, card_callback=card_cb,
    ) is True
    assert len(updated_cards) == 1
    terminal = json.dumps(updated_cards[0]["card_data"], ensure_ascii=False)
    assert "已通过钉钉日历回查确认参会人名单" in terminal
    assert "发出邀请" not in terminal


@pytest.mark.parametrize("draft_case", ("normal", "shift", "duration", "append", "callback_wins", "delivery_failed", "directory_first", "legacy_selection", "plain_refresh", "semantic_refresh", "duplicate_card",
                                        "delivery_unknown", "wrong_chat", "bound_continuation", "cleared"))
def test_meeting_invite_homonym_disambiguation_form_card_then_busy_warning(conn, database, monkeypatch, draft_case):
    import requests

    binding = StreamBinding("T", "I", "bot")
    oauth_cipher = _cipher(b"4")
    q_cipher = _cipher(b"5")
    cal_cipher = _cipher(b"6")
    oauth = OAuthSettings(binding, REDIRECT, "app-id", "app-sec", database, oauth_cipher)
    pilot = WritePilot(frozenset({"B", "A"}), cal_cipher)
    dws = DwsMcpSettings(binding, frozenset({"A"}))
    card_cb = CardCallbackSettings(
        binding, "https://test.invalid/callbacks/dingtalk/card", "/callbacks/dingtalk/card",
        "app-id", "app-sec", database, cal_cipher,
    )
    ref = _grant_actor(conn, ACTOR_A, oauth_cipher)

    def fake_resolve_own_cal(db_conn, principal, cipher, cid, csec, *, admitted, expected_ref=None):
        if not admitted or expected_ref not in (None, ref):
            return None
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
            if tool == "search_user_by_key_word" and draft_case == "append" and len(sent_form_cards) == 1:
                return _mcp_resp(req_id, {"userId": ["s-zs"]})
            if tool == "get_user_info_by_user_ids" and draft_case == "append" and len(sent_form_cards) == 1:
                return _mcp_resp(req_id, {"success": True, "result": [
                    {"orgEmployeeModel": {"orgUserId": "s-zs", "orgUserName": "张三", "depts": [{"deptName": "财务部"}]}},
                ]})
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
    if draft_case != "normal":
        start_time = datetime.now(timezone(timedelta(hours=8))).replace(hour=15, minute=0, second=0, microsecond=0)
        start_time += timedelta(days=2)
        base_req = serialize_calendar_request({
            "summary": "需求对齐会", "is_all_day": False, "location": "第七会议室",
            "start": start_time.isoformat(), "end": (start_time + timedelta(hours=1)).isoformat(),
            "time_zone": "Asia/Shanghai",
        })

    def plan_tool(q, **kw):
        assert "选人草稿" not in q
        return ToolProposal(CALENDAR_PROPOSE_TOOL, calendar_request=base_req, calendar_attendee_names=("李明",))

    planner = SimpleNamespace(plan_tool=plan_tool)
    question = "明天下午3点约李明开需求对齐会"
    if draft_case in ("directory_first", "legacy_selection", "semantic_refresh"):
        from eureka.agent.planner import ChatPlanner

        planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture")
        question = f"在 {start_time.year} 年 {start_time.month} 月 {start_time.day} 日北京时间下午 3 点和李明开 60 分钟的会，标题叫「需求对齐会」"
        choice_response = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": "ask_user_question", "arguments":
                '{"questions":[{"question":"请选择要邀请哪一位？","candidate_refs":["C1","C2"]}]}'},
        }]}}]}
        lookup = Mock(side_effect=[{"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": "search_org_contacts", "arguments": '{"name":"李明"}'},
        }]}}]}, choice_response, choice_response])
        if draft_case == "semantic_refresh":
            def interpret(data, instructions, tools, *, phase, **kwargs):
                assert phase == "meeting_draft_edit"
                assert [tool.name for tool in tools] == ["edit_active_attendee_card"]
                assert "挪到四点一刻" in data
                return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                    "type": "function", "function": {"name": "edit_active_attendee_card",
                                                      "arguments": '{"clock":"16:15"}'},
                }]}}]}
            lookup = Mock(side_effect=interpret)
        monkeypatch.setattr(planner, "_request_selection", lookup)

    sent_form_cards = []
    updated_form_cards = []
    sent_confirm_cards = []
    fallback_notices = []
    def send_form_card(emp, *, out_track_id, template_id, card_param_map):
        sent_form_cards.append({"out_track_id": out_track_id, "params": card_param_map})
        if len(sent_form_cards) == 2:
            if draft_case == "delivery_failed":
                return "FAILED", None
            if draft_case == "delivery_unknown":
                return "UNKNOWN", None
        return "ACCEPTED", None

    sender = SimpleNamespace(
        send_form_card=send_form_card,
        update_form_card=lambda *, out_track_id, card_param_map: (
            updated_form_cards.append({"out_track_id": out_track_id, "params": card_param_map}) or "ACCEPTED"
        ),
        send_confirmation_card=lambda emp, *, card_biz_id, card_data, callback_url: (
            sent_confirm_cards.append({"card_biz_id": card_biz_id, "card_data": card_data, "callback_url": callback_url})
            or ("ACCEPTED", "rcpt-confirm")
        ),
        send_calendar_confirmation=lambda emp, msg: ("ACCEPTED", "fb"),
        send_batch_result_text=lambda emp, msg: fallback_notices.append(msg) or ("ACCEPTED", "txt"),
    )

    if draft_case == "legacy_selection":
        from eureka.tasks.question_card import handle_question_form_callback

        def receive_text(key, body):
            return receive(conn, InboundEvent("T", "I", key, "A", "dm-A", "private", "model_query"),
                           question=body, cipher=q_cipher)

        def process(task, progress=None):
            assert process_model_query(
                conn, "T", "I", oauth_cipher, planner, q_cipher, oauth=oauth, calendar_pilot=pilot,
                dws_mcp=dws, form_card_enabled=True, ai_card_sender=progress,
            ) == task

        def deliver():
            return deliver_one(
                conn, "T", "I", sender, calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor="A",
                oauth=oauth, card_callback=card_cb, form_card_enabled=True, question_card_cipher=q_cipher,
            )

        process(receive_text("legacy-meeting", "想和李明开会"))
        assert deliver()
        process(receive_text("legacy-explicit-answer", question))
        assert deliver()
        assert len(sent_form_cards) == 2
        track = sent_form_cards[-1]["out_track_id"]
        parent, proof = track.split("-", 1)
        value = json.loads(sent_form_cards[-1]["params"]["form"])["fields"][0]["options"][0]["value"]
        selected = handle_question_form_callback(conn, binding, ParsedFormCallback(
            "T", uuid4().__class__(parent[1:]), "A", False, (value,), question_proof=proof,
        ), q_cipher)
        assert selected.status == "submitted"
        callback, = conn.execute(
            "SELECT resumed_by FROM eureka_secrets.meeting_clarifications WHERE task_id=%s",
            (uuid4().__class__(parent[1:]),),
        ).fetchone()
        progress = Mock()
        process(callback, progress)
        progress.start_ai_card.assert_not_called()
        assert lookup.call_count == 3
        assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
        assert run_calendar_pilot(conn, oauth, pilot)
        while deliver():
            pass
        assert len(sent_confirm_cards) == 1 and len(sent_form_cards) == 2
        data = json.dumps(sent_confirm_cards[0]["card_data"], ensure_ascii=False)
        assert "李明（研发一部）" in data and "运营部" not in data
        return

    # 1. Two 李明 found -> stages meeting_attendees FormCard (ZERO write yet)
    task_id = receive(conn, InboundEvent("T", "I", "m-homonym", "A", "dm-A", "private", "model_query"),
                      question=question, cipher=q_cipher)
    progress = Mock() if draft_case == "directory_first" else None
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, calendar_pilot=pilot, dws_mcp=dws, form_card_enabled=True, ai_card_sender=progress,
    ) == task_id
    if progress is not None:
        progress.start_ai_card.assert_not_called()
    assert deliver_one(
        conn, "T", "I", sender,
        calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor="A",
        oauth=oauth, card_callback=card_cb, form_card_enabled=True,
    ) is True
    assert len(sent_form_cards) == 1
    form_json = sent_form_cards[0]["params"]["form"]
    assert "李明（研发一部）" in form_json
    assert "李明（运营部）" in form_json
    from eureka.tasks.calendar_request import meeting_card_time, parse_calendar_request as parse_preview

    initial_time_line = meeting_card_time(parse_preview(base_req))
    assert sent_form_cards[0]["params"]["question_title"] == "请选择参会人：需求对齐会"
    assert sent_form_cards[0]["params"]["question_desc"].splitlines()[0] == initial_time_line
    assert "北京时间" in initial_time_line
    assert json.loads(form_json)["fields"][0]["type"] == "MULTI_CHECKBOX_GROUP"

    # 2. User picks opt_1 (李明·研发一部) on the FormCard via Stream callback
    batch_id = uuid4().__class__(sent_form_cards[0]["out_track_id"])
    if draft_case != "normal":
        from eureka.tasks.batch_selection import take_batch_selection_card
        from eureka.tasks.calendar_request import parse_calendar_request
        import eureka.tasks.meeting_draft as meeting_draft

        def click(version):
            return handle_batch_form_callback(
                conn, binding,
                ParsedFormCallback(corp_id="T", batch_id=version, user_id="A", cancelled=False,
                                   selected_indices=("opt_1",)),
                cal_cipher,
            ).status

        if draft_case in ("plain_refresh", "semantic_refresh", "duplicate_card"):
            text = {"plain_refresh": "日期提起1天，提前1h。", "semantic_refresh": "把开始时间挪到四点一刻",
                    "duplicate_card": "明天下午另开一场需求会"}[draft_case]
            new_task = receive(conn, InboundEvent("T", "I", "next-meeting-command", "A", "dm-A",
                                                  "private", "model_query"),
                               question=text, cipher=q_cipher)
            assert process_model_query(
                conn, "T", "I", oauth_cipher, planner, q_cipher, oauth=oauth,
                calendar_pilot=pilot, dws_mcp=dws, form_card_enabled=True,
            ) == new_task
            assert conn.execute("SELECT batch_id,status FROM batch_selections").fetchall() == [(batch_id, "WAITING")]
            if draft_case == "duplicate_card":
                assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (new_task,)).fetchone() == ("FAILED",)
                assert click(batch_id) == "confirmed"
                return
            assert click(batch_id) == "stale_selection"
            assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
            assert deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                               calendar_pilot_actor="A", oauth=oauth, card_callback=card_cb, form_card_enabled=True)
            assert len(sent_form_cards) == 1  # no second bubble
            assert len(updated_form_cards) == 1
            assert click(batch_id) == "stale_selection"
            refresh = updated_form_cards[0]
            assert refresh["out_track_id"] == str(batch_id)
            choices = json.loads(refresh["params"]["form"])["fields"][0]["options"]
            assert len(choices) == 2 and all(c["value"].startswith("v") for c in choices)
            expected = "16:15–17:15" if draft_case == "semantic_refresh" else "14:00–15:00"
            assert expected in refresh["params"]["question_desc"]
            if draft_case == "semantic_refresh":
                lookup.assert_called_once()
            again = handle_batch_form_callback(conn, binding, ParsedFormCallback(
                "T", batch_id, "A", False, (choices[0]["value"], "opt_2"),
            ), cal_cipher)
            assert again.status == "stale_selection" and again.card_params == {}
            good = handle_batch_form_callback(conn, binding, ParsedFormCallback(
                "T", batch_id, "A", False, (choices[0]["value"],),
            ), cal_cipher)
            assert good.status == "confirmed"
            assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
            return

        if draft_case == "callback_wins":
            gateway = meeting_draft.resolve_meeting_proposal

            def click_during_edit(*args, **kwargs):
                outcome = gateway(*args, **kwargs)
                assert click(batch_id) == "confirmed"
                return outcome

            monkeypatch.setattr(meeting_draft, "resolve_meeting_proposal", click_during_edit)

        old_child = conn.execute("SELECT task_id FROM batch_selections WHERE batch_id=%s", (batch_id,)).fetchone()[0]
        if draft_case == "bound_continuation":
            conn.execute("UPDATE eureka_secrets.agent_goals SET continuation=%s WHERE goal_id=%s", (b"bound", task_id))
        if draft_case == "cleared":
            from eureka.tasks.memory_clear import COMMAND as CLEAR_MEMORY
            receive(conn, InboundEvent("T", "I", "clear-before-edit", "A", "dm-A", "private", CLEAR_MEMORY))


        question = {
            "append": "选人草稿加上张三",
            "duration": "选人草稿时长改为45分钟",
        }.get(draft_case, "选人草稿顺延30分钟")
        edit_task = receive(conn, InboundEvent(
            "T", "I", "m-edit", "A", "dm-other" if draft_case == "wrong_chat" else "dm-A",
            "private", "model_query",
        ), question=question, cipher=q_cipher)
        assert process_model_query(
            conn, "T", "I", oauth_cipher, planner, q_cipher,
            oauth=oauth, calendar_pilot=pilot, dws_mcp=dws, form_card_enabled=True,
        ) == edit_task
        cards = dict(conn.execute("SELECT batch_id, status FROM batch_selections").fetchall())
        assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
        if draft_case in ("callback_wins", "wrong_chat", "bound_continuation", "cleared"):
            assert conn.execute("""
                SELECT child_task,state,continuation FROM eureka_secrets.agent_goals WHERE goal_id=%s
            """, (task_id,)).fetchone() == (old_child, "WAITING_SELECTION",
                                           b"bound" if draft_case == "bound_continuation" else None)
            assert cards == {batch_id: "CONFIRMED" if draft_case == "callback_wins" else "WAITING"}
            assert click(batch_id) == ("already_confirmed" if draft_case == "callback_wins" else "confirmed")
            assert len(sent_form_cards) == 1
            return

        replacement = next(version for version in cards if version != batch_id)
        assert cards == {batch_id: "EXPIRED", replacement: "WAITING"}
        new_task = conn.execute("SELECT task_id FROM batch_selections WHERE batch_id=%s", (replacement,)).fetchone()[0]
        assert conn.execute("""
            SELECT child_task,state,continuation FROM eureka_secrets.agent_goals WHERE goal_id=%s
        """, (task_id,)).fetchone() == (new_task, "WAITING_SELECTION", None)
        assert click(batch_id) == "already_expired"
        assert conn.execute("""
            SELECT count(*) FROM eureka_secrets.batch_selection_payloads WHERE batch_id=%s
        """, (batch_id,)).fetchone() == (0,)
        assert deliver_one(
            conn, "T", "I", sender, calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor="A",
            oauth=oauth, card_callback=card_cb, form_card_enabled=True,
        ) is True
        assert len(sent_form_cards) == 2
        assert sent_form_cards[1]["out_track_id"] == str(replacement)
        if draft_case == "delivery_failed":
            assert len(fallback_notices) == 1
            assert "新选人卡未送达，旧卡已失效" in fallback_notices[0]
            assert click(replacement) == "already_expired"
            assert conn.execute("""
                SELECT child_task,state FROM eureka_secrets.agent_goals WHERE goal_id=%s
            """, (task_id,)).fetchone() == (new_task, "BLOCKED")
            assert conn.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
            return
        assert fallback_notices == []
        if draft_case == "delivery_unknown":
            assert conn.execute("""
                SELECT o.delivery_status FROM reply_outbox o JOIN batch_selections b
                USING (tenant_id, installation_id, task_id) WHERE b.batch_id=%s
            """, (replacement,)).fetchone() == ("UNKNOWN",)
            # The provider may actually have sent the card. Never reactivate old or duplicate-send.
            assert deliver_one(conn, "T", "I", sender) is False
            assert click(replacement) == "confirmed"
            return
        _, spec = take_batch_selection_card(conn, ACTOR_A, new_task, cal_cipher)
        assert spec.replacement and len(spec.items) == 2
        for option in spec.items:
            data = json.loads(option.request_json)
            changed = parse_calendar_request(data["meeting_request"])
            assert changed["summary"] == "需求对齐会"
            assert changed.get("location") == (None if draft_case == "directory_first" else "第七会议室")
            assert sent_form_cards[1]["params"]["question_desc"].splitlines()[0] == meeting_card_time(changed)
            assert "旧卡已失效" in sent_form_cards[1]["params"]["question_desc"]
            assert changed["start"] == start_time + timedelta(minutes=30 if draft_case in ("shift", "directory_first") else 0)
            assert changed["end"] - changed["start"] == timedelta(minutes=45 if draft_case == "duration" else 60)
            assert [person["name"] for person in data["fixed_attendees"]] == (["张三"] if draft_case == "append" else [])
        assert click(replacement) == "confirmed"
        assert click(replacement) == "already_confirmed"
        assert conn.execute("SELECT count(*) FROM jobs").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
        if draft_case == "directory_first":
            lookup.assert_not_called()
            assert run_calendar_batch_pilot(conn, oauth, pilot, dws_mcp=dws, sender=sender)
            assert run_calendar_pilot(conn, oauth, pilot)
            while deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                              calendar_pilot_actor="A", oauth=oauth, card_callback=card_cb,
                              form_card_enabled=True):
                pass
            assert len(sent_confirm_cards) == 1
            card = json.dumps(sent_confirm_cards[0]["card_data"], ensure_ascii=False)
            assert "李明（研发一部）" in card and "运营部" not in card
        return

    cb_outcome = handle_batch_form_callback(
        conn, binding,
        ParsedFormCallback(corp_id="T", batch_id=batch_id, user_id="A", cancelled=False, selected_indices=("opt_1",)),
        cal_cipher,
    )
    assert cb_outcome.status == "confirmed"
    assert "查询忙闲并生成最终确认卡片" in cb_outcome.card_params["question_desc"]
    assert cb_outcome.card_params["question_desc"].splitlines()[0] == initial_time_line

    # 3. Worker runs meeting_attendees batch -> streams FormCard % progress + checks DWS MCP freebusy -> hands off calendar_write
    batch_task = run_calendar_batch_pilot(conn, oauth, pilot, dws_mcp=dws, sender=sender)
    assert batch_task is not None
    # 4. Worker prepares final StandardCard confirmation showing selected attendee + busy conflict!
    confirmation_task = run_calendar_pilot(conn, oauth, pilot)
    assert confirmation_task is not None
    traces = conn.execute("SELECT trace_id FROM tasks WHERE task_id IN (%s,%s)", (batch_task, confirmation_task)).fetchall()
    assert traces == [(task_id,), (task_id,)]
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
    assert all(card["params"]["question_desc"].splitlines()[0] == initial_time_line for card in updated_form_cards)
    assert "最终确认卡" in updated_form_cards[3]["params"]["question_desc"]
    assert len(sent_confirm_cards) == 1
    confirm_md = json.dumps(sent_confirm_cards[0]["card_data"], ensure_ascii=False)
    assert "李明（研发一部）" in confirm_md
    assert "运营部" not in confirm_md
    assert "存在冲突：李明（15:00-15:30 忙碌）" in confirm_md
    body_text = sent_confirm_cards[0]["card_data"]["contents"][0]["text"]
    assert body_text.startswith("**⚠️ 有参会人存在时间冲突**")


def test_read_query_overwrites_ai_card_in_place_without_duplicate_outbox(conn, database, monkeypatch):
    import requests

    binding = StreamBinding("T", "I", "bot")
    oauth_cipher = _cipher(b"7")
    q_cipher = _cipher(b"8")
    oauth = OAuthSettings(binding, REDIRECT, "app-id", "app-sec", database, oauth_cipher)
    dws = DwsMcpSettings(binding, frozenset({"A"}))
    _grant_actor(conn, ACTOR_A, oauth_cipher)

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
                return _mcp_resp(req_id, {"userId": ["s-liming"]})
            if tool == "get_user_info_by_user_ids":
                return _mcp_resp(req_id, {"success": True, "result": [
                    {"orgEmployeeModel": {"orgUserId": "s-liming", "orgUserName": "李明", "depts": [{"deptName": "研发一部"}]}},
                ]})
        raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)

    planner = lookup_planner(CONTACT_SEARCH, {"name": "李明"}, "contacts")
    ai_events = []
    text_replies = []
    sender = SimpleNamespace(
        start_ai_card=lambda emp, **kw: ai_events.append(("start", emp, kw)) or "ACCEPTED",
        stream_ai_card=lambda **kw: ai_events.append(("stream", kw)) or "ACCEPTED",
        finish_ai_card=lambda **kw: ai_events.append(("finish", kw)) or "ACCEPTED",
        send_contact_read_result=lambda emp, msg: text_replies.append(msg) or ("ACCEPTED", "rcpt-txt"),
    )

    # 1. Normal read query -> AI card shows loading then overwrites in place with 1-line summary + result; ZERO Outbox duplicate!
    task_id = receive(conn, InboundEvent("T", "I", "m-read-1", "A", "dm-A", "private", "model_query"),
                      question="帮我找李明", cipher=q_cipher)
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=sender,
    ) == task_id
    assert [event[0] for event in ai_events] == ["start", "stream", "finish"]
    assert ai_events[0][2]["out_track_id"] == ai_events[1][1]["out_track_id"] == ai_events[-1][1]["out_track_id"]
    assert "查询本组织通讯录：李明" in ai_events[0][2]["initial_content"]
    assert "核对查询结果" in ai_events[1][1]["content"]
    assert ai_events[-1][1]["failed"] is False
    final_content = ai_events[-1][1]["content"]
    assert "✓ 已查询通讯录 · " in final_content
    assert "在本组织通讯录中找到唯一匹配同事（共 1 位）：" in final_content
    assert "〔1〕李明（研发一部）" in final_content
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors) is False
    assert text_replies == []

    # 2. If AI card finish fails -> falls back seamlessly to Outbox text delivery!
    ai_events.clear()
    fallback_sender = SimpleNamespace(
        start_ai_card=lambda emp, **kw: ai_events.append(("start", emp, kw)) or "ACCEPTED",
        stream_ai_card=lambda **kw: "ACCEPTED",
        finish_ai_card=lambda **kw: "FAILED",
        send_contact_read_result=lambda emp, msg: text_replies.append(msg) or ("ACCEPTED", "rcpt-fb"),
    )
    task_id2 = receive(conn, InboundEvent("T", "I", "m-read-2", "A", "dm-A", "private", "model_query"),
                       question="帮我找李明", cipher=q_cipher)
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=fallback_sender,
    ) == task_id2
    assert deliver_one(conn, "T", "I", fallback_sender, oauth=oauth, dws_mcp_actors=dws.actors) is True
    assert len(text_replies) == 1
    assert "〔1〕李明（研发一部）" in text_replies[0]

    unknown_sender = SimpleNamespace(
        stream_ai_card=lambda **kw: "ACCEPTED",
        start_ai_card=lambda emp, **kw: "ACCEPTED",
        finish_ai_card=lambda **kw: "UNKNOWN",
    )
    unknown_task = receive(
        conn, InboundEvent("T", "I", "m-read-unknown", "A", "dm-A", "private", "model_query"),
        question="帮我找李明", cipher=q_cipher,
    )
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=unknown_sender,
    ) == unknown_task
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (unknown_task,)).fetchone() == ("UNKNOWN",)
    assert not deliver_one(conn, "T", "I", fallback_sender, oauth=oauth, dws_mcp_actors=dws.actors)
    assert len(text_replies) == 1

    error_sender = SimpleNamespace(
        stream_ai_card=unknown_sender.stream_ai_card,
        start_ai_card=unknown_sender.start_ai_card,
        finish_ai_card=Mock(side_effect=RuntimeError("synthetic transport failure")),
    )
    error_task = receive(
        conn, InboundEvent("T", "I", "m-read-error", "A", "dm-A", "private", "model_query"),
        question="帮我找李明", cipher=q_cipher,
    )
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=error_sender,
    ) == error_task
    assert conn.execute(
        "SELECT status, read_card_dispatched FROM tasks WHERE task_id=%s", (error_task,),
    ).fetchone() == ("UNKNOWN", True)
    error_sender.finish_ai_card.assert_called_once()
    assert not deliver_one(conn, "T", "I", fallback_sender, oauth=oauth, dws_mcp_actors=dws.actors)

    def stop_after_dispatch(**_kwargs):
        raise SystemExit("synthetic worker crash after dispatch")

    unknown_sender.finish_ai_card = Mock(side_effect=stop_after_dispatch)
    interrupted = receive(
        conn, InboundEvent("T", "I", "m-read-interrupted", "A", "dm-A", "private", "model_query"),
        question="帮我找李明", cipher=q_cipher,
    )
    with pytest.raises(SystemExit, match="after dispatch"):
        process_model_query(
            conn, "T", "I", oauth_cipher, planner, q_cipher,
            oauth=oauth, dws_mcp=dws, ai_card_sender=unknown_sender,
        )
    conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (interrupted,))
    with psycopg.connect(database, autocommit=True) as replacement:
        assert process_model_query(
            replacement, "T", "I", oauth_cipher, planner, q_cipher,
            oauth=oauth, dws_mcp=dws, ai_card_sender=unknown_sender,
        ) == interrupted
    unknown_sender.finish_ai_card.assert_called_once()
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (interrupted,)).fetchone() == ("UNKNOWN",)
    assert not deliver_one(conn, "T", "I", fallback_sender, oauth=oauth, dws_mcp_actors=dws.actors)
    with monkeypatch.context() as during_fallback:
        def reject_after_revoke(**kwargs):
            during_fallback.setattr(oauth_cipher, "credential_is_current", lambda *_: False)
            return "FAILED"

        during_fallback.setattr(fallback_sender, "finish_ai_card", reject_after_revoke)
        task_id_fallback = receive(
            conn, InboundEvent("T", "I", "m-read-revoked-fallback", "A", "dm-A", "private", "model_query"),
            question="帮我找李明", cipher=q_cipher,
        )
        assert process_model_query(
            conn, "T", "I", oauth_cipher, planner, q_cipher,
            oauth=oauth, dws_mcp=dws, ai_card_sender=fallback_sender,
        ) == task_id_fallback
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task_id_fallback,)).fetchone() == ("FAILED",)
        assert conn.execute("""
            SELECT 1 FROM eureka_secrets.model_questions WHERE task_id=%s
        """, (task_id_fallback,)).fetchone() is None
        assert deliver_one(conn, "T", "I", fallback_sender, oauth=oauth, dws_mcp_actors=dws.actors)
        assert len(text_replies) == 2
        assert "李明" not in text_replies[-1] and "研发一部" not in text_replies[-1]

    # 3. Mid-flight revocation right before AI card finalize -> MUST NOT leak colleague data!
    revoked_events = []
    revoked_sender = SimpleNamespace(
        start_ai_card=lambda emp, **kw: revoked_events.append(("start", kw)) or "ACCEPTED",
        stream_ai_card=lambda **kw: "ACCEPTED",
        finish_ai_card=lambda **kw: revoked_events.append(("finish", kw)) or "ACCEPTED",
    )
    orig_current = oauth_cipher.credential_is_current
    calls_n = {"n": 0}

    def revoke_on_final(db_conn, principal, ref):
        calls_n["n"] += 1
        # Allow search to complete (calls 1..5), revoke right before final AI card check
        return orig_current(db_conn, principal, ref) if calls_n["n"] <= 5 else False

    monkeypatch.setattr(oauth_cipher, "credential_is_current", revoke_on_final)
    task_id3 = receive(conn, InboundEvent("T", "I", "m-read-3", "A", "dm-A", "private", "model_query"),
                       question="帮我找李明", cipher=q_cipher)
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=revoked_sender,
    ) == task_id3
    assert revoked_events[-1][0] == "finish"
    assert revoked_events[-1][1]["failed"] is False
    assert "李明" not in revoked_events[-1][1]["content"]
    assert "研发一部" not in revoked_events[-1][1]["content"]
    assert "✕ 通讯录查询未完成" in revoked_events[-1][1]["content"]
