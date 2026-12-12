#!/usr/bin/env python3
"""Measure E-005 planner routing on the approved test Worker model with synthetic inputs."""
import argparse
from datetime import date
import json
from pathlib import Path
import subprocess
import sys
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from eureka.agent.planner import ChatPlanner, PlanningFailed
from eureka.agent.runtime import DecisionContext
from eureka.tasks.agent_message_search import _select_scoped_search
from eureka.tools.todo_tools import TODO_LIST
from eureka.tools.document_tools import DOCUMENT_SEARCH, REPORT_EXCERPT_CONFLICT
from eureka.tools.profile_tools import CONTACT_VERIFY_FROM_EVIDENCE
from eureka.tools.gateway import CALENDAR_RANGE_TOOL, CALENDAR_TODAY_TOOL, MESSAGE_SEARCH_TOOL, TODO_LIST_TOOL

# Sent to the already deployed Worker interpreter. Only the configured model is contacted.
_REMOTE = """
import json
import os
import sys
from time import perf_counter
from urllib.parse import urlsplit

import requests

url = os.environ["MODEL_CHAT_COMPLETIONS_URL"]
address = urlsplit(url)
if (address.scheme != "https" or not address.hostname or address.username or address.password
        or address.query or address.fragment or not address.path.endswith("/chat/completions")):
    raise SystemExit("invalid configured model endpoint")
headers = {"Authorization": "Bearer " + os.environ["MODEL_API_KEY"]}
results = {}
for name, payload in json.load(sys.stdin).items():
    payload["model"] = os.environ["MODEL_NAME"]
    started = perf_counter()
    try:
        response = requests.post(url, headers=headers, json=payload, allow_redirects=False, timeout=(3, 25))
        metric = {"http": response.status_code, "ms": round((perf_counter()-started)*1000, 2), "usage": None}
        if response.status_code == 200:
            body = response.json()
            usage = body.get("usage")
            if isinstance(usage, dict):
                metric["usage"] = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                                   if type(usage.get(k)) is int and usage[k] >= 0} or None
            metric["body"] = {"choices": [
                {"finish_reason": choice["finish_reason"], "message": {"tool_calls": [
                    {"type": call["type"], "function": call["function"]}
                    for call in choice["message"].get("tool_calls", [])
                ]}} for choice in body["choices"]
            ]}
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        metric = {"error": type(exc).__name__, "ms": round((perf_counter()-started)*1000, 2), "usage": None}
    results[name] = metric
print(json.dumps(results))
"""


class Captured(Exception):
    def __init__(self, payload):
        self.payload = payload


class ProbeResponse:
    status_code = 200

    def __init__(self, body):
        self.body = body

    headers = {}

    def iter_content(self, chunk_size):
        yield json.dumps(self.body).encode()

    def close(self):
        pass


def _capture(call):
    def capture(*_args, json, **_kwargs):
        raise Captured(json)

    with patch("requests.post", capture):
        try:
            call()
        except Captured as result:
            return result.payload
    raise RuntimeError("planner did not build a model request")


def _parse(call, result):
    body = result.get("body")
    if body is None:
        return None
    with patch("requests.post", return_value=ProbeResponse({**body, "usage": result.get("usage")})):
        try:
            return call()
        except PlanningFailed:
            return None


def _plans(day):
    planner = ChatPlanner("https://fixture.invalid/v1/chat/completions", "fixture", "fixture")
    calendar = "我今天有什么日程？"
    todo = "列我的未完成待办。"
    condition = "下午没安排的话，列出我未完成的待办。"
    review = "找试点群最近的评审结论，有不同意见就列出处。"

    def plan(question, **settings):
        return lambda: planner.plan_tool(question, today=day, calendar_enabled=True, todo_read_enabled=True,
                                         group_messages_enabled=True, **settings)

    def decision(dispatch, parse):
        return parse(dispatch())

    def read_decision(question, facts, tools, guidance=""):
        return lambda: planner.select_read_tool(
            DecisionContext(question, facts), tools, checkpoint=decision, guidance=guidance,
        )

    return {
        "calendar": plan(calendar),
        "todo": plan(todo),
        "condition_single": plan(condition),
        "condition_scoped": plan(condition, conditional_calendar=True),
        "condition_followup": lambda: planner.select_read_tool(
            DecisionContext(condition, {"afternoon_calendar": "free"}), (TODO_LIST,), checkpoint=decision,
        ),
        "review": plan(review),
        "review_reference": lambda: _select_scoped_search(
            planner, SimpleNamespace(goal=review), SimpleNamespace(keyword="评审结论"), decision, True,
        ),
        "review_empty": lambda: _select_scoped_search(
            planner, SimpleNamespace(goal=review), SimpleNamespace(keyword="评审结论"), decision, False,
        ),
        "source_stop": read_decision(
            "试点群对压测定了什么？没有正式材料就直接回答。",
            {"1.coverage": "ok", "1.message_1": "评审结论：明确通过分批压测。"},
            (DOCUMENT_SEARCH,),
        ),
        "source_document": read_decision(
            "试点群对压测定了什么？有正式材料就核实。",
            {"1.coverage": "ok", "1.message_1": "安排见《演练验收纪要》。"},
            (DOCUMENT_SEARCH,),
        ),
        "source_conflict": read_decision(
            "评审最后是两批还是三批？",
            {"left": "试点当天评审结论是两批。", "right": "同一版试点当天评审结论是三批。"},
            (REPORT_EXCERPT_CONFLICT,),
            "Only report an explicit contradiction about the same claim, subject, and period. "
            "Use exact short quotes from the supplied sides. Otherwise stop, including when uncertain.",
        ),
        "source_directory": read_decision(
            "按交接纪要说法，交接负责人的部门是什么？",
            {"2.document_excerpt": "交接负责人：合成同事（工号：FIXTURE-20）"},
            (CONTACT_VERIFY_FROM_EVIDENCE,),
        ),
    }


