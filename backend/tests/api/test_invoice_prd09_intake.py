from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, select

from keeya_api.application.invoice_category_suggestion import (
    suggest_invoice_category_from_confirmed_fields,
)
from keeya_api.infra.prd09_intake_store import (
    _map_confirmed_invoice_fields,
    project_confirmed_invoice_fields,
    project_invoice_ocr_candidate_fields,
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

_GENERIC_PCG_CATEGORIES = [
    {
        "pcg_code": "626",
        "is_active": True,
        "allow_manual_classification": True,
        "industry_scope": ["generic"],
    }
]


def _generic_pcg_categories(*pcg_codes: str) -> list[dict[str, object]]:
    return [
        {
            "pcg_code": pcg_code,
            "is_active": True,
            "allow_manual_classification": True,
            "industry_scope": ["generic"],
        }
        for pcg_code in pcg_codes
    ]


def test_invoice_prd09_mapping_accepts_confirmed_fields_without_supplier_name() -> None:
    """已确认凭证 supplier_name 可空，PRD09 intake 只要求日期、金额和币种。"""

    mapped = _map_confirmed_invoice_fields(
        {
            "invoice_date": "2026-04-18",
            "amount_ttc": "120.50",
            "currency": "EUR",
            "invoice_number": "INV-2026-001",
        }
    )

    assert mapped is not None
    assert "supplier_name" not in mapped
    assert mapped["invoice_date"].date().isoformat() == "2026-04-18"
    assert mapped["invoice_date"].tzinfo is UTC
    assert mapped["invoice_amount_minor"] == 12050
    assert mapped["currency"] == "EUR"
    assert mapped["invoice_number"] == "INV-2026-001"


def test_invoice_prd09_mapping_accepts_confirmed_credit_note_negative_amount() -> None:
    """贷项发票金额可为负数，但仍是已确认金额事实，不能被当作缺失字段。"""

    mapped = _map_confirmed_invoice_fields(
        {
            "invoice_date": "2021-08-31",
            "amount_ttc": "-10000.00",
            "currency": "EUR",
            "invoice_number": "CN-REDMOND-0821",
        }
    )

    assert mapped is not None
    assert mapped["invoice_amount_minor"] == -1000000


def test_invoice_prd09_mapping_keeps_confirmed_line_items_json() -> None:
    """confirmed_fields 中的 line_items 会投影到 invoices.line_items_json。"""

    mapped = _map_confirmed_invoice_fields(
        {
            "invoice_date": "2026-04-18",
            "amount_ttc": "67.50",
            "currency": "EUR",
            "line_items": [
                {
                    "description": "Samples- SMARTFEX Sticker S",
                    "quantity": 5.0,
                    "unit_price": 1.5,
                    "amount": 7.5,
                    "tva_rate": 0.0,
                },
                {
                    "description": "Samples- SMARTFEX Sticker 20",
                    "quantity": 5.0,
                    "unit_price": 12.0,
                    "amount": 60.0,
                    "tva_rate": 0.0,
                },
            ],
        }
    )

    assert mapped is not None
    assert mapped["line_items_json"] == [
        {
            "description": "Samples- SMARTFEX Sticker S",
            "quantity": 5.0,
            "unit_price": 1.5,
            "amount": 7.5,
            "tva_rate": 0.0,
        },
        {
            "description": "Samples- SMARTFEX Sticker 20",
            "quantity": 5.0,
            "unit_price": 12.0,
            "amount": 60.0,
            "tva_rate": 0.0,
        },
    ]


def test_invoice_category_suggestion_keeps_explicit_confirmed_category() -> None:
    """OCR / 人工已确认的分类字段优先于本地 line_items 建议。"""

    suggestion = suggest_invoice_category_from_confirmed_fields(
        {
            "suggested_category_id": "manual-category",
            "suggested_pcg_code": "6251",
            "line_items": [{"description": "Forfait fibre internet avril"}],
        },
        candidate_pcg_categories=_GENERIC_PCG_CATEGORIES,
        industry_type="generic",
    )

    assert suggestion is None


def test_invoice_category_suggestion_does_not_fake_unknown_category() -> None:
    """未命中高置信本地规则时，不能为了填字段写入默认 PCG。"""

    suggestion = suggest_invoice_category_from_confirmed_fields(
        {
            "supplier_name": "Generic Supplier",
            "line_items": [{"description": "Samples- SMARTFEX Sticker S"}],
        },
        candidate_pcg_categories=_GENERIC_PCG_CATEGORIES,
        industry_type="generic",
    )

    assert suggestion is None


@pytest.mark.parametrize(
    ("confirmed_fields", "expected_category_id", "expected_pcg_code"),
    [
        (
            {
                "supplier_name": "Bite Latvija",
                "line_items": [{"description": "Bite Internets Birojam"}],
            },
            "telecom_internet",
            "626",
        ),
        (
            {
                "supplier_name": "INTERGAZ SIA",
                "line_items": [{"description": "Gāzes balons propāns"}],
            },
            "utilities",
            "6061",
        ),
        (
            {
                "supplier_name": "Skrivanek Baltic SIA",
                "line_items": [{"description": "Rakstisks tulkojums ar stilistisko uzlabosanu"}],
            },
            "professional_fees",
            "6226",
        ),
        (
            {
                "supplier_name": "Redmond",
                "line_items": [
                    {"description": "Delivery and installation of passive fire protection system"}
                ],
            },
            "subcontracted_services",
            "604",
        ),
        (
            {
                "supplier_name": "Bite Latvija",
                "line_items": [{"description": "Bitdefender GravityZone Antivīruss"}],
            },
            "software_saas",
            "6135",
        ),
    ],
)
def test_invoice_category_suggestion_covers_invoices2021_samples(
    confirmed_fields: dict[str, object],
    expected_category_id: str,
    expected_pcg_code: str,
) -> None:
    """Invoices2021 的高置信行项目应补齐本地 PCG 建议字段。"""

    suggestion = suggest_invoice_category_from_confirmed_fields(
        confirmed_fields,
        candidate_pcg_categories=_generic_pcg_categories("604", "6061", "6135", "6226", "626"),
        industry_type="061",
    )

    assert suggestion is not None
    assert suggestion.category_id == expected_category_id
    assert suggestion.pcg_code == expected_pcg_code


def test_project_confirmed_invoice_fields_suggests_category_from_line_items(
    tmp_path,
) -> None:
    """confirmed line_items 足够明确时，应补齐 invoice 分类建议字段。"""

    database_url = f"sqlite:///{tmp_path / 'invoice_prd09_projection.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    now = datetime(2026, 4, 18, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        connection.execute(
            source_files.insert().values(
                id="file_invoice_orange_1",
                company_id="company_demo",
                storage_key="uploads/file_invoice_orange_1.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-file-invoice-orange-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
        )
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company_demo",
                industry_type="generic",
            )
        )
        connection.execute(
            pcg_categories.insert().values(
                pcg_code="626",
                pcg_class=6,
                label_fr="Frais postaux et telecommunications",
                label_en="Telecom and Internet",
                display_name_sme="Phone and Internet",
                display_name_fr="Telecom",
                display_name_en="Telecom",
                industry_scope=["generic"],
                allow_manual_classification=True,
                is_active=True,
            )
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_orange_1",
                company_id="company_demo",
                source_file_id="file_invoice_orange_1",
                verification_status="PASS",
                confirmation_status="confirmed",
                currency="EUR",
            )
        )

        accepted = project_confirmed_invoice_fields(
            connection,
            company_id="company_demo",
            source_file_id="file_invoice_orange_1",
            confirmed_fields={
                "supplier_name": "Orange Business",
                "invoice_date": "2026-04-18",
                "amount_ttc": "88.00",
                "currency": "EUR",
                "line_items": [
                    {
                        "description": "Forfait fibre internet avril",
                        "quantity": 1,
                        "amount": 88.0,
                    }
                ],
            },
            now=now,
        )
        invoice_row = (
            connection.execute(select(invoices).where(invoices.c.id == "invoice_orange_1"))
            .mappings()
            .one()
        )

    engine.dispose()

    assert accepted is True
    assert invoice_row["suggested_category_id"] == "telecom_internet"
    assert invoice_row["suggested_pcg_code"] == "626"
    # 中文注释：confirmed_fields 已完成可信投影时，发票主记录也要进入 confirmed；
    # 否则真实样本会出现 confirmation_status 已确认但 invoice_status 仍待确认。
    assert invoice_row["invoice_status"] == "confirmed"
    assert invoice_row["line_items_json"] == [
        {
            "description": "Forfait fibre internet avril",
            "quantity": 1,
            "amount": 88.0,
        }
    ]


