from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from keeya_api.application.verifier.models import (
    VerifierAgentRun,
    VerifierEvidenceBundle,
)
from keeya_api.application.verifier.orchestrator import VerifierAgentOrchestrator
from keeya_domain import VerificationStatus

_SAFE_RUNTIME_CONTEXT_SUMMARY_KEYS = frozenset(
    {
        "candidate_row_count",
        "row_count",
        "transaction_count",
        "period_start",
        "period_end",
        "total_debit",
        "total_credit",
        "formal_result_target",
        "formal_result_status",
        "prd09_intake_status",
    }
)
_SAFE_RUNTIME_CONTEXT_SEQUENCE_KEYS = frozenset(
    {
        "downstream_intent",
        "prd09_downstream_job_types",
    }
)


@dataclass(frozen=True, slots=True)
class SyncVerifierGateDecision:
    allow_write: bool
    verification_status: VerificationStatus
    reason_codes: tuple[str, ...]
    degraded: bool
    provider_error_code: str | None
    human_review_required: bool
    evidence: dict[str, object]


def evaluate(
    *,
    entry_point: str,
    module_hint: str,
    operation: str,
    prompt_id: str | None = None,
    prompt_version: str | None = None,
    verdict: VerificationStatus = VerificationStatus.PASS,
    reason_codes: Sequence[str] = ("verifier_gate_passed",),
    runtime_context: Mapping[str, object] | None = None,
    provider_error_code: str | None = None,
    block_on_warn: bool = False,
    orchestrator: VerifierAgentOrchestrator | None = None,
) -> SyncVerifierGateDecision:
    """Evaluate a named high-risk entry point through the shared sync gate."""

    # AI 编辑注释：entry_point 是发布门禁审计字段，不新增业务状态机。
    # 真正的 verifier 触发仍复用 module_hint/operation/prompt_id，同一入口在
    # telemetry、API detail 和 reviewer evidence 里才能稳定定位。
    next_runtime_context = dict(runtime_context or {})
    next_runtime_context.setdefault("entry_point", entry_point)
    return evaluate_sync_verifier_gate(
        module_hint=module_hint,
        operation=operation,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        verdict=verdict,
        reason_codes=reason_codes,
        runtime_context=next_runtime_context,
        provider_error_code=provider_error_code,
        block_on_warn=block_on_warn,
        orchestrator=orchestrator,
    )


def evaluate_sync_verifier_gate(
    *,
    module_hint: str,
    operation: str,
    prompt_id: str | None = None,
    prompt_version: str | None = None,
    verdict: VerificationStatus = VerificationStatus.PASS,
    reason_codes: Sequence[str] = ("verifier_gate_passed",),
    runtime_context: Mapping[str, object] | None = None,
    provider_error_code: str | None = None,
    block_on_warn: bool = False,
    orchestrator: VerifierAgentOrchestrator | None = None,
) -> SyncVerifierGateDecision:
    """Return a write/no-write decision for high-risk synchronous actions."""

    # 中文注释：同步 gate 只把已有结构化 verifier/checker evidence 收束成
    # 阻断决策，不新增 enum 值；provider 降级统一表现为 WARN + degraded extra。
    provider_run = _run_provider_gate_if_available(
        module_hint=module_hint,
        operation=operation,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        seed_verdict=verdict,
        seed_reason_codes=reason_codes,
        runtime_context=runtime_context or {},
        orchestrator=orchestrator,
        provider_error_code=provider_error_code,
    )
    effective_verdict = _effective_verdict(
        seed_verdict=verdict,
        provider_error_code=provider_error_code,
        provider_run=provider_run,
    )
    effective_reason_codes = _effective_reason_codes(
        explicit_provider_error_code=provider_error_code,
        seed_reason_codes=reason_codes,
        provider_run=provider_run,
    )
    effective_provider_error_code = _effective_provider_error_code(
        explicit_provider_error_code=provider_error_code,
        provider_run=provider_run,
    )
    tool_result = {
        "operation": operation,
        "verdict": effective_verdict.value,
        "reason_codes": list(effective_reason_codes),
        "provider_error_code": effective_provider_error_code,
        "evidence_links": _provider_evidence_links(provider_run, prompt_id=prompt_id),
    }
    from keeya_api.application.prompt_dispatch import consume_verifier_evidence

    evidence = consume_verifier_evidence(
        module_hint=module_hint,
        prompt_ref={
            "prompt_id": prompt_id,
            "prompt_version": prompt_version,
        },
        tool_result=tool_result,
        runtime_context=runtime_context or {},
    )
    degraded = evidence.get("provider_error_code") is not None
    status = VerificationStatus(str(evidence["verdict"]))
    raw_reason_codes = evidence.get("reason_codes")
    # 中文注释：prompt dispatch 的 evidence 是 dict[str, object]，同步 gate
    # 在返回前统一归一化 reason_codes，避免调用方误传单个字符串时被拆成字符。
    normalized_reason_codes = (
        tuple(str(code) for code in raw_reason_codes)
        if isinstance(raw_reason_codes, Sequence)
        and not isinstance(raw_reason_codes, str | bytes)
        else ((str(raw_reason_codes),) if raw_reason_codes is not None else ())
    )
    allow_write = status is not VerificationStatus.FAIL and not degraded
    if block_on_warn and status is VerificationStatus.WARN:
        allow_write = False
    return SyncVerifierGateDecision(
        allow_write=allow_write,
        verification_status=status,
        reason_codes=normalized_reason_codes,
        degraded=degraded,
        provider_error_code=(
            str(evidence["provider_error_code"])
            if evidence.get("provider_error_code") is not None
            else None
        ),
        human_review_required=bool(evidence["human_review_required"]) or not allow_write,
        evidence=evidence,
    )


