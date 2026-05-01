import json
from pathlib import Path
from typing import cast

from keeya_skills.ingestion.invoice_legal_element_validator import (
    AMOUNT_INCONSISTENCY_FAIL,
    LEGAL_ELEMENT_RISK,
    NON_VOUCHER_DOCUMENT,
)
from keeya_skills.ingestion.invoice_ocr_checker import (
    FILE_CORRUPTED,
    OCR_CORE_FIELD_PARTIAL_MISSING,
    OCR_CORE_FIELDS_INSUFFICIENT,
    InvoiceOcrCheckerResult,
    list_invoice_checker_reason_codes,
    run_invoice_ocr_checker,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "invoice"


def load_fixture(name: str) -> dict[str, object]:
    return cast(dict[str, object], json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8")))


def _rule(result: InvoiceOcrCheckerResult, name: str) -> object:
    return next(rule for rule in result.rule_results if rule.name == name)


def test_run_invoice_ocr_checker_passes_complete_facture_fixture() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_invoice_ocr_checker_passes_complete_facture_fixture
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = run_invoice_ocr_checker(load_fixture("ocr_checker_pass.json"))

    assert result.status == "PASS"
    assert result.reason_codes == ()
    assert tuple(rule.name for rule in result.rule_results) == (
        "core_fields",
        "amount_triangle",
        "legal_elements",
        "file_usability",
    )
    assert all(rule.status == "PASS" for rule in result.rule_results)


def test_run_invoice_ocr_checker_fails_when_core_field_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_invoice_ocr_checker_fails_when_core_field_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = run_invoice_ocr_checker(load_fixture("ocr_checker_core_field_missing.json"))

    assert result.status == "FAIL"
    assert OCR_CORE_FIELD_PARTIAL_MISSING in result.reason_codes
    assert _rule(result, "core_fields").status == "FAIL"


def test_run_invoice_ocr_checker_does_not_fail_when_amount_triangle_breaks() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_invoice_ocr_checker_does_not_fail_when_amount_triangle_breaks
    确认金额三角不再作为凭证 OCR checker 的硬失败条件。
    若失败通常说明 HT/TVA/TTC 缺失或不一致时仍会错误阻断正式结果。
    """
    result = run_invoice_ocr_checker(load_fixture("ocr_checker_amount_triangle_fail.json"))

    assert result.status == "PASS"
    assert result.reason_codes == ()
    assert _rule(result, "amount_triangle").status == "PASS"


def test_formal_invoice_missing_supplier_name_does_not_fail_core_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_formal_invoice_missing_supplier_name_does_not_fail_core_fields
    supplier_name 是可空候选字段；正式发票只要日期和 TTC 金额存在，
    checker 不应因为供应商名为空而输出核心字段缺失。
    """
    payload = load_fixture("ocr_checker_pass.json")
    payload["supplier_name"] = None

    result = run_invoice_ocr_checker(payload)

    assert result.status == "PASS"
    assert result.reason_codes == ()
    assert _rule(result, "core_fields").status == "PASS"


def test_run_invoice_ocr_checker_allows_missing_supplier_identifier() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_invoice_ocr_checker_allows_missing_supplier_identifier
    SIRET/SIREN 缺失不再属于凭证 OCR 的人工确认风险，只要核心字段齐全即可 PASS。
    """
    result = run_invoice_ocr_checker(load_fixture("ocr_checker_legal_warn.json"))

    assert result.status == "PASS"
    assert result.reason_codes == ()
    assert _rule(result, "legal_elements").status == "PASS"
    assert _rule(result, "core_fields").status == "PASS"
    assert _rule(result, "amount_triangle").status == "PASS"
    assert _rule(result, "file_usability").status == "PASS"


def test_run_invoice_ocr_checker_ignores_legacy_supplier_legal_risk_flags() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_invoice_ocr_checker_ignores_legacy_supplier_legal_risk_flags
    旧 prompt/fixture 可能还传入 siret_missing / siret_invalid_format；checker 必须过滤，
    避免兼容字段把已放宽的供应商识别号规则重新收敛成 LEGAL_ELEMENT_RISK。
    """
    result = run_invoice_ocr_checker(
        load_fixture("ocr_checker_pass.json"),
        legal_risk_flags=("siret_missing", "siret_invalid_format"),
    )

    assert result.status == "PASS"
    assert result.reason_codes == ()
    assert _rule(result, "legal_elements").status == "PASS"


def test_run_invoice_ocr_checker_fails_for_non_voucher_document() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_invoice_ocr_checker_fails_for_non_voucher_document
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = run_invoice_ocr_checker(load_fixture("ocr_checker_non_voucher_fail.json"))

    assert result.status == "FAIL"
    assert NON_VOUCHER_DOCUMENT in result.reason_codes
    assert _rule(result, "legal_elements").status == "FAIL"


def test_non_formal_payment_evidence_prioritizes_non_voucher_over_core_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_formal_payment_evidence_prioritizes_non_voucher_over_core_fields
    确认提现截图、转账证明等非正式凭证即使缺供应商/日期/金额，也优先展示 NON_VOUCHER_DOCUMENT。
    若失败通常说明用户仍会被误导去补发票核心字段，而不是标记无效或走佐证流程。
    """

    result = run_invoice_ocr_checker(
        {
            "document_kind": "withdrawal screenshot",
            "ocr_text": "Withdrawal confirmation\nATM cash withdrawal\nTransaction ID W-123",
            "supplier_name": None,
            "invoice_date": None,
            "amount_ttc": None,
        }
    )
    snapshot = result.snapshot()

    assert result.status == "FAIL"
    assert result.reason_codes[0] == NON_VOUCHER_DOCUMENT
    assert result.reason_codes == (NON_VOUCHER_DOCUMENT, OCR_CORE_FIELDS_INSUFFICIENT)
    assert snapshot["required_action_type"] == "mark_invalid"
    assert snapshot["failure_type"] == "non_formal_document"


def test_transfer_proof_text_marker_prioritizes_non_voucher_without_document_kind() -> None:
    """
    测试说明：
    测试场景标识：
    test_transfer_proof_text_marker_prioritizes_non_voucher_without_document_kind
    确认 OCR 文本里的转账证明 marker 也能进入非正式凭证语义，不依赖文件名或 document_kind。
    若失败通常说明 service/raw OCR text 证据传递后 checker 仍无法识别付款佐证材料。
    """

    result = run_invoice_ocr_checker(
        {
            "document_text": "Bank transfer proof\nTransfer reference T-2026-001",
            "supplier_name": None,
            "invoice_date": None,
            "amount_ttc": None,
        }
    )

    assert result.status == "FAIL"
    assert result.reason_codes[0] == NON_VOUCHER_DOCUMENT
    assert OCR_CORE_FIELDS_INSUFFICIENT in result.reason_codes
    assert result.snapshot()["required_action_type"] == "mark_invalid"


def test_invoice_checker_reason_metadata_covers_registered_reason_codes() -> None:
    """
    测试说明：
    测试场景标识：
    test_invoice_checker_reason_metadata_covers_registered_reason_codes
    reason_code 文案 catalog 只能注册已有 checker/provider 输出码，且必须给前端暴露
    severity/category/suggested_action/i18n_key 五个字段，避免 UI 继续显示原始 code。
    """

    metadata = list_invoice_checker_reason_codes()
    metadata_by_code = {item.reason_code: item for item in metadata}
    expected_reason_codes = {
        FILE_CORRUPTED,
        "UNSUPPORTED_FORMAT",
        "SCANNED_PDF_DETECTED",
        NON_VOUCHER_DOCUMENT,
        "DUPLICATE_DETECTED",
        AMOUNT_INCONSISTENCY_FAIL,
        "AMOUNT_TRIANGLE_MISMATCH",
        OCR_CORE_FIELDS_INSUFFICIENT,
        OCR_CORE_FIELD_PARTIAL_MISSING,
        LEGAL_ELEMENT_RISK,
        "TVA_RATE_OUT_OF_RANGE",
        "UPSTREAM_TIMEOUT",
        "UPSTREAM_RETRY_EXHAUSTED",
        "PROVIDER_QUOTA_EXCEEDED",
        "PROVIDER_EMPTY_RESPONSE",
        "PROVIDER_TIMEOUT",
        "PROVIDER_NETWORK_ERROR",
    }

    assert set(metadata_by_code) == expected_reason_codes
    assert len(metadata_by_code) == len(metadata)
    for reason_code, item in metadata_by_code.items():
        assert item.reason_code == reason_code
        assert item.severity in {"FAIL", "WARN"}
        assert item.category in {"core_fields", "amount", "legal", "provider_failure"}
        assert item.suggested_action_key in {
            "resubmit",
            "manual_review",
            "contact_finance",
            "wait_provider",
        }
        assert item.i18n_key == f"invoice_checker_reason.reasons.{reason_code}.display_text"

    assert metadata_by_code[AMOUNT_INCONSISTENCY_FAIL].category == "amount"
    assert metadata_by_code["PROVIDER_NETWORK_ERROR"].category == "provider_failure"
    assert metadata_by_code["PROVIDER_NETWORK_ERROR"].suggested_action_key == "wait_provider"


def test_invoice_checker_reason_metadata_keeps_checker_priority_then_provider_group() -> None:
    """
    测试说明：
    测试场景标识：
    test_invoice_checker_reason_metadata_keeps_checker_priority_then_provider_group
    catalog 先按 checker 既有优先级暴露规则码，再追加 4 个 provider canonical code。
    该测试防止本展示任务改动 checker 规则顺序，或新增 PROVIDER_QUOTA / PROVIDER_EMPTY 旧别名。
    """

    metadata = list_invoice_checker_reason_codes()
    codes = [item.reason_code for item in metadata]

    assert codes[:13] == [
        FILE_CORRUPTED,
        "UNSUPPORTED_FORMAT",
        "SCANNED_PDF_DETECTED",
        NON_VOUCHER_DOCUMENT,
        "DUPLICATE_DETECTED",
        AMOUNT_INCONSISTENCY_FAIL,
        "AMOUNT_TRIANGLE_MISMATCH",
        OCR_CORE_FIELDS_INSUFFICIENT,
        OCR_CORE_FIELD_PARTIAL_MISSING,
        LEGAL_ELEMENT_RISK,
        "TVA_RATE_OUT_OF_RANGE",
        "UPSTREAM_TIMEOUT",
        "UPSTREAM_RETRY_EXHAUSTED",
    ]
    assert codes[13:] == [
        "PROVIDER_QUOTA_EXCEEDED",
        "PROVIDER_EMPTY_RESPONSE",
        "PROVIDER_TIMEOUT",
        "PROVIDER_NETWORK_ERROR",
    ]
    assert "PROVIDER_QUOTA" not in codes
    assert "PROVIDER_EMPTY" not in codes


def test_proforma_invoice_text_marker_fails_even_with_complete_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_proforma_invoice_text_marker_fails_even_with_complete_fields
    确认 PROFORMA INVOICE 不会因为包含 invoice 字样而被误判为正式 facture 并生成业务结果。
    若失败通常说明形式发票会绕过 NON_VOUCHER_DOCUMENT，破坏非正式凭证边界。
    """

    result = run_invoice_ocr_checker(
        {
            "document_text": "PROFORMA INVOICE PF-2026-001",
            "supplier_name": "Demo Supplier",
            "supplier_siren": "12345678901234",
            "supplier_tva_no": "FRAB123456789",
            "invoice_number": "PF-2026-001",
            "invoice_date": "2026-04-19",
            "amount_ht": "100.00",
            "tva_amount": "20.00",
            "amount_ttc": "120.00",
            "tva_rate": "20",
        }
    )
    snapshot = result.snapshot()

    assert result.status == "FAIL"
    assert result.reason_codes == (NON_VOUCHER_DOCUMENT,)
    assert snapshot["required_action_type"] == "mark_invalid"
    assert snapshot["failure_type"] == "non_formal_document"


def test_file_corrupted_primary_reason_overrides_non_voucher_action() -> None:
    """
    测试说明：
    测试场景标识：
    test_file_corrupted_primary_reason_overrides_non_voucher_action
    确认文件不可用是主因时，即使命中非正式凭证 marker，也应提示补传/重传而不是标记无效。
    若失败通常说明 required_action_type 没有跟随排序后的主原因。
    """

    result = run_invoice_ocr_checker(
        {
            "document_kind": "devis",
            "supplier_name": None,
            "invoice_date": None,
            "amount_ttc": None,
        },
        file_usable=False,
    )
    snapshot = result.snapshot()

    assert result.status == "FAIL"
    assert result.reason_codes[0] == FILE_CORRUPTED
    assert NON_VOUCHER_DOCUMENT in result.reason_codes
    assert snapshot["required_action_type"] == "upload_missing_file"
    assert snapshot["failure_type"] == "file_quality"


def test_unknown_other_document_does_not_become_non_voucher_without_marker() -> None:
    """
    测试说明：
    测试场景标识：
    test_unknown_other_document_does_not_become_non_voucher_without_marker
    确认未知 other/unknown 不会仅因 document_kind 存在就升级成 NON_VOUCHER_DOCUMENT。
    若失败通常说明低质量 OCR 或未知图片会被误分到标记无效，而不是继续按字段缺失处理。
    """

    result = run_invoice_ocr_checker(
        {
            "document_kind": "unknown_camera_upload",
            "supplier_name": None,
            "invoice_date": None,
            "amount_ttc": None,
        }
    )

    assert result.status == "FAIL"
    assert result.reason_codes[0] == OCR_CORE_FIELDS_INSUFFICIENT
    assert NON_VOUCHER_DOCUMENT not in result.reason_codes
    assert result.snapshot()["required_action_type"] == "upload_missing_file"


def test_complete_unknown_other_document_requires_review_without_auto_confirm() -> None:
    """
    测试说明：
    测试场景标识：
    test_complete_unknown_other_document_requires_review_without_auto_confirm
    确认 unknown/other 即使字段完整也不能 PASS 自动确认，只能进入人工确认。
    若失败通常说明未知文件类型会绕过凭证类型边界并生成正式业务结果。
    """

    result = run_invoice_ocr_checker(
        {
            "document_kind": "unknown_camera_upload",
            "supplier_name": "Demo Supplier",
            "supplier_siren": "12345678901234",
            "supplier_tva_no": "FRAB123456789",
            "invoice_number": "INV-UNKNOWN-1",
            "invoice_date": "2026-04-19",
            "amount_ht": "100.00",
            "tva_amount": "20.00",
            "amount_ttc": "120.00",
            "tva_rate": "20",
        }
    )
    snapshot = result.snapshot()

    assert result.status == "WARN"
    assert result.reason_codes == (LEGAL_ELEMENT_RISK,)
    assert snapshot["required_action_type"] == "confirm_fields"
    assert snapshot["failure_type"] == "legal_field_review_required"


def test_formal_invoice_missing_fields_keeps_core_field_failure() -> None:
    """
    测试说明：
    测试场景标识：
    test_formal_invoice_missing_fields_keeps_core_field_failure
    确认正式发票缺核心字段仍走 OCR_CORE_FIELDS_INSUFFICIENT，不被非正式凭证规则误伤。
    若失败通常说明新增非正式凭证规则破坏了正式发票补字段流程。
    """

    result = run_invoice_ocr_checker(
        {
            "document_kind": "facture",
            "supplier_name": None,
            "invoice_date": None,
            "amount_ttc": None,
        }
    )
    snapshot = result.snapshot()

    assert result.status == "FAIL"
    assert result.reason_codes[0] == OCR_CORE_FIELDS_INSUFFICIENT
    assert NON_VOUCHER_DOCUMENT not in result.reason_codes
    assert snapshot["required_action_type"] == "upload_missing_file"
    assert snapshot["failure_type"] == "core_field_missing"


def test_formal_invoice_with_devise_text_is_not_devis_document() -> None:
    """
    测试说明：
    测试场景标识：
    test_formal_invoice_with_devise_text_is_not_devis_document
    确认正式发票 OCR 文本中的 Devise EUR 不会被 devis 子串规则误判成报价单。
    若失败通常说明正常法语发票会被错误标记为非正式凭证。
    """

    result = run_invoice_ocr_checker(
        {
            "document_text": "FACTURE FAC-DEV-1\nDevise EUR",
            "supplier_name": "Demo Supplier",
            "supplier_siren": "12345678901234",
            "supplier_tva_no": "FRAB123456789",
            "invoice_number": "FAC-DEV-1",
            "invoice_date": "2026-04-19",
            "amount_ht": "100.00",
            "tva_amount": "20.00",
            "amount_ttc": "120.00",
            "tva_rate": "20",
        }
    )

    assert result.status == "PASS"
    assert result.reason_codes == ()
    assert result.snapshot()["required_action_type"] is None


def test_latvian_prepayment_invoice_text_is_formal_invoice() -> None:
    """
    测试说明：
    测试场景标识：
    test_latvian_prepayment_invoice_text_is_formal_invoice
    确认 Invoices2021 的 `PRIEKŠAPMAKSAS RĒĶINS` 预付款发票不会被当成
    NON_VOUCHER_DOCUMENT；若失败说明拉脱维亚语正式发票标题仍被非凭证规则误伤。
    """

    result = run_invoice_ocr_checker(
        {
            "document_text": "PRIEKŠAPMAKSAS RĒĶINS LV21/P0342",
            "supplier_name": "Skrivanek Baltic SIA",
            "supplier_tva_no": "LV40003626172",
            "invoice_number": "LV21/P0342",
            "invoice_date": "2021-12-15",
            "amount_ht": "81.41",
            "tva_amount": "17.10",
            "amount_ttc": "98.51",
            "tva_rate": "21",
        }
    )

    assert result.status == "PASS"
    assert result.reason_codes == ()
    assert result.snapshot()["required_action_type"] is None


def test_run_invoice_ocr_checker_prefers_fail_over_warn() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_invoice_ocr_checker_prefers_fail_over_warn
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = run_invoice_ocr_checker(load_fixture("ocr_checker_legal_warn.json"), file_usable=False)

    assert result.status == "FAIL"
    assert result.reason_codes == (FILE_CORRUPTED,)
    assert _rule(result, "legal_elements").status == "PASS"
    assert _rule(result, "file_usability").status == "FAIL"


def test_invoice_ocr_checker_snapshot_uses_invoice_parse_checker_name() -> None:
    """
    测试说明：
    测试场景标识：
    test_invoice_ocr_checker_snapshot_uses_invoice_parse_checker_name
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    snapshot = run_invoice_ocr_checker(load_fixture("ocr_checker_pass.json")).snapshot()

    assert snapshot["checker_name"] == "invoice_parse_checker"
    assert snapshot["status"] == "PASS"
    assert snapshot["reason_codes"] == []
    assert snapshot["required_action_type"] is None
    assert snapshot["failure_type"] is None
    assert snapshot["details"] == {
        "rule_results": [
            {
                "name": "core_fields",
                "status": "PASS",
                "reason_codes": [],
                "details": None,
            },
            {
                "name": "amount_triangle",
                "status": "PASS",
                "reason_codes": [],
                "details": None,
            },
            {
                "name": "legal_elements",
                "status": "PASS",
                "reason_codes": [],
                "details": "document_type=facture",
            },
            {
                "name": "file_usability",
                "status": "PASS",
                "reason_codes": [],
                "details": None,
            },
        ]
    }
