import logging
from unittest.mock import Mock

import pytest
import requests

from eureka.agent.planner import ChatPlanner, MAX_MODEL_RESPONSE_BYTES, PlanningFailed
from model_http import streamed


def test_model_usage_logs_counts_without_request_or_provider_fields(monkeypatch, caplog):
    response = Mock(status_code=200)
    response.json.return_value = {
        "choices": [{"finish_reason": "stop", "message": {}}],
        "usage": {"prompt_tokens": 128, "completion_tokens": "private-provider-field"},
    }
    monkeypatch.setattr("requests.post", Mock(return_value=streamed(response)))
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
    response = Mock(status_code=status, headers={}, iter_content=Mock(return_value=iter([b"private-provider-field"])))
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
        response.iter_content.assert_not_called()


def test_model_rejects_declared_oversize_body_before_decoding(monkeypatch, caplog):
    response = Mock(status_code=200, headers={"Content-Length": str(MAX_MODEL_RESPONSE_BYTES + 1)})

    monkeypatch.setattr("requests.post", Mock(return_value=response))
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        with pytest.raises(PlanningFailed):
            planner.plan_tool("fixture question")
    response.close.assert_called_once()
    response.iter_content.assert_not_called()
    assert "outcome=response_too_large" in caplog.text


def test_model_stops_at_decoded_stream_limit_and_closes_response(monkeypatch, caplog):
    def chunks():
        yield b"x" * MAX_MODEL_RESPONSE_BYTES
        yield b"x"
        pytest.fail("oversize response must stop without consuming the rest")

    response = Mock(status_code=200, headers={}, iter_content=Mock(return_value=chunks()))
    post = Mock(return_value=response)
    monkeypatch.setattr("requests.post", post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        with pytest.raises(PlanningFailed):
            planner.plan_tool("fixture question")
    assert post.call_args.kwargs["stream"] is True
    response.close.assert_called_once()
    assert "outcome=response_too_large" in caplog.text


def test_model_stops_reading_after_elapsed_budget(monkeypatch, caplog):
    from eureka.agent.planner import MODEL_RESPONSE_BUDGET_SECONDS

    clock = Mock(return_value=0)
    monkeypatch.setattr("eureka.agent.planner.monotonic", clock)

    def chunks():
        yield b"{"
        clock.return_value = MODEL_RESPONSE_BUDGET_SECONDS
        yield b"}"
        pytest.fail("response past the deadline must not consume another chunk")

    response = Mock(status_code=200, headers={}, iter_content=Mock(return_value=chunks()))
    monkeypatch.setattr("requests.post", Mock(return_value=response))
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        with pytest.raises(PlanningFailed):
            planner.plan_tool("fixture question")
    response.close.assert_called_once()
    assert "outcome=response_deadline_exceeded" in caplog.text


def test_model_request_budget_includes_tool_definitions(monkeypatch, caplog):
    from eureka.agent.budget import MAX_MODEL_REQUEST_BYTES

    tool = Mock()
    tool.function_schema.return_value = {"description": "x" * MAX_MODEL_REQUEST_BYTES}
    post = Mock()
    monkeypatch.setattr("requests.post", post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        from eureka.agent.planner import ModelCallFailed
        with pytest.raises(ModelCallFailed, match="input size budget") as exc:
            planner._request_selection("fixture question", "fixture prompt", [tool])
    assert exc.value.outcome == "request_too_large"
    assert "outcome=request_too_large" in caplog.text
    post.assert_not_called()


def test_fully_admitted_tools_fit_model_request_budget(monkeypatch):
    response = streamed(Mock(status_code=200, json=lambda: {
        "choices": [{"finish_reason": "stop", "message": {}}],
    }))
    post = Mock(return_value=response)
    monkeypatch.setattr("requests.post", post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    assert planner.plan_tool(
        "测试" * 341, calendar_enabled=True, calendar_write_enabled=True,
        todo_read_enabled=True, todo_write_enabled=True, contact_search_enabled=True,
        meeting_invite_enabled=True, group_search_enabled=True, group_messages_enabled=True,
        form_card_enabled=True, doc_search_enabled=True,
    ) is None
    assert len(post.call_args.kwargs["json"]["tools"]) >= 10


@pytest.mark.parametrize("with_social", [False, True])
def test_runtime_document_focus_reserves_history_with_all_capabilities(monkeypatch, with_social):
    import json
    from datetime import datetime, timezone
    from uuid import uuid4
    from eureka.agent.budget import MAX_MODEL_REQUEST_BYTES
    from eureka.agent.conversation import ConversationContext
    from eureka.agent.session import SessionView, ReadTurn, DocumentQuery
    from eureka.agent.turn import assemble_turn
    from eureka.identity.authorization import Principal
    from eureka.tasks.model_tool_executors import ToolCapabilities
    from eureka.tasks.request_context import RequestContext

    caps = ToolCapabilities(*([True] * 13))
    turns = [(uuid4(), ReadTurn("documents", document_query=DocumentQuery(
        "周报", coverage="partial", state_version=2)))]
    if with_social:
        turns.insert(0, (uuid4(), ReadTurn("chat", summary="不客气", dialogue_relation="social")))
    conversation = ConversationContext(SessionView(tuple(turns), query_focus_index=int(with_social)))
    ctx = RequestContext(Principal("T", "I", "A"), "fixture", "private",
                         "谢谢，辛苦了" if not with_social else "在AICC团队知识库里查找",
                         received_at=datetime(2026, 12, 23, tzinfo=timezone.utc), sender_display_name="测试用户")
    def model(*args, **kwargs):
        payload = kwargs["json"]
        assert len(json.dumps(payload, ensure_ascii=True)) <= MAX_MODEL_REQUEST_BYTES
        assert "周报" in payload["messages"][0]["content"]
        assert "document_query" in payload["messages"][0]["content"]
        tools = {t["function"]["name"]: t["function"] for t in payload["tools"]}
        assert "query_relation" in tools["search_my_docs"]["parameters"]["properties"]
        assert "manage_my_calendar_events" not in tools
        assert "manage_my_calendar_events" in tools["tool_search"]["parameters"]["properties"]["name"]["enum"]
        if with_social:
            msg = {"tool_calls": [{"type": "function", "function": {
                "name": "search_my_docs", "arguments": json.dumps({
                    "folder": "AICC团队知识库", "query_relation": "scope_refinement", "remaining": []})}}]}
            reason = "tool_calls"
        else:
            msg = {"content": json.dumps({"reply": "不客气", "kind": "conversation", "relation": "social"})}
            reason = "stop"
        return streamed(Mock(status_code=200, json=lambda: {"choices": [{"finish_reason": reason, "message": msg}]}))
    monkeypatch.setattr(requests, "post", model)
    result = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture", "key", runtime_turns=True).decide(
        ctx, caps=caps, session=conversation)
    if with_social:
        assert result.proposal.doc_query == "周报"
        assert result.proposal.doc_folder == "AICC团队知识库"
    else:
        assert result.kind == "REPLY" and result.dialogue_relation == "social"
    # Handler replay rebuilds the same catalog and explicitly discovered write
    # proposals remain admitted; no independent authorization is granted.
    first = assemble_turn(caps, {}, initial=True, conversation=conversation)
    search = next(t for t in first.tools if t.name == "tool_search")
    proposal = search.parse_arguments({"name": "manage_my_calendar_events"})
    second = assemble_turn(caps, {"discovered_tools": [proposal.discovered_tool]},
                           initial=True, conversation=conversation)
    assert "manage_my_calendar_events" in {t.name for t in second.tools}


@pytest.mark.parametrize("over_budget", [False, True])
def test_model_output_usage_must_fit_requested_limit(monkeypatch, caplog, over_budget):
    from eureka.agent.budget import MAX_MODEL_COMPLETION_TOKENS

    response = streamed(Mock(status_code=200, json=lambda: {
        "choices": [{"finish_reason": "stop", "message": {}}],
        "usage": {"completion_tokens": MAX_MODEL_COMPLETION_TOKENS + int(over_budget)},
    }))
    post = Mock(return_value=response)
    monkeypatch.setattr("requests.post", post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        if over_budget:
            with pytest.raises(PlanningFailed, match="exceeded the completion budget"):
                planner.plan_tool("fixture question")
        else:
            assert planner.plan_tool("fixture question") is None
    outcome = "completion_budget_exceeded" if over_budget else "response"
    assert f"outcome={outcome}" in caplog.text
    post.assert_called_once()
    response.close.assert_called_once()


def test_deep_model_json_fails_without_crashing_worker(monkeypatch):
    response = Mock(status_code=200, headers={}, iter_content=Mock(return_value=iter([b"[]"])))
    monkeypatch.setattr("requests.post", Mock(return_value=response))
    monkeypatch.setattr("eureka.agent.planner.json.loads", Mock(side_effect=RecursionError))
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    with pytest.raises(PlanningFailed, match="model tool selection unavailable"):
        planner.plan_tool("fixture question")
    response.close.assert_called_once()


@pytest.mark.parametrize("arguments", ['{"status":"done","status":"undone"}', '{"status":NaN}', {"status": "undone"}])
def test_model_rejects_ambiguous_tool_arguments(arguments):
    from eureka.agent.planner import parse_tool_proposal
    from eureka.tools.todo_tools import TODO_LIST

    body = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function", "function": {"name": TODO_LIST.name, "arguments": arguments},
    }]}}]}
    with pytest.raises(PlanningFailed, match="invalid model tool proposal"):
        parse_tool_proposal(body, {TODO_LIST.name: TODO_LIST})


