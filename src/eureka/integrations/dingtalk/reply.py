"""Send the fixed public help reply using the bound robot's application grant."""
import json

import requests

ORIGIN = "https://api.dingtalk.com"
HELP = "Eureka 在线。当前测试版本支持发送 /help 查看帮助。由 AI 代发"
PROFILE_REPLIES = {
    "profile_ok_v1": "已验证可以用你的委托授权读取本人资料。来源为钉钉通讯录。由 AI 代发",
    "profile_denied_v1": "本次读取缺少有效的个人授权。请先检查权限或发送 /authorize。由 AI 代发",
    "profile_unavailable_v1": "本次未能验证本人资料读取能力。请稍后重试。由 AI 代发",
}
CALENDAR_OUTCOME_REPLIES = {
    "calendar_failed_v1": "本次日程未提交创建。请检查个人授权和日程参数后重新发起提议。由 AI 代发",
    "calendar_unknown_v1": "本次日程的创建结果无法确认。请先查看本人钉钉日历，再决定是否重新发起。由 AI 代发",
}
TODO_OUTCOME_REPLIES = {
    "todo_failed_v1": "本次个人待办未提交创建。请检查个人授权和待办标题后重新发起。由 AI 代发",
    "todo_unknown_v1": "本次个人待办的创建结果无法确认。请先查看钉钉待办，再决定是否重新发起。由 AI 代发",
}


class RobotReplies:
    def __init__(self, client_id, client_secret, robot_code):
        self.client_id = client_id
        self.client_secret = client_secret
        self.robot_code = robot_code

    def _token(self):
        try:
            grant = requests.post(
                ORIGIN + "/v1.0/oauth2/accessToken",
                json={"appKey": self.client_id, "appSecret": self.client_secret},
                allow_redirects=False, timeout=(3, 8))
            if grant.status_code != 200:
                return None
            token = grant.json()["accessToken"]
            if not isinstance(token, str) or not token.strip():
                return None
            return token
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return None

    def send_help(self, kind, destination):
        return self._send_text(kind, destination, HELP)

    def send_authorization(self, employee, url):
        return self._send_text("private", employee, f"请在 5 分钟内完成个人授权，然后返回钉钉。\n{url}\n由 AI 代发")

    def send_revocation(self, employee):
        return self._send_text("private", employee, "Eureka 已清除你在本次安装中的个人授权。需要继续时请重新发起授权。由 AI 代发")

    def send_profile_result(self, employee, template):
        return self._send_text("private", employee, PROFILE_REPLIES[template])

    def send_calendar_verified(self, employee):
        return self._send_text("private", employee, "日程已创建，并通过钉钉日历回查确认。由 AI 代发")

    def send_todo_verified(self, employee):
        return self._send_text("private", employee, "个人待办已创建，并通过钉钉待办详情回查确认。由 AI 代发")

    def send_todo_confirmation(self, employee, message):
        return self._send_text("private", employee, message)

    def send_document_reply(self, employee, message):
        return self._send_text("private", employee, message)

    def send_calendar_confirmation(self, employee, message):
        return self._send_text("private", employee, message)

    def send_calendar_outcome(self, employee, template):
        return self._send_text("private", employee, CALENDAR_OUTCOME_REPLIES[template])

    def send_todo_outcome(self, employee, template):
        return self._send_text("private", employee, TODO_OUTCOME_REPLIES[template])

    def _send_text(self, kind, destination, text):
        if kind not in {"private", "group"} or not destination:
            raise ValueError("invalid reply destination")
        token = self._token()
        if token is None:
            return "FAILED", None

        body = {"robotCode": self.robot_code, "msgKey": "sampleText",
                "msgParam": json.dumps({"content": text}, ensure_ascii=False)}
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

    def read_confirmed(self, kind, destination, receipt):
        """True requires recipient-specific private evidence or a read in the target group."""
        if kind not in {"private", "group"} or not destination or not receipt:
            raise ValueError("invalid receipt binding")
        token = self._token()
        if token is None:
            return False
        query = {"robotCode": self.robot_code, "processQueryKey": receipt}
        options = {"headers": {"x-acs-dingtalk-access-token": token},
                   "allow_redirects": False, "timeout": (3, 8)}
        try:
            if kind == "private":
                response = requests.get(ORIGIN + "/v1.0/robot/oToMessages/readStatus",
                                        params=query, **options)
            else:
                query.update(openConversationId=destination, maxResults=1)
                response = requests.post(ORIGIN + "/v1.0/robot/groupMessages/query",
                                         json=query, **options)
            if response.status_code != 200:
                return False
            data = response.json()
            if not isinstance(data, dict):
                return False
            if kind == "group":
                readers = data.get("readUserIds")
                return isinstance(readers, list) and any(isinstance(r, str) and r.strip() for r in readers)
            readers = data.get("messageReadInfoList")
            return isinstance(readers, list) and any(
                isinstance(r, dict) and r.get("userId") == destination and r.get("readStatus") == "READ"
                for r in readers)
        except (requests.RequestException, ValueError):
            return False
