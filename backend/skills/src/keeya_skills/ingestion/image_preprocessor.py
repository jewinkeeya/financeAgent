from __future__ import annotations

import importlib
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Final, Literal

HEIC_CONVERSION_FAILED: Final = "HEIC_CONVERSION_FAILED"
IMAGE_QUALITY_TOO_LOW: Final = "IMAGE_QUALITY_TOO_LOW"
SCANNED_PDF_DETECTED: Final = "SCANNED_PDF_DETECTED"
SOURCE_FILE_SIZE_EXCEEDED: Final = "SOURCE_FILE_SIZE_EXCEEDED"

IMAGE_PREPROCESSOR_UNAVAILABLE: Final = "IMAGE_PREPROCESSOR_UNAVAILABLE"
IMAGE_PREPROCESSING_FAILED: Final = "IMAGE_PREPROCESSING_FAILED"
PDF_TEXT_EXTRACTION_UNAVAILABLE: Final = "PDF_TEXT_EXTRACTION_UNAVAILABLE"
UNSUPPORTED_PREPROCESSING_FORMAT: Final = "UNSUPPORTED_PREPROCESSING_FORMAT"

DESKTOP_MAX_FILE_SIZE_BYTES: Final = 50 * 1024 * 1024
TEAM_BOT_MAX_FILE_SIZE_BYTES: Final = 10 * 1024 * 1024
MIN_IMAGE_SIDE_PIXELS: Final = 200
MAX_IMAGE_LONG_SIDE_PIXELS: Final = 3072
PDF_MIN_PAGE_TEXT_CHARS: Final = 50
PDF_MIN_COMBINED_TEXT_CHARS: Final = 500
XLS_MIME_TYPE: Final = "application/vnd.ms-excel"
XLSX_MIME_TYPE: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

OcrPreprocessingStatus = Literal["ready", "terminal_error", "skipped"]


@dataclass(frozen=True, slots=True)
class OcrPreprocessingResult:
    status: OcrPreprocessingStatus
    source_path: Path
    output_path: Path | None
    error_code: str | None
    message: str | None
    metadata: dict[str, object]
    text_content: str | None = None
    table_content: list[list[list[str | None]]] | None = None

    @classmethod
    def ready(
        cls,
        *,
        source_path: Path,
        output_path: Path,
        metadata: dict[str, object],
        text_content: str | None = None,
        table_content: list[list[list[str | None]]] | None = None,
    ) -> OcrPreprocessingResult:
        # 中文注释：PDF 文本层内容只允许作为内存中的同步 dispatch 输入，
        # 表格内容同理只能作为同步参数传给解析 skill，不能进入 metadata；
        # metadata 会被 worker 写入检查明细和日志，不能持久化发票明细原文。
        return cls(
            status="ready",
            source_path=source_path,
            output_path=output_path,
            error_code=None,
            message=None,
            metadata=dict(metadata),
            text_content=text_content,
            table_content=table_content,
        )

    @classmethod
    def terminal_error(
        cls,
        *,
        source_path: Path,
        error_code: str,
        message: str,
        metadata: dict[str, object],
    ) -> OcrPreprocessingResult:
        return cls(
            status="terminal_error",
            source_path=source_path,
            output_path=None,
            error_code=error_code,
            message=message,
            metadata=dict(metadata),
            text_content=None,
        )

    @classmethod
    def skipped(
        cls,
        *,
        source_path: Path,
        error_code: str,
        message: str,
        metadata: dict[str, object],
    ) -> OcrPreprocessingResult:
        return cls(
            status="skipped",
            source_path=source_path,
            output_path=None,
            error_code=error_code,
            message=message,
            metadata=dict(metadata),
            text_content=None,
        )

    @property
    def should_dispatch(self) -> bool:
        return self.status != "terminal_error"

    def to_metadata(self) -> dict[str, object]:
        metadata: dict[str, object] = {
            "status": self.status,
            "source_path": str(self.source_path),
            "temporary_file_path": str(self.output_path) if self.output_path is not None else None,
            "error_code": self.error_code,
            "message": self.message,
        }
        metadata.update(self.metadata)
        return metadata


