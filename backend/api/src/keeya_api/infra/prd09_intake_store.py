from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.invoice_category_suggestion import (
    suggest_invoice_category_from_confirmed_fields,
)
from keeya_api.infra.approval_workflow_store import (
    ApprovalEvidenceCrossCompanyError,
    resolve_approval_ocr_evidence,
)
from keeya_api.infra.classification_task_store import (
    CLASSIFICATION_JOB_TYPE,
    CLASSIFICATION_SOURCE_BUSINESS_REF_TYPE,
    RECONCILIATION_JOB_TYPE,
    RECONCILIATION_SOURCE_BUSINESS_REF_TYPE,
    build_source_classification_active_dedupe_key,
    build_source_reconciliation_active_dedupe_key,
    create_source_intake_task_submission,
)
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records
from keeya_domain import SourceChannel, VerificationStatus
from migrations.schema import (
    NAMING_CONVENTION,
    approval_action_logs,
    approval_tickets,
    company_accounting_profiles,
    invoices,
    jobs,
    pcg_categories,
    source_files,
    transactions,
)

_OCR_JOB_TYPE = "invoice_ocr"
_BANK_STATEMENT_JOB_TYPE = "bank_statement_parse"
RECONCILIATION_APPROVAL_BUSINESS_REF_TYPE = "reconciliation_approval_ticket"

_record_metadata = MetaData(naming_convention=NAMING_CONVENTION)

