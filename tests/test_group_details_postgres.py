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
    Principal, begin_authorization, complete_authorization, process_revocation, revoke,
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
from eureka.tasks.group_intent import SHANGHAI, GroupRouteDecision, GroupSearchSlots
from eureka.tasks.group_interaction import AUTHORIZE_NOTICE, REPLY, process_group_interaction, take_group_delivery
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.model_query import process_model_query
from eureka.tools.calendar_tools import CALENDAR_PROPOSE_TOOL
from eureka.tools.gateway import GROUP_DETAIL_TOOL, run_calendar_pilot
from eureka.tools.gateway_messages import MESSAGE_SEARCH_TOOL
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


def _send(conn, event_key, content, *, actor="A", private=False, mention=True, open_message_id=None):
    data = dict(
        senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId=event_key,
        senderId=f"s-{actor}", chatbotUserId="robot", senderStaffId=actor,
        conversationId=f"dm-{actor}" if private else GROUP_CID,
        conversationType="1" if private else "2", msgtype="text", isInAtList=mention,
        text={"content": content},
    )
    if open_message_id is not None:
        data["openMessageId"] = open_message_id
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


@pytest.fixture
def group_access(conn, monkeypatch):
    for actor in ("A", "B"):
        _grant_actor(conn, actor)
    oauth = SimpleNamespace(binding=BINDING, cipher=OAUTH_CIPHER, client_id="cid", client_secret="sec")
    dws = DwsMcpSettings(BINDING, frozenset({"A", "B"}), group_search_enabled=True, group_messages_enabled=True)
    calls = []
    remaining_members = {"A", "B"}
    group_messages = [("old", "入群前的灰度清单", 24 * 60)]
    now = datetime.now(timezone.utc)

    def fake_post(url, *, headers, json, **kwargs):
        actor = headers["x-user-access-token"].removeprefix("token-")
        tool = json["params"]["name"]
        args = json["params"]["arguments"]
        calls.append((actor, tool, args))

        def respond(result):
            return _mcp_resp({"success": True, "result": result}, req_id=json["id"])

        if tool == "get_current_user_profile":
            return respond([{"orgEmployeeModel": {"corpId": "T", "userId": actor, "openDingTalkId": f"oid-{actor}"}}])
        if tool == "search_groups":
            assert args["groupType"] == "INTERNAL"
            return respond({"hasMore": False, "groups": [
                {"corpId": "T", "openConversationId": GROUP_CID, "title": "回归 测试群", "memberCount": 2},
            ] if actor in remaining_members else []})
        if tool == MCP_TOOL_CONVERSATION_INFO:
            assert args == {"openConversationId": GROUP_CID}
            return respond({"conversationInfo": {
                "corpId": "T", "openConversationId": GROUP_CID, "title": "回归 测试群",
                "memberCount": len(remaining_members), "singleChat": False,
            }})
        if tool == MCP_TOOL_GROUP_MEMBERS:
            return respond({"hasMore": False, "list": [
                {"openDingtalkId": f"oid-{member}", "memberEmpName": member} for member in sorted(remaining_members)
            ]})
        if tool == "search_messages_by_keyword":
            assert args["openConversationId"] == GROUP_CID and args["keyword"] == "灰度清单"
            rows = [
                ("dws-trigger", "触发消息的替代回显", 1),
                ("unknown-trigger-id", "@Eureka 搜一下本群关于灰度清单的消息", 1),
            ]
            rows.extend(row for row in group_messages if actor == "A" or row[0] != "old")
            return respond({"hasMore": False, "conversationMessagesList": [{
                "openConversationId": GROUP_CID, "singleChat": False,
                "messages": [
                    {"openMessageId": ref, "content": content, "sender": "测试成员",
                     "createTime": int((now - timedelta(minutes=minutes)).timestamp() * 1000)}
                    for ref, content, minutes in rows
                ] + [{
                    "openMessageId": "old-eureka-reply", "senderOpenDingTalkId": "robot",
                    "sendType": "robot", "sender": "已改名的助手", "content": "旧搜索结果里的灰度清单",
                    "createTime": int((now - timedelta(minutes=5)).timestamp() * 1000),
                }] if actor in remaining_members else [],
            }]})
        raise AssertionError(f"unexpected delegated tool {tool}")

    monkeypatch.setattr("requests.get", lambda *args, **kwargs: _admission_ok())
    monkeypatch.setattr("requests.post", fake_post)
    return SimpleNamespace(
        oauth=oauth, dws=dws, calls=calls, members=remaining_members, messages=group_messages, now=now,
    )


