from __future__ import annotations

import re
from collections.abc import AsyncIterable
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from uuid import uuid4

from python_calamine import CalamineError, load_workbook

from keeya_api.application.source_file_storage_guard import (
    STORAGE_OBJECT_INTEGRITY_MISMATCH,
    SourceFileStorageIntegrityError,
    SourceFileStorageReuseBlocker,
    reusable_storage_blocker,
)
from keeya_api.infra.source_file_store import (
    SourceFileDatabaseWriteError,
    SourceFileRecord,
    SourceFileStorageMissingError,
    SourceFileStorageWriteError,
    SourceFileStoredChecksumMismatchError,
    SourceFileUploadTooLargeError,
    TempSourceFileUpload,
    build_storage_key,
    cleanup_path,
    delete_storage_key,
    insert_source_file_record,
    list_source_files_by_checksum,
    load_source_file_for_company,
    move_temp_upload_to_storage,
    read_validated_source_file,
    write_upload_stream_to_temp,
)
from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole, Channel, SourceChannel

DESKTOP_UPLOAD_LIMIT_BYTES = 50 * 1024 * 1024
TEAM_BOT_UPLOAD_LIMIT_BYTES = 10 * 1024 * 1024

SOURCE_FILE_AUTH_MISMATCH = "SOURCE_FILE_AUTH_MISMATCH"
SOURCE_FILE_FORBIDDEN = "SOURCE_FILE_FORBIDDEN"
SOURCE_FILE_SOURCE_CHANNEL_INVALID = "SOURCE_FILE_SOURCE_CHANNEL_INVALID"
SOURCE_FILE_MIME_UNSUPPORTED = "SOURCE_FILE_MIME_UNSUPPORTED"
SOURCE_FILE_EMPTY = "SOURCE_FILE_EMPTY"
SOURCE_FILE_SIZE_EXCEEDED = "SOURCE_FILE_SIZE_EXCEEDED"
SOURCE_FILE_CHECKSUM_MISMATCH = "SOURCE_FILE_CHECKSUM_MISMATCH"
SOURCE_FILE_NOT_FOUND = "SOURCE_FILE_NOT_FOUND"
SOURCE_FILE_STORAGE_MISSING = "SOURCE_FILE_STORAGE_MISSING"
SOURCE_FILE_STORED_CHECKSUM_MISMATCH = "SOURCE_FILE_STORED_CHECKSUM_MISMATCH"
SOURCE_FILE_STORAGE_WRITE_FAILED = "SOURCE_FILE_STORAGE_WRITE_FAILED"
SOURCE_FILE_DB_WRITE_FAILED = "SOURCE_FILE_DB_WRITE_FAILED"

_CHECKSUM_PATTERN = re.compile(r"^[a-fA-F0-9]{64}$")
_TEXTISH_CONTROL_BYTES = set(range(0, 32)) - {9, 10, 13}
_ORIGINAL_FILENAME_MAX_LENGTH = 255
_ORIGINAL_FILENAME_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")


class SourceFileApplicationError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        reason_code: str,
        status_code: int,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.status_code = status_code
        self.details = details or {}


@dataclass(frozen=True, slots=True)
class SourceFileResponse:
    source_file_id: str
    company_id: str
    source_channel: str
    mime_type: str
    file_size: int
    checksum: str
    storage_key: str
    original_filename: str | None
    download_url: str
    idempotent_reused: bool
    created_at: str


@dataclass(frozen=True, slots=True)
class SourceFileDownload:
    content: bytes
    mime_type: str
    file_name: str


@dataclass(frozen=True, slots=True)
class _DetectedFormat:
    kind: str
    mime_type: str


