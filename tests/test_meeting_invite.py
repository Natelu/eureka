"""Unit tests for C12 freebusy query, unionId mapping, and C13 multi-attendee meeting plans."""
from contextlib import nullcontext
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
import requests

from eureka.agent.planner import CALENDAR_PROPOSE_FUNCTION, CALENDAR_PROPOSE_TOOL, ChatPlanner
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.oauth import resolve_attendee_staff_ids
from eureka.integrations.dingtalk.calendar import OwnCalendarSource
from eureka.integrations.dingtalk.calendar_freebusy import (
    query_freebusy_dws_mcp, resolve_staff_union_ids,
)
from eureka.integrations.dingtalk.calendar_write import _request_body, calendar_write_plan
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL, DEFAULT_CALENDAR_MCP_URL, DEFAULT_CONTACT_MCP_URL, DwsMcpSettings,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.calendar_request import parse_calendar_request, serialize_calendar_request
from eureka.tools import gateway_meeting
from eureka.workplace.entities import Candidate, Resolution

SHANGHAI = ZoneInfo("Asia/Shanghai")


@pytest.mark.parametrize("last_match", ["resolved", "partial", "no_match"])
def test_group_meeting_resolves_extras_without_readding_group_members_or_requester(monkeypatch, last_match):
    principal = Principal("T", "I", "A")
    binding = StreamBinding("T", "I", "bot")
    settings = DwsMcpSettings(binding, frozenset({"A"}), group_messages_enabled=True)
    original = {"staff_id": "B", "name": "群成员", "hint": "原部门"}
    group = Candidate("T", "I", "person", "B", "同事乙")
    requester = Candidate("T", "I", "person", "A", "本人")
    extra = Candidate("T", "I", "person", "C", "同事丙")
    last = Candidate("T", "I", "person", "D", "同事丁", "新部门")
    candidates = {
        "resolved": (last,),
        "partial": (group, requester, extra, last),
        "no_match": (),
    }
    lookup = Mock(side_effect=[
        Resolution("resolved", (group,)),
        Resolution("resolved", (requester,)),
        Resolution("resolved", (extra,)),
        Resolution(last_match, candidates[last_match]),
    ])
    build = Mock(return_value=("proposal", "confirmed-request"))
    monkeypatch.setattr(gateway_meeting, "_require_owner", lambda *_: ("A", "dm-a", "private", "model_query"))
    monkeypatch.setattr(gateway_meeting, "resolve_active_delegated_token", lambda *_: ("grant-ref", "access-token"))
    monkeypatch.setattr(gateway_meeting, "resolve_group_member_staff_mcp",
                        Mock(return_value=SimpleNamespace(status="ok", info=None, resolved_staff=(original,))))
    monkeypatch.setattr(gateway_meeting, "resolve_contact_search", lookup)
    monkeypatch.setattr(gateway_meeting, "build_confirmed_meeting_request", build)
    conn = SimpleNamespace(transaction=nullcontext)
    oauth = SimpleNamespace(cipher=SimpleNamespace(credential_is_current=lambda *_: True))
    lease = SimpleNamespace(tenant="T", installation="I")
    request = serialize_calendar_request({
        "summary": "评审会", "is_all_day": False,
        "start": "2026-12-11T16:00:00+08:00", "end": "2026-12-11T17:00:00+08:00",
        "time_zone": "Asia/Shanghai",
    })

    kind, result = gateway_meeting.resolve_group_meeting_proposal(
        conn, oauth, lease, request, conversation_id="original-group",
        extra_attendee_names=("同事乙", "本人", "同事丙", "同事丁"),
        pilot_actor="A", dws_mcp=settings, form_card_enabled=True,
    )

    fixed = [original, {"staff_id": "C", "name": "同事丙", "hint": ""}]
    if last_match == "resolved":
        assert (kind, result) == ("proposal", "confirmed-request")
        build.assert_called_once_with(
            conn, oauth, principal, request, [*fixed, {"staff_id": "D", "name": "同事丁", "hint": "新部门"}],
            dws_mcp=settings,
        )
    else:
        build.assert_not_called()
        if last_match == "partial":
            assert kind == "batch" and len(result.items) == 1
            option = json.loads(result.items[0].request_json)
            assert option["fixed_attendees"] == fixed
            assert option["candidate"]["staff_id"] == "D"
            assert "以下仅展示部分候选" in result.description
        else:
            assert kind == "notice" and "未找到额外参会人：同事丁" in result


