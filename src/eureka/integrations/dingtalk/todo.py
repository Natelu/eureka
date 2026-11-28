"""Candidate readback for a known, self-owned DingTalk personal todo receipt."""
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import quote

import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.reply import ORIGIN


@dataclass(frozen=True)
class TodoReadback:
    status: Literal["ok", "denied", "unavailable", "mismatch"]
    ref: str | None = field(default=None, repr=False)
    subject: str | None = field(default=None, repr=False)
    done: bool | None = None


@dataclass(frozen=True)
class OwnTodoSource:
    principal: Principal
    union_id: str = field(repr=False)
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)

    def read_back(self, actor: Principal, receipt: str, expected_subject: str) -> TodoReadback:
        """Use the trusted receipt and confirmed subject, then independently verify their binding."""
        if actor != self.principal or self.grant_is_current() is not True:
            return TodoReadback("denied")
        if (not all(_identifier(value) for value in (*actor.scope, self.union_id, receipt))
                or not isinstance(expected_subject, str) or not expected_subject.strip()
                or not isinstance(self.access_token, str) or not self.access_token.strip()):
            return TodoReadback("mismatch")
        union_id, task_id = (quote(value, safe="") for value in (self.union_id, receipt))
        try:
            response = requests.get(
                f"{ORIGIN}/v1.0/todo/users/{union_id}/tasks/{task_id}",
                headers={"x-acs-dingtalk-access-token": self.access_token}, timeout=(3, 8), allow_redirects=False,
            )
            if response.status_code in (401, 403):
                return TodoReadback("denied")
            if response.status_code != 200:
                return TodoReadback("unavailable")
            body = response.json()
        except (ValueError, requests.RequestException):
            return TodoReadback("unavailable")
        if self.grant_is_current() is not True:
            return TodoReadback("denied")
        if not isinstance(body, dict):
            return TodoReadback("unavailable")
        if (body.get("id") != receipt or body.get("subject") != expected_subject
                or body.get("creatorId") != self.union_id or body.get("executorIds") != [self.union_id]
                or body.get("participantIds") != [] or body.get("tenantId") not in (None, "", actor.tenant)
                or type(body.get("done")) is not bool):
            return TodoReadback("mismatch")
        return TodoReadback("ok", receipt, expected_subject, body["done"])


def _identifier(value):
    return (isinstance(value, str) and 0 < len(value) <= 512 and value.strip() == value
            and value not in (".", "..") and all(character.isprintable() for character in value))
