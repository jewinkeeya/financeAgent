from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.engine import Connection

from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_domain import BusinessState, ShellState
from migrations.schema import work_items

from .summary_utils import _build_formal_result
from .value_helpers import _build_deeplink

VERIFIER_BLOCKER_SURFACE = "verifier"
VERIFIER_RECOMMENDED_ACTION = "contact_admin"
VERIFIER_NEXT_ACTION = "open_task_detail"
VERIFIER_FORMAL_RESULT_STATUS = "blocked_by_verifier"


@dataclass(frozen=True, slots=True)
class VerifierBlockedJobContext:
    company_id: str
    job_id: str
    source_file_id: str
    initiator_id: str | None


@dataclass(frozen=True, slots=True)
class TokenlessVerifierWorkItemResult:
    work_item_id: str
    pending_link: str


def verifier_block_reason_code(decision: SyncVerifierGateDecision) -> str:
    """返回 Verifier 阻断的主结构化原因。"""

    # AI 编辑注释：provider/config 不可用必须优先成为 reason_code，
    # 否则 Checker PASS/WARN 的种子 reason 会误导 Main Chat 以为业务资料本身缺失。
    if decision.provider_error_code:
        return decision.provider_error_code
    if decision.reason_codes:
        return str(decision.reason_codes[0])
    return "verifier_gate_blocked"


def verifier_block_reason_message(decision: SyncVerifierGateDecision) -> str:
    """返回不会暗示补上传文件的 Verifier 阻断摘要。"""

    summary = decision.evidence.get("summary")
    if isinstance(summary, str) and summary.strip():
        return summary
    if decision.provider_error_code:
        return (
            "Verifier unavailable; configure or restore Verifier before writing "
            "bank statement transactions."
        )
    return "Verifier blocked bank statement persistence; open task detail for review."


def build_verifier_block_details(
    *,
    context: VerifierBlockedJobContext,
    decision: SyncVerifierGateDecision,
    reason_code: str,
    reason_message: str,
) -> dict[str, object]:
    """构造 job_check_results / jobs.failure_reason 共用的低敏阻断事实。"""

    # AI 编辑注释：这份 details 是 Pending、Main Chat 和可观测指标共同读取的
    # 结构化事实源。这里显式写入 business_result_generated=false 和 tokenless
    # next_action，避免读取端从 requires_user_action 推断成“需要补文件”。
    return {
        "source_file_id": context.source_file_id,
        "job_id": context.job_id,
        "blocker_surface": VERIFIER_BLOCKER_SURFACE,
        "recommended_action": VERIFIER_RECOMMENDED_ACTION,
        "reason_code": reason_code,
        "reason_message": reason_message,
        "required_action_type": None,
        "next_action": VERIFIER_NEXT_ACTION,
        "business_result_generated": False,
        "provider_error_code": decision.provider_error_code,
        "degraded": decision.degraded,
        "human_review_required": decision.human_review_required,
        "verifier_verdict": decision.verification_status.value,
        "verifier_reason_codes": [str(code) for code in decision.reason_codes],
        "verifier_evidence": dict(decision.evidence),
    }


def verifier_block_failure_reason(details: dict[str, object]) -> str:
    """把 Verifier 阻断事实写入 jobs.failure_reason。"""

    # AI 编辑注释：failure_reason 当前是 Text，没有 migration 空间新增列；
    # 因此只序列化已经白名单化的 details，不把聊天文本或原始 provider payload
    # 写进 jobs，保证恢复链路和 Pending 投影读取同一份结构化原因。
    return json.dumps(
        details,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def build_blocked_verifier_formal_result(reason_code: str) -> dict[str, object]:
    """构造“已解析但未形成正式业务结果”的 formal_result。"""

    # AI 编辑注释：Verifier 阻断发生在候选解析之后、正式 transactions 写入之前。
    # formal_result 必须保留可审计状态，同时明确没有 transaction_ids，
    # 防止下游把候选记录误当作已经入账的正式结果。
    formal_result = _build_formal_result(
        status=VERIFIER_FORMAL_RESULT_STATUS,
        action_type=None,
        resolution_outcome=None,
        transaction_ids=[],
        persisted_at=None,
        persisted_by=None,
        resolution_payload=None,
        reason_code=reason_code,
        action_token=None,
    )
    formal_result["business_result_generated"] = False
    return formal_result


def upsert_tokenless_verifier_work_item(
    connection: Connection,
    *,
    context: VerifierBlockedJobContext,
    reason_message: str,
    assignee_role: str,
    now: datetime,
) -> TokenlessVerifierWorkItemResult:
    """创建或重开 Verifier 阻断对应的 tokenless Pending work_item。"""

    # AI 编辑注释：work_items.required_action_type 允许为 NULL，本分支正是利用
    # 这个既有 schema 表达“需要人看详情或管理员处理配置，但没有一次性动作”。
    # 不复用通用 create_from_blocked_job，是因为那个入口强制写入动作 enum。
    existing = connection.execute(
        select(work_items).where(work_items.c.job_id == context.job_id)
    ).mappings().one_or_none()
    work_item_id = str(existing["id"]) if existing is not None else str(uuid4())
    pending_link = _build_deeplink(context.job_id)
    values = {
        "company_id": context.company_id,
        "job_id": context.job_id,
        "object_type": "bank_statement_candidate",
        "object_id": context.source_file_id,
        "shell_state": ShellState.INBOX.value,
        "business_state": BusinessState.PENDING_FINANCE_REVIEW.value,
        "required_action_type": None,
        "assignee_user_id": context.initiator_id,
        "assignee_role": assignee_role,
        "summary": reason_message,
        "deeplink_url": pending_link,
        "deadline_at": None,
        "closed_at": None,
        "updated_at": now,
    }
    if existing is None:
        connection.execute(
            work_items.insert().values(id=work_item_id, created_at=now, **values)
        )
    else:
        connection.execute(
            update(work_items).where(work_items.c.id == work_item_id).values(**values)
        )
    return TokenlessVerifierWorkItemResult(
        work_item_id=work_item_id,
        pending_link=pending_link,
    )
