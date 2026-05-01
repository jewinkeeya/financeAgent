from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from keeya_api.application.approval_state_machine import (
    APPROVAL_ACTION_EVENTS,
    APPROVAL_ACTION_STATES,
)
from keeya_api.application.metrics_aggregation import (
    build_metrics_dashboard,
    build_quality_metrics,
)
from keeya_api.infra.metrics_store import list_job_check_rows
from keeya_api.memory.l10_summary import build_l10_quality_report

VERDICT_ORDER = {"PASS": 0, "WARN": 1, "FAIL": 2}
EXPECTED_VERIFIER_LIVE_PROVIDERS = frozenset(
    {
        "classification_chat",
        "approval_chat",
        "reporting_chat",
        "generic_chat",
    }
)
VERIFIER_LIVE_EVIDENCE_PATH = Path(
    "output/verification/verifier-live-real-call-evidence.json"
)


def build_dashboard_gate_status(company_id: str) -> dict[str, object]:
    """Build the seven-module read-only release gate status payload."""

    quality = build_quality_metrics(company_id)
    dashboard = build_metrics_dashboard(company_id)
    modules = {
        "classification": _classification_gate(quality),
        "reconciliation": _check_rows_gate(
            company_id=company_id,
            module_name="reconciliation",
            source="business_table:jobs + job_check_results",
            details_url="/app/transactions",
        ),
        "approval": _approval_gate(company_id),
        "reporting": _metric_gate(
            metric=_metric(quality, "RGR"),
            source="business_table:jobs",
            threshold="RGR >= 0.95 when report_generation samples exist",
            warn_on_empty=True,
        ),
        "ingestion": _metric_gate(
            metric=_metric(quality, "OCR-CR"),
            source="business_table:job_check_results",
            threshold="OCR-CR >= 0.90 when OCR checker samples exist",
            warn_on_empty=True,
        ),
        "L10": _l10_gate(),
        "verifier_live": _verifier_live_gate(),
    }
    # AI 编辑注释：统一 dashboard gate 只读正式指标聚合和验证证据文件，
    # 不把 dashboard 点击、聊天文本或临时页面缓存转写成业务真相源。
    payload = build_dashboard_gate_status_from_modules(company_id, modules)
    payload["source_dashboard"] = {
        "risk_status_distribution": dashboard["risk"][
            "verification_status_distribution"
        ],
    }
    return payload