def test_model_parser_accepts_only_registered_aliases():
    from eureka.agent.planner import parse_tool_proposal
    from eureka.tools.calendar_tools import CALENDAR_FUNCTION
    from eureka.tools.gateway_calendar import CALENDAR_TODAY_TOOL
    from eureka.tools.todo_tools import TODO_LIST

    function = {"name": CALENDAR_FUNCTION, "arguments": "{}"}
    body = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function", "function": function,
    }]}}]}
    assert parse_tool_proposal(body, {CALENDAR_FUNCTION: CALENDAR_TODAY_TOOL}).tool_id == CALENDAR_TODAY_TOOL
    for bogus in (TODO_LIST, TODO_LIST.tool_id, "unregistered.tool"):
        with pytest.raises(PlanningFailed):
            parse_tool_proposal(body, {CALENDAR_FUNCTION: bogus})


def test_context_usage_peak_includes_rejected_request_and_not_cumulative_tokens(monkeypatch):
    from eureka.agent.context_usage import capture_context_usage
    from eureka.agent.budget import MAX_MODEL_REQUEST_BYTES

    response = Mock(status_code=200, json=lambda: {
        "choices": [{"finish_reason": "stop", "message": {}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 50},
    })
    monkeypatch.setattr("requests.post", Mock(side_effect=[streamed(response), streamed(response)]))
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture", "key",
                          context_window_tokens=10000)
    with capture_context_usage() as usage:
        planner._request_selection("hello", "prompt", [])
        planner._request_selection("x" * 1000, "prompt", [])
        tool = Mock()
        tool.function_schema.return_value = {"name": "x" * MAX_MODEL_REQUEST_BYTES}
        with pytest.raises(PlanningFailed):
            planner._request_selection("hello", "prompt", [tool])
        snapshot = usage.snapshot()
        assert snapshot["peak_input_tokens"] == 1000
        assert snapshot["peak_window_tokens"] == 1050
        assert snapshot["window_limit_tokens"] == 10000
        assert snapshot["peak_request_bytes"] > MAX_MODEL_REQUEST_BYTES
    with capture_context_usage() as independent:
        assert independent.snapshot() is None


def test_context_window_ratio_is_omitted_when_model_configuration_changes():
    from eureka.agent.context_usage import capture_context_usage, record_response, context_usage_label
    with capture_context_usage() as usage:
        record_response({"usage": {"prompt_tokens": 1200, "completion_tokens": 50}}, 16000)
        record_response({"usage": {"prompt_tokens": 1300, "completion_tokens": 100}}, None)
        snapshot = usage.snapshot()
        assert snapshot["window_limit_tokens"] == 0
        assert context_usage_label(snapshot) == "输入峰值 1,300 tokens"