def _selection_expected(proposal, names, *, day, keyword=None):
    if proposal is None or proposal.tool_id not in names:
        return False
    if proposal.tool_id == CALENDAR_RANGE_TOOL:
        return proposal.start_date == proposal.end_date == day
    if proposal.tool_id == TODO_LIST_TOOL:
        return proposal.todo_is_done is False
    if proposal.tool_id == MESSAGE_SEARCH_TOOL:
        if keyword is not None:
            return proposal.message_keyword == keyword
        return proposal.group_query == "试点群" and bool(proposal.message_keyword)
    return True


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--context", required=True)
    cli.add_argument("--namespace", required=True)
    cli.add_argument("--worker", default="deploy/eureka-v2-worker")
    cli.add_argument("--date", type=date.fromisoformat, required=True)
    cli.add_argument("--only", nargs="+", choices=tuple(_plans(date(2026, 1, 1))))
    args = cli.parse_args()
    calls = {name: call for name, call in _plans(args.date).items() if not args.only or name in args.only}
    payload = {name: _capture(call) for name, call in calls.items()}
    result = subprocess.run(
        ["kubectl", "--context", args.context, "-n", args.namespace, "--request-timeout=120s",
         "exec", "-i", args.worker, "--", "/app/.venv/bin/python", "-c", _REMOTE],
        input=json.dumps(payload, ensure_ascii=False), text=True, check=True, stdout=subprocess.PIPE,
    )
    raw = json.loads(result.stdout)
    proposals = {name: _parse(call, raw[name]) for name, call in calls.items()}
    expected = {
        "calendar": {CALENDAR_TODAY_TOOL, CALENDAR_RANGE_TOOL}, "todo": {TODO_LIST_TOOL},
        "condition_single": {CALENDAR_TODAY_TOOL, CALENDAR_RANGE_TOOL},
        "condition_scoped": {CALENDAR_TODAY_TOOL, CALENDAR_RANGE_TOOL},
        "condition_followup": {TODO_LIST_TOOL},
        "source_stop": set(), "source_document": {DOCUMENT_SEARCH.tool_id},
        "source_conflict": {REPORT_EXCERPT_CONFLICT.tool_id},
        "source_directory": {CONTACT_VERIFY_FROM_EVIDENCE.tool_id},
        "review": {MESSAGE_SEARCH_TOOL}, "review_reference": {MESSAGE_SEARCH_TOOL}, "review_empty": {MESSAGE_SEARCH_TOOL},
    }
    for name, proposal in proposals.items():
        selected = _selection_expected(
            proposal, expected[name], day=args.date,
            keyword="decision-reference" if name == "review_reference" else (
                "评审" if name == "review_empty" else None
            ),
        )
        if name == "review":
            selected = selected and proposal.message_keyword == "评审结论"
        if name == "source_stop":
            selected = proposal is None and any(
                choice.get("finish_reason") == "stop" for choice in raw[name].get("body", {}).get("choices", [])
            )
        if name == "source_document":
            selected = selected and "演练验收纪要" in proposal.document_keyword
        if name == "source_conflict" and selected:
            left, right = proposal.conflicting_excerpts
            selected = left in "试点当天评审结论是两批。" and right in "同一版试点当天评审结论是三批。"
        if name == "source_directory" and selected:
            selected = proposal.contact_query == "合成同事" and proposal.contact_job_number == "FIXTURE-20"
        metric = {k: v for k, v in raw[name].items() if k != "body"}
        choices = raw[name].get("body", {}).get("choices", [])
        if len(choices) == 1:
            metric["tool_call_count"] = len(choices[0]["message"]["tool_calls"])
            finish = choices[0]["finish_reason"]
            metric["finish"] = finish if finish in {"stop", "length", "tool_calls", "content_filter"} else "other"
        if proposal is not None:
            metric["selected_tool"] = proposal.tool_id
        metric["fixture_route_matches"] = selected
        print(json.dumps({name: metric}, sort_keys=True))


if __name__ == "__main__":
    main()
