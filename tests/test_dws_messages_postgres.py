"""PostgreSQL integration tests for C07 historical group message reading."""
from base64 import b64encode
from datetime import date, datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

from alembic import command
from alembic.config import Config
import psycopg
import pytest

from eureka.agent.planner import ChatPlanner, ToolProposal
from eureka.apps.oauth_callback import OAuthSettings
from eureka.identity.authorization import (
    Principal, begin_authorization, complete_authorization, process_revocation,
)
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL,
    DEFAULT_CONTACT_MCP_URL,
    DwsMcpSettings,
    IM_MCP_URL,
    IM_MESSAGES_MCP_URL,
)
from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
from eureka.tasks.delivery import deliver_one
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.leases import claim
from eureka.tasks.profile_check import process_model_query
from eureka.tools.gateway_messages import (
    GROUP_MESSAGES_TOOL,
    MESSAGE_SEARCH_TOOL,
    fetch_messages_by_ids,
    read_thread_replies,
)
from eureka.tools.group_tools import CHAT_INBOX, GROUP_MESSAGES, MESSAGE_SEARCH, MY_MENTIONS, UNREAD_CHATS

REDIRECT = "https://test.invalid/callbacks/dingtalk/oauth"
ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")
SHANGHAI = ZoneInfo("Asia/Shanghai")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_messages"), cleanup_mode="stop")
    try:
        uri = server.get_uri()
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", uri)
            cfg = Config("alembic.ini")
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


def _oauth(dsn, cipher):
    return OAuthSettings(
        StreamBinding("T", "I", "bot"), REDIRECT, "app-id", "app-secret", dsn, cipher,
    )


def _grant_employee(conn, principal: Principal, cipher: CredentialCipher, *, access: str):
    task_id = receive(conn, InboundEvent(
        principal.tenant, principal.installation,
        f"auth-{principal.actor}-{uuid4().hex[:8]}",
        principal.actor, "dm-" + principal.actor, "private", "authorize",
    ))
    state = begin_authorization(conn, principal, task_id, REDIRECT)
    ref = uuid4()
    exp = datetime.now(timezone.utc) + timedelta(hours=2)
    complete_authorization(
        conn, principal, state, REDIRECT, ref, exp,
        sealed_token=cipher.seal(principal, ref, access),
    )
    return ref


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


class _FakeAICardSender:
    def __init__(self, *, fail_create=False):
        self.fail_create = fail_create
        self.created: list[tuple[str, str, str, str]] = []
        self.updates: list[tuple[str, str, bool]] = []

    def start_ai_card(self, employee, *, out_track_id, template_id, content_key="msgContent", initial_content=""):
        self.created.append((employee, out_track_id, template_id, initial_content))
        return "FAILED" if self.fail_create else "ACCEPTED"

    def stream_ai_card(self, *, out_track_id, content_key="msgContent", content="", is_finalize=False, is_error=False):
        self.updates.append((out_track_id, content, is_finalize))
        return "ACCEPTED"

    def finish_ai_card(self, *, out_track_id, content_key="msgContent", content="", failed=False):
        self.updates.append((out_track_id, content, True))
        return "ACCEPTED"