def build_verifier_gate_block_detail(
    reason_code: str,
    decision: SyncVerifierGateDecision,
) -> dict[str, object]:
    return {
        "reason_code": reason_code,
        "verifier_verdict": decision.verification_status.value,
        "verifier_reason_codes": list(decision.reason_codes),
        "human_review_required": decision.human_review_required,
        "degraded": decision.degraded,
        "provider_error_code": decision.provider_error_code,
        "verifier_evidence": dict(decision.evidence),
    }


def build_verifier_gate_failure_reason(
    decision: SyncVerifierGateDecision,
) -> str:
    return json.dumps(
        build_verifier_gate_block_detail("verifier_gate_blocked", decision),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _run_provider_gate_if_available(
    *,
    module_hint: str,
    operation: str,
    prompt_id: str | None,
    prompt_version: str | None,
    seed_verdict: VerificationStatus,
    seed_reason_codes: Sequence[str],
    runtime_context: Mapping[str, object],
    orchestrator: VerifierAgentOrchestrator | None,
    provider_error_code: str | None,
) -> VerifierAgentRun | None:
    if provider_error_code is not None:
        return None
    agent = orchestrator or _configured_orchestrator(module_hint, operation)
    if agent is None:
        return None
    return agent.run(
        _build_provider_evidence(
            module_hint=module_hint,
            operation=operation,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
            seed_verdict=seed_verdict,
            seed_reason_codes=seed_reason_codes,
            runtime_context=runtime_context,
        )
    )


def _configured_orchestrator(
    module_hint: str,
    operation: str,
) -> VerifierAgentOrchestrator | None:
    from keeya_api.application.verifier.config import load_verifier_provider_config
    from keeya_api.application.verifier.provider_factory import (
        build_verifier_profile_from_config,
        build_verifier_provider_from_config,
    )

    config = load_verifier_provider_config()
    profile = build_verifier_profile_from_config(config)
    provider = build_verifier_provider_from_config(
        config,
        module_hint=module_hint,
        operation=operation,
    )
    return VerifierAgentOrchestrator(profile=profile, provider=provider)


def _build_provider_evidence(
    *,
    module_hint: str,
    operation: str,
    prompt_id: str | None,
    prompt_version: str | None,
    seed_verdict: VerificationStatus,
    seed_reason_codes: Sequence[str],
    runtime_context: Mapping[str, object],
) -> VerifierEvidenceBundle:
    # 中文注释：同步 gate 的 provider 证据只包含低敏结构化字段和上下文键名。
    # 它用于独立 verifier 判定是否允许副作用继续，不把聊天文本或业务明细
    # 作为事实侧路传给模型。
    company_id = _context_text(runtime_context, "company_id", "unknown_company")
    source_channel = _context_text(runtime_context, "source_channel", "server")
    business_ref_type = _context_text(
        runtime_context,
        "business_ref_type",
        module_hint,
    )
    business_ref_id = _context_text(runtime_context, "business_ref_id", operation)
    reason_codes = tuple(str(code) for code in seed_reason_codes) or (
        "verifier_gate_requested",
    )
    runtime_context_summary = _safe_runtime_context_summary(
        operation=operation,
        runtime_context=runtime_context,
    )
    source_evidence: dict[str, object] = {
        "prompt_id": prompt_id,
        "prompt_version": prompt_version,
        "runtime_context_keys": sorted(str(key) for key in runtime_context),
    }
    if runtime_context_summary:
        source_evidence["runtime_context_summary"] = runtime_context_summary
    return VerifierEvidenceBundle(
        job_id=_context_text(runtime_context, "job_id", f"{module_hint}:{operation}"),
        job_version=_context_int(runtime_context, "job_version", 1),
        job_type=f"{module_hint}.{operation}",
        company_id=company_id,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        source_channel=source_channel,
        primary_model_provider=_context_optional_text(
            runtime_context,
            "primary_model_provider",
        ),
        primary_model_family=_context_optional_text(
            runtime_context,
            "primary_model_family",
        ),
        primary_model=_context_optional_text(runtime_context, "primary_model"),
        primary_prompt_version=prompt_version,
        checker_name="sync_verifier_gate",
        checker_status=seed_verdict,
        checker_reason_codes=reason_codes,
        checker_summary=f"{module_hint}.{operation} requested verifier gate.",
        checker_failure_type=None if seed_verdict is VerificationStatus.PASS else "seed",
        checker_required_action_type=None,
        extracted_fields={
            "module_hint": module_hint,
            "operation": operation,
        },
        source_evidence=source_evidence,
        verification_question=(
            f"Should {module_hint}.{operation} be allowed to continue writing?"
        ),
        trigger_flags=("verifier_required", f"{module_hint}.{operation}"),
        primary_verification_status=seed_verdict,
    )


def _safe_runtime_context_summary(
    *,
    operation: str,
    runtime_context: Mapping[str, object],
) -> dict[str, object]:
    # 中文注释：Verifier 需要理解本次写入副作用的低敏轮廓，但不能接触交易描述、
    # 文件正文、base64、聊天文本或任意调用方临时对象。这里使用白名单字段生成摘要；
    # `runtime_context_keys` 仍保留用于排查调用方是否传入了意外上下文。
    summary: dict[str, object] = {"operation": operation}
    for key in sorted(_SAFE_RUNTIME_CONTEXT_SUMMARY_KEYS):
        value = _safe_scalar(runtime_context.get(key))
        if value is not None:
            summary[key] = value
    for key in sorted(_SAFE_RUNTIME_CONTEXT_SEQUENCE_KEYS):
        value = _safe_text_list(runtime_context.get(key))
        if value:
            summary[key] = value
    return summary


def _safe_scalar(value: object) -> object | None:
    if value is None:
        return None
    if isinstance(value, bool | int | float):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    text = str(value).strip()
    return text or None


def _safe_text_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
        return []
    items: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in items:
            items.append(text)
    return items


def _effective_verdict(
    *,
    seed_verdict: VerificationStatus,
    provider_error_code: str | None,
    provider_run: VerifierAgentRun | None,
) -> VerificationStatus:
    if provider_error_code is not None:
        return VerificationStatus.WARN
    if provider_run is not None and provider_run.result is not None:
        return provider_run.result.status
    return seed_verdict


def _effective_reason_codes(
    *,
    explicit_provider_error_code: str | None,
    seed_reason_codes: Sequence[str],
    provider_run: VerifierAgentRun | None,
) -> tuple[str, ...]:
    # 中文注释：显式 provider/config 降级时，reason_codes 必须指向 Verifier
    # 不可用本身，而不是沿用上游 Checker PASS/WARN 的业务 reason。
    if explicit_provider_error_code is not None:
        return (explicit_provider_error_code,)
    if provider_run is not None and provider_run.result is not None:
        return (provider_run.result.reason_code,)
    return tuple(str(code) for code in seed_reason_codes)


def _effective_provider_error_code(
    *,
    explicit_provider_error_code: str | None,
    provider_run: VerifierAgentRun | None,
) -> str | None:
    if explicit_provider_error_code is not None:
        return explicit_provider_error_code
    if provider_run is not None and provider_run.result is not None:
        return provider_run.result.provider_error_code
    return None


def _provider_evidence_links(
    provider_run: VerifierAgentRun | None,
    *,
    prompt_id: str | None,
) -> tuple[str, ...]:
    links: list[str] = []
    if prompt_id:
        links.append(f"prompt:{prompt_id}")
    if provider_run is not None and provider_run.evidence_hash:
        links.append(f"verifier_evidence:{provider_run.evidence_hash}")
    if provider_run is not None and provider_run.result is not None:
        links.extend(
            f"verifier_ref:{reference}" for reference in provider_run.result.evidence_refs
        )
    return tuple(links)


def _context_text(
    runtime_context: Mapping[str, object],
    key: str,
    default: str,
) -> str:
    value = runtime_context.get(key)
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _context_optional_text(
    runtime_context: Mapping[str, object],
    key: str,
) -> str | None:
    value = runtime_context.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _context_int(
    runtime_context: Mapping[str, object],
    key: str,
    default: int,
) -> int:
    value = runtime_context.get(key)
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default
