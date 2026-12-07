"""C06 contract, tool gating, scope and pagination tests."""
import json
from unittest.mock import Mock

import pytest
import requests

from eureka.agent.planner import ChatPlanner, PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_groups import (
    DwsGroupMcpSource, GROUP_PAGE_BUDGET, GROUP_PAGE_SIZE, MCP_TOOL_SEARCH_GROUPS,
)
from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings, SERVER_IM
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tools.group_tools import GROUP_SEARCH
from eureka.workplace.entities import resolve_entities
from eureka.workplace.query import parse_query


ACTOR = Principal("T", "I", "A")
QUERY = parse_query({"kind": "group", "name": "测试评审群"})


def group(ref, *, title="测试评审群", corp="T", count=3):
    return {"openConversationId": ref, "title": title, "corpId": corp, "memberCount": count}


def page(rows, *, has_more=False, next_cursor=None):
    result = {"groups": rows, "hasMore": has_more, "nextCursor": next_cursor}
    return "ok", [{"result": result}, result]


def source_for(monkeypatch, *responses, current=lambda: True, identity="verified", enabled=True):
    settings = DwsMcpSettings(StreamBinding("T", "I", "robot"), frozenset({"A"}), group_search_enabled=enabled)
    client = Mock()
    client.check_cli_admission.return_value = "allowed"
    client.verify_self_identity.return_value = identity
    client.call_tool.side_effect = responses
    monkeypatch.setattr("eureka.integrations.dingtalk.dws_groups.DwsMcpClient", lambda _: client)
    return DwsGroupMcpSource(ACTOR, settings, "token-A", current), client


def test_group_search_paginates_with_original_actor_and_filters_foreign_group(monkeypatch):
    first = group("cid-a")
    source, client = source_for(
        monkeypatch, page([first, group("foreign", corp="other")], has_more=True, next_cursor="cursor-2"),
        page([first, group("cid-b", count=8)]),
    )
    outcome = resolve_entities(source, ACTOR, QUERY, page_budget=GROUP_PAGE_BUDGET)
    assert outcome.status == "clarify"
    assert [(item.ref, item.hint) for item in outcome.candidates] == [("cid-a", "3 人"), ("cid-b", "8 人")]
    client.verify_self_identity.assert_called_once_with(ACTOR, "token-A")
    assert [call.args for call in client.call_tool.call_args_list] == [
        (SERVER_IM, MCP_TOOL_SEARCH_GROUPS,
         {"keyword": QUERY.name, "limit": GROUP_PAGE_SIZE, "cursor": cursor, "groupType": "INTERNAL"}, "token-A")
        for cursor in ("0", "cursor-2")
    ]


@pytest.mark.parametrize(("responses", "status", "refs"), [
    ([page([])], "no_match", []),
    ([page([group("cid-a")])], "resolved", ["cid-a"]),
    ([page([group("hidden", corp=None)])], "partial", []),
    ([page([group("cid-a")], has_more=True)], "partial", ["cid-a"]),
    ([page([group(f"cid-{i}") for i in range(GROUP_PAGE_SIZE)])], "partial",
     [f"cid-{i}" for i in range(GROUP_PAGE_SIZE)]),
    ([page([group("cid-a")], has_more=True, next_cursor="page2"), ("unavailable", None)],
     "partial", ["cid-a"]),
    ([page([group("cid-a")], has_more=True, next_cursor="page2"), ("denied", None)], "denied", []),
    ([("ok", [{"result": "unrecognized"}])], "unavailable", []),
])
def test_group_search_preserves_empty_partial_and_denied_states(monkeypatch, responses, status, refs):
    source, _ = source_for(monkeypatch, *responses)
    outcome = resolve_entities(source, ACTOR, QUERY, page_budget=GROUP_PAGE_BUDGET)
    assert (outcome.status, [item.ref for item in outcome.candidates]) == (status, refs)


def test_group_search_denies_wrong_installation_user_disabled_or_midflight_revocation(monkeypatch):
    source, client = source_for(monkeypatch)
    for principal in (Principal("T", "other", "A"), Principal("T", "I", "B")):
        assert resolve_entities(source, principal, QUERY).status == "denied"
    client.check_cli_admission.assert_not_called()
    source, client = source_for(monkeypatch, enabled=False)
    assert source.settings.server_url(SERVER_IM) is None
    assert resolve_entities(source, ACTOR, QUERY).status == "denied"
    client.check_cli_admission.assert_not_called()
    source, client = source_for(monkeypatch, identity="denied")
    assert resolve_entities(source, ACTOR, QUERY).status == "denied"
    client.call_tool.assert_not_called()
    active = iter([True, True, True, False])
    source, _ = source_for(monkeypatch, page([group("cid-a")]), current=lambda: next(active))
    assert resolve_entities(source, ACTOR, QUERY).status == "denied"


def test_planner_exposes_group_lookup_only_when_enabled_and_validates_args(monkeypatch):
    def respond(*_, json=None, **kwargs):
        assert (GROUP_SEARCH.name in {tool["function"]["name"] for tool in json["tools"]}) == enabled
        return Mock(status_code=200, json=lambda: {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": GROUP_SEARCH.name, "arguments": args},
        }]}}]})

    monkeypatch.setattr(requests, "post", respond)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    args = json.dumps({"name": QUERY.name})
    enabled = False
    with pytest.raises(PlanningFailed):
        planner.plan_tool("帮我找测试评审群")
    enabled = True
    proposal = planner.plan_tool("帮我找测试评审群", group_search_enabled=True)
    assert (proposal.tool_id, proposal.group_query) == (GROUP_SEARCH.tool_id, QUERY.name)
    args = json.dumps({"name": QUERY.name, "corpId": "foreign"})
    with pytest.raises(PlanningFailed):
        planner.plan_tool("帮我找测试评审群", group_search_enabled=True)