async def accept_source_file_upload(
    *,
    chunks: AsyncIterable[bytes],
    source_channel: str | None,
    actor_id: str | None,
    role: str | None,
    channel: str | None,
    company_id: str | None,
    content_type: str | None,
    filename: str | None,
    declared_checksum: str | None,
    auth_context: AuthContext,
) -> SourceFileResponse:
    """受理 source_file raw bytes 上传。

    本服务只创建原始文件留存事实，供 OCR/流水/批处理后续入口引用。这里不得
    触发 OCR worker，也不得把上传成功写成业务结果可信；所有业务真相仍以后续 Checker
    和人工确认链路为准。
    """

    _assert_identity_mirror(
        actor_id=actor_id,
        role=role,
        channel=channel,
        company_id=company_id,
        auth_context=auth_context,
    )
    parsed_source_channel = _parse_source_channel(source_channel)
    _assert_upload_channel_matches_auth(
        source_channel=parsed_source_channel,
        auth_context=auth_context,
    )
    _assert_upload_role_allowed(auth_context=auth_context)
    limit_bytes = _upload_limit_for(source_channel=parsed_source_channel, auth_context=auth_context)

    temp_upload = await _write_temp_upload(chunks=chunks, limit_bytes=limit_bytes)
    try:
        if temp_upload.file_size == 0:
            raise _error(SOURCE_FILE_EMPTY, HTTPStatus.UNPROCESSABLE_ENTITY)
        _assert_declared_checksum_matches(declared_checksum, temp_upload)
        detected_format = _detect_format(
            filename=filename,
            content_type=content_type,
            head_sample=temp_upload.head_sample,
            file_path=temp_upload.path,
        )
        original_filename = _normalize_original_filename(filename)
        uploader_id = _resolved_uploader_user_id(auth_context)

        try:
            existing_candidates = list_source_files_by_checksum(
                company_id=auth_context.company_id,
                checksum=temp_upload.checksum,
            )
        except SourceFileDatabaseWriteError as exc:
            raise _error(SOURCE_FILE_DB_WRITE_FAILED, HTTPStatus.INTERNAL_SERVER_ERROR) from exc
        existing = _first_reusable_source_file(
            auth_context=auth_context,
            existing_candidates=existing_candidates,
            temp_upload=temp_upload,
        )
        if existing is not None:
            # 顺序幂等只能复用当前 actor 有权读取的既有 source_file。若两个员工
            # 上传相同 checksum，各自仍需独立记录来保持 uploader self-scope，不把他人文件
            # ID 泄露给当前员工。
            cleanup_path(temp_upload.path)
            return _response_from_record(existing, idempotent_reused=True)

        source_file_id = str(uuid4())
        storage_key = build_storage_key(
            company_id=auth_context.company_id,
            source_file_id=source_file_id,
            filename=filename or source_file_id,
        )
        move_temp_upload_to_storage(temp_path=temp_upload.path, storage_key=storage_key)
        try:
            record = insert_source_file_record(
                source_file_id=source_file_id,
                company_id=auth_context.company_id,
                storage_key=storage_key,
                original_filename=original_filename,
                mime_type=detected_format.mime_type,
                file_size=temp_upload.file_size,
                checksum=temp_upload.checksum,
                source_channel=parsed_source_channel.value,
                uploader_id=uploader_id,
            )
        except SourceFileDatabaseWriteError as exc:
            delete_storage_key(storage_key)
            raise _error(SOURCE_FILE_DB_WRITE_FAILED, HTTPStatus.INTERNAL_SERVER_ERROR) from exc
    except SourceFileApplicationError:
        cleanup_path(temp_upload.path)
        raise
    except SourceFileStorageWriteError as exc:
        cleanup_path(temp_upload.path)
        raise _error(SOURCE_FILE_STORAGE_WRITE_FAILED, HTTPStatus.INTERNAL_SERVER_ERROR) from exc

    return _response_from_record(record, idempotent_reused=False)


def get_source_file_metadata(
    *,
    source_file_id: str,
    auth_context: AuthContext,
) -> SourceFileResponse:
    record = _load_authorized_source_file(source_file_id=source_file_id, auth_context=auth_context)
    return _response_from_record(record, idempotent_reused=False)


