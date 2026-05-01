from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection, RowMapping

from keeya_contracts.shared import ReportExportFileContract
from migrations.schema import export_files, report_artifacts

EXPORT_PREPARE_JOB_TYPE = "export_prepare"
PDF_EXPORT_MIME = "application/pdf"
XLSX_EXPORT_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SUPPORTED_EXPORT_FORMATS = {"pdf", "xlsx"}
DEFAULT_EXPORT_STORE_DIR = "output/export_files"
PDF_FONT_ENV_KEY = "KEEYA_PDF_FONT_PATH"
PDF_FONT_NAME = "KeeyaReportCjkFont"

_PDF_FONT_REGISTER_LOCK = RLock()
_PDF_FONT_CACHE: str | None = None
_PDF_FONT_SOURCE_CACHE: str | None = None
_PDF_FONT_BANNER_PRINTED = False


class ExportFileStorageMissingError(Exception):
    """Raised when DB metadata points to a file that no longer exists."""


class ExportFileChecksumMismatchError(Exception):
    """Raised when a file exists but no longer matches the persisted checksum."""


def get_report_artifact_by_id(
    connection: Connection,
    *,
    artifact_id: str,
) -> RowMapping | None:
    """按 artifact id 全局读取报表 artifact。

    prepare/download 的跨公司错误必须返回 403 并落审计。这里不能只做
    company-scoped 查询，否则跨公司 artifact 会被误判为 404，既不满足验收，也会丢失
    “目标存在但公司不匹配”的安全审计信号。
    """

    return (
        connection.execute(select(report_artifacts).where(report_artifacts.c.id == artifact_id))
        .mappings()
        .one_or_none()
    )


def list_export_file_rows_for_artifact(
    connection: Connection,
    *,
    company_id: str,
    artifact_id: str,
) -> list[RowMapping]:
    """读取某个 artifact 已准备完成的正式导出文件。"""

    rows = (
        connection.execute(
            select(export_files)
            .where(
                export_files.c.company_id == company_id,
                export_files.c.artifact_id == artifact_id,
            )
            .order_by(export_files.c.generated_at.desc(), export_files.c.export_format.asc())
        )
        .mappings()
        .all()
    )
    return list(rows)


def get_export_file_by_unique_key(
    connection: Connection,
    *,
    company_id: str,
    artifact_id: str,
    export_format: str,
    source_version: str,
) -> RowMapping | None:
    """按 PRD 幂等键读取正式导出文件。"""

    return (
        connection.execute(
            select(export_files).where(
                export_files.c.company_id == company_id,
                export_files.c.job_type == EXPORT_PREPARE_JOB_TYPE,
                export_files.c.artifact_id == artifact_id,
                export_files.c.export_format == export_format,
                export_files.c.source_version == source_version,
            )
        )
        .mappings()
        .one_or_none()
    )


