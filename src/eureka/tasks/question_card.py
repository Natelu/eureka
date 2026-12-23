"""Render a verified private clarification as a DingTalk form, not a write confirmation."""
from hmac import compare_digest
import json
import re
from types import SimpleNamespace
from uuid import UUID, uuid4

from eureka.identity.authorization import Principal
from eureka.tasks.batch_selection import (
    RESET_TIME_FIELD, BatchCallbackOutcome, BatchOption, build_form_card_params, build_form_card_update,
)
from eureka.tasks.calendar_read_reply import PRIVATE_NOTICE
from eureka.tasks import memory_clear
from eureka.tasks.inbox import (
    InboundEvent, QUESTION_CHOICE_EVENT_PREFIX, QUESTION_RESET_EVENT_PREFIX, _receive,
)
from eureka.tasks.leases import _lock_active_installation
from eureka.tools.ask_user_question import UserQuestions, _typed_preferences


def _question(cipher, principal, task_id, sealed):
    raw = cipher.open_meeting_clarification(principal, task_id, sealed)
    prefix = "eureka-pending-question-v1\n"
    if not raw.startswith(prefix):
        return None
    saved = json.loads(raw.removeprefix(prefix))
    if (saved["call_id"] != str(task_id) or saved["business_tool"] not in {"agent", "task_choice"}
            or saved.get("interruption")):
        return None
    if not saved.get("asked"):
        return None
    asked = UserQuestions(**saved["asked"])
    if len(asked.questions) != 1:
        return None
    item = asked.questions[0]
    refs = item["candidate_refs"]
    if saved["business_tool"] == "task_choice":
        choices = saved.get("task_choices") or {}
        if (item["multi_select"] or len(refs) < 2 or len(refs) > 8
                or set(refs) != set(choices)
                or any(not re.fullmatch(r"Q[1-8]", ref) for ref in refs)):
            return None
        return {**item, "task_selector": True}
    if item.get("parameter") == "reschedule_time":
        if not 0 <= len(refs) <= 8 or len(refs) != len(item["options"]):
            return None
        if not all(r[0:1] == "T" and r[1:].isascii() and r[1:].isdigit() for r in refs):
            return None
        return item
    if not refs and 2 <= len(item["options"]) <= 8 and _typed_preferences(
        item.get("parameter"), item["options"],
    ):
        return item
    if not 2 <= len(refs) <= 8 or len(refs) != len(item["options"]):
        return None
    if not all(r[0:1] in {"C", "D", "G"} and r[1:].isascii() and r[1:].isdigit() for r in refs):
        return None
    if saved.get("participant_change"):
        return {**item, "participant_title": asked.known.get("操作", "修改参会人"),
                "participant_meeting": asked.known.get("会议", "原会议")}
    return item


def _row(conn, scope, task_id, *, locked=False):
    return conn.execute("""
        SELECT e.actor_ref, e.conversation_ref, c.credential_ref, c.ciphertext, c.resumed_by,
               c.expires_at > clock_timestamp(), o.delivery_status
        FROM eureka_secrets.meeting_clarifications c
        JOIN tasks t USING (tenant_id, installation_id, task_id)
        JOIN event_inbox e USING (tenant_id, installation_id, event_key)
        JOIN reply_outbox o USING (tenant_id, installation_id, task_id)
        WHERE (c.tenant_id,c.installation_id,c.task_id)=(%s,%s,%s)
          AND e.command='model_query' AND e.conversation_kind='private'
          AND o.template=%s AND o.conversation_kind='private' AND o.destination_ref=e.actor_ref
        """ + (" FOR UPDATE OF c FOR SHARE OF o" if locked else ""), (*scope, task_id, PRIVATE_NOTICE)).fetchone()


RESET_TIME_ANSWER = "eureka-reset-reschedule-v1"


