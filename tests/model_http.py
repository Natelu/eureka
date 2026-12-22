"""Adapt existing model JSON fixtures to the streamed HTTP response interface."""
import json


def streamed(response):
    response.headers = {}
    response.iter_content.side_effect = lambda **_: iter([json.dumps(response.json()).encode()])
    return response


def single_read_review(payload, kinds):
    """Finish one verified read only. Initial requests still need a tool selection."""
    content = payload["messages"][1]["content"]
    if not content.lstrip().startswith("{"):
        return None
    obs = json.loads(content).get("observations", {})
    if "goal_items" not in obs:
        return None
    assert obs["goal_evidence"]["1"] in kinds
    assert obs["goal_items"] == {"R1": {"step": "1", "kind": obs["goal_evidence"]["1"]}}
    return {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"completed": ["R1"], "remaining": []}),
    }}]}


def lookup_planner(tool, arguments, kind):
    """Use real planner parsing and checkpoint validation with a synthetic model transport."""
    from eureka.agent.planner import ChatPlanner

    class LookupPlanner(ChatPlanner):
        def _request_selection(self, question, system_prompt, tools, *, phase="initial", session=None):
            if phase == "unified_agent_step":
                review = single_read_review({"messages": [{}, {"content": question}]}, {kind})
                assert review
                return review
            assert phase != "unified_agent_step" and tool.name in {item.name for item in tools}
            return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function", "function": {"name": tool.name, "arguments": json.dumps(arguments)},
            }]}}]}

    return LookupPlanner("https://model.invalid/v1/chat/completions", "fixture", "fixture")


def goal_review(payload, *, kinds=None):
    """Return a completion review once every server-issued goal item has evidence."""
    content = payload["messages"][1]["content"]
    if not content.lstrip().startswith("{"):
        return None
    obs = json.loads(content).get("observations", {})
    items = obs.get("goal_items")
    if not items or any(item.get("step") is None for item in items.values()):
        return None
    if kinds is not None and not any(item.get("kind") in kinds for item in items.values()):
        return None
    return {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"completed": list(items), "remaining": []}),
    }}]}
