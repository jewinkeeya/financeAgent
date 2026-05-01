from __future__ import annotations

from collections.abc import Mapping

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.function_runtime_args import with_provider_runtime_arguments
from keeya_skills.ingestion.service import (
    build_confirm_parsed_fields_payload,
    build_parse_invoice_payload,
)
from keeya_skills.result import SkillResult


def parse_invoice_document(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    effective_arguments = with_provider_runtime_arguments(context, arguments)
    payload = build_parse_invoice_payload(context, effective_arguments)

    return SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="ok",
        payload=payload,
    )


def confirm_parsed_fields(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="confirm_parsed_fields",
        status="ok",
        payload=build_confirm_parsed_fields_payload(context, arguments),
    )
