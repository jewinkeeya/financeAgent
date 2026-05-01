from collections.abc import Mapping

from keeya_skills.analysis.service import build_nl_query_payload
from keeya_skills.base import FunctionHandler
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult


def nl_query(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    payload = build_nl_query_payload(context, arguments)
    raw_status = payload.get("status")
    status = str(raw_status) if isinstance(raw_status, str) else "error"
    return SkillResult(
        skill="analysis",
        action="nl_query",
        status=status,
        payload=payload,
    )


FUNCTIONS: dict[str, FunctionHandler] = {
    "nl_query": nl_query,
}
