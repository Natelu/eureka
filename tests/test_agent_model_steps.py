import json
from unittest.mock import MagicMock, Mock

import pytest

from eureka.identity.authorization import Principal
from eureka.tasks.agent_model_steps import DelegationChanged, checkpoint_model_selection


@pytest.mark.parametrize("saved_ref", ["old-grant", "current-grant", None])
def test_model_checkpoint_replay_requires_original_grant(monkeypatch, saved_ref):
    principal = Principal("tenant", "installation", "employee")
    monkeypatch.setattr("eureka.tasks.agent_model_steps.profile_subject", lambda *_: principal.actor)
    cipher = Mock()
    saved = {"choices": []}
    if saved_ref is not None:
        saved = {"credential_ref": saved_ref, "response": saved}
    cipher.open_model_step.return_value = json.dumps(saved)
    dispatch = Mock()
    parse = Mock()
    args = (MagicMock(), Mock(), principal, cipher, "current-grant", 1, b"checkpoint", dispatch, parse)
    if saved_ref == "current-grant":
        assert checkpoint_model_selection(*args) is parse.return_value
        parse.assert_called_once_with({"choices": []})
    else:
        with pytest.raises(DelegationChanged):
            checkpoint_model_selection(*args)
        parse.assert_not_called()
    dispatch.assert_not_called()


@pytest.mark.parametrize("model_dispatch", [True, False])
def test_model_dispatch_requires_remaining_lease_time(monkeypatch, model_dispatch):
    from eureka.agent.budget import MIN_TOOL_DISPATCH_SECONDS
    from eureka.agent.planner import MODEL_DISPATCH_RESERVE_SECONDS, PlanningFailed

    principal = Principal("tenant", "installation", "employee")
    monkeypatch.setattr("eureka.tasks.agent_model_steps.profile_subject", lambda *_: principal.actor)
    conn = MagicMock()
    reserve = MODEL_DISPATCH_RESERVE_SECONDS if model_dispatch else MIN_TOOL_DISPATCH_SECONDS
    conn.execute.return_value.fetchone.return_value = (reserve - 1,)
    lease = Mock(key=("tenant", "installation", "task"))
    dispatch = Mock()
    parse = Mock()
    with pytest.raises(PlanningFailed, match="insufficient task lease time"):
        checkpoint_model_selection(conn, lease, principal, Mock(), "grant", 2, None, dispatch, parse,
                                   model_dispatch=model_dispatch)
    assert conn.execute.call_args.args[1] == (*lease.key, lease.token)
    dispatch.assert_not_called()
    parse.assert_not_called()


def test_step_budget_rejects_model_and_tool_dispatch_before_io():
    from eureka.agent.budget import MAX_AGENT_STEPS
    from eureka.agent.planner import PlanningFailed
    from eureka.tasks.agent_model_steps import checkpoint_observation

    conn = Mock()
    principal = Principal("tenant", "installation", "employee")
    args = (conn, Mock(), principal, Mock(), "grant", MAX_AGENT_STEPS + 1)
    dispatch = Mock()
    with pytest.raises(PlanningFailed, match="step budget exceeded"):
        checkpoint_model_selection(*args, None, dispatch, Mock())
    with pytest.raises(PlanningFailed, match="step budget exceeded"):
        checkpoint_observation(*args, dispatch, encode=Mock(), decode=Mock(), failed=Mock())
    conn.transaction.assert_not_called()
    dispatch.assert_not_called()


def test_document_plan_cannot_resume_in_another_workspace(monkeypatch):
    from eureka.agent.planner import PlanningFailed
    from eureka.tools.document_tools import DOCUMENT_SEARCH_TOOL
    from eureka.tools.proposals import ToolProposal

    principal = Principal("tenant", "installation", "employee")
    monkeypatch.setattr("eureka.tasks.agent_model_steps.profile_subject", lambda *_: principal.actor)
    cipher = Mock()
    cipher.open_model_step.return_value = json.dumps({
        "credential_ref": "grant", "document_workspace": "original", "response": {},
    })
    proposal = ToolProposal(DOCUMENT_SEARCH_TOOL, document_keyword="fixture")
    dispatch = Mock()
    args = (MagicMock(), Mock(), principal, cipher, "grant", 1, b"checkpoint", dispatch, Mock(return_value=proposal))
    assert checkpoint_model_selection(*args, document_workspace="original") == proposal
    with pytest.raises(PlanningFailed, match="workspace changed"):
        checkpoint_model_selection(*args, document_workspace="replacement")
    dispatch.assert_not_called()


def test_queued_document_query_is_bound_to_original_workspace():
    from base64 import b64encode
    from uuid import uuid4

    from eureka.identity.vault import CredentialCipher

    cipher = CredentialCipher(b64encode(b"d" * 32).decode())
    principal = Principal("tenant", "installation", "employee")
    task_id = uuid4()
    sealed = cipher.seal_document_query(principal, task_id, "fixture", workspace="original")
    assert cipher.open_document_query(principal, task_id, sealed, workspace="original") == "fixture"
    with pytest.raises(PermissionError):
        cipher.open_document_query(principal, task_id, sealed, workspace="replacement")