def test_group_history_uses_new_members_visibility_and_excludes_trigger(conn, group_access):
    now = group_access.now
    planner = Mock()
    planner.route_group_request.return_value = GroupRouteDecision(
        "search", search_slots=GroupSearchSlots(
            keywords=("灰度清单",),
            start_date=(now - timedelta(days=2)).date(),
            end_date=now.astimezone(SHANGHAI).date(),
        ),
    )
    def search(event_key):
        task = _send(conn, event_key, "搜一下本群关于灰度清单的消息", actor="B", open_message_id="dws-trigger")
        assert process_group_interaction(
            conn, "T", "I", QUESTION_CIPHER, Mock(), oauth=group_access.oauth, dws_mcp=group_access.dws,
            public_groups={GROUP_CID}, planner=planner,
        ) == task
        assert conn.execute("SELECT conversation_kind, destination_ref FROM reply_outbox WHERE task_id=%s",
                            (task,)).fetchall() == [("group", GROUP_CID)]
        reply, _ = take_group_delivery(conn, "T", "I", task, "group", GROUP_CID, REPLY,
                                       QUESTION_CIPHER, group_access.oauth, {GROUP_CID})
        assert "入群前的灰度清单" not in reply
        assert "触发消息的替代回显" not in reply and "搜一下本群" not in reply
        assert "旧搜索结果里的灰度清单" not in reply
        return reply

    assert "未找到符合条件的消息" in search("history-before-new-message")
    group_access.messages.append(("recent", "新成员同步：跟进灰度清单", 15))
    assert "新成员同步" in search("history-after-new-message")
    assert [actor for actor, tool, _ in group_access.calls if tool == "search_messages_by_keyword"] == ["B", "B"]


def test_revoked_employee_cannot_search_group_or_queue_calendar_confirmation(conn, group_access):
    oauth, dws = group_access.oauth, group_access.dws
    revoke_task = _send(conn, "revoke-b", "/revoke", actor="B", private=True)
    assert process_revocation(conn, "T", "I") == revoke_task
    planner = Mock()
    planner.route_group_request.return_value = GroupRouteDecision(
        "search", search_slots=GroupSearchSlots(keywords=("灰度清单",)),
    )
    pilot = WritePilot(actor="B", cipher=CAL_CIPHER)

    def run():
        return process_group_interaction(
            conn, "T", "I", QUESTION_CIPHER, Mock(), oauth=oauth, dws_mcp=dws,
            public_groups={GROUP_CID}, planner=planner, calendar_pilot=pilot,
        )

    search_task = _send(conn, "revoked-search", "搜一下本群关于灰度清单的消息", actor="B")
    assert run() == search_task
    assert take_group_delivery(conn, "T", "I", search_task, "group", GROUP_CID, REPLY,
                               QUESTION_CIPHER, oauth, {GROUP_CID}) == (AUTHORIZE_NOTICE, None)
    planner.route_group_request.return_value = GroupRouteDecision(
        "group_meeting",
        calendar_request="2026-12-10T15:00:00+08:00 2026-12-10T16:00:00+08:00 Asia/Shanghai 交流会",
    )
    meeting_task = _send(conn, "revoked-meeting", "帮我拉全群明天下午3点到4点开交流会", actor="B")
    assert run() == meeting_task
    private_task = run()
    assert private_task is not None and private_task != meeting_task
    reply, _ = take_group_delivery(conn, "T", "I", private_task, "private", "B", REPLY,
                                   QUESTION_CIPHER, oauth, {GROUP_CID})
    assert "/authorize" in reply
    assert group_access.calls == []
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM event_inbox WHERE command='calendar_write'").fetchone() == (0,)


