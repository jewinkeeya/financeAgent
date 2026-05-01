from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Lock
from unittest.mock import patch

import pytest

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.memory.config import MemorySettings
from keeya_api.memory.files import ensure_memory_workspace
from keeya_api.memory.recall import recall_topics
from keeya_api.memory.rule_topics import find_active_rule_topic
from keeya_api.memory.scope import MemoryScope, build_memory_scope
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
from keeya_worker.runtime.memory import (
    MemorySchedulerLoopResult,
    MemorySchedulerResult,
    MemorySchedulerSweepResult,
    discover_active_company_ids,
    run_memory_scheduler_loop,
    run_memory_scheduler_sweep,
    tick_memory_scheduler,
)
from keeya_worker.runtime.memory import (
    main as memory_runtime_main,
)


def _build_auth_context(
    *,
    actor_id: str = "user_owner_1",
    company_id: str = "company_demo",
    session_raw: str = "local:desktop:user_owner_1",
) -> AuthContext:
    return AuthContext(
        user_id=actor_id,
        actor_id=actor_id,
        actor_type=ActorType.USER,
        company_id=company_id,
        role=AppRole.OWNER,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query", "memory.rule_write"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier(session_raw, Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _write_rule_topic(
    path: Path,
    *,
    slug: str,
    counterparty_normalized: str,
    pcg_code: str,
    updated_at: str,
) -> None:
    path.write_text(
        "\n".join(
            [
                "---",
                f"name: {slug}",
                f"description: {counterparty_normalized} defaults to PCG {pcg_code}",
                "type: rule",
                "company_id: company_demo",
                "status: active",
                "source: manual_library",
                "source_channel: desktop",
                f"counterparty_normalized: {counterparty_normalized}",
                "industry_type: service",
                f"pcg_code: {pcg_code}",
                "apply_to_future: true",
                "confidence: 1",
                "hit_count: 0",
                "created_at: 2026-04-14T08:00:00Z",
                f"updated_at: {updated_at}",
                "tags:",
                "  - rule",
                "  - amazon",
                "---",
                "",
                f"Rule: classify `{counterparty_normalized}` as `{pcg_code}`.",
                "",
            ]
        ),
        encoding="utf-8",
    )


