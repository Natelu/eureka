"""Calendar attendee delta contracts: isolated fixtures, no real provider writes."""
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from zoneinfo import ZoneInfo

import pytest

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import OwnCalendarSource, _event
from eureka.integrations.dingtalk import calendar_write as write
from eureka.tasks.calendar_request import parse_calendar_request, serialize_calendar_request
from eureka.tools.calendar_tools import CALENDAR_UPDATE_TOOL, calendar_manage_tool
from eureka.tools.gateway_calendar import _resolve_participant_change

SOURCE = OwnCalendarSource(Principal("T", "I", "A"), "union-self", "main", "fixture-token", lambda: True)
ZONE = ZoneInfo("Asia/Shanghai")
ATTENDEE = {"union_id": "union-new", "name": "测试同事"}


def detail(ids=("union-old",), **extra):
    return {
        "id": "evt-1", "summary": "测试会议", "isAllDay": False,
        "organizer": {"self": True, "id": "union-self"},
        "attendees": [{"id": "union-self", "self": True}] + [{"id": uid} for uid in ids],
        "start": {"dateTime": "2026-12-04T10:00:00+08:00", "timeZone": "Asia/Shanghai"},
        "end": {"dateTime": "2026-12-04T11:00:00+08:00", "timeZone": "Asia/Shanghai"},
        "location": {"displayName": "测试地点"},
        "onlineMeetingInfo": {"type": "dingtalk", "confId": "fixture-conf"},
        "updateTime": "before", **extra,
    }


def plan(action, before):
    guard = write.calendar_participant_guard(SOURCE, before, action, [ATTENDEE])
    return write.calendar_participant_plan(
        SOURCE, action=action, event_id="evt-1", summary="测试会议",
        start=datetime(2026, 12, 4, 10, tzinfo=ZONE), end=datetime(2026, 12, 4, 11, tzinfo=ZONE),
        time_zone=ZONE.key, attendees=[ATTENDEE], participant_guard=guard,
    )


@pytest.mark.parametrize("action,initial,final,path,key", [
    ("add_attendees", ("union-old",), ("union-old", "union-new"), "/attendees", "attendeesToAdd"),
    ("remove_attendees", ("union-old", "union-new"), ("union-old",), "/attendees/batchRemove", "attendeesToRemove"),
    ("add_attendees", (), ("union-new",), "/attendees", "attendeesToAdd"),
    ("remove_attendees", ("union-new",), (), "/attendees/batchRemove", "attendeesToRemove"),
])
def test_delta_plan_and_exact_readback(monkeypatch, action, initial, final, path, key):
    before = detail(initial)
    p = plan(action, before)
    assert p.resource == "/v1.0/calendar/users/union-self/calendars/main/events/evt-1" + path
    assert write._request_body(SOURCE, p) == {key: [{"id": "union-new"}]}
    monkeypatch.setattr(write, "fetch_calendar_event_detail", Mock(return_value=before))
    assert write.meeting_mutation_is_current(SOURCE, p)
    after = detail(final, updateTime="after")
    assert write.observed_calendar_plan(SOURCE, p, "evt-1", after) == p
    assert write.observed_calendar_plan(SOURCE, p, "evt-1", before) is None
    assert write.observed_calendar_plan(SOURCE, p, "evt-1", detail(final + ("other",))) is None
    changed_location = deepcopy(after)
    changed_location["location"]["displayName"] = "别处"
    assert write.observed_calendar_plan(SOURCE, p, "evt-1", changed_location) is None
    changed_link = deepcopy(after)
    changed_link["onlineMeetingInfo"]["confId"] = "unexpected"
    assert write.observed_calendar_plan(SOURCE, p, "evt-1", changed_link) is None
    monkeypatch.setattr(write, "fetch_calendar_event_detail", Mock(return_value=detail(initial, updateTime="changed")))
    assert not write.meeting_mutation_is_current(SOURCE, p)


