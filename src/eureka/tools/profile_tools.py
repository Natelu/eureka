"""Model-facing tools for directory self-check and organization colleague search."""

from eureka.integrations.dingtalk.dws_contacts import CONTACT_DETAIL_FIELDS
from eureka.tools.gateway import CONTACT_SEARCH_TOOL, SELF_PROFILE_TOOL
from eureka.tools.gateway_contacts import CONTACT_DETAIL_TOOL
import re
from eureka.tools.proposals import ModelTool, ToolProposal
from eureka.workplace.query import name_key

CONTACT_SEARCH_FUNCTION = "search_org_contacts"


def _parse_contact_search_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or set(arguments.keys()) != {"name"}:
        raise ValueError("unexpected contact search arguments")
    raw_name = arguments["name"]
    if not isinstance(raw_name, str) or "\n" in raw_name or "\r" in raw_name:
        raise ValueError("invalid contact search name")
    cleaned = raw_name.strip()
    if not cleaned or len(cleaned) > 60 or not name_key(cleaned):
        raise ValueError("invalid contact search name")
    return ToolProposal(CONTACT_SEARCH_TOOL, contact_query=cleaned)


SELF_PROFILE = ModelTool(
    "check_my_directory_permission",
    SELF_PROFILE_TOOL,
    "Verify access to the current employee's own directory data",
    {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
)

CONTACT_SEARCH = ModelTool(
    CONTACT_SEARCH_FUNCTION,
    CONTACT_SEARCH_TOOL,
    "Search colleagues in the requester's current DingTalk organization directory by name "
    "(e.g. '帮我找李明', '找一下王芳', '查一下张伟在哪个部门'). "
    "Pass only the colleague's name or search keyword in `name`.",
    {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Colleague's name or keyword to look up in the organization directory (1-60 chars).",
            },
        },
        "required": ["name"],
        "additionalProperties": False,
    },
    parse_arguments=_parse_contact_search_args,
)



def _parse_verified_contact_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or arguments.keys() != {"name", "job_number"}:
        raise ValueError("expected a name and job number")
    job_number = arguments["job_number"]
    if (not isinstance(job_number, str) or not 1 <= len(job_number) <= 64
            or not job_number.isprintable() or any(char.isspace() for char in job_number)):
        raise ValueError("invalid job number")
    name = _parse_contact_search_args({"name": arguments["name"]}).contact_query
    return ToolProposal(CONTACT_SEARCH_TOOL, contact_query=name, contact_job_number=job_number)


CONTACT_VERIFY_FROM_EVIDENCE = ModelTool(
    CONTACT_SEARCH.name, CONTACT_SEARCH.tool_id,
    "Verify the department of a colleague named with a job number in the same line of approved evidence. "
    "Use the exact name and job number from that evidence.",
    {"type": "object", "properties": {
        "name": {"type": "string"}, "job_number": {"type": "string"},
    }, "required": ["name", "job_number"], "additionalProperties": False},
    parse_arguments=_parse_verified_contact_args,
)


def _parse_contact_detail_args(arguments) -> ToolProposal:
    if not isinstance(arguments, dict) or arguments.keys() != {"context_ref", "fields"}:
        raise ValueError("unexpected contact detail arguments")
    ref, fields = arguments["context_ref"], arguments["fields"]
    if (not isinstance(ref, str) or not re.fullmatch(r"C(?:[1-9][0-9]*|-[a-zA-Z0-9_-]+)", ref)
            or len(ref) > 100):
        raise ValueError("invalid contact context reference")
    if (not isinstance(fields, list) or not fields or len(fields) > len(CONTACT_DETAIL_FIELDS)
            or not all(isinstance(key, str) and key in CONTACT_DETAIL_FIELDS for key in fields)
            or len(fields) != len(set(fields))):
        raise ValueError("invalid requested contact detail fields")
    return ToolProposal(CONTACT_DETAIL_TOOL, context_ref=ref, contact_detail_fields=tuple(fields))


CONTACT_DETAIL = ModelTool(
    "get_org_contact_details",
    CONTACT_DETAIL_TOOL,
    "Read explicitly requested fields for a single resolved colleague from the requester's current "
    "organization directory. Use only a contact reference supplied by the server, never a raw employee ID. "
    "For a named colleague search first; if ambiguous, ask which colleague before reading details. "
    "Select only requested fields. Direct manager, department leader and director are distinct relationships; "
    "unsupported or invisible fields must remain unknown and must not be inferred.",
    {
        "type": "object",
        "properties": {
            "context_ref": {"type": "string", "description": "Server-provided resolved contact reference."},
            "fields": {
                "type": "array",
                "items": {"type": "string", "enum": list(CONTACT_DETAIL_FIELDS)},
                "minItems": 1,
                "maxItems": len(CONTACT_DETAIL_FIELDS),
            },
        },
        "required": ["context_ref", "fields"],
        "additionalProperties": False,
    },
    parse_arguments=_parse_contact_detail_args,
)
