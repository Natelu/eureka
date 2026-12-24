"""Describe private read results independently of their delivery channel."""
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from uuid import UUID

from eureka.agent.session import DocumentQuery, ReadTurn
from eureka.tasks.ai_card_stream import query_summary
from eureka.integrations.dingtalk.reply import PROFILE_REPLIES
from eureka.tasks.calendar_read_reply import TEMPLATE as CALENDAR_REPLY, format_calendar_reply
from eureka.tasks.contact_read_reply import TEMPLATE as CONTACT_REPLY, format_contact_detail_reply, format_contact_reply
from eureka.tasks.doc_read_reply import MAX_DISPLAYED_DOCS, format_doc_read_card_reply, format_doc_read_reply, format_doc_search_reply
from eureka.tasks.group_messages_reply import (
    format_group_messages_reply, format_message_search_reply, format_unread_chats_reply, group_card_summary,
)
from eureka.tasks.group_read_reply import TEMPLATE as GROUP_REPLY, format_group_detail_reply, format_group_reply
from eureka.tasks.profile_check import profile_reply_template
from eureka.tasks.todo_read_reply import TEMPLATE as TODO_REPLY, format_todo_reply

_QUERY_OK = frozenset({"ok", "no_match", "partial"})
_LOOKUP_OK = frozenset({"resolved", "clarify", "no_match", "partial"})
_GROUP_DETAIL_OK = frozenset({"ok", "partial", "clarify_group", "group_partial", "group_not_found"})
_GROUP_MESSAGE_OK = _GROUP_DETAIL_OK | {"no_match"}
_DOC_READ_OK = _QUERY_OK | {"clarify", "unsupported_type", "file_too_large", "empty_text", "not_found"}


@dataclass(frozen=True)
class ReadOutcome:
    status: str
    ok_statuses: frozenset[str]
    credential_ref: UUID | None = field(repr=False)
    template: str
    render: Callable[[bool], tuple[str, str]] = field(repr=False)

    group_kind: str | None = None
    turn: ReadTurn | None = None
    raw: object | None = field(default=None, repr=False)
    render_card_body: Callable[[bool], str] | None = field(default=None, repr=False)

    def is_authorized(self, conn, principal, cipher) -> bool:
        return (self.status in self.ok_statuses
                and self.credential_ref is not None
                and cipher.credential_is_current(conn, principal, self.credential_ref))


def _formatted(status, credential_ref, template, ok_statuses, body, summaries, *, group_kind=None, turn=None, raw=None, card_body=None):
    def render(authorized):
        success, failure = summaries
        return (success if authorized else failure), body(authorized=authorized)

    return ReadOutcome(status, ok_statuses, credential_ref, template, render, group_kind, turn, raw, card_body)


def calendar_outcome(result, credential_ref, date_range):
    subject = "视频会议" if getattr(result, "video_only", False) else "日程"
    return _formatted(result.status, credential_ref, CALENDAR_REPLY, _QUERY_OK,
                      partial(format_calendar_reply, result, date_range=date_range),
                      (query_summary(subject, result.status, True), f"{subject}查询未完成"))


def video_join_outcome(detail, credential_ref):
    from eureka.tools.video_meetings import format_join_info

    status = detail.get("status", "unavailable")
    return _formatted(
        status, credential_ref, CALENDAR_REPLY, frozenset({"ok"}),
        lambda *, authorized: format_join_info(detail if authorized else {"status": "denied"}),
        ("已查询视频会议入会信息", "视频会议入会信息查询未完成"),
    )


def todo_outcome(result, credential_ref, is_done, filter_label="", *, due_range=None):
    return _formatted(result.status, credential_ref, TODO_REPLY, _QUERY_OK,
                      partial(format_todo_reply, result, is_done=is_done,
                              due_range=due_range, filter_label=filter_label),
                      (query_summary("待办", result.status, True), "待办查询未完成"))


def contact_outcome(result, credential_ref, query_name):
    return _formatted(result.status, credential_ref, CONTACT_REPLY, _LOOKUP_OK,
                      partial(format_contact_reply, result, query_name=query_name),
                      (query_summary("通讯录", result.status, True), "通讯录查询未完成"))


def contact_detail_outcome(result, credential_ref, candidate):
    # Never put requested field values into conversation references or model projections.
    turn = (ReadTurn("contacts", summary=candidate.label,
                     references=(("C", candidate.ref, candidate.label, candidate.hint),))
            if result.status == "resolved" and candidate else None)
    return _formatted("ok" if result.status == "resolved" else result.status, credential_ref, CONTACT_REPLY, frozenset({"ok"}),
                      partial(format_contact_detail_reply, result),
                      ("已读取通讯录详情", "通讯录详情查询未完成"), turn=turn,
                      card_body=lambda authorized: format_contact_detail_reply(result, authorized=authorized))


