"""Unit tests for reusable interactive confirmation cards and DingTalk callbacks."""
from base64 import b64encode
import json
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import requests

from eureka.apps.card_callback import (
    CardCallbackSettings, card_callback_router, derive_card_callback_url,
)
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.tasks.confirmation_card import (
    ACTION_CANCEL, ACTION_CONFIRM, STATUS_CANCELLED, STATUS_CONFIRMED,
    CardClickOutcome, ConfirmationCardSpec, ConfirmationMessage,
    build_pending_card, build_resolved_card, parse_dingtalk_card_callback,
)


def _sample_spec():
    return ConfirmationCardSpec(
        task_command="calendar_write",
        tool="calendar.create",
        provider="dingtalk-open-api",
        title="请确认创建日程",
        subject="评审会",
        details=("日历：本人主日历", "开始：2026-12-04T10:00:00+08:00"),
        notice="不会邀请其他人。请在 5 分钟内确认。",
        confirm_command="/confirm-calendar",
    )


def test_confirmation_message_roundtrip_and_fallback_text():
    op_id = uuid4()
    nonce = "A" * 43
    msg = ConfirmationMessage(spec=_sample_spec(), operation_id=op_id, nonce=nonce)
    raw = msg.to_json()
    restored = ConfirmationMessage.from_json(raw)
    assert restored == msg
    fallback = restored.to_fallback_text()
    assert "请确认创建日程「评审会」" in fallback
    assert "日历：本人主日历" in fallback
    assert f"/confirm-calendar {op_id} {nonce}" in fallback
    assert ConfirmationMessage.from_json("legacy plain text confirmation") is None


def test_build_pending_and_resolved_standard_cards():
    spec = _sample_spec()
    pending = build_pending_card(spec)
    assert pending["config"]["enableForward"] is False
    assert pending["header"]["title"]["text"] == "请确认创建日程"
    assert "**评审会**" in pending["contents"][0]["text"]
    assert "由 AI 代发" not in pending["contents"][0]["text"]
    assert pending["contents"][-1]["id"] == "eureka_ai_attribution"
    assert "由 AI 代发" in pending["contents"][-1]["text"]
    action_block = pending["contents"][2]
    assert action_block["type"] == "action"
    buttons = action_block["actions"]
    assert [b["id"] for b in buttons] == [ACTION_CONFIRM, ACTION_CANCEL]
    assert all(b["actionType"] == "request" for b in buttons)

    resolved = build_resolved_card(spec, status_label=STATUS_CONFIRMED, header_title="已确认，正在执行")
    assert resolved["header"]["title"]["text"] == "已确认，正在执行"
    assert resolved["config"]["enableForward"] is False
    assert len(resolved["contents"]) == 2
    assert resolved["contents"][-1]["id"] == "eureka_ai_attribution"
    assert STATUS_CONFIRMED in resolved["contents"][0]["text"]
    assert all(item["type"] != "action" for item in resolved["contents"])


def test_parse_dingtalk_card_callback_variants_and_rejections():
    op_id = uuid4()
    parsed = parse_dingtalk_card_callback({
        "corpId": "corp-1",
        "outTrackId": str(op_id),
        "userId": "staff-a",
        "type": "actionCallback",
        "content": json.dumps({"cardPrivateData": {"actionIds": [ACTION_CONFIRM]}}),
    })
    assert parsed.corp_id == "corp-1"
    assert parsed.operation_id == op_id
    assert parsed.user_id == "staff-a"
    assert parsed.action == "confirm"

    parsed_cancel = parse_dingtalk_card_callback({
        "cardBizId": str(op_id),
        "userId": "staff-a",
        "content": {"cardPrivateData": {"params": {"action": "cancel"}}},
    })
    assert parsed_cancel.corp_id is None
    assert parsed_cancel.operation_id == op_id
    assert parsed_cancel.action == "cancel"

    for bad in (
        {"outTrackId": str(op_id), "cardBizId": str(uuid4()), "userId": "a", "content": {"actionIds": [ACTION_CONFIRM]}},
        {"outTrackId": "not-a-uuid", "userId": "a", "content": {"actionIds": [ACTION_CONFIRM]}},
        {"outTrackId": str(op_id), "userId": "", "content": {"actionIds": [ACTION_CONFIRM]}},
        {"outTrackId": str(op_id), "userId": "a", "content": {"actionIds": [ACTION_CONFIRM, ACTION_CANCEL]}},
        {"outTrackId": str(op_id), "userId": "a", "content": {"actionIds": ["unknown"]}},
    ):
        with pytest.raises(ValueError):
            parse_dingtalk_card_callback(bad)


