from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import create_engine, select

from keeya_api.application.invoice_category_backfill import (
    apply_invoice_category_backfill,
    build_invoice_category_backfill_proposals,
)
from migrations.schema import (
    companies,
    company_accounting_profiles,
    invoices,
    metadata,
    pcg_categories,
    source_files,
    users,
)


def test_build_invoice_category_backfill_proposals_from_line_items_and_existing_pcg(
    tmp_path,
) -> None:
    """历史 invoice 可以从 line_items 或既有 PCG 得到补空建议。"""

    engine = _seed_backfill_db(tmp_path)
    with engine.begin() as connection:
        proposals = build_invoice_category_backfill_proposals(connection)

    engine.dispose()

    proposals_by_invoice = {proposal.invoice_id: proposal for proposal in proposals}
    assert set(proposals_by_invoice) == {
        "invoice_line_items",
        "invoice_existing_pcg",
    }
    assert proposals_by_invoice["invoice_line_items"].suggested_category_id == "telecom_internet"
    assert proposals_by_invoice["invoice_line_items"].suggested_pcg_code == "626"
    assert proposals_by_invoice["invoice_line_items"].reason_code == (
        "invoice_line_items.telecom_internet"
    )
    assert proposals_by_invoice["invoice_existing_pcg"].suggested_category_id == (
        "telecom_internet"
    )
    assert proposals_by_invoice["invoice_existing_pcg"].suggested_pcg_code is None
    assert proposals_by_invoice["invoice_existing_pcg"].reason_code == "existing_pcg_code.626"
    assert "invoice_existing_conflict" not in proposals_by_invoice


def test_build_invoice_category_backfill_conflict_repair_requires_opt_in(tmp_path) -> None:
    """既有分类冲突只在显式 repair 模式下生成 proposal。"""

    engine = _seed_backfill_db(tmp_path)
    with engine.begin() as connection:
        default_proposals = build_invoice_category_backfill_proposals(connection)
        repair_proposals = build_invoice_category_backfill_proposals(
            connection,
            include_existing_conflicts=True,
        )

    engine.dispose()

    default_ids = {proposal.invoice_id for proposal in default_proposals}
    repair_by_invoice = {proposal.invoice_id: proposal for proposal in repair_proposals}
    assert "invoice_existing_conflict" not in default_ids
    proposal = repair_by_invoice["invoice_existing_conflict"]
    assert proposal.previous_category_id == "software_saas"
    assert proposal.previous_pcg_code == "6135"
    assert proposal.suggested_category_id == "telecom_internet"
    assert proposal.suggested_pcg_code == "626"
    assert proposal.reason_code == "repair_conflict.invoice_line_items.telecom_internet"
    assert proposal.overwrite_existing is True


def test_apply_invoice_category_backfill_updates_only_missing_fields(tmp_path) -> None:
    """apply 只写 proposal 指定的空字段，不动已有人工分类。"""

    engine = _seed_backfill_db(tmp_path)
    now = datetime(2026, 4, 28, tzinfo=UTC)
    with engine.begin() as connection:
        proposals = build_invoice_category_backfill_proposals(connection)
        updated_count = apply_invoice_category_backfill(connection, proposals, now=now)
        rows = (
            connection.execute(
                select(
                    invoices.c.id,
                    invoices.c.suggested_category_id,
                    invoices.c.suggested_pcg_code,
                    invoices.c.updated_at,
                ).order_by(invoices.c.id.asc())
            )
            .mappings()
            .all()
        )

    engine.dispose()

    rows_by_invoice = {str(row["id"]): row for row in rows}
    assert updated_count == 2
    assert rows_by_invoice["invoice_line_items"]["suggested_category_id"] == "telecom_internet"
    assert rows_by_invoice["invoice_line_items"]["suggested_pcg_code"] == "626"
    assert rows_by_invoice["invoice_line_items"]["updated_at"].date() == now.date()
    assert rows_by_invoice["invoice_existing_pcg"]["suggested_category_id"] == "telecom_internet"
    assert rows_by_invoice["invoice_existing_pcg"]["suggested_pcg_code"] == "626"
    assert rows_by_invoice["invoice_manual"]["suggested_category_id"] == "manual_category"
    assert rows_by_invoice["invoice_manual"]["suggested_pcg_code"] == "6251"
    assert rows_by_invoice["invoice_unknown"]["suggested_category_id"] is None
    assert rows_by_invoice["invoice_unknown"]["suggested_pcg_code"] is None
    assert rows_by_invoice["invoice_existing_conflict"]["suggested_category_id"] == "software_saas"
    assert rows_by_invoice["invoice_existing_conflict"]["suggested_pcg_code"] == "6135"


