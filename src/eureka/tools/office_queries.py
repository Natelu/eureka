"""Reference-only contracts. The Worker supplies the authorized resource, never the model."""
from eureka.tools.proposals import ModelTool, ToolProposal


def _reference_tool(name, tool_id, label, limit=10):
    def parse(data):
        if not isinstance(data, dict) or data.keys() != {"position"}:
            raise ValueError("expected a displayed position")
        index = data["position"]
        if type(index) is not int or not 1 <= index <= limit:
            raise ValueError("invalid displayed position")
        return ToolProposal(tool_id, position=index)

    return ModelTool(name, tool_id, label, {
        "type": "object", "properties": {"position": {"type": "integer", "minimum": 1, "maximum": limit}},
        "required": ["position"], "additionalProperties": False,
    }, parse)


MESSAGE_CONTEXT = _reference_tool("read_message_context", "workplace.messages.read_context",
                                  "Read neighbors of a previously displayed group message.", limit=15)
CALENDAR_DETAIL = _reference_tool("get_my_calendar_event", "workplace.calendar.get_event",
                                  "Read details of a previously displayed calendar event.")
