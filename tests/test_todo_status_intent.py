import pytest

from eureka.tools.todo_tools import is_todo_status_change_request


@pytest.mark.parametrize(("question", "is_change"), [
    ("帮我把测试待办标记为完成", True),
    ("请将这条待办改为未完成", True),
    ("完成这条待办", True),
    ("帮我重新打开这条待办", True),
    ("列出我已完成的待办", False),
    ("创建待办：完成项目汇报", False),
])
def test_explicit_todo_status_change(question, is_change):
    assert is_todo_status_change_request(question) is is_change