def test_group_messages_ai_card_single_replace_outbox_fallback_disambiguation_and_isolation(
    conn, database, monkeypatch,
):
    import requests

    cipher = _cipher(b"1")
    question_cipher = _cipher(b"2")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(
        StreamBinding("T", "I", "bot"), frozenset({"A", "B"}),
        group_search_enabled=False, group_messages_enabled=True,
    )
    for principal in (ACTOR_A, ACTOR_B):
        _grant_employee(conn, principal, cipher, access=f"token-{principal.actor}")

    today = datetime.now(SHANGHAI).date()
    today_str = today.isoformat()
    msg_calls: list[tuple[str, str]] = []

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})

    def fake_post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            assert GROUP_MESSAGES.name in {t["function"]["name"] for t in json["tools"]}
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function",
                "function": {
                    "name": GROUP_MESSAGES.name,
                    "arguments": f'{{"group_name":"项目评审群","start_date":"{today_str}","end_date":"{today_str}"}}',
                },
            }]}}]})
        token = headers["x-user-access-token"]
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {
                "corpId": "T", "orgUserId": token.removeprefix("token-"),
            }}]})
        if url == IM_MCP_URL:
            keyword = json["params"]["arguments"]["keyword"]
            if keyword == "重名群":
                return _mcp_resp(json["id"], {"result": {"groups": [
                    {"corpId": "T", "openConversationId": "cid-1", "title": "重名群一部", "memberCount": 4},
                    {"corpId": "T", "openConversationId": "cid-2", "title": "重名群二部", "memberCount": 6},
                ], "hasMore": False}})
            if token == "token-A":
                return _mcp_resp(json["id"], {"result": {"groups": [
                    {"corpId": "T", "openConversationId": "cid-review", "title": "项目评审群", "memberCount": 5},
                ], "hasMore": False}})
            # Actor B is NOT a member of 项目评审群 -> empty result
            return _mcp_resp(json["id"], {"result": {"groups": [], "hasMore": False}})
        if url == IM_MESSAGES_MCP_URL:
            args = json["params"]["arguments"]
            assert args["forward"] is False and args["mark_as_read"] is False
            msg_calls.append((token, args["openconversation_id"]))
            return _mcp_resp(json["id"], {"success": True, "result": {
                "hasMore": False,
                "messages": [
                    {
                        "openMessageId": "m-2",
                        "openConversationId": "cid-review",
                        "createTime": f"{today_str} 14:20:00",
                        "sender": "李四",
                        "content": "结论已定",
                    },
                    {
                        "openMessageId": "m-1",
                        "openConversationId": "cid-review",
                        "createTime": f"{today_str} 09:10:00",
                        "sender": "张三",
                        "content": "开始评审",
                    },
                ],
            }})
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    # C07 read_group_messages stays an internal foundation tool (not advertised to model); invoke via stub planner
    planner = SimpleNamespace(
        plan_tool=lambda q, **kw: ToolProposal(
            GROUP_MESSAGES_TOOL, group_query="项目评审群", start_date=today, end_date=today,
        ),
    )

    # 1. AI Streaming Card path: single-card in-place replacement with ZERO Outbox rows
    ai_cards = _FakeAICardSender()
    task_a1 = receive(conn, InboundEvent("T", "I", "c07-a1", "A", "dm-A", "private", "model_query"),
                      question="看看项目评审群今天的历史消息", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == task_a1
    assert len(ai_cards.created) == 1
    assert ai_cards.created[0][0] == "A"
    assert "读取群历史消息" in ai_cards.created[0][3]
    final_card = ai_cards.updates[-1][1]
    assert "已读取群历史消息" in final_card
    assert final_card.index("09:10 张三：开始评审") < final_card.index("14:20 李四：结论已定")
    assert "cid-review" not in final_card
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (task_a1,)).fetchone()[0] == 0
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task_a1,)).fetchone()[0] == "SUCCEEDED"

    # 2. Actor B (non-member) -> gets group_not_found and NEVER hits IM_MESSAGES_MCP_URL
    before_msg_calls = len(msg_calls)
    task_b1 = receive(conn, InboundEvent("T", "I", "c07-b1", "B", "dm-B", "private", "model_query"),
                      question="看看项目评审群今天的历史消息", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == task_b1
    assert len(msg_calls) == before_msg_calls
    assert "未找到「项目评审群」" in ai_cards.updates[-1][1]
    assert "开始评审" not in ai_cards.updates[-1][1]

    # 3. Ambiguous group -> asks user to clarify with ZERO calls to IM_MESSAGES_MCP_URL
    clarify_planner = SimpleNamespace(
        plan_tool=lambda q, **kw: ToolProposal(
            GROUP_MESSAGES_TOOL, group_query="重名群", start_date=today, end_date=today,
        ),
    )
    task_clarify = receive(conn, InboundEvent("T", "I", "c07-a-clarify", "A", "dm-A", "private", "model_query"),
                           question="看看重名群今天的消息", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, clarify_planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == task_clarify
    assert len(msg_calls) == before_msg_calls
    clarify_body = ai_cards.updates[-1][1]
    assert "重名群一部（4 人）" in clarify_body and "重名群二部（6 人）" in clarify_body

    # 4. Outbox fallback when AI card is disabled -> stages encrypted group_read_v1 & delivers via group_messages_actors
    delivered: list[tuple[str, str]] = []
    sender = SimpleNamespace(
        send_group_read_result=lambda actor, msg: (delivered.append((actor, msg)) or ("ACCEPTED", "rcpt")),
        send_revocation=lambda actor: ("ACCEPTED", "rev-rcpt"),
    )
    task_outbox = receive(conn, InboundEvent("T", "I", "c07-a-outbox", "A", "dm-A", "private", "model_query"),
                          question="看看项目评审群今天的历史消息", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws,
    ) == task_outbox
    # Without group_messages_actors / group_search_actors, authorized delivery is blocked
    assert deliver_one(conn, "T", "I", sender, oauth=oauth) is True
    assert delivered == []

    # Re-stage and deliver WITH group_messages_actors
    task_outbox2 = receive(conn, InboundEvent("T", "I", "c07-a-outbox2", "A", "dm-A", "private", "model_query"),
                           question="看看项目评审群今天的历史消息", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws,
    ) == task_outbox2
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, group_messages_actors=dws.actors) is True
    assert len(delivered) == 1 and delivered[0][0] == "A"
    assert "09:10 张三：开始评审" in delivered[0][1]

    # 5. Revoke after staging Outbox -> wipes contact_read_replies and blocks delivery
    task_rev = receive(conn, InboundEvent("T", "I", "c07-a-rev", "A", "dm-A", "private", "model_query"),
                       question="看看项目评审群今天的历史消息", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws,
    ) == task_rev
    assert conn.execute(
        "SELECT count(*) FROM eureka_secrets.contact_read_replies WHERE task_id=%s", (task_rev,),
    ).fetchone()[0] == 1
    receive(conn, InboundEvent("T", "I", "revoke-A", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    assert conn.execute(
        "SELECT count(*) FROM eureka_secrets.contact_read_replies WHERE task_id=%s", (task_rev,),
    ).fetchone()[0] == 0
    while deliver_one(conn, "T", "I", sender, oauth=oauth, group_messages_actors=dws.actors):
        pass
    assert len(delivered) == 1


def test_c08_message_search_ai_card_scoped_global_disambiguation_isolation_and_revocation(
    conn, database, monkeypatch,
):
    import requests

    cipher = _cipher(b"3")
    question_cipher = _cipher(b"4")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(
        StreamBinding("T", "I", "bot"), frozenset({"A", "B"}),
        group_search_enabled=False, group_messages_enabled=True,
    )
    for principal in (ACTOR_A, ACTOR_B):
        _grant_employee(conn, principal, cipher, access=f"token-{principal.actor}")

    today = datetime.now(SHANGHAI).date()
    today_str = today.isoformat()
    search_calls: list[tuple[str, dict]] = []
    model_response_args = {"keyword": "算力方案"}

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})

    def fake_post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            tool_names = {t["function"]["name"] for t in json["tools"]}
            assert MESSAGE_SEARCH.name in tool_names
            assert GROUP_MESSAGES.name not in tool_names
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function",
                "function": {
                    "name": MESSAGE_SEARCH.name,
                    "arguments": __import__("json").dumps(model_response_args, ensure_ascii=False),
                },
            }]}}]})
        token = headers["x-user-access-token"]
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {
                "corpId": "T", "orgUserId": token.removeprefix("token-"),
            }}]})
        if url == IM_MCP_URL:
            kw = json["params"]["arguments"]["keyword"]
            if kw == "重名群":
                return _mcp_resp(json["id"], {"result": {"groups": [
                    {"corpId": "T", "openConversationId": "cid-1", "title": "重名群一部", "memberCount": 4},
                    {"corpId": "T", "openConversationId": "cid-2", "title": "重名群二部", "memberCount": 6},
                ], "hasMore": False}})
            if token == "token-A":
                return _mcp_resp(json["id"], {"result": {"groups": [
                    {"corpId": "T", "openConversationId": "cid-review", "title": "项目评审群", "memberCount": 5},
                ], "hasMore": False}})
            return _mcp_resp(json["id"], {"result": {"groups": [], "hasMore": False}})
        if url == IM_MESSAGES_MCP_URL:
            assert json["params"]["name"] == "search_messages_by_keyword"
            args = json["params"]["arguments"]
            search_calls.append((token, args))
            now_sh = datetime.now(SHANGHAI)
            t_hit1 = (now_sh - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
            t_hit2 = (now_sh - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
            return _mcp_resp(json["id"], {"success": True, "result": {
                "hasMore": False,
                "nextCursor": "",
                "conversationMessagesList": [{
                    "openConversationId": args.get("openConversationId", "cid-review"),
                    "title": "项目评审群",
                    "singleChat": False,
                    "messages": [
                        {
                            "openMessageId": "m-hit-1",
                            "openConversationId": args.get("openConversationId", "cid-review"),
                            "createTime": t_hit1,
                            "sender": "张三",
                            "content": "算力方案最终版已发文档",
                        },
                        {
                            "openMessageId": "m-hit-2",
                            "openConversationId": args.get("openConversationId", "cid-review"),
                            "createTime": t_hit2,
                            "sender": "李四",
                            "content": "算力方案收到",
                        },
                    ],
                }],
            }})
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")

    # 1. Global search via real ChatPlanner -> AI card in-place overwrite showing [项目评审群] and ZERO Outbox rows
    ai_cards = _FakeAICardSender()
    t1 = receive(conn, InboundEvent("T", "I", "c08-a1", "A", "dm-A", "private", "model_query"),
                 question="帮我找一下关于算力方案的消息", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t1
    card1 = ai_cards.updates[-1][1]
    assert "已定位相关消息" in card1 and "[项目评审群]" in card1 and "算力方案最终版已发文档" in card1
    assert "cid-review" not in card1
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (t1,)).fetchone()[0] == 0

    # 2. Scoped group + sender search -> passes openConversationId and filters to 张三 only
    model_response_args = {"keyword": "算力方案", "group_name": "项目评审群", "sender_name": "张三"}
    t2 = receive(conn, InboundEvent("T", "I", "c08-a2", "A", "dm-A", "private", "model_query"),
                 question="找一下项目评审群张三发的算力方案", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t2
    assert search_calls[-1][1].get("openConversationId") == "cid-review"
    # Verify endTime is clamped to <= now (DingTalk returns empty for future endTime)
    assert search_calls[-1][1]["endTime"] <= int(datetime.now(timezone.utc).timestamp() * 1000) + 5000
    card2 = ai_cards.updates[-1][1]
    assert "张三：算力方案最终版已发文档" in card2 and "李四" not in card2

    # 3. Actor B (non-member of 项目评审群) -> group_not_found and ZERO calls to IM_MESSAGES_MCP_URL
    before = len(search_calls)
    t3 = receive(conn, InboundEvent("T", "I", "c08-b1", "B", "dm-B", "private", "model_query"),
                 question="找一下项目评审群里的算力方案", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t3
    assert len(search_calls) == before
    assert "未找到「项目评审群」" in ai_cards.updates[-1][1]

    # 4. Ambiguous group -> clarify_group and ZERO calls to IM_MESSAGES_MCP_URL
    model_response_args = {"keyword": "算力方案", "group_name": "重名群"}
    t4 = receive(conn, InboundEvent("T", "I", "c08-a-clarify", "A", "dm-A", "private", "model_query"),
                 question="找一下重名群里的算力方案", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t4
    assert len(search_calls) == before
    assert "重名群一部（4 人）" in ai_cards.updates[-1][1]

    # 5. Outbox fallback + /revoke purges staged reply and blocks delivery
    model_response_args = {"keyword": "算力方案"}
    delivered: list[tuple[str, str]] = []
    sender = SimpleNamespace(
        send_group_read_result=lambda actor, msg: (delivered.append((actor, msg)) or ("ACCEPTED", "rcpt")),
        send_revocation=lambda actor: ("ACCEPTED", "rev-rcpt"),
    )
    t5 = receive(conn, InboundEvent("T", "I", "c08-a-rev", "A", "dm-A", "private", "model_query"),
                 question="找一下算力方案", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws,
    ) == t5
    receive(conn, InboundEvent("T", "I", "revoke-A-c08", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    while deliver_one(conn, "T", "I", sender, oauth=oauth, group_messages_actors=dws.actors):
        pass
    assert delivered == []


def test_c16_mentions_private_stream_personal_scope_and_revocation(conn, database, monkeypatch):
    cipher, question_cipher = _cipher(), _cipher(b"q")
    oauth = _oauth(database, cipher)
    binding = oauth.binding
    dws = DwsMcpSettings(binding, frozenset({"A", "B"}), group_messages_enabled=True)
    for principal in (ACTOR_A, ACTOR_B):
        _grant_employee(conn, principal, cipher, access=f"token-{principal.actor}")

    yesterday = datetime.now(SHANGHAI).date() - timedelta(days=1)
    calls = []

    def model_response(question):
        arguments = ({"kind": "mentions", "group_name": "测试群", "start_date": yesterday.isoformat()}
                     if "测试群" in question else {"kind": "mentions"})
        return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": CHAT_INBOX.name, "arguments": json.dumps(arguments)},
        }]}}]})

    def fake_post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            assert CHAT_INBOX.name in {schema["function"]["name"] for schema in json["tools"]}
            return model_response(json["messages"][-1]["content"])
        actor = headers["x-user-access-token"].removeprefix("token-")
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": actor}}]})
        if url == IM_MCP_URL:
            group = {"corpId": "T", "openConversationId": "cid-alpha", "title": "测试群", "memberCount": 2}
            return _mcp_resp(json["id"], {"result": {"groups": [group] if actor == "A" else [], "hasMore": False}})
        assert url == IM_MESSAGES_MCP_URL and json["params"]["name"] == "search_at_me_message"
        args = json["params"]["arguments"]
        assert args.keys() <= {"startTime", "endTime", "limit", "cursor", "openConversationId"}
        calls.append((actor, args))
        return _mcp_resp(json["id"], {"result": {"hasMore": False, "conversationMessagesList": [{
            "openConversationId": args.get("openConversationId", f"cid-{actor}"), "title": "测试群",
            "messages": [{"openMessageId": f"msg-{actor}", "createTime": f"{yesterday} 09:30:00",
                          "sender": "测试同事", "content": f"仅给 {actor} 的提及"}],
        }]}})

    admission = {"success": True, "result": {"cliAuthEnabled": True}}
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: _json_resp(admission))
    monkeypatch.setattr("requests.post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    cards = _FakeAICardSender()

    def ask(actor, question, *, sender=cards):
        payload = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId=uuid4().hex,
                       senderId=actor, chatbotUserId="bot", senderStaffId=actor, conversationId=f"dm-{actor}",
                       conversationType="1", msgtype="text", text={"content": question})
        task = accept_callback(conn, binding, BOT_TOPIC, payload, authorization_enabled=True,
                               profile_enabled=True, model_cipher=question_cipher)
        assert task is not None and process_model_query(
            conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws, ai_card_sender=sender,
        ) == task
        return task

    for actor, other in (("A", "B"), ("B", "A")):
        ask(actor, "谁@了我")
        assert cards.created[-1][0] == actor
        body = cards.updates[-1][1]
        assert f"仅给 {actor} 的提及" in body and f"仅给 {other} 的提及" not in body
        token_actor, arguments = calls[-1]
        assert token_actor == actor and "openConversationId" not in arguments
        start = datetime.fromtimestamp(arguments["startTime"] / 1000, SHANGHAI)
        assert start.date() == yesterday - timedelta(days=5)

    ask("A", "查一下测试群昨天谁@了我")
    assert calls[-1][1]["openConversationId"] == "cid-alpha"
    assert datetime.fromtimestamp(calls[-1][1]["startTime"] / 1000, SHANGHAI).date() == yesterday
    before = len(calls)
    ask("B", "查一下测试群昨天谁@了我")
    assert len(calls) == before and "未找到「测试群」" in cards.updates[-1][1]

    queued = ask("A", "谁@了我", sender=None)
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (queued,)).fetchone()[0] == 1
    receive(conn, InboundEvent("T", "I", "revoke-a-c16", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    sender = SimpleNamespace(send_group_read_result=Mock(), send_revocation=Mock(return_value=("ACCEPTED", "rcpt")))
    while deliver_one(conn, "T", "I", sender, oauth=oauth, group_messages_actors=dws.actors):
        pass
    sender.send_group_read_result.assert_not_called()


def test_c16_unread_chats_ai_card_isolation_exclude_muted_and_revocation(conn, database, monkeypatch):
    cipher, question_cipher = _cipher(b"u"), _cipher(b"v")
    oauth = _oauth(database, cipher)
    binding = oauth.binding
    dws = DwsMcpSettings(binding, frozenset({"A", "B"}), group_messages_enabled=True)
    for principal in (ACTOR_A, ACTOR_B):
        _grant_employee(conn, principal, cipher, access=f"token-{principal.actor}")

    calls: list[tuple[str, dict]] = []

    def fake_post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            assert CHAT_INBOX.name in {schema["function"]["name"] for schema in json["tools"]}
            q = json["messages"][-1]["content"]
            args = {"kind": "unread", "exclude_muted": True} if "免打扰" in q else {"kind": "unread"}
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function",
                "function": {"name": CHAT_INBOX.name, "arguments": __import__("json").dumps(args)},
            }]}}]})
        actor = headers["x-user-access-token"].removeprefix("token-")
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": actor}}]})
        assert url == IM_MESSAGES_MCP_URL and json["params"]["name"] == "unread_message_conversation_list"
        args = json["params"]["arguments"]
        calls.append((actor, args))
        if actor == "B":
            return _mcp_resp(json["id"], {"success": True, "result": {"conversations": []}})
        rows = [
            {
                "openConversationId": "cid-active", "title": "A的活跃未读群",
                "singleChat": False, "unreadPoint": 1, "notificationOff": 0,
                "lastMsgCreateAt": 1796712000000,
            },
            {
                "openConversationId": "cid-muted", "title": "A的免打扰群",
                "singleChat": False, "unreadPoint": 1, "notificationOff": 1,
                "lastMsgCreateAt": 1796711000000,
            },
        ]
        if args.get("excludeMuted"):
            rows = [r for r in rows if not r["notificationOff"]]
        return _mcp_resp(json["id"], {"success": True, "result": {"conversations": rows}})

    admission = {"success": True, "result": {"cliAuthEnabled": True}}
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: _json_resp(admission))
    monkeypatch.setattr("requests.post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    cards = _FakeAICardSender()

    def ask(actor, question, *, sender=cards):
        payload = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId=uuid4().hex,
                       senderId=actor, chatbotUserId="bot", senderStaffId=actor, conversationId=f"dm-{actor}",
                       conversationType="1", msgtype="text", text={"content": question})
        task = accept_callback(conn, binding, BOT_TOPIC, payload, authorization_enabled=True,
                               profile_enabled=True, model_cipher=question_cipher)
        assert task is not None and process_model_query(
            conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws, ai_card_sender=sender,
        ) == task
        return task

    # 1. Actor A -> single AI card in-place overwrite, 0 Outbox, no cid leak
    t_a = ask("A", "我有哪些未读会话？")
    body_a = cards.updates[-1][1]
    assert "已查询未读会话" in body_a and "A的活跃未读群" in body_a and "A的免打扰群" in body_a
    assert "cid-active" not in body_a and "cid-muted" not in body_a
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (t_a,)).fetchone()[0] == 0

    # 2. Actor A exclude muted -> sends excludeMuted=True and omits muted chat
    ask("A", "排除免打扰，我有哪些未读会话？")
    assert calls[-1] == ("A", {"excludeMuted": True})
    body_muted = cards.updates[-1][1]
    assert "A的活跃未读群" in body_muted and "A的免打扰群" not in body_muted

    # 3. Actor B isolation -> sees empty and NEVER leaks Actor A's conversations
    ask("B", "我有哪些未读会话？")
    body_b = cards.updates[-1][1]
    assert "当前没有未读会话" in body_b and "A的活跃未读群" not in body_b

    # 4. Outbox fallback + /revoke purges staged reply and blocks delivery
    queued = ask("A", "我有哪些未读会话？", sender=None)
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (queued,)).fetchone()[0] == 1
    receive(conn, InboundEvent("T", "I", "revoke-a-unread", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    sender = SimpleNamespace(send_group_read_result=Mock(), send_revocation=Mock(return_value=("ACCEPTED", "rcpt")))
    while deliver_one(conn, "T", "I", sender, oauth=oauth, group_messages_actors=dws.actors):
        pass
    sender.send_group_read_result.assert_not_called()


def test_internal_mget_and_thread_replies_gateway_isolation_and_revocation(conn, database, monkeypatch):
    cipher = _cipher(b"t")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(oauth.binding, frozenset({"A", "B"}), group_messages_enabled=True)
    ref_a = _grant_employee(conn, ACTOR_A, cipher, access="token-A")
    ref_b = _grant_employee(conn, ACTOR_B, cipher, access="token-B")

    def fake_post(url, *, headers, json, **kwargs):
        actor = headers["x-user-access-token"].removeprefix("token-")
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": actor}}]})
        if url == IM_MCP_URL and json["params"]["name"] == "list_messages_by_ids":
            if actor == "B":
                # Actor B cannot access Actor A's private group messages
                return _mcp_resp(json["id"], {"success": True, "result": {"messages": []}})
            return _mcp_resp(json["id"], {"success": True, "result": {"messages": [{
                "openMessageId": "m-root-1", "openConversationId": "cid-alpha",
                "openConvThreadId": "tid-alpha", "createTime": "2026-12-08 14:00:00",
                "sender": "张三", "content": "发布时间定在今晚 8 点，大家在话题里确认",
            }]}})
        assert url == IM_MESSAGES_MCP_URL and json["params"]["name"] == "list_topic_replies"
        assert actor == "A"
        args = json["params"]["arguments"]
        assert args["openconversationId"] == "cid-alpha" and args["topicId"] == "tid-alpha"
        return _mcp_resp(json["id"], {"success": True, "result": {
            "hasMore": False,
            "replies": [
                {"openMessageId": "r-2", "openConversationId": "cid-alpha",
                 "createTime": "2026-12-08 14:12:00", "sender": "王五", "content": "最终拍板：20:00 准时开始"},
                {"openMessageId": "r-1", "openConversationId": "cid-alpha",
                 "createTime": "2026-12-08 14:05:00", "sender": "李四", "content": "我这边准备好了"},
            ],
        }})

    admission = {"success": True, "result": {"cliAuthEnabled": True}}
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: _json_resp(admission))
    monkeypatch.setattr("requests.post", fake_post)

    # Claim real leases for A and B
    q_cipher = _cipher(b"q")
    receive(conn, InboundEvent("T", "I", "mget-a", "A", "dm-A", "private", "model_query"),
            question="展开话题回复", cipher=q_cipher)
    with conn.transaction():
        lease_a = claim(conn, "T", "I", command="model_query", seconds=60)
    receive(conn, InboundEvent("T", "I", "mget-b", "B", "dm-B", "private", "model_query"),
            question="展开话题回复", cipher=q_cipher)
    with conn.transaction():
        lease_b = claim(conn, "T", "I", command="model_query", seconds=60)
    assert lease_a is not None and lease_b is not None

    # 1. Actor A: mget full message + resolve root_message_id -> chronological thread replies
    mget_a = fetch_messages_by_ids(
        conn, oauth, lease_a, ["m-root-1"],
        expected_conversation_id="cid-alpha", dws_mcp=dws, credential_ref=ref_a,
    )
    assert mget_a.status == "ok" and len(mget_a.messages) == 1
    assert mget_a.messages[0].thread_id == "tid-alpha"

    replies_a = read_thread_replies(
        conn, oauth, lease_a, root_message_id="m-root-1", dws_mcp=dws, credential_ref=ref_a,
    )
    assert replies_a.status == "ok"
    assert [r.open_message_id for r in replies_a.replies] == ["r-1", "r-2"]
    assert "最终拍板" in replies_a.replies[1].content

    # 2. Actor B: cannot read A's messages (no_match / not_thread) and mismatched credential_ref is denied
    mget_b = fetch_messages_by_ids(
        conn, oauth, lease_b, ["m-root-1"], dws_mcp=dws, credential_ref=ref_b,
    )
    assert mget_b.status == "no_match" and mget_b.messages == ()
    assert read_thread_replies(
        conn, oauth, lease_b, root_message_id="m-root-1", dws_mcp=dws, credential_ref=ref_b,
    ).status == "not_thread"
    assert fetch_messages_by_ids(
        conn, oauth, lease_b, ["m-root-1"], dws_mcp=dws, credential_ref=ref_a,
    ).status == "denied"

    # 3. After /revoke of Actor A, both internal channels immediately return denied
    receive(conn, InboundEvent("T", "I", "revoke-a-mget", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    assert fetch_messages_by_ids(
        conn, oauth, lease_a, ["m-root-1"], dws_mcp=dws, credential_ref=ref_a,
    ).status == "denied"
    assert read_thread_replies(
        conn, oauth, lease_a, conversation_id="cid-alpha", thread_id="tid-alpha",
        dws_mcp=dws, credential_ref=ref_a,
    ).status == "denied"
