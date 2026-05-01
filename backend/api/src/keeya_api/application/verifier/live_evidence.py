from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter

from keeya_api.application.verifier.config import (
    VerifierProviderConfig,
    load_verifier_provider_config,
)
from keeya_api.application.verifier.models import (
    VerifierAgentProfile,
    VerifierEvidenceBundle,
    compute_evidence_hash,
)
from keeya_api.application.verifier.orchestrator import VerifierAgentOrchestrator
from keeya_api.application.verifier.provider_factory import (
    build_verifier_profile_from_config,
    build_verifier_provider_from_config,
)
from keeya_api.application.verifier.providers.base import classify_live_provider_failure
from keeya_domain import VerificationStatus

REQUIRED_VERIFIER_LIVE_EVIDENCE_FIELDS = frozenset(
    {
        "business_result_generated",
        "job_id",
        "provider_name",
        "model_id",
        "request_hash",
        "response_hash",
        "latency_ms",
        "reason_code",
        "verdict",
    }
)


@dataclass(frozen=True, slots=True)
class VerifierLiveEvidenceSample:
    provider_name: str
    module_hint: str
    operation: str
    expected_verdict: str
    reason_code: str
    evidence: VerifierEvidenceBundle


@dataclass(frozen=True, slots=True)
class VerifierLiveEvidenceRecord:
    provider_name: str
    model_id: str
    request_hash: str
    response_hash: str
    latency_ms: int
    reason_code: str
    verdict: str
    module_hint: str
    sample_id: str
    provider_mode: str
    live_called: bool
    replayable: bool
    business_result_generated: bool
    job_id: str
    failure_class: str | None = None


def build_verifier_live_evidence_samples() -> tuple[VerifierLiveEvidenceSample, ...]:
    """Return the fixed 4-provider x 3-sample live evidence matrix."""

    samples: list[VerifierLiveEvidenceSample] = []
    for provider_name, module_hint, operation in (
        ("classification_chat", "classification", "update_classification"),
        ("approval_chat", "approval", "approve_request"),
        ("reporting_chat", "reporting", "report_finalize"),
        ("generic_chat", "general", "chat_response"),
    ):
        for index, expected_verdict in enumerate(("PASS", "FAIL", "PASS"), start=1):
            reason_code = f"{provider_name}_{expected_verdict.lower()}_sample_{index}"
            samples.append(
                VerifierLiveEvidenceSample(
                    provider_name=provider_name,
                    module_hint=module_hint,
                    operation=operation,
                    expected_verdict=expected_verdict,
                    reason_code=reason_code,
                    evidence=_sample_evidence(
                        provider_name=provider_name,
                        module_hint=module_hint,
                        operation=operation,
                        expected_verdict=expected_verdict,
                        reason_code=reason_code,
                        index=index,
                    ),
                )
            )
    return tuple(samples)


def run_verifier_live_evidence_samples(
    *,
    output_path: Path,
    env: Mapping[str, str] | None = None,
    cache: Mapping[str, VerifierLiveEvidenceRecord] | None = None,
) -> tuple[VerifierLiveEvidenceRecord, ...]:
    """Run or replay verifier evidence samples and persist a structured JSON artifact."""

    config = load_verifier_provider_config(env)
    profile = build_verifier_profile_from_config(config)
    provider_mode = config.provider_mode
    records: list[VerifierLiveEvidenceRecord] = []
    for sample in build_verifier_live_evidence_samples():
        request_hash = _request_hash(
            profile=profile,
            config=config,
            sample=sample,
        )
        # AI 编辑注释：fake 模式只能从同 request_hash 的 evidence cache 回放，
        # 不能调用外部 provider；live 模式则故意忽略 cache，避免把旧样本误当真调用。
        if provider_mode == "fake" and cache is not None and request_hash in cache:
            cached = cache[request_hash]
            records.append(
                VerifierLiveEvidenceRecord(
                    provider_name=cached.provider_name,
                    model_id=cached.model_id,
                    request_hash=cached.request_hash,
                    response_hash=cached.response_hash,
                    latency_ms=0,
                    reason_code="cache_replay",
                    verdict=cached.verdict,
                    module_hint=cached.module_hint,
                    sample_id=cached.sample_id,
                    provider_mode="fake",
                    live_called=False,
                    replayable=True,
                    business_result_generated=False,
                    job_id=cached.job_id,
                    failure_class=cached.failure_class,
                )
            )
            continue
        records.append(
            _run_one_sample(
                config=config,
                profile=profile,
                sample=sample,
                request_hash=request_hash,
            )
        )

    _write_records(output_path=output_path, config=config, records=records)
    return tuple(records)


