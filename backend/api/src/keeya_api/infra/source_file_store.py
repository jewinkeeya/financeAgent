from __future__ import annotations

import hashlib
import os
import re
from collections.abc import AsyncIterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import SQLAlchemyError

from keeya_api.infra.database import get_engine
from migrations.schema import source_files

DEFAULT_SOURCE_FILE_STORE_DIR = "output/source_files"
_TEMP_DIR_NAME = ".tmp"
_HEAD_SAMPLE_BYTES = 4096
_SAFE_SEGMENT_PATTERN = re.compile(r"[^A-Za-z0-9_.-]+")


class SourceFileStoreError(RuntimeError):
    pass


class SourceFileUploadTooLargeError(SourceFileStoreError):
    pass


class SourceFileStorageWriteError(SourceFileStoreError):
    pass


class SourceFileDatabaseWriteError(SourceFileStoreError):
    pass


class SourceFileStorageMissingError(SourceFileStoreError):
    pass


class SourceFileStoredChecksumMismatchError(SourceFileStoreError):
    pass


@dataclass(frozen=True, slots=True)
class TempSourceFileUpload:
    path: Path
    file_size: int
    checksum: str
    head_sample: bytes


@dataclass(frozen=True, slots=True)
class SourceFileRecord:
    source_file_id: str
    company_id: str
    storage_key: str
    original_filename: str | None
    mime_type: str
    file_size: int
    checksum: str
    source_channel: str
    uploader_id: str | None
    download_url: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class SourceFileObjectHead:
    exists: bool
    size_bytes: int | None
    etag: str | None
    last_modified: str | None


def resolve_source_file_store_root() -> Path:
    """返回 source_file 本地存储根目录。

    source_file 是 OCR/流水解析等后续任务的原始输入事实。存储根目录必须能在
    测试和 demo 运行时通过环境变量隔离，避免测试数据污染真实演示文件，同时也为未来替换
    对象存储保留单一适配点。
    """

    configured_root = os.environ.get("KEEYA_SOURCE_FILE_STORE_DIR")
    if configured_root:
        return Path(configured_root)
    # 中文注释：API、worker、一次性维护脚本会从不同 cwd 启动；默认路径必须
    # 固定到 backend 项目目录下，避免上传进程写到 backend/output/source_files，
    # worker 却从仓库根目录读取 output/source_files 而误判原始文件丢失。
    return Path(__file__).resolve().parents[4] / DEFAULT_SOURCE_FILE_STORE_DIR


def resolve_storage_path(storage_key: str) -> Path:
    """把相对 storage_key 解析到本地路径，并防止路径逃逸。"""

    root = resolve_source_file_store_root().resolve()
    path = (root / storage_key).resolve()
    if root != path and root not in path.parents:
        raise SourceFileStorageWriteError("source file storage key escapes store root")
    return path


async def write_upload_stream_to_temp(
    chunks: AsyncIterable[bytes],
    *,
    limit_bytes: int,
) -> TempSourceFileUpload:
    """把 raw body 分块写入临时文件，同时计算 size 与 sha256。

    这里刻意不使用 `await request.body()` 或 multipart UploadFile。source_file
    单文件上限可达 50MB，分块写入能把内存峰值稳定在 chunk/sample 大小，并且在超限时
    立即停止、清理临时文件，不留下不可引用的半成品。
    """

    temp_dir = resolve_source_file_store_root() / _TEMP_DIR_NAME
    temp_path: Path | None = None
    try:
        temp_dir.mkdir(parents=True, exist_ok=True)
        temp_path = temp_dir / f"{uuid4()}.upload"
        digest = hashlib.sha256()
        file_size = 0
        head_sample = bytearray()
        with temp_path.open("wb") as handle:
            async for chunk in chunks:
                if not chunk:
                    continue
                file_size += len(chunk)
                if file_size > limit_bytes:
                    cleanup_path(temp_path)
                    raise SourceFileUploadTooLargeError("source file size exceeds limit")
                digest.update(chunk)
                if len(head_sample) < _HEAD_SAMPLE_BYTES:
                    remaining = _HEAD_SAMPLE_BYTES - len(head_sample)
                    head_sample.extend(chunk[:remaining])
                handle.write(chunk)
    except SourceFileUploadTooLargeError:
        raise
    except OSError as exc:
        # 请求流或磁盘写入可能在已落盘部分内容后失败。这里必须清理 temp，
        # 否则会留下未登记 source_files 的原始财务文件。
        if temp_path is not None:
            cleanup_path(temp_path)
        raise SourceFileStorageWriteError("failed to write source file temp upload") from exc

    return TempSourceFileUpload(
        path=temp_path,
        file_size=file_size,
        checksum=digest.hexdigest(),
        head_sample=bytes(head_sample),
    )


def cleanup_path(path: Path) -> None:
    """尽力删除临时或目标文件，清理失败不掩盖原始业务错误。"""

    try:
        path.unlink(missing_ok=True)
    except OSError:
        return


def build_download_url(source_file_id: str) -> str:
    return f"/source-files/{source_file_id}/download"


def build_storage_key(
    *,
    company_id: str,
    source_file_id: str,
    filename: str,
) -> str:
    """生成服务端 storage_key，避免客户端文件名影响目录结构。"""

    suffix = _safe_suffix(filename)
    safe_company = _safe_segment(company_id)
    return f"source_files/{safe_company}/{source_file_id}{suffix}"


def move_temp_upload_to_storage(
    *,
    temp_path: Path,
    storage_key: str,
) -> None:
    """把临时文件原子替换到正式 storage_key 位置。"""

    try:
        target_path = resolve_storage_path(storage_key)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path.replace(target_path)
    except OSError as exc:
        cleanup_path(temp_path)
        raise SourceFileStorageWriteError("failed to move source file into storage") from exc


