from __future__ import annotations

from collections.abc import Mapping, Sequence

from keeya_api.application.verifier.models import (
    PROVIDER_METADATA_KEY,
    VerifierAgentProfile,
    VerifierAgentResult,
    VerifierAgentRun,
    VerifierEvidenceBundle,
    VerifierRegressionResult,
    compute_evidence_hash,
    normalize_raw_output,
)
from keeya_api.application.verifier.providers.base import (
    VerifierAgentProvider,
    VerifierProviderError,
)
from keeya_api.application.verifier.trigger_policy import (
    should_require_regression_verifier,
    should_require_verifier,
)
from keeya_domain import VerificationStatus

DEFAULT_OCR_HIGH_RISK_PROFILE = VerifierAgentProfile(
    profile_name="ocr_high_risk_v1",
    provider_name="generic_chat_model",
    model="independent-verifier-model",
    model_family="independent-verifier",
    prompt_id="verification.ocr_high_risk",
    prompt_version="2026-04-16.v1",
    output_schema_version="verifier_agent_result.v1",
)


class VerifierAgentOrchestrator:
    def __init__(
        self,
        *,
        profile: VerifierAgentProfile = DEFAULT_OCR_HIGH_RISK_PROFILE,
        provider: VerifierAgentProvider | None = None,
    ) -> None:
        self._profile = profile
        self._provider = provider

    def run(self, evidence: VerifierEvidenceBundle) -> VerifierAgentRun:
        trigger_decision = should_require_verifier(evidence)
        if not trigger_decision.required:
            return VerifierAgentRun(
                required=False,
                trigger_reason_code=None,
                result=None,
                evidence_hash=None,
            )

        evidence_hash = compute_evidence_hash(evidence)
        primary_model_family_unknown = _is_blank(evidence.primary_model_family)
        if not _is_model_family_independent(
            primary_model_family=evidence.primary_model_family,
            verifier_model_family=self._profile.model_family,
        ):
            return VerifierAgentRun(
                required=True,
                trigger_reason_code=trigger_decision.reason_code,
                result=_conservative_result(
                    self._profile,
                    status=VerificationStatus.WARN,
                    reason_code="verifier_model_not_independent",
                    summary=(
                        "Verifier Agent was skipped because the verifier model family "
                        "matches the primary execution model family."
                    ),
                    raw_output={
                        "error": "model_family_not_independent",
                        "primary_model_family": evidence.primary_model_family,
                    },
                    provider_error_code="verifier_model_not_independent",
                ),
                evidence_hash=evidence_hash,
                primary_model_family_unknown=primary_model_family_unknown,
            )

        if self._provider is None:
            return VerifierAgentRun(
                required=True,
                trigger_reason_code=trigger_decision.reason_code,
                result=_conservative_result(
                    self._profile,
                    status=VerificationStatus.WARN,
                    reason_code="verifier_unavailable",
                    summary="Verifier Agent provider is unavailable; human review is required.",
                    raw_output={"error": "provider_not_configured"},
                    provider_error_code="verifier_unavailable",
                ),
                evidence_hash=evidence_hash,
                primary_model_family_unknown=primary_model_family_unknown,
            )

        try:
            raw_output = self._provider.run_agent(
                profile=self._profile,
                evidence=evidence,
            )
        except VerifierProviderError as exc:
            return VerifierAgentRun(
                required=True,
                trigger_reason_code=trigger_decision.reason_code,
                result=_conservative_result(
                    self._profile,
                    status=VerificationStatus.WARN,
                    reason_code=exc.error_code,
                    summary="Verifier Agent provider failed; human review is required.",
                    raw_output={
                        "error": exc.error_code,
                        "message": str(exc),
                    },
                    provider_error_code=exc.error_code,
                ),
                evidence_hash=evidence_hash,
                primary_model_family_unknown=primary_model_family_unknown,
            )
        except Exception as exc:  # pragma: no cover - provider implementations own detail
            # Verifier provider 的异常不能让已完成的业务处理被误判为
            # 成功或失败；这里统一降级为可审计 WARN，由上层保守地进入复核路径。
            return VerifierAgentRun(
                required=True,
                trigger_reason_code=trigger_decision.reason_code,
                result=_conservative_result(
                    self._profile,
                    status=VerificationStatus.WARN,
                    reason_code="verifier_provider_error",
                    summary="Verifier Agent provider failed; human review is required.",
                    raw_output={
                        "error": type(exc).__name__,
                        "message": str(exc),
                    },
                    provider_error_code="verifier_provider_error",
                ),
                evidence_hash=evidence_hash,
                primary_model_family_unknown=primary_model_family_unknown,
            )

        return VerifierAgentRun(
            required=True,
            trigger_reason_code=trigger_decision.reason_code,
            result=_validate_provider_output(self._profile, raw_output),
            evidence_hash=evidence_hash,
            primary_model_family_unknown=primary_model_family_unknown,
        )

    def run_regression(
        self,
        *,
        module_hint: str,
        prompt_ref: Mapping[str, object],
        tool_result: Mapping[str, object],
        runtime_context: Mapping[str, object],
    ) -> VerifierRegressionResult:
        operation = _optional_text(tool_result.get("operation") or tool_result.get("tool_name"))
        trigger_decision = should_require_regression_verifier(
            module_hint=module_hint, operation=operation
        )
        prompt_id = _optional_text(prompt_ref.get("prompt_id"))
        prompt_version = _optional_text(prompt_ref.get("prompt_version"))
        if not trigger_decision.required:
            return VerifierRegressionResult(
                verdict=VerificationStatus.PASS,
                reason_codes=("verifier_not_required",),
                required_action_type=None,
                evidence_links=_evidence_links(tool_result, prompt_id=prompt_id),
                module_hint=module_hint,
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                trigger_reason_code=None,
            )
        verdict = _verification_status(tool_result.get("verdict") or tool_result.get("status"))
        reason_codes = _reason_codes(tool_result.get("reason_codes"))
        if verdict is None or not reason_codes:
            return VerifierRegressionResult(
                verdict=VerificationStatus.WARN,
                reason_codes=("verifier_evidence_incomplete",),
                required_action_type="human_review",
                evidence_links=_evidence_links(tool_result, prompt_id=prompt_id),
                module_hint=module_hint,
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                trigger_reason_code=trigger_decision.reason_code,
                provider_error_code="verifier_evidence_incomplete",
            )
        return VerifierRegressionResult(
            verdict=verdict,
            reason_codes=reason_codes,
            required_action_type=_required_action_for_verdict(verdict, tool_result),
            evidence_links=_evidence_links(tool_result, prompt_id=prompt_id),
            module_hint=module_hint,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
            trigger_reason_code=trigger_decision.reason_code,
            provider_error_code=_optional_text(tool_result.get("provider_error_code")),
        )


