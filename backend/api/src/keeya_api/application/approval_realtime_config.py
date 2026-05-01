"""审批实时事件运行期开关。"""

from __future__ import annotations

from collections.abc import Mapping
from os import environ

APPROVAL_EVENTS_ENABLED_ENV = "KEEYA_APPROVAL_EVENTS_ENABLED"


def approval_events_enabled(env: Mapping[str, str] | None = None) -> bool:
    """判断后端是否允许审批 WebSocket 连接。"""

    source = environ if env is None else env
    raw_value = (source.get(APPROVAL_EVENTS_ENABLED_ENV) or "").strip().casefold()
    # 默认关闭。只有显式写成 true / 1 / yes / on 时才开启，避免缺配置的环境
    # 意外启动实时通道并重新影响审批详情首屏性能。
    return raw_value in {"1", "true", "yes", "on"}


__all__ = ["APPROVAL_EVENTS_ENABLED_ENV", "approval_events_enabled"]
