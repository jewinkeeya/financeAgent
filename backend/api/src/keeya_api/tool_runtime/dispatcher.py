from collections.abc import Mapping

from keeya_api.tool_runtime.registry import get_function_handler
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult


def dispatch_tool_call(
    function_name: str,
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    handler = get_function_handler(function_name)
    return handler(context, arguments)
