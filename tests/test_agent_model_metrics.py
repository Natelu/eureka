import logging
from unittest.mock import Mock

import pytest
import requests

from eureka.agent.planner import ChatPlanner, PlanningFailed


def test_model_usage_logs_counts_without_request_or_provider_fields(monkeypatch, caplog):
    response = Mock(status_code=200)
    response.json.return_value = {
        "choices": [{"finish_reason": "stop", "message": {}}],
        "usage": {"prompt_tokens": 128, "completion_tokens": "private-provider-field"},
    }
    monkeypatch.setattr("requests.post", Mock(return_value=response))
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        assert planner.plan_tool("private-question") is None
    assert "phase=initial outcome=response" in caplog.text
    assert "prompt_tokens=128 completion_tokens=None" in caplog.text
    for private in ("private-question", "private-provider-field", "fixture-key", "model.invalid"):
        assert private not in caplog.text


@pytest.mark.parametrize(("status", "error", "outcome"), [
    (429, None, "rate_limited"),
    (403, None, "access_denied"),
    (503, None, "provider_error"),
    (302, None, "unexpected_status"),
    (200, None, "invalid_json"),
    (None, requests.Timeout, "timeout"),
    (None, requests.ConnectionError, "transport_error"),
])
def test_model_failure_is_classified_without_retry_or_provider_payload(monkeypatch, caplog, status, error, outcome):
    response = Mock(status_code=status, json=Mock(side_effect=ValueError("private-provider-field")))
    post = Mock(return_value=response)
    if error is not None:
        post.side_effect = error("private-provider-field")
    monkeypatch.setattr("requests.post", post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        with pytest.raises(PlanningFailed, match="model tool selection unavailable"):
            planner.plan_tool("private-question")
    post.assert_called_once()
    assert f"phase=initial outcome={outcome}" in caplog.text
    assert "private-provider-field" not in caplog.text
    if status != 200:
        response.json.assert_not_called()


def test_model_rejects_declared_oversize_body_before_decoding(monkeypatch, caplog):
    from eureka.agent.planner import MAX_MODEL_RESPONSE_BYTES

    response = Mock(status_code=200, headers={"Content-Length": str(MAX_MODEL_RESPONSE_BYTES + 1)})

    def post(*_args, hooks, **_kwargs):
        return hooks["response"](response)

    monkeypatch.setattr("requests.post", post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        with pytest.raises(PlanningFailed):
            planner.plan_tool("fixture question")
    response.close.assert_called_once()
    response.json.assert_not_called()
    assert "outcome=response_too_large" in caplog.text
