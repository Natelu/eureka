"""Unit tests for DWS group detail/member reading and whole-group meeting proposals."""
from datetime import date
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from model_http import streamed

from eureka.agent.planner import CALENDAR_PROPOSE_TOOL, ChatPlanner
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_group_details import (
    GroupInfo,
    GroupMember,
    MCP_TOOL_CONVERSATION_INFO,
    MCP_TOOL_GROUP_MEMBERS,
    MCP_TOOL_USER_ID_BY_OPEN_ID,
    fetch_group_detail_mcp,
    resolve_group_member_staff_mcp,
)
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL,
    DEFAULT_CONTACT_MCP_URL,
    DwsMcpSettings,
    IM_MESSAGES_MCP_URL,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.group_intent import parse_group_request
from eureka.tasks.group_read_reply import format_group_detail_reply
from eureka.tools.gateway_groups import GROUP_DETAIL_TOOL, GroupDetailOutcome

ACTOR = Principal("T", "I", "A")
SETTINGS = DwsMcpSettings(
    StreamBinding("T", "I", "bot"),
    frozenset({"A"}),
    group_search_enabled=True,
    group_messages_enabled=True,
)
SETTINGS_OFF = DwsMcpSettings(
    StreamBinding("T", "I", "bot"),
    frozenset({"A"}),
    group_search_enabled=True,
    group_messages_enabled=False,
)


def _mcp_resp(payload: dict, *, req_id: int = 1, status_code: int = 200, is_error: bool = False):
    envelope = {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "isError": is_error,
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        },
    }
    text = json.dumps(envelope, ensure_ascii=False)
    resp = Mock(status_code=status_code, headers={"content-type": "application/json"}, text=text)
    resp.iter_content = Mock(return_value=iter([text.encode("utf-8")]))
    resp.json = Mock(return_value=envelope)
    return resp


def _admission_ok():
    text = json.dumps({"success": True, "result": {"cliAuthEnabled": True}})
    resp = Mock(status_code=200, headers={"content-type": "application/json"}, text=text)
    resp.iter_content = Mock(return_value=iter([text.encode("utf-8")]))
    return resp


def _profile_ok(actor="A", tenant="T", open_id="oid-self", req_id=1):
    return _mcp_resp(
        {
            "success": True,
            "result": [{
                "orgEmployeeModel": {
                    "corpId": tenant,
                    "userId": actor,
                    "openDingTalkId": open_id,
                },
            }],
        },
        req_id=req_id,
    )


def _conv_info_ok(cid="cid-1", tenant="T", title="测试评审群", member_count=3, single_chat=False, req_id=2):
    return _mcp_resp(
        {
            "success": True,
            "result": {
                "conversationInfo": {
                    "openConversationId": cid,
                    "corpId": tenant,
                    "title": title,
                    "memberCount": member_count,
                    "ownerNick": "群主甲",
                    "createAt": "2026-12-01 10:00:00",
                    "singleChat": single_chat,
                },
            },
        },
        req_id=req_id,
    )


def _member_row(open_id, emp_name, role_type=3, role_desc="普通成员"):
    return {
        "openDingtalkId": open_id,
        "memberEmpName": emp_name,
        "memberNick": emp_name,
        "memberGroupNick": "",
        "memberRoleType": role_type,
        "memberRoleDesc": role_desc,
    }


def test_fetch_group_detail_paginates_and_marks_self(monkeypatch):
    monkeypatch.setattr("requests.get", lambda url, **kw: _admission_ok())
    calls = []

    def fake_post(url, **kw):
        body = kw["json"]
        rid = body["id"]
        tool = body["params"]["name"]
        args = body["params"]["arguments"]
        calls.append((url, tool, args))
        if tool == "get_current_user_profile":
            return _profile_ok(req_id=rid)
        if tool == MCP_TOOL_CONVERSATION_INFO:
            assert url == IM_MESSAGES_MCP_URL
            assert args == {"openConversationId": "cid-1"}
            return _conv_info_ok(member_count=3, req_id=rid)
        if tool == MCP_TOOL_GROUP_MEMBERS:
            if args["cursor"] == "0":
                return _mcp_resp(
                    {
                        "success": True,
                        "result": {
                            "hasMore": True,
                            "nextCursor": "cur-2",
                            "list": [
                                _member_row("oid-self", "测试本人", 1, "群主"),
                                _member_row("oid-b", "同事乙", 3, "普通成员"),
                            ],
                        },
                    },
                    req_id=rid,
                )
            assert args["cursor"] == "cur-2"
            return _mcp_resp(
                {
                    "success": True,
                    "result": {
                        "hasMore": False,
                        "list": [
                            _member_row("oid-b", "同事乙", 3, "普通成员"),  # duplicate across page
                            _member_row("oid-c", "同事丙", 2, "管理员"),
                        ],
                    },
                },
                req_id=rid,
            )
        raise AssertionError(f"unexpected tool {tool}")

    monkeypatch.setattr("requests.post", fake_post)
    res = fetch_group_detail_mcp(
        principal=ACTOR,
        settings=SETTINGS,
        access_token="tok-1",
        conversation_id="cid-1",
        grant_is_current=lambda: True,
    )
    assert res.status == "ok"
    assert res.members_complete is True
    assert res.info is not None and res.info.title == "测试评审群" and res.info.member_count == 3
    assert [m.display_name for m in res.members] == ["测试本人", "同事乙", "同事丙"]
    assert [m.is_self for m in res.members] == [True, False, False]


