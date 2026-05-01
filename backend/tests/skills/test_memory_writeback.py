from __future__ import annotations

from pathlib import Path

from keeya_api.infra import memory_writeback_store
from keeya_api.memory.scope import build_company_maintenance_scope
from keeya_skills.context import SkillContext
from keeya_skills.ingestion.functions import (
    confirm_parsed_fields,
    parse_bank_statement,
    parse_invoice_document,
)


def _context() -> SkillContext:
    return SkillContext(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def _approved_entry(payload: dict[str, object]) -> dict[str, object]:
    return {
        "payload": payload,
        "approval": {
            "approval_source": "finance_user",
            "save_to_memory": True,
        },
        "audit": {
            "actor_id": "user_finance_1",
            "actor_role": "finance",
            "source_channel": "desktop",
        },
    }


def _topic_files(root: Path, directory: str) -> list[Path]:
    scope = build_company_maintenance_scope("company_demo", root=root)
    return sorted((scope.topics_root / directory).glob("*.md"))


def _valid_invoice_fields() -> dict[str, object]:
    return {
        "supplier_name": "Amazon Web Services",
        "invoice_date": "2026-04-01",
        "amount_ht": 100.0,
        "tva_rate": 20.0,
        "tva_amount": 20.0,
        "amount_ttc": 120.0,
        "currency": "EUR",
        "document_kind": "facture",
    }


def _valid_bank_csv() -> str:
    return "\n".join(
        [
            "Date,Description,Amount,Currency,Reference,Counterparty",
            "2026-04-01,Amazon marketplace,-120.50,EUR,FAC-001,Amazon",
            "2026-04-02,Client payment,300.00,EUR,PAY-001,Client",
        ]
    )


def test_parse_invoice_document_without_memory_approval_does_not_write_topics(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_without_memory_approval_does_not_write_topics
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))

    result = parse_invoice_document(_context(), _valid_invoice_fields())

    assert result.status == "ok"
    assert "memory_writeback" not in result.payload
    assert _topic_files(tmp_path, "vendors") == []
    assert _topic_files(tmp_path, "invoices") == []


def test_confirm_parsed_fields_without_memory_approval_does_not_write_topics(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_parsed_fields_without_memory_approval_does_not_write_topics
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))

    result = confirm_parsed_fields(
        _context(),
        {
            "confirmed_fields": _valid_invoice_fields(),
            "confirmation_status": "confirmed",
        },
    )

    assert result.status == "ok"
    assert result.payload["confirmation_status"] == "confirmed"
    assert "memory_writeback" not in result.payload
    assert _topic_files(tmp_path, "vendors") == []
    assert _topic_files(tmp_path, "invoices") == []


def test_confirm_parsed_fields_with_approved_memory_writeback_writes_invoice_topics(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_parsed_fields_with_approved_memory_writeback_writes_invoice_topics
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))

    result = confirm_parsed_fields(
        _context(),
        {
            "confirmed_fields": _valid_invoice_fields(),
            "confirmation_status": "confirmed",
            "memory_writeback": {
                "ocr.vendor_alias": _approved_entry(
                    {
                        "vendor_name": "Amazon Web Services",
                        "normalized_alias": "AMZN MKTP EU",
                        "confidence": 0.98,
                    }
                ),
                "ocr.invoice_layout": _approved_entry(
                    {
                        "siret": "12345678901234",
                        "layout_signature": "aws-layout-v1",
                        "field_offsets": {"amount_ttc": {"page": 1, "x": 120}},
                    }
                ),
            },
        },
    )

    diagnostics = result.payload["memory_writeback"]
    assert isinstance(diagnostics, list)
    assert {item["topic"] for item in diagnostics} == {
        "ocr.vendor_alias",
        "ocr.invoice_layout",
    }
    assert {item["status"] for item in diagnostics} == {"written"}
    assert len(_topic_files(tmp_path, "vendors")) == 1
    assert len(_topic_files(tmp_path, "invoices")) == 1


def test_parse_bank_statement_success_without_approval_does_not_write_bank_topic(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_success_without_approval_does_not_write_bank_topic
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))

    result = parse_bank_statement(
        _context(),
        {
            "source_file_id": "file-bank-1",
            "file_text": _valid_bank_csv(),
            "file_name": "bank.csv",
            "mime_type": "text/csv",
        },
    )

    assert result.status == "succeeded"
    assert "memory_writeback" not in result.payload
    assert _topic_files(tmp_path, "banks") == []


