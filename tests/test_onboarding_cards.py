"""Unit tests for interactive Welcome Card, /help Card, greeting detection, and signed card callbacks."""
import base64
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks import onboarding_cards as oc


def _cipher(byte: bytes = b"3") -> CredentialCipher:
    return CredentialCipher(base64.b64encode(byte * 32).decode("ascii"))


def _sender(**overrides):
    defaults = dict(
        authorization_enabled=True,
        profile_enabled=True,
        model_enabled=True,
        calendar_read_actor="A",
        calendar_write_actor="A",
        todo_read_actors=("A",),
        todo_write_actor="A",
        contact_search_actors=("A",),
        group_search_actors=("A",),
        group_messages_actors=("A",),
        doc_search_actors=("A",),
        form_card_enabled=True,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_onboarding_greeting_matches_only_pure_openers():
    assert oc.onboarding_kind("您好！") == "greeting"
    assert oc.onboarding_kind("你能帮我做什么？") == "capability"
    assert oc.onboarding_kind("你好，帮我查日程") is None
    for text in ("你好", "您好！", "你能干什么？", "你可以做什么", "怎么用", "Hi!", "hello", "介绍一下你自己", "开始使用"):
        assert oc.is_onboarding_greeting(text) is True
    for business in ("你好，帮我查一下今天的日程", "我今天有什么日程？", "查一下明天的待办", "帮我找周报文档", ""):
        assert oc.is_onboarding_greeting(business) is False


def test_welcome_and_help_cards_render_expected_sections_and_buttons():
    sender = _sender()
    welcome = oc.build_welcome_card(sender, "A")
    assert welcome["header"]["title"]["text"] == "👋 欢迎使用 Eureka 个人办公助手"
    body = welcome["contents"][0]["text"]
    assert "先请你确认" in body and "个人授权" in body
    assert "由 AI 代发" not in body
    assert welcome["contents"][-1]["id"] == "eureka_ai_attribution"
    actions = [a["params"]["onboarding_action"] for a in welcome["contents"][2]["actions"]]
    assert actions == [oc.ACTION_START_AUTHORIZE, oc.ACTION_OPEN_HELP]

    help_unauth = oc.build_help_card(sender, "A", authorized=False)
    assert [a["params"]["onboarding_action"] for a in help_unauth["contents"][2]["actions"]] == [
        oc.ACTION_START_AUTHORIZE
    ]

    help_auth = oc.build_help_card(sender, "A", authorized=True)
    help_body = help_auth["contents"][0]["text"]
    assert "视频会议" in help_body and "/authorize" not in help_body and "确认卡" not in help_body
    assert len(help_body) < 220
    assert "直接告诉我" in help_body and "今天有什么安排" in help_body
    assert help_auth["header"]["title"]["text"] == "我能帮你做什么？"
    assert "由 AI 代发" not in help_body and "由 AI 代发</font>" in help_auth["contents"][-1]["text"]
    assert [a["params"]["onboarding_action"] for a in help_auth["contents"][2]["actions"]] == [
        oc.ACTION_TRY_CALENDAR,
        oc.ACTION_TRY_TODOS,
        oc.ACTION_CLEAR_MEMORY,
    ]

    # Never advertise colleague lookup, participant changes or todo updates without the capability.
    basic = oc.build_help_card(_sender(contact_search_actors=()), "A", authorized=True)
    basic_body = basic["contents"][0]["text"]
    assert "增删参会人" not in basic_body and "查邮箱" not in basic_body and "指派" not in basic_body
    assert "日程" in basic_body and "待办" in basic_body

    # Unauthorized / non-admitted actor gets only admitted buttons
    limited = _sender(calendar_read_actor="OTHER", calendar_write_actor=None, todo_read_actors=(), todo_write_actor=None)
    help_limited = oc.build_help_card(limited, "A", authorized=True)
    assert [a["params"]["onboarding_action"] for a in help_limited["contents"][2]["actions"]] == [
        oc.ACTION_CLEAR_MEMORY
    ]


def test_signed_onboarding_token_and_click_parsing():
    cipher = _cipher(b"5")
    card_id = uuid4()
    token = oc.sign_onboarding_token(cipher, "T", "I", "A", card_id, now=1_700_000_000)
    assert len(token) == 35 and "." not in token
    verified = oc.verify_onboarding_token(
        cipher, token, tenant_id="T", installation_id="I", actor="A", card_id=card_id, now=1_700_000_100,
    )
    assert verified is not None and verified.actor == "A" and verified.card_id == card_id

    # Non-onboarding token returns None so write-confirmation / group-card paths continue cleanly
    assert oc.verify_onboarding_token(
        cipher, "regular-random-token", tenant_id="T", installation_id="I", actor="A", card_id=card_id,
    ) is None

    # Expired, tampered, or cross-actor token is rejected
    with pytest.raises(PermissionError):
        oc.verify_onboarding_token(
            cipher, token, tenant_id="T", installation_id="I", actor="A", card_id=card_id, now=1_700_100_000,
        )
    with pytest.raises(PermissionError):
        oc.verify_onboarding_token(
            cipher, token[:-1] + ("0" if token[-1] != "0" else "1"),
            tenant_id="T", installation_id="I", actor="A", card_id=card_id, now=1_700_000_100,
        )
    with pytest.raises(PermissionError):
        oc.verify_onboarding_token(
            cipher, token, tenant_id="T", installation_id="I", actor="B", card_id=card_id, now=1_700_000_100,
        )

    # Works both with params and with DingTalk actionIds-only + senderStaffId payloads
    for payload in (
        {
            "corpId": "T",
            "userId": "A",
            "outTrackId": str(card_id),
            "content": json.dumps({
                "cardPrivateData": {
                    "params": {"onboarding_action": oc.ACTION_TRY_CALENDAR, "card_kind": "help"},
                },
            }),
        },
        {
            "corpId": "T",
            "senderStaffId": "A",
            "cardBizId": str(card_id),
            "content": json.dumps({
                "cardPrivateData": {
                    "actionIds": [f"{oc.ONBOARDING_ACTION_PREFIX}{oc.ACTION_TRY_CALENDAR}"],
                },
            }),
        },
    ):
        parsed = oc.parse_onboarding_click(payload)
        assert parsed is not None and parsed.action == oc.ACTION_TRY_CALENDAR and parsed.card_biz_id == card_id

    # Regular confirmation card payload returns None
    assert oc.parse_onboarding_click({
        "corpId": "T", "userId": "A", "outTrackId": str(card_id),
        "content": json.dumps({"cardPrivateData": {"params": {"action": "confirm"}}}),
    }) is None


def test_handle_onboarding_click_enqueues_whitelisted_tasks(monkeypatch):
    cipher = _cipher(b"7")
    model_cipher = _cipher(b"8")
    binding = StreamBinding("T", "I", "bot")
    card_id = uuid4()
    token = oc.sign_onboarding_token(cipher, "T", "I", "A", card_id)
    received = []
    monkeypatch.setattr(oc, "receive", lambda conn, event, **kw: received.append((event, kw)) or uuid4())

    for action, expected_status, expected_cmd, expected_q in (
        (oc.ACTION_START_AUTHORIZE, "authorize_queued", "authorize", None),
        (oc.ACTION_OPEN_HELP, "help_queued", "help", None),
        (oc.ACTION_TRY_CALENDAR, "query_queued", "model_query", "我今天有什么日程？"),
        (oc.ACTION_TRY_TODOS, "query_queued", "model_query", "我有什么未完成待办？"),
    ):
        parsed = oc.ParsedOnboardingClick("T", card_id, "A", action, "help")
        status = oc.handle_onboarding_click(Mock(), binding, token, parsed, cipher, model_cipher=model_cipher)
        assert status == expected_status
        ev, kw = received[-1]
        assert ev.command == expected_cmd and ev.actor_ref == "A" and kw.get("question") == expected_q

    # Cross-user click must be rejected
    spoofed = oc.ParsedOnboardingClick("T", card_id, "B", oc.ACTION_TRY_CALENDAR, "help")
    with pytest.raises(PermissionError):
        oc.handle_onboarding_click(Mock(), binding, token, spoofed, cipher, model_cipher=model_cipher)
