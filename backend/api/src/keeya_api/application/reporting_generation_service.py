"""Reporting generation service.

生成服务保留原 `generate_report_artifact` 行为，并把取数、快照、版本、trace 与
verifier 门禁委托给拆分后的 helper，避免 facade 再承载具体业务编排。
"""

from __future__ import annotations

import calendar
import logging
from datetime import date

from keeya_api.application.report_generation_task import (
    ReportGenerationTaskEnvelope,
    build_report_generation_task_envelope,
    extract_report_generation_reason_codes,
    resolve_report_generation_result_ref_id,
    resolve_report_generation_verification_status,
)
from keeya_api.application.reporting_checker_adapter import (
    evaluate_report_verifier_gate,
    raise_if_report_gate_blocked,
)
from keeya_api.application.reporting_engine import (
    ReportingError,
    _build_artifact_id,
    _normalize_requested_template,
    _nullable_str,
    _resolve_template_used_label,
    _warning,
)
from keeya_api.application.reporting_engine_publish_gate import (
    evaluate_strict_statutory_publish_gate,
    publish_gate_to_sync_decision,
)
from keeya_api.application.reporting_preview_export_service import (
    materialize_preview_exports,
)
from keeya_api.application.reporting_resolution_service import (
    _build_artifact_snapshot_for_report_type,
    _build_snapshot,
    _resolve_artifact_report_types,
    _resolve_source_rows,
    _resolve_template,
)
from keeya_api.application.reporting_version_service import (
    HTTP_422_STATUS,
    REPORT_GENERATION_TOOL_NAME,
    REPORTING_TELEMETRY_MESSAGE_TEMPLATE,
    _artifact_to_row_payload,
    _build_default_exports,
    _build_preview_artifact_id,
    _build_source_version,
    _build_trace_refs,
    _normalize_report_export_format,
    _persist_report_trace_records,
    _resolve_period_data_status,
    _resolve_period_range,
    _resolve_report_created_by,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.reporting_store import (
    build_period_key,
    get_next_report_version,
    get_reporting_profile,
    insert_report_artifact,
    list_bank_account_enterprise_types,
)
from keeya_api.infra.telemetry import (
    build_report_generation_telemetry_events,
    normalize_backend_task_role,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ReportArtifactContract,
    ReportGenerateRequestContract,
    ReportGenerateResponseContract,
    ReportIssueContract,
)
from keeya_domain import TaskState, VerificationStatus

logger = logging.getLogger(__name__)

def generate_report_artifact(
    *,
    auth_context: AuthContext,
    request: ReportGenerateRequestContract,
) -> ReportGenerateResponseContract:
    # 对外仍暴露原来的 generate contract（生成契约），
    # 但内部先包一层 report_generation
    # 任务壳，目的是让 `/api/reports/generate` 至少具备最小任务闭环与 telemetry 审计能力。
    # 这样既不破坏当前 API 使用方，又能把“任务事件”和“artifact 真相源”明确区分开。
    task_envelope = build_report_generation_task_envelope(
        company_id=auth_context.company_id,
        request_source=auth_context.request_source,
        request=request,
    )
    try:
        response = _generate_report_artifact_core(
            auth_context=auth_context,
            request=request,
        )
    except ReportingError as exc:
        _log_report_generation_failure_telemetry(
            auth_context=auth_context,
            task_envelope=task_envelope,
            error_code=exc.detail,
        )
        raise
    _log_report_generation_success_telemetry(
        auth_context=auth_context,
        task_envelope=task_envelope,
        response=response,
    )
    return response


def _generate_report_artifact_core(
    *,
    auth_context: AuthContext,
    request: ReportGenerateRequestContract,
) -> ReportGenerateResponseContract:
    """生成报表快照，并按请求决定是否定稿落库。

    这里刻意把“模板路由”“取数优先级”“artifact 快照写入”集中在一个 service 中：
    - 模板真相源只有 `enterprise_type`；
    - `report_regime` 只作为 metadata/fallback context；
    - `finalize=False` 时只返回预览结果，不写 `report_artifacts`；
    - `finalize=True` 时才写正式定稿版本，detail/export 后续只读该 artifact。
    """

    period_from, period_to = _resolve_period_range(
        period_from=request.period_from,
        period_to=request.period_to,
    )
    if period_from > period_to:
        raise ReportingError(
            status_code=HTTP_422_STATUS,
            detail="period_range_invalid",
        )
    period_key = build_period_key(period_from=period_from, period_to=period_to)

    # Demo 阶段把“是否落库”显式绑定到 request.finalize。
    # 这样同一个生成入口既能服务预览（不落库）也能服务定稿（落库），并且避免预览
    # 污染正式版本号。
    finalize_requested = bool(request.finalize)
    # 生成阶段统一使用请求里的导出格式；空值回退 `pdf`，非法值直接按 422 拦截。
    requested_export_format = _normalize_report_export_format(
        raw_export_format=request.export_format
    )
    # `compare_previous=True` 时，生成链路会在同一次计算中附带“前期等价区间”。
    # 这里提前归一化布尔值，保证后续分支只处理明确的 True/False，不受 None/空值干扰。
    compare_previous_requested = bool(request.compare_previous)
    with get_engine().begin() as connection:
        period_status_warnings = _resolve_period_data_status(
            connection=connection,
            company_id=auth_context.company_id,
            period_from=period_from,
            period_to=period_to,
            report_family=request.report_family,
            strict_mode=request.strict_mode,
        )
        profile_row = get_reporting_profile(connection, auth_context.company_id)
        enterprise_types = list_bank_account_enterprise_types(connection, auth_context.company_id)
        template_resolution = _resolve_template(
            request=request,
            enterprise_types=enterprise_types,
            report_regime=_nullable_str(profile_row["report_regime"]) if profile_row else None,
        )
        source_resolution = _resolve_source_rows(
            connection=connection,
            company_id=auth_context.company_id,
            period_key=period_key,
            period_from=period_from,
            period_to=period_to,
            report_type=request.report_type,
            report_family=request.report_family,
            strict_mode=request.strict_mode,
            template_warnings=template_resolution.warnings,
        )
        source_version = _build_source_version(
            source_mode=source_resolution.source_mode,
            period_key=period_key,
            rows=source_resolution.rows,
        )
        target_report_types = _resolve_artifact_report_types(request.report_type)
        snapshot_result = _build_snapshot(
            report_type=request.report_type,
            source_mode=source_resolution.source_mode,
            source_version=source_version,
            rows=source_resolution.rows,
            period_from=period_from,
            period_to=period_to,
            template_resolution=template_resolution,
        )
        compare_previous_warnings: list[ReportIssueContract] = []
        base_snapshot_for_artifact = dict(snapshot_result.snapshot)
        if compare_previous_requested:
            comparison_payload, compare_previous_warnings = _build_previous_period_comparison(
                connection=connection,
                company_id=auth_context.company_id,
                request=request,
                period_from=period_from,
                period_to=period_to,
                template_resolution=template_resolution,
            )
            # compare_previous 属于 snapshot 元信息：它不会改变“本期”报表金额，
            # 但会决定响应里是否携带前期对比数据。因此这里把 comparison 固化进
            # snapshot_json，保证 detail/trace 后续读取时仍可复现同一语义。
            base_snapshot_for_artifact["compare_previous"] = True
            base_snapshot_for_artifact["comparison"] = comparison_payload
        warnings = [
            *period_status_warnings,
            *template_resolution.warnings,
            *source_resolution.warnings,
            *snapshot_result.warnings,
            *compare_previous_warnings,
        ]
        errors = list(snapshot_result.errors)
        verification_status = VerificationStatus.FAIL if errors else (
            VerificationStatus.WARN if warnings else VerificationStatus.PASS
        )
        publish_gate = evaluate_strict_statutory_publish_gate(
            request=request,
            warnings=warnings,
            errors=errors,
        )
        trace_refs = _build_trace_refs(
            source_mode=source_resolution.source_mode,
            rows=source_resolution.rows,
        )
        created_by = _resolve_report_created_by(auth_context=auth_context)
        artifacts: list[ReportArtifactContract] = []
        for report_type in target_report_types:
            artifact_template_used = _resolve_template_used_label(
                report_type=report_type,
                pnl_template=template_resolution.pnl_template,
                bilan_template=template_resolution.bilan_template,
            )
            artifact_snapshot = _build_artifact_snapshot_for_report_type(
                base_snapshot=base_snapshot_for_artifact,
                report_type=report_type,
                template_used=artifact_template_used,
            )
            if finalize_requested:
                # 定稿路径按“具体报表类型”独立推进版本号。
                # 这样 `all` 一次生成拆成三份 artifact 后，每张表（pnl/bilan/cash_flow）
                # 都能维持独立、可追溯的版本序列。
                version_no = get_next_report_version(
                    connection,
                    company_id=auth_context.company_id,
                    report_type=report_type,
                    period_key=period_key,
                )
                artifact_id = _build_artifact_id(
                    report_type=report_type,
                    period_key=period_key,
                    version_no=version_no,
                )
                exports = _build_default_exports(
                    artifact_id=artifact_id,
                    report_type=report_type,
                    period_key=period_key,
                    version_no=version_no,
                    export_format=requested_export_format,
                )
            else:
                # 预览路径不落正式库，所以 version_no 固定为 0，避免与真实版本号混淆。
                version_no = 0
                artifact_id = _build_preview_artifact_id(
                    report_type=report_type,
                    period_key=period_key,
                )
                exports = []
            artifact = ReportArtifactContract(
                id=artifact_id,
                company_id=auth_context.company_id,
                report_type=report_type,
                period_key=period_key,
                period_from=period_from.isoformat(),
                period_to=period_to.isoformat(),
                requested_template=_normalize_requested_template(request.requested_template),
                template_used=artifact_template_used,
                report_family=request.report_family,
                strict_mode=request.strict_mode,
                source_mode=source_resolution.source_mode,
                source_version=source_version,
                trace_version=1,
                version_no=version_no,
                verification_status=verification_status,
                snapshot_json=artifact_snapshot,
                warnings=list(warnings),
                errors=errors,
                disclaimer=source_resolution.disclaimer,
                trace_refs=list(trace_refs),
                exports=exports,
                is_finalized=finalize_requested,
            )
            if not finalize_requested:
                # 预览模式允许“下载当次渲染结果”，但不会写入 report_artifacts/report_versions。
                # 这里把文件落到导出目录并登记短期索引，供预览下载接口读取。
                artifact = artifact.model_copy(
                    update={
                        "exports": materialize_preview_exports(
                            artifact=artifact,
                            export_format=requested_export_format,
                        )
                    }
                )
            artifacts.append(artifact)
            if finalize_requested:
                sync_gate_decision = evaluate_report_verifier_gate(
                    operation="report_finalize",
                    prompt_id="reporting.finalize",
                    reason_codes=publish_gate.reason_codes,
                    runtime_context={
                        "company_id": auth_context.company_id,
                        "report_type": report_type,
                        "period_key": period_key,
                    },
                    verdict=publish_gate.verification_status,
                    # operating 报表允许以 WARN 交付，并在 artifact / chat preview 中
                    # 明示不完整分类等限制；strict/statutory 的 WARN 会先被
                    # publish_gate.allow_publish=False 阻断，不能走到正式落库。
                    block_on_warn=not publish_gate.allow_publish,
                )
                if not publish_gate.allow_publish:
                    # strict/statutory checker 的 WARN/FAIL 是发布门禁，
                    # 不能因为 sync gate 在 fake/测试环境返回 PASS 就继续落库；
                    # 这里使用本地 checker verdict 组装阻断 detail，同时附带 sync gate
                    # evidence 便于复核是哪一次 report_finalize 入口触发。
                    raise_if_report_gate_blocked(
                        reason_code="strict_statutory_publish_gate_blocked",
                        gate=publish_gate_to_sync_decision(
                            publish_gate,
                            sync_decision=sync_gate_decision,
                        ),
                    )
                # 定稿写入前必须先通过 reporting verifier gate；
                # 这里阻断发生在 insert_report_artifact / trace persistence 之前，
                # 确保 verifier FAIL 或被配置阻断的 WARN/degraded 不会产生正式 artifact。
                raise_if_report_gate_blocked(
                    reason_code="report_verifier_blocked",
                    gate=sync_gate_decision,
                )
                insert_report_artifact(
                    connection,
                    payload=_artifact_to_row_payload(artifact),
                )
                _persist_report_trace_records(
                    connection=connection,
                    artifact=artifact,
                    snapshot_json=artifact_snapshot,
                    source_row_count=len(source_resolution.rows),
                    created_by=created_by,
                )
    return ReportGenerateResponseContract(
        status="generated" if finalize_requested else "preview_generated",
        artifacts=artifacts,
        warnings=list(warnings),
        errors=errors,
        disclaimer=source_resolution.disclaimer,
    )


def _log_report_generation_success_telemetry(
    *,
    auth_context: AuthContext,
    task_envelope: ReportGenerationTaskEnvelope,
    response: ReportGenerateResponseContract,
) -> None:
    verification_status = resolve_report_generation_verification_status(response)
    result_ref_id = resolve_report_generation_result_ref_id(response)
    telemetry_events = build_report_generation_telemetry_events(
        company_id=auth_context.company_id,
        role=normalize_backend_task_role(auth_context.role.value),
        channel=auth_context.channel.value,
        job_id=task_envelope.job_id,
        business_ref_type=task_envelope.business_ref_type,
        business_ref_id=task_envelope.business_ref_id,
        occurred_at=task_envelope.occurred_at,
        task_state=TaskState.SUCCEEDED.value,
        verification_status=verification_status.value,
        tool_name=REPORT_GENERATION_TOOL_NAME,
        request_source=task_envelope.request_source.value,
        operation=task_envelope.operation,
        result_ref_id=result_ref_id,
        reason_codes=extract_report_generation_reason_codes(response),
    )
    for event in telemetry_events:
        logger.info(REPORTING_TELEMETRY_MESSAGE_TEMPLATE, event)


def _build_previous_period_comparison(
    *,
    connection,
    company_id: str,
    request: ReportGenerateRequestContract,
    period_from: date,
    period_to: date,
    template_resolution,
) -> tuple[dict[str, object], list[ReportIssueContract]]:
    """构建 compare_previous 的前期对比结果。

    设计边界说明：
    1. compare_previous 只增强“展示层可对比信息”，不改变当前期间主报表的生成与定稿语义；
    2. 前期不可用（无数据、无分类、strict 源未就绪）时不阻断当前报表，转为结构化 warning；
    3. 仅当出现未知/非业务可恢复异常时才抛出，避免吞掉真实系统故障。
    """

    previous_from, previous_to = _resolve_previous_equivalent_period(
        period_from=period_from,
        period_to=period_to,
    )
    comparison_payload: dict[str, object] = {
        "current_period": {
            "period_from": period_from.isoformat(),
            "period_to": period_to.isoformat(),
        },
        "previous_period": {
            "period_from": previous_from.isoformat(),
            "period_to": previous_to.isoformat(),
        },
        "previous_available": False,
        "previous_reports": {},
        "render_hint": "dash_when_missing",
    }
    try:
        previous_period_key = build_period_key(
            period_from=previous_from,
            period_to=previous_to,
        )
        previous_period_warnings = _resolve_period_data_status(
            connection=connection,
            company_id=company_id,
            period_from=previous_from,
            period_to=previous_to,
            report_family=request.report_family,
            strict_mode=request.strict_mode,
        )
        previous_source = _resolve_source_rows(
            connection=connection,
            company_id=company_id,
            period_key=previous_period_key,
            period_from=previous_from,
            period_to=previous_to,
            report_type=request.report_type,
            report_family=request.report_family,
            strict_mode=request.strict_mode,
            template_warnings=(),
        )
        previous_source_version = _build_source_version(
            source_mode=previous_source.source_mode,
            period_key=previous_period_key,
            rows=previous_source.rows,
        )
        previous_snapshot_result = _build_snapshot(
            report_type=request.report_type,
            source_mode=previous_source.source_mode,
            source_version=previous_source_version,
            rows=previous_source.rows,
            period_from=previous_from,
            period_to=previous_to,
            template_resolution=template_resolution,
        )
        if previous_snapshot_result.errors:
            # 前期对比失败不能影响本期可交付性；这里退化为“前期不可用”并显式提示原因。
            comparison_payload["unavailable_reason"] = "compare_previous_snapshot_has_errors"
            return (
                comparison_payload,
                [
                    _warning(
                        "compare_previous_unavailable",
                        (
                            "前期对比报表存在校验错误，已跳过前期列。"
                            "当前期间报表仍按原规则生成。"
                        ),
                    )
                ],
            )
        comparison_payload.update(
            {
                "previous_available": True,
                "previous_source_mode": previous_source.source_mode,
                "previous_source_version": previous_source_version,
                "previous_reports": previous_snapshot_result.snapshot.get("reports", {}),
                "previous_disclaimer": previous_source.disclaimer,
            }
        )
        comparison_warnings: list[ReportIssueContract] = []
        for issue in (
            list(previous_period_warnings)
            + list(previous_source.warnings)
            + list(previous_snapshot_result.warnings)
        ):
            comparison_warnings.append(_decorate_compare_previous_issue(issue))
        return comparison_payload, comparison_warnings
    except ReportingError as exc:
        # 这些错误属于“前期数据不可比较”的业务分支，按 PRD 要求转换为 warning，
        # 不阻断当前期间报表输出。
        recoverable_reasons = {
            "no_data",
            "no_classifications",
            "incomplete_classifications",
            "strict_source_not_ready",
            "pending_postings",
            "trial_balance_unbalanced",
        }
        if exc.detail not in recoverable_reasons:
            raise
        comparison_payload["unavailable_reason"] = exc.detail
        return (
            comparison_payload,
            [
                _warning(
                    "compare_previous_unavailable",
                    (
                        "前期等价区间暂无可比数据（"
                        f"{previous_from.isoformat()} ~ {previous_to.isoformat()}），"
                        f"原因：{exc.detail}。"
                    ),
                )
            ],
        )


def _decorate_compare_previous_issue(issue: ReportIssueContract) -> ReportIssueContract:
    """把前期计算产生的 warning 统一加前缀，避免与本期 warning 语义混淆。"""

    return _warning(
        f"compare_previous_{issue.code}",
        f"前期对比：{issue.message}",
    )


def _resolve_previous_equivalent_period(*, period_from: date, period_to: date) -> tuple[date, date]:
    """计算“前期等价区间”（默认回退到去年同区间）。

    关键细节：
    - 闰年 2 月 29 日在上一年可能不存在，这里按“同月最后一天”回退；
    - 该函数只负责日期映射，不负责业务校验（数据是否存在由上层流程判断）。
    """

    return (
        _shift_date_to_previous_year(period_from),
        _shift_date_to_previous_year(period_to),
    )


def _shift_date_to_previous_year(value: date) -> date:
    """把日期平移到上一年，同时处理闰年越界。"""

    target_year = value.year - 1
    max_day = calendar.monthrange(target_year, value.month)[1]
    return value.replace(year=target_year, day=min(value.day, max_day))


def _log_report_generation_failure_telemetry(
    *,
    auth_context: AuthContext,
    task_envelope: ReportGenerationTaskEnvelope,
    error_code: str,
) -> None:
    # 失败路径只允许记录任务状态收口，不能提前写 `verification.completed`
    # 或 `business.result_persisted`。否则 strict mode / 模板校验失败时会在日志里伪造
    # “结果已验证、已落库”的假事实，破坏 benchmark 与审计可信度。
    telemetry_events = build_report_generation_telemetry_events(
        company_id=auth_context.company_id,
        role=normalize_backend_task_role(auth_context.role.value),
        channel=auth_context.channel.value,
        job_id=task_envelope.job_id,
        business_ref_type=task_envelope.business_ref_type,
        business_ref_id=task_envelope.business_ref_id,
        occurred_at=task_envelope.occurred_at,
        task_state=TaskState.FAILED.value,
        verification_status=VerificationStatus.PENDING.value,
        tool_name=REPORT_GENERATION_TOOL_NAME,
        request_source=task_envelope.request_source.value,
        operation=task_envelope.operation,
        error_code=error_code,
    )
    for event in telemetry_events:
        logger.info(REPORTING_TELEMETRY_MESSAGE_TEMPLATE, event)
