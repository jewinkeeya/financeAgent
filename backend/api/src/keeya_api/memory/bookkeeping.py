"""Wave C memory 运行元数据 bookkeeping 工具。

本模块负责维护 company 级 runtime bookkeeping 文件，用于记录 housekeeping
扫描与最近一次 consolidation 的运行元数据。该文件属于 operational metadata，
不是业务真相源，也不参与 topic 正文存储。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class CompanyMemoryBookkeeping:
    """企业 memory 运行时持久化的维护元数据。"""

    bookkeeping_path: Path
    last_scanned_at: datetime | None = None
    last_consolidated_at: datetime | None = None
    last_run_status: str | None = None
    last_blocked_by: str | None = None
    last_summary: str | None = None
    updated_at: datetime | None = None

    @property
    def exists(self) -> bool:
        return self.bookkeeping_path.exists()


def resolve_bookkeeping_path(company_root: Path) -> Path:
    """返回企业级 bookkeeping 文件路径。"""

    return company_root / ".memory-housekeeping.json"


def read_company_bookkeeping(company_root: Path) -> CompanyMemoryBookkeeping:
    """读取 bookkeeping 元数据，不可用时回退到空状态。"""

    bookkeeping_path = resolve_bookkeeping_path(company_root)
    if not bookkeeping_path.exists():
        return CompanyMemoryBookkeeping(bookkeeping_path=bookkeeping_path)

    try:
        payload = json.loads(bookkeeping_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return CompanyMemoryBookkeeping(bookkeeping_path=bookkeeping_path)

    return CompanyMemoryBookkeeping(
        bookkeeping_path=bookkeeping_path,
        last_scanned_at=_parse_datetime(payload.get("last_scanned_at")),
        last_consolidated_at=_parse_datetime(payload.get("last_consolidated_at")),
        last_run_status=_parse_optional_string(payload.get("last_run_status")),
        last_blocked_by=_parse_optional_string(payload.get("last_blocked_by")),
        last_summary=_parse_optional_string(payload.get("last_summary")),
        updated_at=_parse_datetime(payload.get("updated_at")),
    )


def write_company_bookkeeping(
    company_root: Path,
    *,
    last_scanned_at: datetime | None,
    last_consolidated_at: datetime | None,
    last_run_status: str | None,
    last_blocked_by: str | None,
    last_summary: str | None,
    updated_at: datetime | None = None,
) -> CompanyMemoryBookkeeping:
    """以原子方式持久化企业级 runtime 元数据。"""

    bookkeeping_path = resolve_bookkeeping_path(company_root)
    bookkeeping_path.parent.mkdir(parents=True, exist_ok=True)
    effective_updated_at = updated_at or datetime.now(UTC)
    payload = {
        "last_blocked_by": last_blocked_by,
        "last_consolidated_at": _serialize_datetime(last_consolidated_at),
        "last_run_status": last_run_status,
        "last_scanned_at": _serialize_datetime(last_scanned_at),
        "last_summary": last_summary,
        "updated_at": _serialize_datetime(effective_updated_at),
    }
    temp_path = bookkeeping_path.with_name(
        f"{bookkeeping_path.name}.{uuid4().hex}.tmp"
    )
    temp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temp_path.replace(bookkeeping_path)
    return read_company_bookkeeping(company_root)


def _parse_datetime(raw_value: object) -> datetime | None:
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    try:
        return datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _parse_optional_string(raw_value: object) -> str | None:
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    return raw_value


def _serialize_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC).isoformat().replace("+00:00", "Z")
