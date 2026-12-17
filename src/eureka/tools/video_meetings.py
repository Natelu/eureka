"""Private video meeting contracts. No provider identifiers are accepted as input."""
from dataclasses import replace
import re

from eureka.tools.calendar_tools import CALENDAR_RANGE
from eureka.tools.office_queries import _reference_tool
from eureka.tools.proposals import ModelTool

VIDEO_LIST_ID = "workplace.video_meetings.list"


def _dates(data):
    return replace(CALENDAR_RANGE.parse_arguments(data), tool_id=VIDEO_LIST_ID)


VIDEO_LIST = ModelTool(
    "list_my_video_meetings", VIDEO_LIST_ID,
    "List identified DingTalk video meetings on the employee's own primary calendar.",
    CALENDAR_RANGE.parameters, _dates,
)
VIDEO_JOIN = _reference_tool(
    "get_my_video_meeting_join_info", "workplace.video_meetings.join_info",
    "Read entry information for a displayed meeting. Does not join or invite anyone.",
)


def join_information(body):
    """Never extract links from titles, descriptions or locations."""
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
        r"&appendCalendarId=[01]&calendarId=[0-9]{1,20}", url,
    )
    return url if native and native[1] == code else ""
