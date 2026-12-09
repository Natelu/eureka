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
