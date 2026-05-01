from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.export_store import (
    ExportFileChecksumMismatchError,
    ExportFileStorageMissingError,
    assert_export_file_integrity,
)
from migrations.schema import classifications, export_files, report_artifacts, transactions

REPORT_GENERATION_CHECKER_NAME = "report_generation_checker"
REPORT_GENERATION_CHECKER_RULE_VERSION = "report_generation_checker_v1"
MISSING_CLASSIFICATION_SOURCE_VERSION = "clsfp:missing"
_SOURCE_VERSION_PREFIX = "clsfp:v1:"


@dataclass(frozen=True, slots=True)
class ReportGenerationCheckInput:
    company_id: str
    report_type: str
    period_from: str
    period_to: str
    expected_source_version: str
    artifact_id: str | None


@dataclass(frozen=True, slots=True)
class ReportGenerationCheckerResult:
    status: str
    reason_code: str | None
    reason_codes: tuple[str, ...]
    summary: str
    details: dict[str, object]


def compute_report_generation_source_version(
    connection: Connection,
    *,
    company_id: str,
    period_from: str,
    period_to: str,
) -> str:
    # 报表任务的 source_version 必须来自当前 DB 中的分类结果，
    # 不能从 request、页面缓存或 artifact metadata 读取。这里只 fingerprint
    # 当前 period 内 transaction -> classification 的稳定字段，保证提交与 checker
    # 在不同事务中重算时能判定“数据是否已经被新分类版本替代”。
    period_start = _parse_period_datetime(period_from, end_of_day=False)
    period_end = _parse_period_datetime(period_to, end_of_day=True)
    rows = (
        connection.execute(
            select(
                transactions.c.id.label("transaction_id"),
                classifications.c.id.label("classification_id"),
                classifications.c.version_no,
                classifications.c.updated_at,
                classifications.c.pcg_code,
                classifications.c.status,
            )
            .select_from(
                transactions.join(
                    classifications,
                    classifications.c.transaction_id == transactions.c.id,
                )
            )
            .where(
                transactions.c.company_id == company_id,
                classifications.c.company_id == company_id,
                transactions.c.booked_at >= period_start,
                transactions.c.booked_at <= period_end,
            )
            .order_by(transactions.c.id.asc(), classifications.c.id.asc())
        )
        .mappings()
        .all()
    )
    if not rows:
        return MISSING_CLASSIFICATION_SOURCE_VERSION

    fingerprint_payload = [
        {
            "transaction_id": str(row["transaction_id"]),
            "classification_id": str(row["classification_id"]),
            "version_no": int(row["version_no"]),
            "updated_at": _datetime_to_fingerprint_value(row["updated_at"]),
            "pcg_code": str(row["pcg_code"]) if row["pcg_code"] is not None else None,
            "status": str(row["status"]),
        }
        for row in rows
    ]
    digest = hashlib.sha256(
        json.dumps(fingerprint_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    # source_version 要进入 `jobs.dedupe_key`，而 dedupe_key schema
    # 上限是 255 字符。这里保留确定性 SHA-256 语义但截短展示长度，避免长 company_id
    # 与完整 digest 组合后超过统一 jobs 表字段上限。
    return f"{_SOURCE_VERSION_PREFIX}{digest[:40]}"


def evaluate_report_generation_checker(
    connection: Connection,
    check_input: ReportGenerationCheckInput,
) -> ReportGenerationCheckerResult:
    # checker 只做确定性验证，不修改 artifact 正式业务内容。
    # 判定顺序先拦截缺失 artifact / 版本漂移等硬失败，再检查导出物理完整性；
    # artifact 内 legacy export metadata 只会写入 details，不能替代 export_files 正式行。
    artifact_row = _load_artifact_row(connection, check_input)
    if artifact_row is None:
        return _fail(
            "artifact_missing",
            "report_generation_checker FAIL: artifact missing",
            details={"artifact_id": check_input.artifact_id},
        )

    core_analysis = _analyze_core_line_items(artifact_row)
    if not core_analysis["has_core_line_items"]:
        return _fail(
            "core_line_items_empty",
            "report_generation_checker FAIL: core line items empty",
            details=_base_details(artifact_row) | core_analysis,
        )

    current_source_version = compute_report_generation_source_version(
        connection,
        company_id=check_input.company_id,
        period_from=check_input.period_from,
        period_to=check_input.period_to,
    )
    if current_source_version == MISSING_CLASSIFICATION_SOURCE_VERSION:
        return _fail(
            "classification_version_missing",
            "report_generation_checker FAIL: classification source version missing",
            details=_base_details(artifact_row)
            | core_analysis
            | {
                "expected_source_version": check_input.expected_source_version,
                "current_source_version": current_source_version,
            },
        )
    if current_source_version != check_input.expected_source_version:
        return _fail(
            "source_version_mismatch",
            "report_generation_checker FAIL: source version mismatch",
            details=_base_details(artifact_row)
            | core_analysis
            | {
                "expected_source_version": check_input.expected_source_version,
                "current_source_version": current_source_version,
            },
        )

    export_result = _check_formal_export_files(connection, artifact_row)
    if export_result["reason_code"] is not None:
        reason_code = str(export_result["reason_code"])
        return _fail(
            reason_code,
            f"report_generation_checker FAIL: {reason_code}",
            details=_base_details(artifact_row)
            | core_analysis
            | {
                "expected_source_version": check_input.expected_source_version,
                "current_source_version": current_source_version,
            }
            | export_result,
        )

    details = (
        _base_details(artifact_row)
        | core_analysis
        | {
            "expected_source_version": check_input.expected_source_version,
            "current_source_version": current_source_version,
        }
        | export_result
    )
    if core_analysis["has_estimated_core_line_items"]:
        return ReportGenerationCheckerResult(
            status="WARN",
            reason_code="estimated_core_line_items",
            reason_codes=("estimated_core_line_items",),
            summary="report_generation_checker WARN: estimated core line items",
            details=details,
        )
    return ReportGenerationCheckerResult(
        status="PASS",
        reason_code=None,
        reason_codes=(),
        summary="report_generation_checker PASS",
        details=details,
    )


def _load_artifact_row(
    connection: Connection,
    check_input: ReportGenerationCheckInput,
) -> RowMapping | None:
    if check_input.artifact_id is None:
        return None
    return (
        connection.execute(
            select(report_artifacts).where(
                report_artifacts.c.company_id == check_input.company_id,
                report_artifacts.c.report_type == check_input.report_type,
                report_artifacts.c.period_from == check_input.period_from,
                report_artifacts.c.period_to == check_input.period_to,
                report_artifacts.c.id == check_input.artifact_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def _analyze_core_line_items(artifact_row: RowMapping) -> dict[str, object]:
    raw_snapshot = artifact_row["snapshot_json"]
    snapshot = raw_snapshot if isinstance(raw_snapshot, dict) else {}
    raw_reports = snapshot.get("reports")
    reports = raw_reports if isinstance(raw_reports, dict) else {}
    #     # 旧实现只看 report 第一层 dict，容易把“只有 template/language 等壳字段”的快照
    # 误判为有核心行项。这里改成递归检查：
    # 1) 至少要出现可解释的财务结构（数字字段、sections、line_values）；
    # 2) estimated 标记也按递归汇总，避免只在深层行项里标注时被漏判。
    analyzed_reports = 0
    core_report_count = 0
    has_estimated_core_line_items = False
    for report_payload in reports.values():
        if not isinstance(report_payload, dict):
            continue
        normalized_report = {str(key): value for key, value in report_payload.items()}
        analyzed_reports += 1
        if _report_payload_has_business_value(normalized_report):
            core_report_count += 1
            has_estimated_core_line_items = (
                has_estimated_core_line_items
                or _report_payload_is_estimated(normalized_report)
            )
    return {
        "analyzed_report_count": analyzed_reports,
        "core_line_count": core_report_count,
        "has_core_line_items": core_report_count > 0,
        "has_estimated_core_line_items": has_estimated_core_line_items,
    }


def _report_payload_has_business_value(payload: dict[str, object]) -> bool:
    for key, value in payload.items():
        # estimated 标记用于可信度判断，不代表业务值本身。
        if key in {"estimated", "is_estimated", "estimated_flag"}:
            continue
        if value is None:
            continue
        if isinstance(value, (int, float)):
            return True
        if isinstance(value, str):
            # 仅有模板/语言/id 这类元信息不算核心行项。
            if key in {"template", "language", "id", "label", "line_type"}:
                continue
            if value.strip():
                return True
            continue
        if isinstance(value, dict):
            nested = {str(nested_key): nested_value for nested_key, nested_value in value.items()}
            if _report_payload_has_business_value(nested):
                return True
            continue
        if isinstance(value, list):
            if any(_nested_value_has_business_value(item) for item in value):
                return True
            continue
        # 兜底：未知对象类型只要存在即按“有业务值”处理，避免新结构被误判为空。
        return True
    return False


def _nested_value_has_business_value(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        nested = {str(nested_key): nested_value for nested_key, nested_value in value.items()}
        return _report_payload_has_business_value(nested)
    if isinstance(value, list):
        return any(_nested_value_has_business_value(item) for item in value)
    return True


def _report_payload_is_estimated(payload: dict[str, object]) -> bool:
    if any(bool(payload.get(key)) for key in ("estimated", "is_estimated", "estimated_flag")):
        return True
    for value in payload.values():
        if isinstance(value, dict):
            nested = {str(nested_key): nested_value for nested_key, nested_value in value.items()}
            if _report_payload_is_estimated(nested):
                return True
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    nested_item = {
                        str(nested_key): nested_value for nested_key, nested_value in item.items()
                    }
                    if _report_payload_is_estimated(nested_item):
                        return True
    return False


def _check_formal_export_files(
    connection: Connection,
    artifact_row: RowMapping,
) -> dict[str, object]:
    export_rows = (
        connection.execute(
            select(export_files)
            .where(
                export_files.c.company_id == str(artifact_row["company_id"]),
                export_files.c.artifact_id == str(artifact_row["id"]),
            )
            .order_by(export_files.c.generated_at.desc(), export_files.c.export_format.asc())
        )
        .mappings()
        .all()
    )
    if not export_rows:
        return {
            "reason_code": "export_file_missing",
            "formal_export_count": 0,
            "accessible_export_count": 0,
            "artifact_export_metadata_only": bool(artifact_row["export_metadata_json"]),
        }

    accessible_export_ids: list[str] = []
    inaccessible_export_ids: list[str] = []
    for row in export_rows:
        # `export_files` 行只有在自身验证状态未失败且物理文件完整时，
        # 才能证明报表导出“存在且可访问”。这里不因为 DB 行存在就放行，避免把
        # 已被 export_prepare 标记为 FAIL 的文件重新升级成 report checker PASS。
        if str(row["verification_status"]) == "FAIL":
            inaccessible_export_ids.append(str(row["id"]))
            continue
        try:
            assert_export_file_integrity(row)
        except (ExportFileStorageMissingError, ExportFileChecksumMismatchError):
            inaccessible_export_ids.append(str(row["id"]))
            continue
        accessible_export_ids.append(str(row["id"]))
    if not accessible_export_ids:
        return {
            "reason_code": "export_file_inaccessible",
            "formal_export_count": len(export_rows),
            "accessible_export_count": 0,
            "inaccessible_export_ids": inaccessible_export_ids,
        }
    return {
        "reason_code": None,
        "formal_export_count": len(export_rows),
        "accessible_export_count": len(accessible_export_ids),
        "accessible_export_ids": accessible_export_ids,
    }


def _base_details(artifact_row: RowMapping) -> dict[str, object]:
    return {
        "artifact_id": str(artifact_row["id"]),
        "artifact_source_version": str(artifact_row["source_version"]),
        "artifact_verification_status": str(artifact_row["verification_status"]),
    }


def _fail(
    reason_code: str,
    summary: str,
    *,
    details: dict[str, object],
) -> ReportGenerationCheckerResult:
    return ReportGenerationCheckerResult(
        status="FAIL",
        reason_code=reason_code,
        reason_codes=(reason_code,),
        summary=summary,
        details=details,
    )


def _parse_period_datetime(period_value: str, *, end_of_day: bool) -> datetime:
    parsed = date.fromisoformat(period_value)
    if end_of_day:
        return datetime(parsed.year, parsed.month, parsed.day, 23, 59, 59, tzinfo=UTC)
    return datetime(parsed.year, parsed.month, parsed.day, tzinfo=UTC)


def _datetime_to_fingerprint_value(value: Any) -> str | None:
    if isinstance(value, datetime):
        normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return normalized.astimezone(UTC).isoformat(timespec="microseconds")
    if value is None:
        return None
    return str(value)
