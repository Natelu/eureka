import pytest

from eureka.tasks.agent_policy import ExecutionMode, ExecutionPolicy


@pytest.mark.parametrize(("configured", "ready", "expected"), [
    (None, True, ExecutionMode.SINGLE_STEP),
    ("fixed", True, ExecutionMode.WORKFLOW),
    ("loop", True, ExecutionMode.BOUNDED_LOOP),
    ("loop", False, ExecutionMode.SINGLE_STEP),
])
def test_mode_for_conditional_todo(configured, ready, expected):
    policy = ExecutionPolicy(conditional_todo=configured)
    request = "如果今天下午空闲，就帮我列出未完成待办"
    assert policy.for_question(request, checkpoint_ready=ready) is expected
    assert policy.for_question("我今天有什么日程", checkpoint_ready=ready) is ExecutionMode.SINGLE_STEP


@pytest.mark.parametrize(("enabled", "ready", "scoped", "expected"), [
    (True, True, True, ExecutionMode.BOUNDED_LOOP),
    (False, True, True, ExecutionMode.SINGLE_STEP),
    (True, False, True, ExecutionMode.SINGLE_STEP),
    (True, True, False, ExecutionMode.SINGLE_STEP),
])
def test_mode_for_message_search(enabled, ready, scoped, expected):
    policy = ExecutionPolicy(message_search_followup=enabled)
    assert policy.for_message_search(checkpoint_ready=ready, group_scoped=scoped) is expected
