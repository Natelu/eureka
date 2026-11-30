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
    with patch("requests.post", side_effect=[
        response(200, {"accessToken": "synthetic"}), response(200, {"processQueryKey": "receipt"})
    ]) as post:
        assert RobotReplies("app", "synthetic", "bot").send_help(kind, "test") == ("ACCEPTED", "receipt")
    assert post.call_args.kwargs["json"][field] == value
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
    content = json.loads(post.call_args.kwargs["json"]["msgParam"])["content"]
    assert all(command in content for command in ("/help", "/authorize", "/whoami", "/revoke"))
    assert "/ask" not in content
    assert content.endswith("\n\n由 AI 代发")
    assert content.count("由 AI 代发") == 1