def test_card_callback_settings_derivation_and_validation():
    assert derive_card_callback_url("https://example.test/callbacks/dingtalk/oauth") == (
        "https://example.test/callbacks/dingtalk/card"
    )
    assert derive_card_callback_url("https://example.test/alpha/callbacks/dingtalk/oauth") == (
        "https://example.test/alpha/callbacks/dingtalk/card"
    )
    with pytest.raises(ValueError):
        derive_card_callback_url("https://example.test/other/path")

    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    binding = StreamBinding("T", "I", "bot")
    with pytest.raises(ValueError):
        CardCallbackSettings(
            binding=binding,
            callback_url="http://example.test/callbacks/dingtalk/card",
            callback_path="/callbacks/dingtalk/card",
            client_id="cid", client_secret="sec", dsn="postgresql://u@h/d", cipher=cipher,
        )


def test_robot_replies_send_and_update_confirmation_card():
    sender = RobotReplies("cid", "csec", "robot-1")
    token_resp = Mock(status_code=200)
    token_resp.json.return_value = {"accessToken": "app-token"}
    send_resp = Mock(status_code=200)
    send_resp.json.return_value = {"processQueryKey": "card-pqk-1"}
    with patch("eureka.integrations.dingtalk.reply.requests.post", side_effect=[token_resp, send_resp]) as post:
        status, receipt = sender.send_confirmation_card(
            "staff-a",
            card_biz_id="op-1",
            card_data=build_pending_card(_sample_spec()),
            callback_url="https://example.test/callbacks/dingtalk/card?token=tok",
        )
    assert (status, receipt) == ("ACCEPTED", "card-pqk-1")
    call_url = post.call_args_list[1].args[0]
    call_body = post.call_args_list[1].kwargs["json"]
    assert call_url.endswith("/v1.0/im/v1.0/robot/interactiveCards/send")
    assert call_body["cardTemplateId"] == "StandardCard"
    assert call_body["cardBizId"] == "op-1"
    assert json.loads(call_body["singleChatReceiver"]) == {"userId": "staff-a"}
    assert call_body["callbackUrl"] == "https://example.test/callbacks/dingtalk/card?token=tok"

    forbidden = Mock(status_code=403)
    with patch("eureka.integrations.dingtalk.reply.requests.post", side_effect=[token_resp, forbidden]):
        assert sender.send_confirmation_card(
            "staff-a", card_biz_id="op-1", card_data={}, callback_url="https://example.test/c",
        ) == ("FAILED", None)

    put_resp = Mock(status_code=200)
    with (patch("eureka.integrations.dingtalk.reply.requests.post", return_value=token_resp),
          patch("eureka.integrations.dingtalk.reply.requests.put", return_value=put_resp) as put):
        assert sender.update_confirmation_card(
            card_biz_id="op-1",
            card_data=build_resolved_card(_sample_spec(), status_label=STATUS_CANCELLED),
        ) == "ACCEPTED"
    assert put.call_args.args[0].endswith("/v1.0/im/robots/interactiveCards")


@pytest.mark.parametrize("response,status", [(Mock(status_code=403), "FAILED"), (requests.Timeout, "UNKNOWN")])
def test_card_update_distinguishes_rejection_from_unknown_result(response, status):
    sender = RobotReplies("cid", "csec", "robot-1")
    with (patch.object(sender, "_token", return_value="app-token"),
          patch("eureka.integrations.dingtalk.reply.requests.put", side_effect=[response])):
        assert sender.update_confirmation_card(card_biz_id="op-1", card_data={}) == status