def test_guard_rejects_nonorganizer_recurring_incomplete_and_duplicate():
    assert write.calendar_participant_guard(SOURCE, detail(organizer={"self": False}), "add_attendees", [ATTENDEE]) is None
    assert write.calendar_participant_guard(SOURCE, detail(recurrence={"fixture": True}), "add_attendees", [ATTENDEE]) is None
    assert write.calendar_participant_guard(SOURCE, detail(ids=tuple(str(i) for i in range(499))), "add_attendees", [ATTENDEE]) is None
    assert write.calendar_participant_guard(SOURCE, detail(("union-new",)), "add_attendees", [ATTENDEE]) is None
    assert write.calendar_participant_guard(SOURCE, detail(), "remove_attendees", [ATTENDEE]) is None
    assert write.calendar_participant_guard(SOURCE, detail(), "add_attendees", [{"union_id": "union-self"}]) is None


def test_dedicated_mutation_dispatched_once_with_status_only_receipt(monkeypatch):
    p = plan("add_attendees", detail())
    conn = MagicMock()
    lease = Mock()
    monkeypatch.setattr(write, "_matches_task", Mock(return_value=True))
    monkeypatch.setattr(write, "fetch_calendar_event_detail", Mock(return_value=detail()))
    reserve = Mock(side_effect=["op", None])
    monkeypatch.setattr(write, "reserve_write", reserve)
    record = Mock(return_value=True)
    monkeypatch.setattr(write, "record_write_receipt", record)
    provider = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(write, "_provider_response", provider)
    assert write.submit_calendar_write(conn, lease, SOURCE, p) == "op"
    assert write.submit_calendar_write(conn, lease, SOURCE, p) is None
    provider.assert_called_once_with(write.requests.post, SOURCE, p.resource, json={"attendeesToAdd": [{"id": "union-new"}]})
    record.assert_called_once_with(conn, lease, "op", "evt-1")


def test_drift_and_unknown_result_never_dispatch_again(monkeypatch):
    p = plan("remove_attendees", detail(("union-old", "union-new")))
    conn, lease = MagicMock(), Mock()
    monkeypatch.setattr(write, "_matches_task", Mock(return_value=True))
    reserve = Mock(side_effect=["op", None])
    monkeypatch.setattr(write, "reserve_write", reserve)
    provider = Mock(return_value=None)
    monkeypatch.setattr(write, "_provider_response", provider)
    record = Mock(return_value=True)
    monkeypatch.setattr(write, "record_write_receipt", record)
    monkeypatch.setattr(write, "fetch_calendar_event_detail", Mock(return_value=detail(("union-old",))))
    assert write.submit_calendar_write(conn, lease, SOURCE, p) is None
    reserve.assert_not_called()
    provider.assert_not_called()
    monkeypatch.setattr(write, "fetch_calendar_event_detail", Mock(return_value=detail(("union-old", "union-new"))))
    assert write.submit_calendar_write(conn, lease, SOURCE, p) == "op"
    assert write.submit_calendar_write(conn, lease, SOURCE, p) is None
    provider.assert_called_once()
    record.assert_called_once_with(conn, lease, "op", None)


def test_model_parser_only_exposes_participant_enum_when_enabled():
    args = {"action": "add_attendees", "target_start_date": "2026-12-04",
            "target_end_date": "2026-12-04", "attendee_names": ["测试同事"]}
    enabled = calendar_manage_tool(True)
    result = enabled.parse_arguments(args)
    assert result.tool_id == CALENDAR_UPDATE_TOOL
    assert result.calendar_attendee_names == ("测试同事",)
    assert result.calendar_modify["action"] == "add_attendees"
    assert result.calendar_modify["select_one"] is True
    with pytest.raises(ValueError):
        calendar_manage_tool(False).parse_arguments(args)
    with pytest.raises(ValueError):
        enabled.parse_arguments(args | {"new_location": "别处"})
    with pytest.raises(ValueError):
        enabled.parse_arguments(args | {"attendee_names": []})
    with pytest.raises(ValueError):
        enabled.parse_arguments(args | {"event_id": "untrusted-id"})


