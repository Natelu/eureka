"""Read-only and evidence-bound controls available in an interactive private turn."""
from eureka.tools.proposals import ModelTool, ToolProposal
from eureka.tools.todo_tools import TODO_PROPOSE_TOOL

PROGRESS = "agent.read_write_progress"
COMMANDS = {"calendar": ("calendar_write", "calendar_batch"), "todo": ("todo_write",)}
COMMANDS["latest"] = COMMANDS["calendar"] + COMMANDS["todo"]


def _progress(args):
    if not isinstance(args, dict) or args.keys() != {"scope"} or args["scope"] not in COMMANDS:
        raise ValueError("invalid operation scope")
    return ToolProposal(PROGRESS, progress_scope=args["scope"])


def _reference(args):
    if not isinstance(args, dict) or args.keys() != {"position"}:
        raise ValueError("invalid message reference")
    index = args["position"]
    if type(index) is not int or not 0 <= index <= 100:
        raise ValueError("invalid message position")
    return ToolProposal(TODO_PROPOSE_TOOL, previous_message=index)


READ_PROGRESS = ModelTool(
    "read_write_progress", PROGRESS, "Check my latest operation or confirmation status in this DM without executing it.",
    {"type": "object", "properties": {"scope": {"type": "string", "enum": list(COMMANDS)}},
     "required": ["scope"], "additionalProperties": False}, parse_arguments=_progress,
)
MESSAGE_TODO = ModelTool(
    "propose_todo_from_previous_message", "agent.previous_message_todo",
    "Only for a reference to a previously displayed message. Re-check the original group and message before "
    "drafting a personal todo. Position is one-based, 0 only for a unique implicit reference.",
    {"type": "object", "properties": {"position": {"type": "integer", "minimum": 0, "maximum": 100}},
     "required": ["position"], "additionalProperties": False}, parse_arguments=_reference,
)


def context_tools(group_messages, todo_write):
    return [READ_PROGRESS, MESSAGE_TODO] if group_messages and todo_write else [READ_PROGRESS]
