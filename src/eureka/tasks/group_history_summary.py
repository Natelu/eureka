"""Read one explicitly named group's messages through the Agent workflow."""
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
import logging
import re
from time import monotonic
from uuid import UUID

from eureka.agent.planner import CALENDAR_ZONE
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.dws_messages import DEFAULT_SEARCH_DAYS, MAX_SEARCH_KEYWORD
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tasks.group_read import run_group_read
from eureka.tasks.group_messages_reply import unclassified_messages
from eureka.tasks.group_summary_model import MAX_CLASSIFIED_MESSAGES, classify_message_excerpts
from eureka.tools.gateway_messages import GroupMessagesOutcome, read_group_messages
from eureka.tools.group_tools import GROUP_MESSAGES
from eureka.workplace.entities import Candidate
from eureka.workplace.retrieval import Evidence, SearchScope

_GROUP = r"(?:「(?P<quoted>[^「」\r\n]{1,80})」|(?P<plain>[^「」\s，、。；,;]{1,79}?群))"
_DAY_COUNT = r"(?:[0-9]{1,2}|十[一二三四五六七八九]?|[一二两三四五六七八九])"
_PERIOD = (
    rf"(?P<period>今天|昨天|前天|本周|上周|最?近\s*{_DAY_COUNT}\s*天|最近|"
    r"[0-9]{4}-[0-9]{2}-[0-9]{2})"
)
_SCOPE = rf"{_GROUP}\s*(?:里|中)?\s*{_PERIOD}?\s*的?"
_SUMMARY = re.compile(
    rf"(?:请\s*)?(?:帮我\s*)?(?:总结|概括|梳理)(?:一下)?\s*"
    rf"{_SCOPE}(?:聊天记录|消息|讨论|聊了什么|讨论了什么)[。！!？?]?"
)
_QUESTION = re.compile(rf"{_SCOPE}(?:聊了什么|讨论了什么)[。！!？?]?")
_READ = re.compile(
    rf"(?:请\s*)?(?:帮我\s*)?(?:看(?:看|一下)?|读取(?:一下)?|列出|查(?:看|询|一下)?)\s*"
    rf"{_SCOPE}(?:聊天记录|历史(?:消息|记录)?|消息)[。！!？?]?"
)
_TOPIC = re.compile(
    rf"(?:请\s*)?(?:帮我\s*)?(?:搜索|搜|查找|找|查询|查)(?:一下)?\s*{_SCOPE}"
    rf"\s*(?:关于|有关)\s*(?:「(?P<quoted_term>[^「」\r\n]{{1,{MAX_SEARCH_KEYWORD}}})」"
    rf"|(?P<term>[^「」\r\n，、。；,;]{{1,{MAX_SEARCH_KEYWORD}}}?))\s*的消息[。！!？?]?"
)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GroupHistoryRequest:
    arguments: dict[str, str] = field(repr=False)
    summarize: bool
    sender: str | None = None


@dataclass(frozen=True)
class GroupHistoryOutcome:
    outcome: GroupMessagesOutcome = field(repr=False)
    credential_ref: UUID = field(repr=False)
    summarize: bool = False


def explicit_group_search(question, received_at):
    """Bind a standalone group/topic request to the literal term, including on replay."""
    match = _TOPIC.fullmatch(question.strip())
    if not match:
        return None
    keyword = (match["quoted_term"] or match["term"]).strip()
    if not keyword or not keyword.isprintable():
        raise ValueError("invalid explicit keyword")
    arguments = {"group_name": (match["quoted"] or match["plain"]).strip(), "keyword": keyword}
    if match["period"]:
        start, end = _date_range(match["period"], received_at.astimezone(CALENDAR_ZONE).date())
        arguments.update(start_date=start.isoformat(), end_date=end.isoformat())
    return arguments


_SENDER_HISTORY = re.compile(
    rf"(?:请)?(?:帮我)?(?:查一下|查询|看看|查|看)?(?P<sender>[\w·]{{2,20}}?){_PERIOD}"
    rf"在{_GROUP}(?:里|中)?(?:说了什么|发了什么|发了哪些消息|的发言)[。！!？?]?"
)


def group_history_request(question, received_at):
    """Recognize explicit group histories while leaving topic requests to search."""
    text = question.strip()
    sender = _SENDER_HISTORY.fullmatch(text)
    if sender:
        start, end = _date_range(sender["period"], received_at.astimezone(CALENDAR_ZONE).date())
        args = {"group_name": sender["quoted"] or sender["plain"],
                "start_date": start.isoformat(), "end_date": end.isoformat()}
        GROUP_MESSAGES.parse_arguments(args)
        return GroupHistoryRequest(args, False, sender["sender"])
    summary = _SUMMARY.fullmatch(text) or _QUESTION.fullmatch(text)
    match = summary or _READ.fullmatch(text)
    if match is None:
        return None
    group_name = (match["quoted"] or match["plain"]).strip()
    today = received_at.astimezone(CALENDAR_ZONE).date()
    start, end = _date_range(match["period"], today)
    arguments = {"group_name": group_name, "start_date": start.isoformat(), "end_date": end.isoformat()}
    GROUP_MESSAGES.parse_arguments(arguments)
    return GroupHistoryRequest(arguments, summarize=summary is not None)