def preprocess_ocr_file(
    file_path: Path,
    *,
    source_channel: str,
    mime_type: str | None = None,
    file_size_bytes: int | None = None,
    temp_dir: Path | None = None,
) -> OcrPreprocessingResult:
    """预处理 OCR 原始文件，并用结果对象表达 terminal / fallback 边界。

    本模块不写数据库、不创建新的 source_file，也不调用 OCR 字段抽取。
    它只根据 PRD 的确定性文件规则生成同步 dispatch 可消费的临时文件或错误码。
    HEIC 依赖缺失属于确定性失败；非 HEIC 的环境缺失则返回 skipped，让 worker
    保留既有 OCR 尝试路径，避免因为新增预处理破坏旧流程。
    """

    source_path = Path(file_path)
    detected_format = _detect_format(source_path, mime_type=mime_type)
    resolved_size = file_size_bytes if file_size_bytes is not None else _safe_file_size(source_path)
    base_metadata = _base_metadata(
        detected_format=detected_format,
        source_channel=source_channel,
        file_size_bytes=resolved_size,
    )

    if resolved_size is not None and resolved_size > _limit_for_channel(source_channel):
        return OcrPreprocessingResult.terminal_error(
            source_path=source_path,
            error_code=SOURCE_FILE_SIZE_EXCEEDED,
            message="source file size exceeds OCR preprocessing limit",
            metadata=base_metadata,
        )

    if detected_format == "pdf":
        return _preprocess_pdf(source_path, metadata=base_metadata)
    if detected_format in {"xls", "xlsx"}:
        return _preprocess_structured_excel(
            source_path,
            metadata=base_metadata,
            mime_type=mime_type,
            detected_format=detected_format,
        )
    if detected_format == "heic":
        return _preprocess_heic(source_path, metadata=base_metadata, temp_dir=temp_dir)
    if detected_format in {"jpeg", "png"}:
        return _preprocess_image(
            source_path,
            metadata=base_metadata,
            converted=False,
            temp_dir=temp_dir,
            terminal_error_code=None,
        )

    return OcrPreprocessingResult.skipped(
        source_path=source_path,
        error_code=UNSUPPORTED_PREPROCESSING_FORMAT,
        message="source file format is not handled by OCR preprocessor",
        metadata=base_metadata,
    )


def _preprocess_structured_excel(
    source_path: Path,
    *,
    metadata: dict[str, object],
    mime_type: str | None,
    detected_format: str,
) -> OcrPreprocessingResult:
    # 中文注释：Excel 凭证不是图片/PDF 预处理对象，但 worker 只有在
    # preprocessing status=ready 时才会把可读文件路径传给 parse skill。
    # 因此这里把结构化 Excel 标记为“原文件即预处理产物”，让 service 的
    # deterministic parser 消费 source_path，同时不做任何 OCR 或业务字段抽取。
    canonical_mime_type = _canonical_excel_mime_type(
        detected_format=detected_format,
        mime_type=mime_type,
    )
    return OcrPreprocessingResult.ready(
        source_path=source_path,
        output_path=source_path,
        metadata={
            **metadata,
            "output_format": detected_format,
            "source_mime_type": canonical_mime_type,
        },
    )


def _preprocess_heic(
    source_path: Path,
    *,
    metadata: dict[str, object],
    temp_dir: Path | None,
) -> OcrPreprocessingResult:
    # HEIC 是 PRD 明确要求的转换路径。这里把 pillow-heif 或 Pillow 缺失
    # 视为确定性 `HEIC_CONVERSION_FAILED`，由 worker 直接收口，不降级到旧 OCR。
    heif_module = _load_heif_module()
    pillow_modules = _load_pillow_modules()
    if heif_module is None or pillow_modules is None:
        return OcrPreprocessingResult.terminal_error(
            source_path=source_path,
            error_code=HEIC_CONVERSION_FAILED,
            message="pillow-heif or Pillow is unavailable for HEIC conversion",
            metadata=metadata,
        )
    try:
        heif_module.register_heif_opener()
    except Exception as exc:  # noqa: BLE001
        return OcrPreprocessingResult.terminal_error(
            source_path=source_path,
            error_code=HEIC_CONVERSION_FAILED,
            message=f"failed to register HEIC decoder: {exc}",
            metadata=metadata,
        )

    return _preprocess_image(
        source_path,
        metadata=metadata,
        converted=True,
        temp_dir=temp_dir,
        terminal_error_code=HEIC_CONVERSION_FAILED,
    )


