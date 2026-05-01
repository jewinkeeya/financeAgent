from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TypedDict

from keeya_worker.pipelines.ingestion_live_smoke_evidence import build_live_smoke_evidence

OCR_AUTO_CONFIRM_PASS_RATE_THRESHOLD = 0.90
BANK_STATEMENT_PASS_WARN_RATE_THRESHOLD = 0.90
PRD09_TERMINAL_STATE_WHITELIST = frozenset(
    {"succeeded", "failed_recoverable", "failed_terminal"}
)
LIVE_SMOKE_CHAIN_THRESHOLDS = {
    "invoice": OCR_AUTO_CONFIRM_PASS_RATE_THRESHOLD,
    "ocr": OCR_AUTO_CONFIRM_PASS_RATE_THRESHOLD,
    "bank_statement": BANK_STATEMENT_PASS_WARN_RATE_THRESHOLD,
}
LIVE_SMOKE_MIN_SAMPLE_COUNT = 3
LIVE_SMOKE_PROVIDER_FATAL_REASON_CODES = frozenset(
    {"quota_exhausted", "auth_failed", "invalid_provider_response"}
)
PRD09_BANK_STATEMENT_INTAKE_CATEGORY = "bank_statement"
PRD09_VOUCHER_WITHOUT_APPROVED_APPROVAL_CATEGORY = "voucher_without_approved_approval"
PRD09_VOUCHER_WITH_APPROVED_APPROVAL_CATEGORY = "voucher_with_approved_approval"


class IngestionReleaseGateFailureSample(TypedDict):
    sample_id: str
    module_hint: str
    reason_code: str
    prompt_ref: str


class IngestionReleaseGateResult(TypedDict):
    blocks_release: bool
    release_blocking_reasons: list[str]
    thresholds: dict[str, float]
    rates: dict[str, float]
    counts: dict[str, int]
    failure_samples: list[IngestionReleaseGateFailureSample]
    failing_sample_ids: list[str]
    hard_assertions: list[dict[str, object]]
    structured_blockers: list[dict[str, object]]


