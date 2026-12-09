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


def test_model_dispatch_requires_remaining_lease_time(monkeypatch):
    from eureka.agent.planner import MODEL_DISPATCH_RESERVE_SECONDS, PlanningFailed

    principal = Principal("tenant", "installation", "employee")
    monkeypatch.setattr("eureka.tasks.agent_model_steps.profile_subject", lambda *_: principal.actor)
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = (False,)
    lease = Mock(key=("tenant", "installation", "task"))
    dispatch = Mock()
    parse = Mock()
    with pytest.raises(PlanningFailed, match="insufficient task lease time"):
        checkpoint_model_selection(conn, lease, principal, Mock(), "grant", 2, None, dispatch, parse)
    assert conn.execute.call_args.args[1] == (MODEL_DISPATCH_RESERVE_SECONDS, *lease.key, lease.token)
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