def test_unstarted_tool_observation_respects_request_deadline(monkeypatch):
    from eureka.agent.budget import MIN_TOOL_DISPATCH_SECONDS
    from eureka.tasks.agent_model_steps import checkpoint_observation

    principal = Principal("tenant", "installation", "employee")
    monkeypatch.setattr("eureka.tasks.agent_model_steps.profile_subject", lambda *_: principal.actor)
    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [(False, None), (MIN_TOOL_DISPATCH_SECONDS - 1,)]
    lease = Mock(key=("tenant", "installation", "task"))
    call = Mock()
    assert checkpoint_observation(
        conn, lease, principal, Mock(), "grant", 2, call,
        encode=Mock(), decode=Mock(), failed=lambda status: status,
    ) == "unavailable"
    assert conn.execute.call_count == 2
    assert conn.execute.call_args.args[1] == (*lease.key, lease.token)
    call.assert_not_called()


@pytest.mark.parametrize(("saved_mode", "requested_mode"), [(True, False), (False, True), (None, True)])
def test_followup_checkpoint_cannot_cross_execution_modes(monkeypatch, saved_mode, requested_mode):
    from eureka.agent.planner import PlanningFailed

    principal = Principal("tenant", "installation", "employee")
    monkeypatch.setattr("eureka.tasks.agent_model_steps.profile_subject", lambda *_: principal.actor)
    cipher = Mock()
    envelope = {"credential_ref": "grant", "response": {}}
    if saved_mode is not None:
        envelope["model_dispatch"] = saved_mode
    cipher.open_model_step.return_value = json.dumps(envelope)
    dispatch, parse = Mock(), Mock()
    with pytest.raises(PlanningFailed, match="continuation mode changed"):
        checkpoint_model_selection(
            MagicMock(), Mock(), principal, cipher, "grant", 2, b"checkpoint", dispatch, parse,
            model_dispatch=requested_mode,
        )
    dispatch.assert_not_called()
    parse.assert_not_called()


def test_followup_grant_expiry_reports_revocation_without_reserving_step(monkeypatch):
    from eureka.tasks.agent_model_steps import take_followup

    principal = Principal("tenant", "installation", "employee")
    monkeypatch.setattr("eureka.tasks.agent_model_steps.profile_subject", lambda *_: principal.actor)
    conn = MagicMock()
    lease = Mock(key=("tenant", "installation", "task"))
    cipher = Mock()
    cipher.credential_is_current.return_value = False
    with pytest.raises(DelegationChanged):
        take_followup(conn, lease, principal, cipher, "expired")
    conn.execute.assert_not_called()


def test_fixed_checkpoint_replays_new_and_legacy_actions(monkeypatch):
    from functools import partial

    from eureka.agent.planner import PlanningFailed
    from eureka.tasks.agent_runtime import checkpoint_fixed_tool
    from eureka.tools.todo_tools import TODO_LIST

    principal = Principal("tenant", "installation", "employee")
    monkeypatch.setattr("eureka.tasks.agent_model_steps.profile_subject", lambda *_: principal.actor)
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = (60,)
    monkeypatch.setattr("eureka.tasks.agent_model_steps.park_at_checkpoint", lambda *_: False)
    cipher = Mock()
    checkpoint = partial(checkpoint_model_selection, conn, Mock(key=("tenant", "installation", "task")),
                         principal, cipher, "grant", 2, model_dispatch=False)
    arguments = {"status": "undone"}
    expected = TODO_LIST.parse_arguments(arguments)
    assert checkpoint_fixed_tool(partial(checkpoint, None), TODO_LIST, arguments) == expected
    saved = cipher.seal_model_step.call_args.args[-1]
    assert json.loads(saved)["fixed_action"] == {"tool_id": TODO_LIST.tool_id, "arguments": arguments}
    assert "response" not in json.loads(saved)

    legacy = {"credential_ref": "grant", "model_dispatch": False, "response": {
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": TODO_LIST.name, "arguments": json.dumps(arguments)},
        }]}}],
    }}
    for encoded in (saved, json.dumps(legacy)):
        cipher.open_model_step.return_value = encoded
        replay = partial(checkpoint, b"saved")
        assert checkpoint_fixed_tool(replay, TODO_LIST, arguments) == expected
        with pytest.raises(PlanningFailed, match="fixed workflow tool or scope changed"):
            checkpoint_fixed_tool(replay, TODO_LIST, {"status": "done"})
    cipher.seal_model_step.assert_called_once()


def test_third_model_step_requires_explicit_budget_and_prior_result(monkeypatch):
    from eureka.agent.budget import MAX_COMPOSED_READ_STEPS
    from eureka.agent.planner import PlanningFailed
    from eureka.tasks.agent_model_steps import take_followup

    principal = Principal("tenant", "installation", "employee")
    monkeypatch.setattr("eureka.tasks.agent_model_steps.profile_subject", lambda *_: principal.actor)
    lease = Mock(key=("tenant", "installation", "task"))
    conn = MagicMock()
    with pytest.raises(PlanningFailed, match="step budget exceeded"):
        take_followup(conn, lease, principal, Mock(), "grant", step_no=3)
    conn.transaction.assert_not_called()

    conn.execute.return_value.fetchone.side_effect = [None, None]
    assert take_followup(conn, lease, principal, Mock(), "grant", step_no=3,
                         step_limit=MAX_COMPOSED_READ_STEPS) is None
    assert conn.execute.call_args.args[1] == (3, *lease.key, *lease.key, 2)

    conn.execute.return_value.fetchone.side_effect = [None, (3,)]
    checkpoint = take_followup(conn, lease, principal, Mock(), "grant", step_no=3,
                               step_limit=MAX_COMPOSED_READ_STEPS)
    assert checkpoint.args[-2:] == (3, None)
    assert checkpoint.keywords["step_limit"] == MAX_COMPOSED_READ_STEPS
