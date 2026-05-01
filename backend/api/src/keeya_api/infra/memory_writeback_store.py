"""OCR / bank checker memory topic 写回 store。

本模块只负责 approved memory writeback 的文件级落盘：校验 company scope、
approval/audit、topic payload，生成稳定 signature hash，并把 topic Markdown 写入
企业 memory 目录。它不读取 recall、不注入 prompt，也不引入数据库 migration。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from keeya_api.memory.config import load_memory_settings
from keeya_api.memory.files import ensure_memory_workspace
from keeya_api.memory.scope import MemoryScope, build_company_maintenance_scope
from keeya_api.memory.topics import (
    OCR_INVOICE_LAYOUT_TOPIC,
    MemoryTopicDefinition,
    get_memory_topic_definition,
    parse_topic_file,
)

MemoryWritebackStatus = Literal[
    "written",
    "updated",
    "skipped",
    "partial_failure",
    "failed",
]

_APPROVAL_FLAGS = (
    "approved",
    "save_to_memory",
    "apply_to_future",
    "verifier_approved",
)
_SECTION_HEADER_RE = re.compile(r"^##\s+", re.MULTILINE)
_UNSAFE_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class MemoryWritebackDiagnostic:
    """单条 memory topic 写回的可观测结果。"""

    topic: str
    status: MemoryWritebackStatus
    reason: str | None = None
    path: str | None = None
    signature_hash: str | None = None
    index_updated: bool = False
    elapsed_ms: float = 0.0

    def snapshot(self) -> dict[str, object]:
        return {
            "topic": self.topic,
            "status": self.status,
            "reason": self.reason,
            "path": self.path,
            "signature_hash": self.signature_hash,
            "index_updated": self.index_updated,
            "elapsed_ms": self.elapsed_ms,
        }


def write_approved_memory_topics(
    company_id: str,
    memory_writeback: Mapping[str, object] | None,
    *,
    memory_root: Path | None = None,
    now: datetime | None = None,
) -> tuple[MemoryWritebackDiagnostic, ...]:
    """按 topic 分组处理 approved memory writeback mapping。

    生产路径只能把显式 approved/verifier-approved 的 `memory_writeback`
    传到这里。普通 OCR PASS、字段确认或银行解析成功不会在本函数内被“升级”为
    approved；缺 approval/audit/company 时返回 skipped，避免污染 company 级长期记忆。
    """

    if not isinstance(memory_writeback, Mapping) or not memory_writeback:
        return ()

    if not _valid_company_id(company_id):
        return tuple(
            _diagnostic(topic=str(topic), status="skipped", reason="invalid_company_id")
            for topic in memory_writeback
        )

    settings = load_memory_settings()
    if not settings.enabled:
        return tuple(
            _diagnostic(topic=str(topic), status="skipped", reason="memory_disabled")
            for topic in memory_writeback
        )

    root = memory_root or settings.root
    scope = build_company_maintenance_scope(company_id, root=root)
    ensure_memory_workspace(scope)
    effective_now = _normalize_datetime(now or datetime.now(UTC))

    diagnostics: list[MemoryWritebackDiagnostic] = []
    for topic, raw_entry in memory_writeback.items():
        started_at = time.perf_counter()
        diagnostics.append(
            _write_single_topic(
                scope=scope,
                topic=str(topic),
                raw_entry=raw_entry,
                now=effective_now,
                started_at=started_at,
            )
        )
    return tuple(diagnostics)


def _write_single_topic(
    *,
    scope: MemoryScope,
    topic: str,
    raw_entry: object,
    now: datetime,
    started_at: float,
) -> MemoryWritebackDiagnostic:
    try:
        definition = get_memory_topic_definition(topic)
    except ValueError:
        return _diagnostic(
            topic=topic,
            status="skipped",
            reason="unsupported_topic",
            started_at=started_at,
        )

    entry = _mapping(raw_entry)
    if entry is None:
        return _diagnostic(topic=topic, status="skipped", reason="invalid_entry")

    payload = _mapping(entry.get("payload"))
    approval = _mapping(entry.get("approval"))
    audit = _mapping(entry.get("audit"))
    identity_payload = _mapping(entry.get("identity_payload")) or {}
    if payload is None:
        return _diagnostic(topic=topic, status="skipped", reason="missing_payload")
    if not _approval_valid(approval):
        return _diagnostic(topic=topic, status="skipped", reason="missing_approval")
    if not _audit_valid(audit):
        return _diagnostic(topic=topic, status="skipped", reason="missing_audit")

    normalized_payload = _normalize_payload(definition, payload)
    missing_field = _missing_required_field(definition, normalized_payload)
    if missing_field is not None:
        return _diagnostic(
            topic=topic,
            status="skipped",
            reason=f"missing_required_payload_field:{missing_field}",
            started_at=started_at,
        )

    identity = _build_identity_payload(definition, normalized_payload, identity_payload)
    missing_identity = _missing_identity_field(definition, identity)
    if missing_identity is not None:
        return _diagnostic(
            topic=topic,
            status="skipped",
            reason=f"missing_identity_field:{missing_identity}",
            started_at=started_at,
        )

    try:
        return _upsert_topic_file(
            scope=scope,
            definition=definition,
            payload=normalized_payload,
            approval=approval or {},
            audit=audit or {},
            identity=identity,
            now=now,
            started_at=started_at,
        )
    except OSError as exc:
        return _diagnostic(
            topic=topic,
            status="failed",
            reason=str(exc),
            started_at=started_at,
        )


def _upsert_topic_file(
    *,
    scope: MemoryScope,
    definition: MemoryTopicDefinition,
    payload: Mapping[str, object],
    approval: Mapping[str, object],
    audit: Mapping[str, object],
    identity: Mapping[str, object],
    now: datetime,
    started_at: float,
) -> MemoryWritebackDiagnostic:
    signature_hash = _signature_hash(
        company_id=scope.company_id,
        topic=definition.topic,
        identity=identity,
    )
    topic_dir = scope.topics_root / definition.directory_name
    topic_dir.mkdir(parents=True, exist_ok=True)
    path = topic_dir / f"{_topic_slug_prefix(definition)}-{signature_hash[:16]}.md"
    existed = path.exists()
    existing_metadata = parse_topic_file(path)[0] if existed else {}
    created_at = _metadata_str(existing_metadata, "created_at") or _serialize_datetime(now)
    contents = _render_topic_document(
        scope=scope,
        definition=definition,
        payload=payload,
        approval=approval,
        audit=audit,
        identity=identity,
        signature_hash=signature_hash,
        created_at=created_at,
        now=now,
    )
    _atomic_write(path, contents)

    try:
        _refresh_memory_hook(scope, definition)
    except OSError:
        return _diagnostic(
            topic=definition.topic,
            status="partial_failure",
            reason="index_update_failed",
            path=str(path),
            signature_hash=signature_hash,
            index_updated=False,
            started_at=started_at,
        )

    return _diagnostic(
        topic=definition.topic,
        status="updated" if existed else "written",
        path=str(path),
        signature_hash=signature_hash,
        index_updated=True,
        started_at=started_at,
    )


def _normalize_payload(
    definition: MemoryTopicDefinition,
    payload: Mapping[str, object],
) -> dict[str, object]:
    normalized = {str(key): _json_safe(value) for key, value in payload.items()}
    # 发票版式记忆必须绑定供应商法定标识。上游有时仍传
    # `supplier_siren`，这里只做等价字段归一，不允许缺失标识的 layout 写入。
    if definition.topic == OCR_INVOICE_LAYOUT_TOPIC and "siret" not in normalized:
        supplier_siren = _non_empty_str(normalized.get("supplier_siren"))
        if supplier_siren is not None:
            normalized["siret"] = supplier_siren
    return normalized


def _build_identity_payload(
    definition: MemoryTopicDefinition,
    payload: Mapping[str, object],
    identity_payload: Mapping[str, object],
) -> dict[str, object]:
    identity: dict[str, object] = {}
    for field in definition.identity_fields:
        value = identity_payload.get(field, payload.get(field))
        identity[field] = _json_safe(value)
    return identity


def _missing_required_field(
    definition: MemoryTopicDefinition,
    payload: Mapping[str, object],
) -> str | None:
    for field in definition.required_payload_fields:
        if _is_blank(payload.get(field)):
            return field
    return None


def _missing_identity_field(
    definition: MemoryTopicDefinition,
    identity: Mapping[str, object],
) -> str | None:
    for field in definition.identity_fields:
        if _is_blank(identity.get(field)):
            return field
    return None


def _refresh_memory_hook(scope: MemoryScope, definition: MemoryTopicDefinition) -> Path:
    memory_index_path = scope.company_root / "MEMORY.md"
    section_title = f"## {definition.directory_name}"
    hook_by_path: dict[str, str] = {}
    for path in sorted((scope.topics_root / definition.directory_name).glob("*.md")):
        metadata, _body = parse_topic_file(path)
        if _metadata_str(metadata, "status") != "active":
            continue
        relative_path = str(path.relative_to(scope.company_root))
        description = _metadata_str(metadata, "description") or path.stem
        hook_by_path[relative_path] = f"- {relative_path}: {description}"
    section_lines = [hook_by_path[key] for key in sorted(hook_by_path)] or ["- pending"]
    updated = _replace_memory_section(
        memory_index_path.read_text(encoding="utf-8"),
        title=section_title,
        section_lines=section_lines,
    )
    _atomic_write(memory_index_path, updated)
    return memory_index_path


def _render_topic_document(
    *,
    scope: MemoryScope,
    definition: MemoryTopicDefinition,
    payload: Mapping[str, object],
    approval: Mapping[str, object],
    audit: Mapping[str, object],
    identity: Mapping[str, object],
    signature_hash: str,
    created_at: str,
    now: datetime,
) -> str:
    description = _description(definition, payload)
    metadata: list[tuple[str, object]] = [
        ("name", _topic_name(definition, payload)),
        ("description", description),
        ("type", definition.topic_type),
        ("topic", definition.topic),
        ("company_id", scope.company_id),
        ("status", "active"),
        ("source", "checker_writeback"),
        ("source_channel", str(audit["source_channel"])),
        ("actor_id", str(audit["actor_id"])),
        ("actor_role", str(audit["actor_role"])),
        ("approval_source", str(approval["approval_source"])),
        ("schema_version", definition.schema_version),
        ("signature_hash", signature_hash),
        ("created_at", created_at),
        ("updated_at", _serialize_datetime(now)),
        ("last_seen_at", _serialize_datetime(now)),
        ("tags", [definition.topic_type, "checker_writeback"]),
    ]
    for field in definition.identity_fields:
        metadata.append((field, identity[field]))
    body = json.dumps(
        {"payload": payload, "identity": identity},
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    return _render_markdown(metadata, body)


def _render_markdown(metadata: list[tuple[str, object]], body: str) -> str:
    lines = ["---"]
    for key, value in metadata:
        if isinstance(value, list):
            lines.append(f"{key}:")
            for item in value:
                lines.append(f"  - {item}")
            continue
        lines.append(f"{key}: {_format_scalar(value)}")
    lines.extend(["---", "", "```json", body, "```", ""])
    return "\n".join(lines)


def _replace_memory_section(contents: str, *, title: str, section_lines: list[str]) -> str:
    lines = contents.splitlines()
    try:
        start_index = lines.index(title)
    except ValueError:
        return "\n".join([contents.rstrip("\n"), "", title, *section_lines, ""]).lstrip("\n")
    end_index = len(lines)
    for index in range(start_index + 1, len(lines)):
        if _SECTION_HEADER_RE.match(lines[index]):
            end_index = index
            break
    new_lines = lines[:start_index] + [title, *section_lines, ""] + lines[end_index:]
    return "\n".join(new_lines).rstrip() + "\n"


def _signature_hash(
    *,
    company_id: str,
    topic: str,
    identity: Mapping[str, object],
) -> str:
    encoded = json.dumps(
        {"company_id": company_id, "topic": topic, "identity": identity},
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _approval_valid(approval: Mapping[str, object] | None) -> bool:
    if approval is None or not _non_empty_str(approval.get("approval_source")):
        return False
    return any(approval.get(flag) is True for flag in _APPROVAL_FLAGS)


def _audit_valid(audit: Mapping[str, object] | None) -> bool:
    if audit is None:
        return False
    return all(
        _non_empty_str(audit.get(field)) is not None
        for field in ("actor_id", "actor_role", "source_channel")
    )


def _valid_company_id(company_id: str) -> bool:
    normalized = company_id.strip()
    if not normalized or normalized.lower() == "unknown":
        return False
    return "/" not in normalized and "\\" not in normalized and ".." not in normalized


def _json_safe(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    if isinstance(value, datetime):
        return _serialize_datetime(value)
    return value


def _is_blank(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, Mapping | list | tuple):
        return len(value) == 0
    return False


def _non_empty_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _mapping(value: object) -> Mapping[str, object] | None:
    return value if isinstance(value, Mapping) else None


def _metadata_str(metadata: Mapping[str, str | list[str]], key: str) -> str | None:
    value = metadata.get(key)
    if isinstance(value, list):
        return None
    return value


def _normalize_datetime(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _serialize_datetime(value: datetime) -> str:
    return _normalize_datetime(value).astimezone(UTC).isoformat().replace("+00:00", "Z")


def _atomic_write(path: Path, contents: str) -> None:
    temp_path = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    temp_path.write_text(contents, encoding="utf-8")
    temp_path.replace(path)


def _topic_slug_prefix(definition: MemoryTopicDefinition) -> str:
    return _UNSAFE_SLUG_RE.sub("-", definition.topic_type.lower()).strip("-") or "topic"


def _topic_name(definition: MemoryTopicDefinition, payload: Mapping[str, object]) -> str:
    if definition.topic_type == "vendor_alias":
        return f"Vendor alias {payload['normalized_alias']}"
    if definition.topic_type == "invoice_layout":
        return f"Invoice layout {payload['siret']} {payload['layout_signature']}"
    return f"Bank format {payload['bank_brand']}"


def _description(definition: MemoryTopicDefinition, payload: Mapping[str, object]) -> str:
    if definition.topic_type == "vendor_alias":
        return f"{payload['normalized_alias']} aliases to {payload['vendor_name']}"
    if definition.topic_type == "invoice_layout":
        return f"{payload['siret']} invoice layout {payload['layout_signature']}"
    return f"{payload['bank_brand']} format {payload['header_signature']}"


def _format_scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _diagnostic(
    *,
    topic: str,
    status: MemoryWritebackStatus,
    reason: str | None = None,
    path: str | None = None,
    signature_hash: str | None = None,
    index_updated: bool = False,
    started_at: float | None = None,
) -> MemoryWritebackDiagnostic:
    elapsed_ms = 0.0 if started_at is None else (time.perf_counter() - started_at) * 1000
    return MemoryWritebackDiagnostic(
        topic=topic,
        status=status,
        reason=reason,
        path=path,
        signature_hash=signature_hash,
        index_updated=index_updated,
        elapsed_ms=elapsed_ms,
    )