def test_former_group_member_cannot_search_by_name_or_resume_whole_group_meeting(conn, group_access):
    oauth, dws = group_access.oauth, group_access.dws
    planner = Mock()
    calendar_request = "2026-12-10T15:00:00+08:00 2026-12-10T16:00:00+08:00 Asia/Shanghai 交流会"
    planner.route_group_request.return_value = GroupRouteDecision("group_meeting", calendar_request=calendar_request)
    pilot = WritePilot(actor="B", cipher=CAL_CIPHER)

    def run_group():
        return process_group_interaction(
            conn, "T", "I", QUESTION_CIPHER, Mock(), oauth=oauth, dws_mcp=dws,
            public_groups={GROUP_CID}, planner=planner, calendar_pilot=pilot,
        )

    group_task = _send(conn, "meeting-before-leaving", "明天给群里所有人拉个会", actor="B")
    assert run_group() == group_task
    group_access.members.remove("B")
    private_task = run_group()
    assert private_task is not None and private_task != group_task
    reply, _ = take_group_delivery(conn, "T", "I", private_task, "private", "B", REPLY,
                                   QUESTION_CIPHER, oauth, {GROUP_CID})
    assert "无法确认你是该群成员" in reply

    search = _send(conn, "search-after-leaving", "找回归测试群的灰度清单", actor="B", private=True)
    planner.plan_tool.return_value = ToolProposal(MESSAGE_SEARCH_TOOL, group_query="回归测试群", message_keyword="灰度清单")
    assert process_model_query(
        conn, "T", "I", OAUTH_CIPHER, planner, QUESTION_CIPHER, oauth=oauth, dws_mcp=dws,
    ) == search
    named_meeting = _send(conn, "meeting-after-leaving", "明天给回归测试群所有人拉个会", actor="B", private=True)
    planner.plan_tool.return_value = ToolProposal(
        CALENDAR_PROPOSE_TOOL, calendar_request=calendar_request, calendar_attendee_group_name="回归测试群",
    )
    assert process_model_query(
        conn, "T", "I", OAUTH_CIPHER, planner, QUESTION_CIPHER, oauth=oauth, dws_mcp=dws, calendar_pilot=pilot,
    ) == named_meeting
    sender = Mock()
    sender.send_group_read_result.return_value = ("ACCEPTED", "synthetic-search")
    sender.send_group_interaction.return_value = ("ACCEPTED", "synthetic-group")
    while deliver_one(conn, "T", "I", sender, oauth=oauth, group_messages_actors=dws.actors,
                      group_cipher=QUESTION_CIPHER, public_groups={GROUP_CID}):
        pass
    sender.send_group_read_result.assert_called_once()
    assert sender.send_group_read_result.call_args.args[0] == "B"
    assert "未找到「回归测试群」" in sender.send_group_read_result.call_args.args[1]
    assert {actor for actor, _, _ in group_access.calls} == {"B"}
    assert not any(tool == "search_messages_by_keyword" for _, tool, _ in group_access.calls)
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM event_inbox WHERE command='calendar_write'").fetchone() == (0,)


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
        lambda conn, principal, cipher, cid, csec, admitted=True, expected_ref=None: OwnCalendarSource(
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


@pytest.mark.parametrize(("command", "prefix"), [
    ("model_query", "model-calendar"),
    ("group_interaction", "group-cal"),
])
def test_calendar_handoff_preserves_queued_child_on_replay(conn, command, prefix):
    from eureka.tasks.group_intent import GroupRequest
    from eureka.tasks.group_interaction import _handoff_group_calendar_proposal
    from eureka.tasks.leases import claim
    from eureka.tasks.model_query import _handoff_write_proposal
    from eureka.tasks.model_tool_executors import WriteHandoff

    credential_ref = _grant_actor(conn, "A")
    principal = Principal("T", "I", "A")
    pilot = WritePilot(actor="A", cipher=CAL_CIPHER)
    parent_event = InboundEvent("T", "I", "parent", "A", "dm-A", "private", command)
    if command == "model_query":
        parent = receive(conn, parent_event, question="安排测试会议", cipher=QUESTION_CIPHER)
    else:
        request = GroupRequest("group_attendees", GROUP_CID)
        parent = receive(conn, parent_event, group_payload=request, cipher=QUESTION_CIPHER)
    child_event = InboundEvent("T", "I", f"{prefix}:{parent}", "A", "dm-A", "private", "calendar_write")
    original = "2026-12-11T15:00:00+08:00 2026-12-11T16:00:00+08:00 Asia/Shanghai 测试会议"
    child = receive(conn, child_event, calendar_request=original, cipher=CAL_CIPHER)
    with conn.transaction():
        lease = claim(conn, "T", "I", command=command)
    assert lease.task_id == parent

    replayed = original.replace("测试会议", "重放会议")
    if command == "model_query":
        with conn.transaction():
            handoff = WriteHandoff("calendar", replayed, credential_ref, pilot)
            assert _handoff_write_proposal(conn, lease, principal, handoff, OAUTH_CIPHER)
    else:
        oauth = SimpleNamespace(cipher=OAUTH_CIPHER)
        assert _handoff_group_calendar_proposal(conn, lease, principal, replayed, credential_ref, oauth, pilot)

    descendants = conn.execute("""
        SELECT t.task_id, j.task_id, p.ciphertext
        FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
        LEFT JOIN jobs j USING (tenant_id, installation_id, task_id)
        LEFT JOIN eureka_secrets.calendar_requests p USING (tenant_id, installation_id, task_id)
        WHERE e.command = 'calendar_write'
    """).fetchall()
    [(task_id, job_id, ciphertext)] = descendants
    assert task_id == job_id == child
    assert CAL_CIPHER.open_calendar_request(principal, child, ciphertext) == original
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (parent,)).fetchone() == ("SUCCEEDED",)
    assert conn.execute("SELECT 1 FROM jobs WHERE task_id=%s", (parent,)).fetchone() is None
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)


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
            keyword = kw["json"]["params"]["arguments"]["keyword"]
            assert keyword in ("Eureka回归测试群", "Eureka")
            return _mcp_resp({"success": True, "result": {
                "hasMore": False,
                "groups": [{"corpId": "T", "openConversationId": GROUP_CID, "title": "Eureka 回归测试群",
                            "memberCount": 2}] if keyword == "Eureka" else [],
            }}, req_id=rid)
        if tool == MCP_TOOL_CONVERSATION_INFO:
            return _mcp_resp({"success": True, "result": {"conversationInfo": {
                "openConversationId": GROUP_CID, "corpId": "T", "title": "Eureka 回归测试群",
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
    planner.plan_tool.return_value = ToolProposal(GROUP_DETAIL_TOOL, group_query="Eureka回归测试群")
    t1 = _send(conn, "dm-detail-1", "Eureka回归测试群有哪些人", actor="A", private=True)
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
    assert "Eureka 回归测试群" in sent_text and "本人甲（群主 · 本人）" in sent_text and "同事乙" in sent_text
    assert GROUP_CID not in sent_text

    # 2. Private DM: schedule whole-group meeting by group name (attendee_group_name)
    monkeypatch.setattr(
        "eureka.tools.gateway.resolve_own_calendar",
        lambda conn, principal, cipher, cid, csec, admitted=True, expected_ref=None: OwnCalendarSource(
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
        calendar_attendee_group_name="Eureka回归测试群",
    )
    t_meet = _send(conn, "dm-group-meet-1", "明天下午3点给Eureka回归测试群所有人拉个项目例会", actor="A", private=True)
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
