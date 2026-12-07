"""Unit tests for StandardCard percentage progress cards and RobotReplies transport."""
import json
from unittest.mock import Mock
from uuid import uuid4

import requests

from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.tasks.progress_card import (
    TaskProgressReporter, build_progress_card, render_progress_bar,
)


def test_render_progress_bar_clamps_bounds():
    assert render_progress_bar(-10) == "░░░░░░░░░░"
    assert render_progress_bar(0) == "░░░░░░░░░░"
    assert render_progress_bar(15) == "██░░░░░░░░"
    assert render_progress_bar(50) == "█████░░░░░"
    assert render_progress_bar(92) == "█████████░"
    assert render_progress_bar(100) == "██████████"
    assert render_progress_bar(180) == "██████████"


def test_build_progress_card_running_completed_and_failed():
    running = build_progress_card(
        percent=55,
        completed_steps=("已理解需求（创建会议日程）", "已定位参会人"),
        current_step="正在核验参会人钉钉身份…",
    )
    assert running["header"]["title"]["text"] == "⏳ 正在处理 · 55%"
    assert len(running["contents"]) == 1
    body = running["contents"][0]["text"]
    assert "**进度：55%**" in body
    assert "`██████░░░░`" in body
    assert "- ✅ 已理解需求（创建会议日程）" in body
    assert "- ⏳ 正在核验参会人钉钉身份…" in body
    assert "由 AI 代发" in body

    done = build_progress_card(
        percent=100,
        completed_steps=("已理解需求", "已完成参会人忙闲核验"),
        summary="会议信息与忙闲核验已就绪，请在下方卡片确认创建。",
    )
    assert done["header"]["title"]["text"] == "✅ 处理完成 · 100%"
    assert "**进度：100%**" in done["contents"][0]["text"]
    assert "`██████████`" in done["contents"][0]["text"]
    assert "请在下方卡片确认创建" in done["contents"][0]["text"]

    failed = build_progress_card(
        percent=30,
        completed_steps=("已理解需求",),
        current_step="正在本组织通讯录中查找参会人…",
        summary="未能生成会议确认卡，详情请查看下方提示。",
        failed=True,
    )
    assert failed["header"]["title"]["text"] == "⚠️ 处理中止 · 30%"
    assert "- ⚠️ 正在本组织通讯录中查找参会人…" in failed["contents"][0]["text"]


def test_task_progress_reporter_lifecycle_and_resilience():
    sent = []
    updated = []
    sender = Mock()
    sender.send_progress_card = lambda emp, *, card_biz_id, card_data: (
        sent.append((emp, card_biz_id, card_data)) or ("ACCEPTED", "rcpt-1")
    )
    sender.update_progress_card = lambda *, card_biz_id, card_data: (
        updated.append((card_biz_id, card_data)) or "ACCEPTED"
    )

    tid = uuid4()
    rep = TaskProgressReporter(sender, "emp-1", tid)
    assert rep.enabled is True
    rep.advance(15, "正在理解你的需求…")
    rep.advance(10, "正在查找参会人…", completed_label="已理解需求")  # monotonic clamp keeps >= 15
    rep.advance(75, "正在查询参会人忙闲状态…")
    rep.complete("已就绪，请在下方确认。")
    rep.advance(90, "ignored after close")

    assert len(sent) == 1
    assert sent[0][0] == "emp-1"
    assert sent[0][1] == f"prog-{tid}"
    assert sent[0][2]["header"]["title"]["text"] == "⏳ 正在处理 · 15%"
    assert [u[1]["header"]["title"]["text"] for u in updated] == [
        "⏳ 正在处理 · 15%",
        "⏳ 正在处理 · 75%",
        "✅ 处理完成 · 100%",
    ]

    # Network error or exception never breaks business flow
    flaky = Mock()
    flaky.send_progress_card = Mock(side_effect=RuntimeError("boom"))
    flaky.update_progress_card = Mock()
    rep2 = TaskProgressReporter(flaky, "emp-1", uuid4())
    rep2.advance(15, "正在理解你的需求…")
    assert rep2.sent is False
    rep2.complete("done")
    flaky.update_progress_card.assert_not_called()

    # None sender is a clean no-op
    noop = TaskProgressReporter(None, "emp-1", uuid4())
    assert noop.enabled is False
    noop.advance(15, "step")
    noop.complete("done")


def test_robot_replies_send_and_update_progress_card(monkeypatch):
    captured = {}

    def fake_post(url, *, json=None, headers=None, timeout=None, allow_redirects=None):
        if url.endswith("/v1.0/oauth2/accessToken"):
            return Mock(status_code=200, json=lambda: {"accessToken": "app-tok"})
        captured["post_url"] = url
        captured["post_body"] = json
        captured["post_timeout"] = timeout
        return Mock(status_code=200, json=lambda: {"processQueryKey": "pqk-prog-1"})

    def fake_put(url, *, json=None, headers=None, timeout=None, allow_redirects=None):
        captured["put_url"] = url
        captured["put_body"] = json
        captured["put_timeout"] = timeout
        return Mock(status_code=200)

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(requests, "put", fake_put)

    replies = RobotReplies("cid", "csec", "bot-code")
    card = build_progress_card(percent=20, current_step="正在理解你的需求…")
    status, receipt = replies.send_progress_card("emp-1", card_biz_id="prog-123", card_data=card)
    assert status == "ACCEPTED" and receipt == "pqk-prog-1"
    assert captured["post_url"].endswith("/v1.0/im/v1.0/robot/interactiveCards/send")
    assert captured["post_body"]["cardTemplateId"] == "StandardCard"
    assert "callbackUrl" not in captured["post_body"]
    assert captured["post_body"]["cardBizId"] == "prog-123"
    assert json.loads(captured["post_body"]["singleChatReceiver"]) == {"userId": "emp-1"}

    upd = replies.update_progress_card(card_biz_id="prog-123", card_data=build_progress_card(percent=100))
    assert upd == "ACCEPTED"
    assert captured["put_url"].endswith("/v1.0/im/robots/interactiveCards")
    assert captured["put_body"]["cardBizId"] == "prog-123"
