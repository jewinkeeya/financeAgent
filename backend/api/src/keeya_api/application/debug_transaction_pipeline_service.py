"""调试用 transactions 后续链路编排服务。

该服务只服务本地联调/专项回归场景：在一批已导入的 `transactions` 上，
按 transaction 粒度串起“自动对账 -> 自动分类 -> posting prepare/run”。

边界约束：
1. 这里绝不复制正式业务真相写入逻辑，所有对账与过账仍复用现有 service；
2. 返回结果必须区分“阶段执行成功”和“业务已经可信/已入账”；
3. 默认只跑到 `prepare`，只有显式请求 `run` 时才会尝试正式过账。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.engine import RowMapping

from keeya_api.application.classification_decision_service import (
    _classify_transaction,
    _merge_reason_codes,
)
from keeya_api.application.classification_detail_service import (
    _isoformat,
    _mapping_to_dict,
    _nullable_float,
    _nullable_str,
    _parse_period_end,
    _parse_period_start,
)
from keeya_api.application.classification_intake_service import (
    assert_classification_batch_actor,
    assert_company_scope,
)
from keeya_api.application.classification_rule_writeback import (
    _sort_rules_for_industry,
    build_runtime_memory_scope,
)
from keeya_api.application.posting_bridge import (
    handle_prepare_posting,
    handle_run_posting,
)
from keeya_api.application.reconciliation_match_service import run_reconciliation_matching
from keeya_api.application.reconciliation_readiness_service import (
    evaluate_accounting_event_readiness,
)
from keeya_api.infra.classification_store import (
    list_active_keyword_rules,
    list_active_pcg_categories,
    list_confirmed_allocations_for_transaction,
    list_transactions_in_period,
    upsert_classification,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    MatchInvoiceRequestContract,
    PostingPrepareRequestContract,
    PostingRunRequestContract,
)
from keeya_domain import ClassificationSource, ClassificationStatus
from migrations.schema import classifications, transactions

PostingMode = Literal["prepare", "run"]


@dataclass(frozen=True, slots=True)
class _ClassificationRuntimeContext:
    """缓存单批调试中复用的分类运行时上下文。"""

    industry_type: str
    candidate_categories: list[dict[str, Any]]
    sorted_rules: list[dict[str, Any]]
    overrides_by_rule: dict[str, dict[str, dict[str, Any]]]
    memory_scope: Any


def run_debug_transaction_pipeline(
    *,
    auth_context: AuthContext,
    company_id: str,
    posting_mode: PostingMode,
    force_rebuild: bool,
    source_file_id: str | None = None,
    transaction_ids: Sequence[str] = (),
    period_from: str | None = None,
    period_to: str | None = None,
) -> dict[str, object]:
    """按 transaction 粒度运行调试链路。

    这里故意不调用“按期间全量批处理”的现成入口，而是先解析用户选中的 transaction 集合，
    再逐笔复用现有对账/分类/posting 能力，避免把无关交易一起卷入调试副作用。
    """

    assert_company_scope(auth_context=auth_context, company_id=company_id)
    assert_classification_batch_actor(auth_context=auth_context)
    selected_rows, selection_mode = _resolve_selected_transactions(
        company_id=company_id,
        source_file_id=source_file_id,
        transaction_ids=transaction_ids,
        period_from=period_from,
        period_to=period_to,
    )
    runtime_context = _build_classification_runtime_context(
        auth_context=auth_context,
        company_id=company_id,
    )

    items: list[dict[str, object]] = []
    prepared_count = 0
    posted_count = 0
    blocked_count = 0

    for transaction_row in selected_rows:
        transaction_mapping = _mapping_to_dict(transaction_row)
        transaction_id = str(transaction_mapping["id"])

        # 中文注释：对账阶段继续复用正式自动匹配 service，调试入口只负责把
        # transaction 粒度的输出整理成可读结果，不自造第二套匹配真相。
        reconciliation_stage = _run_reconciliation_stage(
            auth_context=auth_context,
            company_id=company_id,
            transaction_id=transaction_id,
        )

        refreshed_transaction = _load_transaction_or_raise(
            company_id=company_id,
            transaction_id=transaction_id,
        )
        classification_stage = _run_classification_stage(
            auth_context=auth_context,
            company_id=company_id,
            transaction_row=refreshed_transaction,
            runtime_context=runtime_context,
            force_rebuild=force_rebuild,
        )

        posting_prepare_stage = _run_posting_prepare_stage(
            auth_context=auth_context,
            company_id=company_id,
            transaction_id=transaction_id,
            force_rebuild=force_rebuild,
        )
        posting_run_stage = _run_posting_run_stage(
            auth_context=auth_context,
            company_id=company_id,
            transaction_id=transaction_id,
            posting_mode=posting_mode,
            force_rebuild=force_rebuild,
            prepare_stage=posting_prepare_stage,
        )

        pipeline_status = _resolve_pipeline_status(
            posting_mode=posting_mode,
            prepare_stage=posting_prepare_stage,
            run_stage=posting_run_stage,
        )
        if posting_prepare_stage["stage_status"] == "prepared":
            prepared_count += 1
        if posting_run_stage is not None and posting_run_stage["stage_status"] == "posted":
            posted_count += 1
        if pipeline_status == "blocked":
            blocked_count += 1

        items.append(
            {
                "transaction_id": transaction_id,
                "booked_at": _isoformat(transaction_mapping["booked_at"]),
                "amount_minor": int(transaction_mapping["amount_minor"]),
                "currency": str(transaction_mapping["currency"]),
                "counterparty_name": _nullable_str(
                    transaction_mapping.get("counterparty_name")
                ),
                "description": _nullable_str(transaction_mapping.get("description")),
                "source_file_id": _nullable_str(transaction_mapping.get("source_file_id")),
                "pipeline_status": pipeline_status,
                "reconciliation": reconciliation_stage,
                "classification": classification_stage,
                "posting_prepare": posting_prepare_stage,
                "posting_run": posting_run_stage,
            }
        )

    return {
        "company_id": company_id,
        "selection_mode": selection_mode,
        "selected_transaction_ids": [str(row["id"]) for row in selected_rows],
        "posting_mode": posting_mode,
        "total_transactions": len(selected_rows),
        "prepared_count": prepared_count,
        "posted_count": posted_count,
        "blocked_count": blocked_count,
        "items": items,
    }


def run_debug_approval_posting(
    *,
    auth_context: AuthContext,
    company_id: str,
    approval_ticket_id: str,
    posting_mode: PostingMode,
    force_rebuild: bool,
) -> dict[str, object]:
    """按审批单粒度触发 recognition-only 或 approval-backed posting。

    中文说明：
    这个调试入口模拟“审批端逐条确认审批单”的动作，但它不在 debug 层拼装
    accounting event 或 journal entry。所有会计事件准备、幂等键、posting link
    与正式分录仍然复用 `posting_bridge`，确保本地回放和正式过账状态机口径一致。
    """

    prepare_stage = _run_approval_posting_prepare_stage(
        auth_context=auth_context,
        company_id=company_id,
        approval_ticket_id=approval_ticket_id,
        force_rebuild=force_rebuild,
    )
    run_stage = _run_approval_posting_run_stage(
        auth_context=auth_context,
        company_id=company_id,
        approval_ticket_id=approval_ticket_id,
        posting_mode=posting_mode,
        force_rebuild=force_rebuild,
        prepare_stage=prepare_stage,
    )
    pipeline_status = _resolve_pipeline_status(
        posting_mode=posting_mode,
        prepare_stage=prepare_stage,
        run_stage=run_stage,
    )
    return {
        "company_id": company_id,
        "approval_ticket_id": approval_ticket_id,
        "posting_mode": posting_mode,
        "pipeline_status": pipeline_status,
        "posting_prepare": prepare_stage,
        "posting_run": run_stage,
    }


def _resolve_selected_transactions(
    *,
    company_id: str,
    source_file_id: str | None,
    transaction_ids: Sequence[str],
    period_from: str | None,
    period_to: str | None,
) -> tuple[list[RowMapping], str]:
    """解析本次调试要处理的 transaction 集合。"""

    if transaction_ids:
        requested_ids = list(dict.fromkeys(str(item) for item in transaction_ids))
        with get_engine().begin() as connection:
            rows = list(
                connection.execute(
                    select(transactions).where(
                        transactions.c.company_id == company_id,
                        transactions.c.id.in_(requested_ids),
                    )
                )
                .mappings()
                .all()
            )
        rows_by_id = {str(row["id"]): row for row in rows}
        missing_ids = [item for item in requested_ids if item not in rows_by_id]
        if missing_ids:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "message": "requested transactions were not found",
                    "missing_transaction_ids": missing_ids,
                },
            )
        return [rows_by_id[item] for item in requested_ids], "transaction_ids"

    if source_file_id is not None:
        with get_engine().begin() as connection:
            rows = list(
                connection.execute(
                    select(transactions)
                    .where(
                        transactions.c.company_id == company_id,
                        transactions.c.source_file_id == source_file_id,
                    )
                    .order_by(transactions.c.booked_at.asc(), transactions.c.id.asc())
                )
                .mappings()
                .all()
            )
        if not rows:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="no transactions found for source_file_id",
            )
        return rows, "source_file_id"

    if period_from is not None and period_to is not None:
        normalized_period_from = _parse_period_start(period_from)
        normalized_period_to = _parse_period_end(period_to)
        if normalized_period_from > normalized_period_to:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="period_from must be earlier than or equal to period_to",
            )
        rows = list_transactions_in_period(
            company_id,
            period_from=normalized_period_from,
            period_to=normalized_period_to,
        )
        if not rows:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="no transactions found for requested period",
            )
        return rows, "period"

    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="exactly one selection scope is required",
    )


def _build_classification_runtime_context(
    *,
    auth_context: AuthContext,
    company_id: str,
) -> _ClassificationRuntimeContext:
    """构建本批 transaction 复用的分类上下文。"""

    category_rows, company_profile = list_active_pcg_categories(company_id)
    industry_type = str(company_profile["industry_type"]) if company_profile else "generic"
    rules, override_rows = list_active_keyword_rules()
    overrides_by_rule: dict[str, dict[str, dict[str, Any]]] = {}
    for override_row in override_rows:
        override_mapping = _mapping_to_dict(override_row)
        overrides_by_rule.setdefault(str(override_mapping["rule_id"]), {})[
            str(override_mapping["industry_type"])
        ] = override_mapping
    return _ClassificationRuntimeContext(
        industry_type=industry_type,
        candidate_categories=[_mapping_to_dict(row) for row in category_rows],
        sorted_rules=_sort_rules_for_industry(
            [_mapping_to_dict(row) for row in rules],
            overrides_by_rule=overrides_by_rule,
            industry_type=industry_type,
        ),
        overrides_by_rule=overrides_by_rule,
        memory_scope=build_runtime_memory_scope(auth_context),
    )


def _run_reconciliation_stage(
    *,
    auth_context: AuthContext,
    company_id: str,
    transaction_id: str,
) -> dict[str, object]:
    """执行 transaction 粒度的自动对账，并返回结构化调试结果。"""

    try:
        response = run_reconciliation_matching(
            auth_context=auth_context,
            request=MatchInvoiceRequestContract(
                company_id=company_id,
                transaction_id=transaction_id,
                batch_mode=False,
            ),
        )
    except HTTPException as exc:
        current_transaction = _load_transaction_or_raise(
            company_id=company_id,
            transaction_id=transaction_id,
        )
        return {
            "attempted": True,
            "stage_status": "blocked",
            "transaction_reconciliation_status": _nullable_str(
                current_transaction.get("reconciliation_status")
            )
            or "pending",
            "confirmed_allocation_count": len(
                list_confirmed_allocations_for_transaction(company_id, transaction_id)
            ),
            "matched_count": 0,
            "unmatched_count": 0,
            "items": [],
            "reason_codes": _http_detail_to_reason_codes(exc.detail),
        }

    refreshed_transaction = _load_transaction_or_raise(
        company_id=company_id,
        transaction_id=transaction_id,
    )
    return {
        "attempted": True,
        "stage_status": "succeeded",
        "transaction_reconciliation_status": _nullable_str(
            refreshed_transaction.get("reconciliation_status")
        )
        or "pending",
        "confirmed_allocation_count": len(
            list_confirmed_allocations_for_transaction(company_id, transaction_id)
        ),
        "matched_count": response.matched_count,
        "unmatched_count": response.unmatched_count,
        "items": [
            {
                "approval_ticket_id": item.approval_ticket_id,
                "invoice_id": item.invoice_id,
                "transaction_id": item.transaction_id,
                "allocation_group_id": item.allocation_group_id,
                "match_status": item.match_status,
                "reconciliation_status": item.reconciliation_status.value,
                "score": item.score,
                "allocation_status": (
                    item.allocation_status.value if item.allocation_status is not None else None
                ),
                "policy_warning": item.policy_warning,
            }
            for item in response.items
        ],
        "reason_codes": [],
    }


def _run_classification_stage(
    *,
    auth_context: AuthContext,
    company_id: str,
    transaction_row: RowMapping,
    runtime_context: _ClassificationRuntimeContext,
    force_rebuild: bool,
) -> dict[str, object]:
    """执行或保留单笔 transaction 的分类结果。"""

    transaction_mapping = _mapping_to_dict(transaction_row)
    transaction_id = str(transaction_mapping["id"])
    existing_classification = _load_classification_row(
        company_id=company_id,
        transaction_id=transaction_id,
    )
    if (
        existing_classification is not None
        and not force_rebuild
        and str(existing_classification["classification_status"])
        not in {
            ClassificationStatus.PENDING.value,
            ClassificationStatus.CLASSIFICATION_FAILED.value,
        }
    ):
        # 中文注释：调试入口默认复用已经落到正式表的稳定分类结果，
        # 这样重复调试 posting/reconciliation 时不会把既有 auto/manual 分类意外重刷。
        # 只有“待人工处理/分类失败”或显式 `force_rebuild` 时，才重新跑分类决策。
        return _build_classification_stage_payload(
            classification_row=existing_classification,
            transaction_row=transaction_mapping,
            preserved_manual_result=(
                existing_classification.get("source")
                == ClassificationSource.MANUAL_CORRECTION.value
            ),
            reason_codes=[
                "manual_classification_preserved"
                if existing_classification.get("source")
                == ClassificationSource.MANUAL_CORRECTION.value
                else "existing_classification_reused"
            ],
            attempted=False,
            stage_status="skipped",
        )

    classification_payload = _classify_transaction(
        auth_context=auth_context,
        company_id=company_id,
        transaction_row=transaction_mapping,
        industry_type=runtime_context.industry_type,
        memory_scope=runtime_context.memory_scope,
        candidate_categories=runtime_context.candidate_categories,
        rules=runtime_context.sorted_rules,
        overrides_by_rule=runtime_context.overrides_by_rule,
    )
    with get_engine().begin() as connection:
        classification_row = upsert_classification(
            connection,
            company_id=company_id,
            transaction_id=transaction_id,
            invoice_id=cast_str_or_none(classification_payload.get("invoice_id")),
            pcg_code=cast_str_or_none(classification_payload.get("pcg_code")),
            pcg_name_fr=cast_str_or_none(classification_payload.get("pcg_name_fr")),
            pcg_name_en=cast_str_or_none(classification_payload.get("pcg_name_en")),
            classification_status=str(classification_payload["classification_status"]),
            reconciliation_status=cast_str_or_none(
                classification_payload.get("reconciliation_status")
            ),
            confidence=cast_float_or_none(classification_payload.get("confidence")),
            source=cast_str_or_none(classification_payload.get("source")),
            reasoning=cast_str_or_none(classification_payload.get("reasoning")),
            matched_rule_id=cast_str_or_none(
                classification_payload.get("matched_rule_id")
            ),
            industry_type=runtime_context.industry_type,
            created_by="system",
        )
    reason_codes = _merge_reason_codes(
        [],
        classification_payload.get("additional_reason_codes"),
    )
    return _build_classification_stage_payload(
        classification_row=classification_row,
        transaction_row=transaction_mapping,
        preserved_manual_result=False,
        reason_codes=reason_codes,
        attempted=True,
        stage_status="succeeded",
    )


def _build_classification_stage_payload(
    *,
    classification_row: Mapping[str, Any],
    transaction_row: Mapping[str, Any],
    preserved_manual_result: bool,
    reason_codes: list[str],
    attempted: bool,
    stage_status: str,
) -> dict[str, object]:
    """把分类真相与 readiness 结果整理成调试返回。"""

    readiness_status, readiness_reason_codes = evaluate_accounting_event_readiness(
        company_id=str(classification_row["company_id"]),
        transaction_id=str(classification_row["transaction_id"]),
        pcg_code=_nullable_str(classification_row.get("pcg_code")),
        classification_status=str(classification_row["classification_status"]),
        reconciliation_status=_nullable_str(transaction_row.get("reconciliation_status")),
    )
    merged_reason_codes = _merge_reason_codes(readiness_reason_codes, reason_codes)
    return {
        "attempted": attempted,
        "stage_status": stage_status,
        "classification_status": str(classification_row["classification_status"]),
        "pcg_code": _nullable_str(classification_row.get("pcg_code")),
        "confidence": _nullable_float(classification_row.get("confidence")),
        "source": _nullable_str(classification_row.get("source")),
        "reasoning": _nullable_str(classification_row.get("reasoning")),
        "accounting_event_readiness_status": readiness_status.value,
        "reason_codes": merged_reason_codes,
        "preserved_manual_result": preserved_manual_result,
    }


def _run_posting_prepare_stage(
    *,
    auth_context: AuthContext,
    company_id: str,
    transaction_id: str,
    force_rebuild: bool,
) -> dict[str, object]:
    """执行 posting prepare，并把 skipped reason 收敛成结构化阶段结果。"""

    prepared = handle_prepare_posting(
        auth_context=auth_context,
        request=PostingPrepareRequestContract(
            company_id=company_id,
            transaction_id=transaction_id,
            force_rebuild=force_rebuild,
        ),
    )
    return {
        "attempted": True,
        "stage_status": "blocked" if prepared.skipped_reason_codes else "prepared",
        "posting_status": (
            prepared.posting_status.value if prepared.posting_status is not None else None
        ),
        "posting_link_id": prepared.posting_link_id,
        "prepared_event_ids": [event.event_id for event in prepared.prepared_events],
        "skipped_reason_codes": list(prepared.skipped_reason_codes),
    }


def _run_posting_run_stage(
    *,
    auth_context: AuthContext,
    company_id: str,
    transaction_id: str,
    posting_mode: PostingMode,
    force_rebuild: bool,
    prepare_stage: Mapping[str, Any],
) -> dict[str, object] | None:
    """根据 `posting_mode` 决定是否执行正式 posting。"""

    if posting_mode != "run":
        return None
    if prepare_stage["stage_status"] != "prepared":
        return {
            "attempted": False,
            "stage_status": "blocked",
            "posting_status": None,
            "event_ids": [],
            "posted_entry_ids": [],
            "skipped_reason_codes": list(prepare_stage["skipped_reason_codes"]),
        }
    try:
        posted = handle_run_posting(
            auth_context=auth_context,
            request=PostingRunRequestContract(
                company_id=company_id,
                transaction_id=transaction_id,
                force_rebuild=force_rebuild,
            ),
        )
    except HTTPException as exc:
        return {
            "attempted": True,
            "stage_status": "blocked",
            "posting_status": None,
            "event_ids": [],
            "posted_entry_ids": [],
            "skipped_reason_codes": _http_detail_to_reason_codes(exc.detail),
        }
    return {
        "attempted": True,
        "stage_status": "posted",
        "posting_status": posted.posting_status,
        "event_ids": list(posted.event_ids),
        "posted_entry_ids": list(posted.posted_entry_ids),
        "skipped_reason_codes": list(posted.skipped_reason_codes),
    }


def _run_approval_posting_prepare_stage(
    *,
    auth_context: AuthContext,
    company_id: str,
    approval_ticket_id: str,
    force_rebuild: bool,
) -> dict[str, object]:
    """执行审批单维度 posting prepare。

    中文说明：
    未匹配银行流水的 approved 审批单会在正式 prepare 里走 recognition-only；
    已完成 allocation 的审批单则会同时准备 recognition 与 settlement。debug
    入口只把这两种结果统一折叠成阶段响应，方便逐条观察应收/应付未清项的形成。
    """

    try:
        prepared = handle_prepare_posting(
            auth_context=auth_context,
            request=PostingPrepareRequestContract(
                company_id=company_id,
                approval_ticket_id=approval_ticket_id,
                force_rebuild=force_rebuild,
            ),
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            raise
        return {
            "attempted": True,
            "stage_status": "blocked",
            "posting_status": None,
            "posting_link_id": None,
            "prepared_event_ids": [],
            "skipped_reason_codes": _http_detail_to_reason_codes(exc.detail),
        }
    return {
        "attempted": True,
        "stage_status": "blocked" if prepared.skipped_reason_codes else "prepared",
        "posting_status": (
            prepared.posting_status.value if prepared.posting_status is not None else None
        ),
        "posting_link_id": prepared.posting_link_id,
        "prepared_event_ids": [event.event_id for event in prepared.prepared_events],
        "skipped_reason_codes": list(prepared.skipped_reason_codes),
    }


def _run_approval_posting_run_stage(
    *,
    auth_context: AuthContext,
    company_id: str,
    approval_ticket_id: str,
    posting_mode: PostingMode,
    force_rebuild: bool,
    prepare_stage: Mapping[str, Any],
) -> dict[str, object] | None:
    """根据请求模式决定是否正式写入审批单确认分录。"""

    if posting_mode != "run":
        return None
    if prepare_stage["stage_status"] != "prepared":
        return {
            "attempted": False,
            "stage_status": "blocked",
            "posting_status": None,
            "event_ids": [],
            "posted_entry_ids": [],
            "skipped_reason_codes": list(prepare_stage["skipped_reason_codes"]),
        }
    try:
        posted = handle_run_posting(
            auth_context=auth_context,
            request=PostingRunRequestContract(
                company_id=company_id,
                approval_ticket_id=approval_ticket_id,
                force_rebuild=force_rebuild,
            ),
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_404_NOT_FOUND:
            raise
        return {
            "attempted": True,
            "stage_status": "blocked",
            "posting_status": None,
            "event_ids": [],
            "posted_entry_ids": [],
            "skipped_reason_codes": _http_detail_to_reason_codes(exc.detail),
        }
    return {
        "attempted": True,
        "stage_status": "posted",
        "posting_status": posted.posting_status,
        "event_ids": list(posted.event_ids),
        "posted_entry_ids": list(posted.posted_entry_ids),
        "skipped_reason_codes": list(posted.skipped_reason_codes),
    }


def _resolve_pipeline_status(
    *,
    posting_mode: PostingMode,
    prepare_stage: Mapping[str, Any],
    run_stage: Mapping[str, Any] | None,
) -> str:
    """把 prepare/run 结果收敛成 transaction 粒度的总状态。"""

    if posting_mode == "run":
        if run_stage is not None and run_stage["stage_status"] == "posted":
            return "posted"
        return "blocked"
    if prepare_stage["stage_status"] == "prepared":
        return "prepared"
    return "blocked"


def _load_transaction_or_raise(*, company_id: str, transaction_id: str) -> RowMapping:
    """读取 transaction 主记录；缺失时直接中断当前请求。"""

    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(transactions).where(
                    transactions.c.company_id == company_id,
                    transactions.c.id == transaction_id,
                )
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="transaction not found")
    return row


def _load_classification_row(
    *,
    company_id: str,
    transaction_id: str,
) -> RowMapping | None:
    """读取 transaction 当前最新分类结果。"""

    with get_engine().begin() as connection:
        return (
            connection.execute(
                select(classifications).where(
                    classifications.c.company_id == company_id,
                    classifications.c.transaction_id == transaction_id,
                )
            )
            .mappings()
            .one_or_none()
        )


def _http_detail_to_reason_codes(detail: object) -> list[str]:
    """把 HTTPException detail 收敛成统一的 reason code 列表。"""

    if isinstance(detail, Mapping):
        raw_reason_codes = detail.get("reason_codes")
        if isinstance(raw_reason_codes, Sequence) and not isinstance(raw_reason_codes, str):
            return [str(item) for item in raw_reason_codes]
        message = detail.get("message")
        if message is not None:
            return [str(message)]
    if detail is None:
        return []
    return [str(detail)]


def cast_str_or_none(value: object) -> str | None:
    """把可空对象稳定转换成字符串或空值。"""

    return None if value is None else str(value)


def cast_float_or_none(value: object) -> float | None:
    """把可空对象稳定转换成浮点数或空值。"""

    return None if value is None else float(value)
