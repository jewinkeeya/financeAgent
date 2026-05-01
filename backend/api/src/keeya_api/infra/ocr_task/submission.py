from __future__ import annotations

from keeya_api.infra.database import get_engine
from keeya_domain import (
    SourceChannel,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .checksum_guard import (
    _ensure_source_file_exists,
)
from .models import (
    OcrJobRecord,
)
from .submission_core import (
    _create_or_reuse_ocr_submission_in_connection,
)
from .value_helpers import (
    _utc_now,
)


def create_ocr_submission(
    *,
    company_id: str,
    source_file_id: str,
    source_channel: SourceChannel,
    initiator_id: str,
    source_file_owner_id: str | None = None,
) -> OcrJobRecord:
    engine = get_engine()
    with engine.begin() as connection:
        _ensure_source_file_exists(connection, company_id=company_id, source_file_id=source_file_id)
        # 普通 OCR 提交与员工补传 replacement 共用同一个
        # connection-scoped 创建 helper。这里仍由外层持有事务，且显式打开
        # checksum active dedupe，保证拆分后不回退到 source_file_id 级幂等。
        return _create_or_reuse_ocr_submission_in_connection(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
            source_channel=source_channel,
            initiator_id=initiator_id,
            source_file_owner_id=source_file_owner_id,
            reuse_checksum_candidates=True,
            now=_utc_now(),
        )
