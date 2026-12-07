"""Unit tests for DingTalk Official AI Streaming Card live activity timeline."""
import json
from unittest.mock import Mock
from uuid import uuid4

import requests

from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.tasks.ai_card_stream import (
    AICardStreamReporter,
    DEFAULT_AI_CARD_CONTENT_KEY,
    DEFAULT_AI_CARD_TEMPLATE_ID,
)


def test_ai_card_stream_reporter_emits_real_timeline_and_elapsed_times():
    events = []
    sender = Mock()
    sender.start_ai_card = lambda emp, **kw: events.append(("start", emp, kw)) or "ACCEPTED"
    sender.stream_ai_card = lambda **kw: events.append(("stream", kw)) or "ACCEPTED"
    sender.finish_ai_card = lambda **kw: events.append(("finish", kw)) or "ACCEPTED"

    ticks = iter([10.0, 11.2, 11.5, 11.9])
    tid = uuid4()
    rep = AICardStreamReporter(sender, "emp-1", tid, clock=lambda: next(ticks))

    rep.start_step("理解需求")
    rep.start_step("通讯录查找参会人：熊关越", previous_outcome="识别为创建会议「周会」")
    rep.start_step("查询参会人忙闲（本人、熊关越）", previous_outcome="命中 1 人（2组 · 测试）")
    rep.complete("会议信息已就绪，请在下方卡片确认。", last_outcome="所有参会人均空闲")

    assert len(events) == 4
    assert events[0][0] == "start"
    assert events[0][1] == "emp-1"
    assert events[0][2]["out_track_id"] == f"ai-{tid}"
    assert events[0][2]["template_id"] == DEFAULT_AI_CARD_TEMPLATE_ID
    assert events[0][2]["content_key"] == DEFAULT_AI_CARD_CONTENT_KEY
    assert "- ● 理解需求…" in events[0][2]["initial_content"]

    assert events[1][0] == "stream"
    assert "- ✓ 理解需求 — 识别为创建会议「周会」 · 1.2s" in events[1][1]["content"]
    assert "- ● 通讯录查找参会人：熊关越…" in events[1][1]["content"]

    assert events[2][0] == "stream"
    assert "- ✓ 通讯录查找参会人：熊关越 — 命中 1 人（2组 · 测试） · 0.3s" in events[2][1]["content"]
    assert "- ● 查询参会人忙闲（本人、熊关越）…" in events[2][1]["content"]

    assert events[3][0] == "finish"
    assert events[3][1]["failed"] is False
    final_md = events[3][1]["content"]
    assert "- ✓ 查询参会人忙闲（本人、熊关越） — 所有参会人均空闲 · 0.4s" in final_md
    assert "会议信息已就绪，请在下方卡片确认。" in final_md
    assert "由 AI 代发" in final_md


def test_ai_card_stream_reporter_disables_cleanly_on_403_or_exception():
    # 1. stream_ai_card returns FAILED (e.g. missing Card.Streaming.Write) -> stops streaming cleanly
    sender = Mock()
    sender.start_ai_card = Mock(return_value="ACCEPTED")
    sender.stream_ai_card = Mock(return_value="FAILED")
    sender.finish_ai_card = Mock(return_value="ACCEPTED")

    rep = AICardStreamReporter(sender, "emp-1", uuid4(), clock=lambda: 1.0)
    rep.start_step("理解需求")
    rep.start_step("查询日程")
    rep.complete("完成")
    assert sender.start_ai_card.call_count == 1
    assert sender.stream_ai_card.call_count == 1
    sender.finish_ai_card.assert_not_called()

    # 2. start_ai_card throws -> silently disabled, never fails business flow
    broken = Mock()
    broken.start_ai_card = Mock(side_effect=RuntimeError("boom"))
    broken.stream_ai_card = Mock()
    broken.finish_ai_card = Mock()
    rep2 = AICardStreamReporter(broken, "emp-1", uuid4())
    rep2.start_step("理解需求")
    rep2.fail("中止")
    broken.stream_ai_card.assert_not_called()
    broken.finish_ai_card.assert_not_called()

    # 3. None sender -> no-op
    noop = AICardStreamReporter(None, "emp-1", uuid4())
    assert noop.enabled is False
    noop.start_step("理解需求")
    noop.complete("完成")


def test_robot_replies_ai_card_streaming_http_contract(monkeypatch):
    calls = []

    def fake_post(url, *, json=None, headers=None, timeout=None, allow_redirects=None):
        if url.endswith("/v1.0/oauth2/accessToken"):
            return Mock(status_code=200, json=lambda: {"accessToken": "app-tok"})
        calls.append(("POST", url, json))
        return Mock(status_code=200, json=lambda: {"success": True, "result": {"deliverResults": [{"success": True}]}})

    def fake_put(url, *, json=None, headers=None, timeout=None, allow_redirects=None):
        calls.append(("PUT", url, json))
        return Mock(status_code=200)

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(requests, "put", fake_put)

    replies = RobotReplies("cid", "csec", "bot-code")
    assert replies.start_ai_card(
        "emp-1",
        out_track_id="ai-123",
        template_id=DEFAULT_AI_CARD_TEMPLATE_ID,
        content_key="msgContent",
        initial_content="- ● 理解需求…",
    ) == "ACCEPTED"
    assert replies.stream_ai_card(
        out_track_id="ai-123", content_key="msgContent", content="- ✓ 理解需求",
    ) == "ACCEPTED"
    assert replies.finish_ai_card(
        out_track_id="ai-123", content_key="msgContent", content="- ✓ 完成", failed=False,
    ) == "ACCEPTED"

    assert calls[0][0] == "POST" and calls[0][1].endswith("/v1.0/card/instances/createAndDeliver")
    assert calls[0][2]["cardTemplateId"] == DEFAULT_AI_CARD_TEMPLATE_ID
    init_map = calls[0][2]["cardData"]["cardParamMap"]
    assert init_map["flowStatus"] == "2"
    assert init_map["msgTitle"] == "Eureka"
    assert json.loads(init_map["sys_full_json_obj"]) == {"order": ["msgTitle", "msgContent"]}
    assert json.loads(init_map["config"]) == {"autoLayout": True}
    assert calls[0][2]["openSpaceId"] == "dtv1.card//IM_ROBOT.emp-1"

    assert calls[1][0] == "PUT" and calls[1][1].endswith("/v1.0/card/streaming")
    assert calls[1][2]["key"] == "msgContent"
    assert calls[1][2]["isFull"] is True and calls[1][2]["isFinalize"] is False and calls[1][2]["isError"] is False

    assert calls[2][0] == "PUT" and calls[2][1].endswith("/v1.0/card/streaming")
    assert calls[2][2]["isFinalize"] is True and calls[2][2]["isError"] is False
    assert calls[3][0] == "PUT" and calls[3][1].endswith("/v1.0/card/instances")
    finish_map = calls[3][2]["cardData"]["cardParamMap"]
    assert finish_map["flowStatus"] == "3"
    assert finish_map["msgTitle"] == "Eureka"
    assert json.loads(finish_map["sys_full_json_obj"]) == {"order": ["msgTitle", "msgContent"]}
