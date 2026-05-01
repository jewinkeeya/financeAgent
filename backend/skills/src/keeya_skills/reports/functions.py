from collections.abc import Mapping

from keeya_skills.base import FunctionHandler
from keeya_skills.context import SkillContext
from keeya_skills.reports.service import build_generate_report_payload
from keeya_skills.result import SkillResult


def generate_report(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    payload = build_generate_report_payload(context, arguments)
    result_status = payload.get("result_status")
    status = str(result_status) if isinstance(result_status, str) else "ok"
    return SkillResult(
        skill="reports",
        action="generate_report",
        status=status,
        payload=payload,
    )


FUNCTIONS: dict[str, FunctionHandler] = {
    "generate_report": generate_report,
}
