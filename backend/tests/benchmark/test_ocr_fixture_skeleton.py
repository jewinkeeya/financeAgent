from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "ocr"
REQUIRED_KEYS = {
    "chain",
    "sample_id",
    "owner",
    "sample_type",
    "source_kind",
    "trigger_tags",
    "input_payload",
    "expected_outcome",
    "expected_result",
    "expected_verification_status",
    "expected_required_action_type",
    "expected_reason_codes",
    "expected_core_fields",
    "failure_type",
    "notes",
}
REQUIRED_CORE_FIELDS = {"supplier_name", "invoice_date", "amount_ttc"}
REQUIRED_STATEMENT_FIELDS = {
    "statement_period_start",
    "statement_period_end",
    "transaction_count",
    "closing_balance",
}
VALID_VERIFICATION_STATUSES = {"PASS", "WARN", "FAIL"}
VALID_REQUIRED_ACTION_TYPES = {
    None,
    "confirm_fields",
    "mark_invalid",
    "resolve_duplicate",
    "upload_missing_file",
}
VALID_SAMPLE_TYPES = {
    "auto_confirm",
    "hard_fail_core_field_missing",
    "hard_fail_non_formal_document",
    "requires_review_invalid_siret",
    "requires_review",
    "requires_review_siren_only",
    "statement_duplicate_candidates",
    "statement_fail_scanned_pdf",
    "statement_fail_unsupported_format",
    "statement_normal",
    "statement_warn",
}
VALID_CHAINS = {"invoice", "statement"}