def group_outcome(result, credential_ref, *, enabled=True):
    return _formatted(result.status, credential_ref, GROUP_REPLY, _LOOKUP_OK if enabled else frozenset(),
                      partial(format_group_reply, result, enabled=enabled),
                      (query_summary("群聊", result.status, True), "群聊查询未完成"), group_kind="directory")


def group_detail_outcome(result, credential_ref):
    label = query_summary("群", result.status, True, success="已查询群详情与成员")
    return _formatted(result.status, credential_ref, GROUP_REPLY, _GROUP_DETAIL_OK,
                      partial(format_group_detail_reply, result),
                      (label, "群详情查询未完成"), group_kind="directory", raw=result)


def group_messages_outcome(result, credential_ref):
    return _formatted(result.status, credential_ref, GROUP_REPLY, _GROUP_MESSAGE_OK,
                      partial(format_group_messages_reply, result),
                      (group_card_summary(result.status, result.messages, "已读取群历史消息"), "群历史消息读取未完成"),
                      group_kind="messages", raw=result)


def message_search_outcome(result, credential_ref):
    success, failure = (("已查询 @ 你的消息", "未完成 @ 提及查询") if result.keyword is None
                        else ("已定位相关消息", "消息搜索未完成"))
    summaries = group_card_summary(result.status, result.hits, success), failure
    return _formatted(result.status, credential_ref, GROUP_REPLY, _GROUP_MESSAGE_OK,
                      partial(format_message_search_reply, result), summaries, group_kind="messages", raw=result)


def unread_chats_outcome(result, credential_ref):
    return _formatted(result.status, credential_ref, GROUP_REPLY, frozenset({"ok", "no_match"}),
                      partial(format_unread_chats_reply, result),
                      (query_summary("未读会话", result.status, True), "未读会话查询未完成"), group_kind="messages", raw=result)


def doc_search_outcome(result, credential_ref, proposal=None):
    label = "已检索文件夹" if result.folder else "已搜索文档"
    label = query_summary("文档", result.status, True, success=label)
    if result.folder_issue:
        label = "未能定位文件夹"
    return _formatted(result.status, credential_ref, GROUP_REPLY, _QUERY_OK,
                      partial(format_doc_search_reply, result), (label, "文档搜索未完成"), group_kind="documents",
                      turn=ReadTurn(
                          "documents",
                          nodes=tuple(item.node_id for item in result.items[:MAX_DISPLAYED_DOCS])
                          if result.status == "ok" else (),
                          document_query=DocumentQuery(
                              keyword=proposal.doc_query if proposal else result.keyword,
                              folder=proposal.doc_folder if proposal else result.folder or None,
                              extensions=proposal.doc_extensions if proposal else (),
                              recent_mode=proposal.doc_recent_mode if proposal else result.recent_mode or None,
                              coverage=result.status,
                              scope_verified=not bool(result.folder_issue),
                              displayed_count=min(len(result.items), MAX_DISPLAYED_DOCS),
                              state_version=2,
                          ),
                      ), raw=result)


def doc_read_outcome(result, credential_ref):
    if result.status == "ok":
        if getattr(result, "summary", None) is not None:
            summary = "已生成文档总结"
        elif getattr(result, "summary_failed", False):
            summary = "已读取文档内容（摘要暂不可用）"
        elif result.content_keyword:
            summary = "已在文档中完成检索"
        else:
            summary = "已读取文档内容"
    elif result.status == "no_match":
        summary = "未找到匹配文档"
    elif result.status == "partial":
        summary = "文档搜索未完成"
    elif result.status == "clarify":
        summary = "请确认目标文档"
    else:
        summary = "已定位文档"
    return _formatted(result.status, credential_ref, GROUP_REPLY, _DOC_READ_OK,
                      partial(format_doc_read_reply, result), (summary, "文档读取未完成"), group_kind="documents",
                      turn=ReadTurn("documents", nodes=(result.doc.node_id,) if result.doc else ()), raw=result,
                      card_body=lambda authorized: format_doc_read_card_reply(result, authorized=authorized))


def notice_outcome(status, message, credential_ref, *, template):
    def render(authorized):
        # A successful notice can contain matching employee names or event titles.
        if status == "notice" and not authorized:
            return "", PROFILE_REPLIES["profile_denied_v1"]
        return "", message

    return ReadOutcome(status, frozenset({"notice"}), credential_ref, template, render)


def profile_outcome(status, credential_ref=None):
    def render(authorized):
        code = "CredentialRevoked" if status == "OK" and not authorized else status
        template = profile_reply_template(code)
        return _PROFILE_SUMMARIES[template], PROFILE_REPLIES[template]

    return ReadOutcome(status, frozenset({"OK"}), credential_ref, profile_reply_template(status), render)


_PROFILE_SUMMARIES = {
    "profile_ok_v1": "已核验个人授权",
    "profile_denied_v1": "个人授权核验未通过",
    "profile_unavailable_v1": "个人授权核验暂不可用",
}