def test_gateway_builds_confirmed_delta_only_after_all_contacts_resolved(monkeypatch):
    from eureka.tools import gateway_calendar as gateway

    contact = SimpleNamespace(staff=[{"staff_id": "staff-new", "name": "测试同事", "hint": "测试部门"}],
                              error=None, ambiguous=[], partial=[], missing=[])
    monkeypatch.setattr(gateway, "resolve_named_staff", Mock(return_value=contact))
    monkeypatch.setattr("eureka.tools.gateway.resolve_staff_union_ids", Mock(return_value={"staff-new": "union-new"}))
    dws = Mock()
    dws.allows.return_value = True
    oauth = SimpleNamespace(client_id="fixture-app", client_secret="fixture-secret")
    before = detail()
    result, raw = _resolve_participant_change(SOURCE, oauth, _event(before), before, {"action": "add_attendees"},
                                              ("测试同事",), None, dws, ZONE)
    assert result == "proposal", raw
    req = parse_calendar_request(raw)
    assert req["attendees"] == [ATTENDEE | {"hint": "测试部门"}]
    assert req["participant_guard"]["before_count"] == 1
    with pytest.raises(ValueError):
        import json
        serialize_calendar_request(json.loads(raw) | {"description": "unrelated edit"})
    contact.missing = ["其他人"]
    result, _ = _resolve_participant_change(SOURCE, oauth, _event(before), before, {"action": "add_attendees"},
                                            ("测试同事", "其他人"), None, dws, ZONE)
    assert result == "notice"


# Reuse the repository's isolated temporary PostgreSQL fixture, never the dev cluster.
from test_inbox_postgres import _stage_write, conn, database  # noqa: E402,F401