def _load_fixture(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _fixture_paths() -> list[Path]:
    return sorted(FIXTURE_DIR.glob("*.json"))


def test_ocr_fixture_files_exist() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_fixture_files_exist
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    paths = _fixture_paths()
    assert [path.name for path in paths] == [
        "auto_confirm_invoice.json",
        "fail_invalid_invoice.json",
        "fail_non_formal_invoice.json",
        "requires_review_invalid_siret_invoice.json",
        "requires_review_invoice.json",
        "requires_review_siren_only_invoice.json",
        "statement_duplicate_candidates.json",
        "statement_fail.json",
        "statement_normal.json",
        "statement_unsupported_format.json",
        "statement_warn.json",
    ]


def test_ocr_fixture_sample_ids_are_unique() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_fixture_sample_ids_are_unique
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    sample_ids = [_load_fixture(path)["sample_id"] for path in _fixture_paths()]
    assert len(sample_ids) == len(set(sample_ids))
    assert sample_ids == [
        "ocr_auto_confirm_invoice_v1",
        "ocr_fail_invalid_invoice_v1",
        "ocr_fail_non_formal_invoice_v1",
        "ocr_requires_review_invalid_siret_invoice_v1",
        "ocr_requires_review_invoice_v1",
        "ocr_requires_review_siren_only_invoice_v1",
        "ocr_statement_duplicate_candidates_v1",
        "ocr_statement_fail_v1",
        "ocr_statement_normal_v1",
        "ocr_statement_unsupported_format_v1",
        "ocr_statement_warn_v1",
    ]


def test_ocr_fixture_shapes_match_expected_contract() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_fixture_shapes_match_expected_contract
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for path in _fixture_paths():
        fixture = _load_fixture(path)
        assert REQUIRED_KEYS <= fixture.keys()
        assert fixture["chain"] in VALID_CHAINS
        assert fixture["sample_type"] in VALID_SAMPLE_TYPES
        assert fixture["expected_verification_status"] in VALID_VERIFICATION_STATUSES
        assert fixture["expected_required_action_type"] in VALID_REQUIRED_ACTION_TYPES
        assert isinstance(fixture["owner"], str)
        assert fixture["owner"]
        assert fixture["trigger_tags"] == [
            "model_upgrade",
            "prompt_change",
            "tool_change",
            "checker_change",
            "release",
        ]
        assert isinstance(fixture["input_payload"], dict)
        assert fixture["input_payload"]["source_file_id"]

        if fixture["chain"] == "invoice":
            # invoice fixture 走的是“已归一化 OCR 字段输入 benchmark checker”的骨架，
            # 因此需要显式守护 `normalized_values` 与期望核心字段一致，
            # 防止后续改 fixture 时把回归样本从“字段契约测试”退化成“随便塞个 payload”。
            assert fixture["input_payload"]["normalized_values"] == fixture["expected_core_fields"]
            assert REQUIRED_CORE_FIELDS <= fixture["expected_core_fields"].keys()
        else:
            # statement fixture 当前刻意模拟原始 PDF/text 输入，
            # 让 offline runner 走真实 `parse_bank_statement` contract，
            # 而不是伪造 normalized_values。
            # 这里守护的是原始文件最小输入面，并按 `source_kind` 锁住 PDF / CSV 分流，
            # 防止后续把 statement warning/fail/pass 样本意外改成另一种文件类型。
            assert fixture["input_payload"]["file_name"]
            assert fixture["input_payload"]["mime_type"]
            assert fixture["input_payload"]["file_text"]
            if "pdf" in str(fixture["source_kind"]):
                assert fixture["input_payload"]["file_name"] == "statement.pdf"
                assert fixture["input_payload"]["mime_type"] == "application/pdf"
            elif "unsupported" in str(fixture["source_kind"]):
                # unsupported format 是银行流水 action matrix 的无效文件分支，
                # 它必须保留真实 xlsx/excel 元数据，不能为了复用 CSV/PDF 骨架而伪装成可解析格式。
                assert fixture["input_payload"]["file_name"] == "statement.xlsx"
                assert fixture["input_payload"]["mime_type"] == "application/vnd.ms-excel"
            else:
                assert fixture["input_payload"]["file_name"].endswith(".csv")
                assert fixture["input_payload"]["mime_type"] == "text/csv"
            assert REQUIRED_STATEMENT_FIELDS <= fixture["expected_core_fields"].keys()

        nested_expected_result = fixture["expected_result"]
        assert isinstance(nested_expected_result, dict)
        assert (
            nested_expected_result["expected_verification_status"]
            == fixture["expected_verification_status"]
        )
        assert (
            nested_expected_result["expected_required_action_type"]
            == fixture["expected_required_action_type"]
        )
        assert nested_expected_result["expected_core_fields"] == fixture["expected_core_fields"]
        assert nested_expected_result["expected_reason_codes"] == fixture["expected_reason_codes"]
        assert nested_expected_result["chain"] == fixture["chain"]


def test_ocr_fixture_covers_all_required_benchmark_scenarios() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_fixture_covers_all_required_benchmark_scenarios
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixtures = [_load_fixture(path) for path in _fixture_paths()]
    invoice_fixtures = [fixture for fixture in fixtures if fixture["chain"] == "invoice"]
    statement_fixtures = [fixture for fixture in fixtures if fixture["chain"] == "statement"]

    assert {fixture["sample_type"] for fixture in invoice_fixtures} == {
        "auto_confirm",
        "hard_fail_core_field_missing",
        "hard_fail_non_formal_document",
        "requires_review_invalid_siret",
        "requires_review",
        "requires_review_siren_only",
    }
    assert {fixture["sample_type"] for fixture in statement_fixtures} == {
        "statement_duplicate_candidates",
        "statement_fail_scanned_pdf",
        "statement_fail_unsupported_format",
        "statement_normal",
        "statement_warn",
    }

    auto_confirm = next(
        fixture for fixture in invoice_fixtures if fixture["sample_type"] == "auto_confirm"
    )
    assert auto_confirm["expected_verification_status"] == "PASS"
    assert auto_confirm["expected_required_action_type"] is None
    assert auto_confirm["expected_reason_codes"] == []

    requires_review = next(
        fixture for fixture in invoice_fixtures if fixture["sample_type"] == "requires_review"
    )
    assert requires_review["expected_verification_status"] == "WARN"
    assert requires_review["expected_required_action_type"] == "confirm_fields"
    assert requires_review["expected_reason_codes"] == ["LEGAL_ELEMENT_RISK"]

    hard_fail = next(
        fixture
        for fixture in invoice_fixtures
        if fixture["sample_type"] == "hard_fail_core_field_missing"
    )
    # 核心字段缺失仍是“补件”而不是“作废”，这条断言防止 FAIL 被一刀切改成 mark_invalid。
    assert hard_fail["expected_verification_status"] == "FAIL"
    assert hard_fail["expected_required_action_type"] == "upload_missing_file"
    assert hard_fail["expected_reason_codes"] == [
        "OCR_CORE_FIELD_PARTIAL_MISSING",
        "LEGAL_ELEMENT_RISK",
    ]

    non_formal_document = next(
        fixture
        for fixture in invoice_fixtures
        if fixture["sample_type"] == "hard_fail_non_formal_document"
    )
    # 非正式凭证是明确无效文件，必须走财务 mark_invalid 收口，
    # 不能回退到旧的 upload_missing_file 补件语义。
    assert non_formal_document["expected_verification_status"] == "FAIL"
    assert non_formal_document["expected_required_action_type"] == "mark_invalid"
    assert non_formal_document["expected_reason_codes"] == ["NON_VOUCHER_DOCUMENT"]
    assert non_formal_document["failure_type"] == "non_formal_document"

    siren_only = next(
        fixture
        for fixture in invoice_fixtures
        if fixture["sample_type"] == "requires_review_siren_only"
    )
    # SIREN/SIRET 是供应商可选元数据，缺失或格式不完整不再触发凭证人工确认。
    assert siren_only["expected_verification_status"] == "PASS"
    assert siren_only["expected_required_action_type"] is None
    assert siren_only["expected_reason_codes"] == []

    invalid_siret = next(
        fixture
        for fixture in invoice_fixtures
        if fixture["sample_type"] == "requires_review_invalid_siret"
    )
    assert invalid_siret["expected_verification_status"] == "PASS"
    assert invalid_siret["expected_required_action_type"] is None
    assert invalid_siret["expected_reason_codes"] == []

    statement_normal = next(
        fixture for fixture in statement_fixtures if fixture["sample_type"] == "statement_normal"
    )
    assert statement_normal["expected_verification_status"] == "PASS"
    assert statement_normal["expected_required_action_type"] is None
    assert statement_normal["expected_reason_codes"] == []

    statement_warn = next(
        fixture for fixture in statement_fixtures if fixture["sample_type"] == "statement_warn"
    )
    assert statement_warn["expected_verification_status"] == "WARN"
    assert statement_warn["expected_required_action_type"] is None
    assert statement_warn["expected_reason_codes"] == ["balance_check:l1_continuity_mismatch"]

    statement_fail = next(
        fixture
        for fixture in statement_fixtures
        if fixture["sample_type"] == "statement_fail_scanned_pdf"
    )
    assert statement_fail["expected_verification_status"] == "FAIL"
    assert statement_fail["expected_required_action_type"] == "mark_invalid"
    # 扫描 PDF 当前版本会先走银行流水 OCR provider 兜底；兜底仍失败时必须锁住
    # 结构化 reason code，确保发布 gate 能区分文件质量问题和真实空流水。
    assert statement_fail["expected_reason_codes"] == ["SCANNED_PDF_UNRECOGNIZED"]

    statement_unsupported = next(
        fixture
        for fixture in statement_fixtures
        if fixture["sample_type"] == "statement_fail_unsupported_format"
    )
    # 不支持格式和扫描 PDF 同属银行流水明确无效分支，
    # benchmark 必须直接要求 mark_invalid，而不是让用户补传同一类错误文件。
    assert statement_unsupported["expected_verification_status"] == "FAIL"
    assert statement_unsupported["expected_required_action_type"] == "mark_invalid"
    assert statement_unsupported["expected_reason_codes"] == ["UNSUPPORTED_FORMAT"]
    assert statement_unsupported["failure_type"] == "input_not_supported"

    statement_duplicate = next(
        fixture
        for fixture in statement_fixtures
        if fixture["sample_type"] == "statement_duplicate_candidates"
    )
    # 重复导入不是普通 WARN，它必须暴露 resolve_duplicate 人工动作，
    # 这样离线报告才能和 API/worker 的 action matrix 保持一致。
    assert statement_duplicate["expected_verification_status"] == "WARN"
    assert statement_duplicate["expected_required_action_type"] == "resolve_duplicate"
    assert statement_duplicate["failure_type"] == "review_required"


def test_ocr_fixture_core_field_semantics_match_benchmark_intent() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_fixture_core_field_semantics_match_benchmark_intent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixtures = [_load_fixture(path) for path in _fixture_paths()]

    auto_confirm = next(fixture for fixture in fixtures if fixture["sample_type"] == "auto_confirm")
    assert auto_confirm["expected_core_fields"]["supplier_name"]
    assert auto_confirm["expected_core_fields"]["invoice_date"]
    assert auto_confirm["expected_core_fields"]["amount_ttc"] > 0
    assert auto_confirm["expected_core_fields"]["supplier_siren"] == "12345678901234"
    assert auto_confirm["expected_core_fields"]["supplier_tva_no"] == "FRAB123456789"
    assert auto_confirm["expected_core_fields"]["invoice_number"] == "FAC-2026-0001"

    requires_review = next(
        fixture for fixture in fixtures if fixture["sample_type"] == "requires_review"
    )
    assert requires_review["expected_core_fields"]["supplier_name"]
    assert requires_review["expected_core_fields"]["invoice_date"]
    assert requires_review["expected_core_fields"]["amount_ttc"] > 0

    siren_only = next(
        fixture for fixture in fixtures if fixture["sample_type"] == "requires_review_siren_only"
    )
    assert siren_only["expected_core_fields"]["supplier_siren"] == "123456789"
    assert siren_only["expected_core_fields"]["invoice_number"] == "SR-2026-0324"

    invalid_siret = next(
        fixture
        for fixture in fixtures
        if fixture["sample_type"] == "requires_review_invalid_siret"
    )
    assert invalid_siret["expected_core_fields"]["supplier_siren"] == "1234AB5678901X"
    assert invalid_siret["expected_core_fields"]["invoice_number"] == "ADC-2026-0327"

    hard_fail = next(
        fixture
        for fixture in fixtures
        if fixture["sample_type"] == "hard_fail_core_field_missing"
    )
    assert hard_fail["expected_core_fields"]["supplier_name"] is None
    assert hard_fail["expected_core_fields"]["amount_ttc"] <= 0

    non_formal_document = next(
        fixture
        for fixture in fixtures
        if fixture["sample_type"] == "hard_fail_non_formal_document"
    )
    assert non_formal_document["expected_core_fields"]["supplier_name"]
    assert non_formal_document["input_payload"]["document_kind"] == "devis"

    statement_normal = next(
        fixture for fixture in fixtures if fixture["sample_type"] == "statement_normal"
    )
    assert statement_normal["expected_core_fields"]["transaction_count"] > 0
    assert statement_normal["expected_core_fields"]["closing_balance"] > 0

    statement_warn = next(
        fixture for fixture in fixtures if fixture["sample_type"] == "statement_warn"
    )
    assert statement_warn["expected_core_fields"]["transaction_count"] > 0
    assert statement_warn["expected_core_fields"]["statement_period_start"]
    assert statement_warn["expected_core_fields"]["statement_period_end"]

    statement_fail = next(
        fixture
        for fixture in fixtures
        if fixture["sample_type"] == "statement_fail_scanned_pdf"
    )
    assert statement_fail["expected_core_fields"]["transaction_count"] == 0