def _validate_provider_output(
    profile: VerifierAgentProfile,
    raw_output: Mapping[str, object],
) -> VerifierAgentResult:
    metadata = _provider_metadata(raw_output)
    try:
        status = VerificationStatus(str(raw_output.get("status")))
        if status is VerificationStatus.PENDING:
            raise ValueError("pending is not a Verifier terminal status")
        reason_code = _required_text(raw_output, "reason_code")
        summary = _required_text(raw_output, "summary")
        suggested_action = _required_text(raw_output, "suggested_action")
        conflict_detected = raw_output.get("conflict_detected")
        if not isinstance(conflict_detected, bool):
            raise ValueError("conflict_detected must be a boolean")
        evidence_refs = _string_tuple(raw_output.get("evidence_refs"))
    except Exception as exc:
        return _conservative_result(
            profile,
            status=VerificationStatus.WARN,
            reason_code="verifier_schema_invalid",
            summary="Verifier Agent returned invalid schema; human review is required.",
            raw_output={
                "error": type(exc).__name__,
                "message": str(exc),
                "raw_output": normalize_raw_output(raw_output),
            },
            latency_ms=_optional_int(metadata.get("latency_ms")),
            token_in=_optional_int(metadata.get("token_in")),
            token_out=_optional_int(metadata.get("token_out")),
            provider_error_code="verifier_schema_invalid",
        )

    return VerifierAgentResult(
        profile_name=profile.profile_name,
        provider_name=profile.provider_name,
        model=profile.model,
        model_family=profile.model_family,
        prompt_id=profile.prompt_id,
        prompt_version=profile.prompt_version,
        output_schema_version=profile.output_schema_version,
        status=status,
        reason_code=reason_code,
        summary=summary,
        suggested_action=suggested_action,
        conflict_detected=conflict_detected,
        evidence_refs=evidence_refs,
        raw_output=normalize_raw_output(raw_output),
        latency_ms=_optional_int(metadata.get("latency_ms")),
        token_in=_optional_int(metadata.get("token_in")),
        token_out=_optional_int(metadata.get("token_out")),
        provider_error_code=_optional_text(metadata.get("provider_error_code")),
    )


