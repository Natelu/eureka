"""Select an execution mode from task complexity and enabled capabilities."""
from dataclasses import dataclass
from enum import Enum

from eureka.tasks.conditional_todo import is_conditional_todo


class ExecutionMode(Enum):
    SINGLE_STEP = "single_step"
    WORKFLOW = "workflow"
    BOUNDED_LOOP = "bounded_loop"


@dataclass(frozen=True)
class ExecutionPolicy:
    conditional_todo: str | None = None
    message_search_followup: bool | str = False

    def for_question(self, question: str, *, checkpoint_ready: bool) -> ExecutionMode:
        if checkpoint_ready and self.conditional_todo and is_conditional_todo(question):
            if self.conditional_todo == "loop":
                return ExecutionMode.BOUNDED_LOOP
            return ExecutionMode.WORKFLOW
        return ExecutionMode.SINGLE_STEP

    def for_message_search(self, *, checkpoint_ready: bool, group_scoped: bool) -> ExecutionMode:
        if checkpoint_ready and group_scoped:
            if self.message_search_followup == "fixed":
                return ExecutionMode.WORKFLOW
            if self.message_search_followup is True or self.message_search_followup == "loop":
                return ExecutionMode.BOUNDED_LOOP
        return ExecutionMode.SINGLE_STEP
