"""Contact detail contract: requested-field minimization and delegated visibility."""
from unittest.mock import Mock

import pytest
import requests

from eureka.integrations.dingtalk.dws_contacts import (
    CONTACT_DETAIL_FIELDS,
    DwsContactMcpSource,
    MCP_TOOL_USER_INFO,
    resolve_contact_details,
)
from eureka.tasks.contact_read_reply import format_contact_detail_reply
from eureka.tools.profile_tools import CONTACT_DETAIL
from eureka.workplace.entities import Candidate
from test_dws_contacts import ACTOR_A, ACTOR_B, _admission_ok, _mcp_result, _profile_ok, _settings

CANDIDATE = Candidate("T", "I", "person", "person-1", "李明")
MODEL = {
    "corpId": "T",
    "orgUserId": "person-1",
    "orgUserName": "李明",
    "orgName": "测试组织",
    "depts": [{"deptId": 42, "deptName": "研发部"}],
    "orgTitle": "总监",
    "orgAuthEmail": "fixture@example.invalid",
    "orgEmail": "other@example.invalid",
    "orgUserMobile": "13800000001",
    "orgMasterUserId": "person-2",
    "orgMasterDisplayName": "张三",
    "director": "错误推断",
    "departmentLeader": "错误推断",
    "jobNumber": "private-employee-number",
}


def _source(monkeypatch, rows, *, current=lambda: True):
    monkeypatch.setattr(requests, "get", Mock(return_value=_admission_ok()))
    post = Mock(side_effect=[
        _profile_ok(),
        _mcp_result({"success": True, "result": rows}, req_id=2),
    ])
    monkeypatch.setattr(requests, "post", post)
    return DwsContactMcpSource(ACTOR_A, _settings(), "fixture-token", current), post


def test_detail_reads_only_requested_fields_and_does_not_leak_to_repr(monkeypatch):
    source, post = _source(monkeypatch, [{"orgEmployeeModel": MODEL}])
    result = resolve_contact_details(source, ACTOR_A, CANDIDATE, ("email",))
    assert result.status == "resolved"
    assert result.fields == (("email", "fixture@example.invalid"),)
    assert post.call_args_list[1].kwargs["json"]["params"] == {
        "name": MCP_TOOL_USER_INFO, "arguments": {"user_id_list": ["person-1"]},
    }
    rendered = format_contact_detail_reply(result, authorized=True)
    assert "fixture@example.invalid" in rendered
    for secret in ("fixture@example.invalid", "李明"):
        assert secret not in repr(result)
    for secret in ("13800000001", "张三", "private-employee-number", "person-1", "other@example.invalid"):
        assert secret not in rendered
    assert "fixture@example.invalid" not in format_contact_detail_reply(result, authorized=False)


def test_detail_organization_direct_manager_and_unknown_roles(monkeypatch):
    source, _ = _source(monkeypatch, [{"orgEmployeeModel": MODEL}])
    result = resolve_contact_details(source, ACTOR_A, CANDIDATE, CONTACT_DETAIL_FIELDS)
    assert dict(result.fields) == {
        "organization": "测试组织",
        "department": "研发部",
        "title": "总监",
        "email": "fixture@example.invalid",
        "mobile": "13800000001",
        "direct_manager": "张三",
        "department_leader": None,
        "director": None,
    }
    rendered = format_contact_detail_reply(result, authorized=True)
    assert "直属主管：张三" in rendered
    assert "部门负责人：当前接口暂无可核实的对应组织关系" in rendered
    assert "总监：当前接口暂无可核实的对应组织关系" in rendered


@pytest.mark.parametrize("model,status", [
    ({"orgUserId": "person-1"}, "denied"),
    (dict(MODEL, corpId="OTHER"), "denied"),
    (dict(MODEL, orgUserId="person-3"), "denied"),
    (dict(MODEL, orgUserName="其他"), "unavailable"),
])
def test_detail_refuses_hidden_cross_org_or_changed_contact(monkeypatch, model, status):
    source, _ = _source(monkeypatch, [{"orgEmployeeModel": model}])
    result = resolve_contact_details(source, ACTOR_A, CANDIDATE, ("email",))
    assert result.status == status
    assert not result.fields


def test_detail_refuses_cross_actor_and_revoked_grant(monkeypatch):
    source, post = _source(monkeypatch, [{"orgEmployeeModel": MODEL}])
    assert resolve_contact_details(source, ACTOR_B, CANDIDATE, ("email",)).status == "denied"
    post.assert_not_called()
    source, post = _source(monkeypatch, [{"orgEmployeeModel": MODEL}], current=Mock(side_effect=[True, True, True, False]))
    result = resolve_contact_details(source, ACTOR_A, CANDIDATE, ("email",))
    assert result.status == "denied"
    assert not result.fields


def test_detail_missing_or_masked_fields_and_unverified_manager(monkeypatch):
    model = dict(MODEL, orgAuthEmail="***@example.invalid", orgEmail=None,
                 orgUserMobile="138****0001", orgMasterUserId=None)
    source, _ = _source(monkeypatch, [{"orgEmployeeModel": model}])
    result = resolve_contact_details(source, ACTOR_A, CANDIDATE, ("email", "mobile", "direct_manager"))
    assert result.fields == (("email", None), ("mobile", None), ("direct_manager", None))


@pytest.mark.parametrize("args", [
    {"context_ref": "raw-employee-id", "fields": ["email"]},
    {"context_ref": "C1", "fields": []},
    {"context_ref": "C1", "fields": ["job_number"]},
    {"context_ref": "C1", "fields": ["email", "email"]},
    {"context_ref": "C1", "fields": ["email"], "employee_id": "person-1"},
])
def test_detail_parser_rejects_invalid_arguments(args):
    with pytest.raises(ValueError):
        CONTACT_DETAIL.parse_arguments(args)


def test_detail_parser_accepts_only_opaque_context_reference_and_fields():
    p = CONTACT_DETAIL.parse_arguments({"context_ref": "C1", "fields": ["email", "director"]})
    assert p.context_ref == "C1"
    assert p.contact_detail_fields == ("email", "director")


@pytest.mark.parametrize("manager,expected", [
    ({"corpId": "T", "orgUserId": "person-2", "orgUserName": "张三"}, "张三"),
    ({"corpId": "OTHER", "orgUserId": "person-2", "orgUserName": "张三"}, None),
    ({"orgUserId": "other-person", "orgUserName": "张三"}, None),
    ({"orgUserId": "person-2"}, None),
])
def test_detail_follows_only_explicit_missing_manager_name(monkeypatch, manager, expected):
    monkeypatch.setattr(requests, "get", Mock(return_value=_admission_ok()))
    post = Mock(side_effect=[
        _profile_ok(),
        _mcp_result({"result": [{"orgEmployeeModel": dict(MODEL, orgMasterDisplayName=None)}]}, req_id=2),
        _mcp_result({"result": [{"orgEmployeeModel": manager}]}, req_id=3),
    ])
    monkeypatch.setattr(requests, "post", post)
    source = DwsContactMcpSource(ACTOR_A, _settings(), "fixture-token", lambda: True)
    result = resolve_contact_details(source, ACTOR_A, CANDIDATE, ("direct_manager",))
    assert result.status == "resolved"
    assert result.fields == (("direct_manager", expected),)
    assert post.call_args_list[2].kwargs["json"]["params"] == {
        "name": MCP_TOOL_USER_INFO, "arguments": {"user_id_list": ["person-2"]},
    }
