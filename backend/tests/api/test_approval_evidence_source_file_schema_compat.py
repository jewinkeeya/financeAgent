"""审批证据 source_file 当前 schema 读取测试。"""

from __future__ import annotations

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from keeya_api.infra.approval_workflow_store import resolve_approval_ocr_evidence


def test_approval_evidence_resolver_reads_original_filename_without_schema_probe() -> None:
    """审批详情证据读取直接使用当前 source_files.original_filename 字段。

    中文注释：`original_filename` 已是当前正式 schema 的展示字段。详情读路径不能
    再为了兼容旧库每次 inspect 物理列，否则远程 PostgreSQL 会多查 pg_catalog。
    """
    engine = create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_current_source_file_tables(connection)
        connection.execute(
            text(
                """
                insert into source_files (
                    id, company_id, storage_key, mime_type, file_size, checksum,
                    source_channel, uploader_id, preview_url, download_url,
                    original_filename, created_at, updated_at
                )
                values (
                    'file_legacy_receipt_1', 'company_demo',
                    'uploads/company_demo/file_legacy_receipt_1.pdf',
                    'application/pdf', 1024, 'checksum-legacy-receipt-1',
                    'desktop', 'user_employee_1', null, null,
                    'legacy-receipt.pdf',
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )
        connection.execute(
            text(
                """
                insert into invoices (
                    id, company_id, source_file_id, verification_status,
                    confirmation_status, supplier_name, invoice_number,
                    invoice_date, invoice_amount_minor, currency,
                    suggested_category_id, suggested_pcg_code, line_items_json,
                    ocr_confidence, invoice_status, created_at, updated_at
                )
                values (
                    'invoice_legacy_receipt_1', 'company_demo',
                    'file_legacy_receipt_1', 'PASS', 'confirmed',
                    'ACME SAS', 'INV-LEGACY-1', CURRENT_TIMESTAMP,
                    12050, 'EUR', null, '6064', null, null,
                    'confirmed', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                """
            )
        )

        precheck = resolve_approval_ocr_evidence(
            connection,
            company_id="company_demo",
            source_doc_id=None,
            evidence_source_file_ids=["file_legacy_receipt_1"],
        )

    assert precheck["evidence_source_file_ids"] == ["file_legacy_receipt_1"]
    assert precheck["consumer_readiness"] == "blocked"
    assert precheck["ocr_evidence_items"] == [
        {
            "source_file_id": "file_legacy_receipt_1",
            "source_name": "legacy-receipt.pdf",
            "mime_type": "application/pdf",
            "file_type": "pdf",
            "invoice_id": "invoice_legacy_receipt_1",
            "verification_status": "PASS",
            "confirmation_status": "confirmed",
            "evidence_status": "missing_core_fields",
            "supplier_name": None,
            "invoice_date": None,
            "amount_ttc": None,
            "currency": "EUR",
            "warning_codes": [],
            "blocking_codes": ["ocr_evidence_missing_core_fields"],
        }
    ]


def _create_current_source_file_tables(connection: Connection) -> None:
    """创建包含 original_filename 的最小当前 schema。"""
    connection.execute(
        text(
            """
            create table source_files (
                id varchar(64) primary key,
                company_id varchar(64) not null,
                storage_key varchar(512) not null,
                mime_type varchar(255) not null,
                file_size integer not null,
                checksum varchar(128) not null,
                source_channel varchar(32) not null,
                uploader_id varchar(64),
                preview_url text,
                download_url text,
                original_filename varchar(255),
                created_at datetime not null,
                updated_at datetime not null
            )
            """
        )
    )
    connection.execute(
        text(
            """
            create table invoices (
                id varchar(64) primary key,
                company_id varchar(64) not null,
                source_file_id varchar(64) not null,
                verification_status varchar(16) not null,
                confirmation_status varchar(32) not null,
                supplier_name varchar(255),
                invoice_number varchar(128),
                invoice_date datetime,
                invoice_amount_minor integer,
                currency varchar(3) not null,
                suggested_category_id varchar(64),
                suggested_pcg_code varchar(16),
                line_items_json json,
                ocr_confidence float,
                invoice_status varchar(32) not null,
                created_at datetime not null,
                updated_at datetime not null
            )
            """
        )
    )