def test_tick_memory_scheduler_consumes_interval_and_updates_bookkeeping(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_tick_memory_scheduler_consumes_interval_and_updates_bookkeeping
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    settings = MemorySettings(
        root=tmp_path,
        scheduler_interval_minutes=10,
        min_hours_since_last_consolidation=1,
        min_touched_sessions=1,
        company_scan_throttle_minutes=1,
    )
    now = datetime(2026, 4, 14, 12, 0, tzinfo=UTC)

    first_result = tick_memory_scheduler(scope, settings=settings, now=now)
    second_result = tick_memory_scheduler(
        scope,
        settings=settings,
        now=now + timedelta(minutes=5),
    )

    assert first_result.run_status == "completed"
    assert first_result.executed is True
    assert first_result.blocked_by is None
    assert first_result.bookkeeping_path.exists() is True
    assert second_result.run_status == "blocked"
    assert second_result.executed is False
    assert second_result.blocked_by == "scheduler_interval_gate"


def test_tick_memory_scheduler_rolls_back_lock_when_execution_fails(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_tick_memory_scheduler_rolls_back_lock_when_execution_fails
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    settings = MemorySettings(
        root=tmp_path,
        scheduler_interval_minutes=10,
        min_hours_since_last_consolidation=1,
        min_touched_sessions=1,
        company_scan_throttle_minutes=1,
    )
    now = datetime(2026, 4, 14, 12, 0, tzinfo=UTC) + timedelta(hours=2)
    lock_path = scope.company_root / ".consolidate-lock"

    with pytest.raises(RuntimeError, match="runner exploded"):
        tick_memory_scheduler(
            scope,
            settings=settings,
            now=now,
            consolidation_executor=lambda _: (_ for _ in ()).throw(RuntimeError("runner exploded")),
        )

    assert lock_path.exists() is False


def test_tick_memory_scheduler_keeps_lock_when_completed_write_fails(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_tick_memory_scheduler_keeps_lock_when_completed_write_fails
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    settings = MemorySettings(
        root=tmp_path,
        scheduler_interval_minutes=10,
        min_hours_since_last_consolidation=1,
        min_touched_sessions=1,
        company_scan_throttle_minutes=1,
    )
    now = datetime(2026, 4, 14, 12, 0, tzinfo=UTC)
    lock_path = scope.company_root / ".consolidate-lock"
    original_write = tick_memory_scheduler.__globals__["write_company_bookkeeping"]

    def _failing_write(*args: object, **kwargs: object) -> object:
        if kwargs.get("last_run_status") == "completed":
            raise OSError("disk full")
        return original_write(*args, **kwargs)

    with patch("keeya_worker.runtime.memory.write_company_bookkeeping", side_effect=_failing_write):
        with pytest.raises(OSError, match="disk full"):
            tick_memory_scheduler(
                scope,
                settings=settings,
                now=now,
                consolidation_executor=lambda _: "completed body",
            )

    assert lock_path.exists() is True


def test_tick_memory_scheduler_archives_duplicate_topics_and_refreshes_memory_index(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_tick_memory_scheduler_archives_duplicate_topics_and_refreshes_memory_index
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-amazon-ads-old.md",
        slug="rule-amazon-ads-old",
        counterparty_normalized="amazon ads europe",
        pcg_code="623400",
        updated_at="2026-04-14T09:00:00Z",
    )
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-amazon-ads-new.md",
        slug="rule-amazon-ads-new",
        counterparty_normalized="amazon ads europe",
        pcg_code="626000",
        updated_at="2026-04-14T10:00:00Z",
    )
    settings = MemorySettings(
        root=tmp_path,
        scheduler_interval_minutes=10,
        min_hours_since_last_consolidation=1,
        min_touched_sessions=1,
        company_scan_throttle_minutes=1,
    )

    result = tick_memory_scheduler(
        scope,
        settings=settings,
        now=datetime(2026, 4, 14, 12, 0, tzinfo=UTC),
    )

    assert result.run_status == "completed"
    assert result.executed is True
    lookup_hit = find_active_rule_topic(
        scope,
        counterparty_name="Amazon Ads Europe",
        industry_type="service",
    )
    assert lookup_hit is not None
    assert lookup_hit.slug == "rule-amazon-ads-new"
    recall_hits = recall_topics(
        scope,
        query="How should we classify recurring Amazon Ads Europe spend?",
        already_surfaced=set(),
        top_k=5,
    )
    assert [hit.slug for hit in recall_hits] == ["rule-amazon-ads-new"]
    old_contents = (scope.topics_root / "rules" / "rule-amazon-ads-old.md").read_text(
        encoding="utf-8"
    )
    assert "status: archived" in old_contents
    memory_index = (scope.company_root / "MEMORY.md").read_text(encoding="utf-8")
    rules_section = memory_index.split("## rules", maxsplit=1)[1].split("##", maxsplit=1)[0]
    assert "rule-amazon-ads-new.md" in memory_index
    assert "rule-amazon-ads-old.md" not in rules_section


def test_discover_active_company_ids_ignores_empty_hidden_and_dirty_directories(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_discover_active_company_ids_ignores_empty_hidden_and_dirty_directories
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    active_scope = build_memory_scope(
        _build_auth_context(company_id="company_active", session_raw="local:desktop:active"),
        root=tmp_path,
    )
    ensure_memory_workspace(active_scope)
    (tmp_path / "companies" / ".hidden-company").mkdir(parents=True)
    (tmp_path / "companies" / "company_empty").mkdir(parents=True)
    (tmp_path / "companies" / "company_dirty" / "sessions" / "desktop").mkdir(parents=True)
    (tmp_path / "companies" / "company_dirty" / "README.txt").write_text("", encoding="utf-8")

    assert discover_active_company_ids(tmp_path) == ("company_active",)


def test_run_memory_scheduler_sweep_processes_only_active_companies(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_run_memory_scheduler_sweep_processes_only_active_companies
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    first_scope = build_memory_scope(
        _build_auth_context(company_id="company_alpha", session_raw="local:desktop:alpha"),
        root=tmp_path,
    )
    second_scope = build_memory_scope(
        _build_auth_context(company_id="company_beta", session_raw="local:desktop:beta"),
        root=tmp_path,
    )
    ensure_memory_workspace(first_scope)
    ensure_memory_workspace(second_scope)
    (tmp_path / "companies" / "company_empty").mkdir(parents=True)
    settings = MemorySettings(
        root=tmp_path,
        scheduler_interval_minutes=10,
        min_hours_since_last_consolidation=1,
        min_touched_sessions=1,
        company_scan_throttle_minutes=1,
    )

    result = run_memory_scheduler_sweep(
        settings=settings,
        now=datetime(2026, 4, 14, 12, 0, tzinfo=UTC),
    )

    assert result.observed_company_ids == ("company_alpha", "company_beta")
    assert result.executed_companies == 2
    assert result.blocked_companies == 0
    assert result.failed_company_ids == ()
    assert {entry.company_id for entry in result.company_results} == {
        "company_alpha",
        "company_beta",
    }


def test_run_memory_scheduler_sweep_continues_after_single_company_failure(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_run_memory_scheduler_sweep_continues_after_single_company_failure
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    first_scope = build_memory_scope(
        _build_auth_context(company_id="company_alpha", session_raw="local:desktop:alpha"),
        root=tmp_path,
    )
    second_scope = build_memory_scope(
        _build_auth_context(company_id="company_beta", session_raw="local:desktop:beta"),
        root=tmp_path,
    )
    ensure_memory_workspace(first_scope)
    ensure_memory_workspace(second_scope)
    settings = MemorySettings(
        root=tmp_path,
        scheduler_interval_minutes=10,
        min_hours_since_last_consolidation=1,
        min_touched_sessions=1,
        company_scan_throttle_minutes=1,
    )
    original_tick = tick_memory_scheduler

    def _patched_tick(
        scope: MemoryScope,
        *,
        settings: MemorySettings,
        now: datetime | None = None,
        force: bool = False,
        consolidation_executor: object | None = None,
    ) -> MemorySchedulerResult:
        if scope.company_id == "company_alpha":
            raise RuntimeError("runner exploded")
        assert consolidation_executor is None or callable(consolidation_executor)
        return original_tick(
            scope,
            settings=settings,
            now=now,
            force=force,
            consolidation_executor=consolidation_executor,
        )

    with patch("keeya_worker.runtime.memory.tick_memory_scheduler", side_effect=_patched_tick):
        result = run_memory_scheduler_sweep(
            settings=settings,
            now=datetime(2026, 4, 14, 12, 0, tzinfo=UTC),
        )

    assert result.executed_companies == 1
    assert result.blocked_companies == 0
    assert result.failed_company_ids == ("company_alpha",)
    assert [entry.company_id for entry in result.company_results] == ["company_beta"]


def test_parallel_sweeps_execute_each_company_body_at_most_once(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parallel_sweeps_execute_each_company_body_at_most_once
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    first_scope = build_memory_scope(
        _build_auth_context(company_id="company_alpha", session_raw="local:desktop:alpha"),
        root=tmp_path,
    )
    second_scope = build_memory_scope(
        _build_auth_context(company_id="company_beta", session_raw="local:desktop:beta"),
        root=tmp_path,
    )
    ensure_memory_workspace(first_scope)
    ensure_memory_workspace(second_scope)
    settings = MemorySettings(
        root=tmp_path,
        scheduler_interval_minutes=10,
        min_hours_since_last_consolidation=1,
        min_touched_sessions=1,
        company_scan_throttle_minutes=1,
    )
    now = datetime(2026, 4, 14, 12, 0, tzinfo=UTC)
    barrier = Barrier(2)
    consolidation_counts: Counter[str] = Counter()
    count_lock = Lock()

    def _counting_executor(scope: MemoryScope) -> str:
        company_id = scope.company_id
        with count_lock:
            consolidation_counts[company_id] += 1
        return f"completed {company_id}"

    def _run_sweep() -> MemorySchedulerSweepResult:
        barrier.wait()
        return run_memory_scheduler_sweep(
            settings=settings,
            now=now,
            consolidation_executor=_counting_executor,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: _run_sweep(), range(2)))

    assert consolidation_counts == Counter({"company_alpha": 1, "company_beta": 1})
    assert sum(result.executed_companies for result in results) == 2
    assert sum(result.blocked_companies for result in results) == 2


def test_run_memory_scheduler_loop_uses_interval_and_max_cycles() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_memory_scheduler_loop_uses_interval_and_max_cycles
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    settings = MemorySettings(root=Path("/tmp"), scheduler_interval_minutes=10)
    sleep_calls: list[float] = []
    first_sweep = MemorySchedulerSweepResult(
        run_started_at=datetime(2026, 4, 14, 12, 0, tzinfo=UTC),
        observed_company_ids=("company_alpha",),
        company_results=(),
        executed_companies=1,
        blocked_companies=0,
        failed_company_ids=(),
    )
    second_sweep = MemorySchedulerSweepResult(
        run_started_at=datetime(2026, 4, 14, 12, 10, tzinfo=UTC),
        observed_company_ids=("company_alpha", "company_beta"),
        company_results=(),
        executed_companies=1,
        blocked_companies=1,
        failed_company_ids=("company_beta",),
    )

    with patch(
        "keeya_worker.runtime.memory.run_memory_scheduler_sweep",
        side_effect=[first_sweep, second_sweep],
    ) as sweep_mock:
        result = run_memory_scheduler_loop(
            settings=settings,
            max_cycles=2,
            sleep_fn=lambda seconds: sleep_calls.append(seconds),
        )

    assert isinstance(result, MemorySchedulerLoopResult)
    assert result.cycles_completed == 2
    assert result.total_observed_companies == 3
    assert result.total_executed_companies == 2
    assert result.total_blocked_companies == 1
    assert result.total_failed_companies == 1
    assert result.last_sweep == second_sweep
    assert sleep_calls == [600.0]
    assert sweep_mock.call_count == 2


def test_memory_scheduler_cli_run_once_prints_summary_and_returns_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_scheduler_cli_run_once_prints_summary_and_returns_zero
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(
        _build_auth_context(company_id="company_alpha", session_raw="local:desktop:alpha"),
        root=tmp_path,
    )
    ensure_memory_workspace(scope)
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))
    monkeypatch.setenv("KEEYA_MEMORY_MIN_TOUCHED_SESSIONS", "1")

    exit_code = memory_runtime_main(["run-once"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "observed_companies=1" in captured.out
    assert "executed_companies=1" in captured.out
    assert captured.err == ""


def test_memory_scheduler_cli_serve_one_cycle_prints_loop_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_scheduler_cli_serve_one_cycle_prints_loop_summary
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(
        _build_auth_context(company_id="company_alpha", session_raw="local:desktop:alpha"),
        root=tmp_path,
    )
    ensure_memory_workspace(scope)
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))
    monkeypatch.setenv("KEEYA_MEMORY_MIN_TOUCHED_SESSIONS", "1")

    exit_code = memory_runtime_main(["serve", "--max-cycles", "1"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "cycles_completed=1" in captured.out
    assert "total_executed_companies=1" in captured.out
    assert captured.err == ""
