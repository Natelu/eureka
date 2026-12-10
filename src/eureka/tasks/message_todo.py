"""Prepare a personal todo from one verified group message."""

import json
import re

from eureka.agent.planner import CALENDAR_ZONE, parse_tool_proposal
from eureka.integrations.dingtalk.todo import serialize_todo_request
from eureka.tools.group_tools import MESSAGE_SEARCH
from eureka.tools.registry import admitted_tools


_REQUEST = re.compile(
    r"(?:请|麻烦)?(?:帮我)?(?:把|将)\s*"
    r"(?:「(?P<quoted_group>[^「」\r\n]{1,80})」|(?P<group>[^「」\s，、。；,;]{1,79}群))"
    r"\s*(?:里|中)?(?:的)?(?:关于|有关)\s*"
    r"(?:「(?P<quoted_keyword>[^「」\r\n]{1,80})」|(?P<keyword>[^「」\r\n，、。；,;]{1,80}?))"
    r"\s*的消息\s*(?:加到|加入|添加到|转成|转为|设为)(?:我的|我自己的|个人)待办[。！!？?]?"
)
_INCOMPLETE_REQUEST = re.compile(
    r"(?:请|麻烦)?(?:帮我)?(?:把|将)[^。；\r\n]{0,180}消息\s*"
    r"(?:加到|加入|添加到|转成|转为|设为)(?:我的|我自己的|个人)待办[。！!？?]?"
)
_PREVIOUS_MESSAGE = re.compile(
    r"(?:请|麻烦)?(?:帮我)?(?:把|将)(?:(?:刚才|刚刚|上一条)(?:的)?(?:那条)?"
    r"|第\s*(?P<position>[1-9][0-9]?|十二|十一|十|[一二三四五六七八九])\s*条)消息\s*"
    r"(?:加到|加入|添加到|转成|转为|设为)(?:我的|我自己的|个人)待办[。！!？?]?"
)


def previous_message_position(question):
    """Return a displayed citation number, 0 for an implicit reference, or None."""
    match = _PREVIOUS_MESSAGE.fullmatch(question.strip())
    if match is None:
        return None
    position = match["position"]
    if position is None:
        return 0
    if position.isascii():
        return int(position)
    return ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二").index(position) + 1


def message_todo_request(question):
    """Return search arguments, an empty dict for clarification, or None for other tasks."""
    text = question.strip()
    match = _REQUEST.fullmatch(text)
    if match is None:
        return {} if _INCOMPLETE_REQUEST.fullmatch(text) else None
    group = (match["quoted_group"] or match["group"]).strip()
    keyword = (match["quoted_keyword"] or match["keyword"]).strip()
    return {"group_name": group, "keyword": keyword} if group and keyword else {}


def checkpoint_message_todo_search(checkpoint, arguments):
    def select():
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": MESSAGE_SEARCH.name, "arguments": json.dumps(arguments)},
        }]}}]}

    def parse(body):
        selected = parse_tool_proposal(body, admitted_tools(MESSAGE_SEARCH))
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