def download_source_file(
    *,
    source_file_id: str,
    auth_context: AuthContext,
) -> SourceFileDownload:
    record = _load_authorized_source_file(source_file_id=source_file_id, auth_context=auth_context)
    try:
        content = read_validated_source_file(record)
    except SourceFileStorageMissingError as exc:
        raise _error(SOURCE_FILE_STORAGE_MISSING, HTTPStatus.NOT_FOUND) from exc
    except SourceFileStoredChecksumMismatchError as exc:
        raise _error(
            SOURCE_FILE_STORED_CHECKSUM_MISMATCH,
            HTTPStatus.INTERNAL_SERVER_ERROR,
        ) from exc
    return SourceFileDownload(
        content=content,
        mime_type=record.mime_type,
        file_name=record.original_filename
        or f"{record.source_file_id}{_suffix_for_mime(record.mime_type)}",
    )


def _normalize_original_filename(filename: str | None) -> str | None:
    """把上传 header 中的文件名收敛成可展示 metadata。

    中文注释：`original_filename` 只用于 UI 和下载文件名，不能进入 storage_key。
    这里移除路径段和控制字符，避免浏览器或 Teams 客户端携带的本地路径污染
    正式表，也避免 CR/LF 之类字符进入 HTTP 响应头。
    """

    if filename is None:
        return None
    leaf_name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    normalized = _ORIGINAL_FILENAME_CONTROL_CHARS.sub("", leaf_name).strip()
    if not normalized:
        return None
    return normalized[:_ORIGINAL_FILENAME_MAX_LENGTH]


async def _write_temp_upload(
    *,
    chunks: AsyncIterable[bytes],
    limit_bytes: int,
) -> TempSourceFileUpload:
    try:
        return await write_upload_stream_to_temp(chunks, limit_bytes=limit_bytes)
    except SourceFileUploadTooLargeError as exc:
        raise _error(SOURCE_FILE_SIZE_EXCEEDED, HTTPStatus.REQUEST_ENTITY_TOO_LARGE) from exc
    except SourceFileStorageWriteError as exc:
        raise _error(SOURCE_FILE_STORAGE_WRITE_FAILED, HTTPStatus.INTERNAL_SERVER_ERROR) from exc


def _assert_identity_mirror(
    *,
    actor_id: str | None,
    role: str | None,
    channel: str | None,
    company_id: str | None,
    auth_context: AuthContext,
) -> None:
    # source_file 会被 OCR 和批处理入口长期引用，因此上传请求中的身份镜像
    # 必须与服务端恢复出的 AuthContext 完全一致，避免客户端伪造 company/role 写入原始材料。
    if (
        actor_id != auth_context.actor_id
        or role != auth_context.role.value
        or channel != auth_context.channel.value
        or company_id != auth_context.company_id
    ):
        raise _error(SOURCE_FILE_AUTH_MISMATCH, HTTPStatus.FORBIDDEN)


def _parse_source_channel(source_channel: str | None) -> SourceChannel:
    if source_channel is None:
        raise _error(SOURCE_FILE_SOURCE_CHANNEL_INVALID, HTTPStatus.UNPROCESSABLE_ENTITY)
    try:
        return SourceChannel(source_channel)
    except ValueError as exc:
        raise _error(SOURCE_FILE_SOURCE_CHANNEL_INVALID, HTTPStatus.UNPROCESSABLE_ENTITY) from exc


def _assert_upload_channel_matches_auth(
    *,
    source_channel: SourceChannel,
    auth_context: AuthContext,
) -> None:
    if source_channel.value != auth_context.channel.value:
        raise _error(SOURCE_FILE_SOURCE_CHANNEL_INVALID, HTTPStatus.UNPROCESSABLE_ENTITY)
    if source_channel in {SourceChannel.SHARE, SourceChannel.SYSTEM}:
        raise _error(SOURCE_FILE_FORBIDDEN, HTTPStatus.FORBIDDEN)