def load_verifier_live_evidence_cache(
    path: Path,
) -> dict[str, VerifierLiveEvidenceRecord]:
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw_records = payload.get("records")
    if not isinstance(raw_records, list):
        return {}
    records: dict[str, VerifierLiveEvidenceRecord] = {}
    for raw_record in raw_records:
        if not isinstance(raw_record, Mapping):
            continue
        if not REQUIRED_VERIFIER_LIVE_EVIDENCE_FIELDS <= set(raw_record):
            continue
        record = VerifierLiveEvidenceRecord(
            provider_name=str(raw_record["provider_name"]),
            model_id=str(raw_record["model_id"]),
            request_hash=str(raw_record["request_hash"]),
            response_hash=str(raw_record["response_hash"]),
            latency_ms=_int_value(raw_record.get("latency_ms")),
            reason_code=str(raw_record["reason_code"]),
            verdict=str(raw_record["verdict"]),
            module_hint=str(raw_record.get("module_hint") or ""),
            sample_id=str(raw_record.get("sample_id") or ""),
            provider_mode=str(raw_record.get("provider_mode") or "live"),
            live_called=bool(raw_record.get("live_called")),
            replayable=bool(raw_record.get("replayable", True)),
            business_result_generated=bool(raw_record.get("business_result_generated")),
            job_id=str(raw_record.get("job_id") or ""),
            failure_class=_optional_text(raw_record.get("failure_class")),
        )
        records[record.request_hash] = record
    return records


def _run_one_sample(
    *,
    config: VerifierProviderConfig,
    profile: VerifierAgentProfile,
    sample: VerifierLiveEvidenceSample,
    request_hash: str,
) -> VerifierLiveEvidenceRecord:
    provider = build_verifier_provider_from_config(
        config,
        module_hint=sample.module_hint,
        operation=sample.operation,
    )
    if config.provider_mode != "live" or provider is None:
        reason_code = (
            "missing_live_credentials"
            if config.provider_mode == "live"
            else "fake_mode_without_cache"
        )
        return _failure_record(
            config=config,
            sample=sample,
            request_hash=request_hash,
            reason_code=reason_code,
            provider_error_code=reason_code,
        )
    started = perf_counter()
    run = VerifierAgentOrchestrator(profile=profile, provider=provider).run(sample.evidence)
    latency_ms = max(0, int((perf_counter() - started) * 1000))
    result = run.result
    if result is None:
        return _failure_record(
            config=config,
            sample=sample,
            request_hash=request_hash,
            reason_code="verifier_not_required",
            provider_error_code="verifier_not_required",
            latency_ms=latency_ms,
        )
    response_payload = {
        "status": result.status.value,
        "reason_code": result.reason_code,
        "provider_error_code": result.provider_error_code,
        "evidence_hash": run.evidence_hash,
    }
    return VerifierLiveEvidenceRecord(
        provider_name=sample.provider_name,
        model_id=config.model,
        request_hash=request_hash,
        response_hash=_json_hash(response_payload),
        latency_ms=latency_ms,
        reason_code=result.reason_code,
        verdict=result.status.value,
        module_hint=sample.module_hint,
        sample_id=_sample_id(sample),
        provider_mode=config.provider_mode,
        live_called=True,
        replayable=True,
        business_result_generated=result.status is VerificationStatus.PASS,
        job_id=sample.evidence.job_id,
        failure_class=(
            classify_live_provider_failure(result.provider_error_code)
            if result.provider_error_code
            else None
        ),
    )


def _failure_record(
    *,
    config: VerifierProviderConfig,
    sample: VerifierLiveEvidenceSample,
    request_hash: str,
    reason_code: str,
    provider_error_code: str,
    latency_ms: int = 0,
) -> VerifierLiveEvidenceRecord:
    response_payload = {
        "status": "FAIL",
        "reason_code": reason_code,
        "provider_error_code": provider_error_code,
    }
    return VerifierLiveEvidenceRecord(
        provider_name=sample.provider_name,
        model_id=config.model,
        request_hash=request_hash,
        response_hash=_json_hash(response_payload),
        latency_ms=latency_ms,
        reason_code=reason_code,
        verdict="FAIL",
        module_hint=sample.module_hint,
        sample_id=_sample_id(sample),
        provider_mode=config.provider_mode,
        live_called=False,
        replayable=True,
        business_result_generated=False,
        job_id=sample.evidence.job_id,
        failure_class=classify_live_provider_failure(provider_error_code),
    )


