"""PRD09 人工分类修正服务。

本模块承接人工 PCG 修正、verifier gate 和 apply-to-future 规则写回。这里仍只
使用正式 transaction / PCG / company profile 数据，不从页面缓存或聊天摘要推导分类真相。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, cast

from fastapi import HTTPException, status

from keeya_api.application.classification_detail_service import _nullable_str
from keeya_api.application.classification_rule_writeback import build_runtime_memory_scope
from keeya_api.application.reporting_classification_refresh_service import (
    refresh_reports_after_classification_fix,
)
from keeya_api.constants.classification import MANUAL_CORRECTION_CONFIDENCE
from keeya_api.infra.classification_store import (
    get_company_profile,
    get_pcg_category,
    get_transaction,
    upsert_classification,
)
from keeya_api.infra.database import get_engine
from keeya_api.memory.rule_topics import upsert_rule_topic
from keeya_api.memory.scope import MemoryScope
from keeya_api.utils.text import normalize_text
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ManualClassificationUpsertRequestContract,
    ManualClassificationUpsertResponseContract,
)
from keeya_domain import ActorType, AppRole, ClassificationSource, ClassificationStatus

logger = logging.getLogger(__name__)


def upsert_manual_classification(
    *,
    auth_context: AuthContext,
    transaction_id: str,
    request: ManualClassificationUpsertRequestContract,
) -> ManualClassificationUpsertResponseContract:
    """写入人工分类修正，并在允许时回写 apply-to-future 规则记忆。

    人工修正是 PRD09 的最终兜底入口：当自动分类低置信、失败，或财务认为现有结果
    不可靠时，必须通过这里显式确认 PCG。只有具备 `memory.rule_write` 权限时，才
    允许把本次人工判断沉淀成未来可复用的规则记忆，避免普通查看者隐式改写飞轮。
    """

    if not _is_manual_classification_actor_allowed(auth_context):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="manual classification requires finance or reviewer role",
        )
    if request.apply_to_future and "memory.rule_write" not in auth_context.allowed_actions:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="apply_to_future requires memory.rule_write action",
        )
    transaction_row = get_transaction(auth_context.company_id, transaction_id)
    if transaction_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="transaction not found")
    rule_topic_counterparty_name: str | None = None
    rule_topic_industry_type: str | None = None
    memory_scope: MemoryScope | None = None
    if request.apply_to_future:
        # 只有显式请求“未来同交易对手复用”时，才校验 counterparty 与 memory scope；
        # 否则本次修正仅影响当前交易，不自动扩散成规则。
        rule_topic_counterparty_name = _validate_apply_to_future_counterparty(
            cast(Mapping[str, Any], transaction_row)
        )
        company_profile = get_company_profile(auth_context.company_id)
        rule_topic_industry_type = (
            str(company_profile["industry_type"]) if company_profile else "generic"
        )
        memory_scope = build_runtime_memory_scope(auth_context)
    category_row = get_pcg_category(request.pcg_code)
    if category_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="pcg category not found")
    if not bool(category_row["allow_manual_classification"]):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="manual classification is not allowed for this pcg category",
        )
    # 中文注释：通过 facade 读取 verifier gate，保持历史 patch 路径兼容，
    # 同时避免 manual-fix 逻辑回流到 facade 文件。
    from keeya_api.application import classification as classification_facade

    verifier_gate = classification_facade.evaluate_sync_verifier_gate(
        module_hint="classification",
        operation="update_classification",
        prompt_id="reconciliation.update_classification",
        reason_codes=("manual_classification_verifier_gate",),
        runtime_context={
            "company_id": auth_context.company_id,
            "transaction_id": transaction_id,
            "actor_id": auth_context.actor_id,
        },
    )
    if not verifier_gate.allow_write:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "reason_code": "classification_verifier_blocked",
                "verifier_verdict": verifier_gate.verification_status.value,
                "verifier_reason_codes": list(verifier_gate.reason_codes),
                "human_review_required": verifier_gate.human_review_required,
                "degraded": verifier_gate.degraded,
                "provider_error_code": verifier_gate.provider_error_code,
            },
        )

    with get_engine().begin() as connection:
        try:
            record = upsert_classification(
                connection,
                company_id=auth_context.company_id,
                transaction_id=transaction_id,
                invoice_id=None,
                pcg_code=request.pcg_code,
                pcg_name_fr=_nullable_str(category_row.get("label_fr")),
                pcg_name_en=_nullable_str(category_row.get("label_en")),
                classification_status=ClassificationStatus.USER_CORRECTED.value,
                reconciliation_status=str(transaction_row["reconciliation_status"]),
                confidence=MANUAL_CORRECTION_CONFIDENCE,
                source=ClassificationSource.MANUAL_CORRECTION.value,
                reasoning=request.reasoning,
                matched_rule_id=None,
                industry_type=None,
                created_by=auth_context.actor_id,
            )
            if request.apply_to_future:
                upsert_rule_topic(
                    cast(MemoryScope, memory_scope),
                    counterparty_name=rule_topic_counterparty_name,
                    industry_type=rule_topic_industry_type,
                    pcg_code=request.pcg_code,
                    reasoning=request.reasoning,
                    actor_id=auth_context.actor_id,
                    source_channel=auth_context.channel.value,
                    confidence=MANUAL_CORRECTION_CONFIDENCE,
                    apply_to_future=True,
                    source=_resolve_rule_topic_source(auth_context),
                )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    refreshed_report_artifact_ids: list[str] = []
    try:
        # 分类修正主流程成功后，按 PRD 12 触发“受影响报表自动重算”。
        # 这里放在提交之后执行：即便重算失败，也不能回滚已确认的人工分类结果。
        refreshed_report_artifact_ids = refresh_reports_after_classification_fix(
            auth_context=auth_context,
            transaction_booked_at=transaction_row.get("booked_at"),
        )
    except Exception:
        logger.exception(
            "manual classification succeeded but report auto-refresh failed: transaction_id=%s",
            transaction_id,
        )

    return ManualClassificationUpsertResponseContract(
        transaction_id=transaction_id,
        pcg_code=request.pcg_code,
        classification_status=ClassificationStatus.USER_CORRECTED,
        source=ClassificationSource.MANUAL_CORRECTION,
        confidence=MANUAL_CORRECTION_CONFIDENCE,
        version_no=int(record["version_no"]),
        refreshed_report_artifact_ids=refreshed_report_artifact_ids,
    )


def _is_manual_classification_actor_allowed(auth_context: AuthContext) -> bool:
    """判断当前执行者是否具备人工分类修正的最小业务身份。"""

    if auth_context.role in {AppRole.FINANCE, AppRole.SYSTEM}:
        return True
    return (
        auth_context.role is AppRole.EXTERNAL_REVIEWER
        and auth_context.actor_type is ActorType.REVIEWER
        and auth_context.share_scope is not None
        and "classification.reclassify" in auth_context.allowed_actions
    )


def _resolve_rule_topic_source(auth_context: AuthContext) -> str:
    """为规则记忆写回选择 frontmatter `source` 字段。"""

    if auth_context.role is AppRole.SYSTEM:
        return "system"
    if auth_context.actor_type is ActorType.REVIEWER or auth_context.share_scope is not None:
        return "reviewer"
    return "user"


def _validate_apply_to_future_counterparty(transaction_row: Mapping[str, Any]) -> str:
    counterparty_name = _nullable_str(transaction_row.get("counterparty_name"))
    if normalize_text(counterparty_name):
        return cast(str, counterparty_name)
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="apply_to_future requires a transaction counterparty_name",
    )