def delete_storage_key(storage_key: str) -> None:
    cleanup_path(resolve_storage_path(storage_key))


def head_object(record: SourceFileRecord) -> SourceFileObjectHead:
    """轻量探测 source_file storage 对象是否可读。

    中文注释：checksum 幂等复用路径只能做 metadata/stat 级探测，不能读取完整
    原始财务文件。这里的本地文件实现等价于未来对象存储 HEAD：缺失返回
    `exists=False`，权限异常原样抛出，让应用层进入可恢复重传分支。
    """

    path = resolve_storage_path(record.storage_key)
    try:
        stat_result = path.stat()
    except FileNotFoundError:
        return SourceFileObjectHead(
            exists=False,
            size_bytes=None,
            etag=None,
            last_modified=None,
        )
    except PermissionError:
        raise
    except OSError as exc:
        raise SourceFileStorageMissingError("source file storage object is not readable") from exc
    if not path.is_file():
        return SourceFileObjectHead(
            exists=False,
            size_bytes=None,
            etag=None,
            last_modified=None,
        )
    return SourceFileObjectHead(
        exists=True,
        size_bytes=int(stat_result.st_size),
        etag=f"local-{stat_result.st_size}-{stat_result.st_mtime_ns}",
        last_modified=datetime.fromtimestamp(stat_result.st_mtime).isoformat(),
    )


def list_source_files_by_checksum(
    *,
    company_id: str,
    checksum: str,
) -> list[SourceFileRecord]:
    """按 company + checksum 列出顺序幂等候选。"""

    engine = get_engine()
    try:
        with engine.begin() as connection:
            rows = (
                connection.execute(
                    select(source_files)
                    .where(
                        source_files.c.company_id == company_id,
                        source_files.c.checksum == checksum,
                    )
                    .order_by(source_files.c.created_at.asc(), source_files.c.id.asc())
                )
                .mappings()
                .all()
            )
    except SQLAlchemyError as exc:
        raise SourceFileDatabaseWriteError("failed to list source files by checksum") from exc
    return [_row_to_record(row) for row in rows]


def insert_source_file_record(
    *,
    source_file_id: str,
    company_id: str,
    storage_key: str,
    original_filename: str | None,
    mime_type: str,
    file_size: int,
    checksum: str,
    source_channel: str,
    uploader_id: str,
) -> SourceFileRecord:
    """插入 source_files 记录并回读 DB 时间戳。"""

    engine = get_engine()
    try:
        with engine.begin() as connection:
            connection.execute(
                source_files.insert().values(
                    id=source_file_id,
                    company_id=company_id,
                    storage_key=storage_key,
                    original_filename=original_filename,
                    mime_type=mime_type,
                    file_size=file_size,
                    checksum=checksum,
                    source_channel=source_channel,
                    uploader_id=uploader_id,
                    download_url=build_download_url(source_file_id),
                )
            )
            row = (
                connection.execute(
                    select(source_files).where(source_files.c.id == source_file_id)
                )
                .mappings()
                .one()
            )
    except SQLAlchemyError as exc:
        raise SourceFileDatabaseWriteError("failed to insert source file record") from exc
    return _row_to_record(row)


def load_source_file_for_company(
    *,
    company_id: str,
    source_file_id: str,
) -> SourceFileRecord | None:
    """按 company scope 读取 source_file，跨公司统一表现为 not found。"""

    engine = get_engine()
    with engine.begin() as connection:
        row = (
            connection.execute(
                select(source_files).where(
                    source_files.c.company_id == company_id,
                    source_files.c.id == source_file_id,
                )
            )
            .mappings()
            .one_or_none()
        )
    return _row_to_record(row) if row is not None else None


def read_validated_source_file(record: SourceFileRecord) -> bytes:
    """读取下载内容，并校验 DB metadata 与本地文件一致。

    source_files 表已经声明原始文件可用于后续 OCR/流水任务。下载时若物理文件
    丢失或被篡改，不能静默重写或返回部分内容，否则会把不可信材料继续传播到下游。
    """

    path = resolve_storage_path(record.storage_key)
    if not path.exists() or not path.is_file():
        raise SourceFileStorageMissingError("source file storage object is missing")
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise SourceFileStorageMissingError("source file storage object is missing") from exc
    if len(content) != record.file_size:
        raise SourceFileStoredChecksumMismatchError("source file size does not match metadata")
    if hashlib.sha256(content).hexdigest() != record.checksum:
        raise SourceFileStoredChecksumMismatchError("source file checksum does not match metadata")
    return content


def _row_to_record(row: RowMapping) -> SourceFileRecord:
    return SourceFileRecord(
        source_file_id=str(row["id"]),
        company_id=str(row["company_id"]),
        storage_key=str(row["storage_key"]),
        original_filename=(
            str(row["original_filename"]) if row["original_filename"] is not None else None
        ),
        mime_type=str(row["mime_type"]),
        file_size=int(row["file_size"]),
        checksum=str(row["checksum"]),
        source_channel=str(row["source_channel"]),
        uploader_id=(
            str(row["uploader_id"]) if row["uploader_id"] is not None else None
        ),
        download_url=(
            str(row["download_url"]) if row["download_url"] is not None else None
        ),
        created_at=_to_iso_string(row["created_at"]),
    )


def _to_iso_string(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _safe_segment(value: str) -> str:
    normalized = _SAFE_SEGMENT_PATTERN.sub("_", value.strip())
    return normalized or "unknown"


def _safe_suffix(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    if not suffix or len(suffix) > 12:
        return ""
    if not re.fullmatch(r"\.[a-z0-9]+", suffix):
        return ""
    return suffix