def _source():
    return OwnCalendarSource(
        Principal("T", "I", "A"), "union-self", "primary", "tok-a", lambda: True,
    )


def _mcp_json(payload, *, status=200):
    text = json.dumps(payload, ensure_ascii=False)
    return Mock(
        status_code=status,
        headers={"content-type": "application/json"},
        text=text,
        iter_content=Mock(return_value=iter([text.encode("utf-8")])),
        json=Mock(return_value=payload),
        close=Mock(),
    )


def _mcp_rpc(req_id, inner):
    return _mcp_json({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps(inner, ensure_ascii=False)}]},
    })


def test_reschedule_staff_resolution_keeps_only_internal_employees(monkeypatch):
    post = Mock(side_effect=[
        _mcp_json({"accessToken": "app-token"}),
        _mcp_json({"errcode": 0, "result": {"userid": "staff-1", "contact_type": 0}}),
        _mcp_json({"errcode": 0, "result": {"userid": "external-1", "contact_type": 1}}),
    ])
    monkeypatch.setattr(requests, "post", post)
    assert resolve_attendee_staff_ids("app", "key", ["union-1", "union-2"],
                                      grant_is_current=lambda: True, deadline=float("inf")) == {"union-1": "staff-1"}
    assert [call.kwargs["json"] for call in post.call_args_list[1:]] == [{"unionid": "union-1"}, {"unionid": "union-2"}]