def _date_range(period, today):
    if period in (None, "今天"):
        return today, today
    if period in ("昨天", "前天"):
        day = today - timedelta(days=1 if period == "昨天" else 2)
        return day, day
    if period in ("本周", "上周"):
        monday = today - timedelta(days=today.weekday())
        if period == "本周":
            return monday, today
        return monday - timedelta(days=7), monday - timedelta(days=1)
    if period.startswith(("最近", "近")):
        text = period.removeprefix("最").removeprefix("近").removesuffix("天").strip().replace("两", "二")
        if not text:
            count = DEFAULT_SEARCH_DAYS
        elif text.isdecimal():
            count = int(text)
        else:
            digits = "零一二三四五六七八九"
            count = (10 if text.startswith("十") else 0) + digits.index(text.removeprefix("十") or "零")
        return today - timedelta(days=count - 1), today
    day = date.fromisoformat(period)
    if day > today:
        raise ValueError("group summary cannot read future messages")
    return day, day


def _encode(outcome):
    payload = asdict(outcome)
    if outcome.date_range is not None:
        payload["date_range"] = [day.isoformat() for day in outcome.date_range]
    for item in payload["messages"]:
        if item["occurred_at"] is not None:
            item["occurred_at"] = item["occurred_at"].isoformat()
    return payload


def _decode(saved):
    if saved["date_range"] is not None:
        saved["date_range"] = tuple(date.fromisoformat(day) for day in saved["date_range"])
    saved["group_candidates"] = tuple(Candidate(**item) for item in saved["group_candidates"])
    for item in saved["messages"]:
        item["scope"] = SearchScope(**item["scope"])
        if item["occurred_at"] is not None:
            item["occurred_at"] = datetime.fromisoformat(item["occurred_at"])
    saved["messages"] = tuple(Evidence(**item) for item in saved["messages"])
    saved["summary_labels"] = tuple(tuple(entry) for entry in saved["summary_labels"])
    return GroupMessagesOutcome(**saved)


def execute_group_history(conn, lease, execution, arguments, *, oauth, dws_mcp, question_cipher,
                          expected_group_ref=None):
    proposal = GROUP_MESSAGES.parse_arguments(arguments)
    return read_group_history(conn, lease, execution, proposal, oauth=oauth, dws_mcp=dws_mcp,
                              question_cipher=question_cipher, expected_group_ref=expected_group_ref,
                              fixed_arguments=arguments)


def classify_group_history(conn, lease, execution, outcome, *, planner, question_cipher):
    if outcome.status not in {"ok", "partial"}:
        return outcome
    candidates = unclassified_messages(outcome.messages, "discussion")[-MAX_CLASSIFIED_MESSAGES:]
    if not candidates or any(item.scope != candidates[0].scope for item in candidates):
        return outcome
    labels = classify_message_excerpts(
        conn, lease, execution, planner=planner, question_cipher=question_cipher,
        group_ref=candidates[0].scope.container_ref, excerpts=((item.resource_ref, item.snippet) for item in candidates),
    )
    return replace(outcome, summary_labels=labels)


def read_group_history(conn, lease, execution, proposal, *, oauth, dws_mcp, question_cipher,
                       expected_group_ref=None, fixed_arguments=None):
    def read(selected, group_ref):
        result = _observe_history(conn, lease, execution, selected, oauth, dws_mcp, question_cipher, group_ref)
        if result.status not in {"ok", "no_match", "partial"}:
            return result
        if result.date_range != (selected.start_date, selected.end_date):
            return GroupMessagesOutcome("unavailable")
        if result.messages:
            ref = group_ref or result.messages[0].scope.container_ref
            scope = SearchScope(execution.principal.tenant, execution.principal.installation, "message", ref)
            if any(item.scope != scope for item in result.messages):
                return GroupMessagesOutcome("unavailable")
        return result

    return run_group_read(execution, GROUP_MESSAGES, proposal, read, group_ref=expected_group_ref,
                          fixed_arguments=fixed_arguments)


def _observe_history(conn, lease, execution, proposal, oauth, dws_mcp, question_cipher, expected_group_ref):
    request = [proposal.group_query, proposal.start_date.isoformat(), proposal.end_date.isoformat(), expected_group_ref]

    def observe():
        started = monotonic()
        outcome = read_group_messages(
            conn, oauth, lease, proposal.group_query, proposal.start_date, proposal.end_date,
            dws_mcp=dws_mcp, credential_ref=execution.credential_ref, expected_group_ref=expected_group_ref,
        )
        logger.info("group_history_read", extra=log_fields(
            "agent_tool_result", tool_id=GROUP_MESSAGES.tool_id, step_id=1,
            tool_call_id=f"{lease.task_id}:1", outcome=outcome.status,
            elapsed_ms=int((monotonic() - started) * 1000),
        ))
        return outcome

    def encode(outcome):
        return {"tool": GROUP_MESSAGES.tool_id, "request": request, "outcome": _encode(outcome)}

    def decode(saved):
        if (saved.get("tool"), saved.get("request")) != (GROUP_MESSAGES.tool_id, request):
            return GroupMessagesOutcome("unavailable")
        return _decode(saved["outcome"])

    if execution.checkpoint is None:
        return observe()
    return checkpoint_observation(
        conn, lease, execution.principal, question_cipher, execution.credential_ref, 1, observe,
        encode=encode, decode=decode, failed=GroupMessagesOutcome,
    )