def question_card_params(conn, principal, task_id, cipher, model_cipher, *, reset_button=False, field_suffix=""):
    row = _row(conn, principal.scope[:2], task_id)
    if row is None:
        return None
    actor, _, grant, sealed, resumed_by, current, _ = row
    if (actor != principal.actor or resumed_by or not current
            or not memory_clear.context_task_current(conn, (*principal.scope, row[1]), task_id)
            or not cipher.credential_is_current(conn, principal, grant)):
        return None
    item = _question(cipher, principal, task_id, sealed)
    if item is None:
        return None
    # Reuse the proven native widget without registering a batch write.
    track = f"q{task_id.hex}-" + model_cipher.question_card_token(principal, task_id, "track")
    is_reschedule = item.get("parameter") == "reschedule_time"
    mode = "M" if item["multi_select"] else "S"
    options = []
    for index, label in enumerate(item["options"]):
        key = f"{mode}{index}"
        token = model_cipher.question_card_token(principal, task_id, key)
        options.append(BatchOption(f"{key}-{token}", label, key))
    if is_reschedule:
        spec = SimpleNamespace(
            title="请选择新的会议时间",
            description="自选时间优先。选好后点卡片底部「确定」。" if options else "选好时间后点卡片底部「确定」。",
            field_label="推荐空闲时段（单选）",
            field_type="SELECT",
            items=tuple(options),
            custom_text_label="自选时间（优先）" if options else "自选时间",
            custom_text_placeholder="点击选择日期和时间",
            custom_field_type="DATETIME",
        )
    elif item.get("task_selector"):
        spec = SimpleNamespace(
            title="选择要继续的任务", description="选定任务后，会按原话继续处理；这一步不会确认写入。",
            field_label=item["question"], field_type="SELECT", items=tuple(options),
        )
    elif item.get("participant_title"):
        spec = SimpleNamespace(
            title="请选择：" + item["participant_title"],
            description=f"会议：{item['participant_meeting']}。选定后另行确认，不会直接修改参会人。",
            field_label=item["question"], field_type="SELECT", items=tuple(options),
        )
    else:
        spec = SimpleNamespace(
            title="请选择要继续的对象", description="选定后继续原请求；如需写入，仍会另外确认。",
            field_label=item["question"],
            items=tuple(options),
        )
    params = build_form_card_params(track, spec, field_suffix=field_suffix)
    if is_reschedule:
        token = model_cipher.question_card_token(principal, task_id, RESET_TIME_FIELD)
        if reset_button:
            params[RESET_TIME_FIELD] = token
        else:
            # Public template has fixed buttons. Use a supported form field instead.
            form = json.loads(params["form"])
            form["fields"][-1]["required"] = False
            form["fields"].append({
                "name": f"{RESET_TIME_FIELD}{field_suffix}", "label": "重置", "type": "MULTI_CHECKBOX_GROUP", "required": False,
                "options": [{"value": token, "text": "清空时间并重新选择（勾选后点确定）"}],
            })
            params["form"] = json.dumps(form, ensure_ascii=False, separators=(",", ":"))
    return params


def handle_question_form_callback(conn, binding, callback, model_cipher):
    """Return None for ordinary batch cards. Otherwise queue a bound, one-use answer."""
    if callback.question_proof is None:
        raise PermissionError("unsigned question card")
    scope = (binding.tenant_id, binding.installation_id)
    if callback.corp_id is not None and callback.corp_id != binding.tenant_id:
        raise PermissionError("question card tenant mismatch")

    def result(status, card_status, description, button):
        return BatchCallbackOutcome(status, callback.batch_id, build_form_card_update(
            card_status=card_status, description=description, button_text=button,
        ))

    with conn.transaction():
        row = _row(conn, scope, callback.batch_id)
        if row is None:
            raise PermissionError("unknown question card")
        if row[0] != callback.user_id:
            raise PermissionError("question card actor mismatch")
        if not _lock_active_installation(conn, *scope):
            raise PermissionError("question card installation inactive")
        # Match inbox's lock order, including when a text reply is arriving concurrently.
        memory_clear.lock_context_scope(conn, (*scope, *row[:2]))
        row = _row(conn, scope, callback.batch_id, locked=True)
        if row is None:
            return result("expired", "expired", "该选择已失效。", "已失效")
        actor, chat, grant, _, resumed_by, current, delivery = row
        principal = Principal(*scope, actor)
        expected = model_cipher.question_card_token(principal, callback.batch_id, "track")
        if not compare_digest(callback.question_proof, expected):
            raise PermissionError("question card signature mismatch")
        if resumed_by:
            return result("already_submitted", "submitted", "该选择已经处理。", "已受理")
        if (not current or not memory_clear.context_task_current(conn, (*principal.scope, chat), callback.batch_id)
                or not model_cipher.credential_is_current(conn, principal, grant)):
            return result("expired", "expired", "该选择已失效，请重新发起。", "已失效")
        if delivery not in {"ACCEPTED", "DELIVERED"}:
            raise PermissionError("question card delivery not accepted")
        # The Worker signs displayed indices. The Bot never has to decrypt the prompt
        # with the Worker-only OAuth key.
        custom_text = getattr(callback, "custom_text", None)
        reset = getattr(callback, "reset_token", None) if not callback.cancelled else None
        if reset and not compare_digest(reset, model_cipher.question_card_token(
                principal, callback.batch_id, RESET_TIME_FIELD)):
            raise PermissionError("time reset signature mismatch")
        if custom_text == RESET_TIME_ANSWER:
            raise PermissionError("reserved time reset answer")
        keys = []
        for value in callback.selected_indices:
            match = re.fullmatch(r"([SM][0-7])-([A-Za-z0-9_-]{22})", value)
            if not match or not compare_digest(
                match[2], model_cipher.question_card_token(principal, callback.batch_id, match[1]),
            ):
                break
            keys.append(match[1])
        if not callback.cancelled and not reset:
            if not custom_text and (
                not keys or len(keys) != len(callback.selected_indices) or len(keys) != len(set(keys))
                or (len(keys) > 1 and any(key[0] != "M" for key in keys))
            ):
                return result("invalid_selection", "pending", "请选择有效选项（或点选其他时间）后重新提交。", "待选择")
        if reset:
            # Keep this card active (resumed_by stays NULL) and let Worker refresh the
            # same card in-place with rotated field names so controls return to default.
            _receive(
                conn,
                InboundEvent(*scope, f"{QUESTION_RESET_EVENT_PREFIX}{callback.batch_id}:{uuid4().hex[:12]}",
                             actor, chat, "private", "model_query"),
                question=RESET_TIME_ANSWER, cipher=model_cipher, user_action=True,
            )
            return BatchCallbackOutcome("reset", callback.batch_id, {})
        if callback.cancelled:
            answer = "取消"
        elif custom_text:
            answer = custom_text
        else:
            answer = ",".join(chr(65 + int(key[1])) for key in keys)
        task = _receive(conn, InboundEvent(*scope, QUESTION_CHOICE_EVENT_PREFIX + str(callback.batch_id), actor, chat,
                                            "private", "model_query"),
                        question=answer, cipher=model_cipher, user_action=True)
        conn.execute("""
            UPDATE eureka_secrets.meeting_clarifications SET resumed_by=%s
            WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)
        """, (task, *scope, callback.batch_id))
        if callback.cancelled:
            return result("cancelled", "cancelled", "已取消，未执行写入。", "已取消")
        if custom_text:
            return result("submitted", "submitted", f"已选时间：{custom_text}", "已选时间")
        return result("submitted", "submitted", "已选定，详见下方消息。", "已受理")