def _conservative_result(
    profile: VerifierAgentProfile,
    *,
    status: VerificationStatus,
    reason_code: str,
    summary: str,
    raw_output: Mapping[str, object],
    latency_ms: int | None = None,
    token_in: int | None = None,
    token_out: int | None = None,
    provider_error_code: str | None = None,
) -> VerifierAgentResult:
    return VerifierAgentResult(
        profile_name=profile.profile_name,
        provider_name=profile.provider_name,
        model=profile.model,
        model_family=profile.model_family,
        prompt_id=profile.prompt_id,
        prompt_version=profile.prompt_version,
        output_schema_version=profile.output_schema_version,
        status=status,
        reason_code=reason_code,
        summary=summary,
        suggested_action="human_review",
        conflict_detected=True,
        evidence_refs=(),
        raw_output=normalize_raw_output(raw_output),
        latency_ms=latency_ms,
        token_in=token_in,
        token_out=token_out,
        provider_error_code=provider_error_code,
    )


def _required_text(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or value.strip() == "":
        raise ValueError(f"{key} must be a nonblank string")
    return value.strip()


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ValueError("evidence_refs must be a string list")
    return tuple(str(item) for item in value)


def _verification_status(value: object) -> VerificationStatus | None:
    try:
        status = VerificationStatus(str(value))
    except ValueError:
        return None
    if status is VerificationStatus.PENDING:
        return None
    return status


def _reason_codes(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value.strip(),) if value.strip() else ()
    if not isinstance(value, Sequence) or isinstance(value, (bytes, bytearray)):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def _evidence_links(
    tool_result: Mapping[str, object],
    *,
    prompt_id: str | None,
) -> tuple[str, ...]:
    raw_links = tool_result.get("evidence_links") or tool_result.get("evidence_refs")
    if isinstance(raw_links, str) and raw_links.strip():
        return (raw_links.strip(),)
    if isinstance(raw_links, Sequence) and not isinstance(raw_links, (bytes, bytearray, str)):
        links = tuple(str(item).strip() for item in raw_links if str(item).strip())
        if links:
            return links
    return (f"prompt:{prompt_id}",) if prompt_id else ()


def _required_action_for_verdict(
    verdict: VerificationStatus,
    tool_result: Mapping[str, object],
) -> str | None:
    required_action = _optional_text(tool_result.get("required_action_type"))
    if required_action is not None:
        return required_action
    if verdict in {VerificationStatus.WARN, VerificationStatus.FAIL}:
        return "human_review"
    return None


def _is_model_family_independent(
    *,
    primary_model_family: str | None,
    verifier_model_family: str,
) -> bool:
    if _is_blank(primary_model_family):
        return True
    primary_family = str(primary_model_family).strip().casefold()
    return primary_family != verifier_model_family.strip().casefold()


def _provider_metadata(raw_output: Mapping[str, object]) -> Mapping[str, object]:
    metadata = raw_output.get(PROVIDER_METADATA_KEY)
    if isinstance(metadata, Mapping):
        # metadata 只承载 provider 运行指标，不参与 Verifier 输出 schema
        # 校验；这里以只读 Mapping 形式提取，避免模型多余字段影响业务状态判断。
        return metadata
    return {}


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _optional_text(value: object) -> str | None:
    text = "" if value is None else str(value).strip()
    return text or None


def _is_blank(value: str | None) -> bool:
    return value is None or value.strip() == ""
