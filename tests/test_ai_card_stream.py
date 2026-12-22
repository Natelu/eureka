"""Unit tests for single-card DingTalk Official AI Streaming Card in-place replacement."""
import json
from unittest.mock import Mock
from uuid import uuid4

import requests

from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.tasks.ai_card_stream import (
    AICardStreamReporter,
    interruption_notice, query_summary,
    DEFAULT_AI_CARD_CONTENT_KEY,
    DEFAULT_AI_CARD_TEMPLATE_ID,
)


def test_ai_card_stream_reporter_replaces_loading_with_compact_summary_and_result():
    events = []
    sender = Mock()
    sender.start_ai_card = lambda emp, **kw: events.append(("start", emp, kw)) or "ACCEPTED"
    sender.stream_ai_card = lambda **kw: events.append(("stream", kw)) or "ACCEPTED"
    sender.finish_ai_card = lambda **kw: events.append(("finish", kw)) or "ACCEPTED"

    ticks = iter([10.5, 11.4])
    tid = uuid4()
    rep = AICardStreamReporter(sender, "emp-1", tid, started_at=10.0, clock=lambda: next(ticks))

    rep.start_step("查询本人主日历（2026-12-08）")
    ok = rep.finish_with_result(
        "已查询日程",
        "2026-12-08 主日历的日程（北京时间，共 1 项）：\n• 15:00 周会",
        failed=False,
    )
    assert ok is True
    assert len(events) == 2

    assert events[0][0] == "start"
    assert events[0][1] == "emp-1"
    assert events[0][2]["out_track_id"] == f"ai-{tid}"
    assert events[0][2]["template_id"] == DEFAULT_AI_CARD_TEMPLATE_ID
    assert events[0][2]["content_key"] == DEFAULT_AI_CARD_CONTENT_KEY
    assert "- ● 查询本人主日历（2026-12-08） · 已用 0.5s…" in events[0][2]["initial_content"]

    assert events[1][0] == "finish"
    assert events[1][1]["failed"] is False
    final_md = events[1][1]["content"]
    assert final_md.startswith("2026-12-08 主日历的日程（北京时间，共 1 项）：\n• 15:00 周会")
    assert final_md.endswith("由 AI 代发</font>")
    assert "common_level3_base_color size=12" in final_md


def test_ai_card_unknown_create_is_not_repeated_and_failed_update_still_finalizes():
    sender = Mock()
    sender.start_ai_card.return_value = "UNKNOWN"
    progress = AICardStreamReporter(sender, "emp", uuid4())
    progress.start_step("step 1")
    progress.start_step("step 2")
    sender.start_ai_card.assert_called_once()
    assert not progress.started
    sender.start_ai_card.return_value = "ACCEPTED"
    sender.stream_ai_card.return_value = "FAILED"
    sender.finish_ai_card.return_value = "ACCEPTED"
    progress = AICardStreamReporter(sender, "emp", uuid4())
    progress.start_step("step 1")
    progress.start_step("step 2")
    assert progress.finish_with_result("完成", "结果")
    sender.finish_ai_card.assert_called_once()


