"""Private video meeting contracts and verified DingTalk join-link extraction."""
from dataclasses import replace
import re

from eureka.tools.calendar_tools import CALENDAR_RANGE
from eureka.tools.proposals import ModelTool, ToolProposal

VIDEO_LIST_ID = "workplace.video_meetings.list"
VIDEO_JOIN_ID = "workplace.video_meetings.join_info"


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
    "List DingTalk video meetings on the employee's own primary calendar for an inclusive Beijing date range (up to 14 days).",
    CALENDAR_RANGE.parameters,
    _parse_video_dates,
)

VIDEO_JOIN = ModelTool(
    "get_my_video_meeting_join_info",
    VIDEO_JOIN_ID,
    "Read verified DingTalk conference ID and join link for a displayed video meeting by its 1-based position (or context_ref). Does not join or invite anyone.",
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


def join_information(body):
    """Extract only verified DingTalk onlineMeetingInfo; never parse titles/descriptions/locations."""
    if not isinstance(body, dict):
        return None
    info = body.get("onlineMeetingInfo")
    if not isinstance(info, dict) or info.get("type") != "dingtalk":
        return None
    code = info.get("conferenceId")
    url = info.get("url")
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", code):
        code = ""
    return {"conference_id": code, "url": _verified_join_url(url, code)}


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
        return "该日程未返回钉钉视频会议信息，请在钉钉日历查看原日程。"
    header = f"钉钉视频会议（{detail['time']}）" if detail.get("time") else "钉钉视频会议"
    lines = [header]
    if detail.get("title"):
        lines.append(f"主题：{detail['title']}")
    if info.get("conference_id"):
        lines.append(f"会议 ID：{info['conference_id']}")
    if info.get("url"):
        lines.append(f"入会链接：{info['url']}")
    else:
        lines.append("未取得可核验的入会链接，请从钉钉日历打开原日程。")
    return "\n".join(lines)