def _assert_upload_role_allowed(*, auth_context: AuthContext) -> None:
    if auth_context.share_scope is not None:
        raise _error(SOURCE_FILE_FORBIDDEN, HTTPStatus.FORBIDDEN)
    if auth_context.role in {AppRole.FINANCE, AppRole.OWNER}:
        # 中文注释：source_file 只是原始材料留存事实；finance/owner 的上传权限
        # 不按桌面或 Teams 端区分。具体要不要派到银行流水、凭证 OCR 或后续确认，
        # 仍交给 dispatch、runtime 和各任务权限继续判断。
        return
    if _is_employee_submission_actor(auth_context):
        return
    raise _error(SOURCE_FILE_FORBIDDEN, HTTPStatus.FORBIDDEN)


def _upload_limit_for(
    *,
    source_channel: SourceChannel,
    auth_context: AuthContext,
) -> int:
    if source_channel is SourceChannel.TEAM_BOT or auth_context.channel is Channel.TEAM_BOT:
        return TEAM_BOT_UPLOAD_LIMIT_BYTES
    return DESKTOP_UPLOAD_LIMIT_BYTES


def _resolved_uploader_user_id(auth_context: AuthContext) -> str:
    # source_files.uploader_id 是 users.id 外键。Teams session 的 actor_id
    # 是 Teams 用户标识，必须使用鉴权层解析出的 user_id 才能保持 schema 与自作用域一致。
    if auth_context.user_id is None:
        raise _error(SOURCE_FILE_FORBIDDEN, HTTPStatus.FORBIDDEN)
    return auth_context.user_id


def _assert_declared_checksum_matches(
    declared_checksum: str | None,
    temp_upload: TempSourceFileUpload,
) -> None:
    if declared_checksum is None:
        return
    normalized = declared_checksum.strip().lower()
    if not _CHECKSUM_PATTERN.fullmatch(normalized) or normalized != temp_upload.checksum:
        raise _error(SOURCE_FILE_CHECKSUM_MISMATCH, HTTPStatus.UNPROCESSABLE_ENTITY)


def _detect_format(
    *,
    filename: str | None,
    content_type: str | None,
    head_sample: bytes,
    file_path: Path | None = None,
) -> _DetectedFormat:
    # 格式判定只能使用客户端显式 metadata 与可验证文件头/结构特征。这里不做
    # “看起来像表格/票据”的猜测，避免把不支持或伪造的文件送入后续 OCR/流水链路。
    if not filename:
        raise _error(SOURCE_FILE_MIME_UNSUPPORTED, HTTPStatus.UNPROCESSABLE_ENTITY)
    if content_type is None or not content_type.strip():
        raise _error(SOURCE_FILE_MIME_UNSUPPORTED, HTTPStatus.UNPROCESSABLE_ENTITY)
    candidates = _candidate_kinds(filename=filename, content_type=content_type)
    header_kind = _header_kind(head_sample)
    if len(candidates) > 1:
        raise _error(SOURCE_FILE_MIME_UNSUPPORTED, HTTPStatus.UNPROCESSABLE_ENTITY)
    if header_kind is not None:
        if candidates and header_kind not in candidates:
            raise _error(SOURCE_FILE_MIME_UNSUPPORTED, HTTPStatus.UNPROCESSABLE_ENTITY)
        if header_kind in {"xls", "xlsx"}:
            if not candidates:
                raise _error(SOURCE_FILE_MIME_UNSUPPORTED, HTTPStatus.UNPROCESSABLE_ENTITY)
            return _validated_excel_format_for_kind(kind=header_kind, file_path=file_path)
        return _format_for_kind(header_kind, content_type=content_type)
    excel_candidates = candidates & {"xls", "xlsx"}
    if excel_candidates:
        return _validated_excel_format_for_kind(
            kind=next(iter(excel_candidates)),
            file_path=file_path,
        )
    if "csv" in candidates and _is_textish(head_sample):
        return _DetectedFormat(kind="csv", mime_type="text/csv")
    if "ofx" in candidates and _is_textish(head_sample):
        return _DetectedFormat(kind="ofx", mime_type="application/x-ofx")
    raise _error(SOURCE_FILE_MIME_UNSUPPORTED, HTTPStatus.UNPROCESSABLE_ENTITY)