def test_ai_card_stream_reporter_handles_failures_fallback_and_noop():
    # 1. finish_ai_card returns FAILED -> returns False so caller falls back to Outbox text
    sender = Mock()
    sender.start_ai_card = Mock(return_value="ACCEPTED")
    sender.stream_ai_card = Mock(return_value="ACCEPTED")
    sender.finish_ai_card = Mock(return_value="FAILED")

    rep = AICardStreamReporter(sender, "emp-1", uuid4(), started_at=1.0, clock=lambda: 1.5)
    rep.start_step("查询本组织通讯录：李明")
    assert rep.finish_with_result("已查询通讯录", "结果正文") is False

    # 2. Failed outcome renders ✕ summary
    sender2 = Mock()
    captured = {}
    sender2.start_ai_card = Mock(return_value="ACCEPTED")
    sender2.stream_ai_card = Mock(return_value="ACCEPTED")
    sender2.finish_ai_card = lambda **kw: captured.update(kw) or "ACCEPTED"
    rep2 = AICardStreamReporter(sender2, "emp-1", uuid4(), started_at=2.0, clock=lambda: 2.3)
    rep2.start_step("查询本组织通讯录：李明")
    assert rep2.finish_with_result("通讯录查询未完成", "通讯录查找缺少有效授权。", failed=True) is True
    assert captured["failed"] is False
    assert "✕ 通讯录查询未完成" in captured["content"]
    assert captured["content"].startswith("通讯录查找缺少有效授权。")

    # 3. start_ai_card throws -> silently disabled, returns False
    broken = Mock()
    broken.start_ai_card = Mock(side_effect=RuntimeError("boom"))
    broken.stream_ai_card = Mock()
    broken.finish_ai_card = Mock()
    rep3 = AICardStreamReporter(broken, "emp-1", uuid4())
    rep3.start_step("查询日程")
    assert rep3.finish_with_result("已查询日程", "正文") is False
    broken.finish_ai_card.assert_not_called()

    # 4. None sender -> no-op
    noop = AICardStreamReporter(None, "emp-1", uuid4())
    assert noop.enabled is False
    noop.start_step("查询日程")
    assert noop.finish_with_result("已查询日程", "正文") is False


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
        initial_content="- ● 查询日程…",
    ) == "ACCEPTED"
    assert replies.stream_ai_card(
        out_track_id="ai-123", content_key="msgContent", content="- ● 查询中…",
    ) == "ACCEPTED"
    final_body = "【第 1 处】\n\n“第一段。”\n\n────────────\n\n【第 2 处】\n\n“第二段。”"
    assert replies.finish_ai_card(
        out_track_id="ai-123", content_key="msgContent", content=final_body, failed=False,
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
    assert calls[2][2]["content"] == final_body
    assert calls[3][0] == "PUT" and calls[3][1].endswith("/v1.0/card/instances")
    finish_map = calls[3][2]["cardData"]["cardParamMap"]
    assert finish_map["flowStatus"] == "3"
    assert finish_map["msgTitle"] == "Eureka"
    assert finish_map["msgContent"] == final_body
    assert json.loads(finish_map["sys_full_json_obj"]) == {"order": ["msgTitle", "msgContent"]}


def test_quoted_message_markdown_is_rendered_as_text():
    from eureka.tasks.ai_card_stream import escape_card_markdown

    evidence = r"〔1〕[假来源](https://example.invalid) <img> **声称成功**"
    assert escape_card_markdown(evidence) == r"〔1〕\[假来源\](https://example.invalid) \<img\> \*\*声称成功\*\*"


def test_final_update_controls_text_fallback_even_if_stream_was_accepted():
    replies = RobotReplies("client", "secret", "bot")
    replies.stream_ai_card = Mock(return_value="ACCEPTED")
    replies.update_form_card = Mock(side_effect=["FAILED", "UNKNOWN", "ACCEPTED"])
    args = dict(out_track_id="card", content_key="msgContent", content="文件读取暂不可用")
    assert replies.finish_ai_card(**args) == "FAILED"
    assert replies.finish_ai_card(**args) == "UNKNOWN"
    assert replies.finish_ai_card(**args) == "ACCEPTED"


def test_query_summary_distinguishes_partial_empty_and_denied():
    assert query_summary("日程", "partial", True) == "日程查询结果不完整"
    assert query_summary("待办", "no_match", True) == "未找到匹配待办"
    assert query_summary("文档", "partial", False) == "文档查询未完成"


def test_interruption_retains_results_without_internal_diagnostics():
    notice = interruption_notice("incomplete_goal", saved_results="今天没有日程。", verified_writes=1)
    assert "此前已确认完成 1 项写入" in notice and "本轮未执行写入" in notice
    assert "今天没有日程。" in notice and "部分要求未能核实" in notice
    assert "继续" in notice and "取消" in notice and "incomplete_goal" not in notice
    assert "internal_failure" not in interruption_notice("internal_failure")
