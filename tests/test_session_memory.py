"""Private turn ordering and projection, with synthetic PostgreSQL and HTTP fixtures."""
from datetime import timedelta
import json
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
import requests

from test_dws_docs_postgres import (
    ACTOR_A, ACTOR_B, _FakeAICardSender, _cipher, _grant_employee, _json_resp, _oauth, conn, database,
)
from eureka.agent.conversation import ConversationContext
from eureka.agent.planner import ChatPlanner
from eureka.agent.session import ReadTurn, SessionView
from eureka.integrations.dingtalk.dws_docs import DwsDocItem
from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks import model_tool_executors
from eureka.tasks.delivery import deliver_one
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.leases import claim, finish_with_reply, requeue_after
from eureka.tasks.model_query import discard_expired_questions, process_model_query
from eureka.tools.doc_tools import DOC_READ, DOC_SEARCH, with_recent_documents
from eureka.tools.gateway_documents import DocReadOutcome, DocSearchOutcome


def enqueue(conn, actor="A", chat="dm", question="查找项目文档"):
    return receive(conn, InboundEvent("T", "I", str(uuid4()), actor, chat, "private", "model_query"),
                   question=question, cipher=_cipher(b"2"))


def test_backoff_and_locked_head_never_allow_overtaking(conn, database):
    head, following = enqueue(conn), enqueue(conn)
    other = enqueue(conn, "B")
    with psycopg.connect(database, autocommit=True) as worker:
        with conn.transaction():
            conn.execute("SELECT 1 FROM jobs WHERE task_id=%s FOR UPDATE", (head,))
            with worker.transaction():
                lease = claim(worker, "T", "I", command="model_query")
                assert lease.task_id == other
                finish_with_reply(worker, lease, template="help_v1")
            with worker.transaction():
                assert claim(worker, "T", "I", command="model_query") is None
        with worker.transaction():
            first = claim(worker, "T", "I", command="model_query")
            assert first.task_id == head
            requeue_after(worker, first, seconds=60)
        with worker.transaction():
            assert claim(worker, "T", "I", command="model_query") is None
        independent = enqueue(conn, chat="elsewhere")
        with worker.transaction():
            own = claim(worker, "T", "I", command="model_query")
            assert own.task_id == independent
            finish_with_reply(worker, own, template="help_v1")
        conn.execute("UPDATE jobs SET available_at=clock_timestamp() WHERE task_id=%s", (head,))
        for expected in (head, following):
            with worker.transaction():
                lease = claim(worker, "T", "I", command="model_query")
                assert lease.task_id == expected
                finish_with_reply(worker, lease, template="help_v1")


def test_reference_scope_is_narrowed_by_each_admitted_contract():
    from eureka.tools.calendar_tools import CALENDAR_MANAGE
    from eureka.tools.context_tools import MESSAGE_TODO
    from eureka.tools.group_tools import BOUND_MESSAGE_SEARCH, MESSAGE_SEARCH
    from eureka.tools.todo_tools import TODO_MANAGE

    turns = tuple((uuid4(), ReadTurn(topic, references=((kind, "hidden-" + kind, "item"),)))
                  for kind, topic in zip("GCMET", ("groups", "contacts", "messages", "calendar", "todos")))
    ctx = ConversationContext(SessionView(turns))
    search, bound, draft, events, todos = ctx.bind([
        MESSAGE_SEARCH, BOUND_MESSAGE_SEARCH, MESSAGE_TODO, CALENDAR_MANAGE, TODO_MANAGE,
    ])

    def keys(tool):
        return {k[0]: k for k in tool.parameters["properties"]["context_ref"]["enum"]}

    assert set(keys(search)) == set("GCM") and set(keys(bound)) == {"C"}
    assert set(keys(events)) == {"E"} and set(keys(todos)) == {"T"}
    assert "hidden-" not in ctx.prompt() and all(key in ctx.prompt() for key in ctx.references())
    from eureka.tools.group_tools import GROUP_DETAIL, GROUP_SEARCH
    detail, = ctx.bind([GROUP_DETAIL])
    group = keys(search)["G"]
    assert detail.parse_arguments({"context_ref": group}).context_ref == group
    with pytest.raises(ValueError):
        detail.parse_arguments({"context_ref": "G-0000000000"})
    with pytest.raises(ValueError):
        GROUP_SEARCH.parse_arguments({"name": group})
    message = keys(search)["M"]
    assert draft.parse_arguments({"context_ref": message}).previous_message == 1
    with pytest.raises(ValueError):
        search.parse_arguments({"context_ref": message, "group_name": "另一个群"})
    with pytest.raises(ValueError):
        todos.parse_arguments({"context_ref": keys(events)["E"]})


def test_projection_is_bounded_and_never_exposes_identifiers():
    turns = [
        (uuid4(), ReadTurn("documents", nodes=("hidden", "secret"))),
        (uuid4(), ReadTurn("todos", done=False)),
        (uuid4(), ReadTurn("calendar", dates=("2026-12-15", "2026-12-16"))),
        (uuid4(), ReadTurn("contacts", summary="熊关越")),
        (uuid4(), ReadTurn("todo_write", summary="已提议确认卡")),
        (uuid4(), ReadTurn("calendar")),
        # Older turns beyond WINDOW=6 enter the compacted summary (not dropped on turn 5!)
        (uuid4(), ReadTurn("messages", groups=("测试群",), summary="青柠项目灰度评审")),
        (uuid4(), ReadTurn("documents", nodes=("older-secret-node",))),
    ]
    view = SessionView(tuple(turns))
    prompt = view.prompt()
    assert "Earlier session summary" in prompt
    assert "青柠项目灰度评审" in prompt and "documents(1份)" in prompt
    assert prompt.index("青柠项目灰度评审") < prompt.index("2026-12-15") < prompt.index("todos") < prompt.index('"topic":"documents"')
    assert "hidden" not in prompt and "older-secret-node" not in prompt and "secret" not in repr(view)
    assert str(turns[0][0]) not in prompt
    assert view.document_count == 2
    assert SessionView(tuple(turns), latest_is_contiguous=False).document_count == 0
    assert view.prompt(10) == ""
    only_latest = SessionView((turns[0],)).prompt()
    assert view.prompt(len(json.dumps(only_latest)) - 2) == only_latest
    assert with_recent_documents(2).parse_arguments({"position": 2}).recent_doc_position == 2
    assert "position" not in DOC_READ.parameters["properties"]
    for invalid in (True, 0, 3, "2", 1.5):
        with pytest.raises(ValueError):
            with_recent_documents(2).parse_arguments({"position": invalid})
    with pytest.raises(ValueError):
        with_recent_documents(2).parse_arguments({"position": 1, "query": "other"})


@pytest.fixture
def scenario(conn, database, monkeypatch):
    cipher = _cipher(b"1")
    oauth = _oauth(database, cipher)
    for actor in (ACTOR_A, ACTOR_B):
        _grant_employee(conn, actor, cipher, access=f"token-{actor.actor}")
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A", "B"}), doc_search_enabled=True)
    docs = (DwsDocItem("node-first", "private-title-one"), DwsDocItem("node-second", "private-title-two"))
    calls, reads = [], []

    def model(url, *, json, **kwargs):
        assert url == "https://model.invalid/v1/chat/completions"
        if not reply and "goal_evidence" in json["messages"][-1]["content"]:
            import json as codec
            data = codec.loads(json["messages"][-1]["content"])
            review = {"completed": list(data["observations"]["goal_items"]), "remaining": []}
            return _json_resp({"choices": [{"finish_reason": "stop", "message": {"content": codec.dumps(review)}}]})
        if not reply:
            return _json_resp({"choices": [{"finish_reason": "stop", "message": {"content": ""}}]})
        calls.append(json)
        function = reply.pop(0)
        return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {
            "tool_calls": [{"type": "function", "function": function}]}}]})

    def read(*args, **kwargs):
        reads.append((kwargs["node_id"], kwargs["content_keyword"]))
        return DocReadOutcome("ok", "selected", docs[1], "private-body")

    monkeypatch.setattr(requests, "post", model)
    monkeypatch.setattr(model_tool_executors, "search_my_docs",
                        lambda *a, **kw: DocSearchOutcome("ok", "project", docs))
    monkeypatch.setattr(model_tool_executors, "read_my_doc_by_query", read)
    reply = []

    def run(task, *, card=True, position=None, today=False, day=None, reference=None):
        reply.append({"name": DOC_SEARCH.name if position is None else DOC_READ.name,
                      "arguments": json.dumps({"keyword": "project"} if position is None else
                                              {"position": position, "keyword": "风险"})})
        if reference:
            reply[-1] = {"name": DOC_READ.name, "arguments": json.dumps({
                "context_ref": reference, "keyword": "风险"})}
        if today:
            reply[-1] = {"name": "list_my_calendar_today", "arguments": "{}"}
        if day:
            reply[-1] = {"name": "list_my_calendar_events", "arguments": json.dumps({
                "start_date": day.isoformat(), "end_date": day.isoformat(),
            })}
        # No in-process history survives the change of connection and planner.
        with psycopg.connect(database, autocommit=True) as worker:
            planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test", "key")
            assert process_model_query(worker, "T", "I", cipher, planner, _cipher(b"2"),
                                       oauth=oauth, dws_mcp=dws, calendar_actor="A",
                                       ai_card_sender=_FakeAICardSender() if card else None) == task
        return calls[-1]

    def deliver():
        sender = SimpleNamespace(send_group_read_result=lambda actor, msg: ("ACCEPTED", "receipt"))
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors)

    return SimpleNamespace(run=run, deliver=deliver, reads=reads, cipher=cipher)


def position_available(payload):
    tool = next(t["function"] for t in payload["tools"] if t["function"]["name"] == DOC_READ.name)
    return "position" in tool["parameters"]["properties"]


@pytest.mark.parametrize("card", [True, False])
def test_cross_worker_doc_reference_is_private_and_read_again(conn, scenario, card):
    first = enqueue(conn)
    assert not position_available(scenario.run(first, card=card))
    if not card:
        scenario.deliver()
    sealed, = conn.execute("SELECT ciphertext FROM eureka_secrets.session_turns WHERE task_id=%s", (first,)).fetchone()
    assert b"node-second" not in sealed
    for actor, chat in (("B", "dm"), ("A", "other")):
        assert not position_available(scenario.run(enqueue(conn, actor, chat), position=2))
    request = scenario.run(enqueue(conn, question="第二份里提到了什么风险？"), position=2)
    assert position_available(request)
    assert "document_count" in request["messages"][0]["content"]
    assert all(item not in json.dumps(request) for item in ("private-title", "node-second", "private-body", "token-A"))
    assert scenario.reads == [("node-second", "风险")]
    assert position_available(scenario.run(enqueue(conn, question="那这份呢"), position=1))
    assert scenario.reads[-1] == ("node-second", "风险")


@pytest.mark.parametrize("failure", ["late", "pending", "expired", "regrant", "tamper", "unknown"])
def test_unusable_newest_turn_blocks_older_documents(conn, scenario, failure):
    scenario.run(enqueue(conn))
    latest = enqueue(conn)
    scenario.run(latest, card=failure not in ("late", "pending"))
    if failure == "expired":
        conn.execute("UPDATE eureka_secrets.session_turns SET expires_at=now() WHERE task_id=%s", (latest,))
        discard_expired_questions(conn, "T", "I")
        assert conn.execute("SELECT count(*) FROM eureka_secrets.session_turns").fetchone() == (1,)
    if failure == "regrant":
        _grant_employee(conn, ACTOR_A, scenario.cipher, access="replacement")
    if failure == "tamper":
        conn.execute("UPDATE eureka_secrets.session_turns SET ciphertext='invalid' WHERE task_id=%s", (latest,))
    if failure == "unknown":
        conn.execute("UPDATE tasks SET status='UNKNOWN' WHERE task_id=%s", (latest,))
    followup = enqueue(conn, question="第二份呢")
    if failure == "late":
        scenario.deliver()
    assert not position_available(scenario.run(followup, position=2))
    assert not scenario.reads


def test_pending_text_precedes_later_cards_and_locked_outbox_is_skipped(conn, database, scenario):
    first, second = enqueue(conn), enqueue(conn)
    scenario.run(first, card=False)
    assert not position_available(scenario.run(second))
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE delivery_status='PENDING'").fetchone() == (2,)
    with psycopg.connect(database, autocommit=True) as sending, sending.transaction():
        sending.execute("SELECT 1 FROM reply_outbox WHERE task_id=%s FOR UPDATE", (first,))
        assert not deliver_one(conn, "T", "I", SimpleNamespace(), doc_search_actors=("A",))
    scenario.deliver()
    assert conn.execute("SELECT task_id FROM reply_outbox WHERE delivery_status='PENDING'").fetchone() == (second,)
    scenario.deliver()


def test_expiry_during_model_selection_does_not_dispatch(conn, scenario, monkeypatch):
    first = enqueue(conn)
    scenario.run(first)
    post = requests.post

    def expire(*args, **kwargs):
        conn.execute("UPDATE eureka_secrets.session_turns SET expires_at=now() WHERE task_id=%s", (first,))
        return post(*args, **kwargs)

    monkeypatch.setattr(requests, "post", expire)
    assert position_available(scenario.run(enqueue(conn), position=1))
    assert not scenario.reads


def test_calendar_then_document_topic_changes_without_carrying_ids(conn, scenario, monkeypatch):
    from eureka.integrations.dingtalk.calendar import CalendarResult

    monkeypatch.setattr("eureka.tasks.agent_calendar.read_today_calendar",
                        lambda *args, **kwargs: CalendarResult("no_match"))
    today = enqueue(conn, question="今天有日程吗")
    scenario.run(today, today=True)
    received, = conn.execute("""
        SELECT e.received_at
        FROM event_inbox e JOIN tasks t USING (tenant_id,installation_id,event_key)
        WHERE t.task_id=%s
    """, (today,)).fetchone()
    date = received.astimezone(ZoneInfo("Asia/Shanghai")).date()
    tomorrow = date + timedelta(days=1)
    seen = []

    def read_range(conn, oauth, lease, start, end, **kwargs):
        seen.append((start, end))
        return CalendarResult("no_match")

    monkeypatch.setattr("eureka.tasks.agent_calendar.read_calendar_range", read_range)
    next_day = scenario.run(enqueue(conn, question="那明天呢"), day=tomorrow)
    assert seen == [(tomorrow, tomorrow)]
    assert '"topic":"calendar"' in next_day["messages"][0]["content"]
    assert date.isoformat() in next_day["messages"][0]["content"]
    scenario.run(enqueue(conn))
    after_docs = scenario.run(enqueue(conn, question="再查今天日程"), today=True)
    assert position_available(after_docs)
    assert not position_available(scenario.run(enqueue(conn, question="第二份呢"), position=2))
    assert not scenario.reads


def test_two_zone_compaction_survives_more_than_four_turns_and_intermediate_non_reads(conn, database, scenario, monkeypatch):
    """Turn 1 survives beyond 6 turns via deterministic compaction and across intermediate non-read/write turns."""
    from eureka.integrations.dingtalk.calendar import CalendarResult

    monkeypatch.setattr("eureka.tasks.agent_calendar.read_today_calendar",
                        lambda *args, **kwargs: CalendarResult("no_match"))
    # Verify 60-minute TTL default and expiry cleanup index from migration 0057.
    idx_exists = conn.execute("""
        SELECT 1 FROM pg_indexes
        WHERE schemaname='eureka_secrets' AND tablename='session_turns' AND indexname='session_turns_expires_idx'
    """).fetchone()
    assert idx_exists == (1,)

    # Turn 1: document search (2 docs)
    t1 = enqueue(conn, question="找项目文档")
    scenario.run(t1)
    ttl_seconds, = conn.execute("""
        SELECT EXTRACT(EPOCH FROM (expires_at - clock_timestamp()))
        FROM eureka_secrets.session_turns WHERE task_id=%s
    """, (t1,)).fetchone()
    assert 3500 <= ttl_seconds <= 3700

    # Turn 2: intermediate unsupported/greeting turn (no session_turns row) -> must NOT wipe Turn 1!
    t2 = enqueue(conn, question="谢谢")
    with psycopg.connect(database, autocommit=True) as worker:
        planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test", "key")
        assert process_model_query(worker, "T", "I", scenario.cipher, planner, _cipher(b"2"),
                                   oauth=_oauth(database, scenario.cipher),
                                   dws_mcp=DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}), doc_search_enabled=True),
                                   calendar_actor="A") == t2
    help_sender = SimpleNamespace(send_help=lambda kind, dest: ("ACCEPTED", "help-receipt"))
    assert deliver_one(conn, "T", "I", help_sender)

    # Turns 3..8: 6 calendar reads -> pushes Turn 1 out of recent WINDOW=6 into compacted summary!
    for i in range(6):
        scenario.run(enqueue(conn, question=f"今天日程 {i}"), today=True)

    # Turn 9: Turn 1 (`documents(2份)`) is STILL preserved in Earlier session summary!
    req9 = scenario.run(enqueue(conn, question="回顾第1轮找过的文档"), today=True)
    system_prompt = req9["messages"][0]["content"]
    assert "Earlier session summary" in system_prompt
    assert "documents(2份)" in system_prompt
    # Stale doc position is still blocked because Turn 8 was calendar, not documents!
    assert not position_available(req9)


def test_explicit_document_handle_survives_interruption_but_not_other_chats(conn, scenario):
    scenario.run(enqueue(conn))
    prompt = scenario.run(enqueue(conn, question="换一个话题"), today=True)
    tool = next(t["function"] for t in prompt["tools"] if t["function"]["name"] == DOC_READ.name)
    key = tool["parameters"]["properties"]["context_ref"]["enum"][1]
    assert key in prompt["messages"][0]["content"] and "node-second" not in str(prompt)
    scenario.run(enqueue(conn, chat="elsewhere"), reference=key)
    assert not scenario.reads
    scenario.run(enqueue(conn, question="回到刚才第二份文档"), reference=key)
    assert scenario.reads == [("node-second", "风险")]


def test_clear_is_private_idempotent_and_old_document_handles_do_not_revive(conn, scenario):
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, accept_callback
    from eureka.tasks import memory_clear

    t1 = enqueue(conn)
    scenario.run(t1)
    existing = scenario.run(enqueue(conn, question="换个话题"), today=True)
    tool = next(t["function"] for t in existing["tools"] if t["function"]["name"] == DOC_READ.name)
    stale = tool["parameters"]["properties"]["context_ref"]["enum"][1]
    scenario.run(enqueue(conn, actor="B"))
    scenario.run(enqueue(conn, chat="other"))

    event = {"senderCorpId": "T", "chatbotCorpId": "T", "robotCode": "bot",
             "senderId": "user-A", "senderStaffId": "A", "chatbotUserId": "robot",
             "msgId": "reset-1", "conversationId": "dm", "conversationType": "1",
             "msgtype": "text", "text": {"content": "/clear"}}

    def callback(data, **kwargs):
        return accept_callback(conn, StreamBinding("T", "I", "bot"), BOT_TOPIC, data,
                               authorization_enabled=True, profile_enabled=True, model_cipher=_cipher(b"2"), **kwargs)

    assert callback({**event, "conversationType": "2", "isInAtList": True}) is None
    reset = callback(event)
    assert reset and callback(event) == reset
    assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (reset,)).fetchone() == (0,)
    sent = []
    sender = SimpleNamespace(send_memory_cleared=lambda actor, body: (sent.append((actor, body)) or ("ACCEPTED", "r")))
    assert deliver_one(conn, "T", "I", sender)
    assert sent == [("A", memory_clear.MESSAGE)]
    assert conn.execute("SELECT delivery_status,template FROM reply_outbox WHERE task_id=%s",
                        (reset,)).fetchone() == ("ACCEPTED", memory_clear.TEMPLATE)

    first_new_turn = scenario.run(enqueue(conn))
    assert stale not in str(first_new_turn) and not position_available(first_new_turn)
    assert position_available(scenario.run(enqueue(conn), position=2))
    assert position_available(scenario.run(enqueue(conn, actor="B"), position=2))
    assert position_available(scenario.run(enqueue(conn, chat="other"), position=2))
    reads_before = list(scenario.reads)
    followup = scenario.run(enqueue(conn, question="读我重置前找的第二份"), reference=stale)
    assert stale not in str(followup) and scenario.reads == reads_before
    # It is a projection cutoff, not deletion of the retained encrypted/auditable history.
    assert conn.execute("SELECT 1 FROM eureka_secrets.session_turns WHERE task_id=%s", (t1,)).fetchone()


def test_selected_contact_text_reply_preserves_focus_for_phone_followup(conn, database, monkeypatch):
    from unittest.mock import Mock
    from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
    from eureka.tasks.contact_read_reply import stage_contact_reply
    from eureka.tasks.session_memory import store_turn
    from eureka.workplace.entities import Candidate, Resolution

    cipher, questions = _cipher(b"1"), _cipher(b"2")
    oauth = _oauth(database, cipher)
    ref = _grant_employee(conn, ACTOR_A, cipher, access="token-A")
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}))
    candidates = (Candidate("T", "I", "person", "staff-1", "测试同事", "部门一"),
                  Candidate("T", "I", "person", "staff-2", "测试同事", "部门二"))
    initial = enqueue(conn, chat="dm-A", question="找测试同事")
    with conn.transaction():
        lease = claim(conn, "T", "I", command="model_query")
        assert lease.task_id == initial
        turn = ReadTurn("contacts", references=tuple(("C", c.ref, c.label, c.hint) for c in candidates))
        store_turn(conn, lease, ACTOR_A, cipher, ref, turn, "contact_read_v1")
        stage_contact_reply(conn, lease, ACTOR_A, ContactSearchResult(Resolution("clarify", candidates)),
                            ref, cipher, query_name="测试同事")
    sender = Mock()
    sender.send_contact_read_result.return_value = ("ACCEPTED", "receipt")
    sender.send_calendar_read_result.return_value = ("ACCEPTED", "receipt")
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture", "key", runtime_turns=True)
    model = Mock(side_effect=AssertionError("known selection/unsupported follow-up should not need a model"))
    monkeypatch.setattr(planner, "_request_selection", model)
    selected = enqueue(conn, chat="dm-A", question="第二个")
    assert process_model_query(conn, "T", "I", cipher, planner, questions, oauth=oauth, dws_mcp=dws) == selected
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors)
    assert "部门二" in sender.send_contact_read_result.call_args.args[1]
    assert "部门一" not in sender.send_contact_read_result.call_args.args[1]
    model.assert_not_called()
    from eureka.integrations.dingtalk.dws_contacts import ContactDetailResult
    from eureka.tasks import agent_execution
    phone_value = "13800000000"  # synthetic fixture only
    def scoped_read(conn, oauth, lease, candidate, fields, **kwargs):
        assert candidate.ref == "staff-2" and candidate.label == "测试同事"
        assert fields == ("mobile",) and kwargs["expected_ref"] == ref
        return ContactDetailResult("resolved", candidate.label, (("mobile", phone_value),))
    detail = Mock(side_effect=scoped_read)
    monkeypatch.setattr(agent_execution, "read_org_contact_details", detail)
    def select(content, prompt, tools, *, phase="initial", **kwargs):
        assert phone_value not in content + prompt and "staff-" not in content + prompt
        if phase == "initial":
            tool = next(t for t in tools if t.name == "get_org_contact_details")
            keys = tool.parameters["properties"]["context_ref"]["enum"]
            assert len(keys) == 1
            return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function", "function": {"name": tool.name,
                    "arguments": json.dumps({"context_ref": keys[0], "fields": ["mobile"], "remaining":[]})},
            }]}}]}
        items = json.loads(content)["observations"]["goal_items"]
        assert json.loads(content)["observations"].get("step_1_contact_fields") == {"mobile": "available"}
        return {"choices": [{"finish_reason":"stop","message":{"content":json.dumps({
            "completed": list(items), "remaining": [],
        })}}]}
    monkeypatch.setattr(planner, "_request_selection", select)
    phone = enqueue(conn, chat="dm-A", question="他电话多少")
    assert process_model_query(conn, "T", "I", cipher, planner, questions, oauth=oauth, dws_mcp=dws) == phone
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors)
    body = sender.send_contact_read_result.call_args.args[1]
    assert phone_value in body and "测试同事" in body
    assert "staff-" not in body and "部门一" not in body
    detail.assert_called_once()
    sealed, = conn.execute("SELECT ciphertext FROM eureka_secrets.session_turns WHERE task_id=%s",(phone,)).fetchone()
    assert phone_value not in cipher.open_session_turn(ACTOR_A, phone, sealed)


def test_contact_search_and_detail_in_one_goal(conn, database, monkeypatch):
    from unittest.mock import Mock
    from eureka.integrations.dingtalk.dws_contacts import ContactDetailResult, ContactSearchResult
    from eureka.tasks import agent_directory, agent_execution
    from eureka.workplace.entities import Candidate, Resolution

    cipher, questions = _cipher(b"1"), _cipher(b"2")
    oauth = _oauth(database, cipher)
    ref = _grant_employee(conn, ACTOR_A, cipher, access="token-A")
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}))
    candidate = Candidate("T", "I", "person", "fixture-staff-id", "测试员工", "测试部门")
    email = "fixture@example.invalid"
    search = Mock(return_value=ContactSearchResult(Resolution("resolved", (candidate,))))
    detail = Mock(return_value=ContactDetailResult("resolved", candidate.label, (("email", email),)))
    monkeypatch.setattr(agent_directory, "search_org_contacts", search)
    monkeypatch.setattr(agent_execution, "read_org_contact_details", detail)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture", "key", runtime_turns=True)
    turns = []

    def tool_call(name, args):
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": name, "arguments": json.dumps(args)},
        }]}}]}

    def select(content, prompt, tools, *, phase="initial", **kwargs):
        assert email not in content + prompt and candidate.ref not in content + prompt
        names = {t.name: t for t in tools}
        if phase == "initial" and not turns:
            turns.append("plan")
            assert "get_org_contact_details" not in names
            return tool_call("plan_task", {"objectives": [{"kind": "contact_details", "requires": ["contacts"]}]})
        if "search" not in turns:
            turns.append("search")
            assert "search_org_contacts" in names and "get_org_contact_details" not in names
            return tool_call("search_org_contacts", {"name": candidate.label})
        if "detail" not in turns:
            turns.append("detail")
            tool = names["get_org_contact_details"]
            assert tool.parameters["properties"]["context_ref"]["enum"] == ["C1"]
            with pytest.raises(ValueError):
                tool.parse_arguments({"context_ref": "C2", "fields": ["email"]})
            return tool_call(tool.name, {"context_ref": "C1", "fields": ["email"]})
        items = json.loads(content)["observations"]["goal_items"]
        return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
            "completed": list(items), "remaining": [],
        })}}]}

    monkeypatch.setattr(planner, "_request_selection", select)
    task = enqueue(conn, chat="dm-A", question="测试员工的邮箱是什么")
    assert process_model_query(conn, "T", "I", cipher, planner, questions, oauth=oauth, dws_mcp=dws) == task
    sender = Mock()
    sender.send_contact_read_result.return_value = ("ACCEPTED", "receipt")
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors)
    assert email in sender.send_contact_read_result.call_args.args[1]
    assert candidate.ref not in sender.send_contact_read_result.call_args.args[1]
    search.assert_called_once()
    detail.assert_called_once()
    assert detail.call_args.args[3] == candidate
    assert detail.call_args.kwargs["expected_ref"] == ref


@pytest.mark.parametrize("coverage", ["ok", "partial", "no_match"])
@pytest.mark.parametrize("with_social", [False, True])
@pytest.mark.parametrize("knowledge_base", [False, True])
def test_delivered_doc_query_scope_refinement_after_restart(conn, database, monkeypatch, coverage,
                                                            with_social, knowledge_base):
    from unittest.mock import Mock
    from eureka.tasks.reply_content import ReplyContent
    cipher = _cipher(b"1")
    oauth = _oauth(database, cipher)
    _grant_employee(conn, ACTOR_A, cipher, access="synthetic-token")
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}), doc_search_enabled=True)
    item = DwsDocItem("hidden-old-node", "旧周报", doc_url="https://alidocs.dingtalk.com/i/nodes/fixture")
    calls = []

    def search(*args, **kwargs):
        calls.append((args[3], kwargs.get("folder"), kwargs.get("extensions")))
        if len(calls) == 1:
            return DocSearchOutcome(coverage, "周报", (item,) if coverage != "no_match" else ())
        return DocSearchOutcome("ok", "周报", folder="研发资料", items=())

    monkeypatch.setattr(model_tool_executors, "search_my_docs", search)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test", "key", runtime_turns=True)
    first = enqueue(conn, question="/find-doc 周报")
    assert process_model_query(conn, "T", "I", cipher, planner, _cipher(b"2"), oauth=oauth, dws_mcp=dws) == first
    sender = Mock()
    sender.send_group_read_result.return_value = ("ACCEPTED", "receipt")
    sender.send_calendar_read_result.return_value = ("ACCEPTED", "receipt")
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors)
    sealed, = conn.execute("SELECT ciphertext FROM eureka_secrets.session_turns WHERE task_id=%s", (first,)).fetchone()
    stored = json.loads(cipher.open_session_turn(ACTOR_A, first, sealed))[3]
    assert set(stored["document_query"]) == {"keyword", "folder", "extensions", "recent_mode", "coverage"}
    assert stored["document_meta"]["state_version"] == 2
    if coverage != "no_match":
        assert isinstance(sender.send_group_read_result.call_args.args[1], ReplyContent)

    if with_social:
        monkeypatch.setattr(requests, "post", lambda *args, **kwargs: _json_resp({
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                "reply": "不客气。", "kind": "conversation", "relation": "social",
            })}}],
        }))
        thanks = enqueue(conn, question="谢谢")
        with psycopg.connect(database, autocommit=True) as worker:
            assert process_model_query(worker, "T", "I", cipher, planner, _cipher(b"2"),
                                       oauth=oauth, dws_mcp=dws) == thanks
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors)

    def model(url, **kwargs):
        messages = kwargs["json"]["messages"]
        system, user = messages[0]["content"], messages[1]["content"]
        if "goal_evidence" in user:
            data = json.loads(user)
            review = {"completed": list(data["observations"]["goal_items"]), "remaining": []}
            return _json_resp({"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(review)}}]})
        assert "周报" in system and '"document_query"' in system and coverage in system
        assert "hidden-old-node" not in system
        tool = next(t["function"] for t in kwargs["json"]["tools"] if t["function"]["name"] == DOC_SEARCH.name)
        assert "query_relation" in tool["parameters"]["properties"]
        return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": DOC_SEARCH.name,
            "arguments": json.dumps({"folder": "AICC团队知识库" if knowledge_base and "知识库" in user else "研发资料",
                                     "query_relation": "scope_refinement", "remaining": []})}
        }]}}]})
    monkeypatch.setattr(requests, "post", model)
    follow = enqueue(conn, question="在AICC团队知识库里查找" if knowledge_base else "在研发资料里查找")
    with psycopg.connect(database, autocommit=True) as worker:
        assert process_model_query(worker, "T", "I", cipher, planner, _cipher(b"2"),
                                   oauth=oauth, dws_mcp=dws) == follow
    if knowledge_base:
        assert calls == [("周报", None, None)]
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors)
        assert "知识库的完整检索范围" in sender.send_calendar_read_result.call_args.args[1]
        next_turn = enqueue(conn, question="改在研发资料文件夹里查找")
        with psycopg.connect(database, autocommit=True) as worker:
            assert process_model_query(worker, "T", "I", cipher, planner, _cipher(b"2"),
                                       oauth=oauth, dws_mcp=dws) == next_turn
        assert calls == [("周报", None, None), ("周报", "研发资料", None)]
    else:
        assert calls == [("周报", None, None), ("周报", "研发资料", None)]
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors)
        assert "研发资料" in sender.send_group_read_result.call_args.args[1]