def test_fetch_group_detail_fails_closed_on_cross_org_single_chat_or_disabled(monkeypatch):
    # Disabled switch -> zero network calls
    monkeypatch.setattr("requests.get", Mock(side_effect=AssertionError("must not call network")))
    monkeypatch.setattr("requests.post", Mock(side_effect=AssertionError("must not call network")))
    denied = fetch_group_detail_mcp(
        principal=ACTOR, settings=SETTINGS_OFF, access_token="tok-1",
        conversation_id="cid-1", grant_is_current=lambda: True,
    )
    assert denied.status == "denied"

    # Cross-org corpId -> unavailable
    monkeypatch.setattr("requests.get", lambda url, **kw: _admission_ok())

    def post_cross_org(url, **kw):
        rid = kw["json"]["id"]
        tool = kw["json"]["params"]["name"]
        if tool == "get_current_user_profile":
            return _profile_ok(req_id=rid)
        return _conv_info_ok(tenant="OTHER-CORP", req_id=rid)

    monkeypatch.setattr("requests.post", post_cross_org)
    res = fetch_group_detail_mcp(
        principal=ACTOR, settings=SETTINGS, access_token="tok-1",
        conversation_id="cid-1", grant_is_current=lambda: True,
    )
    assert res.status == "unavailable"

    # Single chat -> unavailable
    def post_single_chat(url, **kw):
        rid = kw["json"]["id"]
        tool = kw["json"]["params"]["name"]
        if tool == "get_current_user_profile":
            return _profile_ok(req_id=rid)
        return _conv_info_ok(single_chat=True, req_id=rid)

    monkeypatch.setattr("requests.post", post_single_chat)
    res_dm = fetch_group_detail_mcp(
        principal=ACTOR, settings=SETTINGS, access_token="tok-1",
        conversation_id="cid-1", grant_is_current=lambda: True,
    )
    assert res_dm.status == "unavailable"


def test_fetch_group_detail_marks_partial_on_stalled_cursor_and_denies_on_revoke(monkeypatch):
    monkeypatch.setattr("requests.get", lambda url, **kw: _admission_ok())

    def post_stalled(url, **kw):
        rid = kw["json"]["id"]
        tool = kw["json"]["params"]["name"]
        if tool == "get_current_user_profile":
            return _profile_ok(req_id=rid)
        if tool == MCP_TOOL_CONVERSATION_INFO:
            return _conv_info_ok(member_count=5, req_id=rid)
        return _mcp_resp(
            {"success": True, "result": {"hasMore": True, "nextCursor": "0", "list": [_member_row("oid-self", "本人", 1, "群主")]}},
            req_id=rid,
        )

    monkeypatch.setattr("requests.post", post_stalled)
    res = fetch_group_detail_mcp(
        principal=ACTOR, settings=SETTINGS, access_token="tok-1",
        conversation_id="cid-1", grant_is_current=lambda: True,
    )
    assert res.status == "partial" and res.members_complete is False

    # Revoke midway after conversation info
    checks = iter([True, True, True, True, False])
    revoked = fetch_group_detail_mcp(
        principal=ACTOR, settings=SETTINGS, access_token="tok-1",
        conversation_id="cid-1", grant_is_current=lambda: next(checks, False),
    )
    assert revoked.status == "denied"


