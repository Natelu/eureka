import json
from types import SimpleNamespace

import pytest

from eureka.agent.conversation import ConversationContext
from eureka.agent.loop_memory import LoopMemory
from eureka.agent.session import SessionView


@pytest.mark.parametrize("legacy", [True, False])
def test_calendar_ids_survive_server_resume_only(legacy):
    refs = ["private-event", "", "private-event-3"]
    saved = {"permissions": [], "facts": {"step_1_events": "10:00 例会"}}
    target = saved["facts"] if legacy else saved
    target["latest_calendar_refs"] = refs
    caps = SimpleNamespace(to_planner_kwargs=lambda: {})
    memory = LoopMemory.restore(saved, caps)
    for projection in (memory.project(), ConversationContext(SessionView(())).project(memory)):
        assert "private-event" not in json.dumps(projection)
        assert "latest_calendar_refs" not in projection
        assert projection["step_1_events"] == "10:00 例会"
    checkpoint = json.loads(json.dumps(memory.snapshot()))
    assert "latest_calendar_refs" not in checkpoint["facts"]
    assert LoopMemory.restore(checkpoint, caps).latest_calendar_refs == refs