def get_export_file_by_id(
    connection: Connection,
    *,
    company_id: str,
    artifact_id: str,
    export_id: str,
) -> RowMapping | None:
    """按下载路径中的 export_id 读取正式文件元数据。"""

    return (
        connection.execute(
            select(export_files).where(
                export_files.c.company_id == company_id,
                export_files.c.artifact_id == artifact_id,
                export_files.c.id == export_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def insert_export_file(
    connection: Connection,
    *,
    payload: dict[str, object],
) -> None:
    """插入 checker 通过后的正式导出文件记录。"""

    connection.execute(export_files.insert().values(**payload))


def export_file_row_to_contract(row: RowMapping) -> ReportExportFileContract:
    """把 `export_files` row 转成既有 shared contract（共享导出文件契约）。"""

    return ReportExportFileContract(
        export_id=str(row["id"]),
        export_format=str(row["export_format"]),
        file_name=str(row["file_name"]),
        mime_type=str(row["mime_type"]),
        storage_key=str(row["storage_key"]),
        download_url=str(row["download_url"]),
        checksum=str(row["checksum"]),
        size_bytes=int(row["size_bytes"]),
        generated_at=_datetime_to_iso(row["generated_at"]),
    )


def build_export_id(
    *,
    company_id: str,
    artifact_id: str,
    export_format: str,
    source_version: str,
) -> str:
    """生成稳定 export id，确保幂等回放时不会漂移。"""

    digest = hashlib.sha256(
        f"{company_id}:{artifact_id}:{export_format}:{source_version}".encode()
    ).hexdigest()[:24]
    return f"export_{digest}"


def build_export_job_id(
    *,
    company_id: str,
    artifact_id: str,
    export_format: str,
    source_version: str,
) -> str:
    """生成稳定 job id；已有同 dedupe job 时仍以 DB row 为准。"""

    digest = hashlib.sha256(
        f"job:{company_id}:{artifact_id}:{export_format}:{source_version}".encode()
    ).hexdigest()[:24]
    return f"job_export_{digest}"


def build_export_file_name(*, artifact_row: RowMapping, export_format: str) -> str:
    """按 artifact metadata 生成用户可理解的文件名。"""

    report_type = str(artifact_row["report_type"])
    period_from = _compact_date_token(artifact_row.get("period_from"))
    period_to = _compact_date_token(artifact_row.get("period_to"))
    period_range = (
        f"{period_from}-{period_to}"
        if period_from and period_to
        else str(artifact_row["period_key"]).replace("/", "-")
    )
    version_no = int(artifact_row["version_no"])
    return f"report_{report_type}_{period_range}_v{version_no}.{export_format}"


def build_download_url(*, artifact_id: str, export_id: str) -> str:
    return f"/api/reports/{artifact_id}/export/files/{export_id}"


def build_storage_key(
    *,
    company_id: str,
    artifact_id: str,
    export_id: str,
    file_name: str,
) -> str:
    return f"reports/{company_id}/{artifact_id}/{export_id}/{file_name}"


def _compact_date_token(value: object) -> str:
    """把日期/时间文本压缩成 `yyyymmdd`，用于文件名。"""

    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) >= 8:
        return digits[:8]
    return ""


def resolve_export_store_root() -> Path:
    """返回本地导出文件根目录。

    demo 阶段本地文件系统就是正式存储实现，因此必须通过环境变量隔离
    测试与运行时目录，避免把测试文件写进仓库或与真实 demo 数据互相污染。
    """

    return Path(os.environ.get("KEYYA_EXPORT_STORE_DIR", DEFAULT_EXPORT_STORE_DIR))


def resolve_storage_path(storage_key: str) -> Path:
    root = resolve_export_store_root().resolve()
    path = (root / storage_key).resolve()
    if root != path and root not in path.parents:
        raise ValueError("storage key escapes export store root")
    return path


def write_export_bytes(*, storage_key: str, content: bytes) -> tuple[str, int]:
    """写入正式导出文件并返回 checksum/size。"""

    path = resolve_storage_path(storage_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return hashlib.sha256(content).hexdigest(), len(content)


def assert_export_file_integrity(row: RowMapping) -> bytes:
    """校验正式文件仍可交付，并返回文件 bytes。

    下载与幂等复用都必须先做完整性校验。若 DB 已经声称存在正式文件，
    但物理文件丢失或 checksum 改变，不能自动覆盖重生成，否则会掩盖存储一致性事故。
    """

    path = resolve_storage_path(str(row["storage_key"]))
    if not path.exists() or not path.is_file():
        raise ExportFileStorageMissingError(str(path))
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != str(row["checksum"]):
        raise ExportFileChecksumMismatchError(str(path))
    if len(content) != int(row["size_bytes"]):
        raise ExportFileChecksumMismatchError(str(path))
    return content


def render_export_content(*, artifact_row: RowMapping, export_format: str) -> bytes:
    """把 artifact 快照渲染成最小真实文件。"""

    summary_rows = _artifact_summary_rows(artifact_row)
    if export_format == "pdf":
        return _render_minimal_pdf(summary_rows)
    if export_format == "xlsx":
        return _render_minimal_xlsx(summary_rows)
    raise ValueError(f"unsupported export format: {export_format}")


def build_export_payload(
    *,
    artifact_row: RowMapping,
    job_id: str,
    export_format: str,
    checksum: str,
    size_bytes: int,
    generated_at: datetime,
) -> dict[str, object]:
    """构造 `export_files` insert payload。"""

    company_id = str(artifact_row["company_id"])
    artifact_id = str(artifact_row["id"])
    source_version = str(artifact_row["source_version"])
    export_id = build_export_id(
        company_id=company_id,
        artifact_id=artifact_id,
        export_format=export_format,
        source_version=source_version,
    )
    file_name = build_export_file_name(artifact_row=artifact_row, export_format=export_format)
    storage_key = build_storage_key(
        company_id=company_id,
        artifact_id=artifact_id,
        export_id=export_id,
        file_name=file_name,
    )
    return {
        "id": export_id,
        "company_id": company_id,
        "job_id": job_id,
        "artifact_id": artifact_id,
        "job_type": EXPORT_PREPARE_JOB_TYPE,
        "export_format": export_format,
        "source_version": source_version,
        "file_name": file_name,
        "mime_type": PDF_EXPORT_MIME if export_format == "pdf" else XLSX_EXPORT_MIME,
        "storage_key": storage_key,
        "download_url": build_download_url(artifact_id=artifact_id, export_id=export_id),
        "checksum": checksum,
        "size_bytes": size_bytes,
        "verification_status": "PASS",
        "generated_at": generated_at,
        "created_at": generated_at,
        "updated_at": generated_at,
    }


def _artifact_summary_rows(artifact_row: RowMapping) -> list[tuple[str, str]]:
    snapshot = artifact_row.get("snapshot_json")
    snapshot_payload = snapshot if isinstance(snapshot, dict) else {}
    snapshot_text = json.dumps(snapshot_payload, sort_keys=True)
    rows: list[tuple[str, str]] = [
        ("artifact_id", str(artifact_row["id"])),
        ("report_type", str(artifact_row["report_type"])),
        ("period_key", str(artifact_row["period_key"])),
        ("template_used", str(artifact_row["template_used"])),
        ("source_mode", str(artifact_row["source_mode"])),
        ("source_version", str(artifact_row["source_version"])),
        ("snapshot_sha256", hashlib.sha256(snapshot_text.encode("utf-8")).hexdigest()),
    ]
    rows.extend(_snapshot_metadata_rows(snapshot_payload))
    rows.extend(_snapshot_key_figure_rows(snapshot_payload))
    rows.extend(_issue_rows("warning", artifact_row.get("warnings_json")))
    rows.extend(_issue_rows("error", artifact_row.get("errors_json")))
    disclaimer = artifact_row.get("disclaimer_text")
    if isinstance(disclaimer, str) and disclaimer.strip():
        rows.append(("disclaimer", disclaimer.strip()))
    max_rows = 180
    if len(rows) > max_rows:
        rows = [
            *rows[:max_rows],
            ("truncated", f"output truncated to first {max_rows} rows"),
        ]
    return rows


def _snapshot_metadata_rows(snapshot_payload: dict[str, object]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for key in ("snapshot_id", "rule_version", "engine_version", "source_mode"):
        value = snapshot_payload.get(key)
        if isinstance(value, str) and value.strip():
            rows.append((key, value.strip()))
    template_plan = snapshot_payload.get("template_plan")
    if isinstance(template_plan, dict):
        for key in ("template_used", "pnl_template", "bilan_template"):
            value = template_plan.get(key)
            if isinstance(value, str) and value.strip():
                rows.append((f"template_plan.{key}", value.strip()))
    return rows


def _snapshot_key_figure_rows(snapshot_payload: dict[str, object]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    raw_reports = snapshot_payload.get("reports")
    reports = raw_reports if isinstance(raw_reports, dict) else {}
    for report_name, report_payload in sorted(reports.items()):
        if not isinstance(report_payload, dict):
            continue
        #         # 导出文件需要体现“可读业务结果”，不能只输出 artifact 元数据。
        # 这里优先落关键金额字段（*_minor）和 key_figures，保证 PDF/XLSX
        # 至少能被财务同学用于人工校验与追溯。
        for key, value in sorted(report_payload.items()):
            if key.endswith("_minor") and isinstance(value, (int, float)):
                rows.append((f"{report_name}.{key}", _minor_to_display(value)))
        key_figures = report_payload.get("key_figures")
        if isinstance(key_figures, dict):
            for key, value in sorted(key_figures.items()):
                if isinstance(value, (int, float)):
                    rows.append((f"{report_name}.key_figures.{key}", _minor_to_display(value)))
                elif value is not None:
                    rows.append((f"{report_name}.key_figures.{key}", str(value)))
    return rows


def _issue_rows(issue_kind: str, raw_issues: object) -> list[tuple[str, str]]:
    issues = raw_issues if isinstance(raw_issues, list) else []
    rows: list[tuple[str, str]] = []
    for index, issue in enumerate(issues, start=1):
        if not isinstance(issue, dict):
            continue
        code = str(issue.get("code") or f"{issue_kind}_{index}")
        message = str(issue.get("message") or "")
        severity = str(issue.get("severity") or issue_kind)
        rows.append((f"{issue_kind}.{index}.code", code))
        rows.append((f"{issue_kind}.{index}.severity", severity))
        if message:
            rows.append((f"{issue_kind}.{index}.message", message))
    return rows


def _minor_to_display(value: int | float) -> str:
    # 报表快照中的 *_minor 按“分”存储，导出时统一换算成两位小数。
    return f"{float(value) / 100:.2f}"


def _render_minimal_pdf(rows: list[tuple[str, str]]) -> bytes:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfgen import canvas
    except ModuleNotFoundError as exc:
        raise RuntimeError("reportlab_not_installed_for_pdf_export") from exc

    lines = ["Keeya report export", *[f"{key}: {value}" for key, value in rows]]
    font_name = _ensure_pdf_text_font_registered()
    font_size = 10
    line_height = 14
    left_margin = 36
    top_margin = 36
    bottom_margin = 36
    page_width, page_height = A4
    max_line_width = page_width - left_margin * 2

    buffer = io.BytesIO()
    pdf_canvas = canvas.Canvas(buffer, pagesize=A4, pageCompression=1)
    pdf_canvas.setFont(font_name, font_size)

    y = page_height - top_margin
    for line in lines:
        for wrapped_line in _wrap_pdf_line(
            text=line,
            font_name=font_name,
            font_size=font_size,
            max_width=max_line_width,
            pdfmetrics_module=pdfmetrics,
        ):
            if y < bottom_margin:
                pdf_canvas.showPage()
                pdf_canvas.setFont(font_name, font_size)
                y = page_height - top_margin
            pdf_canvas.drawString(left_margin, y, wrapped_line)
            y -= line_height

    pdf_canvas.save()
    return buffer.getvalue()


def _render_minimal_xlsx(rows: list[tuple[str, str]]) -> bytes:
    sheet_rows = [
        '<row r="1"><c r="A1" t="inlineStr"><is><t>Key</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>Value</t></is></c></row>'
    ]
    for index, (key, value) in enumerate(rows, start=2):
        sheet_rows.append(
            f'<row r="{index}">'
            f'<c r="A{index}" t="inlineStr"><is><t>{_xml_escape(key)}</t></is></c>'
            f'<c r="B{index}" t="inlineStr"><is><t>{_xml_escape(value)}</t></is></c>'
            "</row>"
        )
    worksheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + "".join(sheet_rows) + "</sheetData></worksheet>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Export" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as workbook_zip:
        workbook_zip.writestr("[Content_Types].xml", content_types)
        workbook_zip.writestr("_rels/.rels", root_rels)
        workbook_zip.writestr("xl/workbook.xml", workbook)
        workbook_zip.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        workbook_zip.writestr("xl/worksheets/sheet1.xml", worksheet)
    return buffer.getvalue()


def _ensure_pdf_text_font_registered() -> str:
    """注册 PDF 渲染字体，优先使用 TTF 中文字体，避免中英混排异常。"""

    global _PDF_FONT_CACHE, _PDF_FONT_SOURCE_CACHE
    with _PDF_FONT_REGISTER_LOCK:
        if _PDF_FONT_CACHE:
            _print_pdf_font_banner_once()
            return _PDF_FONT_CACHE
        try:
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.cidfonts import UnicodeCIDFont
            from reportlab.pdfbase.ttfonts import TTFont
        except ModuleNotFoundError as exc:
            raise RuntimeError("reportlab_not_installed_for_pdf_export") from exc

        errors: list[str] = []
        for font_path in _resolve_pdf_ttf_font_candidates():
            if not font_path.exists() or not font_path.is_file():
                continue
            try:
                pdfmetrics.registerFont(TTFont(PDF_FONT_NAME, str(font_path)))
                _PDF_FONT_CACHE = PDF_FONT_NAME
                _PDF_FONT_SOURCE_CACHE = str(font_path.resolve())
                _print_pdf_font_banner_once()
                return _PDF_FONT_CACHE
            except Exception as exc:  # pragma: no cover - 依赖运行时字体文件
                errors.append(f"{font_path}: {exc}")

        # 兜底走 ReportLab 内建 CJK 字体，确保无 TTF 时也能输出中文。
        fallback_font_name = "STSong-Light"
        try:
            if fallback_font_name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(UnicodeCIDFont(fallback_font_name))
            _PDF_FONT_CACHE = fallback_font_name
            _PDF_FONT_SOURCE_CACHE = "reportlab_builtin_cid_font"
            _print_pdf_font_banner_once()
            return _PDF_FONT_CACHE
        except Exception as exc:  # pragma: no cover - 极端环境兜底
            detail = "; ".join(errors) if errors else "no_available_ttf_font_candidate"
            raise RuntimeError(f"pdf_font_registration_failed: {detail}") from exc


def _print_pdf_font_banner_once() -> None:
    """打印当前 PDF 导出生效字体，便于排查中英文渲染问题。"""

    global _PDF_FONT_BANNER_PRINTED
    if _PDF_FONT_BANNER_PRINTED:
        return
    font_name = _PDF_FONT_CACHE or "unknown"
    font_source = _PDF_FONT_SOURCE_CACHE or "unknown"
    print(f"[报表PDF字体] 生效字体: {font_name}")
    print(f"[报表PDF字体] 字体来源: {font_source}")
    _PDF_FONT_BANNER_PRINTED = True


def _resolve_pdf_ttf_font_candidates() -> list[Path]:
    """收集可用中文 TTF/TTC 候选路径，按优先级返回。"""

    env_path = os.environ.get(PDF_FONT_ENV_KEY, "").strip()
    backend_root = Path(__file__).resolve().parents[4]
    candidates = [
        Path(env_path).expanduser() if env_path else None,
        backend_root / "assets/fonts/NotoSansSC-Regular.ttf",
        Path("/Library/Fonts/Arial Unicode.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
        Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
        Path("/System/Library/Fonts/STHeiti Light.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJKSC-Regular.otf"),
        Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    ]
    deduped: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate is None:
            continue
        normalized = str(candidate.resolve()) if candidate.exists() else str(candidate)
        if normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(candidate)
    return deduped


def _wrap_pdf_line(
    *,
    text: str,
    font_name: str,
    font_size: float,
    max_width: float,
    pdfmetrics_module: Any,
) -> list[str]:
    """按渲染宽度拆行，避免长文本超出页面右边界。"""

    if not text:
        return [""]
    if pdfmetrics_module.stringWidth(text, font_name, font_size) <= max_width:
        return [text]

    lines: list[str] = []
    current_line = ""
    for ch in text:
        candidate = f"{current_line}{ch}"
        if pdfmetrics_module.stringWidth(candidate, font_name, font_size) <= max_width:
            current_line = candidate
            continue
        if current_line:
            lines.append(current_line)
            current_line = ch
        else:
            lines.append(ch)
            current_line = ""
    if current_line:
        lines.append(current_line)
    return lines


def _xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _datetime_to_iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return normalized.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    return None
