from unittest.mock import Mock, patch

import pytest
import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.oauth import AuthorizationRejected, AuthorizationUnavailable, redeem_code

ACTOR = Principal("tenant", "install", "employee")
GRANT = {"corpId": "tenant", "expireIn": 7200, "accessToken": "synthetic-delegated"}


def ok(data):
    return Mock(status_code=200, json=Mock(return_value=data))


def redeem(mapping):
    with patch("requests.post", side_effect=[
        ok(GRANT), ok({"accessToken": "synthetic-app"}), ok(mapping),
    ]) as post, patch("requests.get", return_value=ok({"unionId": "synthetic-union"})) as get:
        grant = redeem_code(ACTOR, "app", "fixture", "code")
        assert get.call_args.kwargs["headers"]["x-acs-dingtalk-access-token"] == "synthetic-delegated"
        assert post.call_args.kwargs["params"] == {"access_token": "synthetic-app"}
        assert all(c.kwargs["allow_redirects"] is False for c in post.call_args_list)
        return grant


def test_subject_verified_with_distinct_token_purposes():
    grant = redeem({"errcode": 0, "result": {"userid": "employee", "contact_type": 0}})
    assert grant.principal == ACTOR
    assert grant.access_token == "synthetic-delegated"
    assert grant.refresh_token is None
    assert grant.access_token not in repr(grant)


def test_redeem_and_refresh_user_token_preserve_and_rotate_refresh_token():
    from eureka.integrations.dingtalk.oauth import refresh_user_token

    with patch("requests.post", side_effect=[
        ok(GRANT | {"refreshToken": "synthetic-refresh-1"}),
        ok({"accessToken": "synthetic-app"}),
        ok({"errcode": 0, "result": {"userid": "employee", "contact_type": 0}}),
    ]), patch("requests.get", return_value=ok({"unionId": "synthetic-union"})):
        grant = redeem_code(ACTOR, "app", "fixture", "code")
    assert grant.refresh_token == "synthetic-refresh-1"
    assert "synthetic-refresh-1" not in repr(grant)

    with patch("requests.post", side_effect=[
        ok({"corpId": "tenant", "expireIn": 7200, "accessToken": "rotated-access", "refreshToken": "rotated-refresh"}),
        ok({"accessToken": "synthetic-app"}),
        ok({"errcode": 0, "result": {"userid": "employee", "contact_type": 0}}),
    ]) as post, patch("requests.get", return_value=ok({"unionId": "synthetic-union"})):
        refreshed = refresh_user_token(ACTOR, "app", "fixture", "synthetic-refresh-1")
    assert post.call_args_list[0].kwargs["json"] == {
        "clientId": "app", "clientSecret": "fixture",
        "refreshToken": "synthetic-refresh-1", "grantType": "refresh_token",
    }
    assert refreshed.access_token == "rotated-access"
    assert refreshed.refresh_token == "rotated-refresh"
    assert "rotated-refresh" not in repr(refreshed)

    # Wrong org on refresh is rejected before profile lookup
    with patch("requests.get") as get, patch("requests.post", return_value=ok(
        {"corpId": "other", "expireIn": 7200, "accessToken": "bad", "refreshToken": "bad-r"},
    )):
        with pytest.raises(AuthorizationRejected):
            refresh_user_token(ACTOR, "app", "fixture", "synthetic-refresh-1")
    get.assert_not_called()

    # Transient 503 on refresh raises AuthorizationUnavailable
    with patch("requests.post", return_value=Mock(status_code=503, json=lambda: {})):
        with pytest.raises(AuthorizationUnavailable):
            refresh_user_token(ACTOR, "app", "fixture", "synthetic-refresh-1")


@pytest.mark.parametrize("metadata", [
    {"userid": "someone-else", "contact_type": 0},
    {"userid": "employee", "contact_type": 1},
    {"userid": "employee"},
])
def test_reject_unverified_actor(metadata):
    with pytest.raises(AuthorizationRejected):
        redeem({"errcode": 0, "result": metadata})