def build_ingestion_release_gate(summary: Mapping[str, object]) -> IngestionReleaseGateResult:
    summary = _summary_with_live_smoke_evidence(summary)
    samples = _sample_mappings(summary.get("samples"))
    runner_failing_sample_ids = _explicit_failing_sample_ids(summary, samples=samples)
    prompt_summary = _prompt_summary(summary)
    invoice_auto_confirm_samples = [
        sample for sample in samples if _is_invoice_auto_confirm_sample(sample)
    ]
    bank_statement_samples = [sample for sample in samples if _is_bank_statement_sample(sample)]
    failing_sample_ids = _failing_sample_ids(
        samples=samples,
        prompt_summary=prompt_summary,
        runner_failing_sample_ids=runner_failing_sample_ids,
    )
    failure_samples, failure_reason_codes = _failure_samples(
        samples,
        reported_failing_sample_ids=set(failing_sample_ids),
    )
    prd09_job_count_assertion, prd09_reason_codes, prd09_counts = _prd09_job_count_assertion(
        summary
    )
    (
        prd09_terminal_assertion,
        prd09_terminal_reason_codes,
        prd09_terminal_counts,
    ) = _prd09_terminal_distribution_assertion(summary)
    (
        live_smoke_assertion,
        live_smoke_reason_codes,
        live_smoke_counts,
    ) = _live_smoke_evidence_assertion(summary)

    ocr_rate = _rate(
        passed=sum(1 for sample in invoice_auto_confirm_samples if _status(sample) == "PASS"),
        total=len(invoice_auto_confirm_samples),
    )
    bank_rate = _rate(
        passed=sum(1 for sample in bank_statement_samples if _status(sample) in {"PASS", "WARN"}),
        total=len(bank_statement_samples),
    )
    release_blocking_reasons: list[str] = []
    if not invoice_auto_confirm_samples:
        release_blocking_reasons.append("ocr_auto_confirm_fixture_empty")
    elif ocr_rate < OCR_AUTO_CONFIRM_PASS_RATE_THRESHOLD:
        release_blocking_reasons.append("ocr_auto_confirm_pass_rate_below_threshold")

    if not bank_statement_samples:
        release_blocking_reasons.append("bank_statement_fixture_empty")
    elif bank_rate < BANK_STATEMENT_PASS_WARN_RATE_THRESHOLD:
        release_blocking_reasons.append("bank_statement_pass_warn_rate_below_threshold")

    release_blocking_reasons.extend(failure_reason_codes)
    release_blocking_reasons.extend(prd09_reason_codes)
    release_blocking_reasons.extend(prd09_terminal_reason_codes)
    release_blocking_reasons.extend(live_smoke_reason_codes)
    structured_blockers = _structured_release_blockers(live_smoke_reason_codes)
    hard_assertions = [
        {
            "name": "ocr_auto_confirm_pass_rate",
            "passed": bool(
                invoice_auto_confirm_samples and ocr_rate >= OCR_AUTO_CONFIRM_PASS_RATE_THRESHOLD
            ),
            "actual": ocr_rate,
            "threshold": OCR_AUTO_CONFIRM_PASS_RATE_THRESHOLD,
        },
        {
            "name": "bank_statement_pass_warn_rate",
            "passed": bool(
                bank_statement_samples and bank_rate >= BANK_STATEMENT_PASS_WARN_RATE_THRESHOLD
            ),
            "actual": bank_rate,
            "threshold": BANK_STATEMENT_PASS_WARN_RATE_THRESHOLD,
        },
        {
            "name": "failure_samples_enumerable",
            "passed": not any(
                reason_code
                in {
                    "failure_sample_reason_code_missing",
                    "failure_sample_prompt_ref_missing",
                    "failure_sample_unenumerable",
                }
                for reason_code in failure_reason_codes
            ),
            "actual": len(failure_samples),
            "threshold": 0,
        },
        prd09_job_count_assertion,
        prd09_terminal_assertion,
        live_smoke_assertion,
    ]

    # 中文注释：本 helper 只消费 benchmark runner summary 的 sample 证据。
    # telemetry_events 可用于观测，但不能在 fixture 为空时充当 PASS 证据。
    return {
        "blocks_release": bool(release_blocking_reasons),
        "release_blocking_reasons": sorted(set(release_blocking_reasons)),
        "thresholds": {
            "ocr_auto_confirm_pass_rate": OCR_AUTO_CONFIRM_PASS_RATE_THRESHOLD,
            "bank_statement_pass_warn_rate": BANK_STATEMENT_PASS_WARN_RATE_THRESHOLD,
        },
        "rates": {
            "ocr_auto_confirm_pass_rate": ocr_rate,
            "bank_statement_pass_warn_rate": bank_rate,
            "prompt_cr": _prompt_cr(summary),
        },
        "counts": {
            "ocr_auto_confirm_samples": len(invoice_auto_confirm_samples),
            "bank_statement_samples": len(bank_statement_samples),
            "failure_samples": len(failure_samples),
            **prd09_counts,
            **prd09_terminal_counts,
            **live_smoke_counts,
        },
        "failure_samples": failure_samples,
        "failing_sample_ids": failing_sample_ids,
        "hard_assertions": hard_assertions,
        "structured_blockers": structured_blockers,
    }


def _summary_with_live_smoke_evidence(summary: Mapping[str, object]) -> Mapping[str, object]:
    if "live_smoke_evidence" in summary:
        return summary
    # 中文注释：发布门禁入口必须主动读取已归档 live smoke summary。
    # 调用方没有显式传入时，不能因为缺少字段就绕过文件证据；reader 会把
    # 缺文件、空文件和 malformed JSON 归一成 fail-closed reason code。
    enriched_summary = dict(summary)
    enriched_summary["live_smoke_evidence"] = build_live_smoke_evidence()
    return enriched_summary