def question_result_track(conn, principal, task_id, model_cipher):
    """Track only the native form that authentically resumed this same private request."""
    row = conn.execute("""
        SELECT p.task_id, src.conversation_ref, p.credential_ref
        FROM tasks answer JOIN event_inbox dst USING (tenant_id, installation_id, event_key)
        JOIN eureka_secrets.meeting_clarifications p
          ON (p.tenant_id,p.installation_id,p.resumed_by)
             =(answer.tenant_id,answer.installation_id,answer.task_id)
        JOIN tasks origin ON (origin.tenant_id,origin.installation_id,origin.task_id)
                             =(p.tenant_id,p.installation_id,p.task_id)
        JOIN event_inbox src ON (src.tenant_id,src.installation_id,src.event_key)
                                =(origin.tenant_id,origin.installation_id,origin.event_key)
        JOIN reply_outbox o ON (o.tenant_id,o.installation_id,o.task_id)
                               =(origin.tenant_id,origin.installation_id,origin.task_id)
        WHERE (answer.tenant_id,answer.installation_id,answer.task_id)=(%s,%s,%s)
          AND dst.actor_ref=%s AND src.actor_ref=dst.actor_ref
          AND src.conversation_ref=dst.conversation_ref
          AND src.conversation_kind='private' AND dst.conversation_kind='private'
          AND src.command='model_query' AND dst.command='model_query'
          AND dst.event_key=(%s || p.task_id::text) AND o.destination_ref=dst.actor_ref
          AND o.template=%s AND o.delivery_status IN ('ACCEPTED','DELIVERED')
    """, (*principal.scope[:2], task_id, principal.actor, QUESTION_CHOICE_EVENT_PREFIX, PRIVATE_NOTICE)).fetchone()
    if row is None:
        return None
    source, chat, grant = row
    if (not memory_clear.context_task_current(conn, (*principal.scope, chat), source)
            or not model_cipher.credential_is_current(conn, principal, grant)):
        return None
    return f"q{source.hex}-" + model_cipher.question_card_token(principal, source, "track")


def question_choice_source(event_key):
    return UUID(event_key.removeprefix(QUESTION_CHOICE_EVENT_PREFIX)) if event_key.startswith(QUESTION_CHOICE_EVENT_PREFIX) else None


def question_reset_source(event_key):
    if not isinstance(event_key, str) or not event_key.startswith(QUESTION_RESET_EVENT_PREFIX):
        return None
    tail = event_key.removeprefix(QUESTION_RESET_EVENT_PREFIX)
    task_part, sep, nonce = tail.partition(":")
    if not sep or not re.fullmatch(r"[0-9a-f]{1,32}", nonce):
        return None
    try:
        return UUID(task_part)
    except ValueError:
        return None