def test_project_invoice_ocr_candidate_fields_only_fills_display_candidate_columns(
    tmp_path,
) -> None:
    """WARN 候选 OCR 可补展示字段，但不能写 confirmed 金额日期或 PRD09 事实。"""

    database_url = f"sqlite:///{tmp_path / 'invoice_candidate_projection.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    now = datetime(2026, 4, 28, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        connection.execute(
            source_files.insert().values(
                id="file_invoice_intergaz_1",
                company_id="company_demo",
                storage_key="uploads/file_invoice_intergaz_1.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-file-invoice-intergaz-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
        )
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company_demo",
                industry_type="061",
            )
        )
        connection.execute(
            pcg_categories.insert().values(
                pcg_code="6061",
                pcg_class=6,
                label_fr="Eau, electricite et gaz",
                label_en="Utilities",
                display_name_sme="Utilities",
                display_name_fr="Eau et energie",
                display_name_en="Utilities",
                industry_scope=["generic"],
                allow_manual_classification=True,
                is_active=True,
            )
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_intergaz_1",
                company_id="company_demo",
                source_file_id="file_invoice_intergaz_1",
                verification_status="WARN",
                confirmation_status="needs_review",
                currency="EUR",
            )
        )

        accepted = project_invoice_ocr_candidate_fields(
            connection,
            company_id="company_demo",
            source_file_id="file_invoice_intergaz_1",
            normalized_values={
                "supplier_name": "INTERGAZ SIA",
                "invoice_date": "2021.gada 31.oktobrī",
                "amount_ttc": 48.4,
                "currency": "EUR",
                "document_kind": "invoice",
                "ocr_confidence": 0.95,
            },
            now=now,
        )
        invoice_row = (
            connection.execute(select(invoices).where(invoices.c.id == "invoice_intergaz_1"))
            .mappings()
            .one()
        )

    engine.dispose()

    assert accepted is True
    assert invoice_row["ocr_confidence"] == 0.95
    assert invoice_row["suggested_category_id"] == "utilities"
    assert invoice_row["suggested_pcg_code"] == "6061"
    # 中文注释：WARN/needs_review 只允许写 OCR 候选展示字段，不能被候选投影
    # 顺带提升为 confirmed，防止未复核凭证进入正式确认态。
    assert invoice_row["invoice_status"] == "pending_confirmation"
    assert invoice_row["invoice_amount_minor"] is None
    assert invoice_row["invoice_date"] is None


