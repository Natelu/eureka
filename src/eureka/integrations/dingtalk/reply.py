"""Send the fixed public help reply using the bound robot's application grant."""
import json

import requests

ORIGIN = "https://api.dingtalk.com"
HELP = "Eureka 在线。当前测试版本支持发送 /help 查看帮助。由 AI 代发"


class RobotReplies:
    def __init__(self, client_id, client_secret, robot_code):
        self.client_id = client_id
        self.client_secret = client_secret
        self.robot_code = robot_code

    def send_help(self, kind, destination):
        if kind not in {"private", "group"} or not destination:
            raise ValueError("invalid reply destination")
        try:
            grant = requests.post(
                ORIGIN + "/v1.0/oauth2/accessToken",
                json={"appKey": self.client_id, "appSecret": self.client_secret},
                allow_redirects=False, timeout=(3, 8))
            if grant.status_code != 200:
                return "FAILED", None
            token = grant.json()["accessToken"]
            if not isinstance(token, str) or not token.strip():
                return "FAILED", None
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return "FAILED", None

        body = {"robotCode": self.robot_code, "msgKey": "sampleText",
                "msgParam": json.dumps({"content": HELP}, ensure_ascii=False)}
        if kind == "private":
            path = "/v1.0/robot/oToMessages/batchSend"
            body["userIds"] = [destination]
        else:
            path = "/v1.0/robot/groupMessages/send"
            body["openConversationId"] = destination
        try:
            response = requests.post(
                ORIGIN + path, json=body, headers={"x-acs-dingtalk-access-token": token},
                allow_redirects=False, timeout=(3, 8))
            if response.status_code in (401, 403):
                return "FAILED", None
            if response.status_code != 200:
                return "UNKNOWN", None
            data = response.json()
            if not isinstance(data, dict):
                return "UNKNOWN", None
            for field in ("invalidStaffIdList", "filteredStaffIdList", "flowControlledStaffIdList"):
                values = data.get(field, [])
                if not isinstance(values, list):
                    return "UNKNOWN", None
                if destination in values:
                    return "FAILED", None
            receipt = data.get("processQueryKey")
            if isinstance(receipt, str) and receipt.strip():
                return "ACCEPTED", receipt
        except (requests.RequestException, ValueError):
            pass  # The platform may already have accepted the message.
        return "UNKNOWN", None
