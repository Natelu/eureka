"""Exercise the fixed personal todo detail call with synthetic provider responses."""
from unittest.mock import Mock

import pytest

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.todo import OwnTodoSource


@pytest.mark.parametrize(("changes", "status"), [
    ({}, "ok"),
    ({"id": "different"}, "mismatch"),
    ({"subject": "different"}, "mismatch"),
    ({"creatorId": "other"}, "mismatch"),
    ({"executorIds": ["fixture/user", "other"]}, "mismatch"),
    ({"participantIds": ["other"]}, "mismatch"),
    ({"tenantId": "other"}, "mismatch"),
    ({"done": 0}, "mismatch"),
])
def test_todo_readback_checks_identity_and_observed_fields(monkeypatch, changes, status):
    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture/user", "fixture-access", lambda: True)
    body = {"id": "task/1", "subject": "fixture todo", "creatorId": "fixture/user",
            "executorIds": ["fixture/user"], "participantIds": [], "done": False}
    body.update(changes)
    get = Mock(return_value=Mock(status_code=200, json=lambda: body))
    monkeypatch.setattr("requests.get", get)
    result = source.read_back(actor, "task/1", "fixture todo")
    assert result.status == status
    if status == "ok":
        assert (result.ref, result.subject, result.done) == ("task/1", "fixture todo", False)
    else:
        assert result.ref is None and result.subject is None
    get.assert_called_once_with(
        "https://api.dingtalk.com/v1.0/todo/users/fixture%2Fuser/tasks/task%2F1",
        headers={"x-acs-dingtalk-access-token": "fixture-access"}, timeout=(3, 8), allow_redirects=False,
    )


@pytest.mark.parametrize(("code", "status"), [(403, "denied"), (404, "unavailable"), (429, "unavailable")])
def test_todo_readback_distinguishes_permission_and_unverified_results(monkeypatch, code, status):
    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture-user", "fixture-access", lambda: True)
    get = Mock(return_value=Mock(status_code=code))
    monkeypatch.setattr("requests.get", get)
    assert source.read_back(actor, "task-1", "fixture todo").status == status
    get.assert_called_once()


def test_todo_readback_checks_current_grant_before_and_after_network(monkeypatch):
    actor = Principal("T", "I", "A")
    current = Mock(side_effect=[True, False])
    source = OwnTodoSource(actor, "fixture-user", "fixture-access", current)
    get = Mock(return_value=Mock(status_code=200, json=lambda: {}))
    monkeypatch.setattr("requests.get", get)
    assert source.read_back(Principal("T", "I", "B"), "task-1", "fixture todo").status == "denied"
    get.assert_not_called()
    current.assert_not_called()
    result = source.read_back(actor, "task-1", "fixture todo")
    assert result.status == "denied" and result.ref is None
    get.assert_called_once()
