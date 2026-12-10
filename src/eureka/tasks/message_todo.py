"""Prepare a personal todo from one verified group message."""

import json
import re

from eureka.agent.planner import CALENDAR_ZONE, parse_tool_proposal
from eureka.integrations.dingtalk.todo import serialize_todo_request
from eureka.tools.group_tools import MESSAGE_SEARCH


_REQUEST = re.compile(
    r"(?:请)?(?:把|将)「(?P<group>[^「」\r\n]{1,80})」(?:里|中)关于"
    r"「(?P<keyword>[^「」\r\n]{1,80})」的消息(?:加到|添加到|转成|转为)我的待办[。！!？?]?"
)


def message_todo_request(question):
    match = _REQUEST.fullmatch(question.strip())
    if match is None:
        return None
    return {"group_name": match["group"].strip(), "keyword": match["keyword"].strip()}


def checkpoint_message_todo_search(checkpoint, arguments):
    def select():
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": MESSAGE_SEARCH.name, "arguments": json.dumps(arguments)},
        }]}}]}

    def parse(body):
        selected = parse_tool_proposal(body, {MESSAGE_SEARCH.name: MESSAGE_SEARCH})
        expected = MESSAGE_SEARCH.parse_arguments(arguments)
        if selected != expected:
            raise ValueError("message todo search scope changed")
        return selected

    return checkpoint(select, parse)


def draft_message_todo(result):
    if result.status != "ok" or not result.group_ref or len(result.hits) != 1:
        return None
    hit, = result.hits
    if (hit.open_conversation_id != result.group_ref or hit.single_chat
            or not hit.snippet.strip() or hit.snippet == "[非文本消息]"):
        return None
    timestamp = hit.occurred_at.astimezone(CALENDAR_ZONE).strftime("%Y-%m-%d %H:%M:%S")
    return serialize_todo_request({
        "subject": f"跟进群消息：{result.keyword}",
        "description": f"出处：{hit.conversation_title} · {timestamp}（北京时间）· {hit.sender}\n原文摘录：{hit.snippet}",
    })