def _candidate_kinds(*, filename: str, content_type: str | None) -> set[str]:
    candidates: set[str] = set()
    normalized_content_type = (content_type or "").split(";", 1)[0].strip().lower()
    content_type_map = {
        "application/pdf": "pdf",
        "text/csv": "csv",
        "application/csv": "csv",
        "application/x-ofx": "ofx",
        "application/ofx": "ofx",
        "text/ofx": "ofx",
        "application/vnd.ms-excel": "xls",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
        "image/jpeg": "jpeg",
        "image/jpg": "jpeg",
        "image/png": "png",
        "image/heic": "heic",
        "image/heif": "heic",
    }
    if normalized_content_type in content_type_map:
        candidates.add(content_type_map[normalized_content_type])

    suffix = Path(filename).suffix.lower()
    suffix_map = {
        ".pdf": "pdf",
        ".csv": "csv",
        ".ofx": "ofx",
        ".xls": "xls",
        ".xlsx": "xlsx",
        ".jpg": "jpeg",
        ".jpeg": "jpeg",
        ".png": "png",
        ".heic": "heic",
        ".heif": "heic",
    }
    if suffix in suffix_map:
        candidates.add(suffix_map[suffix])
    return candidates


def _header_kind(head_sample: bytes) -> str | None:
    if head_sample.startswith(b"%PDF"):
        return "pdf"
    if head_sample.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head_sample.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    upper = head_sample[:256].lstrip().upper()
    if upper.startswith(b"OFXHEADER") or upper.startswith(b"<?OFX"):
        return "ofx"
    if head_sample.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "xls"
    if head_sample.startswith(b"PK\x03\x04"):
        return "xlsx"
    if _has_heic_brand(head_sample):
        return "heic"
    return None