def test_invoice_service_ignores_bank_writeback_topic(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invoice_service_ignores_bank_writeback_topic
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))

    result = confirm_parsed_fields(
        _context(),
        {
            "confirmed_fields": _valid_invoice_fields(),
            "confirmation_status": "confirmed",
            "memory_writeback": {
                "bank.format_signature": _approved_entry(
                    {
                        "bank_brand": "BNP Paribas",
                        "account_pattern": "FR76 **** 0189",
                        "header_signature": "Date|Description|Amount|Currency",
                        "parser_used": "csv",
                    }
                )
            },
        },
    )

    assert result.status == "ok"
    assert "memory_writeback" not in result.payload
    assert _topic_files(tmp_path, "banks") == []


def test_bank_service_ignores_invoice_writeback_topics(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_service_ignores_invoice_writeback_topics
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))

    result = parse_bank_statement(
        _context(),
        {
            "source_file_id": "file-bank-1",
            "file_text": _valid_bank_csv(),
            "file_name": "bank.csv",
            "mime_type": "text/csv",
            "memory_writeback": {
                "ocr.vendor_alias": _approved_entry(
                    {
                        "vendor_name": "Amazon Web Services",
                        "normalized_alias": "AMZN MKTP EU",
                        "confidence": 0.98,
                    }
                )
            },
        },
    )

    assert result.status == "succeeded"
    assert "memory_writeback" not in result.payload
    assert _topic_files(tmp_path, "vendors") == []


def test_parse_bank_statement_with_approved_memory_writeback_writes_bank_topic(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_with_approved_memory_writeback_writes_bank_topic
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))

    result = parse_bank_statement(
        _context(),
        {
            "source_file_id": "file-bank-1",
            "file_text": _valid_bank_csv(),
            "file_name": "bank.csv",
            "mime_type": "text/csv",
            "memory_writeback": {
                "bank.format_signature": _approved_entry(
                    {
                        "bank_brand": "BNP Paribas",
                        "account_pattern": "FR76 **** 0189",
                        "header_signature": "Date|Description|Amount|Currency",
                        "parser_used": "csv",
                    }
                )
            },
        },
    )

    diagnostics = result.payload["memory_writeback"]
    assert isinstance(diagnostics, list)
    assert diagnostics[0]["topic"] == "bank.format_signature"
    assert diagnostics[0]["status"] == "written"
    assert len(_topic_files(tmp_path, "banks")) == 1


def test_parse_bank_statement_fail_does_not_write_even_with_approval(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_fail_does_not_write_even_with_approval
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))

    result = parse_bank_statement(
        _context(),
        {
            "source_file_id": "file-bank-empty",
            "file_text": "",
            "file_name": "bank.csv",
            "mime_type": "text/csv",
            "memory_writeback": {
                "bank.format_signature": _approved_entry(
                    {
                        "bank_brand": "BNP Paribas",
                        "account_pattern": "FR76 **** 0189",
                        "header_signature": "Date|Description|Amount|Currency",
                        "parser_used": "csv",
                    }
                )
            },
        },
    )

    assert result.status == "failed"
    assert result.payload["memory_writeback"][0]["status"] == "skipped"
    assert _topic_files(tmp_path, "banks") == []


def test_writer_failure_does_not_change_invoice_service_verdict(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_writer_failure_does_not_change_invoice_service_verdict
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path))

    baseline = confirm_parsed_fields(
        _context(),
        {
            "confirmed_fields": _valid_invoice_fields(),
            "confirmation_status": "confirmed",
            "memory_writeback": {
                "ocr.vendor_alias": _approved_entry(
                    {
                        "vendor_name": "Amazon Web Services",
                        "normalized_alias": "AMZN MKTP EU",
                        "confidence": 0.98,
                    }
                )
            },
        },
    )
    expected_verification_status = baseline.payload["verification_status"]

    def _fail_writeback(*_args: object, **_kwargs: object) -> object:
        raise OSError("memory volume unavailable")

    monkeypatch.setattr(memory_writeback_store, "write_approved_memory_topics", _fail_writeback)

    result = confirm_parsed_fields(
        _context(),
        {
            "confirmed_fields": _valid_invoice_fields(),
            "confirmation_status": "confirmed",
            "memory_writeback": {
                "ocr.vendor_alias": _approved_entry(
                    {
                        "vendor_name": "Amazon Web Services",
                        "normalized_alias": "AMZN MKTP EU",
                        "confidence": 0.98,
                    }
                )
            },
        },
    )

    assert result.status == "ok"
    # 中文注释：本回归要守护的是“memory writer 失败不能额外改写 invoice service
    # 原有 verdict”，而不是把当前 checker 的真实 WARN 误写回 PASS。先跑一次
    # baseline，再比较失败写回后的 verification_status 是否保持一致。
    assert result.payload["verification_status"] == expected_verification_status
    assert result.payload["memory_writeback"][0]["status"] == "failed"
    assert "memory volume unavailable" in result.payload["memory_writeback"][0]["reason"]
