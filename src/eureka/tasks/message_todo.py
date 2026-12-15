"""Prepare a personal todo from one verified group message."""

from dataclasses import replace

from eureka.agent.planner import CALENDAR_ZONE
from eureka.integrations.dingtalk.todo import serialize_todo_request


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