@pytest.mark.parametrize("action,initial,final,key", [
    ("add_attendees", ("union-old",), ("union-old", "union-new"), "attendeesToAdd"),
    ("remove_attendees", ("union-old", "union-new"), ("union-old",), "attendeesToRemove"),
])
@pytest.mark.parametrize("drift", [False, True])
@pytest.mark.parametrize("interactive", [False, True])
def test_participant_confirmation_worker_single_dispatch_and_readback(conn, monkeypatch, action, initial, final, key, drift, interactive):
    from base64 import b64encode
    from dataclasses import replace
    from urllib.parse import urlsplit
    from uuid import UUID

    from eureka.apps.card_callback import CardCallbackSettings
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.tasks.confirmation_card import ParsedCardCallback, handle_card_click

    from eureka.identity.vault import CredentialCipher
    from eureka.tasks.calendar_confirmation import accept_calendar_confirmation, prepare_calendar_confirmation
    from eureka.tasks.calendar_jobs import COMMAND, process_calendar_write
    from eureka.tasks.delivery import deliver_one

    before, after = detail(initial), detail(final, updateTime="after")
    p = plan(action, before)

    def prepare(session, lease, plan, ref, cipher):
        prepare_calendar_confirmation(session, lease, replace(SOURCE, credential_ref=ref), plan, ref, cipher,
                                      preview_context={"original_time_text": "12月4日 10:00–11:00"})

    actor, _, _ = _stage_write(conn, p, command=COMMAND, prepare=prepare)
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    sender = Mock()
    binding = StreamBinding("T", "I", "bot")
    card_settings = CardCallbackSettings(
        binding=binding, cipher=cipher, callback_url="https://fixture.invalid/callbacks/dingtalk/card",
        callback_path="/callbacks/dingtalk/card", client_id="fixture", client_secret="fixture", dsn="fixture",
    ) if interactive else None
    sender.send_confirmation_card.return_value = ("ACCEPTED", "fixture-card")
    sender.update_confirmation_card.return_value = "ACCEPTED"
    sender.send_calendar_confirmation.return_value = ("ACCEPTED", "fixture-preview")
    sender.send_calendar_verified.return_value = ("ACCEPTED", "fixture-result")
    post = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(write.requests, "post", post)
    monkeypatch.setattr(write.requests, "put", Mock(side_effect=AssertionError("never replace event")))
    monkeypatch.setattr(write.requests, "delete", Mock(side_effect=AssertionError("never delete event")))
    assert deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cipher, card_callback=card_settings)
    post.assert_not_called()
    if interactive:
        card = sender.send_confirmation_card.call_args.kwargs
        text = card["card_data"]["contents"][0]["text"]
        assert "参会人" in text and "测试同事" in text and "union-new" not in text
        assert card["card_data"]["header"]["title"]["text"] == ("请确认添加参会人" if action == "add_attendees" else "请确认移除参会人")
        op = UUID(card["card_biz_id"])
        token = urlsplit(card["callback_url"]).path.rsplit("/",1)[-1]
        callback = ParsedCardCallback("T", op, "A", "confirm")
        assert handle_card_click(conn, binding, token, callback, cipher).status == "confirmed"
        assert handle_card_click(conn, binding, token, callback, cipher).status.startswith("already_")
    else:
        text = sender.send_calendar_confirmation.call_args.args[1]
        assert "参会人" in text and "测试同事" in text and "union-new" not in text
        command, = [line for line in text.splitlines() if line.startswith("/confirm-calendar ")]
        assert accept_calendar_confirmation(conn, actor, "private", command, cipher)
        assert not accept_calendar_confirmation(conn, actor, "private", command, cipher)
    ref, = conn.execute("SELECT credential_ref FROM write_operations").fetchone()
    bound = replace(SOURCE, credential_ref=ref)
    if drift:
        get = Mock(return_value=Mock(status_code=200, json=lambda: detail(initial + ("changed",))))
    else:
        # First read revalidates before dispatch; next read has independent state proof.
        get = Mock(side_effect=[Mock(status_code=200, json=lambda: before),
                                Mock(status_code=200, json=lambda: after)])
    monkeypatch.setattr(write.requests, "get", get)
    resolve_source = Mock(return_value=bound)
    assert process_calendar_write(conn, "T", "I", cipher, resolve_source, pilot_actor="A")
    if drift:
        post.assert_not_called()
        assert conn.execute("SELECT status FROM write_operations").fetchone() == ("CONFIRMED",)
        assert conn.execute("SELECT t.status FROM tasks t JOIN write_operations w USING (tenant_id, installation_id, task_id)").fetchone() == ("FAILED",)
    else:
        post.assert_called_once()
        assert post.call_args.args == ("https://api.dingtalk.com" + p.resource,)
        assert post.call_args.kwargs["json"] == {key: [{"id": "union-new"}]}
        assert conn.execute("SELECT status FROM write_operations").fetchone() == ("VERIFIED",)
        assert conn.execute("SELECT t.status FROM tasks t JOIN write_operations w USING (tenant_id, installation_id, task_id)").fetchone() == ("SUCCEEDED",)
    assert process_calendar_write(conn, "T", "I", cipher, resolve_source, pilot_actor="A") is None
    assert post.call_count == (0 if drift else 1)
    if interactive:
        assert deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cipher, card_callback=card_settings)
        updated_card = sender.update_confirmation_card.call_args.kwargs["card_data"]
        expected = "操作未完成" if drift else ("参会人已添加" if action == "add_attendees" else "参会人已移除")
        assert updated_card["header"]["title"]["text"] == expected
        assert all(c["type"] != "action" for c in updated_card["contents"])