def test_apply_invoice_category_backfill_repairs_exact_existing_conflict(tmp_path) -> None:
    """repair proposal 只在 previous 值仍匹配时覆盖旧的本地建议。"""

    engine = _seed_backfill_db(tmp_path)
    now = datetime(2026, 4, 29, tzinfo=UTC)
    with engine.begin() as connection:
        proposals = build_invoice_category_backfill_proposals(
            connection,
            include_existing_conflicts=True,
        )
        updated_count = apply_invoice_category_backfill(connection, proposals, now=now)
        row = (
            connection.execute(
                select(
                    invoices.c.suggested_category_id,
                    invoices.c.suggested_pcg_code,
                    invoices.c.updated_at,
                ).where(invoices.c.id == "invoice_existing_conflict")
            )
            .mappings()
            .one()
        )

    engine.dispose()

    assert updated_count == 3
    assert row["suggested_category_id"] == "telecom_internet"
    assert row["suggested_pcg_code"] == "626"
    assert row["updated_at"].date() == now.date()


def _seed_backfill_db(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'invoice_category_backfill.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company_demo",
                industry_type="generic",
            )
        )
        connection.execute(
            pcg_categories.insert(),
            [
                {
                    "pcg_code": "626",
                    "pcg_class": 6,
                    "label_fr": "Frais postaux et telecommunications",
                    "label_en": "Telecom and Internet",
                    "display_name_sme": "Phone and Internet",
                    "display_name_fr": "Telecom",
                    "display_name_en": "Telecom",
                    "industry_scope": ["generic"],
                    "allow_manual_classification": True,
                    "is_active": True,
                },
                {
                    "pcg_code": "6251",
                    "pcg_class": 6,
                    "label_fr": "Voyages et deplacements",
                    "label_en": "Travel",
                    "display_name_sme": "Travel",
                    "display_name_fr": "Travel",
                    "display_name_en": "Travel",
                    "industry_scope": ["generic"],
                    "allow_manual_classification": True,
                    "is_active": True,
                },
            ],
        )
        source_rows = []
        invoice_rows = []
        for invoice_id in (
            "invoice_line_items",
            "invoice_existing_pcg",
            "invoice_existing_conflict",
            "invoice_manual",
            "invoice_unknown",
        ):
            source_file_id = f"file_{invoice_id}"
            source_rows.append(
                {
                    "id": source_file_id,
                    "company_id": "company_demo",
                    "storage_key": f"uploads/{source_file_id}.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": f"checksum-{source_file_id}",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                }
            )
            invoice_rows.append(
                {
                    "id": invoice_id,
                    "company_id": "company_demo",
                    "source_file_id": source_file_id,
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": (
                        "Generic Supplier"
                        if invoice_id == "invoice_unknown"
                        else "Orange Business"
                    ),
                    "invoice_date": datetime(2026, 4, 18, tzinfo=UTC),
                    "invoice_amount_minor": 8800,
                    "currency": "EUR",
                    "suggested_category_id": (
                        "manual_category"
                        if invoice_id == "invoice_manual"
                        else "software_saas"
                        if invoice_id == "invoice_existing_conflict"
                        else None
                    ),
                    "suggested_pcg_code": (
                        "626"
                        if invoice_id == "invoice_existing_pcg"
                        else "6251"
                        if invoice_id == "invoice_manual"
                        else "6135"
                        if invoice_id == "invoice_existing_conflict"
                        else None
                    ),
                    "line_items_json": (
                        [{"description": "Forfait fibre internet avril", "amount": 88.0}]
                        if invoice_id == "invoice_line_items"
                        else [
                            {
                                "description": "Bite Internets Birojam",
                                "amount": 22.0,
                            },
                            {
                                "description": "Mēneša maksa par zvaniem un īsziņām",
                                "amount": 18.0,
                            },
                        ]
                        if invoice_id == "invoice_existing_conflict"
                        else [{"description": "Samples- SMARTFEX Sticker S", "amount": 7.5}]
                        if invoice_id == "invoice_unknown"
                        else None
                    ),
                }
            )
        connection.execute(source_files.insert(), source_rows)
        connection.execute(invoices.insert(), invoice_rows)
    return engine
