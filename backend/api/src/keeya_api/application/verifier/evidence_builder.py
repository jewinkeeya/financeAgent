from __future__ import annotations

from collections.abc import Mapping, Sequence

from keeya_api.application.verifier.models import VerifierEvidenceBundle
from keeya_domain import VerificationStatus


def build_ocr_verifier_evidence(
    *,
    job_id: str,
    job_version: int,
    company_id: str,
    source_file_id: str,
    source_channel: str,
    prompt_version: str | None,
    checker_name: str,
    checker_status: VerificationStatus,
    checker_reason_codes: tuple[str, ...],
    checker_summary: str,
    checker_failure_type: str | None,
    checker_required_action_type: str | None,
    skill_payload: Mapping[str, object],
) -> VerifierEvidenceBundle:
    # OCR Verifier 的证据包只来自本次 worker 已取得的结构化结果和
    # Checker 输出。它不回查正式业务表、不读取聊天上下文，也不把 source_file
    # 内容重新交给模型自由发挥，避免 Verifier 变成第二条不可控业务执行路径。
    model = _optional_text(skill_payload.get("model_version"))
    model_provider = _optional_text(skill_payload.get("model_provider")) or _provider_for_model(
        model
    )
    model_family = _optional_text(skill_payload.get("model_family")) or _family_for_model(model)
    primary_status = _optional_verification_status(
        skill_payload.get("primary_verification_status")
    )
    return VerifierEvidenceBundle(
        job_id=job_id,
        job_version=job_version,
        job_type="invoice_ocr",
        company_id=company_id,
        business_ref_type="source_file",
        business_ref_id=source_file_id,
        source_channel=source_channel,
        primary_model_provider=model_provider,
        primary_model_family=model_family,
        primary_model=model,
        primary_prompt_version=prompt_version,
        primary_verification_status=primary_status,
        checker_name=checker_name,
        checker_status=checker_status,
        checker_reason_codes=checker_reason_codes,
        checker_summary=checker_summary,
        checker_failure_type=checker_failure_type,
        checker_required_action_type=checker_required_action_type,
        extracted_fields=_extracted_fields(skill_payload),
        source_evidence={
            "source_file_id": source_file_id,
            "checker": _mapping_value(skill_payload.get("checker")),
        },
        verification_question=(
            "Verify whether the OCR output should remain blocked, warn, or pass "
            "based only on the supplied evidence bundle."
        ),
        trigger_flags=_trigger_flags(skill_payload),
    )


def _extracted_fields(payload: Mapping[str, object]) -> Mapping[str, object]:
    normalized_values = _mapping_value(payload.get("normalized_values"))
    if normalized_values:
        return normalized_values
    raw_values = _mapping_value(payload.get("raw_values"))
    if raw_values:
        return raw_values
    return {}


def _trigger_flags(payload: Mapping[str, object]) -> tuple[str, ...]:
    flags: list[str] = []
    if payload.get("verifier_required") is True:
        flags.append("verifier_required")
    checker = _mapping_value(payload.get("checker"))
    if checker.get("verifier_required") is True:
        flags.append("verifier_required")
    raw_flags = payload.get("verifier_trigger_flags")
    if isinstance(raw_flags, Sequence) and not isinstance(raw_flags, (str, bytes)):
        flags.extend(str(flag) for flag in raw_flags if str(flag))
    return tuple(dict.fromkeys(flags))


def _mapping_value(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        return {}
    return {str(key): item for key, item in value.items()}


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_verification_status(value: object) -> VerificationStatus | None:
    if value is None:
        return None
    try:
        status = VerificationStatus(str(value))
    except ValueError:
        return None
    return None if status is VerificationStatus.PENDING else status


def _family_for_model(model: str | None) -> str | None:
    if model is None:
        return None
    normalized = model.casefold()
    if "gemini" in normalized:
        return "gemini"
    if "claude" in normalized:
        return "claude"
    if "gpt" in normalized or "openai" in normalized:
        return "openai"
    first_segment = normalized.split("-", maxsplit=1)[0].strip()
    return first_segment or None


def _provider_for_model(model: str | None) -> str | None:
    family = _family_for_model(model)
    if family == "gemini":
        return "google"
    if family == "claude":
        return "anthropic"
    if family == "openai":
        return "openai"
    return None
