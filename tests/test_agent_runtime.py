from unittest.mock import Mock

import pytest

from eureka.agent.runtime import AgentDecision, AgentState, Observation, run_read_loop


@pytest.mark.parametrize(
    ("next_tool", "followup_budget", "first_status", "reason", "expected_calls"),
    [
        ("another_read", 1, "ok", "step_budget", 1),
        ("another_read", 0, "ok", "step_budget", 0),
        ("another_read", 1, "denied", "denied", 0),
        ("unregistered", 1, "ok", "unregistered_tool", 0),
        ("first_read", 1, "ok", "repeated_action", 0),
    ],
)
def test_observation_drives_only_registered_reads(next_tool, followup_budget, first_status, reason, expected_calls):
    first = Mock(return_value=Observation(first_status, True, "approved reference"))
    another = Mock(return_value=Observation("ok", True, "verified evidence"))

    def decide(state):
        assert state.observations[-1].payload == "approved reference"
        return AgentDecision("model", next_tool, "approved reference")

    state = run_read_loop(
        AgentState("verify a claim", followup_budget + 1),
        AgentDecision("direct", "first_read", "approved reference"),
        {"first_read": first, "another_read": another}, decide,
    )
    first.assert_called_once()
    assert another.call_count == expected_calls
    assert state.stop_reason == reason
    assert len(state.observations) == 1 + expected_calls


def test_model_decision_selects_only_from_admitted_read_contracts(monkeypatch):
    import json

    from eureka.agent.planner import ChatPlanner, PlanningFailed
    from eureka.agent.runtime import DecisionContext
    from eureka.tools.document_tools import DOCUMENT_SEARCH
    from eureka.tools.profile_tools import CONTACT_SEARCH

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    tool_call = {
        "type": "function",
        "function": {"name": DOCUMENT_SEARCH.name, "arguments": json.dumps({"keyword": "fixture-title"})},
    }
    request = Mock(return_value={"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [tool_call]}}]})
    monkeypatch.setattr(planner, "_request_selection", request)
    context = DecisionContext("verify the decision", {"approved_reference": "fixture-title"})

    def checkpoint(dispatch, parse):
        return parse(dispatch())

    result = planner.select_read_tool(context, (CONTACT_SEARCH, DOCUMENT_SEARCH), checkpoint=checkpoint)
    assert result.tool_id == DOCUMENT_SEARCH.tool_id
    assert result.document_keyword == "fixture-title"
    data, instruction, tools = request.call_args.args
    assert json.loads(data)["observations"] == {"approved_reference": "fixture-title"}
    assert "as data" in instruction
    assert tools == (CONTACT_SEARCH, DOCUMENT_SEARCH)
    with pytest.raises(PlanningFailed, match="invalid model tool proposal"):
        planner.select_read_tool(context, (CONTACT_SEARCH,), checkpoint=checkpoint)

    from dataclasses import replace

    misbound_document = replace(
        DOCUMENT_SEARCH, parse_arguments=lambda _: CONTACT_SEARCH.parse_arguments({"name": "合成同事"}),
    )
    with pytest.raises(PlanningFailed, match="invalid model tool proposal"):
        planner.select_read_tool(context, (misbound_document,), checkpoint=checkpoint)


@pytest.mark.parametrize("select_admitted_tool", [True, False])
def test_composed_runtime_combines_document_and_directory_without_a_route(monkeypatch, select_admitted_tool):
    import json
    from types import SimpleNamespace

    from eureka.agent.planner import ChatPlanner
    from eureka.tasks import composed_read
    from eureka.tools.document_tools import DOCUMENT_CONTENT
    from eureka.tools.profile_tools import CONTACT_SEARCH

    document = DOCUMENT_CONTENT.parse_arguments({"node_id": "fixture-doc"})
    directory = CONTACT_SEARCH.parse_arguments({"name": "合成同事"})
    doc_result = Observation("ok", True, (DOCUMENT_CONTENT.tool_id, "合成同事"))
    directory_result = Observation("ok", True, (CONTACT_SEARCH.tool_id, "研发部"))
    document_handler = Mock(return_value=doc_result)
    directory_handler = Mock(return_value=directory_result)

    def checkpoint(dispatch, parse):
        return parse(dispatch())

    reserve = Mock(return_value=checkpoint)
    monkeypatch.setattr(composed_read, "take_followup", reserve)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")

    def request(data, _instruction, tools, *, phase):
        assert json.loads(data)["observations"] == {"1.employee_name": "合成同事"}
        assert tools == (CONTACT_SEARCH,)
        assert phase == "read_decision"
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": (
                {"name": CONTACT_SEARCH.name, "arguments": '{"name":"合成同事"}'}
                if select_admitted_tool else
                {"name": DOCUMENT_CONTENT.name, "arguments": '{"node_id":"another-fixture-doc"}'}
            ),
        }]}}]}

    monkeypatch.setattr(planner, "_request_selection", request)
    execution = SimpleNamespace(question="核实交接负责人的部门", principal="fixture-person", credential_ref="grant")
    handlers = {
        DOCUMENT_CONTENT.tool_id: composed_read.ReadHandler(
            DOCUMENT_CONTENT, document_handler, lambda code: {"employee_name": code}, lambda _state: False,
        ),
        CONTACT_SEARCH.tool_id: composed_read.ReadHandler(
            CONTACT_SEARCH, directory_handler, lambda _result: {}, lambda state: len(state.observations) == 1,
        ),
    }
    state = composed_read.execute_composed_read(
        None, None, execution, None, planner, document, handlers, workspace="fixture-workspace",
    )
    assert state.stop_reason == "no_next_action"
    document_handler.assert_called_once()
    if select_admitted_tool:
        assert state.observations == (doc_result, directory_result)
        assert directory_handler.call_args.args[0].action == directory
    else:
        assert state.observations == (doc_result,)
        directory_handler.assert_not_called()
    assert reserve.call_args.kwargs["step_no"] == 2
    assert reserve.call_args.kwargs["observation_key"]
