from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call

import pytest
import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.documents import WorkspaceDocumentSource
from eureka.workplace.query import DateRange
from eureka.workplace.retrieval import SearchRequest, SearchScope, retrieve

ACTOR = Principal("tenant-a", "test-installation", "employee-a")
SCOPE = SearchScope(*ACTOR.scope[:2], "document", "workspace-a")
QUERY = SearchRequest(SCOPE, keyword="test 项目")


def source(**overrides):
    values = dict(principal=ACTOR, scope=SCOPE, operator_id="fixture-operator", access_token="fixture-user-token",
                  grant_is_current=lambda: True, can_read_document=lambda _: True)
    return WorkspaceDocumentSource(**(values | overrides))


def document(resource="doc-a", workspace="workspace-a"):
    return {"nodeBO": {"nodeId": resource, "originName": f"Original {resource}", "name": "Highlighted name",
                       "url": "https://untrusted.invalid/not-an-authorization", "lastEditTime": 1795800000000},
            "workspaceBO": {"workspaceId": workspace}}


def response(body, status=200):
    return Mock(status_code=status, json=Mock(return_value=body))


def test_workspace_request_pagination_and_document_acl(monkeypatch):
    visibility = Mock(side_effect=[True, False])
    first = response({"docs": [document()], "hasMore": True, "nextToken": "provider-cursor"})
    second = response({"docs": [document("hidden")], "hasMore": False, "nextToken": ""})
    http = Mock(side_effect=[first, second])
    monkeypatch.setattr(requests, "get", http)

    bound = source(can_read_document=visibility)
    result = retrieve(bound, ACTOR, QUERY)
    assert result.status == "ok"
    item, = result.items
    assert (item.scope, item.resource_ref, item.title, item.occurred_at) == (SCOPE, "doc-a", "Original doc-a", None)
    assert [check.args[0].resource_ref for check in visibility.call_args_list] == ["doc-a", "hidden"]
    params = {"keyword": QUERY.keyword, "maxResults": 20, "operatorId": "fixture-operator", "workspaceId": "workspace-a"}
    options = {"headers": {"x-acs-dingtalk-access-token": "fixture-user-token"}, "allow_redirects": False, "timeout": (3, 8)}
    path = "https://api.dingtalk.com/v1.0/doc/docs"
    assert http.call_args_list == [call(path, params=params, **options),
                                   call(path, params=params | {"nextToken": "provider-cursor"}, **options)]
    assert "fixture-user-token" not in repr(bound)
    assert "Original" not in repr(result)


@pytest.mark.parametrize("actor,request_scope", [
    (replace(ACTOR, actor="employee-b"), SCOPE),
    (replace(ACTOR, installation="other"), SCOPE),
    (ACTOR, replace(SCOPE, container_ref="workspace-b")),
])
def test_other_employee_installation_or_workspace_is_refused(monkeypatch, actor, request_scope):
    http = Mock()
    monkeypatch.setattr(requests, "get", http)
    bound = source()
    assert retrieve(bound, actor, replace(QUERY, scope=request_scope)).status == "denied"
    http.assert_not_called()


def test_explicit_cross_workspace_response_discards_the_entire_search(monkeypatch):
    http = Mock(side_effect=[response({"docs": [document()], "hasMore": True, "nextToken": "more"}),
                            response({"docs": [document(workspace="workspace-b")], "hasMore": False})])
    monkeypatch.setattr(requests, "get", http)
    visibility = Mock()
    result = retrieve(source(can_read_document=visibility), ACTOR, QUERY)
    assert result.status == "unavailable" and result.items == ()
    visibility.assert_not_called()


def test_revocation_between_pages_prevents_followup_request_and_release(monkeypatch):
    active = True

    def respond(*args, **kwargs):
        nonlocal active
        active = False
        return response({"docs": [document()], "hasMore": True, "nextToken": "more"})

    http = Mock(side_effect=respond)
    monkeypatch.setattr(requests, "get", http)
    result = retrieve(source(grant_is_current=lambda: active), ACTOR, QUERY)
    assert result.status == "denied" and result.items == ()
    http.assert_called_once()


def test_unknown_visibility_cannot_be_interpreted_as_empty_search(monkeypatch):
    monkeypatch.setattr(requests, "get", Mock(return_value=response({"docs": [document()], "hasMore": False})))
    result = retrieve(source(can_read_document=lambda _: None), ACTOR, QUERY)
    assert result.status == "partial" and result.items == ()


@pytest.mark.parametrize("body,status", [
    ({"docs": [], "hasMore": False}, "no_match"),
    ({"hasMore": False}, "unavailable"),
    ({"docs": [], "hasMore": "false"}, "unavailable"),
    ({"docs": [], "hasMore": True}, "unavailable"),
    ({"docs": [], "hasMore": False, "nextToken": "contradiction"}, "unavailable"),
    ({"docs": [dict(document(), workspaceBO={})], "hasMore": False}, "unavailable"),
    ({"docs": [document()] * 21, "hasMore": False}, "unavailable"),
])
def test_requires_explicit_complete_empty_page_or_valid_items(monkeypatch, body, status):
    monkeypatch.setattr(requests, "get", Mock(return_value=response(body)))
    result = retrieve(source(), ACTOR, QUERY)
    assert result.status == status and result.items == ()


