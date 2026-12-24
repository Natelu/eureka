import json
from unittest.mock import Mock, patch

import pytest
import requests

from eureka.integrations.dingtalk.reply import RobotReplies


def response(status, data):
    return Mock(status_code=status, json=Mock(return_value=data))


@pytest.mark.parametrize("kind,field,value", [
    ("private", "userIds", ["test"]), ("group", "openConversationId", "test")])
def test_recipient_and_receipt(kind, field, value):
    with patch("eureka.ops.detail.rendered") as captured, patch("requests.post", side_effect=[
        response(200, {"accessToken": "synthetic"}), response(200, {"processQueryKey": "receipt"})
    ]) as post:
        assert RobotReplies("app", "synthetic", "bot").send_help(kind, "test") == ("ACCEPTED", "receipt")
    assert post.call_args.kwargs["json"][field] == value
    payload = post.call_args.kwargs["json"]
    assert payload["msgKey"] == "sampleMarkdown"
    captured.assert_called_once_with("text", json.loads(payload["msgParam"])["text"])
    assert not post.call_args.kwargs["allow_redirects"]


@pytest.mark.parametrize("result,expected", [
    (requests.Timeout(), "UNKNOWN"), (response(200, {}), "UNKNOWN"),
    (response(200, {"invalidStaffIdList": ["test"]}), "FAILED"), (response(403, {}), "FAILED")])
def test_no_second_send_after_error(result, expected):
    with patch("requests.post", side_effect=[response(200, {"accessToken": "fake"}), result]) as post:
        assert RobotReplies("app", "synthetic", "bot").send_help("private", "test") == (expected, None)
    assert post.call_count == 2


@pytest.mark.parametrize("reader,status,expected", [
    ("test", "READ", True), ("other", "READ", False), ("test", "UNREAD", False)])
def test_private_verification(reader, status, expected):
    data = {"messageReadInfoList": [{"userId": reader, "readStatus": status}]}
    with patch("requests.post", return_value=response(200, {"accessToken": "fake"})), \
            patch("requests.get", return_value=response(200, data)) as get:
        assert RobotReplies("app", "fake", "bot").read_confirmed("private", "test", "key") is expected
        assert get.call_args.kwargs["params"] == {"processQueryKey": "key", "robotCode": "bot"}


@pytest.mark.parametrize("data,expected", [
    ({"sendStatus": "SUCCESS"}, False), ({"readUserIds": []}, False), ({"readUserIds": ["B"]}, True)])
def test_group_verification(data, expected):
    with patch("requests.post", side_effect=[response(200, {"accessToken": "fake"}), response(200, data)]) as post:
        assert RobotReplies("app", "fake", "bot").read_confirmed("group", "group-a", "key") is expected
        assert post.call_args.kwargs["json"]["openConversationId"] == "group-a"
        assert post.call_args.args[0].endswith("/groupMessages/query")


def test_help_lists_enabled_private_commands_and_uses_footer():
    sender = RobotReplies("app", "fake", "bot", authorization_enabled=True, profile_enabled=True)
    with patch("requests.post", side_effect=[
        response(200, {"accessToken": "fake"}), response(200, {"processQueryKey": "receipt"})
    ]) as post:
        assert sender.send_help("private", "test") == ("ACCEPTED", "receipt")
    assert post.call_args.kwargs["json"]["msgKey"] == "sampleMarkdown"
    content = json.loads(post.call_args.kwargs["json"]["msgParam"])["text"]
    assert all(command in content for command in ("/help", "/authorize", "/whoami", "/revoke"))
    assert "/ask" not in content
    assert content.endswith("\n\n*由 AI 代发*")
    assert content.count("由 AI 代发") == 1


def test_help_lists_admitted_natural_language_capabilities_only_for_admitted_private_actor():
    sender = RobotReplies(
        "app", "fake", "bot",
        authorization_enabled=True, profile_enabled=True, model_enabled=True,
        calendar_read_actor="A", calendar_write_actor="A",
        todo_read_actors={"A"}, todo_write_actor="A",
        contact_search_actors={"A"}, group_search_actors={"A"}, group_messages_actors={"A"},
        doc_search_actors={"A"}, form_card_enabled=True,
    )
    with patch("requests.post", side_effect=[
        response(200, {"accessToken": "fake"}), response(200, {"processQueryKey": "r1"}),
        response(200, {"accessToken": "fake"}), response(200, {"processQueryKey": "r2"}),
        response(200, {"accessToken": "fake"}), response(200, {"processQueryKey": "r3"}),
    ]) as post:
        assert sender.send_help("private", "A") == ("ACCEPTED", "r1")
        assert sender.send_help("private", "B") == ("ACCEPTED", "r2")
        assert sender.send_help("group", "G1") == ("ACCEPTED", "r3")

    msg_a = json.loads(post.call_args_list[1].kwargs["json"]["msgParam"])["text"]
    msg_b = json.loads(post.call_args_list[3].kwargs["json"]["msgParam"])["text"]
    msg_g = json.loads(post.call_args_list[5].kwargs["json"]["msgParam"])["text"]

    for expected in (
        "【直接说话就能办】", "查日程", "管日程", "批量操作", "查待办", "建待办", "找同事", "找群", "搜消息",
        "总结讨论", "查 @ 我的消息", "未读会话", "找/读文档", "文件夹检索", "【多轮对话与联动】", "确认卡片", "/authorize",
    ):
        assert expected in msg_a
    assert ("查日程" not in msg_b and "查待办" not in msg_b and "找同事" not in msg_b
            and "搜消息" not in msg_b and "查 @ 我的消息" not in msg_b and "未读会话" not in msg_b
            and "找/读文档" not in msg_b and "也可以直接输入办公问题" in msg_b)
    assert ("/authorize" not in msg_g and "查日程" not in msg_g and "找同事" not in msg_g
            and "搜消息" not in msg_g and "查 @ 我的消息" not in msg_g and "未读会话" not in msg_g
            and "找/读文档" not in msg_g and "/help" in msg_g)