def test_query_freebusy_dws_mcp_handles_free_busy_all_day_tentative_stub_and_revocation(monkeypatch):
    principal = Principal("T", "I", "A")
    settings = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}))
    start = datetime(2026, 12, 8, 15, 20, tzinfo=SHANGHAI)
    end = datetime(2026, 12, 8, 15, 50, tzinfo=SHANGHAI)
    targets = [("A", "本人"), ("s-1", "李明"), ("s-2", "王芳"), ("s-3", "赵敏")]

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        return _mcp_json({"success": True, "result": {"cliAuthEnabled": True}})

    # 1. All free (non-overlapping BUSY + explicit FREE ignored)
    def fake_post_free(url, *, json=None, **kwargs):
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_rpc(json["id"], {"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
        if url == DEFAULT_CALENDAR_MCP_URL:
            return _mcp_rpc(json["id"], {
                "success": True,
                "result": [
                    {"userId": "A", "roomId": None, "error": None, "scheduleItems": []},
                    {"userId": "s-1", "roomId": None, "error": None, "scheduleItems": [
                        {"start": {"dateTime": "2026-12-08T10:00:00+08:00"}, "end": {"dateTime": "2026-12-08T11:00:00+08:00"}, "status": "BUSY"},
                    ]},
                    {"userId": "s-2", "roomId": None, "error": None, "scheduleItems": [
                        {"start": {"dateTime": "2026-12-08T15:20:00+08:00"}, "end": {"dateTime": "2026-12-08T15:50:00+08:00"}, "status": "FREE"},
                    ]},
                    {"userId": "s-3", "roomId": None, "error": None, "scheduleItems": []},
                ],
            })
        raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post_free)
    res_free = query_freebusy_dws_mcp(
        principal=principal, settings=settings, access_token="tok-a",
        targets=targets, start=start, end=end, grant_is_current=lambda: True,
    )
    assert res_free.status == "ok"
    assert res_free.summary_line() == "已查忙闲：所有参会人在该时段均空闲"

    # 2. Mixed all-day BUSY + timed TENTATIVE + invalid stub unknown + free
    captured_args = {}

    def fake_post_mixed(url, *, json=None, **kwargs):
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_rpc(json["id"], {"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
        if url == DEFAULT_CALENDAR_MCP_URL:
            assert json["params"]["name"] == "query_busy_status"
            captured_args.update(json["params"]["arguments"])
            return _mcp_rpc(json["id"], {
                "success": True,
                "result": [
                    {
                        "userId": "A", "roomId": None, "error": None,
                        "scheduleItems": [
                            {"start": {"date": "2026-12-08", "dateTime": None}, "end": {"date": "2026-12-09", "dateTime": None}, "status": "BUSY"},
                            {"start": {"date": "2026-12-07", "dateTime": None}, "end": {"date": "2026-12-08", "dateTime": None}, "status": "BUSY"},
                        ],
                    },
                    {
                        "userId": "s-1", "roomId": None, "error": None,
                        "scheduleItems": [
                            {"start": {"date": None, "dateTime": "2026-12-08T15:00:00+08:00"}, "end": {"date": None, "dateTime": "2026-12-08T15:30:00+08:00"}, "status": "TENTATIVE"},
                        ],
                    },
                    {
                        # Real DingTalk stub row for inaccessible / nonexistent staffId
                        "userId": None, "roomId": None, "error": None,
                        "scheduleItems": [
                            {"start": {"date": None, "dateTime": None}, "end": {"date": None, "dateTime": None}, "status": None},
                        ],
                    },
                    {
                        "userId": "s-3", "roomId": None, "error": None,
                        "scheduleItems": [],
                    },
                ],
            })
        raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr(requests, "post", fake_post_mixed)
    res = query_freebusy_dws_mcp(
        principal=principal, settings=settings, access_token="tok-a",
        targets=targets, start=start, end=end, grant_is_current=lambda: True,
    )
    assert res.status == "ok"
    assert captured_args == {
        "userIds": ["A", "s-1", "s-2", "s-3"],
        "startTime": int(start.timestamp() * 1000),
        "endTime": int(end.timestamp() * 1000),
    }
    summary = res.summary_line()
    assert "本人（全天 忙碌）" in summary
    assert "李明（15:00-15:30 待定）" in summary
    assert "未查到忙闲：王芳" in summary
    assert "另有 1 人空闲" in summary
    assert "赵" not in summary

    # 3. CLI admission denied -> honest permission_denied, zero busy calls
    monkeypatch.setattr(requests, "get", Mock(return_value=_mcp_json({"success": True, "result": {"cliAuthEnabled": False}})))
    post_mock = Mock()
    monkeypatch.setattr(requests, "post", post_mock)
    denied = query_freebusy_dws_mcp(
        principal=principal, settings=settings, access_token="tok-a",
        targets=targets, start=start, end=end, grant_is_current=lambda: True,
    )
    assert denied.status == "permission_denied"
    assert "未开通忙闲查询权限" in denied.summary_line()
    assert post_mock.call_count == 0

    # 4. Revoked grant -> zero HTTP calls
    get_mock = Mock()
    monkeypatch.setattr(requests, "get", get_mock)
    revoked = query_freebusy_dws_mcp(
        principal=principal, settings=settings, access_token="tok-a",
        targets=targets, start=start, end=end, grant_is_current=lambda: False,
    )
    assert revoked.status == "permission_denied"
    assert get_mock.call_count == 0


def test_resolve_staff_union_ids_maps_and_fails_closed(monkeypatch):
    monkeypatch.setattr(requests, "post", Mock(side_effect=[
        Mock(status_code=200, json=lambda: {"accessToken": "app-tok"}),
        Mock(status_code=200, json=lambda: {"errcode": 0, "result": {"unionid": "u-1"}}),
        Mock(status_code=200, json=lambda: {"errcode": 0, "result": {"unionid": "u-2"}}),
    ]))
    assert resolve_staff_union_ids("cid", "csec", ["s-1", "s-2", "s-1"]) == {"s-1": "u-1", "s-2": "u-2"}

    # Non-zero errcode fails closed
    monkeypatch.setattr(requests, "post", Mock(side_effect=[
        Mock(status_code=200, json=lambda: {"accessToken": "app-tok"}),
        Mock(status_code=200, json=lambda: {"errcode": 60121, "errmsg": "not found"}),
    ]))
    assert resolve_staff_union_ids("cid", "csec", ["s-bad"]) is None


def test_calendar_write_plan_and_request_body_with_attendees():
    source = _source()
    start = datetime(2026, 12, 8, 15, 0, tzinfo=SHANGHAI)
    end = datetime(2026, 12, 8, 16, 0, tzinfo=SHANGHAI)
    attendees = [
        {"union_id": "u-2", "name": "王芳", "hint": "产品部"},
        {"union_id": "u-1", "name": "李明", "hint": "研发一部"},
    ]
    plan = calendar_write_plan(
        source, summary="项目评审会", start=start, end=end,
        time_zone="Asia/Shanghai", attendees=attendees,
    )
    # Canonicalized sorted by union_id
    assert [a["union_id"] for a in plan.arguments["attendees"]] == ["u-1", "u-2"]
    body = _request_body(source, plan)
    assert body["attendees"] == [{"id": "u-1"}, {"id": "u-2"}]

    # Without attendees: key omitted completely
    solo_plan = calendar_write_plan(
        source, summary="个人事项", start=start, end=end, time_zone="Asia/Shanghai",
    )
    assert "attendees" not in solo_plan.arguments
    assert "attendees" not in _request_body(source, solo_plan)

    # calendar_request JSON round-trip accepts attendees + freebusy_note on create, rejects on update
    req_json = serialize_calendar_request({
        "summary": "项目评审会",
        "is_all_day": False,
        "start": "2026-12-08T15:00:00+08:00",
        "end": "2026-12-08T16:00:00+08:00",
        "time_zone": "Asia/Shanghai",
        "attendees": attendees,
        "freebusy_note": "已查忙闲：所有参会人在该时段均空闲",
    })
    parsed = parse_calendar_request(req_json)
    assert [a["union_id"] for a in parsed["attendees"]] == ["u-1", "u-2"]
    assert parsed["freebusy_note"] == "已查忙闲：所有参会人在该时段均空闲"

    with pytest.raises(ValueError):
        serialize_calendar_request({
            "action": "update", "event_id": "ev-1", "summary": "改标题", "is_all_day": False,
            "start": "2026-12-08T15:00:00+08:00", "end": "2026-12-08T16:00:00+08:00",
            "time_zone": "Asia/Shanghai", "attendees": attendees,
        })


def test_planner_meeting_invite_schema_gating(monkeypatch):
    captured = {}

    def fake_post(url, *, headers, allow_redirects, timeout, json):
        captured["body"] = json
        return Mock(status_code=200, json=lambda: {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "tool_calls": [{
                        "type": "function",
                        "function": {
                            "name": CALENDAR_PROPOSE_FUNCTION,
                            "arguments": (
                                '{"summary": "项目评审会", "is_all_day": false, '
                                '"start_at": "2026-12-08T15:00:00+08:00", '
                                '"end_at": "2026-12-08T16:00:00+08:00", '
                                '"attendee_names": ["李明", "王芳", "李明"]}'
                            ),
                        },
                    }],
                },
            }],
        })

    monkeypatch.setattr(requests, "post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")

    proposal = planner.plan_tool(
        "明天下午3点约李明和王芳开项目评审会",
        calendar_write_enabled=True, contact_search_enabled=True, meeting_invite_enabled=True,
    )
    assert proposal is not None
    assert proposal.tool_id == CALENDAR_PROPOSE_TOOL
    assert proposal.calendar_attendee_names == ("李明", "王芳")
    propose_schema = next(
        t["function"]["parameters"] for t in captured["body"]["tools"]
        if t["function"]["name"] == CALENDAR_PROPOSE_FUNCTION
    )
    assert "attendee_names" in propose_schema["properties"]

    # When meeting_invite_enabled=False, schema does NOT advertise attendee_names
    planner.plan_tool(
        "明天下午3点建周会",
        calendar_write_enabled=True, meeting_invite_enabled=False,
    )
    solo_schema = next(
        t["function"]["parameters"] for t in captured["body"]["tools"]
        if t["function"]["name"] == CALENDAR_PROPOSE_FUNCTION
    )
    assert "attendee_names" not in solo_schema["properties"]
