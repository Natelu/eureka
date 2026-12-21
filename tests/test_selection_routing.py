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
