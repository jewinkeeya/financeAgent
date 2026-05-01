from __future__ import annotations

# 通知相关 helper 当前仍由 storage/recovery 持有真实实现；本模块作为
# OCR task 子包的通知职责入口，供后续收束通知边界时迁移，不改变现有调用语义。
from .recovery import _notification_target_for_job
from .storage import _insert_notification

__all__ = ["_insert_notification", "_notification_target_for_job"]
