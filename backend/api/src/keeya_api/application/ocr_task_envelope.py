from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from keeya_api.application.ocr_runtime import OcrRuntimeOperation
from keeya_domain import RequestSource, SourceChannel

OCR_BUSINESS_REF_TYPE = "source_file"
_REQUEST_SOURCE_BY_SOURCE_CHANNEL = {
    SourceChannel.DESKTOP: RequestSource.PAGE_ACTION,
    SourceChannel.TEAM_BOT: RequestSource.BOT_CARD,
    SourceChannel.SHARE: RequestSource.WEBHOOK,
    SourceChannel.SYSTEM: RequestSource.SCHEDULER,
}


@dataclass(frozen=True, slots=True)
class OcrTaskEnvelope:
    job_id: str
    business_ref_type: str
    business_ref_id: str
    request_source: RequestSource
    operation: str
    created_at: str
    occurred_at: str

    def to_metadata(self) -> dict[str, str]:
        return {
            "job_id": self.job_id,
            "business_ref_type": self.business_ref_type,
            "business_ref_id": self.business_ref_id,
            "request_source": self.request_source.value,
            "operation": self.operation,
            "created_at": self.created_at,
            "occurred_at": self.occurred_at,
        }


def build_ocr_task_envelope(
    *,
    business_ref_id: str,
    source_channel: str | SourceChannel,
    operation: OcrRuntimeOperation,
    job_id: str | None = None,
    created_at: str | None = None,
    occurred_at: str | None = None,
) -> OcrTaskEnvelope:
    timestamp = occurred_at or created_at or _utc_now_isoformat()
    return OcrTaskEnvelope(
        job_id=job_id or str(uuid4()),
        business_ref_type=OCR_BUSINESS_REF_TYPE,
        business_ref_id=business_ref_id,
        request_source=_resolve_request_source(source_channel),
        operation=operation,
        created_at=created_at or timestamp,
        occurred_at=occurred_at or timestamp,
    )


def _utc_now_isoformat() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _resolve_request_source(source_channel: str | SourceChannel) -> RequestSource:
    return _REQUEST_SOURCE_BY_SOURCE_CHANNEL[SourceChannel(source_channel)]