@pytest.mark.parametrize("code,status", [(401, "denied"), (403, "denied"), (429, "unavailable"), (302, "unavailable")])
def test_http_failures_do_not_report_no_match(monkeypatch, code, status):
    rejected = response(None, status=code)
    monkeypatch.setattr(requests, "get", Mock(return_value=rejected))
    result = retrieve(source(), ACTOR, QUERY)
    assert result.status == status and result.items == ()
    rejected.json.assert_not_called()


def test_date_filter_is_unsupported_until_timestamp_semantics_are_verified(monkeypatch):
    http = Mock()
    monkeypatch.setattr(requests, "get", http)
    start = datetime(2026, 11, 28, tzinfo=timezone.utc)
    dated = replace(QUERY, dates=DateRange(start, start + timedelta(days=1), "UTC"))
    assert retrieve(source(), ACTOR, dated).status == "unsupported"
    http.assert_not_called()


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, {"node": {"nodeId": "doc/a", "workspaceId": "workspace-a", "permissionRole": "READER"}}, "ok"),
    (200, {"node": {"nodeId": "doc/a", "workspaceId": "workspace-a", "permissionRole": "DOWNLOADER"}}, "ok"),
    (200, {"node": {"nodeId": "doc/a", "workspaceId": "workspace-a", "permissionRole": "EDITOR"}}, "ok"),
    (200, {"node": {"nodeId": "doc/a", "workspaceId": "workspace-a", "permissionRole": "MANAGER"}}, "ok"),
    (200, {"node": {"nodeId": "doc/a", "workspaceId": "workspace-a", "permissionRole": "OWNER"}}, "ok"),
    (200, {"node": {"nodeId": "doc/a", "workspaceId": "workspace-a", "permissionRole": "NONE"}}, "no_match"),
    (200, {"node": {"nodeId": "different", "workspaceId": "workspace-a", "permissionRole": "READER"}}, "partial"),
    (200, {"node": {"nodeId": "doc/a", "workspaceId": "other", "permissionRole": "READER"}}, "partial"),
    (200, {"node": {"nodeId": "doc/a", "workspaceId": "workspace-a", "permissionRole": "undocumented"}}, "partial"),
    (403, {"code": "permissionDenied"}, "no_match"),
    (403, {"code": "Forbidden.AccessDenied.AccessTokenPermissionDenied"}, "partial"),
    (429, {}, "partial"),
])
def test_document_search_releases_only_delegated_node_read_evidence(monkeypatch, status, body, expected):
    search = response({"docs": [document("doc/a")], "hasMore": False})
    http = Mock(side_effect=[search, response(body, status)])
    monkeypatch.setattr(requests, "get", http)
    result = retrieve(source(can_read_document=None), ACTOR, QUERY)
    assert result.status == expected
    assert len(result.items) == int(expected == "ok")
    assert http.call_args_list[1] == call(
        "https://api.dingtalk.com/v2.0/wiki/nodes/doc%2Fa",
        params={"operatorId": "fixture-operator", "withPermissionRole": "true"},
        headers={"x-acs-dingtalk-access-token": "fixture-user-token"}, allow_redirects=False, timeout=(3, 8),
    )


def test_revocation_during_node_permission_check_discards_verified_title(monkeypatch):
    active = True
    def revoke_during_read():
        nonlocal active
        active = False
        return response({"node": {"nodeId": "doc-a", "workspaceId": "workspace-a", "permissionRole": "READER"}})
    search = response({"docs": [document()], "hasMore": False})
    def respond(*args, **kwargs):
        return revoke_during_read() if args[0].endswith("/doc-a") else search
    http = Mock(side_effect=respond)
    monkeypatch.setattr(requests, "get", http)
    result = retrieve(source(can_read_document=None, grant_is_current=lambda: active), ACTOR, QUERY)
    assert result.status == "denied" and result.items == ()
    assert http.call_count == 2


def test_approved_nodes_are_filtered_before_permission_lookup(monkeypatch):
    http = Mock(return_value=response({
        "docs": [document("unapproved"), document("doc-a")], "hasMore": False,
    }))
    monkeypatch.setattr(requests, "get", http)
    visibility = Mock(return_value=True)
    bound = source(can_read_document=visibility, allowed_nodes=frozenset({"doc-a"}))
    result = retrieve(bound, ACTOR, QUERY)
    assert result.status == "ok"
    assert tuple(item.resource_ref for item in result.items) == ("doc-a",)
    visibility.assert_called_once_with(result.items[0])
