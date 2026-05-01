from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DispatchDecision:
    """上传完成后的派单决策。

    该 dataclass 只描述“下一步应尝试提交哪类长任务”，不代表 OCR 或
    银行流水解析已经成功。`needs_clarification` 用于让 router 返回可恢复的跳过原因，
    避免把 source_file 上传事实和后续业务处理结果混在一起。
    """

    dispatch_kind: str
    job_type: str | None
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """自动派单结果或跳过原因。

    `job_id/job_type/task_state` 来自既有 submit API 或同文件 active job。
    `skipped_reason_code` 只用于“没有派单”的可解释状态，不承载业务解析失败细节。
    """

    job_id: str | None = None
    job_type: str | None = None
    task_state: str | None = None
    skipped_reason_code: str | None = None