@pytest.mark.parametrize("action,reply", [
    ("add_attendees", "测试翔宇甲"), ("add_attendees", "第二个"),
    ("remove_attendees", "研发二部那个"), ("add_attendees", "native"),
])
def test_ambiguous_participant_reply_resumes_same_event_without_model(conn, database, monkeypatch, action, reply):
    from dataclasses import replace
    import json

    from test_session_memory import enqueue
    from test_dws_docs_postgres import ACTOR_A, _cipher, _grant_employee, _oauth
    from eureka.agent.planner import ChatPlanner
    from eureka.apps.write_pilot import WritePilot
    from eureka.integrations.dingtalk.calendar import CalendarResult
    from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
    from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.model_query import process_model_query
    from eureka.workplace.entities import Candidate, Resolution
    from eureka.tools import gateway_calendar as gateway

    cipher, questions = _cipher(b"1"), _cipher(b"2")
    oauth = _oauth(database, cipher)
    ref = _grant_employee(conn, ACTOR_A, cipher, access="fixture-access")
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}))
    source = replace(SOURCE, credential_ref=ref)
    before = detail(("union-old", "union-new") if action == "remove_attendees" else ("union-old",))
    other = detail(id="evt-other")
    events = Mock(side_effect=[CalendarResult("ok", (_event(before),)),
                               CalendarResult("ok", (_event(before), _event(other)))])
    monkeypatch.setattr(OwnCalendarSource, "list_events", events)
    monkeypatch.setattr("eureka.tools.gateway.resolve_own_calendar", Mock(return_value=source))
    detail_lookup = Mock(return_value=before)
    monkeypatch.setattr("eureka.tools.gateway.fetch_calendar_event_detail", detail_lookup)
    candidates = (Candidate("T", "I", "person", "staff-other", "测试翔宇乙", "研发一部"),
                  Candidate("T", "I", "person", "staff-new", "测试翔宇甲", "研发二部"))
    def search(source, actor, name):
        if name == "翔宇":
            return ContactSearchResult(Resolution("clarify", candidates))
        assert name == "测试翔宇甲"
        return ContactSearchResult(Resolution("resolved", (candidates[1],)))
    monkeypatch.setattr(gateway, "resolve_contact_search", search)
    mapping = Mock(return_value={"staff-new": "union-new"})
    monkeypatch.setattr("eureka.tools.gateway.resolve_staff_union_ids", mapping)
    post = Mock(side_effect=AssertionError("selection does not authorize a write"))
    monkeypatch.setattr(write.requests, "post", post)

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture", "key", runtime_turns=True)
    def model(content, prompt, tools, **kwargs):
        assert "staff-new" not in content + prompt and "evt-1" not in content + prompt
        tool = next(t for t in tools if t.name == "manage_my_calendar_events")
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": tool.name, "arguments": json.dumps({
                "action": action, "target_start_date": "2026-12-04", "target_end_date": "2026-12-04",
                "target_summary": "测试会议", "attendee_names": ["翔宇"],
            })},
        }]}}]}
    model = Mock(side_effect=model)
    monkeypatch.setattr(planner, "_request_selection", model)
    pilot = WritePilot("A", cipher)
    def run():
        return process_model_query(conn, "T", "I", cipher, planner, questions, oauth=oauth,
                                   calendar_actor="A", calendar_pilot=pilot, dws_mcp=dws,
                                   form_card_enabled=reply == "native")

    request = enqueue(conn, chat="dm-A", question="测试会议再加翔宇" if action == "add_attendees" else "移除翔宇")
    assert run() == request
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
    sender = Mock()
    sender.send_calendar_read_result.return_value = ("ACCEPTED", "receipt")
    sender.send_form_card.return_value = ("ACCEPTED", "card")
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors,
                       form_card_enabled=reply == "native", question_card_cipher=questions)
    if reply == "native":
        from eureka.tasks.batch_selection import parse_stream_form_callback
        from eureka.tasks.question_card import handle_question_form_callback
        sent = sender.send_form_card.call_args.kwargs
        body = str(sent["card_param_map"])
        assert "添加参会人" in body and "不会直接修改" in body
        options = json.loads(sent["card_param_map"]["form"])["fields"][0]["options"]
        callback = parse_stream_form_callback({
            "corpId": "T", "userId": "A", "outTrackId": sent["out_track_id"],
            "content": {"params": {"form": {"selected_items": [options[1]["value"]]}}},
        })
        assert handle_question_form_callback(conn, oauth.binding, callback, questions).status == "submitted"
        assert handle_question_form_callback(conn, oauth.binding, callback, questions).status == "already_submitted"
        answered, = conn.execute("SELECT resumed_by FROM eureka_secrets.meeting_clarifications WHERE task_id=%s",
                                 (request,)).fetchone()
    else:
        body = sender.send_calendar_read_result.call_args.args[1]
        answered = enqueue(conn, chat="dm-A", question=reply)
    assert "测试翔宇甲" in body and "测试翔宇乙" in body and "测试会议" in body
    assert "staff-" not in body and "evt-" not in body
    mapping.assert_not_called()
    model.reset_mock(side_effect=True)
    model.side_effect = AssertionError("verified answer must resume without replanning")
    assert run() == answered
    model.assert_not_called()
    assert detail_lookup.call_count == 2
    assert [call.args[1] for call in detail_lookup.call_args_list] == ["evt-1", "evt-1"]
    mapping.assert_called_once_with(oauth.client_id, oauth.client_secret, ["staff-new"])
    child, sealed = conn.execute("SELECT task_id,ciphertext FROM eureka_secrets.calendar_requests").fetchone()
    from eureka.tasks.calendar_request import parse_queued_calendar_request
    request_body, bound_ref = parse_queued_calendar_request(cipher.open_calendar_request(ACTOR_A, child, sealed))
    assert bound_ref == ref
    assert request_body["action"] == action and request_body["event_id"] == "evt-1"
    assert request_body["attendees"][0]["name"] == "测试翔宇甲"
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
    from eureka.tasks.calendar_jobs import process_calendar_write
    assert process_calendar_write(conn, "T", "I", cipher, Mock(return_value=source), pilot_actor="A") == child
    assert conn.execute("SELECT status FROM write_operations").fetchone() == ("WAITING",)
    sender.send_calendar_confirmation.return_value = ("ACCEPTED", "preview")
    assert deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cipher)
    preview = sender.send_calendar_confirmation.call_args.args[1]
    assert "测试翔宇甲" in preview and "测试会议" in preview
    assert "测试翔宇乙" not in preview and "evt-1" not in preview
    post.assert_not_called()


def test_participant_selection_preserves_other_people_and_rejects_ambiguous_full_name():
    from eureka.tools.participant_selection import participant_clarification, selected_participant_change
    from eureka.tools.gateway_contacts import NamedStaffMatches
    from eureka.workplace.entities import Candidate
    original = _event(detail())
    candidates = (Candidate("T", "I", "person", "staff-a", "测试同名", "研发一部"),
                  Candidate("T", "I", "person", "staff-b", "测试同名", "研发二部"))
    matches = NamedStaffMatches(
        staff=[{"name": "已定位员工", "staff_id": "staff-fixed"}],
        ambiguous=[("测试同名", candidates), ("另一人", candidates)],
    )
    clarify = participant_clarification({"action": "add_attendees"}, original, matches)
    assert selected_participant_change(clarify.state, clarify.asked, "测试同名") is None
    assert selected_participant_change(clarify.state, clarify.asked, "安排明天日程") is None
    spec, names, pins = selected_participant_change(clarify.state, clarify.asked, "研发二部那个")
    assert spec["context_refs"] == ["evt-1"]
    assert names == ("已定位员工", "测试同名", "另一人")
    assert pins == {"已定位员工": ["staff-fixed"], "测试同名": ["staff-b"]}
