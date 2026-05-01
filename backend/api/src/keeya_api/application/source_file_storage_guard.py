from __future__ import annotations

from dataclasses import dataclass
from http import HTTPStatus
from typing import Literal

from keeya_api.infra.source_file_store import (
    SourceFileRecord,
    SourceFileStorageMissingError,
    head_object,
)

STORAGE_OBJECT_MISSING = "STORAGE_OBJECT_MISSING"
STORAGE_OBJECT_INTEGRITY_MISMATCH = "SOURCE_FILE_STORED_CHECKSUM_MISMATCH"
STORAGE_BLOCKER_SURFACE = "storage"
STORAGE_RECOMMENDED_ACTION = "retry_after_fix"
STORAGE_REQUIRED_ACTION_TYPE = "upload_missing_file"


class SourceFileStorageIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class SourceFileStorageReuseBlocker:
    probe_status: Literal["missing", "permission_denied"]
    reason_code: str
    status_code: int
    details: dict[str, object]


def reusable_storage_blocker(record: SourceFileRecord) -> SourceFileStorageReuseBlocker | None:
    """判断已有 source_file 是否允许被 checksum 幂等复用。

    中文注释：该 helper 只做 storage metadata 级探测。缺失或权限不可读是用户可恢复
    的“历史原件失效”分支；size 不一致是完整性异常，不能伪装成可重传的 missing。
    """

    try:
        object_head = head_object(record)
    except PermissionError:
        return _missing_blocker(record, probe_status="permission_denied")
    except SourceFileStorageMissingError:
        return _missing_blocker(record, probe_status="missing")

    if not object_head.exists:
        return _missing_blocker(record, probe_status="missing")
    if object_head.size_bytes is not None and object_head.size_bytes != record.file_size:
        raise SourceFileStorageIntegrityError("source file storage size does not match metadata")
    return None


def _missing_blocker(
    record: SourceFileRecord,
    *,
    probe_status: Literal["missing", "permission_denied"],
) -> SourceFileStorageReuseBlocker:
    return SourceFileStorageReuseBlocker(
        probe_status=probe_status,
        reason_code=STORAGE_OBJECT_MISSING,
        status_code=int(HTTPStatus.CONFLICT),
        details={
            "recoverable": True,
            "required_action_type": STORAGE_REQUIRED_ACTION_TYPE,
            "blocker_surface": STORAGE_BLOCKER_SURFACE,
            "recommended_action": STORAGE_RECOMMENDED_ACTION,
            "blocked_source_file_id": record.source_file_id,
            "checksum": record.checksum,
            "message": "historical storage object is unavailable; please reupload the file",
        },
    )
