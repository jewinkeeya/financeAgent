"""总账控制层辅助服务。

当前控制层只落最小可用基础能力：
1. 规范化 `accounting_periods`，并在写账前校验期间是否可写；
2. 记录最小 close/reopen 审计痕迹；
3. 为一次 posting run 生成 batch 锚点；
4. 向 reporting 暴露 strict/statutory 是否具备可信控制基础。

它不是完整月结/年结实现，但为 PRD16 里后续的 snapshot/close-run 扩展保留了稳定入口。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra import posting_store
from keeya_api.utils.posting import (
    build_stable_object_id,
    ensure_utc,
    fiscal_year_for_date,
    period_key_for_date,
)

_CLOSED_PERIOD_STATUSES = {"soft_closed", "hard_closed"}


@dataclass(frozen=True)
class LedgerControlReadiness:
    """描述当前控制层对不同报表口径的支持能力。"""

    supports_operating_fallback: bool
    supports_strict_reporting: bool
    supports_statutory_reporting: bool


def ensure_accounting_period(
    connection: Connection,
    *,
    company_id: str,
    accounting_date: datetime,
) -> RowMapping:
    """确保 posting 日期总能映射到一个 canonical period row。

    当前 control layer 只落最小自然月 period。
    这里选择“懒创建 open period”，是为了让现有 posting 主链在没有后台期间初始化流程时
    仍然可运行；但后续一旦引入更强的 close-run / snapshot 体系，period 仍然保持单一真相源，
    不需要再迁移调用方入口。
    """

    normalized_date = ensure_utc(accounting_date)
    period_key = period_key_for_date(normalized_date)
    existing = posting_store.get_accounting_period(
        connection,
        company_id=company_id,
        period_key=period_key,
    )
    if existing is not None:
        return existing

    return posting_store.upsert_accounting_period(
        connection,
        period_id=build_stable_object_id("period_", company_id, period_key),
        values={
            "company_id": company_id,
            "fiscal_year": fiscal_year_for_date(normalized_date),
            "period_key": period_key,
            "status": "open",
            # AI 编辑注释：真实 PostgreSQL DDL 已约束 `lock_version >= 1`。
            # period 懒创建必须从 1 起步，后续 close/reopen 再递增，避免首次 posting
            # 在 `accounting_periods_lock_version_check` 上失败。
            "lock_version": 1,
            "closed_by": None,
            "close_reason": None,
            "closed_at": None,
            "reopened_by": None,
            "reopen_reason": None,
            "reopened_at": None,
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        },
    )


def assert_period_open_for_posting(
    connection: Connection,
    *,
    company_id: str,
    accounting_date: datetime,
) -> RowMapping:
    """在真正写 journal 前做 authoritative period gate。

    controller 或 prepare 阶段可以提前给出更友好的错误，但真正能保证“已关闭期间绝不落账”的
    位置仍然必须是写路径事务边界。这里统一在 posting 写路径前再次校验，
    避免旁路调用或并发窗口把已关闭期间写穿。
    """

    period_row = ensure_accounting_period(
        connection,
        company_id=company_id,
        accounting_date=accounting_date,
    )
    if str(period_row["status"]) in _CLOSED_PERIOD_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="period_closed_for_posting",
        )
    return period_row


def close_accounting_period(
    connection: Connection,
    *,
    company_id: str,
    period_key: str,
    close_mode: str,
    actor_id: str,
    reason: str | None,
) -> RowMapping:
    """把 period 标记为关闭状态，并留下最小 actor/reason/version 审计痕迹。"""

    if close_mode not in _CLOSED_PERIOD_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid_close_mode",
        )
    period_row = _require_period_row(
        connection,
        company_id=company_id,
        period_key=period_key,
    )
    next_lock_version = int(period_row["lock_version"]) + 1
    return posting_store.upsert_accounting_period(
        connection,
        period_id=str(period_row["id"]),
        values={
            "company_id": company_id,
            "fiscal_year": int(period_row["fiscal_year"]),
            "period_key": period_key,
            "status": close_mode,
            "lock_version": next_lock_version,
            "closed_by": actor_id,
            "close_reason": reason,
            "closed_at": datetime.now(UTC),
            # 一旦 period 被重新关闭，当前 reopen 审计链就结束；
            # 这里显式清空 reopen 字段，避免下一次读取时把旧 reopen 信息误认为当前状态。
            "reopened_by": None,
            "reopen_reason": None,
            "reopened_at": None,
            "updated_at": datetime.now(UTC),
        },
    )


def reopen_accounting_period(
    connection: Connection,
    *,
    company_id: str,
    period_key: str,
    actor_id: str,
    reason: str | None,
) -> RowMapping:
    """把 period 从关闭状态恢复到可写状态。

    当前没有 `fiscal_close_runs`，因此 reopen 只能把状态切回 `reopened` 并递增 `lock_version`。
    这样后续接入真正的 close-run 版本链时，至少不会完全丢失 period 被重新打开过的事实。
    """

    period_row = _require_period_row(
        connection,
        company_id=company_id,
        period_key=period_key,
    )
    next_lock_version = int(period_row["lock_version"]) + 1
    return posting_store.upsert_accounting_period(
        connection,
        period_id=str(period_row["id"]),
        values={
            "company_id": company_id,
            "fiscal_year": int(period_row["fiscal_year"]),
            "period_key": period_key,
            "status": "reopened",
            "lock_version": next_lock_version,
            # close 与 reopen 分属两类动作：close 审计字段继续保留最近一次关闭事实，
            # reopen 则写入独立 reopened_* 字段，避免把“关闭人/关闭原因”和
            # “重新打开人/重新打开原因”混进同一组列里，导致单行 period 记录不可解释。
            "closed_by": period_row["closed_by"],
            "close_reason": period_row["close_reason"],
            "closed_at": period_row["closed_at"],
            "reopened_by": actor_id,
            "reopen_reason": reason,
            "reopened_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        },
    )


def create_posting_batch(
    connection: Connection,
    *,
    company_id: str,
    period_id: str,
    trigger_mode: str,
    source_event_ids: list[str],
    template_codes: list[str],
    actor_id: str | None = None,
) -> RowMapping:
    """为一次 posting run 生成最小 batch 锚点。

    当前 batch 只承担“把本次成功落账的 journal entry 与 posting run 绑定起来”的职责。
    我们故意不在这里实现复杂的 draft/failed 生命周期，因为当前 run 接口使用单事务提交：
    失败时整笔事务都会回滚，保留一条失败 batch 记录反而会制造半真半假的控制链。
    """

    created_at = datetime.now(UTC)
    batch_id = build_stable_object_id(
        "pbatch_",
        company_id,
        period_id,
        created_at.isoformat(),
        ",".join(source_event_ids),
    )
    return posting_store.insert_posting_batch(
        connection,
        values={
            "id": batch_id,
            "company_id": company_id,
            "period_id": period_id,
            "batch_code": batch_id,
            "trigger_mode": trigger_mode,
            "status": "posted",
            "source_event_ids_json": list(source_event_ids),
            "template_codes_json": list(template_codes),
            "created_by": actor_id,
            "created_at": created_at,
            "updated_at": created_at,
        },
    )


def describe_control_layer_readiness(
    *,
    report_family: str,
    strict_mode: bool,
) -> LedgerControlReadiness:
    """返回当前最小 control layer 对报表模式的支持边界。

    由于本轮明确 defer 了 `trial_balance_snapshots`，所以 strict/statutory 仍然不具备可信的
    冻结口径；这个 helper 的作用不是“开启”严格模式，而是把“不支持”变成集中、可复用的
    判断点，避免 reporting 各处继续自由 fallback。
    """

    supports_operating_fallback = report_family == "operating" and not strict_mode
    return LedgerControlReadiness(
        supports_operating_fallback=supports_operating_fallback,
        supports_strict_reporting=False,
        supports_statutory_reporting=False,
    )


def _require_period_row(
    connection: Connection,
    *,
    company_id: str,
    period_key: str,
) -> RowMapping:
    period_row = posting_store.get_accounting_period(
        connection,
        company_id=company_id,
        period_key=period_key,
    )
    if period_row is not None:
        return period_row

    fiscal_year = _fiscal_year_from_period_key(period_key)
    return posting_store.upsert_accounting_period(
        connection,
        period_id=build_stable_object_id("period_", company_id, period_key),
        values={
            "company_id": company_id,
            "fiscal_year": fiscal_year,
            "period_key": period_key,
            "status": "open",
            # AI 编辑注释：手工 close/reopen 入口在找不到 period 时也会懒创建；
            # 这里必须和 ensure_accounting_period 保持同一版本基线，不能重新引入 0。
            "lock_version": 1,
            "closed_by": None,
            "close_reason": None,
            "closed_at": None,
            "reopened_by": None,
            "reopen_reason": None,
            "reopened_at": None,
            "created_at": datetime.now(UTC),
            "updated_at": datetime.now(UTC),
        },
    )


def _fiscal_year_from_period_key(period_key: str) -> int:
    try:
        return int(period_key.split("-", 1)[0])
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid_period_key",
        ) from exc
