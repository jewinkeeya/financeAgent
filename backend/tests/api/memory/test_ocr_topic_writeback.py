from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from keeya_api.infra import memory_writeback_store
from keeya_api.infra.memory_writeback_store import write_approved_memory_topics
from keeya_api.memory.scope import build_company_maintenance_scope
from keeya_api.memory.topics import (
    BANK_FORMAT_SIGNATURE_TOPIC,
    OCR_INVOICE_LAYOUT_TOPIC,
    OCR_VENDOR_ALIAS_TOPIC,
    get_memory_topic_definition,
    parse_topic_file,
)
from keeya_skills.ingestion.invoice_ocr_checker import write_invoice_ocr_memory_topics


def _approved_entry(payload: dict[str, object]) -> dict[str, object]:
    return {
        "payload": payload,
        "approval": {
            "approval_source": "verifier",
            "verifier_approved": True,
        },
        "audit": {
            "actor_id": "user_finance_1",
            "actor_role": "finance",
            "source_channel": "desktop",
        },
    }


def _metadata(path: Path) -> dict[str, str | list[str]]:
    metadata, _body = parse_topic_file(path)
    return metadata


def _company_topic_files(root: Path, company_id: str, directory: str) -> list[Path]:
    scope = build_company_maintenance_scope(company_id, root=root)
    return sorted((scope.topics_root / directory).glob("*.md"))


def test_memory_topic_registry_declares_checker_writeback_topics() -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_topic_registry_declares_checker_writeback_topics
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    vendor = get_memory_topic_definition(OCR_VENDOR_ALIAS_TOPIC)
    layout = get_memory_topic_definition(OCR_INVOICE_LAYOUT_TOPIC)
    bank = get_memory_topic_definition(BANK_FORMAT_SIGNATURE_TOPIC)

    assert vendor.scope == "company"
    assert vendor.schema_version == 1
    assert vendor.topic_type == "vendor_alias"
    assert vendor.directory_name == "vendors"
    assert vendor.required_payload_fields == (
        "vendor_name",
        "normalized_alias",
        "confidence",
    )
    assert vendor.identity_fields == ("vendor_name", "normalized_alias")

    assert layout.scope == "company"
    assert layout.topic_type == "invoice_layout"
    assert layout.required_payload_fields == (
        "siret",
        "layout_signature",
        "field_offsets",
    )
    assert layout.identity_fields == ("siret", "layout_signature")

    assert bank.scope == "company"
    assert bank.topic_type == "bank_format"
    assert bank.required_payload_fields == (
        "bank_brand",
        "account_pattern",
        "header_signature",
        "parser_used",
    )
    assert bank.identity_fields == (
        "bank_brand",
        "account_pattern",
        "header_signature",
        "parser_used",
    )


