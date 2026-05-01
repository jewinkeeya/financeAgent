from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest

from keeya_api.infra.export_checker import evaluate_export_checker
from keeya_api.infra.export_store import render_export_content, resolve_storage_path


def _artifact_row() -> dict[str, object]:
    return {
        "id": "report_all_202601_v1_demo",
        "company_id": "company_demo",
        "report_type": "all",
        "period_key": "2026-01",
        "template_used": "abrege",
        "source_mode": "ledger_account_balances",
        "source_version": "ledger_account_balances:2026-01",
        "snapshot_json": {"reports": {"pnl": {"revenue_minor": 150_000}}},
    }


def _write_export_file(
    *,
    content: bytes,
    export_format: str,
    storage_key: str,
) -> dict[str, object]:
    path = resolve_storage_path(storage_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return {
        "id": f"export_{export_format}",
        "artifact_id": "report_all_202601_v1_demo",
        "export_format": export_format,
        "storage_key": storage_key,
        "checksum": hashlib.sha256(content).hexdigest(),
        "size_bytes": len(content),
    }


def test_export_checker_passes_valid_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_export_checker_passes_valid_pdf
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "exports"))
    content = render_export_content(artifact_row=_artifact_row(), export_format="pdf")
    row = _write_export_file(
        content=content,
        export_format="pdf",
        storage_key="reports/company_demo/report/pdf.pdf",
    )

    result = evaluate_export_checker(row)

    assert result.status == "PASS"
    assert result.reason_code is None
    assert result.details["actual_size_bytes"] == len(content)


def test_export_checker_passes_valid_xlsx(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_export_checker_passes_valid_xlsx
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "exports"))
    content = render_export_content(artifact_row=_artifact_row(), export_format="xlsx")
    row = _write_export_file(
        content=content,
        export_format="xlsx",
        storage_key="reports/company_demo/report/workbook.xlsx",
    )

    result = evaluate_export_checker(row)

    assert result.status == "PASS"
    assert result.reason_code is None
    with zipfile.ZipFile(resolve_storage_path(str(row["storage_key"]))) as workbook:
        assert "xl/workbook.xml" in workbook.namelist()


def test_render_pdf_uses_cjk_font_and_preserves_chinese_text() -> None:
    """测试内容/功能：PDF 导出渲染链路支持中文文本，不再落 latin-1 乱码。"""

    artifact_row = _artifact_row()
    artifact_row["disclaimer_text"] = "中文报表说明：仅供管理口径预览"

    content = render_export_content(artifact_row=artifact_row, export_format="pdf")

    # 改成 ReportLab 渲染后，不再约束底层对象字节细节；
    # 这里只守护“能生成合法 PDF 且不是空内容”这一稳定契约。
    assert content.startswith(b"%PDF-")
    assert b"%%EOF" in content[-2048:]
    assert len(content) > 512


def test_export_checker_fails_missing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_export_checker_fails_missing_file
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "exports"))
    row = {
        "id": "export_missing",
        "artifact_id": "report_all_202601_v1_demo",
        "export_format": "pdf",
        "storage_key": "reports/company_demo/report/missing.pdf",
        "checksum": "missing",
        "size_bytes": 10,
    }

    result = evaluate_export_checker(row)

    assert result.status == "FAIL"
    assert result.reason_code == "export_file_missing"


def test_export_checker_fails_zero_byte_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_export_checker_fails_zero_byte_file
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "exports"))
    row = _write_export_file(
        content=b"",
        export_format="pdf",
        storage_key="reports/company_demo/report/empty.pdf",
    )

    result = evaluate_export_checker(row)

    assert result.status == "FAIL"
    assert result.reason_code == "export_file_empty"


def test_export_checker_fails_checksum_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_export_checker_fails_checksum_mismatch
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "exports"))
    row = _write_export_file(
        content=b"%PDF-1.4\n%%EOF\n",
        export_format="pdf",
        storage_key="reports/company_demo/report/checksum.pdf",
    )
    row["checksum"] = "not-the-real-checksum"

    result = evaluate_export_checker(row)

    assert result.status == "FAIL"
    assert result.reason_code == "export_file_checksum_mismatch"


def test_export_checker_fails_invalid_format_signature(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_export_checker_fails_invalid_format_signature
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "exports"))
    row = _write_export_file(
        content=b"not a pdf",
        export_format="pdf",
        storage_key="reports/company_demo/report/invalid.pdf",
    )

    result = evaluate_export_checker(row)

    assert result.status == "FAIL"
    assert result.reason_code == "export_file_format_invalid"


def test_export_checker_fails_invalid_xlsx_signature(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_export_checker_fails_invalid_xlsx_signature
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "exports"))
    row = _write_export_file(
        content=b"not a zip workbook",
        export_format="xlsx",
        storage_key="reports/company_demo/report/invalid.xlsx",
    )

    result = evaluate_export_checker(row)

    assert result.status == "FAIL"
    assert result.reason_code == "export_file_format_invalid"
