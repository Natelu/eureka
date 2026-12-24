"""Send the fixed public help reply using the bound robot's application grant."""
import json
from uuid import uuid4

import requests

from eureka.identity.admission import actor_admitted
from eureka.integrations.dingtalk.presentation import rich_reply
from eureka.ops import detail

ORIGIN = "https://api.dingtalk.com"
PROFILE_REPLIES = {
    "profile_ok_v1": "已验证可以用你的委托授权读取本人资料。来源为钉钉通讯录。",
    "profile_denied_v1": "本次读取缺少有效的个人授权。请先检查权限或发送 /authorize。",
    "profile_unavailable_v1": "本次未能验证本人资料读取能力。请稍后重试。",
}
CALENDAR_VERIFIED_REPLY = "日程操作已完成，并通过钉钉日历回查确认。"
TODO_VERIFIED_REPLY = "个人待办已创建，并通过钉钉待办详情回查确认。"
CALENDAR_OUTCOME_REPLIES = {
    "calendar_failed_v1": "本次日程变更未提交执行。请先在钉钉日历核对最新日程，再通过 Eureka 重新发起。如缺少权限，请发送 /authorize 重新授权。",
    "calendar_unknown_v1": "本次日程变更的执行结果无法确认。请先查看本人钉钉日历，再决定是否重新发起。",
}
TODO_OUTCOME_REPLIES = {
    "todo_failed_v1": "本次待办操作未提交执行。请检查待办参数。如缺少权限，请发送 /authorize 重新授权后再发起。",
    "todo_unknown_v1": "本次待办操作的执行结果无法确认。请先查看钉钉待办，再决定是否重新发起。",
}


