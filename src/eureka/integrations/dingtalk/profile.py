"""DingTalk OpenAPI self-profile adapter using a caller's delegated access token."""
from dataclasses import dataclass

import requests

from eureka.integrations.dingtalk.reply import ORIGIN

SELF_PROFILE_SCOPE = "Contact.User.Read"
SELF_PROFILE_PATH = "/v1.0/contact/users/me"


@dataclass(frozen=True)
class ProfileCheck:
    status: str
    source: str | None = None


def check_self_profile(token):
    """Return only evidence of successful access. Contact fields never leave the adapter."""
    try:
        response = requests.get(
            ORIGIN + SELF_PROFILE_PATH, headers={"x-acs-dingtalk-access-token": token},
            allow_redirects=False, timeout=(3, 8),
        )
        if response.status_code in (401, 403):
            return ProfileCheck("PermissionDenied")
        if response.status_code == 404:
            return ProfileCheck("ResourceNotFound")
        if response.status_code == 429:
            return ProfileCheck("RateLimited")
        if response.status_code == 200:
            body = response.json()
            if (isinstance(body, dict) and isinstance(body.get("unionId"), str)
                    and body["unionId"].strip()):
                return ProfileCheck("OK", SELF_PROFILE_PATH)
    except (requests.RequestException, ValueError):
        pass
    return ProfileCheck("Transient")
