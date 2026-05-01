from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select

from keeya_api.application.ledger_control import (
    assert_period_open_for_posting,
    close_accounting_period,
    create_posting_batch,
    ensure_accounting_period,
    reopen_accounting_period,
)
from migrations.schema import (
    accounting_periods,
    companies,
    metadata,
    posting_batches,
)


def _build_runtime_engine(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'ledger_control_runtime.db'}")
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert().values(
                id="company_demo",
                name="Demo Company",
            )
        )
    return engine


def test_ensure_accounting_period_lazily_creates_open_period(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_ensure_accounting_period_lazily_creates_open_period
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    engine = _build_runtime_engine(tmp_path)

    with engine.begin() as connection:
        period_row = ensure_accounting_period(
            connection,
            company_id="company_demo",
            accounting_date=datetime(2026, 4, 10, tzinfo=UTC),
        )

        stored_row = (
            connection.execute(
                select(accounting_periods).where(
                    accounting_periods.c.company_id == "company_demo",
                    accounting_periods.c.period_key == "2026-04",
                )
            )
            .mappings()
            .one()
        )

    assert period_row["period_key"] == "2026-04"
    assert period_row["status"] == "open"
    # AI 编辑注释：真实 PostgreSQL 约束要求 `lock_version >= 1`，
    # 因此懒创建 period 的初始版本必须从 1 开始，不能再用历史内存模型的 0。
    assert period_row["lock_version"] == 1
    assert stored_row["status"] == "open"
    assert stored_row["lock_version"] == 1


def test_closed_period_is_rejected_before_posting(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_closed_period_is_rejected_before_posting
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    engine = _build_runtime_engine(tmp_path)

    with engine.begin() as connection:
        ensure_accounting_period(
            connection,
            company_id="company_demo",
            accounting_date=datetime(2026, 4, 10, tzinfo=UTC),
        )
        close_accounting_period(
            connection,
            company_id="company_demo",
            period_key="2026-04",
            close_mode="hard_closed",
            actor_id="user_finance_1",
            reason="period close smoke",
        )

        with pytest.raises(HTTPException) as exc_info:
            assert_period_open_for_posting(
                connection,
                company_id="company_demo",
                accounting_date=datetime(2026, 4, 11, tzinfo=UTC),
            )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "period_closed_for_posting"


def test_reopened_period_becomes_writable_again(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_reopened_period_becomes_writable_again
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    engine = _build_runtime_engine(tmp_path)

    with engine.begin() as connection:
        ensure_accounting_period(
            connection,
            company_id="company_demo",
            accounting_date=datetime(2026, 4, 10, tzinfo=UTC),
        )
        closed_row = close_accounting_period(
            connection,
            company_id="company_demo",
            period_key="2026-04",
            close_mode="soft_closed",
            actor_id="user_finance_1",
            reason="temporary freeze",
        )
        reopened_row = reopen_accounting_period(
            connection,
            company_id="company_demo",
            period_key="2026-04",
            actor_id="user_owner_1",
            reason="allow catch-up posting",
        )

        assert_period_open_for_posting(
            connection,
            company_id="company_demo",
            accounting_date=datetime(2026, 4, 11, tzinfo=UTC),
        )

        stored_row = (
            connection.execute(
                select(accounting_periods).where(
                    accounting_periods.c.company_id == "company_demo",
                    accounting_periods.c.period_key == "2026-04",
                )
            )
            .mappings()
            .one()
        )

    assert reopened_row["status"] == "reopened"
    assert stored_row["status"] == "reopened"
    # AI 编辑注释：period 初始版本为 1，close 与 reopen 各递增一次；
    # 该断言同时守护真实库 `lock_version >= 1` 约束和乐观锁版本语义。
    assert stored_row["lock_version"] == 3
    # close 与 reopen 必须分别保留自己的最小审计语义：
    # close_* 继续描述最近一次关闭事实，reopen_* 记录重新打开动作，
    # 避免单行 period 同时混杂“关闭时间”和“重新打开人/原因”的矛盾状态。
    assert stored_row["closed_by"] == "user_finance_1"
    assert stored_row["close_reason"] == "temporary freeze"
    assert stored_row["closed_at"] == closed_row["closed_at"]
    assert stored_row["reopened_by"] == "user_owner_1"
    assert stored_row["reopen_reason"] == "allow catch-up posting"
    assert stored_row["reopened_at"] is not None


def test_create_posting_batch_persists_period_anchor(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_create_posting_batch_persists_period_anchor
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    engine = _build_runtime_engine(tmp_path)

    with engine.begin() as connection:
        period_row = ensure_accounting_period(
            connection,
            company_id="company_demo",
            accounting_date=datetime(2026, 4, 10, tzinfo=UTC),
        )
        batch_row = create_posting_batch(
            connection,
            company_id="company_demo",
            period_id=str(period_row["id"]),
            trigger_mode="manual",
            source_event_ids=["event_demo_1"],
            template_codes=["tpl_expense_recognition_v1"],
        )

        stored_row = (
            connection.execute(
                select(posting_batches).where(
                    posting_batches.c.id == batch_row["id"],
                )
            )
            .mappings()
            .one()
        )

    assert stored_row["period_id"] == period_row["id"]
    assert stored_row["status"] == "posted"
    assert stored_row["source_event_ids_json"] == ["event_demo_1"]
