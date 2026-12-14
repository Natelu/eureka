"""Prepare a personal todo from one verified group message."""

import re
from dataclasses import replace

from eureka.agent.planner import CALENDAR_ZONE
from eureka.integrations.dingtalk.todo import serialize_todo_request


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
_POSITION = r"第\s*(?P<position>[1-9][0-9]?|十二|十一|十|[一二三四五六七八九])\s*条"
_PREVIOUS_MESSAGE = re.compile(
    r"(?:请|麻烦)?(?:帮我)?(?:把|将)\s*(?:(?:刚才|刚刚|上一条)(?:的)?(?:那条)?消息"
    rf"|(?:摘要(?:里|中)?(?:的)?\s*)?{_POSITION}(?:消息)?)\s*"
    r"(?:加到|加入|添加到|转成|转为|设为)(?:我的|我自己的|个人)?待办[。！!？?]?"
)
_CANDIDATE_CHOICE = re.compile(rf"(?:选(?:择)?\s*)?{_POSITION}(?:消息)?[。！!]?")


def _position_number(position):
    if position.isascii():
        return int(position)
    return ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二").index(position) + 1


def todo_candidate_position(question):
    match = _CANDIDATE_CHOICE.fullmatch(question.strip())
    return _position_number(match["position"]) if match else None


def previous_message_position(question):
    """Return a displayed citation number, 0 for an implicit reference, or None."""
    match = _PREVIOUS_MESSAGE.fullmatch(question.strip())
    if match is None:
        return None
    position = match["position"]
    if position is None:
        return 0
    return _position_number(position)


def message_todo_request(question):
    """Return search arguments, an empty dict for clarification, or None for other tasks."""
    text = question.strip()
    match = _REQUEST.fullmatch(text)
    if match is None:
        return {} if _INCOMPLETE_REQUEST.fullmatch(text) else None
    group = (match["quoted_group"] or match["group"]).strip()
    keyword = (match["quoted_keyword"] or match["keyword"]).strip()
    return {"group_name": group, "keyword": keyword} if group and keyword else {}


def draft_message_todo(result):
    if result.status != "ok" or not result.group_ref or len(result.hits) != 1:
        return None
    hit, = result.hits
    if not _usable_hit(hit, result.group_ref):
        return None
    return _draft_todo(result.keyword, hit.conversation_title, hit.occurred_at, hit.sender, hit.snippet)


def draft_history_todo(result, *, group_ref, message_id):
    if result.status != "ok":
        return None
    matching = tuple(item for item in result.messages
                     if item.resource_ref == message_id and item.scope.container_ref == group_ref)
    if len(matching) != 1:
        return None
    item, = matching
    if item.occurred_at is None or not _text_message(item.snippet):
        return None
    return _draft_todo(result.group_name, result.group_name, item.occurred_at, item.title or "成员", item.snippet)


def _draft_todo(topic, group, occurred_at, sender, snippet):
    timestamp = occurred_at.astimezone(CALENDAR_ZONE).strftime("%Y-%m-%d %H:%M:%S")
    return serialize_todo_request({
        "subject": f"跟进群消息：{topic}",
        "description": f"出处：{group} · {timestamp}（北京时间）· {sender}\n原文摘录：{snippet}",
    })


def todo_message_candidates(result):
    if (result.status != "ok" or not result.group_ref or not result.group_name
            or result.date_range is None or len(result.hits) < 2):
        return None
    hits = tuple(hit for hit in result.hits if _usable_hit(hit, result.group_ref))
    return replace(result, hits=hits) if hits else None


def _usable_hit(hit, group_ref):
    return hit.open_conversation_id == group_ref and not hit.single_chat and _text_message(hit.snippet)


def _text_message(snippet):
    return bool(snippet.strip()) and snippet != "[非文本消息]"
