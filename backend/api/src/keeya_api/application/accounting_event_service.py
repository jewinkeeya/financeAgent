"""会计事件准备服务。

这一层负责把审批单、交易分类、清账分摊这些业务真相，整理成可过账的
`accounting_events` 草稿：
1. 校验 posting 入口是否满足公司、角色与币种边界；
2. 按 PRD16 规则把 approval/transaction 解释成 recognition 与 settlement 事件；
3. 生成幂等键、冻结 payload 快照，并维护 `approval_posting_links` 桥接追溯。

它本身不是正式总账写入层。真正写入 `journal_entries / journal_lines` 的动作
发生在 `journal_posting_service`；这里的职责是把“可以写什么”准备成稳定输入。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.approval_recognition_posting import (
    build_voucher_recognition_idempotency_key,
    resolve_recognition_only_status,
    upsert_approval_recognition_event,
    upsert_recognition_only_posting_link,
)
from keeya_api.application.approval_recognition_service import (
    build_approval_evidence_version,
    build_approval_recognition_lines,
    resolve_approval_accounting_date,
    resolve_approval_source_version,
    resolve_recognition_amount_minor,
)
from keeya_api.application.classification import evaluate_accounting_event_readiness
from keeya_api.application.posting_status_projection import (
    resolve_link_status,
    sum_allocated_amounts,
)
from keeya_api.constants.classification import DIRECT_EXPENSE_CODE_PREFIXES
from keeya_api.constants.posting import (
    EVENT_SCENARIO_BY_EVENT_TYPE,
    EVENT_TEMPLATE_CODE_BY_EVENT_TYPE,
    INBOUND_APPROVAL_RECOGNITION_EVENT_BY_TICKET_TYPE,
    INBOUND_APPROVAL_SETTLEMENT_EVENT_BY_TICKET_TYPE,
    OUTBOUND_APPROVAL_RECOGNITION_EVENT_BY_TICKET_TYPE,
    OUTBOUND_APPROVAL_SETTLEMENT_EVENT_BY_TICKET_TYPE,
)
from keeya_api.infra import (
    approval_voucher_allocation_store,
    posting_allocation_store,
    posting_store,
)
from keeya_api.utils.posting import (
    build_direct_bank_expense_idempotency_key,
    build_settlement_idempotency_key,
    build_stable_object_id,
    empty_posting_refs,
    extract_payment_execution_ref,
    extract_payment_export_batch_no,
    merge_posting_refs,
    resolve_posting_target,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    PostingPrepareRequestContract,
    PostingPrepareResponseContract,
    PreparedAccountingEventContract,
)
from keeya_domain import (
    AccountingEventReadinessStatus,
    AccountingEventStatus,
    AccountingEventType,
    AppRole,
    ApprovalPostingStatus,
)


@dataclass(frozen=True)
class PreparedPostingContext:
    """prepare 阶段的聚合结果。

    这里同时返回当前 posting 状态、桥接记录 ID、已准备好的会计事件行，
    以及未满足前置条件时的 reason code，供 `/posting/prepare` 与 `/posting/run`
    共享同一套判定结果。
    """

    company_id: str
    posting_status: ApprovalPostingStatus | None
    posting_link_id: str | None
    prepared_event_rows: list[RowMapping]
    skipped_reason_codes: list[str]


@dataclass(frozen=True)
class _PreparedAllocationGroup:
    """单个 allocation group 准备出的事件与桥接结果。"""

    event_rows: list[RowMapping]
    link_rows: list[RowMapping]
    skipped_reason_codes: list[str]


def prepare_posting(
    *,
    connection: Connection,
    auth_context: AuthContext,
    request: PostingPrepareRequestContract,
) -> PreparedPostingContext:
    """为 posting 写路径准备会计事件草稿。

    prepare 与 run 复用同一套准备逻辑，是为了确保幂等键、模板选择、
    bridge 追溯和 skipped reason 在两个入口上完全一致。
    """

    # Wave D 只接受公司内正式会计主体，并且当前实现冻结为 EUR 单币种。
    # 这样可以避免在没有汇率/多账簿设计前，把不完整真相写进正式总账链路。
    _assert_company_scope(auth_context=auth_context, company_id=request.company_id)
    _assert_posting_write_actor(auth_context=auth_context)
    profile_row = posting_store.get_company_profile(connection, request.company_id)
    if profile_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="company profile not found",
        )
    _assert_eur_only(profile_row["functional_currency"], reason="functional currency must be EUR")

    target_kind, target_id = _resolve_target_or_raise(request)
    if target_kind == "approval":
        return _prepare_from_approval(
            connection=connection,
            auth_context=auth_context,
            request=request,
            ticket_id=target_id,
        )
    return _prepare_from_transaction(
        connection=connection,
        auth_context=auth_context,
        request=request,
        transaction_id=target_id,
    )


def to_prepare_response(prepared: PreparedPostingContext) -> PostingPrepareResponseContract:
    """把内部准备结果映射成对外共享契约。"""

    return PostingPrepareResponseContract(
        company_id=prepared.company_id,
        posting_status=prepared.posting_status,
        posting_link_id=prepared.posting_link_id,
        prepared_events=[
            PreparedAccountingEventContract(
                # 中文注释：
                # `accounting_events` 的正式主键列已经统一为 `event_id`。
                # 这里直接从新列名取值，确保 prepare 响应、debug pipeline 和 run
                # 共享同一套事件标识，不再依赖历史 `id` 别名。
                event_id=str(row["event_id"]),
                event_type=AccountingEventType(str(row["event_type"])),
                scenario_code=str(row["scenario_code"]),
                status=AccountingEventStatus(str(row["status"])),
                source_id=str(row["source_id"]),
                idempotency_key=str(row["idempotency_key"]),
            )
            for row in prepared.prepared_event_rows
        ],
        skipped_reason_codes=prepared.skipped_reason_codes,
    )


def _prepare_from_approval(
    *,
    connection: Connection,
    auth_context: AuthContext,
    request: PostingPrepareRequestContract,
    ticket_id: str,
) -> PreparedPostingContext:
    approval_row = posting_store.get_approval_ticket(
        connection,
        company_id=request.company_id,
        ticket_id=ticket_id,
    )
    if approval_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="approval ticket not found",
        )
    _assert_eur_only(approval_row["currency"], reason="approval ticket currency must be EUR")
    approval_allocations = posting_allocation_store.list_confirmed_allocations_for_approval(
        connection,
        company_id=request.company_id,
        approval_ticket_id=ticket_id,
    )
    if approval_allocations:
        return _prepare_allocation_backed_events(
            connection=connection,
            auth_context=auth_context,
            request=request,
            seed_allocations=approval_allocations,
            preferred_approval_id=ticket_id,
        )

    transaction_id = approval_row["matched_transaction_id"]
    if transaction_id is None:
        return _prepare_approval_recognition_only_events(
            connection=connection,
            auth_context=auth_context,
            request=request,
            approval_row=approval_row,
        )
    transaction_allocations = posting_store.list_confirmed_allocations_for_transaction(
        connection,
        company_id=request.company_id,
        transaction_id=str(transaction_id),
    )
    if transaction_allocations:
        return _prepare_allocation_backed_events(
            connection=connection,
            auth_context=auth_context,
            request=request,
            seed_allocations=transaction_allocations,
            preferred_transaction_id=str(transaction_id),
            preferred_approval_id=ticket_id,
        )
    return PreparedPostingContext(
        company_id=request.company_id,
        posting_status=ApprovalPostingStatus.NOT_STARTED,
        posting_link_id=None,
        prepared_event_rows=[],
        skipped_reason_codes=["confirmed_allocation_required"],
    )


def _prepare_approval_recognition_only_events(
    *,
    connection: Connection,
    auth_context: AuthContext,
    request: PostingPrepareRequestContract,
    approval_row: RowMapping,
) -> PreparedPostingContext:
    """为尚未清账的 approved 审批单准备 recognition 事件。"""

    ticket_type = str(approval_row["ticket_type"])
    recognition_event_type = _resolve_approval_recognition_event_type(ticket_type)
    if recognition_event_type is None:
        return PreparedPostingContext(
            company_id=request.company_id,
            posting_status=ApprovalPostingStatus.NOT_STARTED,
            posting_link_id=None,
            prepared_event_rows=[],
            skipped_reason_codes=["confirmed_allocation_required"],
        )
    if str(approval_row.get("status")) != "approved":
        return PreparedPostingContext(
            company_id=request.company_id,
            posting_status=ApprovalPostingStatus.NOT_STARTED,
            posting_link_id=None,
            prepared_event_rows=[],
            skipped_reason_codes=["approval_not_approved"],
        )

    invoice_rows = approval_voucher_allocation_store.list_confirmed_voucher_invoices_for_approval(
        connection,
        company_id=request.company_id,
        approval_row=approval_row,
    )
    recognition_lines = build_approval_recognition_lines(
        approval_row=approval_row,
        invoice_rows=invoice_rows,
    )
    if not recognition_lines or any(line.pcg_code is None for line in recognition_lines):
        # AI 编辑注释：
        # 审批 recognition 的 PCG 必须来自 confirmed voucher 或人工确认科目。
        # 没有银行流水时不能回退到聊天文本、草稿字段或流水分类，否则会把
        # 未确认建议写入总账。
        return PreparedPostingContext(
            company_id=request.company_id,
            posting_status=ApprovalPostingStatus.NOT_STARTED,
            posting_link_id=None,
            prepared_event_rows=[],
            skipped_reason_codes=["voucher_pcg_required"],
        )

    approval_version = resolve_approval_source_version(approval_row)
    evidence_version = build_approval_evidence_version(
        approval_row=approval_row,
        lines=recognition_lines,
    )
    accounting_date = resolve_approval_accounting_date(approval_row)
    event_rows = [
        upsert_approval_recognition_event(
            connection=connection,
            auth_context=auth_context,
            company_id=request.company_id,
            approval_row=approval_row,
            recognition_event_type=recognition_event_type,
            line=line,
            approval_version=approval_version,
            evidence_version=evidence_version,
            accounting_date=accounting_date,
            force_rebuild=request.force_rebuild,
        )
        for line in recognition_lines
    ]
    link_row = upsert_recognition_only_posting_link(
        connection=connection,
        approval_row=approval_row,
        event_rows=event_rows,
    )
    return PreparedPostingContext(
        company_id=request.company_id,
        posting_status=resolve_recognition_only_status(event_rows),
        posting_link_id=str(link_row["id"]),
        prepared_event_rows=event_rows,
        skipped_reason_codes=[],
    )


def _prepare_from_transaction(
    *,
    connection: Connection,
    auth_context: AuthContext,
    request: PostingPrepareRequestContract,
    transaction_id: str,
) -> PreparedPostingContext:
    transaction_row = posting_store.get_transaction(
        connection,
        company_id=request.company_id,
        transaction_id=transaction_id,
    )
    if transaction_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="transaction not found")
    _assert_eur_only(transaction_row["currency"], reason="transaction currency must be EUR")

    transaction_allocations = posting_store.list_confirmed_allocations_for_transaction(
        connection,
        company_id=request.company_id,
        transaction_id=transaction_id,
    )
    if transaction_allocations:
        return _prepare_allocation_backed_events(
            connection=connection,
            auth_context=auth_context,
            request=request,
            seed_allocations=transaction_allocations,
            preferred_transaction_id=transaction_id,
        )

    related_approval_rows = posting_allocation_store.list_approval_tickets_for_transaction(
        connection,
        company_id=request.company_id,
        transaction_id=transaction_id,
    )
    if related_approval_rows:
        # AI 编辑注释：有审批上下文但缺 confirmed allocation 时，不能退化成
        # direct bank expense；否则会把本该走清账的业务对象重复记成现金费用。
        return PreparedPostingContext(
            company_id=request.company_id,
            posting_status=ApprovalPostingStatus.NOT_STARTED,
            posting_link_id=None,
            prepared_event_rows=[],
            skipped_reason_codes=["confirmed_allocation_required"],
        )

    classification_row = _load_classification_or_skip(
        connection,
        company_id=request.company_id,
        transaction_id=transaction_id,
    )
    if classification_row is None:
        return PreparedPostingContext(
            company_id=request.company_id,
            posting_status=None,
            posting_link_id=None,
            prepared_event_rows=[],
            skipped_reason_codes=["classification_missing"],
        )

    readiness_status, reason_codes = evaluate_accounting_event_readiness(
        company_id=request.company_id,
        transaction_id=transaction_id,
        pcg_code=_nullable_str(classification_row.get("pcg_code")),
        classification_status=str(classification_row["classification_status"]),
        reconciliation_status=_nullable_str(transaction_row.get("reconciliation_status")),
    )
    if readiness_status is not AccountingEventReadinessStatus.READY_FOR_ACCOUNTING_EVENT:
        return PreparedPostingContext(
            company_id=request.company_id,
            posting_status=None,
            posting_link_id=None,
            prepared_event_rows=[],
            skipped_reason_codes=reason_codes,
        )

    pcg_code = _required_str(
        classification_row.get("pcg_code"),
        detail="classification pcg_code missing",
    )
    if not any(pcg_code.startswith(prefix) for prefix in DIRECT_EXPENSE_CODE_PREFIXES):
        return PreparedPostingContext(
            company_id=request.company_id,
            posting_status=None,
            posting_link_id=None,
            prepared_event_rows=[],
            skipped_reason_codes=["direct_bank_expense_template_not_applicable"],
        )

    classification_version = int(classification_row["version_no"])
    event_type = AccountingEventType.DIRECT_BANK_EXPENSE
    idempotency_key = build_direct_bank_expense_idempotency_key(
        company_id=request.company_id,
        transaction_id=transaction_id,
        classification_version=classification_version,
    )
    payload_json = {
        # payload_json 是过账真相的上下文快照。
        # run 阶段只能消费这里的冻结上下文，不能再回到路由层拼装业务条件。
        "ticket_id": None,
        "ticket_type": None,
        "transaction_id": transaction_id,
        "classification_id": str(classification_row["id"]),
        "classification_version": classification_version,
        "pcg_code": pcg_code,
        "amount_minor": abs(int(transaction_row["amount_minor"])),
        "currency": str(transaction_row["currency"]),
        "template_code": EVENT_TEMPLATE_CODE_BY_EVENT_TYPE[event_type],
        "entry_mode": "recognition",
        "allocation_group_id": None,
        "bank_transaction_ids": [transaction_id],
        "allocation_ids": [],
        "counterparty_name": _nullable_str(transaction_row.get("counterparty_name")),
        "audit_actor_id": auth_context.actor_id,
    }
    event_row = _upsert_event_row(
        connection=connection,
        auth_context=auth_context,
        company_id=request.company_id,
        event_type=event_type,
        source_type="transaction",
        source_id=transaction_id,
        source_version=classification_version,
        accounting_date=_coerce_datetime(transaction_row["booked_at"]),
        amount_minor=abs(int(transaction_row["amount_minor"])),
        currency=str(transaction_row["currency"]),
        scenario_code=EVENT_SCENARIO_BY_EVENT_TYPE[event_type],
        idempotency_key=idempotency_key,
        payload_json=payload_json,
        force_rebuild=request.force_rebuild,
    )
    return PreparedPostingContext(
        company_id=request.company_id,
        posting_status=_resolve_event_only_status([event_row]),
        posting_link_id=None,
        prepared_event_rows=[event_row],
        skipped_reason_codes=[],
    )


def _prepare_allocation_backed_events(
    *,
    connection: Connection,
    auth_context: AuthContext,
    request: PostingPrepareRequestContract,
    seed_allocations: Sequence[RowMapping],
    preferred_transaction_id: str | None = None,
    preferred_approval_id: str | None = None,
) -> PreparedPostingContext:
    """按 confirmed allocation groups 准备 approval-backed posting。

    中文注释：
    `matched_transaction_id` 只能表达 1:1 或“多审批单共用同一流水”的退化视图，
    不能表达一张审批单分多笔清账。因此 approval-backed posting 的主入口必须
    改为以 `reconciliation_allocations.allocation_group_id` 为最小 settlement
    真相粒度，recognition 再按审批单去重生成。
    """

    allocation_group_ids = _ordered_unique_values(
        row.get("allocation_group_id") for row in seed_allocations
    )
    if not allocation_group_ids:
        return PreparedPostingContext(
            company_id=request.company_id,
            posting_status=ApprovalPostingStatus.NOT_STARTED,
            posting_link_id=None,
            prepared_event_rows=[],
            skipped_reason_codes=["confirmed_allocation_required"],
        )

    event_rows: list[RowMapping] = []
    link_rows: list[RowMapping] = []
    for allocation_group_id in allocation_group_ids:
        prepared_group = _prepare_single_allocation_group(
            connection=connection,
            auth_context=auth_context,
            request=request,
            allocation_group_id=allocation_group_id,
            preferred_transaction_id=preferred_transaction_id,
            preferred_approval_id=preferred_approval_id,
        )
        if prepared_group.skipped_reason_codes:
            return PreparedPostingContext(
                company_id=request.company_id,
                posting_status=ApprovalPostingStatus.NOT_STARTED,
                posting_link_id=None,
                prepared_event_rows=[],
                skipped_reason_codes=prepared_group.skipped_reason_codes,
            )
        event_rows.extend(prepared_group.event_rows)
        link_rows.extend(prepared_group.link_rows)

    deduped_event_rows = _dedupe_rows_by_key(event_rows, key="event_id")
    status_allocation_rows = [
        row
        for row in seed_allocations
        if preferred_approval_id is None or str(row["source_object_id"]) == preferred_approval_id
    ]
    status_event_rows = [
        row
        for row in deduped_event_rows
        if preferred_approval_id is None or _event_mentions_ticket(row, preferred_approval_id)
    ]
    posting_status = resolve_link_status(
        status_event_rows,
        settlement_amount_minor=sum_allocated_amounts(status_allocation_rows),
    )
    if preferred_approval_id is not None and link_rows:
        # AI 编辑注释：审批单入口可能一次覆盖多个 allocation group；单组写 link
        # 时只能看到本组 settlement，这里用全量事件刷新最终清账状态。
        refreshed_links = []
        for link_row in _dedupe_rows_by_key(link_rows[::-1], key="ticket_id"):
            ticket_id = str(link_row["ticket_id"])
            if ticket_id != preferred_approval_id:
                refreshed_links.append(link_row)
                continue
            link_status = resolve_link_status(
                [row for row in deduped_event_rows if _event_mentions_ticket(row, ticket_id)],
                settlement_amount_minor=sum_allocated_amounts(status_allocation_rows),
            )
            values = {
                **dict(link_row),
                "posting_status": link_status.value,
                "last_posted_at": datetime.now(UTC)
                if link_status is ApprovalPostingStatus.POSTED
                else link_row.get("last_posted_at"),
                "updated_at": datetime.now(UTC),
            }
            refreshed_links.append(
                posting_store.upsert_posting_link(
                    connection,
                    link_id=str(link_row["id"]),
                    values=values,
                )
            )
        link_rows = refreshed_links
    return PreparedPostingContext(
        company_id=request.company_id,
        posting_status=posting_status,
        posting_link_id=str(link_rows[0]["id"]) if link_rows else None,
        prepared_event_rows=deduped_event_rows,
        skipped_reason_codes=[],
    )


def _prepare_single_allocation_group(
    *,
    connection: Connection,
    auth_context: AuthContext,
    request: PostingPrepareRequestContract,
    allocation_group_id: str,
    preferred_transaction_id: str | None,
    preferred_approval_id: str | None,
) -> _PreparedAllocationGroup:
    """准备单个 allocation group 对应的 recognition 与 settlement 事件。"""

    allocation_group_rows = _sort_allocation_rows(
        posting_store.list_allocations_for_group(
            connection,
            company_id=request.company_id,
            allocation_group_id=allocation_group_id,
        )
    )
    if not allocation_group_rows:
        return _PreparedAllocationGroup(
            event_rows=[],
            link_rows=[],
            skipped_reason_codes=["confirmed_allocation_required"],
        )

    approval_rows_by_id = _load_approval_rows_for_allocations(
        connection=connection,
        company_id=request.company_id,
        allocation_rows=allocation_group_rows,
    )
    transaction_rows_by_id = _load_transaction_rows_for_allocations(
        connection=connection,
        company_id=request.company_id,
        allocation_rows=allocation_group_rows,
    )
    if not approval_rows_by_id:
        return _PreparedAllocationGroup(
            event_rows=[],
            link_rows=[],
            skipped_reason_codes=["approval_ticket_required_for_allocation"],
        )
    if not transaction_rows_by_id:
        return _PreparedAllocationGroup(
            event_rows=[],
            link_rows=[],
            skipped_reason_codes=["matched_transaction_required"],
        )

    readiness_reason_codes = _assert_group_ready_for_posting(
        connection=connection,
        company_id=request.company_id,
        transaction_rows_by_id=transaction_rows_by_id,
    )
    if readiness_reason_codes:
        return _PreparedAllocationGroup(
            event_rows=[],
            link_rows=[],
            skipped_reason_codes=readiness_reason_codes,
        )

    primary_transaction_row = _select_primary_transaction_row(
        transaction_rows_by_id.values(),
        preferred_transaction_id=preferred_transaction_id,
    )
    primary_classification_row = _load_classification_or_skip(
        connection,
        company_id=request.company_id,
        transaction_id=str(primary_transaction_row["id"]),
    )
    if primary_classification_row is None:
        return _PreparedAllocationGroup(
            event_rows=[],
            link_rows=[],
            skipped_reason_codes=["classification_missing"],
        )

    recognition_event_rows = _prepare_recognition_events_for_group(
        connection=connection,
        auth_context=auth_context,
        request=request,
        approval_rows_by_id=approval_rows_by_id,
        allocation_group_rows=allocation_group_rows,
        primary_transaction_row=primary_transaction_row,
        primary_classification_row=primary_classification_row,
        preferred_approval_id=preferred_approval_id,
    )
    settlement_event_rows = _prepare_settlement_events_for_group(
        connection=connection,
        auth_context=auth_context,
        request=request,
        approval_rows_by_id=approval_rows_by_id,
        transaction_rows_by_id=transaction_rows_by_id,
        allocation_group_rows=allocation_group_rows,
        primary_transaction_row=primary_transaction_row,
        primary_classification_row=primary_classification_row,
    )
    event_rows = _dedupe_rows_by_key(
        [*recognition_event_rows, *settlement_event_rows],
        key="event_id",
    )
    link_rows = _upsert_posting_links_for_group(
        connection=connection,
        auth_context=auth_context,
        approval_rows_by_id=approval_rows_by_id,
        transaction_rows_by_id=transaction_rows_by_id,
        allocation_group_rows=allocation_group_rows,
        recognition_event_rows=recognition_event_rows,
        settlement_event_rows=settlement_event_rows,
    )
    return _PreparedAllocationGroup(
        event_rows=event_rows,
        link_rows=link_rows,
        skipped_reason_codes=[],
    )


def _prepare_recognition_events_for_group(
    *,
    connection: Connection,
    auth_context: AuthContext,
    request: PostingPrepareRequestContract,
    approval_rows_by_id: Mapping[str, RowMapping],
    allocation_group_rows: Sequence[RowMapping],
    primary_transaction_row: RowMapping,
    primary_classification_row: RowMapping,
    preferred_approval_id: str | None,
) -> list[RowMapping]:
    """为 allocation group 内的每张审批单准备凭证级 recognition 事件。"""

    event_rows: list[RowMapping] = []
    classification_version = int(primary_classification_row["version_no"])
    pcg_code = _required_str(
        primary_classification_row.get("pcg_code"),
        detail="classification pcg_code missing",
    )
    allocation_group_ids = _ordered_unique_values(
        row.get("allocation_group_id") for row in allocation_group_rows
    )
    for approval_row in _sort_approval_rows(
        approval_rows_by_id.values(),
        preferred_approval_id=preferred_approval_id,
    ):
        _assert_eur_only(approval_row["currency"], reason="approval ticket currency must be EUR")
        ticket_type = str(approval_row["ticket_type"])
        recognition_event_type = _resolve_approval_recognition_event_type(ticket_type)
        if recognition_event_type is None:
            # AI 编辑注释：`customer_collection` 只证明到账/清账，不证明收入；
            # 没有独立 revenue 单时跳过 recognition，避免伪造收入确认。
            continue
        approval_id = str(approval_row["id"])
        approval_version = resolve_approval_source_version(approval_row)
        voucher_invoice_rows = (
            approval_voucher_allocation_store.list_confirmed_voucher_invoices_for_approval(
                connection,
                company_id=request.company_id,
                approval_row=approval_row,
            )
        )
        recognition_evidence_version = build_approval_evidence_version(
            approval_row=approval_row,
            lines=build_approval_recognition_lines(approval_row=approval_row, invoice_rows=voucher_invoice_rows),  # noqa: E501
        )
        related_rows_by_source_line: dict[str, list[RowMapping]] = defaultdict(list)
        for allocation_row in allocation_group_rows:
            if str(allocation_row["source_object_id"]) != approval_id:
                continue
            source_line_id = _nullable_str(allocation_row.get("source_line_id")) or approval_id
            related_rows_by_source_line[source_line_id].append(allocation_row)
        for source_line_id in sorted(related_rows_by_source_line):
            related_allocation_rows = _sort_allocation_rows(
                related_rows_by_source_line[source_line_id]
            )
            recognition_amount_minor = resolve_recognition_amount_minor(
                approval_row=approval_row,
                invoice_rows=voucher_invoice_rows,
                source_line_id=source_line_id,
                fallback_allocation_rows=related_allocation_rows,
            )
            if recognition_amount_minor <= 0:
                continue
            line_pcg_code = (
                _first_non_empty(row.get("allocated_pcg_code") for row in related_allocation_rows)
                or pcg_code
            )
            line_bank_transaction_ids = _ordered_unique_values(
                row.get("bank_transaction_id") for row in related_allocation_rows
            )
            line_allocation_ids = _ordered_unique_values(
                row.get("id") for row in related_allocation_rows
            )
            invoice_ids = _ordered_unique_values(
                row.get("invoice_id") for row in related_allocation_rows
            )
            source_file_ids = _ordered_unique_values(
                row.get("source_file_id") for row in related_allocation_rows
            )
            # AI 编辑注释：recognition 以凭证行确认费用/收入；
            # 清账阶段复用同一 evidence_version，避免重复确认 P&L。
            recognition_payload = {
                "ticket_id": approval_id,
                "ticket_ids": [approval_id],
                "ticket_type": ticket_type,
                "source_line_id": source_line_id,
                "invoice_id": invoice_ids[0] if len(invoice_ids) == 1 else None,
                "invoice_ids": invoice_ids,
                "source_file_ids": source_file_ids,
                "transaction_id": (
                    line_bank_transaction_ids[0]
                    if len(line_bank_transaction_ids) == 1
                    else str(primary_transaction_row["id"])
                ),
                "classification_id": str(primary_classification_row["id"]),
                "classification_version": classification_version,
                "approval_version": approval_version,
                "evidence_version": recognition_evidence_version,
                "pcg_code": line_pcg_code,
                "amount_minor": recognition_amount_minor,
                "currency": str(approval_row["currency"]),
                "template_code": EVENT_TEMPLATE_CODE_BY_EVENT_TYPE[recognition_event_type],
                "entry_mode": "recognition",
                "allocation_group_id": allocation_group_ids[0] if allocation_group_ids else None,
                "allocation_group_ids": allocation_group_ids,
                "bank_transaction_ids": line_bank_transaction_ids,
                "allocation_ids": line_allocation_ids,
                "allocation_basis": _first_non_empty(
                    row.get("allocation_basis") for row in related_allocation_rows
                ),
                "counterparty_name": _nullable_str(approval_row.get("counterparty_name")),
                "audit_actor_id": auth_context.actor_id,
            }
            event_rows.append(
                _upsert_event_row(
                    connection=connection,
                    auth_context=auth_context,
                    company_id=request.company_id,
                    event_type=recognition_event_type,
                    source_type=(
                        "approval_ticket" if source_line_id == approval_id else "approval_voucher"
                    ),
                    source_id=source_line_id,
                    source_version=approval_version,
                    accounting_date=_coerce_datetime(primary_transaction_row["booked_at"]),
                    amount_minor=recognition_amount_minor,
                    currency=str(approval_row["currency"]),
                    scenario_code=EVENT_SCENARIO_BY_EVENT_TYPE[recognition_event_type],
                    idempotency_key=build_voucher_recognition_idempotency_key(
                        company_id=request.company_id,
                        ticket_id=approval_id,
                        source_line_id=source_line_id,
                        event_type=recognition_event_type,
                        source_version=approval_version,
                        evidence_version=recognition_evidence_version,
                    ),
                    payload_json=recognition_payload,
                    force_rebuild=request.force_rebuild,
                )
            )
    return event_rows


def _prepare_settlement_events_for_group(
    *,
    connection: Connection,
    auth_context: AuthContext,
    request: PostingPrepareRequestContract,
    approval_rows_by_id: Mapping[str, RowMapping],
    transaction_rows_by_id: Mapping[str, RowMapping],
    allocation_group_rows: Sequence[RowMapping],
    primary_transaction_row: RowMapping,
    primary_classification_row: RowMapping,
) -> list[RowMapping]:
    """按 settlement event type 汇总 allocation group 的清账事件。"""

    event_rows: list[RowMapping] = []
    rows_by_event_type: dict[AccountingEventType, list[RowMapping]] = defaultdict(list)
    for allocation_row in allocation_group_rows:
        approval_row = approval_rows_by_id.get(str(allocation_row["source_object_id"]))
        if approval_row is None:
            continue
        settlement_event_type = _resolve_approval_settlement_event_type(
            str(approval_row["ticket_type"])
        )
        rows_by_event_type[settlement_event_type].append(allocation_row)

    classification_version = int(primary_classification_row["version_no"])
    pcg_code = _required_str(
        primary_classification_row.get("pcg_code"),
        detail="classification pcg_code missing",
    )
    for settlement_event_type in sorted(rows_by_event_type, key=lambda item: item.value):
        related_allocation_rows = _sort_allocation_rows(rows_by_event_type[settlement_event_type])
        if not related_allocation_rows:
            continue
        allocation_group_id = str(related_allocation_rows[0]["allocation_group_id"])
        ticket_ids = _ordered_unique_values(
            row.get("source_object_id") for row in related_allocation_rows
        )
        bank_transaction_ids = _ordered_unique_values(
            row.get("bank_transaction_id") for row in related_allocation_rows
        )
        allocation_ids = _ordered_unique_values(row.get("id") for row in related_allocation_rows)
        related_transaction_rows = [
            transaction_rows_by_id[transaction_id]
            for transaction_id in bank_transaction_ids
            if transaction_id in transaction_rows_by_id
        ]
        accounting_date = _resolve_group_accounting_date(related_transaction_rows)
        settlement_amount_minor = sum(
            abs(int(row["allocated_amount_minor"])) for row in related_allocation_rows
        )
        ticket_types = _ordered_unique_values(
            approval_rows_by_id[ticket_id].get("ticket_type")
            for ticket_id in ticket_ids
            if ticket_id in approval_rows_by_id
        )
        counterparty_name = (
            _nullable_str(approval_rows_by_id[ticket_ids[0]].get("counterparty_name"))
            if len(ticket_ids) == 1 and ticket_ids[0] in approval_rows_by_id
            else _nullable_str(primary_transaction_row.get("counterparty_name"))
        )
        settlement_payload = {
            # AI 编辑注释：settlement 明确绑定 allocation_group，金额来自已确认分摊；
            # 当一个清账事件覆盖多张审批单时，单值 ticket_id 留空，下游通过
            # ticket_ids + allocation_group_id 展开审计明细，避免误导成 1:1。
            "ticket_id": ticket_ids[0] if len(ticket_ids) == 1 else None,
            "ticket_ids": ticket_ids,
            "ticket_type": ticket_types[0] if len(ticket_types) == 1 else "mixed",
            "transaction_id": (
                bank_transaction_ids[0]
                if len(bank_transaction_ids) == 1
                else str(primary_transaction_row["id"])
            ),
            "classification_id": str(primary_classification_row["id"]),
            "classification_version": classification_version,
            "pcg_code": pcg_code,
            "amount_minor": settlement_amount_minor,
            "currency": str(primary_transaction_row["currency"]),
            "template_code": EVENT_TEMPLATE_CODE_BY_EVENT_TYPE[settlement_event_type],
            "entry_mode": "settlement",
            "allocation_group_id": allocation_group_id,
            "allocation_group_ids": [allocation_group_id],
            "bank_transaction_ids": bank_transaction_ids,
            "allocation_ids": allocation_ids,
            "counterparty_name": counterparty_name,
            "audit_actor_id": auth_context.actor_id,
        }
        event_rows.append(
            _upsert_event_row(
                connection=connection,
                auth_context=auth_context,
                company_id=request.company_id,
                event_type=settlement_event_type,
                source_type="allocation_group",
                source_id=allocation_group_id,
                source_version=_derive_settlement_source_version(related_allocation_rows),
                accounting_date=accounting_date,
                amount_minor=settlement_amount_minor,
                currency=str(primary_transaction_row["currency"]),
                scenario_code=EVENT_SCENARIO_BY_EVENT_TYPE[settlement_event_type],
                idempotency_key=build_settlement_idempotency_key(
                    company_id=request.company_id,
                    allocation_group_id=allocation_group_id,
                    event_type=settlement_event_type,
                    ticket_ids=ticket_ids,
                    bank_transaction_ids=bank_transaction_ids,
                ),
                payload_json=settlement_payload,
                force_rebuild=request.force_rebuild,
            )
        )
    return event_rows


def _upsert_posting_links_for_group(
    *,
    connection: Connection,
    auth_context: AuthContext,
    approval_rows_by_id: Mapping[str, RowMapping],
    transaction_rows_by_id: Mapping[str, RowMapping],
    allocation_group_rows: Sequence[RowMapping],
    recognition_event_rows: Sequence[RowMapping],
    settlement_event_rows: Sequence[RowMapping],
) -> list[RowMapping]:
    """为 allocation group 内每张审批单维护 posting bridge。"""

    link_rows: list[RowMapping] = []
    for approval_id in _ordered_unique_values(
        row.get("source_object_id") for row in allocation_group_rows
    ):
        approval_row = approval_rows_by_id.get(approval_id)
        if approval_row is None:
            continue
        related_allocation_rows = [
            row for row in allocation_group_rows if str(row["source_object_id"]) == approval_id
        ]
        if not related_allocation_rows:
            continue
        related_transaction_rows = [
            transaction_rows_by_id[str(row["bank_transaction_id"])]
            for row in related_allocation_rows
            if str(row["bank_transaction_id"]) in transaction_rows_by_id
        ]
        transaction_row = _select_primary_transaction_row(
            related_transaction_rows,
            preferred_transaction_id=None,
        )
        event_rows = [
            row
            for row in [*recognition_event_rows, *settlement_event_rows]
            if _event_mentions_ticket(row, approval_id)
        ]
        link_rows.append(
            _upsert_posting_link(
                connection=connection,
                auth_context=auth_context,
                approval_row=approval_row,
                transaction_row=transaction_row,
                allocation_group_rows=related_allocation_rows,
                payment_execution_ref=_first_payment_execution_ref(related_allocation_rows),
                payment_export_batch_no=_first_payment_export_batch_no(related_allocation_rows),
                event_rows=event_rows,
            )
        )
    return link_rows


def _assert_group_ready_for_posting(
    *,
    connection: Connection,
    company_id: str,
    transaction_rows_by_id: Mapping[str, RowMapping],
) -> list[str]:
    """确认 allocation group 内所有银行流水都已满足会计事件前置条件。"""

    for transaction_id, transaction_row in transaction_rows_by_id.items():
        classification_row = _load_classification_or_skip(
            connection,
            company_id=company_id,
            transaction_id=transaction_id,
        )
        if classification_row is None:
            return ["classification_missing"]
        readiness_status, reason_codes = evaluate_accounting_event_readiness(
            company_id=company_id,
            transaction_id=transaction_id,
            pcg_code=_nullable_str(classification_row.get("pcg_code")),
            classification_status=str(classification_row["classification_status"]),
            reconciliation_status=_nullable_str(transaction_row.get("reconciliation_status")),
        )
        if readiness_status is not AccountingEventReadinessStatus.READY_FOR_ACCOUNTING_EVENT:
            return reason_codes
    return []


def _load_approval_rows_for_allocations(
    *,
    connection: Connection,
    company_id: str,
    allocation_rows: Sequence[RowMapping],
) -> dict[str, RowMapping]:
    """按 allocation.source_object_id 读取审批单，并用审批表校验公司边界。"""

    approval_rows_by_id: dict[str, RowMapping] = {}
    for approval_id in _ordered_unique_values(
        row.get("source_object_id") for row in allocation_rows
    ):
        approval_row = posting_store.get_approval_ticket(
            connection,
            company_id=company_id,
            ticket_id=approval_id,
        )
        if approval_row is None:
            continue
        _assert_eur_only(approval_row["currency"], reason="approval ticket currency must be EUR")
        approval_rows_by_id[approval_id] = approval_row
    return approval_rows_by_id


def _load_transaction_rows_for_allocations(
    *,
    connection: Connection,
    company_id: str,
    allocation_rows: Sequence[RowMapping],
) -> dict[str, RowMapping]:
    """按 allocation.bank_transaction_id 读取银行流水，并校验公司与币种边界。"""

    transaction_rows_by_id: dict[str, RowMapping] = {}
    for transaction_id in _ordered_unique_values(
        row.get("bank_transaction_id") for row in allocation_rows
    ):
        transaction_row = posting_store.get_transaction(
            connection,
            company_id=company_id,
            transaction_id=transaction_id,
        )
        if transaction_row is None:
            continue
        _assert_eur_only(transaction_row["currency"], reason="transaction currency must be EUR")
        transaction_rows_by_id[transaction_id] = transaction_row
    return transaction_rows_by_id


def _select_primary_transaction_row(
    transaction_rows: Sequence[RowMapping],
    *,
    preferred_transaction_id: str | None,
) -> RowMapping:
    """选择用于 payload 单值字段的主流水。"""

    if not transaction_rows:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="transaction not found")
    for row in transaction_rows:
        if preferred_transaction_id is not None and str(row["id"]) == preferred_transaction_id:
            return row
    return sorted(
        transaction_rows,
        key=lambda row: (_coerce_datetime(row["booked_at"]), str(row["id"])),
    )[0]


def _resolve_group_accounting_date(transaction_rows: Sequence[RowMapping]) -> datetime:
    """清账事件日期取本组相关银行流水的最后入账日。"""

    if not transaction_rows:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="transaction not found")
    return max(_coerce_datetime(row["booked_at"]) for row in transaction_rows)


def _event_mentions_ticket(event_row: RowMapping, approval_id: str) -> bool:
    payload = event_row.get("payload_json")
    if not isinstance(payload, Mapping):
        return False
    ticket_id = _nullable_str(payload.get("ticket_id"))
    if ticket_id == approval_id:
        return True
    ticket_ids = payload.get("ticket_ids")
    return isinstance(ticket_ids, list) and approval_id in {str(item) for item in ticket_ids}


def _first_non_empty(values: Iterable[object]) -> str | None:
    for value in values:
        normalized = _nullable_str(value)
        if normalized is not None:
            return normalized
    return None


def _first_payment_execution_ref(allocation_rows: Sequence[RowMapping]) -> str | None:
    return next(
        (
            extract_payment_execution_ref(row.get("match_evidence_json"))
            for row in allocation_rows
            if extract_payment_execution_ref(row.get("match_evidence_json")) is not None
        ),
        None,
    )


def _first_payment_export_batch_no(allocation_rows: Sequence[RowMapping]) -> str | None:
    return next(
        (
            extract_payment_export_batch_no(row.get("match_evidence_json"))
            for row in allocation_rows
            if extract_payment_export_batch_no(row.get("match_evidence_json")) is not None
        ),
        None,
    )


def _sort_allocation_rows(rows: Sequence[RowMapping]) -> list[RowMapping]:
    return sorted(
        rows,
        key=lambda row: (
            str(row.get("source_object_id")),
            str(row.get("bank_transaction_id")),
            str(row.get("id")),
        ),
    )


def _sort_approval_rows(
    rows: Sequence[RowMapping],
    *,
    preferred_approval_id: str | None,
) -> list[RowMapping]:
    return sorted(
        rows,
        key=lambda row: (
            0
            if preferred_approval_id is not None and str(row["id"]) == preferred_approval_id
            else 1,
            str(row["id"]),
        ),
    )


def _ordered_unique_values(values: Iterable[object] | object) -> list[str]:
    """把输入值按出现顺序去重，并忽略空值。"""

    iterable = values if isinstance(values, Iterable) and not isinstance(values, str) else [values]
    result: list[str] = []
    seen: set[str] = set()
    for value in iterable:
        if value is None:
            continue
        normalized = str(value)
        if normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
    return result


def _dedupe_rows_by_key(rows: Sequence[RowMapping], *, key: str) -> list[RowMapping]:
    """按指定行键去重，同时保留首次出现顺序。"""

    deduped: list[RowMapping] = []
    seen: set[str] = set()
    for row in rows:
        row_key = str(row[key])
        if row_key in seen:
            continue
        seen.add(row_key)
        deduped.append(row)
    return deduped


def _upsert_event_row(
    *,
    connection: Connection,
    auth_context: AuthContext,
    company_id: str,
    event_type: AccountingEventType,
    source_type: str,
    source_id: str,
    source_version: int,
    accounting_date: datetime,
    amount_minor: int,
    currency: str,
    scenario_code: str,
    idempotency_key: str,
    payload_json: Mapping[str, object],
    force_rebuild: bool,
) -> RowMapping:
    """按幂等键创建或复用会计事件草稿。

    `force_rebuild` 只允许重建尚未 posted 的草稿事件；一旦事件已经进入正式总账，
    就只能复用既有事件，避免 prepare 阶段反向改写已落账真相。
    """

    existing_event = posting_store.get_accounting_event_by_idempotency_key(
        connection,
        idempotency_key=idempotency_key,
    )
    values = {
        "company_id": company_id,
        "event_type": event_type.value,
        "source_type": source_type,
        "source_id": source_id,
        "source_version": source_version,
        "scenario_code": scenario_code,
        "accounting_date": accounting_date,
        "amount_minor": amount_minor,
        "currency": currency,
        "idempotency_key": idempotency_key,
        "payload_json": dict(payload_json),
        "updated_at": datetime.now(UTC),
    }
    if existing_event is None:
        return posting_store.insert_accounting_event(
            connection,
            values={
                # 中文注释：
                # 新建会计事件时显式写入 `event_id`，让入库键名和表结构保持一致。
                # 这样后续 `journal_entries.source_event_id` 与 posting traceability
                # 都可以直接复用同一标识，不需要再猜测历史 `id` 字段。
                "event_id": build_stable_object_id("aevt_", idempotency_key),
                "status": AccountingEventStatus.DRAFTED.value,
                "created_by": auth_context.actor_id,
                "created_at": datetime.now(UTC),
                **values,
            },
        )
    # 已 posted 的事件禁止被 force_rebuild 覆盖，确保 retry 只能 no-op 复用，
    # 不会把已经落账的正式凭证重新改写成草稿态。
    if force_rebuild and str(existing_event["status"]) != AccountingEventStatus.POSTED.value:
        return posting_store.update_accounting_event(
            connection,
            event_id=str(existing_event["event_id"]),
            values={
                **values,
                "status": AccountingEventStatus.DRAFTED.value,
            },
        )
    return existing_event


def _upsert_posting_link(
    *,
    connection: Connection,
    auth_context: AuthContext,
    approval_row: RowMapping,
    transaction_row: RowMapping,
    allocation_group_rows: list[RowMapping],
    payment_execution_ref: str | None,
    payment_export_batch_no: str | None,
    event_rows: list[RowMapping],
) -> RowMapping:
    """维护审批单到会计事件/凭证的桥接记录。

    `approval_posting_links` 只负责聚合当前审批单关联到哪些 recognition /
    settlement 事件，以及 payment execution ref、bank reference 等追溯锚点。
    它不替代 `accounting_events` 或 `journal_entries` 作为正式真相源。
    """

    ticket_id = str(approval_row["id"])
    link_id = build_stable_object_id(
        "plink_",
        approval_row["company_id"],
        ticket_id,
        approval_row["ticket_type"],
    )
    existing_link = posting_store.get_posting_link_by_ticket(
        connection,
        company_id=str(approval_row["company_id"]),
        ticket_id=ticket_id,
    )
    current_refs = (
        existing_link["posting_refs_json"]
        if existing_link is not None
        else empty_posting_refs()
    )
    posted_event_rows = [
        row
        for row in event_rows
        if str(row["status"]) == AccountingEventStatus.POSTED.value
    ]
    next_refs = merge_posting_refs(
        current_refs if isinstance(current_refs, Mapping) else None,
        updates={
            "recognition_event_ids": [
                str(row["event_id"])
                for row in event_rows
                if "recognition" in str(row["event_type"])
                or str(row["event_type"]) == AccountingEventType.DIRECT_BANK_EXPENSE.value
            ],
            "settlement_event_ids": [
                str(row["event_id"])
                for row in event_rows
                if "settlement" in str(row["event_type"])
                or "collection" in str(row["event_type"])
            ],
            "recognition_entry_ids": [
                build_stable_object_id("jentry_", str(row["event_id"]))
                for row in posted_event_rows
                if "recognition" in str(row["event_type"])
                or str(row["event_type"]) == AccountingEventType.DIRECT_BANK_EXPENSE.value
            ],
            "settlement_entry_ids": [
                build_stable_object_id("jentry_", str(row["event_id"]))
                for row in posted_event_rows
                if "settlement" in str(row["event_type"])
                or "collection" in str(row["event_type"])
            ],
            "bank_transaction_ids": [
                str(row["bank_transaction_id"])
                for row in allocation_group_rows
                if row.get("bank_transaction_id") is not None
            ],
            "allocation_group_ids": [
                str(row["allocation_group_id"])
                for row in allocation_group_rows
                if row.get("allocation_group_id") is not None
            ],
        },
    )
    # posting link 只承担审批桥接和追踪，不承担新的真相源职责。
    # 真实是否落账，仍然由 accounting_events / journal_entries 的状态回推。
    posting_status = resolve_link_status(
        event_rows,
        settlement_amount_minor=sum_allocated_amounts(allocation_group_rows),
    )
    last_posted_at = datetime.now(UTC) if posting_status is ApprovalPostingStatus.POSTED else None
    return posting_store.upsert_posting_link(
        connection,
        link_id=link_id,
        values={
            "company_id": str(approval_row["company_id"]),
            "ticket_id": ticket_id,
            "ticket_type": str(approval_row["ticket_type"]),
            "allocation_group_id": str(allocation_group_rows[0]["allocation_group_id"]),
            # execution ref 与 export batch no 都来自 allocation evidence。
            # posting link 这里只做追溯聚合，不能把它们提升成新的业务真相判断依据。
            "payment_execution_ref": payment_execution_ref,
            "payment_export_batch_no": payment_export_batch_no,
            "approval_display_ref": (
                _nullable_str(approval_row.get("external_reference")) or ticket_id
            ),
            "bank_reference_json": {
                "matched_transaction_id": str(transaction_row["id"]),
                "bank_transaction_ids": next_refs["bank_transaction_ids"],
                "bank_reference": _nullable_str(transaction_row.get("bank_reference")),
            },
            "posting_status": posting_status.value,
            "posting_refs_json": next_refs,
            "last_posted_at": last_posted_at,
            "updated_at": datetime.now(UTC),
            "created_at": datetime.now(UTC),
        },
    )


def _resolve_event_only_status(event_rows: list[RowMapping]) -> ApprovalPostingStatus:
    return resolve_link_status(event_rows)


def _resolve_approval_recognition_event_type(ticket_type: str) -> AccountingEventType | None:
    """按审批单类型解析 recognition 事件；纯收款审批允许没有 recognition。"""

    if ticket_type in OUTBOUND_APPROVAL_RECOGNITION_EVENT_BY_TICKET_TYPE:
        return OUTBOUND_APPROVAL_RECOGNITION_EVENT_BY_TICKET_TYPE[ticket_type]
    if ticket_type in INBOUND_APPROVAL_RECOGNITION_EVENT_BY_TICKET_TYPE:
        return INBOUND_APPROVAL_RECOGNITION_EVENT_BY_TICKET_TYPE[ticket_type]
    if ticket_type in INBOUND_APPROVAL_SETTLEMENT_EVENT_BY_TICKET_TYPE:
        # AI 编辑注释：
        # inbound settlement-only 类型目前就是 `customer_collection`。
        # 这类审批单只证明到账/清账，不等价于收入确认，因此 recognition 阶段返回 None，
        # 由调用方显式跳过，避免把回款流水误记成收入发生。
        return None
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"unsupported approval ticket_type for posting: {ticket_type}",
    )


def _resolve_approval_settlement_event_type(ticket_type: str) -> AccountingEventType:
    """按审批单类型解析 settlement 事件，所有可过账审批单都必须具备清账语义。"""

    if ticket_type in OUTBOUND_APPROVAL_SETTLEMENT_EVENT_BY_TICKET_TYPE:
        return OUTBOUND_APPROVAL_SETTLEMENT_EVENT_BY_TICKET_TYPE[ticket_type]
    if ticket_type in INBOUND_APPROVAL_SETTLEMENT_EVENT_BY_TICKET_TYPE:
        return INBOUND_APPROVAL_SETTLEMENT_EVENT_BY_TICKET_TYPE[ticket_type]
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"unsupported approval ticket_type for posting: {ticket_type}",
    )


def _load_classification_or_skip(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
) -> RowMapping | None:
    return posting_store.get_classification_for_transaction(
        connection,
        company_id=company_id,
        transaction_id=transaction_id,
    )


def _derive_settlement_source_version(allocation_rows: list[RowMapping]) -> int:
    latest_timestamp = max(
        _coerce_datetime(row.get("updated_at") or row.get("confirmed_at") or row["created_at"])
        for row in allocation_rows
    )
    return int(latest_timestamp.timestamp())


def _resolve_target_or_raise(
    request: PostingPrepareRequestContract,
) -> tuple[str, str]:
    try:
        return resolve_posting_target(
            approval_ticket_id=request.approval_ticket_id,
            transaction_id=request.transaction_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


def _assert_company_scope(*, auth_context: AuthContext, company_id: str) -> None:
    if company_id != auth_context.company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="request company_id does not match auth context",
        )


def _assert_posting_write_actor(*, auth_context: AuthContext) -> None:
    # posting 写入口已经在 router 层走 canonical secondary guard。
    # 这里保留最小 anti-bypass backstop，目的是防止未来内部调用直接命中 prepare_posting
    # 时，把 owner/share 流量意外带进正式总账写链路。
    if auth_context.share_scope is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="share scoped session cannot access this route",
        )
    if "posting.run" not in auth_context.allowed_actions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="required action is not allowed",
        )
    if auth_context.role not in {AppRole.FINANCE, AppRole.SYSTEM}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="write access is restricted for this target",
        )


def _assert_eur_only(currency: object, *, reason: str) -> None:
    if str(currency) != "EUR":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=reason)


def _coerce_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="invalid datetime payload",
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