def _preprocess_image(
    source_path: Path,
    *,
    metadata: dict[str, object],
    converted: bool,
    temp_dir: Path | None,
    terminal_error_code: str | None,
) -> OcrPreprocessingResult:
    # 图片预处理只做 PRD 要求的确定性步骤：EXIF 转正、RGB 归一化、
    # 最小边长检查和临时 JPEG 输出。非 HEIC 图片如果 Pillow 不可用则 skipped，
    # worker 会继续旧 dispatch；HEIC 则使用 terminal_error_code 固定失败码。
    pillow_modules = _load_pillow_modules()
    if pillow_modules is None:
        if terminal_error_code is not None:
            return OcrPreprocessingResult.terminal_error(
                source_path=source_path,
                error_code=terminal_error_code,
                message="Pillow is unavailable for HEIC conversion",
                metadata=metadata,
            )
        return OcrPreprocessingResult.skipped(
            source_path=source_path,
            error_code=IMAGE_PREPROCESSOR_UNAVAILABLE,
            message="Pillow is unavailable for image preprocessing",
            metadata=metadata,
        )

    image_module, image_ops_module = pillow_modules
    opened_image: Any | None = None
    normalized_image: Any | None = None
    output_path: Path | None = None
    try:
        opened_image = image_module.open(source_path)
        normalized_image = image_ops_module.exif_transpose(opened_image)
        if getattr(normalized_image, "mode", None) != "RGB":
            normalized_image = normalized_image.convert("RGB")

        width, height = _image_size(normalized_image)
        image_metadata = {
            **metadata,
            "output_format": "jpeg",
            "converted": converted,
            "width": width,
            "height": height,
        }
        if width < MIN_IMAGE_SIDE_PIXELS or height < MIN_IMAGE_SIDE_PIXELS:
            return OcrPreprocessingResult.terminal_error(
                source_path=source_path,
                error_code=IMAGE_QUALITY_TOO_LOW,
                message="image resolution is below OCR preprocessing minimum",
                metadata=image_metadata,
            )

        if max(width, height) > MAX_IMAGE_LONG_SIDE_PIXELS:
            normalized_image.thumbnail(
                (MAX_IMAGE_LONG_SIDE_PIXELS, MAX_IMAGE_LONG_SIDE_PIXELS),
            )
            width, height = _image_size(normalized_image)
            image_metadata["width"] = width
            image_metadata["height"] = height
            image_metadata["resized"] = True

        output_path = _new_temp_jpeg_path(temp_dir)
        normalized_image.save(output_path, format="JPEG", quality=95)
        return OcrPreprocessingResult.ready(
            source_path=source_path,
            output_path=output_path,
            metadata=image_metadata,
        )
    except Exception as exc:  # noqa: BLE001
        if output_path is not None:
            _cleanup_path(output_path)
        if terminal_error_code is not None:
            return OcrPreprocessingResult.terminal_error(
                source_path=source_path,
                error_code=terminal_error_code,
                message=f"image conversion failed: {exc}",
                metadata=metadata,
            )
        return OcrPreprocessingResult.skipped(
            source_path=source_path,
            error_code=IMAGE_PREPROCESSING_FAILED,
            message=f"image preprocessing failed: {exc}",
            metadata=metadata,
        )
    finally:
        _close_image(normalized_image)
        if normalized_image is not opened_image:
            _close_image(opened_image)


def _preprocess_pdf(source_path: Path, *, metadata: dict[str, object]) -> OcrPreprocessingResult:
    # PDF 只做输入分流：电子 PDF 的可用文本层随 dispatch 进入确定性解析；
    # 扫描件/稀疏文本 PDF 不再 terminal fail，而是保留原 PDF 交给视觉 OCR provider。
    # pdfplumber 缺失属于环境能力不足，worker 可 fallback 到旧 dispatch。
    pdf_content = _extract_pdf_content(source_path)
    if pdf_content is None:
        return OcrPreprocessingResult.skipped(
            source_path=source_path,
            error_code=PDF_TEXT_EXTRACTION_UNAVAILABLE,
            message="pdfplumber is unavailable for PDF text probing",
            metadata=metadata,
        )

    page_texts, page_tables = pdf_content
    # 中文注释：文本层可用性探测需要压缩空白，避免 PDF 版式中的碎换行影响长度阈值；
    # 但 dispatch 给发票解析器的正文必须保留原始行边界，否则 `Rēķina Nr.`、
    # `Saņēmējs`、`PVN reģ. nr.` 这类标签会被压成整页一行并丢失上下文。
    normalized_pages = [" ".join(page.split()) for page in page_texts]
    combined_text_for_probe = "\n".join(normalized_pages)
    dispatch_pages = [page.strip() for page in page_texts if page.strip()]
    combined_text = "\n".join(dispatch_pages)
    pdf_metadata = {
        **metadata,
        "output_format": "pdf",
        "converted": False,
        "width": None,
        "height": None,
        "pdf_page_count": len(normalized_pages),
        "pdf_text_character_count": len(combined_text_for_probe),
    }
    text_layer_usable = (
        bool(normalized_pages)
        and all(len(page) >= PDF_MIN_PAGE_TEXT_CHARS for page in normalized_pages)
        and len(combined_text_for_probe) > PDF_MIN_COMBINED_TEXT_CHARS
        and any(character.isdigit() for character in combined_text_for_probe)
    )
    if not text_layer_usable:
        return OcrPreprocessingResult.ready(
            source_path=source_path,
            output_path=source_path,
            metadata={**pdf_metadata, "pdf_text_usable": False},
            table_content=page_tables or None,
        )

    return OcrPreprocessingResult.ready(
        source_path=source_path,
        output_path=source_path,
        metadata={**pdf_metadata, "pdf_text_usable": True},
        text_content=combined_text,
        table_content=page_tables or None,
    )


