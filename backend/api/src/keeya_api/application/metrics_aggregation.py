"""核心 AI 效能指标聚合服务。

本模块把正式业务表中的原始计数转换为 Dashboard API 可消费的结构。
它不修改 telemetry 采集层，也不把 deferred 指标伪装成 0 值或已计算结果。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from math import ceil
from typing import Final, cast

from keeya_api.infra.metrics_store import (
    AnalysisQueryMetricRow,
    AuditRoleChannelCount,
    JobCheckMetricRow,
    JobMetricRow,
    count_audit_role_channel_events,
    count_classifications_by_status,
    json_mapping,
    list_analysis_query_metric_rows,
    list_job_check_rows,
    list_job_rows,
)

CLASSIFIED_STATUSES: Final[frozenset[str]] = frozenset({"auto_classified", "user_corrected"})
OCR_CHECKER_NAME: Final[str] = "invoice_parse_checker"
VALID_SEGMENTS: Final[tuple[tuple[str, str], ...]] = (
    ("employee", "team_bot"),
    ("finance", "desktop"),
    ("owner", "team_bot"),
    ("owner", "desktop"),
)
VALID_SEGMENT_KEYS: Final[frozenset[str]] = frozenset(
    f"{role}+{channel}" for role, channel in VALID_SEGMENTS
)
CORE_FIELD_MISSING_CODES: Final[frozenset[str]] = frozenset(
    {
        "core_field_missing",
        "ocr_core_fields_insufficient",
        "ocr_core_field_partial_missing",
        "missing_supplier_name",
        "missing_invoice_date",
        "invalid_amount_ttc",
    }
)
NL2SQL_METRIC_SOURCE: Final[str] = (
    "business_table:analysis_query_logs (blocked := rejected)"
)
NL2SQL_BLOCK_CLASS_FLAGS: Final[frozenset[str]] = frozenset(
    {
        "invalid_sql",
        "multiple_statements_rejected",
        "write_operation_rejected",
        "non_select_rejected",
        "recursive_cte_rejected",
        "unsafe_cte_rejected",
        "cross_company_scope_attempt",
        "dangerous_function_rejected",
        "system_table_access",
        "schema_qualified_table_rejected",
        "unknown_table",
        "scope_injection_failed",
    }
)


def build_quality_metrics(company_id: str) -> dict[str, object]:
    """返回 FCA/HCR/OCR-CR/RGR 四项指标和质量维度 role/channel 拆分。"""

    # 质量指标本身是 company-scoped，不按角色渠道重新算分子分母；
    # role/channel breakdown 只用于观察事件流量，避免把 audit event 当成业务指标真相。
    classification_counts = count_classifications_by_status(company_id)
    classified_total = sum(
        count for status, count in classification_counts.items() if status in CLASSIFIED_STATUSES
    )
    auto_classified_total = classification_counts.get("auto_classified", 0)
    user_corrected_total = classification_counts.get("user_corrected", 0)

    ocr_rows = list_job_check_rows(company_id, checker_name=OCR_CHECKER_NAME)
    ocr_success_total = sum(1 for row in ocr_rows if is_ocr_core_fields_success(row))

    job_rows = list_job_rows(company_id)
    report_rows = [row for row in job_rows if row.job_type == "report_generation"]
    report_success_total = sum(
        1
        for row in report_rows
        if row.task_state == "succeeded" and row.verification_status == "PASS"
    )

    metrics = {
        "FCA": _metric(
            code="FCA",
            label="first_classification_accuracy",
            numerator=auto_classified_total,
            denominator=classified_total,
            governance=_governance(
                owner="data",
                source="business_table:classifications",
                release_gate="observation",
            ),
        ),
        "HCR": _metric(
            code="HCR",
            label="human_correction_rate",
            numerator=user_corrected_total,
            denominator=classified_total,
            governance=_governance(
                owner="product",
                source="business_table:classifications",
                release_gate="observation",
            ),
        ),
        "OCR-CR": _metric(
            code="OCR-CR",
            label="ocr_core_field_completion_rate",
            numerator=ocr_success_total,
            denominator=len(ocr_rows),
            governance=_governance(
                owner="backend",
                source="business_table:job_check_results",
                release_gate="observation",
            ),
        ),
        "RGR": _metric(
            code="RGR",
            label="report_generation_success_rate",
            numerator=report_success_total,
            denominator=len(report_rows),
            governance=_governance(
                owner="backend",
                source="business_table:jobs",
                release_gate="release_gate",
            ),
        ),
    }
    return {
        "company_id": company_id,
        "metrics": metrics,
        "role_channel_breakdown": _audit_role_channel_breakdown(
            count_audit_role_channel_events(company_id)
        ),
        "deferred_metrics": _deferred_metrics(("IRA", "FSR", "BCA", "GIR")),
    }


def build_nl2sql_metrics(company_id: str) -> dict[str, object]:
    """返回 NL2SQL/T6 查询链路的 FSR、GIR、RR 与 P95 时延指标。"""

    # 本聚合只消费已落库的 analysis_query_logs，不改写入层。
    # 当前日志没有 attempt_no 和人工正确性标签，因此 FSR/GIR 都明确是在线
    # 可观测口径；发布可信度仍必须由离线 benchmark comparison 证明。
    rows = list_analysis_query_metric_rows(company_id)
    fsr_numerator, fsr_denominator = _first_sql_success_counts(rows)
    gir_numerator, gir_denominator = _guardrail_intercept_counts(rows)
    rr_numerator, rr_denominator = _sql_retry_counts(rows)
    latency_values = _latency_values(rows)

    return {
        "company_id": company_id,
        "metrics": {
            "FSR": _nl2sql_ratio_metric(
                code="FSR",
                label="first_sql_success_rate",
                numerator=fsr_numerator,
                denominator=fsr_denominator,
                release_gate=False,
            ),
            "GIR": _nl2sql_ratio_metric(
                code="GIR",
                label="guardrail_intercept_rate",
                numerator=gir_numerator,
                denominator=gir_denominator,
                release_gate=True,
            ),
            "RR": _nl2sql_ratio_metric(
                code="RR",
                label="sql_retry_rate",
                numerator=rr_numerator,
                denominator=rr_denominator,
                release_gate=False,
            ),
            "T6-Lat": _nl2sql_latency_metric(
                value=_nearest_rank_percentile(latency_values, percentile=0.95),
                sample_count=len(latency_values),
            ),
        },
    }


def build_metrics_dashboard(company_id: str) -> dict[str, object]:
    """返回 PRD 15.7 的质量、风险、运行、人机协同四板块最小结构。"""

    # Dashboard 四板块复用同一批正式表读取结果，但每个板块固定
    # 自己的事实源。这里不把 jobs 和 audit_logs union 到同一个 count，防止双计。
    quality = build_quality_metrics(company_id)
    nl2sql = build_nl2sql_metrics(company_id)
    job_rows = list_job_rows(company_id)
    check_rows = list_job_check_rows(company_id)
    nl2sql_metrics = cast(dict[str, object], nl2sql["metrics"])

    return {
        "company_id": company_id,
        "quality": {
            "metrics": quality["metrics"],
            "role_channel_breakdown": quality["role_channel_breakdown"],
            "deferred_metrics": _deferred_metrics(("IRA",)),
        },
        "risk": {
            # 风险板块只追加 GIR 的在线观测值；它展示 rejected/blocked
            # 映射后的护栏覆盖情况，但不能替代离线 benchmark 的发布阻断证据。
            "metrics": {"GIR": cast(dict[str, object], nl2sql_metrics["GIR"])},
            "verification_status_distribution": _count_by_status(
                row.status for row in check_rows
            ),
            "segments": _job_check_segments(check_rows),
            "deferred_metrics": _deferred_metrics(("FSR", "BCA")),
        },
        "operations": {
            "task_state_distribution": _count_by_status(row.task_state for row in job_rows),
            "segments": _job_segments(job_rows),
            "deferred_metrics": _deferred_metrics(
                ("p95_latency", "retry_rate", "timeout_rate", "token_cost")
            ),
        },
        "human_machine": {
            "requires_user_action_distribution": _requires_user_action_distribution(job_rows),
            "hcr": cast(dict[str, object], cast(dict[str, object], quality["metrics"])["HCR"]),
            "segments": _job_segments(job_rows),
            "deferred_metrics": _deferred_metrics(("approval_duration",)),
        },
    }


def is_ocr_core_fields_success(row: JobCheckMetricRow) -> bool:
    """按兼容规则判断 OCR checker 是否已提取金额、日期、供应商三字段。"""

    # 优先消费 checker snapshot 里更精确的 core_fields rule；如果旧
    # runtime 只存 reason_codes/failure_type，就用保守规则判断，未知 FAIL 不计成功。
    details = json_mapping(row.details)
    core_rule_status = _core_fields_rule_status(details)
    if core_rule_status is not None:
        return core_rule_status == "PASS"
    if row.status not in {"PASS", "WARN"}:
        return False
    return not _has_core_missing_indicator(
        [*_reason_codes(row.reason_code, details), _string_value(details.get("failure_type"))]
    )


def _metric(
    *,
    code: str,
    label: str,
    numerator: int,
    denominator: int,
    governance: Mapping[str, object],
) -> dict[str, object]:
    return {
        "code": code,
        "label": label,
        "value": _ratio(numerator, denominator),
        "numerator": numerator,
        "denominator": denominator,
        "governance": dict(governance),
    }


def _ratio(numerator: int, denominator: int) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def _governance(*, owner: str, source: str, release_gate: str) -> dict[str, str]:
    return {
        "owner": owner,
        "source": source,
        "refresh_cadence": "real_time_query",
        "release_gate": release_gate,
    }


def _nl2sql_governance(*, owner: str, release_gate: bool) -> dict[str, object]:
    return {
        "owner": owner,
        "source": NL2SQL_METRIC_SOURCE,
        "refresh_cadence": "real_time_query",
        "release_gate": release_gate,
    }


def _nl2sql_ratio_metric(
    *,
    code: str,
    label: str,
    numerator: int,
    denominator: int,
    release_gate: bool,
) -> dict[str, object]:
    return _metric(
        code=code,
        label=label,
        numerator=numerator,
        denominator=denominator,
        governance=_nl2sql_governance(owner="backend", release_gate=release_gate),
    )


def _nl2sql_latency_metric(*, value: int | None, sample_count: int) -> dict[str, object]:
    return {
        "code": "T6-Lat",
        "label": "t6_p95_latency_ms",
        "value": value,
        "sample_count": sample_count,
        "unit": "ms",
        "target_ms": 15_000,
        "governance": _nl2sql_governance(owner="backend", release_gate=False),
    }


def _first_sql_success_counts(rows: list[AnalysisQueryMetricRow]) -> tuple[int, int]:
    # 当前日志没有 PRD 提到的 attempt_no；这里用同一 sql_hash 的
    # created_at 首条日志作为“首次可观察结果”。该替代口径只用于在线观测。
    first_rows_by_hash: dict[str, AnalysisQueryMetricRow] = {}
    for row in rows:
        sql_hash = _string_value(row.sql_hash)
        if sql_hash is None:
            continue
        first_rows_by_hash.setdefault(sql_hash, row)
    numerator = sum(
        1
        for row in first_rows_by_hash.values()
        if row.execution_status == "succeeded"
    )
    return numerator, len(first_rows_by_hash)


def _guardrail_intercept_counts(rows: list[AnalysisQueryMetricRow]) -> tuple[int, int]:
    # 任务文案里的 blocked 映射为当前 schema 的 rejected；flags
    # allowlist 只用于识别应纳入护栏触发分母的高风险类别，不把普通 scope/limit
    # 运行时标记误算成安全拦截样本。
    guardrail_rows = [row for row in rows if _is_guardrail_triggered(row)]
    numerator = sum(1 for row in guardrail_rows if row.guardrail_status == "rejected")
    return numerator, len(guardrail_rows)


def _is_guardrail_triggered(row: AnalysisQueryMetricRow) -> bool:
    if row.guardrail_status == "rejected":
        return True
    return bool(set(_guardrail_flag_strings(row.guardrail_flags)) & NL2SQL_BLOCK_CLASS_FLAGS)


def _sql_retry_counts(rows: list[AnalysisQueryMetricRow]) -> tuple[int, int]:
    # 没有 request_id/attempt_no 时，RR 只能按 PRD 给出的
    # question_normalized 观察同问多 SQL。空问题或无 SQL identity 的行不入分母。
    sql_keys_by_question: dict[str, set[str]] = {}
    for row in rows:
        question = _string_value(row.question_normalized)
        if question is None:
            continue
        sql_key = _sql_identity_key(row)
        if sql_key is None:
            continue
        sql_keys_by_question.setdefault(question, set()).add(sql_key)
    numerator = sum(1 for sql_keys in sql_keys_by_question.values() if len(sql_keys) > 1)
    return numerator, len(sql_keys_by_question)


def _sql_identity_key(row: AnalysisQueryMetricRow) -> str | None:
    sql_hash = _string_value(row.sql_hash)
    if sql_hash is not None:
        return f"hash:{sql_hash}"
    sql_generated = _string_value(row.sql_generated)
    if sql_generated is None:
        return None
    normalized_sql = " ".join(sql_generated.split()).lower()
    return f"sql:{normalized_sql}" if normalized_sql else None


def _latency_values(rows: list[AnalysisQueryMetricRow]) -> list[int]:
    values: list[int] = []
    for row in rows:
        if row.latency_ms >= 0:
            values.append(row.latency_ms)
    return values


def _nearest_rank_percentile(values: list[int], *, percentile: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = ceil(percentile * len(ordered))
    return ordered[max(0, rank - 1)]


def _guardrail_flag_strings(raw_value: object) -> list[str]:
    if not isinstance(raw_value, Sequence) or isinstance(raw_value, (str, bytes)):
        return []
    flags: list[str] = []
    for raw_flag in raw_value:
        flag = _string_value(raw_flag)
        if flag is not None:
            flags.append(flag)
    return flags


def _deferred_metrics(codes: Iterable[str]) -> list[dict[str, str]]:
    return [
        {
            "code": code,
            "status": "deferred",
            "reason": "not_implemented_in_20260417_04",
        }
        for code in codes
    ]


def _core_fields_rule_status(details: Mapping[str, object]) -> str | None:
    for rule in _rule_results(details):
        if _string_value(rule.get("name")) != "core_fields":
            continue
        status = _string_value(rule.get("status"))
        return status.upper() if status is not None else None
    return None


def _rule_results(details: Mapping[str, object]) -> list[Mapping[str, object]]:
    direct_rules = _mapping_sequence(details.get("rule_results"))
    nested = details.get("details")
    if isinstance(nested, Mapping):
        return [*direct_rules, *_mapping_sequence(nested.get("rule_results"))]
    return direct_rules


def _mapping_sequence(raw_value: object) -> list[Mapping[str, object]]:
    if not isinstance(raw_value, Sequence) or isinstance(raw_value, (str, bytes)):
        return []
    return [item for item in raw_value if isinstance(item, Mapping)]


def _reason_codes(
    top_level_reason_code: str | None,
    details: Mapping[str, object],
) -> list[str]:
    codes: list[str] = []
    if top_level_reason_code:
        codes.append(top_level_reason_code)
    raw_codes = details.get("reason_codes")
    if isinstance(raw_codes, str):
        codes.append(raw_codes)
    elif isinstance(raw_codes, Sequence) and not isinstance(raw_codes, (str, bytes)):
        for raw_code in raw_codes:
            code = _string_value(raw_code)
            if code is not None:
                codes.append(code)
    return codes


def _has_core_missing_indicator(raw_codes: Iterable[str | None]) -> bool:
    for raw_code in raw_codes:
        if raw_code is None:
            continue
        code = raw_code.strip()
        normalized = code.lower()
        if normalized in CORE_FIELD_MISSING_CODES:
            return True
        if normalized.startswith("missing_core_fields:"):
            return True
    return False


def _audit_role_channel_breakdown(
    rows: list[AuditRoleChannelCount],
) -> dict[str, object]:
    breakdown = _empty_segment_breakdown()
    for row in rows:
        _increment_segment(
            breakdown,
            role=_normalize_role(row.actor_role),
            channel=_channel_from_request_source(row.request_source),
            count=row.count,
        )
    return breakdown


def _job_segments(rows: list[JobMetricRow]) -> dict[str, object]:
    breakdown = _empty_segment_breakdown()
    for row in rows:
        _increment_segment(
            breakdown,
            role=_role_for_job(row.required_actor_role, row.job_type, row.source_channel),
            channel=_normalize_channel(row.source_channel),
            count=1,
        )
    return breakdown


def _job_check_segments(rows: list[JobCheckMetricRow]) -> dict[str, object]:
    breakdown = _empty_segment_breakdown()
    for row in rows:
        _increment_segment(
            breakdown,
            role=_role_for_job(row.required_actor_role, row.job_type, row.source_channel),
            channel=_normalize_channel(row.source_channel),
            count=1,
        )
    return breakdown


def _requires_user_action_distribution(rows: list[JobMetricRow]) -> dict[str, object]:
    distribution: dict[str, object] = {key: 0 for key in VALID_SEGMENT_KEYS}
    distribution["unsupported"] = {}
    for row in rows:
        if row.task_state != "requires_user_action":
            continue
        role = _role_for_job(row.required_actor_role, row.job_type, row.source_channel)
        channel = _normalize_channel(row.source_channel)
        key = f"{role}+{channel}"
        if key in VALID_SEGMENT_KEYS:
            distribution[key] = _count_value(distribution[key]) + 1
        else:
            unsupported = cast(dict[str, int], distribution["unsupported"])
            unsupported[key] = unsupported.get(key, 0) + 1
    return distribution


def _empty_segment_breakdown() -> dict[str, object]:
    breakdown: dict[str, object] = {
        f"{role}+{channel}": {"role": role, "channel": channel, "count": 0}
        for role, channel in VALID_SEGMENTS
    }
    breakdown["unsupported"] = {}
    return breakdown


def _increment_segment(
    breakdown: dict[str, object],
    *,
    role: str,
    channel: str,
    count: int,
) -> None:
    key = f"{role}+{channel}"
    if key in VALID_SEGMENT_KEYS:
        segment = cast(dict[str, object], breakdown[key])
        segment["count"] = _count_value(segment["count"]) + count
        return
    unsupported = cast(dict[str, object], breakdown["unsupported"])
    existing = cast(dict[str, object] | None, unsupported.get(key))
    if existing is None:
        unsupported[key] = {"role": role, "channel": channel, "count": count}
        return
    existing["count"] = _count_value(existing["count"]) + count


def _count_by_status(values: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _count_value(raw_value: object) -> int:
    if isinstance(raw_value, int) and not isinstance(raw_value, bool):
        return raw_value
    return int(str(raw_value))


def _role_for_job(
    required_actor_role: str | None,
    job_type: str,
    source_channel: str,
) -> str:
    normalized = _normalize_role(required_actor_role)
    if normalized != "unknown":
        return normalized
    if source_channel == "team_bot" and job_type in {
        "invoice_ocr",
        "expense_submission",
        "bank_statement_parse",
        "batch_attachment",
    }:
        return "employee"
    if source_channel == "desktop" and job_type in {
        "classification",
        "classification_batch",
        "reconciliation",
        "report_generation",
        "bank_statement_parse",
        "invoice_ocr",
    }:
        return "finance"
    if job_type.startswith("owner_"):
        return "owner"
    return "unknown"


def _normalize_role(raw_role: str | None) -> str:
    if raw_role is None:
        return "unknown"
    role = raw_role.strip()
    if role == "employee":
        return "employee"
    if role == "department_head":
        return "department_head"
    if role == "finance":
        return "finance"
    if role == "owner":
        return "owner"
    return "unknown"


def _channel_from_request_source(request_source: str) -> str:
    if request_source in {"bot_card", "chat"}:
        return "team_bot"
    if request_source == "page_action":
        return "desktop"
    return "unknown"


def _normalize_channel(raw_channel: str) -> str:
    if raw_channel in {"team_bot", "desktop"}:
        return raw_channel
    return "unknown"


def _string_value(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    value = str(raw_value).strip()
    return value or None
