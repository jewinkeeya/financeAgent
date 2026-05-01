"""memory 运行时配置工具。

本模块负责从环境变量中恢复 Wave C memory 子系统的运行参数，并提供带
边界校验的配置对象，供 API 与 worker 共享同一套 scheduler / recall /
housekeeping 开关与阈值。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, Field

_DEFAULT_RUNTIME_MEMORY_ROOT = Path(".keeya-runtime") / "memory"


class MemorySettings(BaseModel):
    """带数值边界校验的标准化 memory 运行时配置。"""

    root: Path
    enabled: bool = True
    recall_enabled: bool = True
    consolidation_enabled: bool = True
    scheduler_interval_minutes: int = Field(default=10, ge=1)
    min_hours_since_last_consolidation: int = Field(default=24, ge=1)
    min_touched_sessions: int = Field(default=5, ge=1)
    company_scan_throttle_minutes: int = Field(default=10, ge=1)
    lock_stale_hours: int = Field(default=1, ge=1)


def load_memory_settings(
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> MemorySettings:
    """从环境变量与当前工作目录恢复 memory 配置。

    Args:
        env: 可选环境变量映射，便于测试注入。
        cwd: 可选工作目录，用于构造默认 runtime 根目录。

    Returns:
        经过默认值和边界校验的 `MemorySettings`。
    """

    runtime_env = os.environ if env is None else env
    base_dir = cwd or Path.cwd()
    raw_root = runtime_env.get("KEEYA_MEMORY_ROOT")
    root = Path(raw_root).expanduser() if raw_root else base_dir / _DEFAULT_RUNTIME_MEMORY_ROOT

    # 运行时默认写入独立目录，避免把仓库里的示例/研究文档误当成真实 memory。
    return MemorySettings(
        root=root,
        enabled=_parse_bool(runtime_env.get("KEEYA_MEMORY_ENABLED"), default=True),
        recall_enabled=_parse_bool(runtime_env.get("KEEYA_MEMORY_RECALL_ENABLED"), default=True),
        consolidation_enabled=_parse_bool(
            runtime_env.get("KEEYA_MEMORY_CONSOLIDATION_ENABLED"),
            default=True,
        ),
        scheduler_interval_minutes=_parse_int(
            runtime_env.get("KEEYA_MEMORY_SCHEDULER_INTERVAL_MINUTES"),
            default=10,
        ),
        min_hours_since_last_consolidation=_parse_int(
            runtime_env.get("KEEYA_MEMORY_MIN_HOURS_SINCE_LAST_CONSOLIDATION"),
            default=24,
        ),
        min_touched_sessions=_parse_int(
            runtime_env.get("KEEYA_MEMORY_MIN_TOUCHED_SESSIONS"),
            default=5,
        ),
        company_scan_throttle_minutes=_parse_int(
            runtime_env.get("KEEYA_MEMORY_COMPANY_SCAN_THROTTLE_MINUTES"),
            default=10,
        ),
        lock_stale_hours=_parse_int(
            runtime_env.get("KEEYA_MEMORY_LOCK_STALE_HOURS"),
            default=1,
        ),
    )


def _parse_bool(raw_value: str | None, *, default: bool) -> bool:
    """解析宽松格式的布尔型环境变量。"""

    if raw_value is None:
        return default
    return raw_value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw_value: str | None, *, default: int) -> int:
    """解析整型环境变量，缺失时回退到给定默认值。"""

    if raw_value is None:
        return default
    return int(raw_value.strip())
