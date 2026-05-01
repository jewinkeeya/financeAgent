"""审批 OCR evidence 字段裁剪与候选值读取 helper。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records
from migrations.schema import job_check_results

EUROPEAN_PUBLIC_EVIDENCE_FIELD_KEYS = (
    "amount_ht", "document_type", "due_date", "invoice_number",
    "supplier_siren", "supplier_tva_no", "tva_amount", "tva_rate",
    "payment_date", "received_amount", "sender_name", "bank_reference",
    # AI 编辑注释：分类字段在审批 evidence 中只作为 OCR / 人工 Review 的建议元数据公开。
    # 它们不能被前端解释成正式 PRD09 分类结果，也不能绕过审批 approved 后的下游门禁。
    "category_id", "suggested_category_id", "pcg_account", "suggested_pcg_code",
)
_DEFAULT_CORE_FIELDS = ("invoice_date", "amount_ttc")
_COLLECTION_PAYMENT_CORE_FIELDS = ("payment_date", "received_amount")


def load_ocr_record_field_maps(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
) -> dict[str, dict[str, dict[str, object]]]:
    """读取 OCR record 中 confirmed 与 normalized 两组字段。

    中文注释：审批卡 Review 需要展示 WARN / pending_review 的 OCR 候选值，
    但这些值不能被误当成 confirmed truth。这里把两组 JSON 分开返回，
    由调用方按 evidence 状态决定“展示候选”还是“消费确认值”。
    """

    ordered_source_file_ids = tuple(dict.fromkeys(source_file_ids))
    if not ordered_source_file_ids:
        return {}
    _ensure_table_for_sqlite_tests(connection, ocr_invoice_records)
    rows = (
        connection.execute(
            select(
                ocr_invoice_records.c.source_file_id,
                ocr_invoice_records.c.job_id,
                ocr_invoice_records.c.raw_values_json,
                ocr_invoice_records.c.confirmed_fields_json,
                ocr_invoice_records.c.normalized_values_json,
            ).where(
                ocr_invoice_records.c.company_id == company_id,
                ocr_invoice_records.c.source_file_id.in_(ordered_source_file_ids),
            )
        )
        .mappings()
        .all()
    )
    checker_reason_codes_by_job_id = _load_latest_checker_reason_codes(
        connection,
        job_ids=[str(row["job_id"]) for row in rows],
    )
    return {
        str(row["source_file_id"]): {
            # 中文注释：raw_values 只用于读取 checker reason_codes 这类结构化风险信号；
            # 审批卡仍不得把 raw OCR 字段展示成可提交业务值。
            "raw": _mapping(row.get("raw_values_json")),
            "checker": {
                "reason_codes": checker_reason_codes_by_job_id.get(str(row["job_id"]), [])
            },
            "confirmed": _mapping(row.get("confirmed_fields_json")),
            "normalized": _mapping(row.get("normalized_values_json")),
        }
        for row in rows
    }


def _load_latest_checker_reason_codes(
    connection: Connection,
    *,
    job_ids: Sequence[str],
) -> dict[str, list[str]]:
    """按 job_id 读取最新 checker reason_codes。"""

    ordered_job_ids = tuple(dict.fromkeys(job_ids))
    if not ordered_job_ids:
        return {}
    _ensure_table_for_sqlite_tests(connection, job_check_results)
    rows = (
        connection.execute(
            select(
                job_check_results.c.job_id,
                job_check_results.c.reason_code,
                job_check_results.c.details_json,
            )
            .where(job_check_results.c.job_id.in_(ordered_job_ids))
            .order_by(
                job_check_results.c.job_id.asc(),
                job_check_results.c.checked_at.desc(),
                job_check_results.c.created_at.desc(),
            )
        )
        .mappings()
        .all()
    )
    output: dict[str, list[str]] = {}
    for row in rows:
        job_id = str(row["job_id"])
        if job_id in output:
            continue
        details = _mapping(row.get("details_json"))
        codes = _string_list(details.get("reason_codes"))
        reason_code = _nullable_str(row.get("reason_code"))
        if reason_code and reason_code not in codes:
            codes.insert(0, reason_code)
        output[job_id] = codes
    return output


def review_display_fields(
    *,
    confirmed_fields: Mapping[str, object],
    normalized_fields: Mapping[str, object],
    confirmation_status: str,
) -> dict[str, object]:
    """返回 evidence row 可展示字段，不改变可信边界。

    中文注释：confirmed 凭证只能展示 confirmed_fields；WARN / pending_review
    凭证可以展示 normalized 候选供申请人 Review 预填。若少数字段已有 confirmed
    值，则 confirmed 值覆盖候选值，避免用户已确认内容被模型候选回退。
    """

    if confirmation_status == "confirmed" or not normalized_fields:
        return {str(key): value for key, value in confirmed_fields.items()}
    merged = {str(key): value for key, value in normalized_fields.items()}
    for key, value in confirmed_fields.items():
        if _is_present(value):
            merged[str(key)] = value
    return merged


def public_ocr_evidence_values(values: Mapping[str, object]) -> dict[str, object]:
    """裁剪审批卡可公开展示的 OCR 字段。"""

    return {
        "amount_ht": values.get("amount_ht"),
        "document_type": _nullable_str(values.get("document_type"))
        or _nullable_str(values.get("document_kind")),
        "due_date": _nullable_str(values.get("due_date")),
        "invoice_number": _nullable_str(values.get("invoice_number")),
        "supplier_name": _nullable_str(values.get("supplier_name")),
        "supplier_siren": _nullable_str(values.get("supplier_siren")),
        "supplier_tva_no": _nullable_str(values.get("supplier_tva_no")),
        "invoice_date": _nullable_str(values.get("invoice_date")),
        "tva_amount": values.get("tva_amount"),
        "tva_rate": values.get("tva_rate"),
        "amount_ttc": values.get("amount_ttc"),
        "currency": _nullable_str(values.get("currency")) or "EUR",
        "payment_date": _nullable_str(values.get("payment_date")),
        "received_amount": values.get("received_amount"),
        "sender_name": _nullable_str(values.get("sender_name")),
        "bank_reference": _nullable_str(values.get("bank_reference")),
        # AI 编辑注释：这里同时保留历史 OCR 字段名和 invoices 投影字段名。
        # Review 卡片只展示/回收建议分类，不做 PCG 主数据查询，也不写正式分类表。
        "category_id": _nullable_str(values.get("category_id"))
        or _nullable_str(values.get("suggested_category_id")),
        "suggested_category_id": _nullable_str(values.get("suggested_category_id"))
        or _nullable_str(values.get("category_id")),
        "pcg_account": _nullable_str(values.get("pcg_account"))
        or _nullable_str(values.get("suggested_pcg_code")),
        "suggested_pcg_code": _nullable_str(values.get("suggested_pcg_code"))
        or _nullable_str(values.get("pcg_account")),
    }


def has_required_core_fields(
    values: Mapping[str, object],
    *,
    ticket_type: str | None = None,
) -> bool:
    """判断 OCR evidence 是否具备当前审批类型可消费的核心字段。"""

    if ticket_type == "customer_collection":
        # 中文注释：回款材料可能是到账凭证，也可能是应收发票 / 单据。
        # 因此 confirmed evidence 允许 payment_date+received_amount 或
        # invoice_date+amount_ttc 任一组合，仍不推导清账或已到账事实。
        return _has_fields(values, _COLLECTION_PAYMENT_CORE_FIELDS) or _has_fields(
            values,
            _DEFAULT_CORE_FIELDS,
        )
    return _has_fields(values, _DEFAULT_CORE_FIELDS)


def _has_fields(values: Mapping[str, object], field_names: Sequence[str]) -> bool:
    for field_name in field_names:
        if not _is_present(values.get(field_name)):
            return False
    return True


def _mapping(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        return {}
    return {str(key): item for key, item in value.items()}


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _string_list(value: object) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if not isinstance(value, Sequence) or isinstance(value, (bytes, bytearray)):
        return []
    return [text for item in value if (text := _nullable_str(item))]


def _is_present(value: Any) -> bool:
    if value in (None, "", [], {}):
        return False
    if isinstance(value, str) and not value.strip():
        return False
    return True


def _ensure_table_for_sqlite_tests(connection: Connection, table: Any) -> None:
    """仅为 SQLite 测试库补建表，避免生产 PostgreSQL 读路径查 pg_catalog。"""

    if connection.dialect.name != "sqlite":
        return
    # 单元测试里部分内存库只创建当前用例需要的表；SQLite 场景保留 checkfirst
    # 兜底。生产库由 migration 管理表结构，详情查询不能每次读都做元数据探测。
    table.metadata.create_all(bind=connection, tables=[table], checkfirst=True)
