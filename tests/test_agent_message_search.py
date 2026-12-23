from datetime import date, datetime, timezone

from eureka.integrations.dingtalk.dws_messages import MessageSearchHit
from eureka.tasks.agent_message_search import merge_scoped_message_evidence, restrict_group_search_outcome
from eureka.tools.gateway import MessageSearchOutcome


def test_merge_scoped_message_evidence_keeps_distinct_hits_and_marks_conflicts():
    day = date(2026, 12, 9)
    t1 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)
    h1 = MessageSearchHit("m1", "cid-1", "评审群", False, t1, "张三", "见 DEC-42")
    h2 = MessageSearchHit("m2", "cid-1", "评审群", False, t2, "李四", "DEC-42 结论：通过")

    first = MessageSearchOutcome("ok", keyword="评审", hits=(h1,), date_range=(day, day), group_ref="cid-1")
    second = MessageSearchOutcome("ok", keyword="DEC-42", hits=(h2,), date_range=(day, day), group_ref="cid-1")
    merged = merge_scoped_message_evidence(first, second, "DEC-42")
    assert merged.status == "ok"
    assert merged.hits == (h2, h1)
    assert merged.followup_keyword == "DEC-42"

    # Cross-group merge is rejected fail-closed
    other = MessageSearchOutcome("ok", keyword="DEC-42", hits=(h2,), date_range=(day, day), group_ref="cid-2")
    assert merge_scoped_message_evidence(first, other, "DEC-42").status == "unavailable"


def test_restrict_group_search_outcome_blocks_other_groups():
    day = date(2026, 12, 9)
    out = MessageSearchOutcome("ok", keyword="评审", hits=(), date_range=(day, day), group_ref="cid-2")
    assert restrict_group_search_outcome(out, "cid-1").status == "unavailable"
    assert restrict_group_search_outcome(out, "cid-2") == out
