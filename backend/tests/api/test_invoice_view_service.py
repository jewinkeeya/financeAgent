from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine

from keeya_api.application.invoice_view_service import (
    _build_invoice_item_payload,
    get_invoice_detail_view,
    list_invoices_view,
)
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from migrations.schema import companies, invoices, metadata, source_files


def test_invoice_item_payload_exposes_source_file_upload_time() -> None:
    # AI 编辑注释：凭证详情页副标题需要展示 source_file 的上传时间，
    # 这里锁定只读 API 投影必须把原始文件 created_at 原样带给前端；
    # 该字段只是审计元数据，不改变 OCR/确认/对账等业务可信边界。
    payload = _build_invoice_item_payload(
        {
            "id": "inv_demo",
            "source_file_id": "file_demo",
            "source_file_mime_type": "application/pdf",
            "source_file_download_url": None,
            "source_file_preview_url": None,
            "source_file_storage_key": "companies/acme/file_demo/invoice.pdf",
            "source_file_created_at": datetime(2026, 4, 18, 10, 15, tzinfo=UTC),
            "supplier_name": None,
            "invoice_number": None,
            "invoice_date": None,
            "invoice_amount_minor": None,
            "currency": "EUR",
            "invoice_status": "pending",
            "verification_status": "PASS",
            "confirmation_status": "pending",
            "ocr_confidence": None,
            "suggested_pcg_code": None,
        },
        latest_match_row=None,
    )

    assert payload["source_file"]["created_at"] == "2026-04-18T10:15:00+00:00"