def test_vendor_alias_topic_writeback_writes_company_scoped_topic(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_vendor_alias_topic_writeback_writes_company_scoped_topic
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    started_at = datetime(2026, 4, 17, 8, 0, tzinfo=UTC)

    results = write_approved_memory_topics(
        "company_demo",
        {
            OCR_VENDOR_ALIAS_TOPIC: _approved_entry(
                {
                    "vendor_name": "Amazon Web Services",
                    "normalized_alias": "AMZN MKTP EU",
                    "confidence": 0.98,
                }
            )
        },
        memory_root=tmp_path,
        now=started_at,
    )

    assert len(results) == 1
    result = results[0]
    assert result.status == "written"
    assert result.signature_hash is not None
    assert result.elapsed_ms < 50
    path = Path(cast(str, result.path))
    metadata = _metadata(path)
    assert metadata["topic"] == OCR_VENDOR_ALIAS_TOPIC
    assert metadata["type"] == "vendor_alias"
    assert metadata["company_id"] == "company_demo"
    assert metadata["actor_id"] == "user_finance_1"
    assert metadata["actor_role"] == "finance"
    assert metadata["approval_source"] == "verifier"
    assert metadata["signature_hash"] == result.signature_hash
    assert "Amazon Web Services" in path.read_text(encoding="utf-8")


def test_invoice_layout_requires_siret_identity_before_writeback(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_invoice_layout_requires_siret_identity_before_writeback
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    missing_siret = write_approved_memory_topics(
        "company_demo",
        {
            OCR_INVOICE_LAYOUT_TOPIC: _approved_entry(
                {
                    "layout_signature": "layout-v1",
                    "field_offsets": {"amount_ttc": {"page": 1, "x": 120}},
                }
            )
        },
        memory_root=tmp_path,
        now=datetime(2026, 4, 17, 8, 5, tzinfo=UTC),
    )

    assert missing_siret[0].status == "skipped"
    assert missing_siret[0].reason == "missing_required_payload_field:siret"
    assert _company_topic_files(tmp_path, "company_demo", "invoices") == []

    written = write_approved_memory_topics(
        "company_demo",
        {
            OCR_INVOICE_LAYOUT_TOPIC: _approved_entry(
                {
                    "siret": "12345678901234",
                    "layout_signature": "layout-v1",
                    "field_offsets": {"amount_ttc": {"page": 1, "x": 120}},
                }
            )
        },
        memory_root=tmp_path,
        now=datetime(2026, 4, 17, 8, 6, tzinfo=UTC),
    )

    assert written[0].status == "written"
    path = Path(cast(str, written[0].path))
    metadata = _metadata(path)
    assert metadata["topic"] == OCR_INVOICE_LAYOUT_TOPIC
    assert metadata["type"] == "invoice_layout"
    assert metadata["siret"] == "12345678901234"
    assert "layout-v1" in path.read_text(encoding="utf-8")


def test_bank_format_writeback_is_company_scoped_and_idempotent(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_format_writeback_is_company_scoped_and_idempotent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    first_time = datetime(2026, 4, 17, 8, 10, tzinfo=UTC)
    second_time = datetime(2026, 4, 17, 8, 11, tzinfo=UTC)
    entry = _approved_entry(
        {
            "bank_brand": "BNP Paribas",
            "account_pattern": "FR76 **** 0189",
            "header_signature": "Date|Libelle|Debit|Credit|Solde",
            "parser_used": "csv",
        }
    )

    first = write_approved_memory_topics(
        "company_demo",
        {BANK_FORMAT_SIGNATURE_TOPIC: entry},
        memory_root=tmp_path,
        now=first_time,
    )[0]
    second = write_approved_memory_topics(
        "company_demo",
        {BANK_FORMAT_SIGNATURE_TOPIC: entry},
        memory_root=tmp_path,
        now=second_time,
    )[0]

    assert first.status == "written"
    assert second.status == "updated"
    assert first.path == second.path
    assert _company_topic_files(tmp_path, "company_demo", "banks") == [
        Path(cast(str, first.path))
    ]
    metadata = _metadata(Path(cast(str, second.path)))
    assert metadata["last_seen_at"] == "2026-04-17T08:11:00Z"

    memory_index = (
        build_company_maintenance_scope("company_demo", root=tmp_path).company_root
        / "MEMORY.md"
    )
    relative_path = str(Path(cast(str, second.path)).relative_to(memory_index.parent))
    assert memory_index.read_text(encoding="utf-8").count(relative_path) == 1


def test_same_payload_in_different_companies_does_not_share_signature(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_same_payload_in_different_companies_does_not_share_signature
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    entry = _approved_entry(
        {
            "vendor_name": "Amazon Web Services",
            "normalized_alias": "AMZN MKTP EU",
            "confidence": 0.98,
        }
    )

    alpha = write_approved_memory_topics(
        "company_alpha",
        {OCR_VENDOR_ALIAS_TOPIC: entry},
        memory_root=tmp_path,
        now=datetime(2026, 4, 17, 8, 15, tzinfo=UTC),
    )[0]
    beta = write_approved_memory_topics(
        "company_beta",
        {OCR_VENDOR_ALIAS_TOPIC: entry},
        memory_root=tmp_path,
        now=datetime(2026, 4, 17, 8, 15, tzinfo=UTC),
    )[0]

    assert alpha.signature_hash != beta.signature_hash
    assert alpha.path != beta.path
    assert len(_company_topic_files(tmp_path, "company_alpha", "vendors")) == 1
    assert len(_company_topic_files(tmp_path, "company_beta", "vendors")) == 1


def test_fail_checker_status_does_not_write_invoice_topics(tmp_path: Path) -> None:
    """
    测试说明：
    测试场景标识：
    test_fail_checker_status_does_not_write_invoice_topics
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    diagnostics = write_invoice_ocr_memory_topics(
        company_id="company_demo",
        checker_status="FAIL",
        memory_writeback={
            OCR_VENDOR_ALIAS_TOPIC: _approved_entry(
                {
                    "vendor_name": "Amazon Web Services",
                    "normalized_alias": "AMZN MKTP EU",
                    "confidence": 0.98,
                }
            )
        },
        memory_root=tmp_path,
    )

    assert diagnostics[0]["status"] == "skipped"
    assert diagnostics[0]["reason"] == "checker_fail"
    assert _company_topic_files(tmp_path, "company_demo", "vendors") == []


def test_index_update_failure_returns_partial_failure_without_duplicate_topic(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_index_update_failure_returns_partial_failure_without_duplicate_topic
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    entry = _approved_entry(
        {
            "vendor_name": "Amazon Web Services",
            "normalized_alias": "AMZN MKTP EU",
            "confidence": 0.98,
        }
    )

    def _fail_index_update(*_args: object, **_kwargs: object) -> None:
        raise OSError("index locked")

    monkeypatch.setattr(memory_writeback_store, "_refresh_memory_hook", _fail_index_update)
    partial = write_approved_memory_topics(
        "company_demo",
        {OCR_VENDOR_ALIAS_TOPIC: entry},
        memory_root=tmp_path,
        now=datetime(2026, 4, 17, 8, 20, tzinfo=UTC),
    )[0]

    assert partial.status == "partial_failure"
    assert partial.reason == "index_update_failed"
    assert partial.index_updated is False
    assert len(_company_topic_files(tmp_path, "company_demo", "vendors")) == 1

    monkeypatch.undo()
    repaired = write_approved_memory_topics(
        "company_demo",
        {OCR_VENDOR_ALIAS_TOPIC: entry},
        memory_root=tmp_path,
        now=datetime(2026, 4, 17, 8, 21, tzinfo=UTC),
    )[0]

    assert repaired.status == "updated"
    assert repaired.index_updated is True
    assert len(_company_topic_files(tmp_path, "company_demo", "vendors")) == 1
