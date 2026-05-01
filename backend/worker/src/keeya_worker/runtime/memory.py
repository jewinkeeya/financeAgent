"""Wave C memory maintenance tick 与 resident loop 运行时工具。"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

from keeya_api.memory.bookkeeping import (
    CompanyMemoryBookkeeping,
    read_company_bookkeeping,
    write_company_bookkeeping,
)
from keeya_api.memory.config import MemorySettings, load_memory_settings
from keeya_api.memory.consolidation import consolidate_company_memory
from keeya_api.memory.housekeeping import (
    evaluate_company_consolidation_gate,
    rollback_company_consolidation_lock,
)
from keeya_api.memory.scope import MemoryScope, build_company_maintenance_scope

ConsolidationExecutor = Callable[[MemoryScope], str]
SleepFn = Callable[[float], None]
NowProvider = Callable[[], datetime]
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MemorySchedulerResult:
    """单个 company 级 maintenance tick 的可观测结果。"""

    company_id: str
    run_status: str
    executed: bool
    blocked_by: str | None
    touched_sessions_since_last: int
    bookkeeping_path: Path
    last_scanned_at: datetime | None
    last_consolidated_at: datetime | None
    summary: str | None


@dataclass(frozen=True, slots=True)
class MemorySchedulerSweepResult:
    """一次 resident sweep 跨多个 company 的可观测结果。"""

    run_started_at: datetime
    observed_company_ids: tuple[str, ...]
    company_results: tuple[MemorySchedulerResult, ...]
    executed_companies: int
    blocked_companies: int
    failed_company_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MemorySchedulerLoopResult:
    """resident memory scheduler loop 的聚合结果。"""

    cycles_completed: int
    total_observed_companies: int
    total_executed_companies: int
    total_blocked_companies: int
    total_failed_companies: int
    last_sweep: MemorySchedulerSweepResult | None


def tick_memory_scheduler(
    scope: MemoryScope,
    *,
    settings: MemorySettings,
    now: datetime | None = None,
    force: bool = False,
    consolidation_executor: ConsolidationExecutor | None = None,
) -> MemorySchedulerResult:
    """对给定企业 scope 执行一次 maintenance tick。"""

    effective_now = now or datetime.now(UTC)
    bookkeeping = read_company_bookkeeping(scope.company_root)
    touched_sessions = _count_touched_sessions_since(
        scope.company_root,
        since=bookkeeping.last_consolidated_at,
    )

    if not force and _is_scheduler_interval_blocked(
        bookkeeping,
        settings=settings,
        now=effective_now,
    ):
        return MemorySchedulerResult(
            company_id=scope.company_id,
            run_status="blocked",
            executed=False,
            blocked_by="scheduler_interval_gate",
            touched_sessions_since_last=touched_sessions,
            bookkeeping_path=bookkeeping.bookkeeping_path,
            last_scanned_at=bookkeeping.last_scanned_at,
            last_consolidated_at=bookkeeping.last_consolidated_at,
            summary=bookkeeping.last_summary,
        )

    decision = evaluate_company_consolidation_gate(
        scope,
        settings=settings,
        now=effective_now,
        last_consolidated_at=bookkeeping.last_consolidated_at,
        last_scanned_at=bookkeeping.last_scanned_at,
        touched_sessions_since_last=touched_sessions,
    )
    if not decision.allowed:
        updated_bookkeeping = write_company_bookkeeping(
            scope.company_root,
            last_scanned_at=effective_now,
            last_consolidated_at=bookkeeping.last_consolidated_at,
            last_run_status="blocked",
            last_blocked_by=decision.blocked_by,
            last_summary=f"blocked:{decision.blocked_by}",
            updated_at=effective_now,
        )
        return _build_result(
            scope=scope,
            bookkeeping=updated_bookkeeping,
            run_status="blocked",
            executed=False,
            blocked_by=decision.blocked_by,
            touched_sessions_since_last=touched_sessions,
        )

    # 默认执行真实 consolidation helper；测试才通过注入 executor 覆盖。
    # 这样 worker 的单次 tick 和 resident loop 都共享同一套整理语义。
    executor = consolidation_executor or consolidate_company_memory
    try:
        summary = executor(scope)
    except Exception:
        rollback_company_consolidation_lock(
            decision.lock_path,
            decision.prior_lock_mtime,
            decision.prior_lock_contents,
        )
        write_company_bookkeeping(
            scope.company_root,
            last_scanned_at=effective_now,
            last_consolidated_at=bookkeeping.last_consolidated_at,
            last_run_status="failed",
            last_blocked_by="execution_failed",
            last_summary="runner failed before consolidation completed",
            updated_at=effective_now,
        )
        raise

    try:
        # 成功路径必须先把 bookkeeping 落盘，再释放 company lock。
        # 否则 consolidation body 已经执行成功、但 bookkeeping 写失败时，下一轮
        # resident sweep 会立刻把同一 company 再跑一遍，形成“已执行但无记录”的
        # 重复处理窗口。这里改成 fail-closed：若持久化失败，锁保持到 stale recovery。
        updated_bookkeeping = write_company_bookkeeping(
            scope.company_root,
            last_scanned_at=effective_now,
            last_consolidated_at=effective_now,
            last_run_status="completed",
            last_blocked_by=None,
            last_summary=summary,
            updated_at=effective_now,
        )
    except Exception:
        raise
    _release_company_lock(decision.lock_path)
    return _build_result(
        scope=scope,
        bookkeeping=updated_bookkeeping,
        run_status="completed",
        executed=True,
        blocked_by=None,
        touched_sessions_since_last=touched_sessions,
    )


def is_memory_scheduler_due(
    bookkeeping: CompanyMemoryBookkeeping,
    *,
    settings: MemorySettings,
    now: datetime,
) -> bool:
    """判断当前时刻是否通过了 scheduler interval 门控。"""

    return not _is_scheduler_interval_blocked(bookkeeping, settings=settings, now=now)


def discover_active_company_ids(root: Path) -> tuple[str, ...]:
    """发现当前存在 session working set 活动的企业列表。

    resident sweep 只允许扫描已经生成过 session working set 的 company 目录。
    这样可以显式忽略空目录、隐藏目录和半初始化目录，避免把脏文件系统状态误当成
    有效租户去跑后台 housekeeping。
    """

    companies_root = root / "companies"
    if not companies_root.exists():
        return ()

    active_company_ids: list[str] = []
    for company_root in sorted(companies_root.iterdir()):
        if not _is_active_company_root(company_root):
            continue
        active_company_ids.append(company_root.name)
    return tuple(active_company_ids)


def run_memory_scheduler_sweep(
    *,
    settings: MemorySettings,
    now: datetime | None = None,
    force: bool = False,
    company_ids: Sequence[str] | None = None,
    consolidation_executor: ConsolidationExecutor | None = None,
) -> MemorySchedulerSweepResult:
    """对当前活跃企业执行一轮 resident scheduler sweep。"""

    effective_now = now or datetime.now(UTC)
    observed_company_ids = (
        tuple(company_ids)
        if company_ids is not None
        else discover_active_company_ids(settings.root)
    )
    company_results: list[MemorySchedulerResult] = []
    failed_company_ids: list[str] = []

    for company_id in observed_company_ids:
        scope = build_company_maintenance_scope(company_id, root=settings.root)
        try:
            result = tick_memory_scheduler(
                scope,
                settings=settings,
                now=effective_now,
                force=force,
                consolidation_executor=consolidation_executor,
            )
        except Exception:
            # resident sweep 的失败语义必须按 company 粒度隔离。
            # 单个 company 的 bookkeeping/lock/body 失败不应拖垮整轮 sweep，
            # 否则其它租户会因为一个坏目录或一次 IO 抖动而完全失去 housekeeping。
            logger.exception("memory scheduler sweep failed for company %s", company_id)
            failed_company_ids.append(company_id)
            continue
        company_results.append(result)

    return MemorySchedulerSweepResult(
        run_started_at=effective_now,
        observed_company_ids=observed_company_ids,
        company_results=tuple(company_results),
        executed_companies=sum(1 for result in company_results if result.executed),
        blocked_companies=sum(1 for result in company_results if not result.executed),
        failed_company_ids=tuple(failed_company_ids),
    )


def run_memory_scheduler_loop(
    *,
    settings: MemorySettings,
    stop_event: Event | None = None,
    max_cycles: int | None = None,
    force: bool = False,
    company_ids: Sequence[str] | None = None,
    sleep_fn: SleepFn | None = None,
    now_provider: NowProvider | None = None,
    consolidation_executor: ConsolidationExecutor | None = None,
) -> MemorySchedulerLoopResult:
    """运行 resident scheduler loop，并为测试保留可控的停止钩子。"""

    effective_sleep_fn = sleep_fn or time.sleep
    effective_now_provider = now_provider or _utcnow
    interval_seconds = float(settings.scheduler_interval_minutes * 60)
    cycles_completed = 0
    total_observed_companies = 0
    total_executed_companies = 0
    total_blocked_companies = 0
    total_failed_companies = 0
    last_sweep: MemorySchedulerSweepResult | None = None

    while True:
        if stop_event is not None and stop_event.is_set():
            break

        # worker resident loop 每一轮都重新做 company 发现与逐企业 tick，
        # 这样可以让新出现的 company 在下一轮自然纳入扫描，同时避免把上一轮的失败状态
        # 缓存在进程内长期复用。
        last_sweep = run_memory_scheduler_sweep(
            settings=settings,
            now=effective_now_provider(),
            force=force,
            company_ids=company_ids,
            consolidation_executor=consolidation_executor,
        )
        cycles_completed += 1
        total_observed_companies += len(last_sweep.observed_company_ids)
        total_executed_companies += last_sweep.executed_companies
        total_blocked_companies += last_sweep.blocked_companies
        total_failed_companies += len(last_sweep.failed_company_ids)

        if max_cycles is not None and cycles_completed >= max_cycles:
            break

        # 生产 loop 需要可被外部停止；测试里则需要可注入 sleep_fn，
        # 以便验证 interval 语义而不真正等待分钟级时间。
        if stop_event is not None:
            if stop_event.wait(interval_seconds):
                break
            continue
        effective_sleep_fn(interval_seconds)

    return MemorySchedulerLoopResult(
        cycles_completed=cycles_completed,
        total_observed_companies=total_observed_companies,
        total_executed_companies=total_executed_companies,
        total_blocked_companies=total_blocked_companies,
        total_failed_companies=total_failed_companies,
        last_sweep=last_sweep,
    )


def _build_result(
    *,
    scope: MemoryScope,
    bookkeeping: CompanyMemoryBookkeeping,
    run_status: str,
    executed: bool,
    blocked_by: str | None,
    touched_sessions_since_last: int,
) -> MemorySchedulerResult:
    return MemorySchedulerResult(
        company_id=scope.company_id,
        run_status=run_status,
        executed=executed,
        blocked_by=blocked_by,
        touched_sessions_since_last=touched_sessions_since_last,
        bookkeeping_path=bookkeeping.bookkeeping_path,
        last_scanned_at=bookkeeping.last_scanned_at,
        last_consolidated_at=bookkeeping.last_consolidated_at,
        summary=bookkeeping.last_summary,
    )


def _is_active_company_root(company_root: Path) -> bool:
    """判断 company 目录是否活跃到足以进入 resident sweep。"""

    if not company_root.is_dir():
        return False
    if company_root.name.startswith("."):
        return False
    return any(
        working_set_path.is_file()
        for working_set_path in (company_root / "sessions").glob("*/*/*.md")
    )


def _is_scheduler_interval_blocked(
    bookkeeping: CompanyMemoryBookkeeping,
    *,
    settings: MemorySettings,
    now: datetime,
) -> bool:
    if bookkeeping.last_scanned_at is None:
        return False
    return (now - bookkeeping.last_scanned_at) < timedelta(
        minutes=settings.scheduler_interval_minutes,
    )


def _count_touched_sessions_since(
    company_root: Path,
    *,
    since: datetime | None,
) -> int:
    sessions_root = company_root / "sessions"
    if not sessions_root.exists():
        return 0

    threshold = since.timestamp() if since is not None else None
    touched_sessions = 0
    for channel_root in sessions_root.iterdir():
        if not channel_root.is_dir():
            continue
        for session_root in channel_root.iterdir():
            if not session_root.is_dir():
                continue
            latest_mtime = _resolve_latest_working_set_mtime(session_root)
            if latest_mtime is None:
                continue
            if threshold is None or latest_mtime > threshold:
                touched_sessions += 1
    return touched_sessions


def _resolve_latest_working_set_mtime(session_root: Path) -> float | None:
    latest_mtime: float | None = None
    for working_set_path in session_root.glob("*.md"):
        file_mtime = working_set_path.stat().st_mtime
        if latest_mtime is None or file_mtime > latest_mtime:
            latest_mtime = file_mtime
    return latest_mtime


def _release_company_lock(lock_path: Path | None) -> None:
    if lock_path is None:
        return
    try:
        lock_path.unlink()
    except FileNotFoundError:
        pass


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Wave C memory scheduler runtime.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_once_parser = subparsers.add_parser(
        "run-once",
        help="Run exactly one resident memory scheduler sweep.",
    )
    run_once_parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass the scheduler interval gate for each company tick.",
    )
    run_once_parser.add_argument(
        "--company-id",
        action="append",
        dest="company_ids",
        help="Optional company id filter. Repeat to target multiple companies.",
    )

    serve_parser = subparsers.add_parser(
        "serve",
        help="Run the resident memory scheduler loop.",
    )
    serve_parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass the scheduler interval gate for each company tick.",
    )
    serve_parser.add_argument(
        "--company-id",
        action="append",
        dest="company_ids",
        help="Optional company id filter. Repeat to target multiple companies.",
    )
    serve_parser.add_argument(
        "--max-cycles",
        type=_parse_positive_int,
        default=None,
        help="Stop the resident loop after the given number of cycles.",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    settings = load_memory_settings()
    company_ids = _normalize_company_ids(getattr(args, "company_ids", None))

    if args.command == "run-once":
        sweep_result = run_memory_scheduler_sweep(
            settings=settings,
            force=bool(args.force),
            company_ids=company_ids,
        )
        _print_sweep_summary(sweep_result)
        return 1 if sweep_result.failed_company_ids else 0

    loop_result = run_memory_scheduler_loop(
        settings=settings,
        force=bool(args.force),
        company_ids=company_ids,
        max_cycles=args.max_cycles,
    )
    _print_loop_summary(loop_result)
    return 1 if loop_result.total_failed_companies > 0 else 0


def _normalize_company_ids(raw_value: Sequence[str] | None) -> tuple[str, ...] | None:
    if raw_value is None:
        return None
    normalized = tuple(company_id for company_id in raw_value if company_id.strip())
    return normalized or None


def _print_sweep_summary(result: MemorySchedulerSweepResult) -> None:
    print(f"observed_companies={len(result.observed_company_ids)}")
    print(f"executed_companies={result.executed_companies}")
    print(f"blocked_companies={result.blocked_companies}")
    print(f"failed_companies={len(result.failed_company_ids)}")
    if result.failed_company_ids:
        print(
            f"failed_company_ids={','.join(result.failed_company_ids)}",
            file=sys.stderr,
        )


def _print_loop_summary(result: MemorySchedulerLoopResult) -> None:
    print(f"cycles_completed={result.cycles_completed}")
    print(f"total_observed_companies={result.total_observed_companies}")
    print(f"total_executed_companies={result.total_executed_companies}")
    print(f"total_blocked_companies={result.total_blocked_companies}")
    print(f"total_failed_companies={result.total_failed_companies}")
    if result.last_sweep is not None and result.last_sweep.failed_company_ids:
        print(
            f"failed_company_ids={','.join(result.last_sweep.failed_company_ids)}",
            file=sys.stderr,
        )


def _parse_positive_int(raw_value: str) -> int:
    value = int(raw_value)
    if value < 1:
        raise argparse.ArgumentTypeError("value must be >= 1")
    return value


def _utcnow() -> datetime:
    return datetime.now(UTC)


if __name__ == "__main__":
    raise SystemExit(main())
