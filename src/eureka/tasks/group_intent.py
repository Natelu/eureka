"""Recognize the group operations whose complete scope the server can enforce."""
import json
import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
RESUME = re.compile(r"(?:/continue|继续处理)(?:\s+([a-fA-F0-9-]{36}))?")
TIME = r"(今天|昨天|最近\s*(?:[1-9]|1[0-9]|2[0-4])\s*小时)"
HISTORY = re.compile(rf"(?:帮我)?总结(?:一下)?(?:本群|这个群){TIME}(?:的)?(?:讨论|聊天|消息|内容)?")
SEARCH = re.compile(
    rf"(?:帮我)?(?:找|搜|搜索)(?:一下)?(?:本群|这个群){TIME}(?:的)?"
    rf"(?:发的|说的|提到的|聊到的)?[：:\s]*[「“\"']?([^」”\"']{{1,80}}?)[」”\"']?(?:相关消息)?"
)
SENSITIVE = re.compile(
    r"(身份证|银行账号|银行卡号|社保账号|手机号码|手机号|家庭住址|工资|薪资|薪酬|绩效|体检|病历|"
    r"个人授权|我的(?:日程|待办|文档|邮件|未读)|(?<!\d)1[3-9]\d{9}(?!\d)|"
    r"(?<!\d)\d{17}[\dXx](?!\d)|[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})", re.I,
)
QUOTE = re.compile(r"(?:帮我)?总结(?:一下)?(?:我?引用的)?(?:这条(?:消息|讨论)?|这段(?:话|讨论)?|引用(?:的)?消息)?")
WHOLE_GROUP = re.compile(
    r"(?:群里|群内|群中|这个群|当前群|本群)(?:的)?(?:所有(?:人|成员|同事)|全体(?:成员|同事)|"
    r"全部(?:成员|同事)|每个人|大家|成员|同事|人)|全群(?:成员|的人)?|"
    r"所有人|所有(?:群)?成员|全体(?:群)?成员|全部成员|全员|每个人|大家"
)
MEETING = re.compile(
    r"会议|开(?:个|一个)?会|晨会|早会|周会|例会|交流会|评审会|拉(?:个|一个)?会|约(?:个|一个)?会|"
    r"(?:创建|安排|新建|发起)日程|参会"
)


@dataclass(frozen=True)
class GroupRequest:
    action: str
    group: str
    question: str = ""
    quote: str = ""
    message_id: str = ""
    quote_group: str = ""
    start: str = ""
    end: str = ""

    def encode(self):
        return json.dumps(self.__dict__, ensure_ascii=False)

    @classmethod
    def decode(cls, data):
        return cls(**json.loads(data))


def parse_group_request(command, data, group, *, now=None):
    """Keep the public routes narrow, so any other request continues in private."""
    command = command.strip().rstrip("。！？!?")
    if not command:
        return GroupRequest("help", group)
    if len(command.encode()) > 2048:
        return GroupRequest("oversize", group)
    if SENSITIVE.search(command):
        return GroupRequest("private", group, question=command)
    quoted = _quoted_message(data)
    if QUOTE.fullmatch(command):
        if quoted is None:
            return GroupRequest("missing_quote", group)
        return GroupRequest("quote", group, quote=quoted[0], message_id=quoted[1], quote_group=quoted[2])
    history = HISTORY.fullmatch(command)
    if history is not None:
        return _timed_request("history", group, history[1], "", now)
    search = SEARCH.fullmatch(command)
    if search is not None and search[2].strip().isprintable():
        return _timed_request("search", group, search[1], search[2].strip(), now)
    if needs_group_attendee_names(command):
        return GroupRequest("group_attendees", group, question=command)
    return GroupRequest("private", group, question=command)


def needs_group_attendee_names(question):
    return bool(WHOLE_GROUP.search(question) and MEETING.search(question))


def group_attendees_prompt(question):
    example = WHOLE_GROUP.sub("【请填写参会人姓名】", question, count=1)
    return (
        "目前需要明确参会人姓名，才能为这场会议生成确认卡。\n\n"
        "请把下方占位文字换成要邀请的同事姓名，再发给我。多人用顿号分隔。\n"
        f"{example}"
    )


def _timed_request(action, group, window, question, now):
    now = (now or datetime.now(timezone.utc)).astimezone(SHANGHAI)
    midnight = datetime.combine(now.date(), time.min, SHANGHAI)
    if window == "昨天":
        start, end = midnight - timedelta(days=1), midnight
    elif window == "今天":
        start, end = midnight, now
    else:
        start = now - timedelta(hours=int(re.search(r"[0-9]+", window)[0]))
        end = now
    return GroupRequest(action, group, question, start=start.isoformat(), end=end.isoformat())


def _quoted_message(data):
    container = data.get("text") if isinstance(data.get("text"), dict) else {}
    if container.get("isReplyMsg") is not True:
        return None
    quote = container.get("repliedMsg")
    if not isinstance(quote, dict) or quote.get("msgType", "text") != "text":
        return None
    body = quote.get("content")
    if isinstance(body, str) and len(body.encode()) <= 16384:
        try:
            body = json.loads(body)
        except ValueError:
            body = None
    if isinstance(body, dict) and (body.get("isReplyMsg") or body.get("repliedMsg")):
        return None
    text = body.get("text") if isinstance(body, dict) else quote.get("text")
    text = text.strip()[:2500] if isinstance(text, str) else ""
    message_id = _identifier(quote.get("openMessageId") or quote.get("msgId"))
    group = _identifier(quote.get("openConversationId") or quote.get("conversationId"))
    return (text, message_id, group) if text or message_id else None


def _identifier(value):
    return value if isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable() else ""


def parse_resume(command):
    match = RESUME.fullmatch(command)
    if match is None:
        return None
    try:
        return (UUID(match[1]) if match[1] else None,)
    except ValueError:
        return None
