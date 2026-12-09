"""PostgreSQL 16 integration tests for group detail queries and whole-group meeting confirmation handoff."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from alembic import command
from alembic.config import Config
import psycopg
import pytest

from eureka.apps.write_pilot import WritePilot
from eureka.identity.authorization import (
    Principal, begin_authorization, complete_authorization, revoke,
)
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.calendar import OwnCalendarSource
from eureka.integrations.dingtalk.calendar_freebusy import AttendeeFreebusy, FreebusyResult
from eureka.integrations.dingtalk.dws_group_details import (
    MCP_TOOL_CONVERSATION_INFO,
    MCP_TOOL_GROUP_MEMBERS,
    MCP_TOOL_USER_ID_BY_OPEN_ID,
)
from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings
from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
from eureka.tasks.delivery import deliver_one
from eureka.tasks.group_intent import GroupRouteDecision
from eureka.tasks.group_interaction import process_group_interaction
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.profile_check import process_model_query
from eureka.tools.calendar_tools import CALENDAR_PROPOSE_TOOL
from eureka.tools.gateway import GROUP_DETAIL_TOOL, run_calendar_pilot
from eureka.tools.proposals import ToolProposal

REDIRECT = "https://test.invalid/callbacks/dingtalk/oauth"

BINDING = StreamBinding("T", "I", "bot")
OAUTH_CIPHER = CredentialCipher(b64encode(b"o" * 32).decode())
QUESTION_CIPHER = CredentialCipher(b64encode(b"q" * 32).decode())
CAL_CIPHER = CredentialCipher(b64encode(b"c" * 32).decode())
GROUP_CID = "cid-team-01"


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_group_details"), cleanup_mode="stop")
    try:
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", server.get_uri())
            cfg = Config(str(Path("alembic.ini").resolve()))
            command.upgrade(cfg, "head")
            yield server.get_uri()
    finally:
        server.cleanup()


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute("TRUNCATE installations CASCADE")
        connection.execute("INSERT INTO installations VALUES ('T','I',true)")
        yield connection


def _grant_actor(conn, actor="A"):
    principal = Principal("T", "I", actor)
    task_id = receive(conn, InboundEvent(
        principal.tenant, principal.installation,
        f"auth-{actor}-{uuid4().hex[:8]}", actor, f"dm-{actor}", "private", "authorize",
    ))
    state = begin_authorization(conn, principal, task_id, REDIRECT)
    ref = uuid4()
    expires = datetime.now(timezone.utc) + timedelta(hours=2)
    complete_authorization(
        conn, principal, state, REDIRECT, ref, expires,
        sealed_token=OAUTH_CIPHER.seal(principal, ref, f"token-{actor}"),
    )
    return ref


def _send(conn, event_key, content, *, actor="A", private=False, mention=True):
    data = dict(
        senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId=event_key,
        senderId=f"s-{actor}", chatbotUserId="robot", senderStaffId=actor,
        conversationId=f"dm-{actor}" if private else GROUP_CID,
        conversationType="1" if private else "2", msgtype="text", isInAtList=mention,
        text={"content": content},
    )
    return accept_callback(
        conn, BINDING, BOT_TOPIC, data,
        authorization_enabled=True, profile_enabled=True,
        model_cipher=QUESTION_CIPHER,
        private_members={"A", "B"},
        group_interaction_enabled=True,
    )


def _mcp_resp(payload: dict, *, req_id: int = 1):
    envelope = {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        },
    }
    text = json.dumps(envelope, ensure_ascii=False)
    resp = Mock(status_code=200, headers={"content-type": "application/json"}, text=text)
    resp.iter_content = Mock(return_value=iter([text.encode("utf-8")]))
    resp.json = Mock(return_value=envelope)
    return resp


def _admission_ok():
    text = json.dumps({"success": True, "result": {"cliAuthEnabled": True}})
    resp = Mock(status_code=200, headers={"content-type": "application/json"}, text=text)
    resp.iter_content = Mock(return_value=iter([text.encode("utf-8")]))
    return resp


def test_group_at_bot_whole_group_meeting_resolves_members_and_creates_private_confirmation_card(conn, monkeypatch):
    grant_ref = _grant_actor(conn, "A")
    # Establish prior DM so group meeting immediately queues private workflow
    _send(conn, "dm-hello", "/help", actor="A", private=True)

    oauth = SimpleNamespace(binding=BINDING, cipher=OAUTH_CIPHER, client_id="cid", client_secret="sec")
    dws_mcp = DwsMcpSettings(BINDING, frozenset({"A"}), group_search_enabled=True, group_messages_enabled=True)
    cal_pilot = WritePilot(actor="A", cipher=CAL_CIPHER)

    planner = Mock()
    planner.route_group_request.return_value = GroupRouteDecision(
        "group_meeting",
        calendar_request="2026-12-10T15:00:00+08:00 2026-12-10T16:00:00+08:00 Asia/Shanghai 交流会",
    )
    planner.extract_meeting_request.side_effect = AssertionError("Layer 2 already extracted calendar_request in 1 call")

    # Mock DWS MCP endpoints for group info, members, openDingtalkId -> staffId, user info
    monkeypatch.setattr("requests.get", lambda url, **kw: _admission_ok())

    def fake_post(url, **kw):
        body = kw["json"]
        rid = body["id"]
        tool = body["params"]["name"]
        args = body["params"]["arguments"]
        if tool == "get_current_user_profile":
            return _mcp_resp({"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "userId": "A", "openDingTalkId": "oid-A"}}]}, req_id=rid)
        if tool == MCP_TOOL_CONVERSATION_INFO:
            assert args == {"openConversationId": GROUP_CID}
            return _mcp_resp({"success": True, "result": {"conversationInfo": {
                "openConversationId": GROUP_CID, "corpId": "T", "title": "项目测试群",
                "memberCount": 3, "ownerNick": "本人甲", "createAt": "2026-12-01 09:00:00", "singleChat": False,
            }}}, req_id=rid)
        if tool == MCP_TOOL_GROUP_MEMBERS:
            return _mcp_resp({"success": True, "result": {"hasMore": False, "list": [
                {"openDingtalkId": "oid-A", "memberEmpName": "本人甲", "memberRoleType": 1, "memberRoleDesc": "群主"},
                {"openDingtalkId": "oid-B", "memberEmpName": "同事乙", "memberRoleType": 3, "memberRoleDesc": "普通成员"},
                {"openDingtalkId": "oid-C", "memberEmpName": "同事丙", "memberRoleType": 3, "memberRoleDesc": "普通成员"},
            ]}}, req_id=rid)
        if tool == MCP_TOOL_USER_ID_BY_OPEN_ID:
            return _mcp_resp({"success": True, "user_id": {"oid-B": "staff-B", "oid-C": "staff-C"}[args["open_dingtalk_id"]]}, req_id=rid)
        if tool == "get_user_info_by_user_ids":
            return _mcp_resp({"success": True, "result": [
                {"orgEmployeeModel": {"corpId": "T", "userId": "staff-B", "orgUserName": "同事乙", "depts": [{"deptName": "研发部"}]}},
                {"orgEmployeeModel": {"corpId": "T", "userId": "staff-C", "orgUserName": "同事丙", "depts": [{"deptName": "产品部"}]}},
            ]}, req_id=rid)
        raise AssertionError(f"unexpected MCP tool {tool}")

    monkeypatch.setattr("requests.post", fake_post)
    monkeypatch.setattr(
        "eureka.tools.gateway.resolve_own_calendar",
        lambda conn, principal, cipher, cid, csec, admitted=True: OwnCalendarSource(
            principal=principal, calendar_user_id="union-A", primary_calendar_id="primary",
            access_token="token-A", grant_is_current=lambda: True, credential_ref=grant_ref,
        ),
    )
    monkeypatch.setattr(
        "eureka.tools.gateway.resolve_staff_union_ids",
        lambda cid, csec, staff_ids: {"staff-B": "union-B", "staff-C": "union-C"},
    )
    monkeypatch.setattr(
        "eureka.tools.gateway.query_freebusy_dws_mcp",
        lambda **kw: FreebusyResult("ok", (
            AttendeeFreebusy("A", "本人", "free"),
            AttendeeFreebusy("staff-B", "同事乙", "free"),
            AttendeeFreebusy("staff-C", "同事丙", "free"),
        )),
    )

    # 1. User @bot in group: "明天给群里所有人拉个会，下午3点，交流会"
    group_task = _send(conn, "grp-meet-1", "明天给群里所有人拉个会，下午3点，交流会", actor="A", private=False)
    assert process_group_interaction(
        conn, "T", "I", QUESTION_CIPHER, Mock(),
        oauth=oauth, dws_mcp=dws_mcp, public_groups={GROUP_CID},
        planner=planner, calendar_pilot=cal_pilot,
    ) == group_task
    # No calendar write yet; group only gets private notice
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
    assert conn.execute(
        "SELECT conversation_kind, template FROM reply_outbox WHERE task_id=%s", (group_task,),
    ).fetchall() == [("group", "group_interaction_v1")]

    # 2. Process the queued private group_interaction task -> resolves members & hands off to calendar_write
    private_task = process_group_interaction(
        conn, "T", "I", QUESTION_CIPHER, Mock(),
        oauth=oauth, dws_mcp=dws_mcp, public_groups={GROUP_CID},
        planner=planner, calendar_pilot=cal_pilot,
    )
    assert private_task is not None and private_task != group_task
    cal_rows = conn.execute(
        "SELECT t.task_id, e.command, e.conversation_kind FROM tasks t "
        "JOIN event_inbox e USING (tenant_id,installation_id,event_key) WHERE e.command='calendar_write'",
    ).fetchall()
    assert len(cal_rows) == 1 and cal_rows[0][2] == "private"

    # 3. Calendar pilot creates WAITING confirmation ledger + private confirmation reply (zero external writes)
    cal_task = run_calendar_pilot(conn, oauth, cal_pilot)
    assert cal_task == cal_rows[0][0]
    ops = conn.execute("SELECT status, dispatch_lease FROM write_operations").fetchall()
    assert ops == [("WAITING", None)]
    outbox = conn.execute(
        "SELECT conversation_kind, destination_ref, template FROM reply_outbox WHERE task_id=%s", (cal_task,),
    ).fetchall()
    assert outbox == [("private", "A", "calendar_confirmation_v1")]
    # Deliver private confirmation card and verify resolved group attendees + freebusy appear inside it
    sent_cards = []
    sender = SimpleNamespace(
        send_group_interaction=lambda kind, dest, msg: ("ACCEPTED", "grp-rcpt"),
        send_confirmation_card=lambda emp, *, card_biz_id, card_data, callback_url: (
            sent_cards.append(json.dumps(card_data, ensure_ascii=False)) or ("ACCEPTED", "card-rcpt")
        ),
        send_calendar_confirmation=lambda emp, msg: (sent_cards.append(msg) or ("ACCEPTED", "txt-rcpt")),
    )
    while deliver_one(
        conn, "T", "I", sender, oauth=oauth, group_cipher=QUESTION_CIPHER,
        calendar_confirmation_cipher=CAL_CIPHER, calendar_pilot_actor="A",
        card_callback=SimpleNamespace(callback_url="https://test.invalid/card", cipher=CAL_CIPHER),
    ):
        pass
    assert len(sent_cards) == 1
    assert "同事乙" in sent_cards[0] and "同事丙" in sent_cards[0] and "交流会" in sent_cards[0]
    assert "空闲" in sent_cards[0]


def test_private_dm_group_detail_and_group_meeting_with_revocation(conn, monkeypatch):
    grant_ref = _grant_actor(conn, "A")
    oauth = SimpleNamespace(binding=BINDING, cipher=OAUTH_CIPHER, client_id="cid", client_secret="sec")
    dws_mcp = DwsMcpSettings(BINDING, frozenset({"A"}), group_search_enabled=True, group_messages_enabled=True)
    cal_pilot = WritePilot(actor="A", cipher=CAL_CIPHER)

    monkeypatch.setattr("requests.get", lambda url, **kw: _admission_ok())

    def fake_post(url, **kw):
        rid = kw["json"]["id"]
        tool = kw["json"]["params"]["name"]
        if tool == "get_current_user_profile":
            return _mcp_resp({"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "userId": "A", "openDingTalkId": "oid-A"}}]}, req_id=rid)
        if tool == "search_groups":
            return _mcp_resp({"success": True, "result": {
                "hasMore": False,
                "groups": [{"corpId": "T", "openConversationId": GROUP_CID, "title": "项目测试群", "memberCount": 2}],
            }}, req_id=rid)
        if tool == MCP_TOOL_CONVERSATION_INFO:
            return _mcp_resp({"success": True, "result": {"conversationInfo": {
                "openConversationId": GROUP_CID, "corpId": "T", "title": "项目测试群",
                "memberCount": 2, "ownerNick": "本人甲", "createAt": "2026-12-01 09:00:00", "singleChat": False,
            }}}, req_id=rid)
        if tool == MCP_TOOL_GROUP_MEMBERS:
            return _mcp_resp({"success": True, "result": {"hasMore": False, "list": [
                {"openDingtalkId": "oid-A", "memberEmpName": "本人甲", "memberRoleType": 1, "memberRoleDesc": "群主"},
                {"openDingtalkId": "oid-B", "memberEmpName": "同事乙", "memberRoleType": 3, "memberRoleDesc": "普通成员"},
            ]}}, req_id=rid)
        raise AssertionError(f"unexpected tool {tool}")

    monkeypatch.setattr("requests.post", fake_post)

    # 1. Private DM: read group detail & members via Outbox
    planner = Mock()
    planner.plan_tool.return_value = ToolProposal(GROUP_DETAIL_TOOL, group_query="项目测试群")
    t1 = _send(conn, "dm-detail-1", "项目测试群有哪些人", actor="A", private=True)
    assert process_model_query(
        conn, "T", "I", OAUTH_CIPHER, planner, QUESTION_CIPHER,
        oauth=oauth, dws_mcp=dws_mcp, calendar_pilot=cal_pilot,
    ) == t1

    sender = Mock()
    sender.send_group_read_result.return_value = ("ACCEPTED", "pq-detail-1")
    assert deliver_one(
        conn, "T", "I", sender, oauth=oauth,
        group_search_actors=dws_mcp.actors, group_messages_actors=dws_mcp.actors,
    )
    sent_text = sender.send_group_read_result.call_args.args[1]
    assert "项目测试群" in sent_text and "本人甲（群主 · 本人）" in sent_text and "同事乙" in sent_text
    assert GROUP_CID not in sent_text

    # 2. Private DM: schedule whole-group meeting by group name (attendee_group_name)
    monkeypatch.setattr(
        "eureka.tools.gateway.resolve_own_calendar",
        lambda conn, principal, cipher, cid, csec, admitted=True: OwnCalendarSource(
            principal=principal, calendar_user_id="union-A", primary_calendar_id="primary",
            access_token="token-A", grant_is_current=lambda: True, credential_ref=grant_ref,
        ),
    )
    monkeypatch.setattr(
        "eureka.tools.gateway.resolve_staff_union_ids",
        lambda cid, csec, staff_ids: {"staff-B": "union-B"},
    )
    monkeypatch.setattr(
        "eureka.tools.gateway.query_freebusy_dws_mcp",
        lambda **kw: FreebusyResult("ok", (
            AttendeeFreebusy("A", "本人", "free"),
            AttendeeFreebusy("staff-B", "同事乙", "free"),
        )),
    )

    def fake_post_with_map(url, **kw):
        rid = kw["json"]["id"]
        tool = kw["json"]["params"]["name"]
        if tool == MCP_TOOL_USER_ID_BY_OPEN_ID:
            return _mcp_resp({"success": True, "user_id": "staff-B"}, req_id=rid)
        if tool == "get_user_info_by_user_ids":
            return _mcp_resp({"success": True, "result": [
                {"orgEmployeeModel": {"corpId": "T", "userId": "staff-B", "orgUserName": "同事乙", "depts": [{"deptName": "研发部"}]}},
            ]}, req_id=rid)
        return fake_post(url, **kw)

    monkeypatch.setattr("requests.post", fake_post_with_map)
    planner.plan_tool.return_value = ToolProposal(
        CALENDAR_PROPOSE_TOOL,
        calendar_request="2026-12-10T15:00:00+08:00 2026-12-10T16:00:00+08:00 Asia/Shanghai 项目例会",
        calendar_attendee_group_name="项目测试群",
    )
    t_meet = _send(conn, "dm-group-meet-1", "明天下午3点给项目测试群所有人拉个项目例会", actor="A", private=True)
    assert process_model_query(
        conn, "T", "I", OAUTH_CIPHER, planner, QUESTION_CIPHER,
        oauth=oauth, dws_mcp=dws_mcp, calendar_pilot=cal_pilot,
    ) == t_meet
    cal_task = run_calendar_pilot(conn, oauth, cal_pilot)
    assert cal_task is not None
    assert conn.execute("SELECT status, dispatch_lease FROM write_operations").fetchall() == [("WAITING", None)]

    # 3. Revoke A -> subsequent group detail request is denied with zero MCP calls
    revoke(conn, Principal("T", "I", "A"))
    monkeypatch.setattr("requests.post", Mock(side_effect=AssertionError("revoked user must not call MCP")))
    planner.plan_tool.return_value = ToolProposal(GROUP_DETAIL_TOOL, group_query="项目测试群")
    t2 = _send(conn, "dm-detail-revoked", "项目测试群有哪些人", actor="A", private=True)
    assert process_model_query(
        conn, "T", "I", OAUTH_CIPHER, planner, QUESTION_CIPHER,
        oauth=oauth, dws_mcp=dws_mcp, calendar_pilot=cal_pilot,
    ) == t2
    assert conn.execute(
        "SELECT template FROM reply_outbox WHERE task_id=%s", (t2,),
    ).fetchall() == [("profile_denied_v1",)]
