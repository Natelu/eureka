import json

import pytest

from eureka.agent.planner import ChatPlanner, InvalidToolProposal, _guard_draft_clarification, parse_tool_proposal
from eureka.tools.ask_user_question import ASK_USER_QUESTION
from eureka.tools.calendar_tools import CALENDAR_PROPOSE
from eureka.tools.registry import admitted_tools


def _response(name, arguments):
    return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}}]}


@pytest.mark.parametrize("text", [
    "确认后我只生成会议提案，需要你自行确认执行。回复「确认」即可。是否按此安排？",
    "会议提案已按确认信息生成：主题卡片测试。是否还需要我处理其他事项？",
    "已生成待办确认卡，是否需要其他帮助？",
])
def test_rejects_fake_approval_and_unverified_draft_status(text):
    question = ASK_USER_QUESTION.parse_arguments({"questions": [{"question": text}]})
    with pytest.raises(InvalidToolProposal) as exc:
        _guard_draft_clarification(question)
    assert exc.value.detail == "draft_confirmation"


def test_keeps_real_missing_time_question():
    question = ASK_USER_QUESTION.parse_arguments({
        "questions": [{"question": "会议几点开始？", "parameter": "start_at"}],
    })
    _guard_draft_clarification(question)


def test_replans_as_a_real_proposal_after_fake_confirmation(monkeypatch):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture", "fixture")
    tools = [ASK_USER_QUESTION, CALENDAR_PROPOSE]
    messages = iter([
        _response(ASK_USER_QUESTION.name, {"questions": [{"question": "是否按此安排？"}]}),
        _response(CALENDAR_PROPOSE.name, {
            "summary": "卡片测试", "is_all_day": False,
            "start_at": "2030-12-18T17:00:00+08:00", "end_at": "2030-12-18T18:00:00+08:00",
        }),
    ])
    sent = []

    def fake_request(payload, prompt, offered, *, phase):
        sent.append((prompt, phase))
        return next(messages)

    def parse(body):
        proposal = parse_tool_proposal(body, admitted_tools(*tools))
        _guard_draft_clarification(proposal)
        return proposal

    monkeypatch.setattr(planner, "_request_selection", fake_request)
    result = planner._validated_selection("继续处理原日程", "", tools, parse, None, phase="resume_question")
    assert result.tool_id == CALENDAR_PROPOSE.tool_id
    assert result.calendar_request is not None
    assert [phase for _, phase in sent] == ["resume_question", "repair_tool"]
    assert "real confirmation card" in sent[-1][0]
