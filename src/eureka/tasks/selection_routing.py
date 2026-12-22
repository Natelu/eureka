"""Prefer an actionable, verified choice over prose; never authorize a write."""
from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import re

from eureka.tools.calendar_tools import CALENDAR_MEETING_PROPOSE
from eureka.tools.ask_user_question import ask_user_question
from eureka.tasks.calendar_request import parse_calendar_request
from eureka.workplace.entities import Candidate
from eureka.workplace.query import name_key

_ACTION_WORDS = re.compile(
    r"约|开会|会议|日程|待办|提醒|任务|发送|发给|发消息|查一下|查询|找一下|搜索|删除|修改|取消|延后|推迟|提前|总结|读一下|看一下|帮我|给我|请问|通知|联系|创建|新建|安排"
)
_ORDINAL_MAP = {"1": 1, "一": 1, "2": 2, "二": 2, "两": 2, "3": 3, "三": 3, "4": 4, "四": 4,
                "5": 5, "五": 5, "6": 6, "六": 6, "7": 7, "七": 7, "8": 8, "八": 8}
_ORDINAL_RE = re.compile(r"^(?:选|选择|要|就|是)?(?:第)?([1-8一二三四五六七八])(?:个|位|名)?(?:吧|的|那个|那位)?$")
_SELECTION_FILLER = re.compile(r"^(?:选|选择|要|就是|是|指|我说的是)?(.*?)(?:那个|那位|这个|这位|的|吧|同事)?$")


def resolve_recent_contact_disambiguation(question: str, session, principal) -> Candidate | None:
    """Resolve a pure disambiguation reply (e.g. '研发部那个', '第二个') after a multi-contact lookup."""
    if not isinstance(question, str) or session is None or not getattr(session, "turns", None):
        return None
    cleaned = re.sub(r"[\s，,。\.！!？\?~～]+", "", question)
    if not cleaned or len(cleaned) > 24 or _ACTION_WORDS.search(cleaned):
        return None
    _, latest = session.turns[0]
    if getattr(latest, "topic", None) != "contacts":
        return None
    contacts = [row for row in latest.references if len(row) >= 3 and row[0] == "C" and row[1] and row[2]]
    if len(contacts) < 2:
        return None

    def to_candidate(row) -> Candidate:
        return Candidate(
            principal.tenant, principal.installation, "person",
            row[1], row[2], row[3] if len(row) > 3 else "",
        )

    if cleaned in ("最后一个", "最后一位", "最后那个"):
        return to_candidate(contacts[-1])
    ord_match = _ORDINAL_RE.fullmatch(cleaned)
    if ord_match:
        idx = _ORDINAL_MAP.get(ord_match.group(1), 0) - 1
        return to_candidate(contacts[idx]) if 0 <= idx < len(contacts) else None

    core = _SELECTION_FILLER.sub(r"\1", cleaned).strip()
    if len(core) < 2:
        return None
    core_cf = core.casefold()
    matched = []
    for row in contacts:
        label = str(row[2]).casefold()
        hint = str(row[3] if len(row) > 3 else "").casefold()
        if not hint:
            continue
        # Match department/hint directly (e.g. '研发部' in '研发部·后端组' or '研发部张三' contains '研发部').
        hint_tokens = [tok for tok in re.split(r"[·•/|\\,\s\-—（）()]+", hint) if len(tok) >= 2]
        if core_cf in hint or any(tok in core_cf for tok in hint_tokens):
            matched.append(row)
        elif label and core_cf.endswith(label) and (dept := core_cf[:-len(label)].strip()) and dept in hint:
            matched.append(row)
    return to_candidate(matched[0]) if len(matched) == 1 else None


def latest_verified_calendar_turn(session):
    """Only the newest relevant, delivered calendar turn can be a recent write target."""
    for task, turn in getattr(session, "turns", ()):
        if turn.topic not in {"calendar", "calendar_write"}:
            continue
        if (turn.topic == "calendar_write" and len(turn.references) == 1
                and turn.references[0][0] == "E" and len(turn.dates) == 2):
            return task, turn
        return None
    return None


