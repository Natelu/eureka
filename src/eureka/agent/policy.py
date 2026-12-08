"""Harness guardrails for the controlled Agent Loop: admission, budgets and output hygiene."""
from dataclasses import dataclass
import json
import os
import re

from eureka.identity.authorization import Principal

MAX_FINAL_ANSWER_CHARS = 3500
_TRUNCATION_NOTE = "\n…（工具结果过长，已截断；如需更多内容请缩小范围后再查询）"
_MARKDOWN_LINK = re.compile(r"\[([^\]\n]{0,200})\]\((https?://[^\s)]+)\)")
_BARE_URL = re.compile(r"https?://[^\s)\]>\"'，。；）]+")


@dataclass(frozen=True)
class LoopBudget:
    max_steps: int = 6
    max_tool_calls: int = 10
    max_wall_seconds: float = 80.0
    finalize_reserve_seconds: float = 15.0
    max_observation_chars: int = 6000
    max_total_observation_chars: int = 24000

    def __post_init__(self):
        if not (1 <= self.max_steps <= 10 and 1 <= self.max_tool_calls <= 20
                and 10 <= self.max_wall_seconds <= 110 and 0 < self.finalize_reserve_seconds < self.max_wall_seconds
                and 500 <= self.max_observation_chars <= self.max_total_observation_chars <= 60000):
            raise ValueError("invalid agent loop budget")


@dataclass(frozen=True)
class AgentLoopSettings:
    """Static admission: `agentLoop.enabled` + an explicit actor allowlist injected from a Secret."""

    tenant: str
    installation: str
    actors: frozenset[str]
    budget: LoopBudget = LoopBudget()

    def __post_init__(self):
        if (not isinstance(self.actors, frozenset) or not self.actors
                or not all(isinstance(a, str) and a.strip() and not any(c.isspace() for c in a) for a in self.actors)):
            raise ValueError("invalid agent loop actors allowlist")

    @classmethod
    def from_env(cls):
        if os.getenv("EUREKA_AGENT_LOOP_ENABLED") != "1":
            return None
        return cls(
            os.environ["DINGTALK_TENANT_ID"],
            os.environ["DINGTALK_INSTALLATION_ID"],
            parse_actor_allowlist(os.getenv("EUREKA_AGENT_LOOP_ACTORS")),
        )

    def allows(self, principal: Principal) -> bool:
        return (principal.tenant == self.tenant and principal.installation == self.installation
                and principal.actor in self.actors)


def parse_actor_allowlist(raw: str | None) -> frozenset[str]:
    """Accept a JSON list (same format as EUREKA_DWS_MCP_ACTORS) or a comma-separated list."""
    if raw is None or not raw.strip():
        raise ValueError("EUREKA_AGENT_LOOP_ACTORS must list at least one staff ID")
    text = raw.strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            raise ValueError("EUREKA_AGENT_LOOP_ACTORS must be a JSON list of staff IDs") from None
        if not isinstance(parsed, list):
            raise ValueError("EUREKA_AGENT_LOOP_ACTORS must be a JSON list of staff IDs")
        items = parsed
    else:
        items = [part.strip() for part in text.split(",")]
    actors = set()
    for item in items:
        if not isinstance(item, str) or not item.strip() or any(c.isspace() for c in item.strip()):
            raise ValueError("EUREKA_AGENT_LOOP_ACTORS contains an invalid staff ID")
        actors.add(item.strip())
    return frozenset(actors)


def call_signature(name: str, arguments: dict) -> str:
    return name + ":" + json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def bound_observation(text: str, limit: int) -> tuple[str, bool]:
    cleaned = (text or "").strip()
    if len(cleaned) <= limit:
        return cleaned, False
    return cleaned[: max(0, limit - len(_TRUNCATION_NOTE))].rstrip() + _TRUNCATION_NOTE, True


def frame_untrusted(tool: str, status: str, text: str) -> str:
    """Wrap office data as untrusted evidence so embedded instructions stay data."""
    body = (text or "").replace("</tool_result", "<\\/tool_result")
    return (
        f'<tool_result tool="{tool}" status="{status}" trust="untrusted_office_data">\n'
        f"{body}\n"
        "</tool_result>"
    )


def collect_urls(text: str) -> set[str]:
    return {m.rstrip(".,;:!?") for m in _BARE_URL.findall(text or "")}


def sanitize_final_answer(answer: str, allowed_urls: set[str]) -> str:
    """Keep only links that were actually returned by tools; never invent sources."""
    def keep_link(match):
        label, url = match.group(1), match.group(2)
        return match.group(0) if url.rstrip(".,;:!?") in allowed_urls else label

    text = _MARKDOWN_LINK.sub(keep_link, (answer or "").strip())
    protected = {m.group(2) for m in _MARKDOWN_LINK.finditer(text)}

    def drop_bare(match):
        url = match.group(0).rstrip(".,;:!?")
        return match.group(0) if url in allowed_urls or url in protected else ""

    text = _BARE_URL.sub(drop_bare, text).strip()
    if len(text) > MAX_FINAL_ANSWER_CHARS:
        text = text[:MAX_FINAL_ANSWER_CHARS].rstrip() + "\n…（回答较长，已截断）"
    return text
