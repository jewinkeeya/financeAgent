from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class AttachmentIntakeContext:
    """从 CopilotKit 附件 metadata 恢复的 SourceFile/任务受理引用。"""

    auto_dispatch_skipped_reason: str | None
    auto_dispatched_job: dict[str, str] | None
    source_file_id: str | None
