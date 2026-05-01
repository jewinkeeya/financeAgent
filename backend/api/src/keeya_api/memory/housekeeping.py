"""Wave C memory housekeeping 与 consolidation 门控工具。

本模块负责企业级 consolidation 的准入门控与锁文件回滚，确保多个执行单元
不会并发触发同一公司的 consolidation 流程，并落实 PRD 中的低成本 gate、
company lock 与失败回滚语义。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from keeya_api.memory.config import MemorySettings
from keeya_api.memory.scope import MemoryScope


@dataclass(frozen=True, slots=True)
class CompanyConsolidationDecision:
    """评估 company consolidation 是否允许继续后的决策结果。"""

    allowed: bool
    blocked_by: str | None
    lock_path: Path | None
    prior_lock_mtime: float | None
    prior_lock_contents: str | None = None


def evaluate_company_consolidation_gate(
    scope: MemoryScope,
    *,
    settings: MemorySettings,
    now: datetime,
    last_consolidated_at: datetime | None,
    last_scanned_at: datetime | None,
    touched_sessions_since_last: int,
) -> CompanyConsolidationDecision:
    """评估当前企业是否允许启动一次 consolidation。

    Args:
        scope: 当前企业 memory scope。
        settings: consolidation 门控配置。
        now: 当前逻辑时间。
        last_consolidated_at: 上次 consolidation 完成时间。
        last_scanned_at: 上次扫描企业 memory 的时间。
        touched_sessions_since_last: 自上次 consolidation 以来被触达的 session 数。

    Returns:
        是否允许执行，以及阻塞原因或锁文件信息。
    """

    # 按 PRD 要求采用“便宜优先”的门控顺序，
    # 只有前面的轻量条件都满足后，才去尝试获取企业级锁文件。
    if not settings.enabled or not settings.consolidation_enabled:
        return CompanyConsolidationDecision(
            allowed=False,
            blocked_by="feature_disabled",
            lock_path=None,
            prior_lock_mtime=None,
        )
    if last_consolidated_at is not None and (
        now - last_consolidated_at
    ) < timedelta(hours=settings.min_hours_since_last_consolidation):
        return CompanyConsolidationDecision(
            allowed=False,
            blocked_by="time_gate",
            lock_path=None,
            prior_lock_mtime=None,
        )
    if last_scanned_at is not None and (
        now - last_scanned_at
    ) < timedelta(minutes=settings.company_scan_throttle_minutes):
        return CompanyConsolidationDecision(
            allowed=False,
            blocked_by="scan_throttle_gate",
            lock_path=None,
            prior_lock_mtime=None,
        )
    if touched_sessions_since_last < settings.min_touched_sessions:
        return CompanyConsolidationDecision(
            allowed=False,
            blocked_by="session_gate",
            lock_path=None,
            prior_lock_mtime=None,
        )

    return _try_acquire_company_lock(
        scope.company_root / ".consolidate-lock",
        now=now,
        stale_after=timedelta(hours=settings.lock_stale_hours),
    )


def rollback_company_consolidation_lock(
    lock_path: Path | None,
    prior_lock_mtime: float | None,
    prior_lock_contents: str | None = None,
) -> None:
    """把 consolidation 锁文件回滚到获取前观察到的状态。"""

    if lock_path is None:
        return
    if prior_lock_mtime is None:
        if lock_path.exists():
            lock_path.unlink()
        return

    restored_contents = prior_lock_contents
    if restored_contents is None:
        restored_contents = _restore_lock_contents(
            lock_path,
            prior_lock_mtime=prior_lock_mtime,
        )

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(restored_contents, encoding="utf-8")
    os.utime(lock_path, (prior_lock_mtime, prior_lock_mtime))


def _try_acquire_company_lock(
    lock_path: Path,
    *,
    now: datetime,
    stale_after: timedelta,
) -> CompanyConsolidationDecision:
    """尝试获取企业级 consolidation 锁文件。"""

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    prior_lock_mtime: float | None = None
    prior_lock_contents: str | None = None

    while True:
        try:
            file_descriptor = os.open(
                lock_path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o644,
            )
        except FileExistsError:
            try:
                current_stat = lock_path.stat()
            except FileNotFoundError:
                continue

            age_seconds = _resolve_lock_age_seconds(
                lock_path,
                now=now,
                fallback_mtime=current_stat.st_mtime,
                file_size=current_stat.st_size,
            )
            if age_seconds < stale_after.total_seconds():
                # company lock 只要还没过 stale 窗口，就必须 fail-closed。
                # 这里宁可阻塞本轮 consolidation，也不能让两个 worker 同时进入同一企业的
                # topic 维护流程，避免 MEMORY.md 与 topic 文件互相覆盖。
                return CompanyConsolidationDecision(
                    allowed=False,
                    blocked_by="lock_gate",
                    lock_path=lock_path,
                    prior_lock_mtime=current_stat.st_mtime,
                    prior_lock_contents=None,
                )

            prior_lock_mtime = current_stat.st_mtime
            prior_lock_contents = _read_lock_contents(lock_path)
            try:
                os.unlink(lock_path)
            except FileNotFoundError:
                continue
            continue

        with os.fdopen(file_descriptor, "w", encoding="utf-8") as handle:
            handle.write(
                f"holder=wave-c-memory-substrate\nacquired_at={now.isoformat()}\n",
            )
        os.utime(lock_path, (now.timestamp(), now.timestamp()))
        return CompanyConsolidationDecision(
            allowed=True,
            blocked_by=None,
            lock_path=lock_path,
            prior_lock_mtime=prior_lock_mtime,
            prior_lock_contents=prior_lock_contents,
        )


def _resolve_lock_age_seconds(
    lock_path: Path,
    *,
    now: datetime,
    fallback_mtime: float,
    file_size: int,
) -> float:
    """结合 stale-file 保护规则，计算锁文件的有效年龄。"""

    # 刚创建的锁文件在 mtime 被显式写成逻辑时间前，不能被另一线程误判为 stale。
    if file_size == 0:
        return 0.0
    try:
        contents = lock_path.read_text(encoding="utf-8")
    except OSError:
        return max(0.0, now.timestamp() - fallback_mtime)

    for line in contents.splitlines():
        if not line.startswith("acquired_at="):
            continue
        raw_value = line.removeprefix("acquired_at=").strip()
        try:
            acquired_at = datetime.fromisoformat(raw_value)
        except ValueError:
            break
        return max(0.0, (now - acquired_at).total_seconds())

    return max(0.0, now.timestamp() - fallback_mtime)


def _read_lock_contents(lock_path: Path) -> str | None:
    """读取锁文件内容；无法读取时返回 `None`。"""

    try:
        return lock_path.read_text(encoding="utf-8")
    except OSError:
        return None


def _restore_lock_contents(
    lock_path: Path,
    *,
    prior_lock_mtime: float,
) -> str:
    """重建锁文件内容，确保回滚后仍保留原始获取时间。"""

    restored_acquired_at = datetime.fromtimestamp(
        prior_lock_mtime,
        tz=UTC,
    ).isoformat()
    current_contents = _read_lock_contents(lock_path)
    if current_contents is None:
        return f"acquired_at={restored_acquired_at}\n"

    restored_lines: list[str] = []
    replaced_acquired_at = False
    for line in current_contents.splitlines():
        if line.startswith("acquired_at="):
            restored_lines.append(f"acquired_at={restored_acquired_at}")
            replaced_acquired_at = True
            continue
        restored_lines.append(line)

    if not replaced_acquired_at:
        restored_lines.append(f"acquired_at={restored_acquired_at}")
    return "\n".join(restored_lines).rstrip("\n") + "\n"
