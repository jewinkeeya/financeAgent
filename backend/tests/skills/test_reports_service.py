"""reports skill 权限收窄测试。"""

from __future__ import annotations

from keeya_skills.reports.service import build_generate_report_payload
from keeya_skills.context import SkillContext


def test_reports_skill_preserves_narrowed_allowed_actions_from_metadata() -> None:
    context = SkillContext(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={"allowed_actions": ["task.view_self"]},
    )
    result = build_generate_report_payload(context, {"report_family": "operating", "report_type": "profit_loss"})
    assert result["result_status"] == "error"


def test_reports_skill_respects_full_hardcoded_actions_without_metadata() -> None:
    context = SkillContext(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )
    result = build_generate_report_payload(context, {"report_family": "operating", "report_type": "profit_loss"})
    assert result["result_status"] != "rejected"
