"""Model-facing tool for checking access to the employee's own directory data."""

from eureka.tools.gateway import SELF_PROFILE_TOOL
from eureka.tools.proposals import ModelTool


SELF_PROFILE = ModelTool(
    "check_my_directory_permission",
    SELF_PROFILE_TOOL,
    "Verify access to the current employee's own directory data",
    {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
)