def contextual_capability_limit(question, session):
    """Two intentionally unsupported follow-ups; answer the limit without losing the referent."""
    if not isinstance(question, str) or not session or not session.turns:
        return None
    cleaned = re.sub(r"[\s，,。.!！?？]+", "", question)
    _, latest = session.turns[0]
    if (session.latest_is_contiguous and latest.topic == "contacts"
            and len(latest.references) == 1 and latest.references[0][0] == "C"
            and re.fullmatch(r"(?:他|她|这位(?:同事)?|那位(?:同事)?)?的?(?:办公)?(?:电话|电话号码|手机号|手机号码)(?:是)?(?:多少|什么|呢|是多少)?", cleaned)):
        row = latest.references[0]
        label = str(row[2])
        hint = str(row[3]) if len(row) > 3 else ""
        who = f"{label}（{hint}）" if hint else label
        return f"你指的是{who}。目前我能查姓名和部门，尚不能读取同事的电话号码。可在钉钉通讯录打开他的名片查看。"
    if (latest_verified_calendar_turn(session) and len(cleaned) <= 80
            and (re.match(r"^(?:这个|那场|刚才的|刚创建的)(?:视频)?会议(?:再)?(?:添加|加上|增加|补充)", cleaned)
                 or re.match(r"^再(?:加|添加|增加)(?:一个|一位|一名|个|位)(?:参会人|人员)?", cleaned))):
        return ("我知道你是想给刚才已创建的会议追加参会人。目前 Eureka 仅支持修改待确认会议草稿的参会名单，"
                "还不能向已创建的会议追加参会人。请在钉钉日历打开原会议编辑参会人；本次没有重新创建会议。")
    return None


def refers_to_recent_meeting(question):
    return isinstance(question, str) and bool(re.search(
        r"(?:刚才|刚刚|刚创建|刚建)(?:的|创建的)?(?:视频)?(?:会议|日程)", question,
    ))


def recent_calendar_reference(question, conversation):
    """A legacy previous-calendar request must not pick an old list for the just-created event."""
    if not conversation or not isinstance(question, str):
        return None
    if not refers_to_recent_meeting(question):
        return None
    latest = latest_verified_calendar_turn(conversation.session)
    if latest is None:
        return None
    task, turn = latest
    return next((key for key, ref in conversation.references().items()
                 if ref.task == task and ref.kind == "E" and ref.resource == turn.references[0][1]), None)


# Only this complete, explicit single-meeting form may bypass further model planning.
# Everything else uses the normal planner, then the verified-choice repair below.
_EXPLICIT_MEETING = re.compile(
    r"\s*(?:请\s*)?在\s*(?:(?P<year>[0-9]{4})\s*年\s*)?"
    r"(?P<month>[0-9]{1,2})\s*月\s*(?P<day>[0-9]{1,2})\s*[日号]\s*"
    r"北京时间\s*(?P<period>上午|下午|晚上)?\s*(?P<hour>[0-9]{1,2})"
    r"(?:\s*[:：]\s*(?P<minute>[0-9]{2})|\s*点(?:\s*(?P<cn_minute>[0-9]{1,2})\s*分)?)"
    r"\s*(?:和|与)\s*(?P<person>[^\r\n，,；;。]{2,40}?)\s*开\s*"
    r"(?P<duration>[0-9]{1,3})\s*分钟\s*(?:的)?\s*(?:会|会议)\s*[，,]\s*"
    r"标题\s*(?:叫|为|是)\s*「(?P<title>[^\r\n「」]{1,80})」\s*[。！!]?\s*"
)
_PERSON_FIELDS = frozenset({
    "attendee", "attendees", "attendee_names", "executor", "executors", "executor_names",
    "person", "people", "contact", "contacts", "contact_name", "sender", "sender_name",
    "selected_people",
})
_PERSON_CHOICE = re.compile(
    r"(?:哪(?:一)?位|哪(?:一)?(?:个|名)(?:同事|员工|人员|人)|哪个部门|请(?:选择|确认)要(?:邀请|查询)谁)"
)


