from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import (
    func,
    select,
)
from sqlalchemy.engine import Connection

from keeya_domain import (
    RequestSource,
)
from keeya_domain.shared import SourceChannel
from migrations.schema import (
    notifications,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    _REQUEST_SOURCE_BY_SOURCE_CHANNEL,
    BANK_STATEMENT_JOB_TYPE,
)


def _build_job_dedupe_key(source_file_id: str) -> str:
    return f"{BANK_STATEMENT_JOB_TYPE}:{source_file_id}"


def _build_checksum_job_dedupe_key(checksum: str) -> str:
    return f"{BANK_STATEMENT_JOB_TYPE}:checksum:{checksum}"


def _build_deeplink(job_id: str) -> str:
    return f"/tasks/{job_id}"


def _request_source_for_source_channel(source_channel: SourceChannel) -> RequestSource:
    return _REQUEST_SOURCE_BY_SOURCE_CHANNEL[source_channel]


def _latest_message_version(connection: Connection, job_id: str) -> int:
    current = connection.execute(
        select(func.max(notifications.c.message_version)).where(notifications.c.job_id == job_id)
    ).scalar_one()
    if current is None:
        return 1
    return int(current)


def _format_reason_codes(reason_codes: tuple[str, ...]) -> str | None:
    if not reason_codes:
        return None
    return ",".join(reason_codes)


def _mapping_value(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return {str(key): raw_value for key, raw_value in value.items()}
    return {}


def _json_mapping(value: Mapping[str, object] | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {str(key): raw_value for key, raw_value in value.items()}


def _optional_string(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_utc_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _isoformat(value: datetime | str) -> str:
    if isinstance(value, str):
        return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