def _format_for_kind(kind: str, *, content_type: str | None) -> _DetectedFormat:
    if kind == "pdf":
        return _DetectedFormat(kind=kind, mime_type="application/pdf")
    if kind == "png":
        return _DetectedFormat(kind=kind, mime_type="image/png")
    if kind == "jpeg":
        return _DetectedFormat(kind=kind, mime_type="image/jpeg")
    if kind == "ofx":
        return _DetectedFormat(kind=kind, mime_type="application/x-ofx")
    if kind == "xls":
        return _DetectedFormat(kind=kind, mime_type="application/vnd.ms-excel")
    if kind == "xlsx":
        return _DetectedFormat(
            kind=kind,
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    if kind == "heic":
        normalized_content_type = (content_type or "").split(";", 1)[0].strip().lower()
        return _DetectedFormat(
            kind=kind,
            mime_type="image/heif" if normalized_content_type == "image/heif" else "image/heic",
        )
    raise _error(SOURCE_FILE_MIME_UNSUPPORTED, HTTPStatus.UNPROCESSABLE_ENTITY)


def _validated_excel_format_for_kind(*, kind: str, file_path: Path | None) -> _DetectedFormat:
    if not _is_readable_excel_workbook(file_path):
        raise _error(SOURCE_FILE_MIME_UNSUPPORTED, HTTPStatus.UNPROCESSABLE_ENTITY)
    return _format_for_kind(kind, content_type=None)


def _is_readable_excel_workbook(file_path: Path | None) -> bool:
    if file_path is None:
        return False
    try:
        workbook = load_workbook(file_path)
        return bool(workbook.sheet_names)
    except (CalamineError, OSError, ValueError):
        # 中文注释：source_file intake 只负责阻断损坏或伪造的 Excel 原始文件。
        # 不在这里解析任何业务单元格，也不根据内容判断是银行流水还是凭证。
        return False


def _has_heic_brand(head_sample: bytes) -> bool:
    # HEIC/HEIF 属于 ISO BMFF，合法文件头应以 size + `ftyp` box 开始。
    # 只搜索任意位置的 `ftypheic` 会把普通文本伪装成图片持久化到 source_files。
    if len(head_sample) < 16 or head_sample[4:8] != b"ftyp":
        return False
    box_size = int.from_bytes(head_sample[:4], byteorder="big", signed=False)
    if box_size < 16 or box_size > len(head_sample):
        return False
    brand_window = head_sample[8:box_size].lower()
    return any(brand in brand_window for brand in (b"heic", b"heif", b"mif1", b"msf1"))


def _is_textish(sample: bytes) -> bool:
    if not sample:
        return False
    if any(byte in _TEXTISH_CONTROL_BYTES for byte in sample):
        return False
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _load_authorized_source_file(
    *,
    source_file_id: str,
    auth_context: AuthContext,
) -> SourceFileRecord:
    record = load_source_file_for_company(
        company_id=auth_context.company_id,
        source_file_id=source_file_id,
    )
    if record is None:
        raise _error(SOURCE_FILE_NOT_FOUND, HTTPStatus.NOT_FOUND)
    if not _can_read_source_file(auth_context, record):
        raise _error(SOURCE_FILE_FORBIDDEN, HTTPStatus.FORBIDDEN)
    return record


def _can_read_source_file(
    auth_context: AuthContext,
    record: SourceFileRecord,
) -> bool:
    if auth_context.share_scope is not None:
        return False
    if auth_context.role in {AppRole.FINANCE, AppRole.OWNER}:
        # 中文注释：finance/owner 对本公司原始材料具备企业级读取能力，
        # 端入口只影响前端展示和动作承接，不能把 Teams 误降级成员工 self-scope。
        return auth_context.channel in {Channel.DESKTOP, Channel.TEAM_BOT}
    return (
        _is_employee_submission_actor(auth_context)
        and record.uploader_id == auth_context.user_id
    )


def _is_employee_submission_actor(auth_context: AuthContext) -> bool:
    """判断当前成员是否属于“员工侧自助报销”入口身份。

    AI 编辑注释：
    `department_head` 在审批链路上新增为独立角色，但其本人提交报销、
    读取自己上传的原始材料、通过 Teams 补件时，仍应沿用 employee 入口边界。
    否则一旦目录同步把成员从 employee 自动提升为 department_head，
    该成员反而会失去最基础的自助报销能力。
    当前网页主聊天也承接员工发起报销的最短路径，因此这里允许 desktop
    和 team_bot 两个渠道进入同一套“只能上传/读取本人材料”的自作用域。
    """

    return (
        auth_context.role in {AppRole.EMPLOYEE, AppRole.DEPARTMENT_HEAD}
        and auth_context.channel in {Channel.DESKTOP, Channel.TEAM_BOT}
    )


def _first_readable_source_file(
    auth_context: AuthContext,
    candidates: list[SourceFileRecord],
) -> SourceFileRecord | None:
    # checksum 查询按创建时间返回全部候选，再由权限边界选择当前 actor 可读
    # 的第一条。这样既保持 finance 的企业级顺序复用，也避免早期不可读的员工文件阻断
    # 后续同一员工自己的重复上传幂等复用。
    for candidate in candidates:
        if _can_read_source_file(auth_context, candidate):
            return candidate
    return None


def _first_reusable_source_file(
    *,
    auth_context: AuthContext,
    existing_candidates: list[SourceFileRecord],
    temp_upload: TempSourceFileUpload,
) -> SourceFileRecord | None:
    """选择当前请求可安全复用的既有 source_file。

    中文注释：历史 object 缺失时，若当前请求已经重新提交了和历史 metadata 完全一致
    的 bytes，就可以原地恢复旧 storage object 并继续复用原 `source_file_id`。
    这样既避免制造第二个同 checksum 真相源，也把“你让我重传，但我重传后又 409”
    的死路收敛成一次性自动恢复。只有无法安全恢复的 missing/permission/integrity
    分支才继续返回 blocker。
    """

    for candidate in existing_candidates:
        if not _can_read_source_file(auth_context, candidate):
            continue

        try:
            storage_blocker = reusable_storage_blocker(candidate)
        except SourceFileStorageIntegrityError as exc:
            raise _error(
                STORAGE_OBJECT_INTEGRITY_MISMATCH,
                HTTPStatus.INTERNAL_SERVER_ERROR,
            ) from exc

        if storage_blocker is None:
            return candidate

        if _can_restore_missing_source_file_object(
            storage_blocker=storage_blocker,
            candidate=candidate,
            temp_upload=temp_upload,
        ):
            _restore_missing_source_file_object(
                candidate=candidate,
                temp_upload=temp_upload,
            )
            return candidate

        raise _error(
            storage_blocker.reason_code,
            HTTPStatus(storage_blocker.status_code),
            details=storage_blocker.details,
        )

    return None


def _can_restore_missing_source_file_object(
    *,
    storage_blocker: SourceFileStorageReuseBlocker,
    candidate: SourceFileRecord,
    temp_upload: TempSourceFileUpload,
) -> bool:
    """判断本次上传是否可以直接补回历史缺失 object。

    中文注释：这里只接受 `probe_status=missing` 且 bytes 已被本次上传重新提交的情况。
    `permission_denied` 仍视为基础设施异常，不能用新的上传覆盖式“修复”；否则会掩盖
    真实权限问题。由于候选是按 checksum 命中的，额外再校验 size/checksum 只是把
    “恢复旧对象”这件事收敛到完全同一份文件，不扩展成通用 replacement 流程。
    """

    return (
        storage_blocker.probe_status == "missing"
        and candidate.file_size == temp_upload.file_size
        and candidate.checksum == temp_upload.checksum
    )


def _restore_missing_source_file_object(
    *,
    candidate: SourceFileRecord,
    temp_upload: TempSourceFileUpload,
) -> None:
    """把本次上传的同文件 bytes 补回历史缺失 storage object。"""

    # 中文注释：恢复动作必须保持历史 `source_file_id` / `storage_key` 不变，
    # 这样已有 OCR、银行流水、审批证据和下载链接都继续引用同一条正式记录；
    # 本任务不创建 replacement row，也不引入 supersede/version 语义。
    move_temp_upload_to_storage(
        temp_path=temp_upload.path,
        storage_key=candidate.storage_key,
    )


def _response_from_record(
    record: SourceFileRecord,
    *,
    idempotent_reused: bool,
) -> SourceFileResponse:
    return SourceFileResponse(
        source_file_id=record.source_file_id,
        company_id=record.company_id,
        source_channel=record.source_channel,
        mime_type=record.mime_type,
        file_size=record.file_size,
        checksum=record.checksum,
        storage_key=record.storage_key,
        original_filename=record.original_filename,
        download_url=record.download_url or f"/source-files/{record.source_file_id}/download",
        idempotent_reused=idempotent_reused,
        created_at=record.created_at,
    )


def _suffix_for_mime(mime_type: str) -> str:
    return {
        "application/pdf": ".pdf",
        "text/csv": ".csv",
        "application/x-ofx": ".ofx",
        "application/vnd.ms-excel": ".xls",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/heic": ".heic",
        "image/heif": ".heif",
    }.get(mime_type, "")


def _error(
    reason_code: str,
    status_code: HTTPStatus,
    *,
    details: dict[str, object] | None = None,
) -> SourceFileApplicationError:
    return SourceFileApplicationError(
        reason_code.lower(),
        reason_code=reason_code,
        status_code=int(status_code),
        details=details,
    )
