from typing import Literal, TypedDict

# FileResult 是批量链路共享的单文件投影，API 即时快照会出现 processing；
# 但 aggregate_batch 仍只负责终态聚合，遇到 processing 会显式拒绝，避免误报 completed。
BatchItemStatus = Literal["processing", "confirmed", "requires_user_action", "failed"]
BatchStatus = Literal["processing", "completed"]
BatchError = Literal["BATCH_SIZE_EXCEEDED"]
BatchItemFilter = Literal["failed", "requires_user_action", "abnormal"]

BATCH_SIZE_LIMIT = 20
BATCH_SIZE_EXCEEDED: BatchError = "BATCH_SIZE_EXCEEDED"


class FileResult(TypedDict):
    file_id: str
    status: BatchItemStatus
    next_action: str | None
    error_code: str | None


class BatchSummary(TypedDict):
    status: BatchStatus
    source_batch_id: str
    total_files: int
    auto_confirmed_count: int
    requires_user_action_count: int
    failed_count: int
    items: list[FileResult]


class TeamBotBatchView(TypedDict):
    total_files: int
    status: BatchStatus
    personal_failures: list[FileResult]


# Teams Bot compact 类型只允许承载“本人需要处理的单文件动作”，
# 不能复用 desktop full items，否则会把企业级批量异常工作台泄露给员工侧消息流。
class TeamBotPersonalAction(TypedDict):
    file_id: str
    job_id: str | None
    next_action: str | None
    error_code: str | None


class TeamBotCompactBatchView(TypedDict):
    view: Literal["team_bot_compact"]
    status: BatchStatus
    total_files: int
    summary_messages: list[str]
    personal_actions: list[TeamBotPersonalAction]