@pytest.mark.parametrize("changes", [{"corpId": "other"}, {"corpId": None}, {"expireIn": True}])
def test_reject_unverified_grant_before_profile(changes):
    with patch("requests.get") as get, patch("requests.post", return_value=ok(GRANT | changes)):
        with pytest.raises(AuthorizationRejected):
            redeem_code(ACTOR, "app", "fixture", "code")
    get.assert_not_called()


def test_sanitizes_transport_failure():
    with patch("requests.post", side_effect=requests.Timeout("private URL and token")):
        with pytest.raises(AuthorizationUnavailable) as error:
            redeem_code(ACTOR, "app", "fixture", "code")
    assert "private" not in str(error.value)
    assert error.value.__context__ is None


@pytest.mark.parametrize("status,expected", [(403, AuthorizationRejected), (429, AuthorizationUnavailable),
                                              (502, AuthorizationUnavailable), (200, AuthorizationUnavailable)])
def test_exchange_distinguishes_provider_failure_and_denial(status, expected):
    with patch("requests.post", return_value=Mock(status_code=status, json=lambda: [])):
        with pytest.raises(expected):
            redeem_code(ACTOR, "app", "fixture", "code")


@pytest.mark.parametrize("read_actor,write_actor,todo_actor,expected_scope", [
    (None, None, None, "openid corpid Contact.User.Read"),
    ("employee", None, None, "openid corpid Contact.User.Read Calendar.Calendar.Read Calendar.Event.Read"),
    ("other", "other", "other", "openid corpid Contact.User.Read"),
    (None, "employee", None, "openid corpid Contact.User.Read Calendar.Calendar.Read Calendar.Event.Read Calendar.Event.Write"),
    ("employee", "employee", None, "openid corpid Contact.User.Read Calendar.Calendar.Read Calendar.Event.Read Calendar.Event.Write"),
    ("employee", "employee", "employee", "openid corpid Contact.User.Read Calendar.Calendar.Read Calendar.Event.Read Calendar.Event.Write Todo.PersonalTodo.Write"),
    (None, None, "employee", "openid corpid Contact.User.Read Todo.PersonalTodo.Write"),
])
def test_invitation_scopes_bind_calendar_write_to_pilot_actor(read_actor, write_actor, todo_actor, expected_scope):
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlsplit
    from uuid import uuid4

    from eureka.integrations.dingtalk.oauth import send_invitation

    cipher = Mock()
    cipher.read_pending_state.return_value = "synthetic-state"
    settings = SimpleNamespace(cipher=cipher, client_id="app", redirect_uri="https://test.invalid/callbacks/dingtalk/oauth")
    sender = Mock()
    sender.send_authorization.return_value = ("ACCEPTED", "receipt")

    send_invitation(
        object(), ACTOR, uuid4(), settings=settings, sender=sender, profile_enabled=True,
        calendar_read_actor=read_actor, calendar_write_actor=write_actor, todo_write_actor=todo_actor,
    )
    recipient, url = sender.send_authorization.call_args.args
    assert recipient == "employee"
    assert parse_qs(urlsplit(url).query)["scope"] == [expected_scope]


def test_oauth_settings_allow_explicit_prefixed_callback_path():
    from base64 import b64encode

    from eureka.apps.oauth_callback import OAuthSettings, oauth_router
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import StreamBinding

    binding = StreamBinding("T", "I", "bot")
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    settings = OAuthSettings(
        binding, "https://test.invalid/alpha/callbacks/dingtalk/oauth",
        "app", "fixture", "postgresql://example.invalid/db", cipher,
        callback_path="/alpha/callbacks/dingtalk/oauth",
    )
    routes = {route.path for route in oauth_router(settings).routes}
    assert routes == {"/alpha/callbacks/dingtalk/oauth"}

    with pytest.raises(ValueError):
        OAuthSettings(binding, "https://test.invalid/alpha/callbacks/dingtalk/oauth",
                      "app", "fixture", "postgresql://example.invalid/db", cipher)
    for bad_path in ("/alpha/beta/callbacks/dingtalk/oauth", "/../callbacks/dingtalk/oauth", "/ALPHA/callbacks/dingtalk/oauth", "/other"):
        with pytest.raises(ValueError):
            OAuthSettings(binding, f"https://test.invalid{bad_path}",
                          "app", "fixture", "postgresql://example.invalid/db", cipher, callback_path=bad_path)