def _sample_evidence(
    *,
    provider_name: str,
    module_hint: str,
    operation: str,
    expected_verdict: str,
    reason_code: str,
    index: int,
) -> VerifierEvidenceBundle:
    seed_status = VerificationStatus(expected_verdict)
    return VerifierEvidenceBundle(
        job_id=f"verifier-live:{provider_name}:{index}",
        job_version=1,
        job_type=f"{module_hint}.{operation}",
        company_id="company_demo",
        business_ref_type=module_hint,
        business_ref_id=f"{provider_name}:{index}",
        source_channel="manual_live_smoke",
        primary_model_provider="keeya_primary",
        primary_model_family="primary_agent_family",
        primary_model="primary_agent_model",
        primary_prompt_version="2026-04-19.live-smoke",
        checker_name="verifier_live_provider_smoke",
        checker_status=seed_status,
        checker_reason_codes=(reason_code,),
        checker_summary=f"{provider_name} {expected_verdict} replayable live sample.",
        checker_failure_type=None if seed_status is VerificationStatus.PASS else "sample_fail",
        checker_required_action_type=None,
        extracted_fields={
            "module_hint": module_hint,
            "operation": operation,
            "expected_verdict": expected_verdict,
        },
        source_evidence={
            "sample_id": f"{provider_name}_{index}",
            "provider_name": provider_name,
        },
        verification_question=f"Return {expected_verdict} for {provider_name} sample {index}.",
        trigger_flags=("verifier_required", f"{module_hint}.{operation}"),
        primary_verification_status=seed_status,
    )


def _request_hash(
    *,
    profile: VerifierAgentProfile,
    config: VerifierProviderConfig,
    sample: VerifierLiveEvidenceSample,
) -> str:
    payload = {
        "provider_name": sample.provider_name,
        "configured_provider": config.provider_name,
        "model_id": config.model,
        "prompt_id": profile.prompt_id,
        "prompt_version": profile.prompt_version,
        "evidence_hash": compute_evidence_hash(sample.evidence),
    }
    return _json_hash(payload)


def _write_records(
    *,
    output_path: Path,
    config: VerifierProviderConfig,
    records: Sequence[VerifierLiveEvidenceRecord],
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "verifier_live_provider_real_call_evidence.v1",
        "status": _artifact_status(records),
        "business_result_generated": bool(records and all(record.business_result_generated for record in records)),
        "provider_mode": config.provider_mode,
        "configured_provider": config.provider_name,
        "model_id": config.model,
        "required_fields": sorted(REQUIRED_VERIFIER_LIVE_EVIDENCE_FIELDS),
        "deferral": _deferral_payload(records),
        "records": [asdict(record) for record in records],
    }
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _artifact_status(records: Sequence[VerifierLiveEvidenceRecord]) -> str:
    if records and all(record.live_called for record in records):
        return "completed"
    if records and any(record.live_called for record in records):
        return "partial"
    if records and all(record.reason_code == "missing_live_credentials" for record in records):
        return "structured_deferral"
    return "structured_fail"


def _deferral_payload(records: Sequence[VerifierLiveEvidenceRecord]) -> dict[str, object] | None:
    if not records or any(record.live_called for record in records):
        return None
    reason_code = records[0].reason_code if records else "missing_live_credentials"
    return {
        "reason_code": reason_code,
        "required_actions": [
            "request_provider_api_key",
            "bind_ci_or_local_secret",
            "rerun_verifier_live_evidence_command",
        ],
        "admin_path": "Configure ANTHROPIC_API_KEY, GEMINI_API_KEY, GOOGLE_API_KEY, or KEEYA_VERIFIER_API_KEY in local .env.local or CI secrets.",
        "解除条件": "Rerun live evidence with valid provider credentials and capture live_called=true records.",
    }


def _json_hash(payload: Mapping[str, object]) -> str:
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _sample_id(sample: VerifierLiveEvidenceSample) -> str:
    return str(sample.evidence.source_evidence.get("sample_id") or sample.provider_name)


def _int_value(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def _optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None