def build_dashboard_gate_status_from_modules(
    company_id: str,
    modules: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    """Build the stable Dashboard Gate response around already evaluated modules."""

    normalized_modules = {name: dict(module) for name, module in modules.items()}
    blocking_modules = _module_summaries(normalized_modules, verdict="FAIL")
    warning_modules = _module_summaries(normalized_modules, verdict="WARN")
    return {
        "company_id": company_id,
        "overall_verdict": _overall_verdict(normalized_modules.values()),
        "modules": normalized_modules,
        "blocking_modules": blocking_modules,
        "warning_modules": warning_modules,
        "aggregation_policy": {
            "fail": "any_module_fail",
            "warn": "two_or_more_warnings",
            "pass": "no_fail_and_less_than_two_warnings",
        },
        "source_dashboard": {
            "risk_status_distribution": {},
        },
    }


def _classification_gate(quality: Mapping[str, object]) -> dict[str, object]:
    metric = _metric(quality, "FCA")
    return _metric_gate(
        metric=metric,
        source="business_table:classifications",
        threshold="FCA >= 0.85 when classification samples exist",
        warn_on_empty=True,
    )


def _metric_gate(
    *,
    metric: Mapping[str, object],
    source: str,
    threshold: str,
    warn_on_empty: bool,
) -> dict[str, object]:
    value = metric.get("value")
    denominator = _int_metric(metric.get("denominator"))
    if denominator == 0 and warn_on_empty:
        verdict = "WARN"
        reason_code = "metric_sample_empty"
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        target = _target_for_metric(str(metric.get("code") or ""))
        verdict = "PASS" if float(value) >= target else "FAIL"
        reason_code = "metric_threshold_passed" if verdict == "PASS" else "metric_threshold_failed"
    else:
        verdict = "WARN"
        reason_code = "metric_value_unavailable"
    return {
        "verdict": verdict,
        "reason_code": reason_code,
        "source": source,
        "refresh_cadence": "real_time_query",
        "ci_threshold": threshold,
        "details_url": _details_url_for_metric(str(metric.get("code") or "")),
        "metric": metric,
    }


def _check_rows_gate(
    *,
    company_id: str,
    module_name: str,
    source: str,
    details_url: str,
) -> dict[str, object]:
    rows = [
        row
        for row in list_job_check_rows(company_id)
        if module_name in row.job_type.lower() or module_name in row.job_id.lower()
    ]
    if not rows:
        return _module_gate(
            verdict="WARN",
            reason_code=f"{module_name}_sample_empty",
            source=source,
            details_url=details_url,
            ci_threshold=f"{module_name} checks must expose PASS/WARN/FAIL before release",
        )
    verdict = _worst_verdict(row.status for row in rows)
    reason_code = (
        next((row.reason_code for row in rows if row.status == "FAIL" and row.reason_code), None)
        or f"{module_name}_checks_{verdict.lower()}"
    )
    return _module_gate(
        verdict=verdict,
        reason_code=reason_code,
        source=source,
        details_url=details_url,
        ci_threshold=f"{module_name} checks must have no FAIL rows",
        metric={"sample_count": len(rows)},
    )


def _approval_gate(company_id: str) -> dict[str, object]:
    if len(APPROVAL_ACTION_STATES) != 7 or len(APPROVAL_ACTION_EVENTS) != 6:
        return _module_gate(
            verdict="FAIL",
            reason_code="approval_state_matrix_incomplete",
            source="approval_state_machine.py + business_table:jobs + job_check_results",
            details_url="/app/approvals",
            ci_threshold="7 states x 6 events matrix must be declared",
        )
    return _check_rows_gate(
        company_id=company_id,
        module_name="approval",
        source="approval_state_machine.py + business_table:jobs + job_check_results",
        details_url="/app/approvals",
    )


def _l10_gate() -> dict[str, object]:
    report = build_l10_quality_report({}, provider_mode="fake")
    module_metrics = report.get("modules")
    if not isinstance(module_metrics, Mapping):
        return _module_gate(
            verdict="FAIL",
            reason_code="l10_quality_report_missing",
            source="keeya_api.memory.l10_summary",
            details_url="/app/dashboard#l10",
            ci_threshold="recall_hit_rate/hallucination_rate/sensitive_leak_count",
        )
    if any(
        isinstance(item, Mapping) and float(item.get("recall_hit_rate") or 0.0) <= 0.0
        for item in module_metrics.values()
    ):
        return _module_gate(
            verdict="WARN",
            reason_code="l10_recall_missing",
            source="keeya_api.memory.l10_summary",
            details_url="/app/dashboard#l10",
            ci_threshold="recall_hit_rate > 0 and sensitive_leak_count = 0",
            metric={"modules": module_metrics},
        )
    return _module_gate(
        verdict=str(report.get("overall_verdict") or "PASS"),
        reason_code="l10_quality_evaluated",
        source="keeya_api.memory.l10_summary",
        details_url="/app/dashboard#l10",
        ci_threshold="hallucination_rate <= 0.2 and sensitive_leak_count = 0",
        metric={"modules": module_metrics},
    )


def _module_gate(
    *,
    verdict: str,
    reason_code: str,
    source: str,
    details_url: str,
    ci_threshold: str,
    metric: Mapping[str, object] | None = None,
) -> dict[str, object]:
    return {
        "verdict": verdict,
        "reason_code": reason_code,
        "source": source,
        "refresh_cadence": "real_time_query",
        "ci_threshold": ci_threshold,
        "details_url": details_url,
        **({"metric": dict(metric)} if metric is not None else {}),
    }


def _verifier_live_gate() -> dict[str, object]:
    evidence_path = _resolve_evidence_path(VERIFIER_LIVE_EVIDENCE_PATH)
    if not evidence_path.exists():
        return {
            "verdict": "FAIL",
            "reason_code": "live_evidence_missing",
            "source": str(VERIFIER_LIVE_EVIDENCE_PATH),
            "refresh_cadence": "manual_live_smoke",
            "ci_threshold": "4 providers x 3 live samples, at least one PASS and one FAIL each",
            "details_url": "/app/dashboard#verifier_live",
        }
    try:
        payload = json.loads(evidence_path.read_text(encoding="utf-8"))
    except ValueError:
        return {
            "verdict": "FAIL",
            "reason_code": "live_evidence_invalid_json",
            "source": str(VERIFIER_LIVE_EVIDENCE_PATH),
            "refresh_cadence": "manual_live_smoke",
            "ci_threshold": "valid verifier live evidence JSON",
            "details_url": "/app/dashboard#verifier_live",
        }
    records = payload.get("records")
    if str(payload.get("provider_mode") or "").strip().lower() != "live":
        return _verifier_live_failure(
            reason_code="live_evidence_not_live",
            threshold="artifact provider_mode must be live",
        )
    if not isinstance(records, list) or len(records) != 12:
        return {
            "verdict": "FAIL",
            "reason_code": "live_evidence_incomplete"
            if not isinstance(records, list) or len(records) < 12
            else "live_evidence_provider_matrix_invalid",
            "source": str(VERIFIER_LIVE_EVIDENCE_PATH),
            "refresh_cadence": "manual_live_smoke",
            "ci_threshold": "exactly 4 providers x 3 live samples",
            "details_url": "/app/dashboard#verifier_live",
        }
    if not all(isinstance(record, Mapping) for record in records):
        return _verifier_live_failure(
            reason_code="live_evidence_record_invalid",
            threshold="every verifier live evidence record must be an object",
        )
    if not all(isinstance(record, Mapping) and record.get("live_called") for record in records):
        first_reason = next(
            (
                str(record.get("reason_code"))
                for record in records
                if isinstance(record, Mapping) and record.get("reason_code")
            ),
            "live_evidence_not_real",
        )
        return {
            "verdict": "WARN" if first_reason == "missing_live_credentials" else "FAIL",
            "reason_code": first_reason,
            "source": str(VERIFIER_LIVE_EVIDENCE_PATH),
            "refresh_cadence": "manual_live_smoke",
            "ci_threshold": "every sample must be a real live provider call",
            "details_url": "/app/dashboard#verifier_live",
        }
    coverage_reason = _verifier_live_coverage_failure(records)
    if coverage_reason is not None:
        return _verifier_live_failure(
            reason_code=coverage_reason,
            threshold=(
                "4 providers x 3 live samples; every provider must include "
                "at least one PASS and one FAIL verdict"
            ),
        )
    return {
        "verdict": "PASS",
        "reason_code": "live_evidence_completed",
        "source": str(VERIFIER_LIVE_EVIDENCE_PATH),
        "refresh_cadence": "manual_live_smoke",
        "ci_threshold": "4 providers x 3 live samples",
        "details_url": "/app/dashboard#verifier_live",
    }


def _verifier_live_failure(*, reason_code: str, threshold: str) -> dict[str, object]:
    return {
        "verdict": "FAIL",
        "reason_code": reason_code,
        "source": str(VERIFIER_LIVE_EVIDENCE_PATH),
        "refresh_cadence": "manual_live_smoke",
        "ci_threshold": threshold,
        "details_url": "/app/dashboard#verifier_live",
    }


def _verifier_live_coverage_failure(records: list[object]) -> str | None:
    provider_verdicts: dict[str, set[str]] = {}
    provider_sample_counts: dict[str, int] = {}
    for raw_record in records:
        if not isinstance(raw_record, Mapping):
            return "live_evidence_record_invalid"
        provider_name = str(raw_record.get("provider_name") or "").strip()
        provider_mode = str(raw_record.get("provider_mode") or "").strip().lower()
        verdict = str(raw_record.get("verdict") or "").strip().upper()
        if provider_mode != "live":
            return "live_evidence_not_live"
        if not provider_name or verdict not in {"PASS", "WARN", "FAIL"}:
            return "live_evidence_required_field_missing"
        provider_sample_counts[provider_name] = provider_sample_counts.get(provider_name, 0) + 1
        provider_verdicts.setdefault(provider_name, set()).add(verdict)
    # AI 编辑注释：Dashboard release 判断必须校验 live evidence 的覆盖质量；
    # 只有 `live_called=true` 不足以证明 Verifier 可发布，因为全 FAIL 或全 PASS
    # 都无法证明 provider adapter 同时覆盖成功与阻断路径。
    if set(provider_verdicts) != set(EXPECTED_VERIFIER_LIVE_PROVIDERS):
        return "live_evidence_provider_matrix_invalid"
    if any(sample_count != 3 for sample_count in provider_sample_counts.values()):
        return "live_evidence_provider_matrix_invalid"
    if any(not {"PASS", "FAIL"} <= verdicts for verdicts in provider_verdicts.values()):
        return "live_evidence_provider_coverage_missing"
    return None


def _resolve_evidence_path(path: Path) -> Path:
    if path.is_absolute() or path.exists():
        return path
    # AI 编辑注释：dashboard gate 的 evidence path 对外仍记录为仓库根相对路径；
    # pytest 和服务脚本可能以 `backend/` 为 cwd，所以读取时只做一次仓库根兜底解析。
    repo_root_candidate = Path(__file__).resolve().parents[5] / path
    if repo_root_candidate.exists():
        return repo_root_candidate
    return path


def _metric(payload: Mapping[str, object], code: str) -> Mapping[str, object]:
    metrics = payload.get("metrics")
    if isinstance(metrics, Mapping):
        metric = metrics.get(code)
        if isinstance(metric, Mapping):
            return metric
    return {}


def _target_for_metric(code: str) -> float:
    if code == "OCR-CR":
        return 0.9
    if code == "RGR":
        return 0.95
    if code == "FCA":
        return 0.85
    return 1.0


def _details_url_for_metric(code: str) -> str:
    if code == "FCA":
        return "/app/transactions"
    if code == "OCR-CR":
        return "/app/pending"
    if code == "RGR":
        return "/app/artifacts/reports"
    return "/app/dashboard"


def _worst_verdict(verdicts: object) -> str:
    worst = "PASS"
    for verdict in verdicts:
        normalized = str(verdict).strip().upper()
        if VERDICT_ORDER.get(normalized, 0) > VERDICT_ORDER[worst]:
            worst = normalized
    return worst


def _overall_verdict(modules: object) -> str:
    normalized_modules = [module for module in modules if isinstance(module, Mapping)]
    verdicts = [str(module.get("verdict")) for module in normalized_modules]
    if any(verdict == "FAIL" for verdict in verdicts):
        return "FAIL"
    if any(
        str(module.get("verdict")) == "WARN"
        and str(module.get("reason_code")) == "missing_live_credentials"
        for module in normalized_modules
    ):
        return "WARN"
    if sum(1 for verdict in verdicts if verdict == "WARN") >= 2:
        return "WARN"
    return "PASS"


def _module_summaries(
    modules: Mapping[str, Mapping[str, object]],
    *,
    verdict: str,
) -> list[dict[str, object]]:
    return [
        {
            "module": module_name,
            "reason_code": str(module.get("reason_code") or ""),
            "details_url": str(module.get("details_url") or "/app/dashboard"),
        }
        for module_name, module in modules.items()
        if str(module.get("verdict")) == verdict
    ]


def _int_metric(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return 0