bank_statement_parse_records = Table(
    "bank_statement_parse_records",
    _record_metadata,
    Column("id", String(64), primary_key=True),
    Column("company_id", String(64), nullable=False, index=True),
    Column("source_file_id", String(64), nullable=False, index=True),
    Column("job_id", String(64), nullable=False, index=True),
    Column("checker_json", JSON(), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


@dataclass(frozen=True, slots=True)
class Prd09IntakeResult:
    accepted: bool
    reason_code: str | None
    downstream_job_ids: tuple[str, ...]


def create_confirmed_invoice_prd09_intake(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
    now: datetime,
) -> Prd09IntakeResult:
    # 发票 OCR 进入 PRD09 的唯一可信输入是人工/自动确认后的
    # confirmed_fields_json。raw_values_json 与 normalized_values_json 只保留审计，
    # 这里即使存在也不读取，避免把未确认解析值扩散到分类/对账主链路。
    source_block = _validate_source_file_company(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
    )
    if source_block is not None:
        return _blocked(source_block)
    job_row = _load_same_company_job(
        connection,
        company_id=company_id,
        job_id=job_id,
        source_file_id=source_file_id,
        job_type=_OCR_JOB_TYPE,
    )
    if job_row is None:
        return _blocked("prd09_intake.cross_company_job")

    invoice_row = (
        connection.execute(
            select(invoices).where(
                invoices.c.company_id == company_id,
                invoices.c.source_file_id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    if invoice_row is None or invoice_row["confirmation_status"] != "confirmed":
        return _blocked("prd09_intake.invoice_not_confirmed")
    if VerificationStatus(str(invoice_row["verification_status"])) is VerificationStatus.FAIL:
        return _blocked("prd09_intake.verification_failed")

    record_row = (
        connection.execute(
            select(ocr_invoice_records).where(
                ocr_invoice_records.c.company_id == company_id,
                ocr_invoice_records.c.source_file_id == source_file_id,
                ocr_invoice_records.c.job_id == job_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    confirmed_fields = _mapping_value(
        record_row["confirmed_fields_json"] if record_row is not None else None
    )
    effective_confirmed_fields = _with_invoice_category_suggestion(
        connection,
        company_id=company_id,
        confirmed_fields=confirmed_fields,
        invoice_row=invoice_row,
    )
    mapped_invoice = _map_confirmed_invoice_fields(effective_confirmed_fields)
    if mapped_invoice is None:
        return _blocked("prd09_intake.confirmed_fields_missing")

    connection.execute(
        update(invoices)
        .where(invoices.c.id == invoice_row["id"])
        .values(**mapped_invoice, updated_at=now)
    )
    reconciliation_submission = create_source_intake_task_submission(
        connection,
        company_id=company_id,
        initiator_id=str(job_row["initiator_id"]),
        source_channel=SourceChannel(str(job_row["source_channel"])),
        job_type=RECONCILIATION_JOB_TYPE,
        business_ref_type=RECONCILIATION_SOURCE_BUSINESS_REF_TYPE,
        business_ref_id=source_file_id,
        active_dedupe_key=build_source_reconciliation_active_dedupe_key(
            source_file_id=source_file_id,
        ),
        accepted_message="PRD09 reconciliation source intake accepted",
    )
    return Prd09IntakeResult(
        accepted=True,
        reason_code=None,
        downstream_job_ids=(reconciliation_submission.job_id,),
    )


def project_confirmed_invoice_fields(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    confirmed_fields: Mapping[str, Any],
    now: datetime,
    fallback_currency: str | None = None,
) -> bool:
    """把已确认 OCR 字段投影到 invoices 主记录，不创建任何 PRD09 job。"""
    invoice_row = (
        connection.execute(
            select(invoices).where(
                invoices.c.company_id == company_id,
                invoices.c.source_file_id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    if invoice_row is None:
        return False
    effective_confirmed_fields = dict(confirmed_fields)
    if fallback_currency is not None and "currency" not in effective_confirmed_fields:
        effective_confirmed_fields["currency"] = fallback_currency
    effective_confirmed_fields = _with_invoice_category_suggestion(
        connection,
        company_id=company_id,
        confirmed_fields=effective_confirmed_fields,
        invoice_row=invoice_row,
    )
    mapped_invoice = _map_confirmed_invoice_fields(effective_confirmed_fields)
    if mapped_invoice is None:
        return False
    # 中文注释：OCR confirmed evidence 可以更新发票主记录的可展示字段；
    # 同步 invoice_status 只是让 OCR 审核态和 invoices 主表生命周期一致；
    # 这不是 PRD09 入流，下游 reconciliation job 只能由 approved bridge 创建。
    mapped_invoice["invoice_status"] = "confirmed"
    connection.execute(
        update(invoices)
        .where(
            invoices.c.company_id == company_id,
            invoices.c.id == invoice_row["id"],
            invoices.c.source_file_id == source_file_id,
        )
        .values(**mapped_invoice, updated_at=now)
    )
    return True


def project_invoice_ocr_candidate_fields(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    normalized_values: Mapping[str, Any] | None,
    now: datetime,
) -> bool:
    """把 OCR 候选解释字段投影到 invoices 空列，不创建 confirmed facts。"""

    if normalized_values is None:
        return False
    invoice_row = (
        connection.execute(
            select(invoices).where(
                invoices.c.company_id == company_id,
                invoices.c.source_file_id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    if invoice_row is None:
        return False

    values: dict[str, Any] = {"updated_at": now}
    candidate_confidence = _candidate_ocr_confidence(normalized_values)
    if _blank_value(invoice_row.get("ocr_confidence")) and candidate_confidence is not None:
        # 中文注释：`ocr_confidence` 本身就是 OCR 解释/筛选字段，不是确认金额或
        # 法定义务字段。即使 checker WARN 需要人工复核，也可以把 normalized
        # confidence 投影到 invoice 空列，方便用户在列表里识别 OCR 质量。
        values["ocr_confidence"] = candidate_confidence

    if _blank_value(invoice_row.get("suggested_category_id")) or _blank_value(
        invoice_row.get("suggested_pcg_code")
    ):
        category_rows, profile_row = _load_invoice_category_suggestion_context(
            connection,
            company_id=company_id,
        )
        industry_type = (
            _optional_string(profile_row["industry_type"]) if profile_row is not None else None
        )
        suggestion = suggest_invoice_category_from_confirmed_fields(
            normalized_values,
            candidate_pcg_categories=category_rows,
            industry_type=industry_type,
        )
        if suggestion is not None:
            # 中文注释：这里写入的是 `suggested_*` 候选列，且只补空值。
            # 不回写 `ocr_invoice_records.confirmed_fields_json`，也不触发 PRD09 job；
            # 因此不会把 WARN/候选 OCR 伪装成已确认分类或正式账务处理。
            if _blank_value(invoice_row.get("suggested_category_id")):
                values["suggested_category_id"] = suggestion.category_id
            if _blank_value(invoice_row.get("suggested_pcg_code")):
                values["suggested_pcg_code"] = suggestion.pcg_code

    if len(values) == 1:
        return False
    connection.execute(
        update(invoices)
        .where(
            invoices.c.company_id == company_id,
            invoices.c.source_file_id == source_file_id,
        )
        .values(**values)
    )
    return True


def create_confirmed_bank_statement_prd09_intake(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    job_id: str,
) -> Prd09IntakeResult:
    # 银行流水进入 PRD09 时只信任已落库 transactions 与 formal_result
    # persisted 状态。raw_rows_json/normalized_rows_json 不能作为下游真相；它们可能
    # 还包含 duplicate pending、skip 或 checker FAIL 的候选内容。
    source_block = _validate_source_file_company(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
    )
    if source_block is not None:
        return _blocked(source_block)
    job_row = _load_same_company_job(
        connection,
        company_id=company_id,
        job_id=job_id,
        source_file_id=source_file_id,
        job_type=_BANK_STATEMENT_JOB_TYPE,
    )
    if job_row is None:
        return _blocked("prd09_intake.cross_company_job")
    if VerificationStatus(str(job_row["verification_status"])) is VerificationStatus.FAIL:
        return _blocked("prd09_intake.verification_failed")

    record_row = (
        connection.execute(
            select(bank_statement_parse_records).where(
                bank_statement_parse_records.c.company_id == company_id,
                bank_statement_parse_records.c.source_file_id == source_file_id,
                bank_statement_parse_records.c.job_id == job_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    formal_result = _formal_result_from_record(record_row)
    if formal_result.get("status") == "duplicate_skipped":
        return _blocked("prd09_intake.bank_statement_duplicate_skipped")
    if formal_result.get("status") != "persisted":
        return _blocked("prd09_intake.bank_statement_unresolved_duplicate")

    transaction_rows = (
        connection.execute(
            select(transactions.c.booked_at).where(
                transactions.c.company_id == company_id,
                transactions.c.source_file_id == source_file_id,
            )
        )
        .mappings()
        .all()
    )
    if not transaction_rows:
        return _blocked("prd09_intake.no_persisted_transactions")
    period_from, period_to = _period_from_transactions(transaction_rows)

    classification_submission = create_source_intake_task_submission(
        connection,
        company_id=company_id,
        initiator_id=str(job_row["initiator_id"]),
        source_channel=SourceChannel(str(job_row["source_channel"])),
        job_type=CLASSIFICATION_JOB_TYPE,
        business_ref_type=CLASSIFICATION_SOURCE_BUSINESS_REF_TYPE,
        business_ref_id=source_file_id,
        active_dedupe_key=build_source_classification_active_dedupe_key(
            source_file_id=source_file_id,
            period_from=period_from,
            period_to=period_to,
        ),
        accepted_message="PRD09 classification source intake accepted",
    )
    reconciliation_submission = create_source_intake_task_submission(
        connection,
        company_id=company_id,
        initiator_id=str(job_row["initiator_id"]),
        source_channel=SourceChannel(str(job_row["source_channel"])),
        job_type=RECONCILIATION_JOB_TYPE,
        business_ref_type=RECONCILIATION_SOURCE_BUSINESS_REF_TYPE,
        business_ref_id=source_file_id,
        active_dedupe_key=build_source_reconciliation_active_dedupe_key(
            source_file_id=source_file_id,
        ),
        accepted_message="PRD09 reconciliation source intake accepted",
    )
    return Prd09IntakeResult(
        accepted=True,
        reason_code=None,
        downstream_job_ids=(
            classification_submission.job_id,
            reconciliation_submission.job_id,
        ),
    )


def create_approved_approval_prd09_intake(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
) -> Prd09IntakeResult:
    """在审批 approved 后创建 approval-scoped PRD09 reconciliation intake。"""
    ticket_row = (
        connection.execute(
            select(approval_tickets).where(
                approval_tickets.c.company_id == company_id,
                approval_tickets.c.id == ticket_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    if ticket_row is None:
        return _blocked("prd09_intake.approval_ticket_not_found")
    ticket_status = str(ticket_row["status"])
    if ticket_status == "closed":
        latest_decision_action = _latest_approval_decision_action(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
        )
        if latest_decision_action != "approval.approve":
            return _blocked("prd09_intake.approval_not_approved")
    elif ticket_status != "approved":
        return _blocked("prd09_intake.approval_not_approved")
    if str(ticket_row["ticket_type"]) not in {"expense", "external_service_purchase"}:
        return _blocked("prd09_intake.approval_type_out_of_scope")

    existing_job = _load_approval_reconciliation_job(
        connection,
        company_id=company_id,
        ticket_id=ticket_id,
    )
    if existing_job is not None:
        return Prd09IntakeResult(
            accepted=True,
            reason_code=None,
            downstream_job_ids=(str(existing_job["id"]),),
        )

    try:
        evidence_precheck = resolve_approval_ocr_evidence(
            connection,
            company_id=company_id,
            source_doc_id=ticket_row["source_doc_id"],
            evidence_source_file_ids=ticket_row["evidence_source_file_ids"],
        )
    except ApprovalEvidenceCrossCompanyError:
        return _blocked("prd09_intake.approval_evidence_cross_company")
    if _string_list(evidence_precheck.get("blocking_codes")):
        return _blocked("prd09_intake.approval_evidence_blocked")
    evidence_item = _first_confirmed_evidence_item(evidence_precheck)
    if evidence_item is None:
        return _blocked("prd09_intake.approval_evidence_missing")

    mapped_invoice = _map_confirmed_invoice_for_approval(
        connection,
        company_id=company_id,
        ticket_row=ticket_row,
        evidence_item=evidence_item,
    )
    if mapped_invoice is None:
        return _blocked("prd09_intake.confirmed_fields_missing")

    reconciliation_submission = create_source_intake_task_submission(
        connection,
        company_id=company_id,
        initiator_id=initiator_id,
        source_channel=source_channel,
        job_type=RECONCILIATION_JOB_TYPE,
        business_ref_type=RECONCILIATION_APPROVAL_BUSINESS_REF_TYPE,
        business_ref_id=ticket_id,
        active_dedupe_key=_build_approval_reconciliation_active_dedupe_key(ticket_id),
        accepted_message="PRD09 approved approval reconciliation intake accepted",
    )
    return Prd09IntakeResult(
        accepted=True,
        reason_code=None,
        downstream_job_ids=(reconciliation_submission.job_id,),
    )


def _latest_approval_decision_action(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
) -> str | None:
    """读取审批单最后一次通过/驳回动作。"""

    # 自动归档后 approval_tickets.status 会变成 closed；PRD09 入流仍要确认
    # 关闭前的最后业务决策是 approval.approve，不能把驳回后归档误判为可入流。
    return connection.execute(
        select(approval_action_logs.c.action)
        .where(
            approval_action_logs.c.company_id == company_id,
            approval_action_logs.c.ticket_id == ticket_id,
            approval_action_logs.c.action.in_(("approval.approve", "approval.reject")),
        )
        .order_by(approval_action_logs.c.acted_at.desc(), approval_action_logs.c.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _validate_source_file_company(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> str | None:
    row = (
        connection.execute(
            select(source_files.c.company_id).where(source_files.c.id == source_file_id)
        )
        .mappings()
        .one_or_none()
    )
    if row is None or row["company_id"] != company_id:
        return "prd09_intake.cross_company_source_file"
    return None


def _load_approval_reconciliation_job(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
) -> RowMapping | None:
    # 中文注释：approved bridge 的幂等不能只依赖 active dedupe key，因为 worker
    # 终态后普通任务会改写 dedupe_key。业务引用按 approval_ticket_id 查询，
    # 可以覆盖审批按钮 replay、worker 终态后 replay 与同事务重入。
    return (
        connection.execute(
            select(jobs)
            .where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == RECONCILIATION_JOB_TYPE,
                jobs.c.business_ref_type == RECONCILIATION_APPROVAL_BUSINESS_REF_TYPE,
                jobs.c.business_ref_id == ticket_id,
            )
            .order_by(jobs.c.created_at.asc(), jobs.c.id.asc())
        )
        .mappings()
        .first()
    )


def _build_approval_reconciliation_active_dedupe_key(ticket_id: str) -> str:
    # worker 现有 promoter 只解析标准 approval-scope key；因此 approved bridge
    # 复用 `a:<len>:<ticket_id>` 格式，业务幂等由 business_ref 查询补齐。
    return f"reconciliation:v1:a:{len(ticket_id)}:{ticket_id}:active"


def _first_confirmed_evidence_item(precheck: Mapping[str, object]) -> dict[str, object] | None:
    for item in _mapping_list(precheck.get("ocr_evidence_items")):
        if item.get("evidence_status") == "confirmed":
            return item
    return None


def _map_confirmed_invoice_for_approval(
    connection: Connection,
    *,
    company_id: str,
    ticket_row: RowMapping,
    evidence_item: Mapping[str, object],
) -> dict[str, Any] | None:
    source_file_id = _optional_string(evidence_item.get("source_file_id"))
    invoice_id = _optional_string(evidence_item.get("invoice_id"))
    if source_file_id is None or invoice_id is None:
        return None
    record_row = (
        connection.execute(
            select(ocr_invoice_records).where(
                ocr_invoice_records.c.company_id == company_id,
                ocr_invoice_records.c.source_file_id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    confirmed_fields = _mapping_value(
        record_row["confirmed_fields_json"] if record_row is not None else None
    )
    if not project_confirmed_invoice_fields(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
        confirmed_fields=confirmed_fields,
        now=datetime.now(UTC),
        fallback_currency=str(ticket_row["currency"]),
    ):
        return None
    return confirmed_fields


def _load_same_company_job(
    connection: Connection,
    *,
    company_id: str,
    job_id: str,
    source_file_id: str,
    job_type: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.id == job_id,
                jobs.c.job_type == job_type,
                jobs.c.business_ref_id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def _with_invoice_category_suggestion(
    connection: Connection,
    *,
    company_id: str,
    confirmed_fields: Mapping[str, Any],
    invoice_row: RowMapping,
) -> dict[str, Any]:
    """在 confirmed_fields 投影到 invoices 前补充本地分类建议。

    中文注释：
    1. 这里返回的是 projection 使用的临时字段，不回写 ocr_invoice_records；
    2. OCR / 人工已确认的 category 或 PCG，以及 invoices 既有建议都优先保留；
    3. 建议来源只使用 confirmed line_items / supplier 文本和当前有效 PCG 字典，
       不把 OCR raw/normalized 或 LLM 兜底引入凭证确认路径。
    """

    effective_fields = dict(confirmed_fields)
    if _invoice_projection_has_category(effective_fields, invoice_row):
        return effective_fields
    category_rows, profile_row = _load_invoice_category_suggestion_context(
        connection,
        company_id=company_id,
    )
    industry_type = (
        _optional_string(profile_row["industry_type"]) if profile_row is not None else None
    )
    suggestion = suggest_invoice_category_from_confirmed_fields(
        effective_fields,
        candidate_pcg_categories=category_rows,
        industry_type=industry_type,
    )
    if suggestion is None:
        return effective_fields
    effective_fields["suggested_category_id"] = suggestion.category_id
    effective_fields["suggested_pcg_code"] = suggestion.pcg_code
    return effective_fields


def _invoice_projection_has_category(
    confirmed_fields: Mapping[str, Any],
    invoice_row: RowMapping,
) -> bool:
    confirmed_category_keys = (
        "suggested_category_id",
        "category_id",
        "suggested_pcg_code",
        "pcg_account",
    )
    if any(_optional_string(confirmed_fields.get(key)) for key in confirmed_category_keys):
        return True
    return _optional_string(invoice_row.get("suggested_category_id")) is not None or (
        _optional_string(invoice_row.get("suggested_pcg_code")) is not None
    )


def _load_invoice_category_suggestion_context(
    connection: Connection,
    *,
    company_id: str,
) -> tuple[list[RowMapping], RowMapping | None]:
    # 中文注释：建议只允许落到当前仍 active 的 PCG；企业行业画像只作为范围过滤上下文，
    # 缺失时按 generic 处理，不阻断 OCR 字段投影本身。
    category_rows = list(
        connection.execute(
            select(pcg_categories)
            .where(pcg_categories.c.is_active.is_(True))
            .order_by(pcg_categories.c.pcg_code.asc())
        )
        .mappings()
        .all()
    )
    profile_row = (
        connection.execute(
            select(company_accounting_profiles).where(
                company_accounting_profiles.c.company_id == company_id
            )
        )
        .mappings()
        .one_or_none()
    )
    return category_rows, profile_row


def _map_confirmed_invoice_fields(
    confirmed_fields: Mapping[str, Any],
) -> dict[str, Any] | None:
    # PRD09 对账只把已确认字段作为可信输入。PRD08 已将 supplier_name 调整为可空，
    # 因此 intake 只硬性要求日期、金额、币种；供应商名存在时再写入。
    # 任一硬核心缺失都阻断 intake，不能退回 raw/normalized values 或 invoices 表默认值。
    supplier_name = _optional_string(confirmed_fields.get("supplier_name"))
    invoice_date = _parse_invoice_date(confirmed_fields.get("invoice_date"))
    amount_minor = _parse_amount_minor(confirmed_fields)
    currency = _parse_currency(confirmed_fields.get("currency"))
    if invoice_date is None or amount_minor is None or currency is None:
        return None

    values: dict[str, Any] = {
        "invoice_date": invoice_date,
        "invoice_amount_minor": amount_minor,
        "currency": currency,
    }
    if supplier_name is not None:
        values["supplier_name"] = supplier_name
    optional_string_fields = (
        ("invoice_number", "invoice_number"),
        ("suggested_category_id", "suggested_category_id"),
        ("category_id", "suggested_category_id"),
        ("suggested_pcg_code", "suggested_pcg_code"),
        ("pcg_account", "suggested_pcg_code"),
    )
    for source_key, target_key in optional_string_fields:
        if target_key in values:
            continue
        value = _optional_string(confirmed_fields.get(source_key))
        if value is not None:
            values[target_key] = value
    line_items = confirmed_fields.get("line_items_json", confirmed_fields.get("line_items"))
    if isinstance(line_items, Sequence) and not isinstance(line_items, str):
        values["line_items_json"] = [
            dict(item) if isinstance(item, Mapping) else item for item in line_items
        ]
    confidence = confirmed_fields.get("ocr_confidence")
    if isinstance(confidence, int | float):
        values["ocr_confidence"] = float(confidence)
    return values


def _parse_invoice_date(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError:
            try:
                parsed_date = date.fromisoformat(value.strip())
            except ValueError:
                return None
            return datetime.combine(parsed_date, time.min, tzinfo=UTC)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _parse_amount_minor(confirmed_fields: Mapping[str, Any]) -> int | None:
    for key in ("invoice_amount_minor", "amount_minor"):
        value = confirmed_fields.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value != 0:
            return value
    for key in ("amount_ttc", "total_amount", "invoice_amount", "amount"):
        value = confirmed_fields.get(key)
        if value is None or isinstance(value, bool):
            continue
        try:
            decimal_value = Decimal(str(value))
        except (InvalidOperation, ValueError):
            continue
        amount_minor = int((decimal_value * Decimal("100")).quantize(Decimal("1"), ROUND_HALF_UP))
        # 中文注释：这里的金额已经来自 confirmed_fields；正数发票和负数贷项都是真实
        # 凭证金额。只拦截 0 或缺失，避免把贷项发票挡在 OCR -> invoice 投影之外。
        if amount_minor != 0:
            return amount_minor
    return None


def _candidate_ocr_confidence(values: Mapping[str, Any]) -> float | None:
    confidence = values.get("ocr_confidence")
    if isinstance(confidence, int | float) and not isinstance(confidence, bool):
        if 0 <= float(confidence) <= 1:
            return float(confidence)
    return None


def _blank_value(value: Any) -> bool:
    return value in (None, "", [], {})


def _parse_currency(value: Any) -> str | None:
    # 币种是 PRD09 金额比较和后续分类/对账解释的基础字段。只接受 ISO
    # 4217 形态的三位字母，避免把空值、展示文案或 raw/normalized 默认值误写成
    # 已确认业务真相；非法币种和非正金额一样阻断 intake。
    currency = _required_string(value)
    if currency is None:
        return None
    normalized = currency.upper()
    if len(normalized) != 3 or not normalized.isalpha():
        return None
    return normalized


def _period_from_transactions(rows: Sequence[RowMapping]) -> tuple[str, str]:
    # 分类 source key 必须可逆携带 period，但 period 只能从已持久化
    # transactions 推导。这里取本次 source_file 的最小/最大 booked_at，不读取
    # normalized_rows_json，避免 duplicate pending 候选行进入分类范围。
    booked_dates = sorted(_booked_date(row["booked_at"]) for row in rows)
    return booked_dates[0].isoformat(), booked_dates[-1].isoformat()


def _booked_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.fromisoformat(str(value)).date()


def _formal_result_from_record(
    record_row: RowMapping | None,
) -> dict[str, object]:
    if record_row is None:
        return {"status": "pending"}
    checker_payload = _mapping_value(record_row["checker_json"])
    formal_result = checker_payload.get("formal_result")
    if isinstance(formal_result, Mapping):
        return {str(key): value for key, value in formal_result.items()}
    return {"status": "pending"}


def _mapping_value(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def _mapping_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [
        {str(key): item_value for key, item_value in item.items()}
        for item in value
        if isinstance(item, Mapping)
    ]


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.strip()
        return [normalized] if normalized else []
    if isinstance(value, Sequence):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _required_string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _optional_string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _blocked(reason_code: str) -> Prd09IntakeResult:
    return Prd09IntakeResult(
        accepted=False,
        reason_code=reason_code,
        downstream_job_ids=(),
    )