def test_resolve_group_member_staff_maps_excludes_self_and_guards_limits(monkeypatch):
    monkeypatch.setattr("requests.get", lambda url, **kw: _admission_ok())

    def post_ok(url, **kw):
        rid = kw["json"]["id"]
        tool = kw["json"]["params"]["name"]
        args = kw["json"]["params"]["arguments"]
        if tool == "get_current_user_profile":
            return _profile_ok(req_id=rid)
        if tool == MCP_TOOL_CONVERSATION_INFO:
            return _conv_info_ok(member_count=3, req_id=rid)
        if tool == MCP_TOOL_GROUP_MEMBERS:
            return _mcp_resp(
                {
                    "success": True,
                    "result": {
                        "hasMore": False,
                        "list": [
                            _member_row("oid-self", "测试本人", 1, "群主"),
                            _member_row("oid-b", "同事乙"),
                            _member_row("oid-c", "同事丙"),
                        ],
                    },
                },
                req_id=rid,
            )
        if tool == MCP_TOOL_USER_ID_BY_OPEN_ID:
            assert url == DEFAULT_CONTACT_MCP_URL
            mapping = {"oid-b": "staff-b", "oid-c": "staff-c"}
            return _mcp_resp({"success": True, "user_id": mapping[args["open_dingtalk_id"]]}, req_id=rid)
        if tool == "get_user_info_by_user_ids":
            assert args == {"user_id_list": ["staff-b", "staff-c"]}
            return _mcp_resp(
                {
                    "success": True,
                    "result": [
                        {"orgEmployeeModel": {"corpId": "T", "userId": "staff-b", "orgUserName": "同事乙", "depts": [{"deptName": "研发部"}]}},
                        {"orgEmployeeModel": {"corpId": "T", "userId": "staff-c", "orgUserName": "同事丙", "depts": [{"deptName": "产品部"}]}},
                    ],
                },
                req_id=rid,
            )
        raise AssertionError(f"unexpected {tool}")

    monkeypatch.setattr("requests.post", post_ok)
    res = resolve_group_member_staff_mcp(
        principal=ACTOR, settings=SETTINGS, access_token="tok-1",
        conversation_id="cid-1", grant_is_current=lambda: True,
    )
    assert res.status == "ok"
    assert res.resolved_staff == (
        {"staff_id": "staff-b", "name": "同事乙", "hint": "研发部"},
        {"staff_id": "staff-c", "name": "同事丙", "hint": "产品部"},
    )

    # Exceeds max_attendees -> refuses without calling contact mapping
    contact_called = []

    def post_too_many(url, **kw):
        rid = kw["json"]["id"]
        tool = kw["json"]["params"]["name"]
        if tool == MCP_TOOL_USER_ID_BY_OPEN_ID:
            contact_called.append(tool)
        if tool == "get_current_user_profile":
            return _profile_ok(req_id=rid)
        if tool == MCP_TOOL_CONVERSATION_INFO:
            return _conv_info_ok(member_count=13, req_id=rid)
        if tool == MCP_TOOL_GROUP_MEMBERS:
            rows = [_member_row("oid-self", "本人", 1, "群主")] + [
                _member_row(f"oid-{i}", f"成员{i}") for i in range(12)
            ]
            return _mcp_resp({"success": True, "result": {"hasMore": False, "list": rows}}, req_id=rid)
        raise AssertionError(tool)

    monkeypatch.setattr("requests.post", post_too_many)
    too_many = resolve_group_member_staff_mcp(
        principal=ACTOR, settings=SETTINGS, access_token="tok-1",
        conversation_id="cid-1", grant_is_current=lambda: True, max_attendees=10,
    )
    assert too_many.status == "too_many_members" and too_many.total_other_members == 12
    assert not contact_called

    # Unresolved member -> refuses to silently drop
    def post_unresolved(url, **kw):
        rid = kw["json"]["id"]
        tool = kw["json"]["params"]["name"]
        if tool == "get_current_user_profile":
            return _profile_ok(req_id=rid)
        if tool == MCP_TOOL_CONVERSATION_INFO:
            return _conv_info_ok(member_count=2, req_id=rid)
        if tool == MCP_TOOL_GROUP_MEMBERS:
            return _mcp_resp(
                {"success": True, "result": {"hasMore": False, "list": [_member_row("oid-self", "本人"), _member_row("oid-ext", "外部嘉宾")]}},
                req_id=rid,
            )
        if tool == MCP_TOOL_USER_ID_BY_OPEN_ID:
            return _mcp_resp({"success": False, "errorCode": "NOT_FOUND"}, req_id=rid, is_error=True)
        raise AssertionError(tool)

    monkeypatch.setattr("requests.post", post_unresolved)
    unres = resolve_group_member_staff_mcp(
        principal=ACTOR, settings=SETTINGS, access_token="tok-1",
        conversation_id="cid-1", grant_is_current=lambda: True,
    )
    assert unres.status == "unresolved_members" and unres.unresolved_names == ("外部嘉宾",)


