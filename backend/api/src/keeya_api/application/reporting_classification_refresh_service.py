"""分类修正后的报表自动重算服务。

PRD 12 要求：当用户修正分类且交易落在已生成报表期间内时，系统应自动重算受影响报表。
本模块只负责“识别受影响报表并触发重算”，不改变分类写入主流程的成功/失败语义。
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any

from keeya_api.application.reporting import ReportingError, generate_report_artifact
from keeya_api.application.reporting_engine import _normalize_json_object, _nullable_str
from keeya_api.application.reporting_version_service import _row_to_report_artifact
from keeya_api.infra.database import get_engine
from keeya_api.infra.reporting_store import list_report_artifact_rows
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ReportGenerateRequestContract

logger = logging.getLogger(__name__)


def refresh_reports_after_classification_fix(
    *,
    auth_context: AuthContext,
    transaction_booked_at: Any,
) -> list[str]:
    """按交易日期重算受影响报表，并返回新 artifact id 列表。

    关键边界：
    1. 仅重算“定稿 + classification fallback 来源”的报表，避免对 ledger/journal 正式口径重复计算；
    2. 只取每组维度的最新版本，避免一次修正触发历史版本链级联重放；
    3. 重算失败不会回滚分类修正，失败只记日志，保证人工修正主流程可用性。
    """

    booked_date = _coerce_booked_date(transaction_booked_at)
    if booked_date is None:
        return []
    with get_engine().begin() as connection:
        # 自动重算需要扫描当前公司全部未归档报表，不使用 Reports 页面分页限制。
        rows, _total = list_report_artifact_rows(connection, auth_context.company_id)
    candidates = _pick_latest_refresh_candidates(rows=rows, booked_date=booked_date)
    refreshed_artifact_ids: list[str] = []
    for request in candidates:
        try:
            response = generate_report_artifact(
                auth_context=auth_context,
                request=request,
            )
        except ReportingError as exc:
            logger.warning(
                (
                    "skip auto report refresh after manual classification: "
                    "reason=%s period=%s~%s type=%s"
                ),
                exc.detail,
                request.period_from,
                request.period_to,
                request.report_type,
            )
            continue
        refreshed_artifact_ids.extend(
            artifact.id for artifact in response.artifacts if artifact.is_finalized
        )
    return refreshed_artifact_ids


def _pick_latest_refresh_candidates(
    *,
    rows: list[dict[str, object] | Any],
    booked_date: date,
) -> list[ReportGenerateRequestContract]:
    """从历史 artifact 中筛出“需要自动重算”的最新版本请求。"""

    selected_requests: list[ReportGenerateRequestContract] = []
    seen_keys: set[tuple[object, ...]] = set()
    for row in rows:
        artifact = _row_to_report_artifact(dict(row))
        if not artifact.is_finalized:
            continue
        if artifact.source_mode != "classifications_transactions":
            # 这条自动重算钩子只服务 classification fallback 口径。
            # 若报表来源已切到 ledger/journal，分类改动不会直接影响结果，避免误触发。
            continue
        period_from = date.fromisoformat(artifact.period_from)
        period_to = date.fromisoformat(artifact.period_to)
        if booked_date < period_from or booked_date > period_to:
            continue
        compare_previous = _read_compare_previous_flag(snapshot_json=artifact.snapshot_json)
        export_format = _pick_export_format(artifact=artifact)
        dedupe_key = (
            artifact.report_type,
            artifact.period_from,
            artifact.period_to,
            artifact.requested_template or "auto",
            artifact.report_family,
            artifact.strict_mode,
            compare_previous,
            export_format,
        )
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        # 等效关系：自动重算等效于“用原 artifact 请求参数再次调用
        # generate_report_artifact(..., finalize=True)”。
        # 这样能复用既有 publish gate / trace / 版本化逻辑，不引入新分叉。
        selected_requests.append(
            ReportGenerateRequestContract(
                report_type=artifact.report_type,
                export_format=export_format,
                requested_template=artifact.requested_template,
                report_family=artifact.report_family,
                strict_mode=artifact.strict_mode,
                period_from=artifact.period_from,
                period_to=artifact.period_to,
                compare_previous=compare_previous,
                finalize=True,
            )
        )
    return selected_requests


def _pick_export_format(*, artifact) -> str:
    """优先复用历史 artifact 的导出格式；缺失时回退到 pdf。"""

    if artifact.exports:
        candidate = _nullable_str(artifact.exports[0].export_format)
        if candidate is not None:
            return candidate
    return "pdf"


def _read_compare_previous_flag(*, snapshot_json: dict[str, object]) -> bool:
    """从历史 snapshot 读取 compare_previous 标记。"""

    return bool(_normalize_json_object(snapshot_json).get("compare_previous", False))


def _coerce_booked_date(raw_value: Any) -> date | None:
    """把交易时间字段规范化为 date。"""

    if isinstance(raw_value, date) and not isinstance(raw_value, datetime):
        return raw_value
    if isinstance(raw_value, datetime):
        normalized = raw_value if raw_value.tzinfo is not None else raw_value.replace(tzinfo=UTC)
        return normalized.date()
    if isinstance(raw_value, str):
        candidate = raw_value.strip()
        if not candidate:
            return None
        try:
            # 先尝试纯日期，避免时区字符串解析产生歧义。
            return date.fromisoformat(candidate)
        except ValueError:
            try:
                return datetime.fromisoformat(candidate.replace("Z", "+00:00")).date()
            except ValueError:
                return None
    return None
