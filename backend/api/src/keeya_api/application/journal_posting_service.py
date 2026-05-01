"""正式分录过账服务。

这一层负责把 prepared accounting events 物化成 `journal_entries / journal_lines`
并刷新 `ledger_account_balances`：
1. 读取 posting rule template，生成借贷分录矩阵；
2. 以 `source_event_id` 为锚点保证过账幂等；
3. 在 period gate 通过后创建 posting batch，并把受影响科目余额重新累计。

PRD16 中“正式总账真相源”落账的关键边界就在这里，因此任何重试都只能复用或重写
同一 source_event 对应的凭证，不能额外生成新的正式凭证编号。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application import ledger_control
from keeya_api.infra import posting_store
from keeya_api.utils.posting import (
    build_entry_no,
    build_stable_object_id,
    period_key_for_date,
)
from keeya_contracts.shared import JournalEntryResponseContract, JournalLineResponseContract
from keeya_domain import (
    AccountingEventStatus,
    AccountingEventType,
    ApprovalPostingStatus,
    JournalEntryStatus,
    JournalEntryType,
)


@dataclass(frozen=True)
class PostedJournalResult:
    """一次 run 事务对外返回的最小过账结果。"""

    event_rows: list[RowMapping]
    entry_rows: list[RowMapping]
    posting_status: ApprovalPostingStatus


@dataclass(frozen=True)
class PostedEntryMaterialization:
    """单个会计事件物化后的凭证结果。"""

    event_row: RowMapping
    entry_row: RowMapping
    line_rows: list[RowMapping]
    impacted_pcg_codes: set[str]
    entry_date: datetime


def post_prepared_events(
    *,
    connection: Connection,
    company_id: str,
    prepared_event_rows: list[RowMapping],
) -> PostedJournalResult:
    """把 prepared events 正式写成 journal entries。

    该函数假设 prepare 阶段已经完成业务前置判断；它在写路径上只关心模板存在性、
    分录平衡性、期间是否可写，以及余额是否需要从最早受影响月份向后重算。
    """

    if not prepared_event_rows:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="no prepared accounting events available for posting",
        )

    posted_event_rows: list[RowMapping] = []
    entry_rows: list[RowMapping] = []
    affected_pcg_codes: set[str] = set()
    earliest_entry_date: datetime | None = None
    posting_batch_id = _resolve_posting_batch_id(
        connection=connection,
        company_id=company_id,
        prepared_event_rows=prepared_event_rows,
    )
    for event_row in prepared_event_rows:
        materialization = _post_single_event(
            connection=connection,
            company_id=company_id,
            event_row=event_row,
            posting_batch_id=posting_batch_id,
        )
        posted_event_rows.append(materialization.event_row)
        entry_rows.append(materialization.entry_row)
        affected_pcg_codes.update(materialization.impacted_pcg_codes)
        if earliest_entry_date is None or materialization.entry_date < earliest_entry_date:
            earliest_entry_date = materialization.entry_date

    if earliest_entry_date is not None and affected_pcg_codes:
        _refresh_balances_from_date(
            connection=connection,
            company_id=company_id,
            from_entry_date=earliest_entry_date,
            pcg_codes=sorted(affected_pcg_codes),
        )

    posting_status = (
        ApprovalPostingStatus.POSTED
        if all(
            str(row["status"]) == AccountingEventStatus.POSTED.value
            for row in posted_event_rows
        )
        else ApprovalPostingStatus.PARTIALLY_POSTED
    )
    return PostedJournalResult(
        event_rows=posted_event_rows,
        entry_rows=entry_rows,
        posting_status=posting_status,
    )


def get_journal_entry_response(
    *,
    connection: Connection,
    company_id: str,
    entry_id: str,
) -> JournalEntryResponseContract:
    """把凭证头与分录行聚合成查询响应。"""

    entry_row, line_rows = posting_store.list_journal_entry_rows(
        connection,
        company_id=company_id,
        entry_id=entry_id,
    )
    if entry_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="journal entry not found")
    return JournalEntryResponseContract(
        entry_id=str(entry_row["id"]),
        company_id=str(entry_row["company_id"]),
        source_event_id=str(entry_row["source_event_id"]),
        entry_no=str(entry_row["entry_no"]),
        entry_date=_require_datetime(entry_row["entry_date"]).isoformat(),
        entry_type=JournalEntryType(str(entry_row["entry_type"])),
        status=JournalEntryStatus(str(entry_row["status"])),
        description=_nullable_str(entry_row.get("description")),
        reversal_of_entry_id=_nullable_str(entry_row.get("reversal_of_entry_id")),
        total_debit_minor=int(entry_row["total_debit_minor"]),
        total_credit_minor=int(entry_row["total_credit_minor"]),
        is_balanced=bool(entry_row["is_balanced"]),
        posted_at=_nullable_datetime_iso(entry_row.get("posted_at")),
        lines=[
            JournalLineResponseContract(
                line_id=str(line["id"]),
                line_no=int(line["line_no"]),
                pcg_code=str(line["pcg_code"]),
                debit_amount_minor=int(line["debit_amount_minor"]),
                credit_amount_minor=int(line["credit_amount_minor"]),
                description=_nullable_str(line.get("description")),
                ticket_id=_nullable_str(line.get("ticket_id")),
                invoice_id=_nullable_str(line.get("invoice_id")),
                bank_transaction_id=_nullable_str(line.get("bank_transaction_id")),
                allocation_group_id=_nullable_str(line.get("allocation_group_id")),
            )
            for line in line_rows
        ],
    )


def _post_single_event(
    *,
    connection: Connection,
    company_id: str,
    event_row: RowMapping,
    posting_batch_id: str | None,
) -> PostedEntryMaterialization:
    """物化单个会计事件。

    `source_event_id` 是正式凭证的唯一锚点：
    - 已 posted 时直接复用既有 entry；
    - 未 posted 时按模板重建分录；
    - 已存在但仍可重写时，先清理旧 lines 再重写，保持同一 `entry_id` 不变。
    """

    existing_entry = posting_store.get_journal_entry_by_source_event(
        connection,
        company_id=company_id,
        # 中文注释：
        # `source_event_id` 语义上始终指向 accounting event 的正式主键。
        # 当主键列从 `id` 改为 `event_id` 后，这里必须同步读取新键，
        # 否则 run 会把已存在事件误判成“未过账”并错误重建凭证。
        source_event_id=str(event_row["event_id"]),
    )
    if (
        existing_entry is not None
        and str(event_row["status"]) == AccountingEventStatus.POSTED.value
    ):
        # run 是幂等入口：事件已经 posted 时直接复用既有凭证，
        # 绝不重复生成新的 entry_no / journal_lines。
        line_rows = posting_store.list_journal_lines(connection, entry_id=str(existing_entry["id"]))
        return PostedEntryMaterialization(
            event_row=event_row,
            entry_row=existing_entry,
            line_rows=line_rows,
            impacted_pcg_codes={str(line["pcg_code"]) for line in line_rows},
            entry_date=_require_datetime(existing_entry["entry_date"]),
        )

    payload = _require_mapping(event_row["payload_json"])
    template_code = _required_str(payload.get("template_code"), detail="template_code missing")
    template_row = posting_store.get_posting_rule_template(
        connection,
        company_id=company_id,
        template_code=template_code,
    )
    if template_row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"posting template not found: {template_code}",
        )

    line_specs = _build_line_specs(
        event_row=event_row,
        payload=payload,
        template_row=template_row,
    )
    total_debit_minor = sum(
        _coerce_minor_amount(line.get("debit_amount_minor"))
        for line in line_specs
    )
    total_credit_minor = sum(
        _coerce_minor_amount(line.get("credit_amount_minor"))
        for line in line_specs
    )
    if total_debit_minor <= 0 or total_credit_minor <= 0 or total_debit_minor != total_credit_minor:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="journal entry is not balanced",
        )

    entry_date = _require_datetime(event_row["accounting_date"])
    entry_id = build_stable_object_id("jentry_", str(event_row["event_id"]))
    entry_values = {
        "id": entry_id,
        "company_id": company_id,
        "source_event_id": str(event_row["event_id"]),
        "posting_batch_id": posting_batch_id,
        "entry_no": build_entry_no(
            event_id=str(event_row["event_id"]),
            entry_date=entry_date,
        ),
        "entry_date": entry_date,
        "entry_type": _resolve_entry_type(template_row["entry_mode"]).value,
        "status": JournalEntryStatus.POSTED.value,
        "currency": str(event_row["currency"]),
        "description": _build_entry_description(payload, event_row),
        "reversal_of_entry_id": None,
        "total_debit_minor": total_debit_minor,
        "total_credit_minor": total_credit_minor,
        "is_balanced": True,
        "posted_at": datetime.now(UTC),
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }
    if existing_entry is None:
        entry_row = posting_store.insert_journal_entry(connection, values=entry_values)
        previous_line_rows: list[RowMapping] = []
    else:
        previous_line_rows = posting_store.list_journal_lines(
            connection,
            entry_id=str(existing_entry["id"]),
        )
        posting_store.purge_journal_lines_for_entry(connection, entry_id=str(existing_entry["id"]))
        entry_row = posting_store.update_journal_entry(
            connection,
            entry_id=str(existing_entry["id"]),
            values={key: value for key, value in entry_values.items() if key != "id"},
        )

    line_rows = posting_store.insert_journal_lines(connection, values=line_specs)
    updated_event_row = posting_store.update_accounting_event(
        connection,
        event_id=str(event_row["event_id"]),
        values={
            "status": AccountingEventStatus.POSTED.value,
            "updated_at": datetime.now(UTC),
        },
    )
    impacted_pcg_codes = {str(line["pcg_code"]) for line in line_rows}
    impacted_pcg_codes.update(str(line["pcg_code"]) for line in previous_line_rows)
    return PostedEntryMaterialization(
        event_row=updated_event_row,
        entry_row=entry_row,
        line_rows=line_rows,
        impacted_pcg_codes=impacted_pcg_codes,
        entry_date=entry_date,
    )


def _build_line_specs(
    *,
    event_row: RowMapping,
    payload: Mapping[str, object],
    template_row: RowMapping,
) -> list[dict[str, object]]:
    """根据模板矩阵展开 `journal_lines` 写入载荷。

    模板决定行号、借贷方向与 PCG 选择器；事件 payload 只负责补齐冻结好的业务上下文。
    这样可以把“模板规则”与“本次业务事实”分离，避免在写路径里拼接一次性条件。
    """

    line_matrix = template_row["line_matrix_json"]
    if not isinstance(line_matrix, list):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="invalid line matrix",
        )
    amount_minor = int(event_row["amount_minor"])
    lines: list[dict[str, object]] = []
    entry_id = build_stable_object_id("jentry_", str(event_row["event_id"]))
    for raw_line in line_matrix:
        if not isinstance(raw_line, Mapping):
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="invalid line definition",
            )
        line_no = int(raw_line["line_no"])
        side = str(raw_line["side"])
        pcg_selector = str(raw_line["pcg_selector"])
        pcg_code = _resolve_pcg_code(payload, pcg_selector=pcg_selector)
        debit_amount_minor = amount_minor if side == "debit" else 0
        credit_amount_minor = amount_minor if side == "credit" else 0
        if debit_amount_minor and credit_amount_minor:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="journal line cannot contain both debit and credit",
            )
        lines.append(
            {
                "id": build_stable_object_id("jline_", entry_id, line_no),
                "entry_id": entry_id,
                "line_no": line_no,
                "pcg_code": pcg_code,
                "debit_amount_minor": debit_amount_minor,
                "credit_amount_minor": credit_amount_minor,
                "description": _build_line_description(payload, event_row, pcg_code=pcg_code),
                "counterparty_type": _resolve_counterparty_type(event_row["event_type"]),
                "counterparty_id": (
                    _nullable_str(payload.get("ticket_id"))
                    or _nullable_str(payload.get("transaction_id"))
                ),
                "ticket_id": _nullable_str(payload.get("ticket_id")),
                "invoice_id": _nullable_str(payload.get("invoice_id")),
                "bank_transaction_id": _resolve_bank_transaction_id(payload),
                "allocation_group_id": _nullable_str(payload.get("allocation_group_id")),
                "created_at": datetime.now(UTC),
            }
        )
    return lines


def _resolve_posting_batch_id(
    *,
    connection: Connection,
    company_id: str,
    prepared_event_rows: list[RowMapping],
) -> str | None:
    """为本轮真正会写账的事件创建 posting batch。

    已经 posted 且本轮只复用旧凭证的事件不会生成新 batch，避免把幂等读取误记成
    一次新的正式过账动作。
    """

    if not prepared_event_rows:
        return None

    pending_event_rows = [
        row
        for row in prepared_event_rows
        if str(row["status"]) != AccountingEventStatus.POSTED.value
    ]
    if not pending_event_rows:
        # run 的幂等 no-op 不再额外生成 batch，避免把“重复读取既有分录”误记成一次新的
        # posting 执行；旧历史 entry 允许继续保持 `posting_batch_id = NULL`。
        return None

    period_rows: dict[str, RowMapping] = {}
    template_codes: set[str] = set()
    actor_id: str | None = None
    # batch 锚点只记录“本轮真的会写/重写 journal”的事件。
    # 已经 POSTED 且本轮仅复用旧凭证的 event 不能混进 source_event_ids_json，
    # 否则 batch 元数据会声称锚定了本轮没有新落账的事件，破坏最小审计语义。
    for event_row in pending_event_rows:
        accounting_date = _require_datetime(event_row["accounting_date"])
        period_row = ledger_control.assert_period_open_for_posting(
            connection,
            company_id=company_id,
            accounting_date=accounting_date,
        )
        period_rows[str(period_row["id"])] = period_row
        payload = _require_mapping(event_row["payload_json"])
        template_code = _nullable_str(payload.get("template_code"))
        if template_code is not None:
            template_codes.add(template_code)
        if actor_id is None:
            actor_id = _nullable_str(payload.get("audit_actor_id"))

    if len(period_rows) != 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="mixed_period_posting_not_supported",
        )

    period_row = next(iter(period_rows.values()))
    batch_row = ledger_control.create_posting_batch(
        connection,
        company_id=company_id,
        period_id=str(period_row["id"]),
        trigger_mode="manual",
        source_event_ids=[str(row["event_id"]) for row in pending_event_rows],
        template_codes=sorted(template_codes),
        actor_id=actor_id,
    )
    return str(batch_row["id"])


def _refresh_balances_from_date(
    *,
    connection: Connection,
    company_id: str,
    from_entry_date: datetime,
    pcg_codes: list[str],
) -> None:
    """从最早受影响期间起重算余额表。

    余额表是正式总账的聚合结果，不允许只更新当前月而忽略后续月份 opening/closing
    的连锁影响，因此这里按期间顺序做累计重算。
    """

    # 当前基线改为“从最早受影响期间向后累计重算”，
    # 这样后续月份的 opening / closing 余额会自动承接前期净额。
    from_period_key = period_key_for_date(from_entry_date)
    ledger_rows = posting_store.list_posted_lines_for_codes(
        connection,
        company_id=company_id,
        pcg_codes=pcg_codes,
    )
    period_totals: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {"debit": 0, "credit": 0}
    )
    historical_net_by_code: dict[str, int] = {pcg_code: 0 for pcg_code in pcg_codes}
    target_period_keys: set[str] = set()

    for row in ledger_rows:
        entry_date = _require_datetime(row["entry_date"])
        period_key = period_key_for_date(entry_date)
        pcg_code = str(row["pcg_code"])
        debit_minor = int(row["debit_amount_minor"])
        credit_minor = int(row["credit_amount_minor"])
        if period_key < from_period_key:
            historical_net_by_code[pcg_code] += debit_minor - credit_minor
            continue
        target_period_keys.add(period_key)
        bucket = period_totals[(period_key, pcg_code)]
        bucket["debit"] += debit_minor
        bucket["credit"] += credit_minor

    running_net_by_code = dict(historical_net_by_code)
    for period_key in sorted(target_period_keys):
        fiscal_year = int(period_key[:4])
        for pcg_code in pcg_codes:
            opening_net = running_net_by_code.get(pcg_code, 0)
            opening_debit_minor = opening_net if opening_net > 0 else 0
            opening_credit_minor = -opening_net if opening_net < 0 else 0
            period_bucket = period_totals.get((period_key, pcg_code), {"debit": 0, "credit": 0})
            period_debit_minor = period_bucket["debit"]
            period_credit_minor = period_bucket["credit"]
            closing_net = opening_net + period_debit_minor - period_credit_minor
            closing_debit_minor = closing_net if closing_net > 0 else 0
            closing_credit_minor = -closing_net if closing_net < 0 else 0
            posting_store.upsert_ledger_balance(
                connection,
                balance_id=build_stable_object_id(
                    "lbal_",
                    company_id,
                    fiscal_year,
                    period_key,
                    pcg_code,
                ),
                values={
                    "company_id": company_id,
                    "fiscal_year": fiscal_year,
                    "period_key": period_key,
                    "pcg_code": pcg_code,
                    "opening_debit_minor": opening_debit_minor,
                    "opening_credit_minor": opening_credit_minor,
                    "period_debit_minor": period_debit_minor,
                    "period_credit_minor": period_credit_minor,
                    "closing_debit_minor": closing_debit_minor,
                    "closing_credit_minor": closing_credit_minor,
                    "updated_at": datetime.now(UTC),
                },
            )
            running_net_by_code[pcg_code] = closing_net


def _resolve_entry_type(entry_mode: object) -> JournalEntryType:
    if str(entry_mode) == "settlement":
        return JournalEntryType.SETTLEMENT
    return JournalEntryType.RECOGNITION


def _resolve_pcg_code(payload: Mapping[str, object], *, pcg_selector: str) -> str:
    if pcg_selector == "classification_pcg":
        return _required_str(payload.get("pcg_code"), detail="classification pcg code missing")
    return pcg_selector


def _resolve_counterparty_type(event_type: object) -> str | None:
    normalized = str(event_type)
    if normalized in {
        AccountingEventType.EXPENSE_RECOGNITION.value,
        AccountingEventType.SUPPLIER_SETTLEMENT.value,
    }:
        return "supplier"
    if normalized in {
        AccountingEventType.EMPLOYEE_REIMBURSEMENT_RECOGNITION.value,
        AccountingEventType.EMPLOYEE_REIMBURSEMENT_SETTLEMENT.value,
    }:
        return "employee"
    if normalized in {
        AccountingEventType.REVENUE_RECOGNITION.value,
        AccountingEventType.CUSTOMER_COLLECTION.value,
    }:
        return "customer"
    return None


def _build_entry_description(payload: Mapping[str, object], event_row: RowMapping) -> str:
    counterparty_name = _nullable_str(payload.get("counterparty_name"))
    if counterparty_name is not None:
        return f"{event_row['event_type']}:{counterparty_name}"
    return str(event_row["event_type"])


def _build_line_description(
    payload: Mapping[str, object],
    event_row: RowMapping,
    *,
    pcg_code: str,
) -> str:
    counterparty_name = _nullable_str(payload.get("counterparty_name"))
    if counterparty_name is not None:
        return f"{pcg_code}:{counterparty_name}"
    return f"{pcg_code}:{event_row['event_type']}"


def _resolve_bank_transaction_id(payload: Mapping[str, object]) -> str | None:
    transaction_id = _nullable_str(payload.get("transaction_id"))
    if transaction_id is not None:
        return transaction_id
    bank_transaction_ids = payload.get("bank_transaction_ids")
    if isinstance(bank_transaction_ids, list) and bank_transaction_ids:
        return str(bank_transaction_ids[0])
    return None


def _require_mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="invalid event payload",
        )
    return value


def _require_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="invalid datetime value",
    )


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _required_str(value: object, *, detail: str) -> str:
    normalized = _nullable_str(value)
    if normalized is None or normalized == "":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    return normalized


def _nullable_datetime_iso(value: object) -> str | None:
    if value is None:
        return None
    return _require_datetime(value).isoformat()


def _coerce_minor_amount(value: object) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value)
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="invalid amount payload",
    )