def test_planner_and_loop_expose_group_detail_and_group_meeting_without_bloating_surface(monkeypatch):
    planner = ChatPlanner("https://api.example.test/v1/chat/completions", "test-model", "test-key")

    # 1. search_visible_groups with include_details=True routes to GROUP_DETAIL_TOOL
    monkeypatch.setattr("requests.post", Mock(return_value=streamed(Mock(status_code=200, json=lambda: {
        "choices": [{
            "finish_reason": "tool_calls",
            "message": {"tool_calls": [{
                "type": "function",
                "function": {"name": "search_visible_groups", "arguments": '{"name":"测试评审群","include_details":true}'},
            }]},
        }],
    }))))
    p_detail = planner.plan_tool("测试评审群有哪些人", group_search_enabled=True, group_messages_enabled=True)
    assert p_detail.tool_id == GROUP_DETAIL_TOOL and p_detail.group_query == "测试评审群"

    # 2. propose_my_calendar_event accepts attendee_group_name
    monkeypatch.setattr("requests.post", Mock(return_value=streamed(Mock(status_code=200, json=lambda: {
        "choices": [{
            "finish_reason": "tool_calls",
            "message": {"tool_calls": [{
                "type": "function",
                "function": {
                    "name": "propose_my_calendar_event",
                    "arguments": json.dumps({
                        "summary": "评审会",
                        "is_all_day": False,
                        "start_at": "2026-12-10T15:00:00+08:00",
                        "end_at": "2026-12-10T16:00:00+08:00",
                        "attendee_group_name": "测试评审群",
                    }, ensure_ascii=False),
                },
            }]},
        }],
    }))))
    p_meet = planner.plan_tool(
        "明天下午3点给测试评审群的所有人拉个评审会",
        calendar_write_enabled=True, meeting_invite_enabled=True,
        group_messages_enabled=True, form_card_enabled=True,
        today=date(2026, 12, 9),
    )
    assert p_meet.tool_id == CALENDAR_PROPOSE_TOOL
    assert p_meet.calendar_attendee_group_name == "测试评审群"
    assert p_meet.calendar_request is not None

    # 3. extract_meeting_request parses group meeting question without needing attendee_names
    monkeypatch.setattr("requests.post", Mock(return_value=streamed(Mock(status_code=200, json=lambda: {
        "choices": [{
            "finish_reason": "tool_calls",
            "message": {"tool_calls": [{
                "type": "function",
                "function": {
                    "name": "propose_my_calendar_event",
                    "arguments": json.dumps({
                        "summary": "交流会",
                        "is_all_day": False,
                        "start_at": "2026-12-10T15:00:00+08:00",
                        "end_at": "2026-12-10T16:00:00+08:00",
                    }, ensure_ascii=False),
                },
            }]},
        }],
    }))))
    extracted = planner.extract_meeting_request("明天给群里所有人拉个会，下午3点，交流会", today=date(2026, 12, 9))
    assert extracted is not None and "交流会" in extracted


@pytest.mark.parametrize("text", [
    "帮我把整个群里的人拉会，明天下午3点",
    "明天下午3点拉大家开个会",
    "约全群成员周五上午10点开会",
])
def test_group_intent_passes_whole_group_meeting_phrases_to_layer2_router(text):
    req = parse_group_request(text, {}, "cid-group")
    assert req.action == "route" and req.group == "cid-group" and req.question == text


def test_format_group_detail_reply_hides_internal_ids_and_marks_partial():
    info = GroupInfo(
        open_conversation_id="cid-secret-123",
        corp_id="corp-secret",
        title="项目评审群",
        member_count=3,
        owner_nick="测试本人",
        create_at="2026-12-01 10:00:00",
    )
    outcome = GroupDetailOutcome(
        status="partial",
        group_name="项目评审群",
        info=info,
        members=(
            GroupMember("oid-secret-1", "测试本人", role_type=1, role_desc="群主", is_self=True),
            GroupMember("oid-secret-2", "同事乙", role_type=3, role_desc="普通成员", is_self=False),
        ),
        members_complete=False,
    )
    rendered = format_group_detail_reply(outcome, authorized=True)
    assert "项目评审群" in rendered and "群主：测试本人" in rendered
    assert "测试本人（群主 · 本人）" in rendered and "同事乙" in rendered
    assert "未完整获取" in rendered
    assert "cid-secret-123" not in rendered and "oid-secret-1" not in rendered and "corp-secret" not in rendered