@pytest.mark.parametrize(("refresh", "click_status"), [
    ((True,), "confirmed"), ((False,), "confirmed"), (None, "confirmed"),
    ((True,), "already_confirmed"), ((True,), "already_cancelled"),
])
def test_card_callback_http_route(refresh, click_status):
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    settings = CardCallbackSettings(
        binding=StreamBinding("T", "I", "bot"),
        callback_url="https://example.test/alpha/callbacks/dingtalk/card",
        callback_path="/alpha/callbacks/dingtalk/card",
        client_id="cid", client_secret="sec", dsn="postgresql://u@h/d", cipher=cipher,
    )
    updater = Mock()
    updater.update_confirmation_card.return_value = "ACCEPTED"
    app = FastAPI()
    app.include_router(card_callback_router(settings, card_updater=updater))
    client = TestClient(app)

    op_id = uuid4()
    valid_body = {
        "corpId": "T",
        "outTrackId": str(op_id),
        "userId": "A",
        "content": json.dumps({"cardPrivateData": {"actionIds": [ACTION_CONFIRM]}}),
    }

    assert client.post("/alpha/callbacks/dingtalk/card", json=valid_body).status_code == 403
    assert client.post("/alpha/callbacks/dingtalk/card?token=" + "A" * 43, content=b"not-json").status_code == 400

    outcome = CardClickOutcome(
        status=click_status, spec=_sample_spec(), task_id=uuid4(),
        operation_id=op_id, status_label=STATUS_CONFIRMED,
    )
    mock_conn = Mock()
    mock_conn.__enter__ = Mock(return_value=mock_conn)
    mock_conn.__exit__ = Mock(return_value=False)
    mock_conn.transaction.return_value = mock_conn
    mock_conn.execute.return_value.fetchone.return_value = refresh
    with (patch("eureka.apps.card_callback.psycopg.connect", return_value=mock_conn),
          patch("eureka.apps.card_callback.handle_card_click", return_value=outcome)):
        res = client.post("/alpha/callbacks/dingtalk/card/" + "A" * 43, json=valid_body)
    assert res.status_code == 200
    assert res.json() == {"status": click_status}
    if click_status == "already_confirmed":
        mock_conn.execute.assert_not_called()
    if refresh is None or click_status == "already_confirmed":
        updater.update_confirmation_card.assert_not_called()
    else:
        updater.update_confirmation_card.assert_called_once()
        update = updater.update_confirmation_card.call_args.kwargs
        assert update["card_biz_id"] == str(op_id)
        body = update["card_data"]["contents"][0]["text"]
        assert (outcome.spec.subject in body) is refresh[0]
        assert ("个人授权已失效" in body) is not refresh[0]

    updater.reset_mock()
    with (patch("eureka.apps.card_callback.psycopg.connect", return_value=mock_conn),
          patch("eureka.apps.card_callback.handle_card_click", side_effect=PermissionError("bad"))):
        res = client.post("/alpha/callbacks/dingtalk/card/" + "B" * 43, json=valid_body)
    assert res.status_code == 403
    updater.update_confirmation_card.assert_not_called()


@pytest.mark.parametrize("refresh_fails", [False, True])
def test_confirm_ack_is_sent_before_processing_card_refresh(refresh_fails):
    """The HTTP response must not wait for an upstream card PUT or fail on it."""
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    settings = CardCallbackSettings(
        binding=StreamBinding("T", "I", "bot"),
        callback_url="https://example.test/alpha/callbacks/dingtalk/card",
        callback_path="/alpha/callbacks/dingtalk/card",
        client_id="cid", client_secret="sec", dsn="postgresql://u@h/d", cipher=cipher,
    )
    updater = Mock()
    app = FastAPI()
    app.include_router(card_callback_router(settings, card_updater=updater))
    events = []
    async def track_response(scope, receive, send):
        async def tracked_send(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                events.append("ack")
        await app(scope, receive, tracked_send)

    def refresh(**kwargs):
        assert events == ["committed", "ack"]
        events.append("refresh")
        if refresh_fails:
            raise requests.Timeout("fixture")
        return "ACCEPTED"

    updater.update_confirmation_card.side_effect = refresh
    op_id = uuid4()
    outcome = CardClickOutcome(
        status="confirmed", spec=_sample_spec(), task_id=uuid4(),
        operation_id=op_id, status_label=STATUS_CONFIRMED,
    )
    confirm_conn, refresh_conn = Mock(), Mock()
    confirm_conn.__enter__ = Mock(return_value=confirm_conn)
    def commit(*args):
        events.append("committed")
        return False
    confirm_conn.__exit__ = Mock(side_effect=commit)
    refresh_conn.__enter__ = Mock(return_value=refresh_conn)
    refresh_conn.__exit__ = Mock(return_value=False)
    refresh_conn.transaction.return_value = refresh_conn
    refresh_conn.execute.return_value.fetchone.return_value = (True, None)
    body = {"corpId": "T", "outTrackId": str(op_id), "userId": "A",
            "content": json.dumps({"cardPrivateData": {"actionIds": [ACTION_CONFIRM]}})}
    with (patch("eureka.apps.card_callback.psycopg.connect", side_effect=[confirm_conn, refresh_conn]),
          patch("eureka.apps.card_callback.handle_card_click", return_value=outcome) as click):
        response = TestClient(track_response).post(
            "/alpha/callbacks/dingtalk/card/" + "A" * 43, json=body)
    assert response.status_code == 200 and response.json() == {"status": "confirmed"}
    assert events == ["committed", "ack", "refresh"]
    click.assert_called_once()
    confirm_conn.execute.assert_not_called()
    updater.update_confirmation_card.assert_called_once()
