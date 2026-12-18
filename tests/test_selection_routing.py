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