def _detect_format(source_path: Path, *, mime_type: str | None) -> str:
    suffix = source_path.suffix.lower()
    lowered_mime = (mime_type or "").split(";", 1)[0].strip().lower()
    head = _read_head(source_path)
    if suffix == ".pdf" or "pdf" in lowered_mime or head.startswith(b"%PDF"):
        return "pdf"
    if suffix == ".xls" or lowered_mime == XLS_MIME_TYPE:
        return "xls"
    if suffix == ".xlsx" or lowered_mime == XLSX_MIME_TYPE:
        return "xlsx"
    if (
        suffix in {".heic", ".heif"}
        or "heic" in lowered_mime
        or "heif" in lowered_mime
        or _head_has_heic_brand(head)
    ):
        return "heic"
    if suffix in {".jpg", ".jpeg"} or "jpeg" in lowered_mime or head.startswith(b"\xff\xd8"):
        return "jpeg"
    if suffix == ".png" or "png" in lowered_mime or head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    return "unknown"


def _canonical_excel_mime_type(*, detected_format: str, mime_type: str | None) -> str:
    normalized_mime_type = (mime_type or "").split(";", 1)[0].strip().lower()
    if normalized_mime_type in {XLS_MIME_TYPE, XLSX_MIME_TYPE}:
        return normalized_mime_type
    if detected_format == "xls":
        return XLS_MIME_TYPE
    return XLSX_MIME_TYPE


def _base_metadata(
    *,
    detected_format: str,
    source_channel: str,
    file_size_bytes: int | None,
) -> dict[str, object]:
    return {
        "original_format": detected_format,
        "source_channel": source_channel,
        "file_size_bytes": file_size_bytes,
    }


def _extract_pdf_content(
    source_path: Path,
) -> tuple[list[str], list[list[list[str | None]]]] | None:
    pdfplumber_module = _load_pdfplumber_module()
    if pdfplumber_module is None:
        return None
    page_texts: list[str] = []
    page_tables: list[list[list[str | None]]] = []
    with pdfplumber_module.open(str(source_path)) as pdf:
        pages = getattr(pdf, "pages", [])
        for page in pages:
            page_texts.append(str(page.extract_text() or ""))
            for table in page.extract_tables() or []:
                # 中文注释：表格单元格可能包含供应商名、商品描述和金额。
                # 这里只做 str/None 规范化，后续解析仍在 skill 层完成，避免
                # 预处理模块持有业务字段语义。
                page_tables.append(
                    [
                        [
                            cell if cell is None or isinstance(cell, str) else str(cell)
                            for cell in row
                        ]
                        for row in table
                    ]
                )
    return page_texts, page_tables


def _load_pillow_modules() -> tuple[Any, Any] | None:
    try:
        image_module = importlib.import_module("PIL.Image")
        image_ops_module = importlib.import_module("PIL.ImageOps")
    except ModuleNotFoundError:
        return None
    return image_module, image_ops_module


def _load_heif_module() -> Any | None:
    try:
        return importlib.import_module("pillow_heif")
    except ModuleNotFoundError:
        return None


def _load_pdfplumber_module() -> ModuleType | None:
    try:
        return importlib.import_module("pdfplumber")
    except ModuleNotFoundError:
        return None


def _limit_for_channel(source_channel: str) -> int:
    if source_channel.lower() in {"team_bot", "teams_bot"}:
        return TEAM_BOT_MAX_FILE_SIZE_BYTES
    return DESKTOP_MAX_FILE_SIZE_BYTES


def _image_size(image: Any) -> tuple[int, int]:
    size = getattr(image, "size", None)
    if (
        isinstance(size, tuple)
        and len(size) == 2
        and isinstance(size[0], int)
        and isinstance(size[1], int)
    ):
        return size
    raise ValueError("Pillow image did not expose a valid size")


def _new_temp_jpeg_path(temp_dir: Path | None) -> Path:
    with tempfile.NamedTemporaryFile(
        suffix=".jpg",
        prefix="keeya-ocr-preprocessed-",
        dir=temp_dir,
        delete=False,
    ) as handle:
        return Path(handle.name)


def _read_head(source_path: Path) -> bytes:
    try:
        with source_path.open("rb") as handle:
            return handle.read(64)
    except OSError:
        return b""


def _safe_file_size(source_path: Path) -> int | None:
    try:
        return source_path.stat().st_size
    except OSError:
        return None


def _head_has_heic_brand(head: bytes) -> bool:
    return any(brand in head[:32] for brand in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypmsf1"))


def _close_image(image: Any | None) -> None:
    if image is None:
        return
    close = getattr(image, "close", None)
    if callable(close):
        close()


def _cleanup_path(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return