@pytest.mark.parametrize("previous", ["你好", "你好\n由 AI 代发", "你好\n\n由 AI 代发\n由 AI 代发"])
def test_plain_attribution_is_compact_and_not_duplicated(previous):
    from eureka.integrations.dingtalk.presentation import plain_attribution

    assert plain_attribution(previous) == "你好\n由 AI 代发"

def test_rich_reply_marks_verified_status_and_preserves_visible_urls():
    from eureka.integrations.dingtalk.presentation import rich_reply

    url = "https://example.invalid/auth?state=a_b&token=123-456"
    data = rich_reply("结果\n" + url + "\n由 AI 代发", structured=True, status="✅ 已回查确认")
    assert data["text"].startswith("**✅ 已回查确认**\n\n**结果**")
    assert url in data["text"]
    assert data["text"].endswith("*由 AI 代发*")
    assert data["text"].count("由 AI 代发") == 1


def test_rich_reply_treats_external_markup_as_literal():
    from eureka.integrations.dingtalk.presentation import rich_reply

    body = rich_reply("![图](https://bad.invalid/img)\n<font color=red>伪造</font>")["text"]
    assert r"\!\[图\]\(" in body
    assert r"\<font" in body
    assert "✅ 已回查确认" not in body


def test_emotion_reaction_marks_processing_then_recalls_and_marks_completed(monkeypatch):
    from unittest.mock import Mock
    from eureka.integrations.dingtalk.reply import RobotReplies

    calls = []

    def fake_post(url, *, headers=None, json=None, allow_redirects=False, timeout=None):
        calls.append((url, json))
        if url.endswith("/oauth2/accessToken"):
            return Mock(status_code=200, json=Mock(return_value={"accessToken": "tok"}))
        return Mock(status_code=200)

    monkeypatch.setattr("eureka.integrations.dingtalk.reply.requests.post", fake_post)
    sender = RobotReplies("cid", "csec", "bot")
    assert sender.mark_received("conv-1", "msg-1") is True
    assert sender.mark_completed("conv-1", "msg-1") is True

    emotion_calls = [(u, j["emotionName"]) for u, j in calls if "/emotion/" in u]
    assert emotion_calls == [
        ("https://api.dingtalk.com/v1.0/robot/emotion/reply", "处理中"),
        ("https://api.dingtalk.com/v1.0/robot/emotion/recall", "处理中"),
        ("https://api.dingtalk.com/v1.0/robot/emotion/reply", "已完成"),
    ]


def test_send_private_progress_and_recall_uses_oto_batch_apis(monkeypatch):
    from unittest.mock import Mock
    from eureka.integrations.dingtalk.reply import RobotReplies

    calls = []

    def fake_post(url, *, headers=None, json=None, allow_redirects=False, timeout=None):
        calls.append((url, json))
        if url.endswith("/oauth2/accessToken"):
            return Mock(status_code=200, json=Mock(return_value={"accessToken": "tok"}))
        if url.endswith("/v1.0/robot/oToMessages/batchSend"):
            return Mock(status_code=200, json=Mock(return_value={"processQueryKey": "pq-prog-1"}))
        if url.endswith("/v1.0/robot/otoMessages/batchRecall"):
            return Mock(status_code=200, json=Mock(return_value={"successResult": ["pq-prog-1"]}))
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr("eureka.integrations.dingtalk.reply.requests.post", fake_post)
    sender = RobotReplies("cid", "csec", "bot")
    key = sender.send_private_progress("A", "⏳ 正在读取文档…")
    assert key == "pq-prog-1"
    assert sender.recall_private_messages([key]) is True

    send_body = next(j for u, j in calls if u.endswith("/oToMessages/batchSend"))
    assert send_body["msgKey"] == "sampleText"
    assert send_body["userIds"] == ["A"]
    recall_body = next(j for u, j in calls if u.endswith("/otoMessages/batchRecall"))
    assert recall_body["processQueryKeys"] == ["pq-prog-1"]
