from unittest.mock import Mock

import pytest

from eureka.agent.activity import activity_sink, observe_event, report_model_phase, report_step_label
from eureka.tasks.message_activity import ActivitySettings, _state_label, _write_state_label
from eureka.integrations.dingtalk.reply import RobotReplies


def test_activity_frames_are_replaceable_and_bounded():
    assert ActivitySettings.from_env({}).frames == ("◐", "◓", "◑", "◒")
    assert ActivitySettings.from_env({"EUREKA_ACTIVITY_FRAMES": "⠋,⠙,⠹",
                                      "EUREKA_ACTIVITY_INTERVAL_SECONDS": "2.5"}).frames == ("⠋", "⠙", "⠹")
    invalid = ActivitySettings.from_env({"EUREKA_ACTIVITY_FRAMES": "too-long",
                                         "EUREKA_ACTIVITY_INTERVAL_SECONDS": "0.1"})
    assert invalid == ActivitySettings()


def test_runtime_activity_uses_only_fixed_semantics_and_counts():
    phases = []
    with activity_sink(lambda p,c: phases.append((p,c))):
        report_model_phase("initial")
        observe_event("private_dialogue_decision", {"tool_id": "agent.tool_search"})
        report_step_label("搜索可见文档：「PRIVATE_QUERY」")
        observe_event("agent_tool_result", {"tool_id": "workplace.docs.search", "item_count": 30, "outcome": "partial", "title": "PRIVATE_DOC"})
        report_model_phase("repair_tool")
        observe_event("agent_loop_finished", {})
    assert phases == [("understand",None),("discover",None),("docs",None),
                      ("found_docs",30),("repair",None),("organize",None)]
    assert "PRIVATE" not in str(phases)


@pytest.mark.parametrize("status,goal,child,delivery,expected", [
    ("SUCCEEDED","WAITING_INPUT",None,"ACCEPTED","⏳ 等待补充"),
    ("SUCCEEDED","WAITING_SELECTION","WAITING_CONFIRMATION","ACCEPTED","⏳ 等待选择"),
    ("SUCCEEDED","PROPOSAL_QUEUED","WAITING_CONFIRMATION","ACCEPTED","⏳ 等待确认"),
    ("SUCCEEDED","INTERRUPTED",None,"ACCEPTED","⚠️ 已中断"),
    ("SUCCEEDED","REVIEW_REQUIRED",None,"ACCEPTED","✅ 已回复"),
    ("FAILED","BLOCKED",None,"ACCEPTED","⚠️ 本轮未完成"),
    ("SUCCEEDED",None,None,"UNKNOWN","⚠️ 投递未确认"),
    ("CANCELLED",None,None,None,"⏹ 已取消"),
    ("WAITING_AUTH",None,None,None,"⏳ 等待授权"),
])
def test_terminal_badge_never_animates_and_no_false_write_completion(status,goal,child,delivery,expected):
    assert _state_label(status,"understand",None,goal,child,delivery,True,False) == (expected,False,expected != "⏳ 等待确认")


def test_reaction_replaces_previous_exact_label_without_retries(monkeypatch):
    sender = RobotReplies("app","secret","bot")
    sender._token = Mock(return_value="fake")
    response = Mock(status_code=200)
    response.json.return_value = {"success":True}
    post = Mock(return_value=response)
    monkeypatch.setattr("requests.post", post)
    assert sender.replace_activity_emotion("dm","human-msg","◐ 搜索文档","◓ 搜索文档") == "ACCEPTED"
    recall, add = post.call_args_list
    assert recall.args[0].endswith("/emotion/recall")
    assert add.args[0].endswith("/emotion/reply")
    assert recall.kwargs["json"]["textEmotion"]["text"] == "◐ 搜索文档"
    assert add.kwargs["json"]["textEmotion"]["text"] == "◓ 搜索文档"
    assert add.kwargs["json"]["openMsgId"] == "human-msg"
    response.status_code = 500
    post.reset_mock()
    assert sender.replace_activity_emotion("dm","human-msg","◓ 搜索文档","◑ 搜索文档") == "UNKNOWN"
    assert post.call_count == 1

@pytest.mark.parametrize("status,ledger,confirmation,result,stale,expected", [
    ("WAITING_CONFIRMATION","WAITING","ACCEPTED",None,False,("⏳ 等待确认",False,False)),
    ("WAITING_CONFIRMATION","WAITING","ACCEPTED",None,True,("⚠️ 状态待确认",False,True)),
    ("QUEUED","CONFIRMED","DELIVERED",None,False,("执行并核验",True,False)),
    ("SUCCEEDED","VERIFIED","DELIVERED","PENDING",False,("正在回复",True,False)),
    ("SUCCEEDED","VERIFIED","DELIVERED","ACCEPTED",False,("✅ 已完成",False,True)),
    ("FAILED","CONFIRMED","DELIVERED","ACCEPTED",False,("⚠️ 本轮未完成",False,True)),
    ("SUCCEEDED","VERIFIED","DELIVERED","UNKNOWN",False,("⚠️ 结果投递未确认",False,True)),
    ("CANCELLED","CANCELLED","ACCEPTED",None,False,("⏹ 已取消",False,True)),
    ("EXPIRED","EXPIRED","ACCEPTED",None,False,("⌛ 确认已过期",False,True)),
])
def test_write_projection_requires_ledger_and_final_delivery(status, ledger, confirmation, result, stale, expected):
    assert _write_state_label(status,ledger,confirmation,result,True,stale) == expected
