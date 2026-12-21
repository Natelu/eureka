"""Private video meeting contracts and verified DingTalk / third-party join-link extraction."""
from dataclasses import replace
import re

from eureka.tools.calendar_tools import CALENDAR_RANGE
from eureka.tools.proposals import ModelTool, ToolProposal

VIDEO_LIST_ID = "workplace.video_meetings.list"
VIDEO_JOIN_ID = "workplace.video_meetings.join_info"

# Strict HTTPS allowlist for verified third-party meeting links stored in calendar location/description.
_THIRD_PARTY_MEETING_PATTERNS = (
    ("腾讯会议", re.compile(r"https://meeting\.tencent\.com/(?:dm|s|p|j)/[A-Za-z0-9_-]{4,64}")),
    ("Zoom", re.compile(r"https://(?:[a-z0-9-]+\.)?zoom\.us/j/[0-9]{9,13}(?:\?pwd=[A-Za-z0-9._-]{1,64})?")),
    ("飞书会议", re.compile(r"https://vc\.feishu\.cn/j/[0-9]{6,15}")),
    ("Microsoft Teams", re.compile(r"https://teams\.microsoft\.com/l/meetup-join/[A-Za-z0-9%._~:/?#@!$&'()*+,;=-]{10,400}")),
)


def _parse_video_dates(data) -> ToolProposal:
    return replace(CALENDAR_RANGE.parse_arguments(data), tool_id=VIDEO_LIST_ID)


def _parse_video_join(data) -> ToolProposal:
    if not isinstance(data, dict) or set(data) != {"position"}:
        raise ValueError("unexpected video join arguments")
    pos = data["position"]
    if type(pos) is not int or not 1 <= pos <= 10:
        raise ValueError("invalid video meeting position")
    return ToolProposal(VIDEO_JOIN_ID, video_meeting_position=pos)


VIDEO_LIST = ModelTool(
    "list_my_video_meetings",
    VIDEO_LIST_ID,
    "List video meetings (DingTalk video meetings and events with verified Tencent Meeting/Zoom/Feishu/Teams links) "
    "on the employee's own primary calendar for an inclusive Beijing date range (up to 14 days).",
    CALENDAR_RANGE.parameters,
    _parse_video_dates,
)

VIDEO_JOIN = ModelTool(
    "get_my_video_meeting_join_info",
    VIDEO_JOIN_ID,
    "Read verified conference ID and join link (DingTalk or allowlisted Tencent Meeting/Zoom/Feishu/Teams) "
    "for a displayed video meeting by its 1-based position (or context_ref). Does not join or invite anyone.",
    {
        "type": "object",
        "properties": {
            "position": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10,
                "description": "1-based index of the displayed meeting in this conversation.",
            },
        },
        "required": ["position"],
        "additionalProperties": False,
    },
    _parse_video_join,
    strict=False,
)


def third_party_meeting_info(body):
    """Extract only allowlisted HTTPS meeting URLs from calendar location/description (never arbitrary links)."""
    if not isinstance(body, dict):
        return None
    texts: list[str] = []
    loc = body.get("location")
    if isinstance(loc, dict) and isinstance(loc.get("displayName"), str):
        texts.append(loc["displayName"])
    elif isinstance(loc, str):
        texts.append(loc)
    desc = body.get("description")
    if isinstance(desc, str):
        texts.append(desc)
    for text in texts:
        for provider, pattern in _THIRD_PARTY_MEETING_PATTERNS:
            match = pattern.search(text)
            if match:
                return {"provider": provider, "conference_id": "", "url": match.group(0), "source": "calendar_field"}
    return None


def join_information(body):
    """Extract verified DingTalk onlineMeetingInfo, or an allowlisted third-party meeting link from location/description."""
    if not isinstance(body, dict):
        return None
    info = body.get("onlineMeetingInfo")
    if isinstance(info, dict) and info.get("type") == "dingtalk":
        code = info.get("conferenceId")
        url = info.get("url")
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", code):
            code = ""
        return {"conference_id": code, "url": _verified_join_url(url, code)}
    return third_party_meeting_info(body)


def _verified_join_url(url, code):
    if not isinstance(url, str):
        return ""
    if re.fullmatch(r"https://meeting\.dingtalk\.com/j/[A-Za-z0-9_-]{1,128}", url):
        return url
    # Calendar detail also returns a native DingTalk route. Pass through only
    # this exact action and parameter set, bound to the same conference.
    native = re.fullmatch(
        r"dingtalk://dingtalkclient/page/videoConfFromCalendar\?confId=([A-Za-z0-9_-]{1,80})"
        r"&appendCalendarId=[01]&calendarId=[0-9]{1,20}",
        url,
    )
    return url if native and native[1] == code else ""


def format_join_info(detail: dict) -> str:
    status = detail.get("status")
    if status == "denied":
        return "视频会议入会信息读取缺少有效授权，请检查权限或发送 /authorize。"
    if status != "ok":
        return "暂时无法读取该视频会议的入会信息，请稍后重试或直接在钉钉日历查看原日程。"
    info = detail.get("join")
    if info is None:
        return "该日程未返回视频会议信息，请在钉钉日历查看原日程。"
    provider = info.get("provider") or "钉钉视频会议"
    header = f"{provider}（{detail['time']}）" if detail.get("time") else provider
    lines = [header]
    if detail.get("title"):
        lines.append(f"主题：{detail['title']}")
    if info.get("conference_id"):
        lines.append(f"会议 ID：{info['conference_id']}")
    if info.get("url"):
        lines.append(f"入会链接：{info['url']}")
    else:
        lines.append("未取得可核验的入会链接，请从钉钉日历打开原日程。")
    if info.get("source") == "calendar_field":
        lines.append("来源：日程地点/备注中的会议链接")
    return "\n".join(lines)
