from collections.abc import Callable, Mapping

from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult

FunctionArguments = Mapping[str, object]
FunctionHandler = Callable[[SkillContext, FunctionArguments], SkillResult]


class UnknownFunctionError(KeyError):
    """Raised when a tool runtime requests an unregistered function."""