def test_invoice_list_view_only_shows_confirmed_non_failed_invoices(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # AI 编辑注释：OCR runtime 会为待确认/失败任务保留 invoice 壳用于审批确认面和审计链路，
    # 但 Artifacts > Invoices 是正式凭证清单，只能展示已经确认且 checker 未失败的记录。
    # 这里同时锁定 WARN+confirmed 仍可见，pending_review/FAIL 均不可见。
    database_url = _seed_invoice_artifact_visibility_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    result = list_invoices_view(auth_context=_finance_auth_context())

    assert [item["id"] for item in result["items"]] == ["invoice_confirmed_warn"]
    assert result["items"][0]["match_state"] == "unmatched"
    assert result["total"] == 1
    reset_engine_cache()


def test_invoice_detail_view_exposes_confirmed_ocr_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # AI 编辑注释：凭证详情的 extracted information 必须读取确认后的 OCR 字段快照。
    # 欧洲市场下发票号、供应商税号、法定识别号和税率必须分开展示；
    # 这里明确锁定只暴露 confirmed_fields_json，不允许详情页从 raw/normalized 候选或聊天摘要里补值。
    database_url = _seed_invoice_artifact_visibility_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    result = get_invoice_detail_view(
        auth_context=_finance_auth_context(),
        invoice_id="invoice_confirmed_warn",
    )

    assert result["confirmed_fields"] == {
        "amount_ht": 100.0,
        "amount_ttc": 120.5,
        "currency": "EUR",
        "document_type": "facture",
        "due_date": "2026-05-22",
        "invoice_number": "INV-CONFIRMED",
        "invoice_date": "2026-04-22",
        "ocr_confidence": "high",
        "supplier_address": "1 Demo Street, Riga",
        "supplier_name": "Confirmed Supplier",
        "supplier_siren": "12345678901234",
        "supplier_tva_no": "FRAB123456789",
        "suggested_pcg_code": "606",
        "tva_amount": 20.5,
        "tva_rate": 21.0,
    }
    assert result["line_items"] == [
        {
            "amount_minor": 12050,
            "description": "Consulting service",
            "quantity": 1.0,
            "tva_rate": 21.0,
            "unit_price_minor": 12050,
        }
    ]
    reset_engine_cache()


@pytest.mark.parametrize(
    "invoice_id",
    ["invoice_pending_review", "invoice_failed_pending_upload"],
)
def test_invoice_detail_view_returns_404_for_unconfirmed_or_failed_candidates(
    invoice_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # AI 编辑注释：待确认和失败 OCR 候选应从审批确认面或材料区继续处理；
    # 直接访问 invoice detail 也不能出现一个“凭证详情”，否则用户会把未确认候选误认为正式凭证。
    database_url = _seed_invoice_artifact_visibility_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    with pytest.raises(HTTPException) as exc_info:
        get_invoice_detail_view(
            auth_context=_finance_auth_context(),
            invoice_id=invoice_id,
        )

    assert exc_info.value.status_code == 404
    reset_engine_cache()


def _seed_invoice_artifact_visibility_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'invoice_artifact_visibility.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    ocr_invoice_records.metadata.create_all(engine)
    now = datetime(2026, 4, 22, 12, 0, tzinfo=UTC)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "source_confirmed_warn",
                    "company_id": "company_demo",
                    "storage_key": "source_files/company_demo/source_confirmed_warn.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1200,
                    "checksum": "a" * 64,
                    "source_channel": "desktop",
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": "source_pending_review",
                    "company_id": "company_demo",
                    "storage_key": "source_files/company_demo/source_pending_review.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1800,
                    "checksum": "c" * 64,
                    "source_channel": "desktop",
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": "source_failed_pending_upload",
                    "company_id": "company_demo",
                    "storage_key": "source_files/company_demo/source_failed_pending_upload.jpg",
                    "mime_type": "image/jpeg",
                    "file_size": 2400,
                    "checksum": "b" * 64,
                    "source_channel": "desktop",
                    "created_at": now,
                    "updated_at": now,
                },
            ],
        )
        connection.execute(
            invoices.insert(),
            [
                {
                    "id": "invoice_confirmed_warn",
                    "company_id": "company_demo",
                    "source_file_id": "source_confirmed_warn",
                    "verification_status": "WARN",
                    "confirmation_status": "confirmed",
                    "supplier_name": "Confirmed Supplier",
                    "invoice_number": "INV-CONFIRMED",
                    "invoice_date": now,
                    "invoice_amount_minor": 12050,
                    "currency": "EUR",
                    "line_items_json": [
                        {
                            "amount": 120.5,
                            "description": "Consulting service",
                            "quantity": 1,
                            "tva_rate": 21,
                            "unit_price": 120.5,
                        }
                    ],
                    "invoice_status": "pending_confirmation",
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": "invoice_pending_review",
                    "company_id": "company_demo",
                    "source_file_id": "source_pending_review",
                    "verification_status": "WARN",
                    "confirmation_status": "pending_review",
                    "supplier_name": "Pending Supplier",
                    "invoice_number": "INV-PENDING",
                    "invoice_date": now,
                    "invoice_amount_minor": 8050,
                    "currency": "EUR",
                    "line_items_json": None,
                    "invoice_status": "pending_confirmation",
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": "invoice_failed_pending_upload",
                    "company_id": "company_demo",
                    "source_file_id": "source_failed_pending_upload",
                    "verification_status": "FAIL",
                    "confirmation_status": "pending_upload",
                    "supplier_name": None,
                    "invoice_number": None,
                    "invoice_date": None,
                    "invoice_amount_minor": None,
                    "currency": "EUR",
                    "line_items_json": None,
                    "invoice_status": "pending_confirmation",
                    "created_at": now,
                    "updated_at": now,
                },
            ],
        )
        connection.execute(
            ocr_invoice_records.insert().values(
                id="ocr_invoice_confirmed_warn",
                company_id="company_demo",
                invoice_id="invoice_confirmed_warn",
                source_file_id="source_confirmed_warn",
                job_id="job_confirmed_warn",
                raw_values_json={},
                normalized_values_json={},
                confirmed_fields_json={
                    "amount_ht": 100.0,
                    "amount_ttc": 120.5,
                    "currency": "EUR",
                    "document_type": "facture",
                    "due_date": "2026-05-22",
                    "invoice_number": "INV-CONFIRMED",
                    "invoice_date": "2026-04-22",
                    "ocr_confidence": "high",
                    "supplier_address": "1 Demo Street, Riga",
                    "supplier_name": "Confirmed Supplier",
                    "supplier_siren": "12345678901234",
                    "supplier_tva_no": "FRAB123456789",
                    "suggested_pcg_code": "606",
                    "tva_amount": 20.5,
                    "tva_rate": 21.0,
                },
                created_at=now,
                updated_at=now,
            )
        )
    engine.dispose()
    return database_url


def _finance_auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["invoice.read"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )
