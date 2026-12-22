from datetime import datetime
from zoneinfo import ZoneInfo

from eureka.tasks.calendar_request import parse_calendar_request
from eureka.tasks.selection_routing import explicit_meeting_choice, prefer_verified_choice
from eureka.tools.ask_user_question import ask_user_question


NOW = datetime(2026, 12, 18, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
REQUEST = "在 12 月 22 日北京时间下午 5 点和李明开 30 分钟的会，标题叫「换卡验收」"
CHOICES = {"C1": "C1 · 李明（研发）", "C2": "C2 · 李明（运营）"}


def test_exact_meeting_uses_request_fields_only():
    proposal = explicit_meeting_choice(REQUEST, "李明", NOW)
    event = parse_calendar_request(proposal.calendar_request)
    assert event["start"].isoformat() == "2026-12-22T17:00:00+08:00"
    assert event["end"].isoformat() == "2026-12-22T17:30:00+08:00"
    assert event["summary"] == "换卡验收"
    assert proposal.calendar_attendee_names == ("李明",)
    for request in ("不要" + REQUEST, REQUEST + "也邀请另一个人", REQUEST.replace("下午 ", ""),
                    REQUEST.replace("22 日", "17 日"), REQUEST.replace("30 分钟", "0 分钟")):
        assert explicit_meeting_choice(request, "李明", NOW) is None
    assert explicit_meeting_choice(REQUEST, "另一个李明", NOW) is None


def test_missing_time_does_not_turn_into_candidate_question():
    ask = ask_user_question(candidates=CHOICES).parse_arguments(
        {"questions": [{"question": "几点开始？", "parameter": "start_at"}]}
    )
    assert prefer_verified_choice(ask, CHOICES) is ask
    bare = ask_user_question(candidates=CHOICES).parse_arguments({"questions": [{"question": "哪个时间合适？"}]})
    assert prefer_verified_choice(bare, CHOICES) is bare


def test_choice_from_validated_card_beats_unrelated_text():
    ask = ask_user_question(candidates=CHOICES).parse_arguments({
        "questions": [
            {"question": "几点开始？", "parameter": "start_at"},
            {"question": "哪一位李明？", "candidate_refs": ["C1", "C2"]},
        ],
    })
    result = prefer_verified_choice(ask, CHOICES)
    assert result.user_questions.questions == [ask.user_questions.questions[1]]
    assert result.user_questions.known == ask.user_questions.known


def test_only_current_verified_person_refs_repair_a_bare_choice():
    ask = ask_user_question(candidates=CHOICES).parse_arguments({
        "known": [{"label": "时间", "value": "17:00"}],
        "questions": [{"question": "请确认要邀请哪一位？"}],
    })
    assert prefer_verified_choice(ask, {}) is ask
    result = prefer_verified_choice(ask, CHOICES)
    assert result.user_questions.questions[0]["candidate_refs"] == ["C1", "C2"]
    assert result.user_questions.known == {"时间": "17:00"}


def test_card_resume_uses_latest_explicit_user_request_not_modeled_known_time():
    from dataclasses import replace
    from datetime import timedelta
    from uuid import uuid4
    from eureka.agent.loop_memory import LoopMemory
    from eureka.tasks.pending_question import PendingQuestion
    from eureka.tasks.selection_routing import selected_meeting_proposal

    asked = ask_user_question(candidates=CHOICES).parse_arguments({
        "known": [{"label": "时间", "value": "19:00"}],
        "questions": [{"question": "选哪位同事？", "candidate_refs": ["C1", "C2"]}],
    }).user_questions
    memory = LoopMemory(contacts={"C1": ["staff-1", "李明", "研发"], "C2": ["staff-2", "李明", "运营"]})
    memory.select(asked, "B")
    pending = PendingQuestion.start(REQUEST, NOW, uuid4(), asked, business_tool="agent")
    draft = selected_meeting_proposal(pending, "B", memory, NOW)
    assert parse_calendar_request(draft.calendar_request)["start"].hour == 17
    assert memory.contact_bindings() == {"李明": ["staff-2"]}
    assert selected_meeting_proposal(pending, "A", memory, NOW) is None
    has_edit = pending.advance("改到下午两点", NOW, uuid4(), asked)
    assert selected_meeting_proposal(has_edit, "B", memory, NOW) is None
    new_complete = pending.advance(REQUEST.replace("下午 5 点", "下午 2 点"), NOW, uuid4(), asked)
    assert parse_calendar_request(selected_meeting_proposal(new_complete, "B", memory, NOW).calendar_request)["start"].hour == 14
    assert selected_meeting_proposal(pending, "B", memory, NOW + timedelta(days=5)) is None
    assert selected_meeting_proposal(replace(pending, quote="旧转发"), "B", memory, NOW) is None


def test_resolve_recent_contact_disambiguation_matches_department_or_ordinal_only():
    from types import SimpleNamespace
    from uuid import uuid4
    from eureka.agent.session import ReadTurn
    from eureka.identity.authorization import Principal
    from eureka.tasks.selection_routing import resolve_recent_contact_disambiguation

    principal = Principal("T", "I", "A")
    turn = ReadTurn(
        "contacts",
        summary="张三",
        references=(
            ("C", "staff-rd", "张三", "研发部·后端"),
            ("C", "staff-mkt", "张三", "市场部"),
        ),
    )
    session = SimpleNamespace(turns=((uuid4(), turn),))

    rd = resolve_recent_contact_disambiguation("研发部那个", session, principal)
    assert rd is not None and rd.ref == "staff-rd" and rd.label == "张三"

    mkt = resolve_recent_contact_disambiguation("第二个", session, principal)
    assert mkt is not None and mkt.ref == "staff-mkt"

    # Never hijack sentences that contain an actual business action
    assert resolve_recent_contact_disambiguation("约研发部那个明天下午开会", session, principal) is None
    assert resolve_recent_contact_disambiguation("给研发部那个建个待办", session, principal) is None
    # Ambiguous or non-matching reply returns None
    assert resolve_recent_contact_disambiguation("张三", session, principal) is None


def test_cross_group_message_context_stores_and_resolves_per_hit_group_scope(monkeypatch):
    from datetime import date, datetime
    from types import SimpleNamespace
    from unittest.mock import MagicMock, Mock
    from uuid import uuid4
    from eureka.identity.authorization import Principal
    from eureka.tools.gateway import MessageSearchOutcome
    from eureka.tasks import message_context as mc

    stored = {}
    monkeypatch.setattr(mc, "_store_context", lambda conn, lease, principal, cred, cipher, ctx, **kw: stored.update(ctx))

    def _hit(mid, cid, title, sender, snippet, at, single_chat):
        return SimpleNamespace(
            open_message_id=mid, open_conversation_id=cid, conversation_title=title,
            sender=sender, snippet=snippet, occurred_at=at, single_chat=single_chat,
        )

    hits = (
        _hit("m1", "cid-alpha", "项目A群", "小明", "昨天上线时间确认", datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai")), False),
        _hit("m2", "cid-dm", "私聊", "小红", "私聊上线消息", datetime(2026, 12, 20, 11, 0, tzinfo=ZoneInfo("Asia/Shanghai")), True),
        _hit("m3", "cid-beta", "项目B群", "小李", "上线前需要回归测试", datetime(2026, 12, 20, 15, 0, tzinfo=ZoneInfo("Asia/Shanghai")), False),
    )
    outcome = MessageSearchOutcome(
        status="ok", keyword="上线", group_name=None, group_ref=None,
        hits=hits, date_range=(date(2026, 12, 20), date(2026, 12, 20)),
    )
    mc.store_message_context(MagicMock(), SimpleNamespace(key=("T", "I", uuid4())), Principal("T", "I", "A"), outcome, uuid4(), Mock())
    assert stored["group_refs"] == ["cid-alpha", None, "cid-beta"]
    assert stored["group_names"] == ["项目A群", None, "项目B群"]
    assert stored["message_ids"] == ["m1", "", "m3"]
    assert stored["implicit_allowed"] is False

    # Verify read_message_context resolves position=3 to 项目B群 / cid-beta / m3, and rejects position=2 (single_chat)
    import json
    fake_conn = MagicMock()
    fake_conn.execute.return_value.fetchone.return_value = (uuid4(), b"sealed")
    monkeypatch.setattr(mc, "_require_owner", lambda conn, lease: ("A", "dm-A", "private", "model_query"))
    fake_cipher = Mock(
        credential_is_current=Mock(return_value=True),
        open_message_context=Mock(return_value=json.dumps(stored)),
    )
    execution = SimpleNamespace(principal=Principal("T", "I", "A"), credential_ref=uuid4(), received_at=NOW)
    lease = SimpleNamespace(key=("T", "I", uuid4()))

    res3 = mc.read_message_context(fake_conn, lease, execution, fake_cipher, position=3)
    assert res3 == {
        "arguments": {"keyword": "上线", "start_date": "2026-12-20", "end_date": "2026-12-20", "group_name": "项目B群"},
        "group_ref": "cid-beta",
        "message_id": "m3",
    }
    assert mc.read_message_context(fake_conn, lease, execution, fake_cipher, position=2) is None


def test_verified_meeting_add_attendee_limitation_keeps_followup_reference():
    from uuid import uuid4
    from eureka.agent.conversation import ConversationContext
    from eureka.agent.session import ReadTurn, SessionView
    from eureka.tasks.selection_routing import contextual_capability_limit, recent_calendar_reference

    ref_task = uuid4()
    stale = ReadTurn("calendar", dates=("2026-12-21", "2026-12-21"),
                     references=(("E", "old-event", "旧会议"),))
    verified = ReadTurn("calendar_write", dates=("2026-12-23", "2026-12-23"),
                        references=(("E", "new-event", "已创建并回查确认：评审会"),))
    session = SessionView(((ref_task, verified), (uuid4(), stale)))
    limitation = contextual_capability_limit("这个视频会议再添加一个人员 测试同事", session)
    assert "还不能向已创建的会议追加参会人" in limitation
    assert "本次没有重新创建会议" in limitation
    after = ConversationContext(SessionView(((uuid4(), ReadTurn("conversation", summary=limitation)),
                                            *session.turns)))
    reference = recent_calendar_reference("撤销刚才的会议吧", after)
    assert after.references()[reference].resource == "new-event"
    assert recent_calendar_reference("撤销刚才查询的会议", after) is None
    # A pending proposal or a later cancellation is not a verified event reference.
    for status in ("已提议确认卡", "已取消并回查确认的日程"):
        pending = ConversationContext(SessionView(((uuid4(), ReadTurn("calendar_write", summary=status)), *session.turns)))
        assert recent_calendar_reference("撤销刚才的会议吧", pending) is None
        assert contextual_capability_limit("再加一个 测试同事", pending.session) is None
