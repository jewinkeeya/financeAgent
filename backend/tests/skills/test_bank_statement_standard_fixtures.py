from __future__ import annotations

from pathlib import Path

import pytest
from reportlab.pdfgen import canvas

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.bank_statement_pdf_text_extractor import (
    extract_bank_statement_pdf_text,
)
from keeya_skills.ingestion.bank_statement_service import run_parse_bank_statement

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "bank_statement" / "generated_fr_statement"


def _build_context() -> SkillContext:
    # 中文注释：这批 fixture 是给银行流水主链提供的“可成功解析”基础数据。
    # 使用 finance/desktop/fr-FR 上下文，贴近 PRD08 中财务桌面端导入流水的入口条件。
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


@pytest.mark.parametrize(
    ("file_name", "mime_type"),
    [
        ("fr_bank_statement_demo.csv", "text/csv"),
        ("fr_bank_statement_demo.ofx", "application/x-ofx"),
    ],
)
def test_generated_bank_statement_text_fixtures_pass_current_checker(
    file_name: str,
    mime_type: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_generated_bank_statement_text_fixtures_pass_current_checker
    这组样例是下游流程的成功态基础数据，必须保持 CSV/OFX 都能被当前确定性
    parser + checker 识别为 PASS；若失败，说明基础流水 fixture 或 checker 契约发生回归。
    """
    fixture_path = FIXTURE_DIR / file_name

    result = run_parse_bank_statement(
        _build_context(),
        {
            "source_file_id": f"fixture_{fixture_path.suffix.lstrip('.')}",
            "file_name": file_name,
            "mime_type": mime_type,
            "file_text": fixture_path.read_text(encoding="utf-8"),
        },
    )

    payload = result.payload
    checker = dict(payload["checker"])
    context = dict(payload["context"])

    assert result.status == "succeeded"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert checker["required_action_type"] is None
    assert checker["failure_type"] is None
    assert len(payload["transactions"]) == 8
    assert context["statement_period_start"] == "2026-03-03"
    assert context["statement_period_end"] == "2026-03-29"
    assert context["transaction_count"] == 8


def test_generated_bank_statement_pdf_fixture_passes_text_layer_checker() -> None:
    """
    测试说明：
    测试场景标识：
    test_generated_bank_statement_pdf_fixture_passes_text_layer_checker
    PDF fixture 必须覆盖真实 PDF 字节路径：先由 text-layer extractor 读取电子版文本，
    再进入银行流水 parser/checker。这样能防止只维护 `.pdf.txt` 替身而遗漏 PDF 上传路径。
    """
    fixture_path = FIXTURE_DIR / "fr_bank_statement_demo.pdf"
    extraction = extract_bank_statement_pdf_text(fixture_path.read_bytes())

    assert extraction.reason_code is None
    assert extraction.text is not None
    assert extraction.page_count == 1
    assert extraction.extracted_char_count >= 50

    result = run_parse_bank_statement(
        _build_context(),
        {
            "source_file_id": "fixture_pdf",
            "file_name": fixture_path.name,
            "mime_type": "application/pdf",
            "file_text": extraction.text,
        },
    )

    payload = result.payload
    checker = dict(payload["checker"])
    context = dict(payload["context"])

    assert result.status == "succeeded"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert checker["required_action_type"] is None
    assert checker["failure_type"] is None
    assert len(payload["transactions"]) == 8
    assert context["source_format"] == "pdf"
    assert context["statement_period_start"] == "2026-03-03"
    assert context["statement_period_end"] == "2026-03-29"
    assert context["transaction_count"] == 8
    assert context["closing_balance"] == 10221.7


def test_bank_statement_pdf_text_extractor_accepts_annual_statement_page_count(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_pdf_text_extractor_accepts_annual_statement_page_count
    真实银行年度流水可能超过 20 页。电子 PDF 有稳定文本层时，extractor 应完整
    读取并交给 parser/checker，而不是在页数预检阶段提前返回 PAGE_LIMIT。
    """
    fixture_path = tmp_path / "annual_statement.pdf"
    pdf = canvas.Canvas(str(fixture_path))
    for page_number in range(1, 25):
        pdf.drawString(72, 760, f"Annual statement page {page_number}")
        pdf.drawString(72, 740, f"01.01.20 Sample transaction ET{page_number:04d} {page_number}.00")
        pdf.showPage()
    pdf.save()

    extraction = extract_bank_statement_pdf_text(fixture_path.read_bytes())

    assert extraction.reason_code is None
    assert extraction.page_count == 24
    assert extraction.text is not None
    assert "Annual statement page 24" in extraction.text