class RobotReplies:
    def __init__(self, client_id, client_secret, robot_code, *, authorization_enabled=False,
                 profile_enabled=False, model_enabled=False,
                 calendar_read_actor=None, calendar_write_actor=None,
                 todo_read_actors=(), todo_write_actor=None,
                 contact_search_actors=(), group_search_actors=(), group_messages_actors=(),
                 doc_search_actors=(), form_card_enabled=False):
        self.client_id = client_id
        self.client_secret = client_secret
        self.robot_code = robot_code
        self.authorization_enabled = authorization_enabled
        self.profile_enabled = profile_enabled
        self.model_enabled = model_enabled
        self.calendar_read_actor = calendar_read_actor
        self.calendar_write_actor = calendar_write_actor
        self.todo_read_actors = todo_read_actors
        self.todo_write_actor = todo_write_actor
        self.contact_search_actors = contact_search_actors
        self.group_search_actors = group_search_actors
        self.group_messages_actors = group_messages_actors
        self.doc_search_actors = doc_search_actors
        self.form_card_enabled = form_card_enabled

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

    def send_group_interaction(self, kind, destination, message):
        return self._send_rich(kind, destination, message)

    def _text_emotion(self, token, conversation, message, label, action="reply"):
        try:
            response = requests.post(
                ORIGIN + f"/v1.0/robot/emotion/{action}",
                headers={"x-acs-dingtalk-access-token": token},
                json={"robotCode": self.robot_code, "openMsgId": message, "openConversationId": conversation,
                      "emotionType": 2, "emotionName": label, "textEmotion": {
                          "emotionId": "2659900", "emotionName": label, "text": label, "backgroundId": "im_bg_1"}},
                allow_redirects=False, timeout=(3, 5))
            if response.status_code == 200:
                try:
                    data = response.json()
                except ValueError:
                    data = None
                return "FAILED" if isinstance(data, dict) and (
                    data.get("success") is False or data.get("result") is False
                ) else "ACCEPTED"
            return "FAILED" if response.status_code in (400, 401, 403, 404) else "UNKNOWN"
        except requests.RequestException:
            return "UNKNOWN"

    def mark_received(self, conversation, message):
        token = self._token()
        return bool(token and self._text_emotion(token, conversation, message, "收到") == "ACCEPTED")

    def replace_activity_emotion(self, conversation, message, prior, label):
        """Recall our previous text emotion and add the new stage; no blind retry."""
        if not conversation or not message or not label:
            return "FAILED"
        token = self._token()
        if not token:
            return "FAILED"
        if prior and prior != label:
            recalled = self._text_emotion(token, conversation, message, prior, "recall")
            if recalled != "ACCEPTED":
                return recalled
        return self._text_emotion(token, conversation, message, label)

    def send_help(self, kind, destination):
        if kind != "private":
            lines = [
                "Eureka 当前可用功能",
                "• 在群内 @Eureka 可查询或总结本群讨论，或引用消息发起私聊约会与待办",
                "/help  查看帮助",
            ]
            if kind == "group":
                lines.append("请在群里 @Eureka 并发送文本消息或命令。")
            return self._send_rich(kind, destination, "\n".join(lines))

        nl_ready = self.authorization_enabled and self.profile_enabled and self.model_enabled
        capabilities: list[str] = []
        has_write = False
        if nl_ready:
            if actor_admitted(destination, self.calendar_read_actor):
                capabilities.append("• 查日程与视频会议：如「我今天有什么日程」「我今天有哪些视频会议」「查看第一场视频会议的入会信息」")
            if actor_admitted(destination, self.calendar_write_actor):
                has_write = True
                can_invite = actor_admitted(destination, self.contact_search_actors)
                if self.form_card_enabled and can_invite:
                    capabilities.append(
                        "• 管日程与约会：创建/修改/取消、批量操作及约同事开会（如「明天下午3点约李明开评审会」「明天日程延后1小时」）"
                    )
                elif self.form_card_enabled:
                    capabilities.append(
                        "• 管日程：创建、修改、取消及批量操作（如「明天下午3点建周会」「明天日程延后1小时」）"
                    )
                elif can_invite:
                    capabilities.append("• 管日程与约会：创建/修改/取消日程或约同事开会（如「明天下午3点约李明开评审会」）")
                else:
                    capabilities.append("• 管日程：创建、修改或取消本人日程（如「明天下午3点建周会」）")
            if actor_admitted(destination, self.todo_read_actors) or actor_admitted(destination, self.todo_write_actor):
                capabilities.append("• 查待办：如「我有什么未完成待办」「查看已完成待办」")
            if actor_admitted(destination, self.todo_write_actor):
                has_write = True
                can_manage = actor_admitted(destination, self.contact_search_actors)
                if can_manage and self.form_card_enabled:
                    capabilities.append(
                        "• 建待办/管待办：创建、指派同事、标记完成、修改、删除及批量操作（如「周五前提交周报」「给李明建个待办：周五前交方案」）"
                    )
                elif can_manage:
                    capabilities.append(
                        "• 建待办/管待办：创建、指派同事、标记完成、修改或删除待办（如「周五前提交周报」「把周报待办标记完成」）"
                    )
                else:
                    capabilities.append("• 建待办：如「帮我建个待办：周五前提交周报」")
            if actor_admitted(destination, self.contact_search_actors):
                capabilities.append("• 找同事：如「帮我找李明」「查一下王芳在哪个部门」")
            if actor_admitted(destination, self.group_search_actors):
                capabilities.append("• 找群与成员：如「帮我找项目评审群」「查看测试群有哪些人」")
            if actor_admitted(destination, self.group_messages_actors):
                capabilities.append("• 搜消息与总结讨论：如「找项目群上周关于评审的消息」「总结项目群今天的讨论」")
                capabilities.append("• 查 @ 我的消息与未读会话：如「今天谁@了我」「总结一下未读群聊」")
            if actor_admitted(destination, self.doc_search_actors):
                capabilities.append(
                    "• 找/读文档与文件：支持在线文档、PDF/Word/PPT/Excel、链接直读及指定文件夹检索（如「帮我找周报文档」「在 测试1 文件夹里找概念漂移」）"
                )

        commands = ["/help  查看帮助"]
        if self.authorization_enabled:
            commands = ["/authorize  开启个人授权（缺少或失效时也会自动发送授权链接）", "/revoke  撤销个人授权"]
            if self.profile_enabled:
                commands.append("/whoami  验证本人钉钉身份")
            if self.model_enabled:
                commands.append("/ask <问题>  使用办公问答")
                if self.profile_enabled:
                    commands.append("/clear  重置当前私聊的短期上下文")
            if nl_ready:
                if actor_admitted(destination, self.doc_search_actors):
                    commands.append("/find-doc <关键词>  搜索可见文档")
                commands.extend((
                    "/pause-request /resume-request  暂停或继续上一条办公请求",
                    "/cancel-request  撤回上一条尚未提交结果的请求",
                ))
            commands.append("/help  查看帮助")

        if capabilities:
            lines = ["Eureka 个人办公助手", "", "【直接说话就能办】", *capabilities]
            if has_write:
                lines.append("（所有新增、修改或取消均会先弹确认卡片再执行）")
            lines.extend((
                "",
                "【多轮对话与联动】",
                "• 支持接着上轮结果追问或联动（如「读第一份」「根据刚才那条消息建待办」「约发消息的人明天开会」）",
                "• 追问中可随时插话查其他信息再继续原任务，回复「取消」可结束当前草稿；群内也可 @Eureka 问讨论或引用消息转私聊约会/待办",
                "",
                "【常用命令】",
                *commands,
            ))
        else:
            lines = ["Eureka 当前可用功能", *commands]
            if nl_ready:
                lines.extend(("", "也可以直接输入办公问题。"))
            else:
                lines.extend(("", "请使用上方命令操作。"))
        lines.extend(("", "请在单聊中发送文本消息。"))
        return self._send_rich(kind, destination, "\n".join(lines))

    def send_authorization(self, employee, url):
        return self._send_rich("private", employee, f"请在 5 分钟内完成个人授权，然后返回钉钉。\n{url}")

    def send_todo_mcp_authorization(self, employee, url):
        return self._send_rich("private", employee, f"请在 5 分钟内完成钉钉个人待办授权，然后返回钉钉。\n{url}")

    def send_revocation(self, employee):
        return self._send_rich("private", employee, "Eureka 已清除你在本次安装中的个人授权。需要继续时请重新发起授权。")

    def send_profile_result(self, employee, template):
        return self._send_rich("private", employee, PROFILE_REPLIES[template])

    def send_calendar_verified(self, employee):
        return self._send_rich("private", employee, CALENDAR_VERIFIED_REPLY, title="日程结果", status="✅ 已回查确认")

    def send_todo_verified(self, employee):
        return self._send_rich("private", employee, TODO_VERIFIED_REPLY, title="待办结果", status="✅ 已回查确认")

    def send_todo_confirmation(self, employee, message):
        return self._send_rich("private", employee, message)

    def send_calendar_read_result(self, employee, message):
        return self._send_rich("private", employee, message)

    def send_todo_read_result(self, employee, message):
        return self._send_rich("private", employee, message, title="待办", structured=True)

    def send_memory_cleared(self, employee, message):
        return self._send_rich("private", employee, message)

    def send_request_cancellation(self, employee, message):
        return self._send_rich("private", employee, message)

    def send_contact_read_result(self, employee, message):
        return self._send_rich("private", employee, message, title="通讯录", structured=True)

    def send_group_read_result(self, employee, message):
        return self._send_rich("private", employee, message, title="查询结果", structured=True)

    def send_calendar_confirmation(self, employee, message):
        return self._send_rich("private", employee, message)

    def send_calendar_outcome(self, employee, template):
        return self._send_rich("private", employee, CALENDAR_OUTCOME_REPLIES[template], title="日程状态", status="⚠️ 请核对")

    def send_todo_outcome(self, employee, template):
        return self._send_rich("private", employee, TODO_OUTCOME_REPLIES[template], title="待办状态", status="⚠️ 请核对")

    def send_batch_result_text(self, employee, message):
        return self._send_rich("private", employee, message, title="操作结果", structured=True)

    def send_form_card(self, employee, *, out_track_id, template_id, card_param_map):
        """Create and deliver a DingTalk native form card to a single private-chat user."""
        if (not employee or not out_track_id or not template_id
                or not isinstance(card_param_map, dict)):
            raise ValueError("invalid form card parameters")
        token = self._token()
        if token is None:
            return "FAILED", None
        detail.rendered("form_card", detail.visible_card(card_param_map))
        body = {
            "cardTemplateId": template_id,
            "outTrackId": out_track_id,
            "cardData": {
                "cardParamMap": {str(k): str(v) for k, v in card_param_map.items()},
            },
            "callbackType": "STREAM",
            "imRobotOpenSpaceModel": {"supportForward": False},
            "openSpaceId": f"dtv1.card//IM_ROBOT.{employee}",
            "userIdType": 1,
            "imRobotOpenDeliverModel": {
                "spaceType": "IM_ROBOT",
                "robotCode": self.robot_code,
                "extension": {"dynamicSummary": "true"},
            },
        }
        try:
            response = requests.post(
                ORIGIN + "/v1.0/card/instances/createAndDeliver",
                json=body, headers={"x-acs-dingtalk-access-token": token},
                allow_redirects=False, timeout=(3, 8),
            )
            if response.status_code in (400, 401, 403):
                return "FAILED", None
            if response.status_code != 200:
                return "UNKNOWN", None
            data = response.json()
            if not isinstance(data, dict):
                return "UNKNOWN", None
            result = data.get("result")
            if isinstance(result, dict):
                deliver_results = result.get("deliverResults")
                if isinstance(deliver_results, list) and any(
                    isinstance(entry, dict) and entry.get("success") is False
                    for entry in deliver_results
                ):
                    return "FAILED", None
            return "ACCEPTED", None
        except (requests.RequestException, ValueError):
            pass
        return "UNKNOWN", None

    def update_form_card(self, *, out_track_id, card_param_map, update_card_data_by_key: bool = True) -> str:
        """Update an existing DingTalk native form card in place via cardParamMap keys."""
        if not out_track_id or not isinstance(card_param_map, dict):
            raise ValueError("invalid form card update parameters")
        token = self._token()
        if token is None:
            return "FAILED"
        detail.rendered("form_update", detail.visible_card(card_param_map))
        body = {
            "outTrackId": out_track_id,
            "cardData": {
                "cardParamMap": {str(k): str(v) for k, v in card_param_map.items()},
            },
            "cardUpdateOptions": {"updateCardDataByKey": bool(update_card_data_by_key)},
        }
        try:
            response = requests.put(
                ORIGIN + "/v1.0/card/instances",
                json=body, headers={"x-acs-dingtalk-access-token": token},
                allow_redirects=False, timeout=(3, 8),
            )
            if response.status_code == 200:
                return "ACCEPTED"
            if response.status_code in (400, 401, 403, 404):
                return "FAILED"
        except requests.RequestException:
            pass
        return "UNKNOWN"

    def send_confirmation_card(self, employee, *, card_biz_id, card_data, callback_url):
        """Send a StandardCard interactive confirmation card to a single private-chat user."""
        if not employee or not card_biz_id or not isinstance(card_data, dict) or not callback_url:
            raise ValueError("invalid confirmation card parameters")
        token = self._token()
        if token is None:
            return "FAILED", None
        detail.rendered("confirmation", detail.visible_card(card_data))
        body = {
            "cardTemplateId": "StandardCard",
            "robotCode": self.robot_code,
            "singleChatReceiver": json.dumps({"userId": employee}, ensure_ascii=False),
            "cardBizId": card_biz_id,
            "cardData": json.dumps(card_data, ensure_ascii=False),
            "callbackUrl": callback_url,
            "sendOptions": {"atAll": False},
        }
        try:
            response = requests.post(
                ORIGIN + "/v1.0/im/v1.0/robot/interactiveCards/send",
                json=body, headers={"x-acs-dingtalk-access-token": token},
                allow_redirects=False, timeout=(3, 8),
            )
            if response.status_code in (400, 401, 403):
                return "FAILED", None
            if response.status_code != 200:
                return "UNKNOWN", None
            data = response.json()
            if not isinstance(data, dict):
                return "UNKNOWN", None
            receipt = data.get("processQueryKey")
            if isinstance(receipt, str) and receipt.strip():
                return "ACCEPTED", receipt
            return "ACCEPTED", None
        except (requests.RequestException, ValueError):
            pass
        return "UNKNOWN", None

    def update_confirmation_card(self, *, card_biz_id, card_data) -> str:
        """Report whether DingTalk accepted an in-place update of an existing StandardCard."""
        if not card_biz_id or not isinstance(card_data, dict):
            raise ValueError("invalid card update parameters")
        token = self._token()
        if token is None:
            return "FAILED"
        detail.rendered("confirmation_update", detail.visible_card(card_data))
        body = {
            "cardBizId": card_biz_id,
            "cardData": json.dumps(card_data, ensure_ascii=False),
        }
        try:
            response = requests.put(
                ORIGIN + "/v1.0/im/robots/interactiveCards",
                json=body, headers={"x-acs-dingtalk-access-token": token},
                allow_redirects=False, timeout=(3, 8),
            )
            if response.status_code == 200:
                return "ACCEPTED"
            if response.status_code in (400, 401, 403, 404):
                return "FAILED"
        except requests.RequestException:
            pass  # The platform may already have applied the update.
        return "UNKNOWN"

    def recall_private_messages(self, process_query_keys: list[str]) -> bool:
        """Silently recall bot 1:1 messages/cards within 24h via /v1.0/robot/otoMessages/batchRecall."""
        keys = [k.strip() for k in process_query_keys if isinstance(k, str) and k.strip()][:20]
        if not keys:
            return False
        token = self._token()
        if token is None:
            return False
        body = {
            "robotCode": self.robot_code,
            "processQueryKeys": keys,
        }
        try:
            response = requests.post(
                ORIGIN + "/v1.0/robot/otoMessages/batchRecall",
                json=body, headers={"x-acs-dingtalk-access-token": token},
                allow_redirects=False, timeout=(3, 8),
            )
            if response.status_code != 200:
                return False
            data = response.json()
            if isinstance(data, dict):
                succeeded = data.get("successResult")
                if isinstance(succeeded, list):
                    return any(k in succeeded for k in keys)
                failed = data.get("failedResult")
                if isinstance(failed, dict) and failed:
                    return False
            return True
        except (requests.RequestException, ValueError):
            return False

    def send_private_progress(self, employee: str, text: str) -> str | None:
        """Send a lightweight, recallable 1:1 progress message (never recorded as final reply)."""
        if not isinstance(employee, str) or not employee.strip() or not isinstance(text, str) or not text.strip():
            return None
        token = self._token()
        if token is None:
            return None
        body = {
            "robotCode": self.robot_code,
            "userIds": [employee.strip()],
            "msgKey": "sampleText",
            "msgParam": json.dumps({"content": text.strip()}, ensure_ascii=False),
        }
        try:
            response = requests.post(
                ORIGIN + "/v1.0/robot/oToMessages/batchSend",
                json=body, headers={"x-acs-dingtalk-access-token": token},
                allow_redirects=False, timeout=(2, 4),
            )
            if response.status_code != 200:
                return None
            data = response.json()
            if not isinstance(data, dict):
                return None
            for field in ("invalidStaffIdList", "filteredStaffIdList", "flowControlledStaffIdList"):
                values = data.get(field, [])
                if isinstance(values, list) and employee.strip() in values:
                    return None
            receipt = data.get("processQueryKey")
            return receipt.strip() if isinstance(receipt, str) and receipt.strip() else None
        except (requests.RequestException, ValueError):
            return None

    def start_ai_card(self, employee, *, out_track_id, template_id, content_key, initial_content,
                      title: str = "Eureka") -> str:
        """Create and deliver a DingTalk official AI streaming card in INPUTING state."""
        if not all(isinstance(v, str) and v.strip() for v in (employee, out_track_id, template_id, content_key)):
            raise ValueError("invalid AI card parameters")
        token = self._token()
        if token is None:
            return "FAILED"
        order = ["msgTitle", content_key] if title else [content_key]
        card_params = {
            "config": json.dumps({"autoLayout": True}),
            "flowStatus": "2",
            content_key: str(initial_content),
            "sys_full_json_obj": json.dumps({"order": order}, ensure_ascii=False),
        }
        if title:
            card_params["msgTitle"] = title
        body = {
            "cardTemplateId": template_id,
            "outTrackId": out_track_id,
            "cardData": {
                "cardParamMap": card_params,
            },
            "callbackType": "STREAM",
            "imRobotOpenSpaceModel": {"supportForward": False},
            "openSpaceId": f"dtv1.card//IM_ROBOT.{employee}",
            "userIdType": 1,
            "imRobotOpenDeliverModel": {
                "spaceType": "IM_ROBOT",
                "robotCode": self.robot_code,
                "extension": {"dynamicSummary": "true"},
            },
        }
        try:
            response = requests.post(
                ORIGIN + "/v1.0/card/instances/createAndDeliver",
                json=body, headers={"x-acs-dingtalk-access-token": token},
                allow_redirects=False, timeout=(2, 4),
            )
            if response.status_code in (400, 401, 403):
                return "FAILED"
            if response.status_code != 200:
                return "UNKNOWN"
            data = response.json()
            if not isinstance(data, dict):
                return "UNKNOWN"
            result = data.get("result")
            if isinstance(result, dict):
                deliver_results = result.get("deliverResults")
                if isinstance(deliver_results, list) and any(
                    isinstance(entry, dict) and entry.get("success") is False
                    for entry in deliver_results
                ):
                    return "FAILED"
            return "ACCEPTED"
        except (requests.RequestException, ValueError):
            pass
        return "UNKNOWN"

    def stream_ai_card(self, *, out_track_id, content_key, content,
                       is_finalize: bool = False, is_error: bool = False) -> str:
        """Push a full Markdown streaming frame to an official DingTalk AI card."""
        if not all(isinstance(v, str) and v.strip() for v in (out_track_id, content_key)):
            raise ValueError("invalid AI card streaming parameters")
        token = self._token()
        if token is None:
            return "FAILED"
        body = {
            "outTrackId": out_track_id,
            "guid": str(uuid4()),
            "key": content_key,
            "content": str(content),
            "isFull": True,
            "isFinalize": bool(is_finalize),
            "isError": bool(is_error),
        }
        try:
            response = requests.put(
                ORIGIN + "/v1.0/card/streaming",
                json=body, headers={"x-acs-dingtalk-access-token": token},
                allow_redirects=False, timeout=(2, 4),
            )
            if response.status_code == 200:
                return "ACCEPTED"
            if response.status_code in (400, 401, 403, 404):
                return "FAILED"
        except requests.RequestException:
            pass
        return "UNKNOWN"

    def finish_ai_card(self, *, out_track_id, content_key, content, failed: bool = False,
                       title: str = "Eureka") -> str:
        """Finalize an official DingTalk AI streaming card and transition flowStatus to FINISHED/FAILED."""
        stream_status = self.stream_ai_card(
            out_track_id=out_track_id,
            content_key=content_key,
            content=content,
            is_finalize=True,
            is_error=failed,
        )
        order = ["msgTitle", content_key] if title else [content_key]
        card_params = {
            "flowStatus": "5" if failed else "3",
            content_key: str(content),
            "sys_full_json_obj": json.dumps({"order": order}, ensure_ascii=False),
        }
        if title:
            card_params["msgTitle"] = title
        update_status = self.update_form_card(
            out_track_id=out_track_id,
            card_param_map=card_params,
        )
        # Only the final update commits flowStatus and the full body. A successful
        # stream alone cannot confirm it. Avoid duplicate sends on ambiguous delivery.
        if update_status == "ACCEPTED":
            return "ACCEPTED"
        if "UNKNOWN" in (stream_status, update_status):
            return "UNKNOWN"
        return "FAILED"

    def _send_rich(self, kind, destination, text, *, title="Eureka", structured=False, status=None):
        if kind not in {"private", "group"} or not destination:
            raise ValueError("invalid reply destination")
        token = self._token()
        if token is None:
            return "FAILED", None

        # Noninteractive replies share one native Markdown transport. The application
        # owns formatting; do not reinterpret provider content as interactive markup.
        formatted = rich_reply(text, title=title, structured=structured, status=status)
        detail.rendered("text", formatted["text"])
        body = {"robotCode": self.robot_code, "msgKey": "sampleMarkdown",
                "msgParam": json.dumps(formatted, ensure_ascii=False)}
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
