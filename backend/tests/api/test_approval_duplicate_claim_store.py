"""审批凭证重复使用风险 store 测试。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import create_engine

from keeya_api.infra.approval_duplicate_claim_store import (
    summarize_duplicate_approval_claims,
)
from migrations.schema import approval_tickets, companies, metadata


def _connection():
    engine = create_engine("sqlite:///:memory:")
    metadata.create_all(engine)
    return engine


def _seed_company(connection, company_id: str) -> None:
    connection.execute(companies.insert().values(id=company_id, name=company_id))


def _seed_ticket(
    connection,
    *,
    ticket_id: str,
    company_id: str = "company_demo",
    source_doc_id: str = "file_invoice_a",
    evidence_source_file_ids: list[str] | None = None,
    status: str = "pending_finance",
) -> None:
    now = datetime.now(UTC)
    connection.execute(
        approval_tickets.insert().values(
            id=ticket_id,
            company_id=company_id,
            ticket_type="expense",
            source_doc_id=source_doc_id,
            status=status,
            current_node="finance_review",
            applicant_id=None,
            amount_minor=12050,
            currency="EUR",
            source_channel="desktop",
            evidence_source_file_ids=evidence_source_file_ids,
            ticket_version=1,
            created_at=now,
            updated_at=now,
        )
    )


def test_duplicate_claim_summary_is_company_scoped_and_excludes_current_ticket() -> None:
    """重复风险只看同公司历史候选，当前 draft 自身不应被计入。"""
    engine = _connection()
    with engine.begin() as connection:
        _seed_company(connection, "company_demo")
        _seed_company(connection, "company_other")
        _seed_ticket(
            connection,
            ticket_id="approval_existing_same_company",
            evidence_source_file_ids=["file_invoice_a"],
        )
        _seed_ticket(
            connection,
            ticket_id="approval_current_draft",
            source_doc_id="file_invoice_a",
            evidence_source_file_ids=["file_invoice_a"],
            status="draft",
        )
        _seed_ticket(
            connection,
            ticket_id="approval_other_company",
            company_id="company_other",
            evidence_source_file_ids=["file_invoice_a"],
        )

        summary = summarize_duplicate_approval_claims(
            connection,
            company_id="company_demo",
            source_file_ids=["file_invoice_a"],
            current_ticket_id="approval_current_draft",
        )

    assert summary.detected is True
    assert summary.candidate_count == 1
    assert summary.source_file_ids == ("file_invoice_a",)
    assert summary.scan_truncated is False
    engine.dispose()


def test_duplicate_claim_summary_matches_any_source_file_in_multi_source_ticket() -> None:
    """多凭证审批中任一 source_file 命中历史审批，都要返回合并后的重复风险。"""
    engine = _connection()
    with engine.begin() as connection:
        _seed_company(connection, "company_demo")
        _seed_ticket(
            connection,
            ticket_id="approval_existing_multi_source",
            source_doc_id="file_invoice_b",
            evidence_source_file_ids=["file_invoice_b", "file_invoice_c"],
        )

        summary = summarize_duplicate_approval_claims(
            connection,
            company_id="company_demo",
            source_file_ids=["file_invoice_a", "file_invoice_c"],
            current_ticket_id=None,
        )

    assert summary.detected is True
    assert summary.candidate_count == 1
    assert summary.source_file_ids == ("file_invoice_c",)
    engine.dispose()


def test_duplicate_claim_summary_reports_scan_truncation_without_exposing_ticket_ids() -> None:
    """候选扫描被截断时只返回泛化统计，不把历史 ticket id 暴露给上层 payload。"""
    engine = _connection()
    with engine.begin() as connection:
        _seed_company(connection, "company_demo")
        _seed_ticket(
            connection,
            ticket_id="approval_existing_truncated_1",
            evidence_source_file_ids=["file_invoice_a"],
        )
        _seed_ticket(
            connection,
            ticket_id="approval_existing_truncated_2",
            evidence_source_file_ids=["file_invoice_b"],
        )

        summary = summarize_duplicate_approval_claims(
            connection,
            company_id="company_demo",
            source_file_ids=["file_invoice_a"],
            current_ticket_id=None,
            limit=1,
        )

    assert summary.detected is True
    assert summary.candidate_count == 1
    assert summary.source_file_ids == ("file_invoice_a",)
    assert summary.scan_truncated is True
    assert not hasattr(summary, "ticket_ids")
    engine.dispose()
