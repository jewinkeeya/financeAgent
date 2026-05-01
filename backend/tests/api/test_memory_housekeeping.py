from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.memory.bookkeeping import (
    read_company_bookkeeping,
    write_company_bookkeeping,
)
from keeya_api.memory.config import MemorySettings
from keeya_api.memory.housekeeping import (
    evaluate_company_consolidation_gate,
    rollback_company_consolidation_lock,
)
from keeya_api.memory.scope import build_memory_scope
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)


def _build_auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_owner_1",
        actor_id="user_owner_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.OWNER,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:session-1", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def test_consolidation_gate_requires_all_non_lock_gates_before_acquiring_lock(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_consolidation_gate_requires_all_non_lock_gates_before_acquiring_lock
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    settings = MemorySettings(root=tmp_path)
    now = datetime(2026, 4, 14, 12, 0, tzinfo=UTC)

    disabled = evaluate_company_consolidation_gate(
        scope,
        settings=settings.model_copy(update={"enabled": False}),
        now=now,
        last_consolidated_at=now - timedelta(days=2),
        last_scanned_at=now - timedelta(minutes=20),
        touched_sessions_since_last=6,
    )
    too_soon = evaluate_company_consolidation_gate(
        scope,
        settings=settings,
        now=now,
        last_consolidated_at=now - timedelta(hours=1),
        last_scanned_at=now - timedelta(minutes=20),
        touched_sessions_since_last=6,
    )
    not_enough_sessions = evaluate_company_consolidation_gate(
        scope,
        settings=settings,
        now=now,
        last_consolidated_at=now - timedelta(days=2),
        last_scanned_at=now - timedelta(minutes=20),
        touched_sessions_since_last=2,
    )

    assert disabled.allowed is False
    assert disabled.blocked_by == "feature_disabled"
    assert too_soon.blocked_by == "time_gate"
    assert not_enough_sessions.blocked_by == "session_gate"


def test_consolidation_lock_can_be_acquired_then_recovered_when_stale(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_consolidation_lock_can_be_acquired_then_recovered_when_stale
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    settings = MemorySettings(root=tmp_path)
    first_now = datetime(2026, 4, 14, 12, 0, tzinfo=UTC)
    second_now = first_now + timedelta(minutes=20)
    stale_now = first_now + timedelta(hours=2)

    first = evaluate_company_consolidation_gate(
        scope,
        settings=settings,
        now=first_now,
        last_consolidated_at=first_now - timedelta(days=2),
        last_scanned_at=first_now - timedelta(minutes=20),
        touched_sessions_since_last=6,
    )
    second = evaluate_company_consolidation_gate(
        scope,
        settings=settings,
        now=second_now,
        last_consolidated_at=first_now - timedelta(days=2),
        last_scanned_at=second_now - timedelta(minutes=20),
        touched_sessions_since_last=6,
    )
    recovered = evaluate_company_consolidation_gate(
        scope,
        settings=settings,
        now=stale_now,
        last_consolidated_at=first_now - timedelta(days=2),
        last_scanned_at=stale_now - timedelta(minutes=20),
        touched_sessions_since_last=6,
    )

    assert first.allowed is True
    assert first.lock_path is not None
    assert sorted(path.name for path in scope.company_root.iterdir()) == [".consolidate-lock"]
    assert second.allowed is False
    assert second.blocked_by == "lock_gate"
    assert recovered.allowed is True

    rollback_company_consolidation_lock(first.lock_path, first.prior_lock_mtime)
    assert first.lock_path.exists() is False


def test_stale_lock_rollback_allows_immediate_retry_after_takeover(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_stale_lock_rollback_allows_immediate_retry_after_takeover
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    settings = MemorySettings(root=tmp_path)
    retry_now = datetime(2026, 4, 14, 12, 0, tzinfo=UTC)
    stale_lock_time = retry_now - timedelta(hours=3)
    lock_path = scope.company_root / ".consolidate-lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        "holder=old-worker\nacquired_at=2026-04-14T09:00:00+00:00\n",
        encoding="utf-8",
    )
    lock_timestamp = stale_lock_time.timestamp()
    os.utime(lock_path, (lock_timestamp, lock_timestamp))

    recovered = evaluate_company_consolidation_gate(
        scope,
        settings=settings,
        now=retry_now,
        last_consolidated_at=retry_now - timedelta(days=2),
        last_scanned_at=retry_now - timedelta(minutes=20),
        touched_sessions_since_last=6,
    )

    assert recovered.allowed is True
    assert recovered.lock_path is not None
    assert recovered.prior_lock_contents == (
        "holder=old-worker\nacquired_at=2026-04-14T09:00:00+00:00\n"
    )

    rollback_company_consolidation_lock(
        recovered.lock_path,
        recovered.prior_lock_mtime,
        recovered.prior_lock_contents,
    )
    assert lock_path.read_text(encoding="utf-8") == (
        "holder=old-worker\nacquired_at=2026-04-14T09:00:00+00:00\n"
    )

    retried = evaluate_company_consolidation_gate(
        scope,
        settings=settings,
        now=retry_now,
        last_consolidated_at=retry_now - timedelta(days=2),
        last_scanned_at=retry_now - timedelta(minutes=20),
        touched_sessions_since_last=6,
    )

    assert retried.allowed is True


def test_consolidation_lock_allows_only_one_parallel_winner(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_consolidation_lock_allows_only_one_parallel_winner
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    settings = MemorySettings(root=tmp_path)
    now = datetime(2026, 4, 14, 12, 0, tzinfo=UTC)
    barrier = Barrier(2)

    def _attempt() -> bool:
        barrier.wait()
        decision = evaluate_company_consolidation_gate(
            scope,
            settings=settings,
            now=now,
            last_consolidated_at=now - timedelta(days=2),
            last_scanned_at=now - timedelta(minutes=20),
            touched_sessions_since_last=6,
        )
        return decision.allowed

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: _attempt(), range(2)))

    assert results.count(True) == 1
    assert results.count(False) == 1


def test_bookkeeping_writes_use_distinct_temp_files_under_parallel_updates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bookkeeping_writes_use_distinct_temp_files_under_parallel_updates
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    company_root = tmp_path / "memory" / "companies" / "company_demo"
    barrier = Barrier(2)
    original_replace = Path.replace

    def _delayed_replace(self: Path, target: Path) -> Path:
        if self.name.startswith(".memory-housekeeping.json"):
            barrier.wait(timeout=5)
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", _delayed_replace)

    def _write(summary: str) -> str:
        bookkeeping = write_company_bookkeeping(
            company_root,
            last_scanned_at=datetime(2026, 4, 14, 12, 0, tzinfo=UTC),
            last_consolidated_at=None,
            last_run_status="completed",
            last_blocked_by=None,
            last_summary=summary,
            updated_at=datetime(2026, 4, 14, 12, 0, tzinfo=UTC),
        )
        return bookkeeping.last_summary or ""

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(_write, ("runner-a", "runner-b")))

    persisted = read_company_bookkeeping(company_root)
    assert sorted(results) == ["runner-a", "runner-b"]
    assert persisted.last_summary in {"runner-a", "runner-b"}
