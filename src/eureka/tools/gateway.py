"""Static delegated tool gateway facade.

Domain implementations live in sibling modules (`gateway_delegated`, `gateway_calendar`,
`gateway_documents`, `gateway_todo`) while this module keeps one stable import surface.
"""
from eureka.integrations.dingtalk.calendar_binding import resolve_own_calendar
from eureka.integrations.dingtalk.calendar_freebusy import (
    query_freebusy_dws_mcp, resolve_staff_union_ids,
)
from eureka.integrations.dingtalk.calendar_write import fetch_calendar_event_detail
from eureka.integrations.dingtalk.oauth import resolve_employee_union_id
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_calendar import (
    CALENDAR_RANGE_TOOL,
    CALENDAR_TODAY_TOOL,
    MAX_CALENDAR_DAYS,
    build_calendar_batch_create_spec,
    read_calendar_pilot,
    read_calendar_range,
    read_today_calendar,
    resolve_calendar_modification,
    run_calendar_batch_pilot,
    run_calendar_pilot,
)
from eureka.tools.gateway_contacts import (
    CONTACT_SEARCH_TOOL,
    search_org_contacts,
    search_org_contacts_dws_mcp_pilot,
)
from eureka.tools.gateway_delegated import (
    SELF_PROFILE_TOOL,
    ReadResult,
    invoke,
    resolve_active_delegated_token,
)
from eureka.tools.gateway_documents import (
    DOC_READ_TOOL,
    DOC_SEARCH_TOOL,
    DocReadOutcome,
    DocSearchOutcome,
    read_my_doc,
    read_my_doc_by_query,
    recheck_document_reply,
    search_document_pilot,
    search_my_docs,
)
from eureka.tools.gateway_groups import GROUP_SEARCH_TOOL, search_visible_groups
from eureka.tools.gateway_messages import (
    GROUP_MESSAGES_TOOL,
    MESSAGE_MGET_TOOL,
    MESSAGE_SEARCH_TOOL,
    MY_MENTIONS_TOOL,
    THREAD_REPLIES_TOOL,
    UNREAD_CHATS_TOOL,
    GroupMessagesOutcome,
    MessageMgetOutcome,
    MessageSearchOutcome,
    ThreadRepliesOutcome,
    UnreadChatsOutcome,
    fetch_messages_by_ids,
    list_unread_chats,
    read_group_messages,
    read_thread_replies,
    search_messages,
)
from eureka.tools.gateway_meeting import (
    build_confirmed_meeting_request,
    resolve_meeting_proposal,
)
from eureka.tools.gateway_todo import (
    TODO_LIST_TOOL,
    read_todo_dws_mcp_pilot,
    read_todo_list,
    read_todo_mcp_pilot,
    read_todo_pilot,
    run_todo_pilot,
)

__all__ = [
    "CALENDAR_RANGE_TOOL",
    "CALENDAR_TODAY_TOOL",
    "CONTACT_SEARCH_TOOL",
    "DOC_READ_TOOL",
    "DOC_SEARCH_TOOL",
    "DocReadOutcome",
    "DocSearchOutcome",
    "GROUP_MESSAGES_TOOL",
    "GROUP_SEARCH_TOOL",
    "GroupMessagesOutcome",
    "MAX_CALENDAR_DAYS",
    "MESSAGE_MGET_TOOL",
    "MESSAGE_SEARCH_TOOL",
    "MY_MENTIONS_TOOL",
    "MessageMgetOutcome",
    "MessageSearchOutcome",
    "ReadResult",
    "SELF_PROFILE_TOOL",
    "THREAD_REPLIES_TOOL",
    "TODO_LIST_TOOL",
    "ThreadRepliesOutcome",
    "UNREAD_CHATS_TOOL",
    "UnreadChatsOutcome",
    "build_calendar_batch_create_spec",
    "build_confirmed_meeting_request",
    "fetch_calendar_event_detail",
    "fetch_messages_by_ids",
    "invoke",
    "list_unread_chats",
    "profile_subject",
    "query_freebusy_dws_mcp",
    "read_calendar_pilot",
    "read_calendar_range",
    "read_group_messages",
    "read_my_doc",
    "read_my_doc_by_query",
    "read_thread_replies",
    "read_today_calendar",
    "read_todo_dws_mcp_pilot",
    "read_todo_list",
    "read_todo_mcp_pilot",
    "read_todo_pilot",
    "recheck_document_reply",
    "resolve_active_delegated_token",
    "resolve_calendar_modification",
    "resolve_employee_union_id",
    "resolve_meeting_proposal",
    "resolve_own_calendar",
    "resolve_staff_union_ids",
    "run_calendar_batch_pilot",
    "run_calendar_pilot",
    "run_todo_pilot",
    "search_document_pilot",
    "search_messages",
    "search_my_docs",
    "search_org_contacts",
    "search_org_contacts_dws_mcp_pilot",
    "search_visible_groups",
]
