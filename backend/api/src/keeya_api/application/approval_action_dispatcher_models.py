from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class ReservedApprovalActionToken:
    """approval action token CAS 预占后的恢复/终结上下文。"""

    job_id: str
    job_item_id: str
    company_id: str
    job_type: str
    job_version: int
    job_task_state: str
    job_item_task_state: str
    action_token: str
    action_expires_at: datetime | None
    resume_target: str | None


__all__ = ["ReservedApprovalActionToken"]
