"""Identify visible mentions of this assistant in DingTalk message text."""
import re

EUREKA_NAMES = frozenset({"eureka", "eurekalocal"})
_MENTION = r"[@＠]\s*Eureka(?:Local)?(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"
_EUREKA_MENTION = re.compile(r"(?<![A-Za-z0-9_.+\-])" + _MENTION, re.I)
_LEADING_EUREKA_MENTION = re.compile(r"^" + _MENTION + r"(?:\s*[:：])?\s*", re.I)


def mentions_eureka(text: object) -> bool:
    return isinstance(text, str) and _EUREKA_MENTION.search(text) is not None


def strip_eureka_address(text: str) -> str:
    return _LEADING_EUREKA_MENTION.sub("", text)
