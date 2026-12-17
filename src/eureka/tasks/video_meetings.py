"""Bind explicit, private video queries without exposing arbitrary URLs or calendar IDs."""
from datetime import date, timedelta
import re

_VIDEO = r"(?:钉钉)?(?:视频会议|线上会议|在线会议|视频会)"
_LIST = re.compile(
    r"(?:请)?(?:帮我)?(?:查询|查一下|查看|看看|列出|查)?(?:我(?:的)?)?"
    r"(?P<period>今天|明天|后天|昨天|本周|这周|下周|\d{4}-\d{2}-\d{2})"
    r"(?:我)?(?:有(?:哪些|什么|没有|几场)?|的)?"
    + _VIDEO + r"(?:安排|列表|有哪些|吗)?"
)


def video_dates(text, today):
    match = _LIST.fullmatch(text)
    if not match:
        return None
    period = match["period"]
    if period in ("本周", "这周", "下周"):
        monday = today - timedelta(days=today.weekday())
        if period == "下周":
            monday += timedelta(days=7)
        return monday, monday + timedelta(days=6)
    offsets = {"昨天": -1, "今天": 0, "明天": 1, "后天": 2}
    day = today + timedelta(days=offsets[period]) if period in offsets else date.fromisoformat(period)
    if not 2000 <= day.year <= 2100:
        raise ValueError("invalid video meeting date")
    return day, day


def format_join(detail):
    info = detail.get("join")
    if info is None:
        return "该日程未返回钉钉视频会议信息，请在钉钉日历查看原日程。"
    lines = [f"钉钉视频会议（{detail['time']}）"]
    if info["conference_id"]:
        lines.append(f"会议 ID：{info['conference_id']}")
    if info["url"]:
        lines.append(f"入会链接：{info['url']}")
    else:
        lines.append("未取得可核验的入会链接，请从钉钉日历打开原日程。")
    return "\n".join(lines)