def test_project_confirmed_invoice_fields_suggests_raw_materials_from_microcapsules(
    tmp_path,
) -> None:
    """材料类行项目应给出保守 PCG 建议，而不是只保留 line_items_json。"""

    database_url = f"sqlite:///{tmp_path / 'invoice_material_projection.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    now = datetime(2026, 4, 28, tzinfo=UTC)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        connection.execute(
            source_files.insert().values(
                id="file_invoice_microcapsules_1",
                company_id="company_demo",
                storage_key="uploads/file_invoice_microcapsules_1.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-file-invoice-microcapsules-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
        )
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company_demo",
                industry_type="061",
            )
        )
        connection.execute(
            pcg_categories.insert().values(
                pcg_code="601",
                pcg_class=6,
                label_fr="Achats stockes - Matieres premieres",
                label_en="Raw Material Purchases",
                display_name_sme="Raw Materials",
                display_name_fr="Achats de matieres premieres",
                display_name_en="Raw Material Purchases",
                industry_scope=["production"],
                allow_manual_classification=True,
                is_active=True,
            )
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_microcapsules_1",
                company_id="company_demo",
                source_file_id="file_invoice_microcapsules_1",
                verification_status="PASS",
                confirmation_status="confirmed",
                currency="EUR",
            )
        )

        accepted = project_confirmed_invoice_fields(
            connection,
            company_id="company_demo",
            source_file_id="file_invoice_microcapsules_1",
            confirmed_fields={
                "supplier_name": "Reg. number: LV50203066901",
                "invoice_date": "2018-11-01",
                "amount_ttc": 1800.0,
                "currency": "EUR",
                "line_items": [
                    {
                        "description": "Microcapsules with Perfluoro",
                        "quantity": 3.0,
                        "unit_price": 600.0,
                        "amount": 1800.0,
                    }
                ],
            },
            now=now,
        )
        invoice_row = (
            connection.execute(
                select(invoices).where(invoices.c.id == "invoice_microcapsules_1")
            )
            .mappings()
            .one()
        )

    engine.dispose()

    assert accepted is True
    assert invoice_row["suggested_category_id"] == "raw_materials"
    assert invoice_row["suggested_pcg_code"] == "601"
