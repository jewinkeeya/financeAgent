from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from keeya_domain import VerificationStatus

# provider 的 token、latency 和错误码不是 Verifier 业务输出 schema 的一部分。
# 统一放在保留字段中，方便 orchestrator 取审计元数据，同时避免模型把这些字段
# 当作可影响 PASS/WARN/FAIL 的业务证据。
PROVIDER_METADATA_KEY = "_provider_metadata"


@dataclass(frozen=True, slots=True)
class VerifierAgentProfile:
    profile_name: str
    provider_name: str
    model: str
    model_family: str
    prompt_id: str
    prompt_version: str
    output_schema_version: str
    allowed_tools: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VerifierEvidenceBundle:
    job_id: str
    job_version: int
    job_type: str
    company_id: str
    business_ref_type: str
    business_ref_id: str
    source_channel: str
    primary_model_provider: str | None
    primary_model_family: str | None
    primary_model: str | None
    primary_prompt_version: str | None
    checker_name: str
    checker_status: VerificationStatus
    checker_reason_codes: tuple[str, ...]
    checker_summary: str
    checker_failure_type: str | None
    checker_required_action_type: str | None
    extracted_fields: Mapping[str, object]
    source_evidence: Mapping[str, object]
    verification_question: str
    trigger_flags: tuple[str, ...] = ()
    primary_verification_status: VerificationStatus | None = None

    def snapshot(self) -> dict[str, object]:
        # Verifier 只能消费结构化证据快照，不能回读聊天缓存或业务表。
        # 这里把证据包收口成 JSON 安全形态，供 provider、审计 details 和 hash 共用，
        # 避免同一次验证在不同层看到的输入不一致。
        return {
            "job_id": self.job_id,
            "job_version": self.job_version,
            "job_type": self.job_type,
            "company_id": self.company_id,
            "business_ref_type": self.business_ref_type,
            "business_ref_id": self.business_ref_id,
            "source_channel": self.source_channel,
            "primary_model_provider": self.primary_model_provider,
            "primary_model_family": self.primary_model_family,
            "primary_model": self.primary_model,
            "primary_prompt_version": self.primary_prompt_version,
            "primary_verification_status": (
                self.primary_verification_status.value
                if self.primary_verification_status is not None
                else None
            ),
            "checker_name": self.checker_name,
            "checker_status": self.checker_status.value,
            "checker_reason_codes": list(self.checker_reason_codes),
            "checker_summary": self.checker_summary,
            "checker_failure_type": self.checker_failure_type,
            "checker_required_action_type": self.checker_required_action_type,
            "extracted_fields": _json_value(self.extracted_fields),
            "source_evidence": _json_value(self.source_evidence),
            "verification_question": self.verification_question,
            "trigger_flags": list(self.trigger_flags),
        }


@dataclass(frozen=True, slots=True)
class VerifierAgentResult:
    profile_name: str
    provider_name: str
    model: str
    model_family: str
    prompt_id: str
    prompt_version: str
    output_schema_version: str
    status: VerificationStatus
    reason_code: str
    summary: str
    suggested_action: str
    conflict_detected: bool
    evidence_refs: tuple[str, ...]
    raw_output: Mapping[str, object]
    latency_ms: int | None = None
    token_in: int | None = None
    token_out: int | None = None
    provider_error_code: str | None = None


@dataclass(frozen=True, slots=True)
class VerifierTriggerDecision:
    required: bool
    reason_code: str | None
    summary: str


@dataclass(frozen=True, slots=True)
class VerifierAgentRun:
    required: bool
    trigger_reason_code: str | None
    result: VerifierAgentResult | None
    evidence_hash: str | None
    primary_model_family_unknown: bool = False


@dataclass(frozen=True, slots=True)
class VerifierRegressionResult:
    verdict: VerificationStatus
    reason_codes: tuple[str, ...]
    required_action_type: str | None
    evidence_links: tuple[str, ...]
    module_hint: str
    prompt_id: str | None
    prompt_version: str | None
    trigger_reason_code: str | None
    provider_error_code: str | None = None


@dataclass(frozen=True, slots=True)
class VerifierConflictResolution:
    final_status: VerificationStatus
    final_reason_codes: tuple[str, ...]
    final_summary: str
    final_required_action_type: str | None
    final_failure_type: str | None
    persisted_verifier_result: VerifierAgentResult


def compute_evidence_hash(evidence: VerifierEvidenceBundle) -> str:
    # hash 只用于审计归因和重复排查，不参与业务幂等判定。
    # 使用稳定 JSON 序列化可让同一证据包在不同 worker 进程中生成相同摘要。
    serialized = json.dumps(
        evidence.snapshot(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def normalize_raw_output(payload: Mapping[str, object]) -> dict[str, object]:
    return {
        str(key): _json_value(value)
        for key, value in payload.items()
    }


def _json_value(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_json_value(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)