def _sample_mappings(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [sample for sample in value if isinstance(sample, Mapping)]


def _is_invoice_auto_confirm_sample(sample: Mapping[str, object]) -> bool:
    chain = _string(sample.get("chain")).lower()
    sample_type = _string(sample.get("sample_type")).lower()
    return chain == "invoice" and sample_type in {
        "auto_confirm",
        "invoice_auto_confirm",
    }


def _is_bank_statement_sample(sample: Mapping[str, object]) -> bool:
    chain = _string(sample.get("chain")).lower()
    return chain in {"statement", "bank_statement"}


def _failure_samples(
    samples: Sequence[Mapping[str, object]],
    *,
    reported_failing_sample_ids: set[str],
) -> tuple[list[IngestionReleaseGateFailureSample], list[str]]:
    failures: list[IngestionReleaseGateFailureSample] = []
    blocking_reasons: list[str] = []
    seen_reported_failure_ids: set[str] = set()
    for sample in samples:
        if not _is_failure_sample(sample, reported_failing_sample_ids):
            continue
        sample_id = _string(sample.get("sample_id"))
        if sample_id in reported_failing_sample_ids:
            seen_reported_failure_ids.add(sample_id)
        module_hint = _module_hint(sample)
        reason_code = _reason_code(sample)
        prompt_ref = _prompt_ref(sample)
        if not sample_id or not module_hint or not reason_code:
            blocking_reasons.append("failure_sample_reason_code_missing")
            continue
        if not prompt_ref:
            blocking_reasons.append("failure_sample_prompt_ref_missing")
            continue
        failures.append(
            {
                "sample_id": sample_id,
                "module_hint": module_hint,
                "reason_code": reason_code,
                "prompt_ref": prompt_ref,
            }
        )
    # 中文注释：runner/prompt summary 报出的失败 ID 如果找不到 sample 详情，
    # release gate 就无法附带 module_hint/reason_code/prompt_ref 供排障，必须阻断。
    if reported_failing_sample_ids - seen_reported_failure_ids - {
        failure["sample_id"] for failure in failures
    }:
        blocking_reasons.append("failure_sample_unenumerable")
    return failures, blocking_reasons


def _prd09_job_count_assertion(
    summary: Mapping[str, object],
) -> tuple[dict[str, object], list[str], dict[str, int]]:
    prd09_summary = summary.get("prd09_intake")
    (
        bank_statement_eligible_count,
        bank_statement_produced_count,
        has_bank_statement_evidence,
    ) = _prd09_intake_category_counts(
        prd09_summary,
        PRD09_BANK_STATEMENT_INTAKE_CATEGORY,
    )
    (
        voucher_without_approval_eligible_count,
        voucher_without_approval_produced_count,
        has_voucher_without_approval_evidence,
    ) = _prd09_intake_category_counts(
        prd09_summary,
        PRD09_VOUCHER_WITHOUT_APPROVED_APPROVAL_CATEGORY,
    )
    (
        voucher_with_approval_eligible_count,
        voucher_with_approval_produced_count,
        has_voucher_with_approval_evidence,
    ) = _prd09_intake_category_counts(
        prd09_summary,
        PRD09_VOUCHER_WITH_APPROVED_APPROVAL_CATEGORY,
    )
    expected_downstream_count = (
        bank_statement_eligible_count + voucher_with_approval_eligible_count
    )
    produced_downstream_count = (
        bank_statement_produced_count
        + voucher_without_approval_produced_count
        + voucher_with_approval_produced_count
    )
    blocking_reasons: list[str] = []

    # 中文注释：PRD09 入口证据现在必须按业务可入流条件拆分：
    # 1. 银行流水 confirmed 后仍可直接进入 09；
    # 2. 凭证 confirmed 但审批未 approved 时必须保持 0 个 09 job；
    # 3. 凭证只有在报销/支付审批 approved 后才应该产生审批单口径的 09 job。
    # release gate 不再接受旧的“所有成功 ingest 样本都应产生 downstream job”汇总字段，
    # 否则会把合法的待审批凭证误判成断链，或反过来掩盖未审批凭证误入 09。
    has_required_category_evidence = (
        isinstance(prd09_summary, Mapping)
        and has_bank_statement_evidence
        and has_voucher_without_approval_evidence
        and has_voucher_with_approval_evidence
        and bank_statement_eligible_count > 0
        and voucher_without_approval_eligible_count > 0
        and voucher_with_approval_eligible_count > 0
    )
    if not has_required_category_evidence:
        blocking_reasons.append("prd09_downstream_job_count_missing")
    elif (
        bank_statement_produced_count < bank_statement_eligible_count
        or voucher_with_approval_produced_count < voucher_with_approval_eligible_count
        or produced_downstream_count != expected_downstream_count
    ):
        blocking_reasons.append("prd09_downstream_job_count_mismatch")
    if voucher_without_approval_produced_count > 0:
        blocking_reasons.append("prd09_unapproved_voucher_downstream_job_unexpected")

    return (
        {
            "name": "prd09_downstream_job_count",
            "passed": not blocking_reasons,
            "actual": {
                PRD09_BANK_STATEMENT_INTAKE_CATEGORY: bank_statement_produced_count,
                PRD09_VOUCHER_WITHOUT_APPROVED_APPROVAL_CATEGORY: (
                    voucher_without_approval_produced_count
                ),
                PRD09_VOUCHER_WITH_APPROVED_APPROVAL_CATEGORY: (
                    voucher_with_approval_produced_count
                ),
                "total_produced_downstream_jobs": produced_downstream_count,
            },
            "threshold": {
                PRD09_BANK_STATEMENT_INTAKE_CATEGORY: bank_statement_eligible_count,
                PRD09_VOUCHER_WITHOUT_APPROVED_APPROVAL_CATEGORY: 0,
                PRD09_VOUCHER_WITH_APPROVED_APPROVAL_CATEGORY: (
                    voucher_with_approval_eligible_count
                ),
                "total_expected_downstream_jobs": expected_downstream_count,
            },
        },
        blocking_reasons,
        {
            "prd09_bank_statement_eligible_sample_count": bank_statement_eligible_count,
            "prd09_bank_statement_downstream_job_count": bank_statement_produced_count,
            "prd09_voucher_without_approved_approval_sample_count": (
                voucher_without_approval_eligible_count
            ),
            "prd09_voucher_without_approved_approval_downstream_job_count": (
                voucher_without_approval_produced_count
            ),
            "prd09_voucher_with_approved_approval_sample_count": (
                voucher_with_approval_eligible_count
            ),
            "prd09_voucher_with_approved_approval_downstream_job_count": (
                voucher_with_approval_produced_count
            ),
            "prd09_expected_downstream_job_count": expected_downstream_count,
            "prd09_produced_downstream_job_count": produced_downstream_count,
        },
    )


def _prd09_intake_category_counts(
    prd09_summary: object,
    category: str,
) -> tuple[int, int, bool]:
    # 中文注释：release gate 的输入来自 benchmark summary，不能假设字段完整或类型可靠。
    # 这里把单个类别的证据归一成“可入流样本数、实际 job 数、是否存在该类别证据”，
    # 由上层统一决定缺证据、少 job、或不该有 job 的阻断 reason code。
    if not isinstance(prd09_summary, Mapping):
        return 0, 0, False
    category_summary = prd09_summary.get(category)
    if not isinstance(category_summary, Mapping):
        return 0, 0, False
    eligible_count = max(_int_value(category_summary.get("eligible_sample_count")) or 0, 0)
    produced_count = max(
        _int_value(category_summary.get("produced_downstream_job_count")) or 0,
        0,
    )
    return eligible_count, produced_count, True


def _failing_sample_ids(
    *,
    samples: Sequence[Mapping[str, object]],
    prompt_summary: Mapping[str, object],
    runner_failing_sample_ids: set[str],
) -> list[str]:
    sample_ids = set(runner_failing_sample_ids)
    prompt_failing_ids = prompt_summary.get("failing_sample_ids")
    if isinstance(prompt_failing_ids, Sequence) and not isinstance(
        prompt_failing_ids,
        (str, bytes),
    ):
        sample_ids.update(_string(sample_id) for sample_id in prompt_failing_ids)
    return sorted(sample_id for sample_id in sample_ids if sample_id)


def _prd09_terminal_distribution_assertion(
    summary: Mapping[str, object],
) -> tuple[dict[str, object], list[str], dict[str, int]]:
    terminal_summary = summary.get("prd09_terminal_distribution")
    invalid_states: set[str] = set()
    total_terminal_count = 0
    blocking_reasons: list[str] = []

    if not isinstance(terminal_summary, Mapping):
        blocking_reasons.append("prd09_terminal_distribution_missing")
    else:
        for module_name in ("classification", "reconciliation"):
            module_distribution = terminal_summary.get(module_name)
            if not isinstance(module_distribution, Mapping):
                blocking_reasons.append("prd09_terminal_distribution_missing")
                continue
            for state_name, count_value in module_distribution.items():
                normalized_state = _string(state_name)
                count = _int_value(count_value)
                if normalized_state not in PRD09_TERMINAL_STATE_WHITELIST:
                    invalid_states.add(normalized_state)
                if count is not None and count > 0:
                    total_terminal_count += count

    if invalid_states:
        blocking_reasons.append("prd09_terminal_distribution_invalid_state")
    if isinstance(terminal_summary, Mapping) and total_terminal_count <= 0:
        blocking_reasons.append("prd09_terminal_distribution_empty")

    # 中文注释：PRD09 下游 job 只有进入受控 terminal 分布后，release gate
    # 才能区分“业务成功”“可恢复失败”和“终局失败”。running/queued 等中间态
    # 不能被发布门禁当作可交付证据。
    return (
        {
            "name": "classification_reconciliation_terminal_distribution",
            "passed": not blocking_reasons,
            "actual": {"invalid_states": sorted(invalid_states)},
            "threshold": sorted(PRD09_TERMINAL_STATE_WHITELIST),
        },
        blocking_reasons,
        {"prd09_terminal_state_count": total_terminal_count},
    )


def _live_smoke_evidence_assertion(
    summary: Mapping[str, object],
) -> tuple[dict[str, object], list[str], dict[str, int]]:
    live_summary = summary.get("live_smoke_evidence")
    blocking_reasons: list[str] = []
    sample_count = 0
    actual: dict[str, object] = {}

    if not isinstance(live_summary, Mapping):
        blocking_reasons.append("live_smoke_evidence_missing")
        return (
            {
                "name": "live_smoke_evidence_accepted",
                "passed": False,
                "actual": {"missing": list(LIVE_SMOKE_CHAIN_THRESHOLDS)},
                "threshold": LIVE_SMOKE_CHAIN_THRESHOLDS,
            },
            blocking_reasons,
            {"live_smoke_sample_count": 0},
        )

    for chain, threshold in LIVE_SMOKE_CHAIN_THRESHOLDS.items():
        chain_summary = live_summary.get(chain)
        if not isinstance(chain_summary, Mapping):
            blocking_reasons.append("live_smoke_evidence_missing")
            actual[chain] = {"sample_count": 0, "pass_rate": 0.0, "mode": ""}
            continue
        chain_sample_count = _int_value(chain_summary.get("sample_count")) or 0
        chain_pass_rate = _float_value(chain_summary.get("pass_rate"))
        mode = _string(chain_summary.get("mode")).lower()
        sample_rows = _sample_mappings(chain_summary.get("samples"))
        sample_count += chain_sample_count
        actual[chain] = {
            "sample_count": chain_sample_count,
            "normalized_sample_count": len(sample_rows),
            "pass_rate": chain_pass_rate,
            "mode": mode,
        }

        # 中文注释：reader 上报的 missing/malformed/empty reason code 是输入证据质量问题，
        # release gate 必须原样 fail closed，不能把空证据等同为通过。
        reason_codes = chain_summary.get("reason_codes")
        if isinstance(reason_codes, Sequence) and not isinstance(reason_codes, (str, bytes)):
            for reason_code in reason_codes:
                normalized = _string(reason_code)
                if normalized.startswith("live_smoke_"):
                    blocking_reasons.append(normalized)
        if (
            chain_sample_count < LIVE_SMOKE_MIN_SAMPLE_COUNT
            or len(sample_rows) < LIVE_SMOKE_MIN_SAMPLE_COUNT
        ):
            blocking_reasons.append("live_smoke_sample_count_below_minimum")
        if mode != "live":
            blocking_reasons.append("live_smoke_evidence_not_live")
        if chain_pass_rate < threshold:
            blocking_reasons.append("live_smoke_evidence_pass_rate_below_threshold")
        for sample in sample_rows:
            if _live_smoke_sample_required_field_missing(sample):
                blocking_reasons.append("live_smoke_sample_required_field_missing")
            provider_mode = _string(sample.get("provider_mode")).lower()
            if provider_mode and provider_mode != "live":
                blocking_reasons.append("live_smoke_evidence_not_live")
            if (
                _string(sample.get("verdict")).upper() == "FAIL"
                and _string(sample.get("reason_code")) in LIVE_SMOKE_PROVIDER_FATAL_REASON_CODES
            ):
                blocking_reasons.append("live_smoke_provider_fatal_failure")

    return (
        {
            "name": "live_smoke_evidence_accepted",
            "passed": not blocking_reasons,
            "actual": actual,
            "threshold": LIVE_SMOKE_CHAIN_THRESHOLDS,
        },
        blocking_reasons,
        {
            "live_smoke_sample_count": sample_count,
            **{
                f"live_smoke_{chain}_samples": int(
                    actual.get(chain, {}).get("sample_count", 0)
                )
                for chain in LIVE_SMOKE_CHAIN_THRESHOLDS
            },
        },
    )


def _live_smoke_sample_required_field_missing(sample: Mapping[str, object]) -> bool:
    return (
        not _string(sample.get("sample_hash"))
        or not _string(sample.get("tenant_id"))
        or _int_value(sample.get("latency_ms")) is None
        or "reason_code" not in sample
        or not _string(sample.get("verdict"))
        or "business_result_generated" not in sample
        or not _string(sample.get("job_id"))
    )


def _structured_release_blockers(reason_codes: Sequence[str]) -> list[dict[str, object]]:
    """Build additive, machine-readable live smoke blocker details.

    中文注释：旧 `release_blocking_reasons` 是历史消费者的兼容入口，
    这里新增结构化 blocker 只做补充，不重命名、不删除旧 reason code。
    """

    blockers: list[dict[str, object]] = []
    unique_reason_codes = sorted(set(reason_codes))
    for reason_code in unique_reason_codes:
        if reason_code == "live_smoke_evidence_not_live":
            blockers.append(
                {
                    "reason_code": reason_code,
                    "blocker_type": "live_mode",
                    "required_actions": _live_smoke_required_actions(),
                }
            )
        elif reason_code == "live_smoke_evidence_pass_rate_below_threshold":
            blockers.append(
                {
                    "reason_code": reason_code,
                    "blocker_type": "quality_threshold",
                    "fix_direction": "inspect_provider_failures_or_checker_strictness",
                }
            )
        elif reason_code == "live_smoke_sample_required_field_missing":
            blockers.append(
                {
                    "reason_code": reason_code,
                    "blocker_type": "required_field",
                    "required_fields": [
                        "sample_hash",
                        "tenant_id",
                        "latency_ms",
                        "reason_code",
                        "verdict",
                        "business_result_generated",
                        "job_id",
                    ],
                    "required_actions": ["rerun_live_smoke_fixture_dry_run"],
                }
            )
        elif reason_code.startswith("live_smoke_"):
            blockers.append(
                {
                    "reason_code": reason_code,
                    "blocker_type": "live_smoke_evidence",
                    "required_actions": _live_smoke_required_actions(),
                }
            )
    return blockers


def _live_smoke_required_actions() -> list[str]:
    return [
        "request_provider_api_key",
        "bind_ci_or_local_secret",
        "rerun_live_smoke_command",
    ]


def _float_value(value: object) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return 0.0
    return 0.0


def _explicit_failing_sample_ids(
    summary: Mapping[str, object],
    *,
    samples: Sequence[Mapping[str, object]],
) -> set[str]:
    explicit_ids = summary.get("failing_sample_ids")
    if isinstance(explicit_ids, Sequence) and not isinstance(explicit_ids, (str, bytes)):
        return {_string(sample_id) for sample_id in explicit_ids if _string(sample_id)}

    # 中文注释：缺少 runner-level failing_sample_ids 时才回退到 `passed is False`。
    # 不能把 `verification_status == FAIL` 直接等同为 benchmark regression，
    # 因为 OCR regression suite 中有预期 fail-closed 的合法样本。
    return {
        _string(sample.get("sample_id"))
        for sample in samples
        if sample.get("passed") is False and _string(sample.get("sample_id"))
    }


def _prompt_cr(summary: Mapping[str, object]) -> float:
    prompt_summary = _prompt_summary(summary)
    direct_value = prompt_summary.get("prompt_cr")
    if isinstance(direct_value, (int, float)):
        return float(direct_value)
    total_samples = _int_value(prompt_summary.get("total_samples"))
    passed_samples = _int_value(prompt_summary.get("passed_samples"))
    if total_samples is None or passed_samples is None or total_samples <= 0:
        return 0.0
    return _rate(passed=passed_samples, total=total_samples)


def _prompt_summary(summary: Mapping[str, object]) -> Mapping[str, object]:
    for key in ("prompt_summary", "prompt_report", "ocr_prompt_report"):
        value = summary.get(key)
        if isinstance(value, Mapping):
            return value
    return {}


def _is_failure_sample(
    sample: Mapping[str, object],
    runner_failing_sample_ids: set[str],
) -> bool:
    sample_id = _string(sample.get("sample_id"))
    return sample.get("passed") is False or sample_id in runner_failing_sample_ids


def _module_hint(sample: Mapping[str, object]) -> str:
    explicit = _string(sample.get("module_hint"))
    if explicit:
        return explicit
    if _is_bank_statement_sample(sample):
        return "ocr.bank_statement"
    if _string(sample.get("chain")).lower() == "invoice":
        return "ocr.invoice"
    return ""


def _reason_code(sample: Mapping[str, object]) -> str:
    explicit = _string(sample.get("reason_code"))
    if explicit:
        return explicit
    reason_codes = sample.get("reason_codes")
    if not isinstance(reason_codes, Sequence) or isinstance(reason_codes, (str, bytes)):
        return ""
    for code in reason_codes:
        normalized = _string(code)
        if normalized:
            return normalized
    return ""


def _prompt_ref(sample: Mapping[str, object]) -> str:
    return _string(sample.get("prompt_ref"))


def _status(sample: Mapping[str, object]) -> str:
    return _string(sample.get("verification_status")).upper()


def _rate(*, passed: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return passed / total


def _int_value(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _string(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()
