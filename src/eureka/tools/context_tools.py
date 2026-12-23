"""Read-only and evidence-bound controls available in an interactive private turn."""
from eureka.integrations.dingtalk.todo import _validate_due_time, validate_todo_subject
from eureka.tools.proposals import ModelTool, ToolProposal
from eureka.tools.todo_tools import TODO_PROPOSE_TOOL

PROGRESS = "agent.read_write_progress"
COMMANDS = {"calendar": ("calendar_write", "calendar_batch"), "todo": ("todo_write",)}
COMMANDS["latest"] = COMMANDS["calendar"] + COMMANDS["todo"]
_MESSAGE_TODO_KEYS = frozenset({"position", "subject", "due_time", "executor_scope"})


def _progress(args):
    if not isinstance(args, dict) or args.keys() != {"scope"} or args["scope"] not in COMMANDS:
        raise ValueError("invalid operation scope")
    return ToolProposal(PROGRESS, progress_scope=args["scope"])


def _reference(args):
    if not isinstance(args, dict) or "position" not in args or not args.keys() <= _MESSAGE_TODO_KEYS:
        raise ValueError("invalid message reference")
    scope = args.get("executor_scope", "self")
    if scope not in ("self", "current_group"):
        raise ValueError("invalid message todo scope")
    index = args["position"]
    if type(index) is not int or not 0 <= index <= 100:
        raise ValueError("invalid message position")
    subject = None
    if args.get("subject") not in (None, ""):
        raw_subject = args["subject"]
        if not isinstance(raw_subject, str):
            raise ValueError("invalid message todo subject")
        subject = raw_subject.strip()
        validate_todo_subject(subject)
    due_time = None
    if args.get("due_time") not in (None, ""):
        raw_due = args["due_time"]
        due_time = _validate_due_time(raw_due.strip() if isinstance(raw_due, str) else raw_due)
    return ToolProposal(
        TODO_PROPOSE_TOOL,
        previous_message=index,
        todo_assign_source_group=scope == "current_group",
        previous_message_subject=subject,
        previous_message_due_time=due_time,
    )


READ_PROGRESS = ModelTool(
    "read_write_progress", PROGRESS,
    "ONLY call when the user explicitly asks about the progress or confirmation status of a previously submitted "
    "calendar/todo write or confirmation card in this DM (e.g. '提交好了吗', '刚才创建成功了吗', '确认状态', '进度怎么样'). "
    "NEVER call for fragmented replies, option letters/choices (e.g. '选A', '下午3.30，主题用A'), or unclear requests.",
    {"type": "object", "properties": {"scope": {"type": "string", "enum": list(COMMANDS)}},
     "required": ["scope"], "additionalProperties": False}, parse_arguments=_progress,
)
MESSAGE_TODO = ModelTool(
    "propose_todo_from_previous_message", "agent.previous_message_todo",
    "Only for a reference to a previously displayed message. Re-check the original group and message before "
    "drafting a todo. For an explicit request for everyone in that message's group use executor_scope="
    "'current_group' directly. The server verifies the complete roster; do not query group detail first. "
    "Otherwise use self for a personal todo. Position is one-based, 0 only for a unique implicit reference. "
    "Extract concise `subject` and `due_time` (resolved against the message's Beijing timestamp) whenever "
    "the referenced message or user mentions a specific task or deadline.",
    {
        "type": "object",
        "properties": {
            "executor_scope": {"type": "string", "enum": ["self", "current_group"]},
            "position": {"type": "integer", "minimum": 0, "maximum": 100},
            "subject": {
                "type": "string",
                "description": "OPTIONAL. Concise single-line todo title (1-120 chars) derived from the message/request.",
            },
            "due_time": {
                "type": ["string", "null"],
                "description": (
                    "ISO 8601 datetime with +08:00 offset (e.g. 2026-12-17T18:00:00+08:00, resolving "
                    "relative dates like '明天晚上6点' against the message's Beijing send timestamp) "
                    "when the referenced message or user mentions a date/time/deadline; otherwise null."
                ),
            },
        },
        "required": ["position", "due_time"],
        "additionalProperties": False,
    },
    strict=False,
    parse_arguments=_reference,
)


def context_tools(group_messages, todo_write):
    return [READ_PROGRESS, MESSAGE_TODO] if group_messages and todo_write else [READ_PROGRESS]