def explicit_meeting_choice(goal, contact_query, now):
    """Return validated calendar arguments only when the user specified every field."""
    if not isinstance(goal, str) or len(goal) > 240:
        return None
    match = _EXPLICIT_MEETING.fullmatch(goal)
    if not match or (contact_query and match["person"].strip() != contact_query.strip()):
        return None
    try:
        hour = int(match["hour"])
        period = match["period"]
        if period:
            if not 1 <= hour <= 12 or (period in ("上午", "晚上") and hour == 12):
                return None
            if period in ("下午", "晚上") and hour < 12:
                hour += 12
        elif match["minute"] is None and hour <= 12:
            return None
        start = now.replace(
            year=int(match["year"] or now.year), month=int(match["month"]), day=int(match["day"]),
            hour=hour, minute=int(match["minute"] or match["cn_minute"] or 0), second=0, microsecond=0,
        )
        duration = int(match["duration"])
        if start <= now or duration < 1:
            return None
        return CALENDAR_MEETING_PROPOSE.parse_arguments({
            "summary": match["title"], "is_all_day": False,
            "start_at": start.isoformat(), "end_at": (start + timedelta(minutes=duration)).isoformat(),
            "attendee_names": [match["person"].strip()],
        })
    except (ValueError, OverflowError):
        return None


def selected_meeting_proposal(pending, reply, memory, received_at):
    """Resume a fully specified single meeting using the original, authenticated input.

    No model-generated known fields are used. The most recent user answer may
    explicitly restate the whole request; do not replay past details over a
    newer partial edit. Bind the parsed name to exactly one verified selection.
    """
    if pending.quote or pending.source_group or pending.interruption or not pending.asked:
        return None
    choices = pending.asked.selection(reply) or []
    if len(choices) != 1 or not choices[0]["ref"] or not choices[0]["ref"].startswith("C"):
        return None
    key = choices[0]["ref"]
    if key not in memory.selected_people or key not in memory.contacts:
        return None
    # The clicked contact comes from the original ACL-checked directory result.
    person_ref, person_name, _ = memory.contacts[key]
    if memory.contact_bindings().get(person_name) != [person_ref]:
        return None
    if pending.history:
        turn = pending.history[-1]
        text, asked_at = turn.get("answer"), turn.get("answered_at")
    else:
        text, asked_at = pending.goal, pending.requested_at
    try:
        at = datetime.fromisoformat(asked_at)
        if at.utcoffset() is None:
            return None
        draft = explicit_meeting_choice(text, None, at.astimezone(ZoneInfo("Asia/Shanghai")))
        if (not draft or name_key(draft.calendar_attendee_names[0]) != name_key(person_name)
                or parse_calendar_request(draft.calendar_request)["start"] <= received_at):
            return None
    except (TypeError, ValueError):
        return None
    return replace(draft, calendar_attendee_names=(person_name,))


def prefer_verified_choice(proposal, contact_choices):
    """Send one native choice first. Other missing details still belong to the original goal."""
    asked = proposal.user_questions
    if not asked:
        return proposal
    for item in asked.questions:
        refs = item["candidate_refs"]
        if (2 <= len(refs) <= 8
                and all(r[:1] in {"C", "D", "G"} and r[1:].isascii() and r[1:].isdigit() for r in refs)):
            if len(asked.questions) == 1:
                return proposal
            return replace(proposal, user_questions=replace(asked, questions=[item]))
        if (contact_choices and not refs and not item["options"]
                and ((item["parameter"] or "").casefold() in _PERSON_FIELDS
                     or item["parameter"] is None and _PERSON_CHOICE.search(item["question"]))):
            converted = ask_user_question(candidates=contact_choices).parse_arguments({
                "questions": [{"question": "通讯录中有多位匹配的同事，请选择要继续的对象。",
                               "candidate_refs": list(contact_choices)}],
            })
            return replace(converted, user_questions=replace(converted.user_questions, known=asked.known))
    return proposal