def test_scope_refinement_is_bound_to_latest_delivered_query_and_keeps_filters():
    from eureka.agent.session import DocumentQuery
    from eureka.tools.doc_tools import DOC_SEARCH
    query = DocumentQuery("周报", "原范围", ("pdf",), coverage="partial")
    turn = ReadTurn("documents", document_query=query)
    context = ConversationContext(SessionView(((uuid4(), turn),)))
    bound, = context.bind([DOC_SEARCH])
    p = bound.parse_arguments({"folder": "测试范围", "query_relation": "scope_refinement"})
    assert p.doc_query == "周报" and p.doc_extensions == ("pdf",) and p.doc_folder == "测试范围"
    for args in ({"folder": "测试范围"}, {"query_relation": "scope_refinement"},
                 {"folder": "测试范围", "query_relation": "scope_refinement", "keyword": "其他"},
                 {"folder": "测试范围", "query_relation": "scope_refinement", "extensions": ["docx"]}):
        with pytest.raises(ValueError):
            bound.parse_arguments(args)
    changed_keyword = bound.parse_arguments({"keyword": "计划", "query_relation": "keyword_refinement"})
    assert changed_keyword.doc_folder == "原范围" and changed_keyword.doc_extensions == ("pdf",)
    new = bound.parse_arguments({"folder": "测试范围", "query_relation": "new_search"})
    assert new.doc_query is None
    changed = ConversationContext(SessionView(((uuid4(), ReadTurn("conversation")), (uuid4(), turn))))
    assert changed.bind([DOC_SEARCH])[0] == DOC_SEARCH
    gap = ConversationContext(SessionView(((uuid4(), turn),), latest_is_contiguous=False))
    assert gap.bind([DOC_SEARCH])[0] == DOC_SEARCH


def test_explicit_social_turn_preserves_only_document_query_focus():
    from eureka.agent.session import DocumentQuery
    from hashlib import sha256

    doc = ReadTurn("documents", nodes=("hidden-node",),
                   document_query=DocumentQuery("周报", extensions=("pdf",), coverage="partial",
                                                displayed_count=1))
    social = ReadTurn("conversation", dialogue_relation="social", summary="谢谢")
    view = SessionView(((uuid4(), social), (uuid4(), doc)), query_focus_index=1)
    context = ConversationContext(view)
    assert view.document_count == 0
    assert view.latest_document_query.keyword == "周报"
    proposal = context.bind([DOC_SEARCH])[0].parse_arguments({
        "folder": "研发资料", "query_relation": "scope_refinement",
    })
    assert proposal.doc_query == "周报" and proposal.doc_extensions == ("pdf",)
    assert context.evidence_key != ConversationContext(
        SessionView(((uuid4(), social), (uuid4(), doc)), query_focus_index=None)
    ).evidence_key
    unverified = ReadTurn("documents", document_query=DocumentQuery(
        "周报", folder="未定位的文件夹", coverage="partial", scope_verified=False,
    ))
    assert SessionView(((uuid4(), unverified),)).latest_document_query is None
    legacy_task = uuid4()
    legacy_turn = ReadTurn("documents", document_query=DocumentQuery("周报"))
    legacy = SessionView(((legacy_task, legacy_turn),), query_focus_index=0)
    old_payload = [True, [(str(legacy_task), legacy_turn.view())]]
    assert legacy.evidence_key == sha256(json.dumps(old_payload, sort_keys=True).encode()).hexdigest()
    assert DocumentQuery("周报", state_version=2).view()["state_version"] == 2
