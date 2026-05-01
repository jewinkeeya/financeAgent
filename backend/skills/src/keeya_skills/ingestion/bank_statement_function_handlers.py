from __future__ import annotations

from collections.abc import Mapping

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.bank_statement_service import run_parse_bank_statement
from keeya_skills.result import SkillResult


def parse_bank_statement(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    return run_parse_bank_statement(context, arguments)
