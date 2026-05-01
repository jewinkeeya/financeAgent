from __future__ import annotations

# 银行流水任务通知写入保持原实现，只在拆分后提供明确的通知职责入口。
# 高层流程仍可逐步迁移到本模块，当前 re-export 不改变通知 dedupe 或 message_version。
from .storage import _insert_notification

__all__ = ["_insert_notification"]
