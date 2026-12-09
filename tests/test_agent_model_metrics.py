import logging
from unittest.mock import Mock

from eureka.agent.planner import ChatPlanner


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
