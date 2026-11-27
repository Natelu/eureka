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
