"""凭证列表与详情只读路由。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from keeya_api.application.invoice_checker_reason_catalog import (
    INVOICE_CHECKER_REASON_I18N_NAMESPACE,
    list_invoice_checker_reason_catalog,
)
from keeya_api.application.invoice_view_service import (
    get_invoice_detail_view,
    list_invoices_view,
)
from keeya_api.auth import auth_guard
from keeya_contracts.auth import AuthContext
from keeya_domain import LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/api/invoices", tags=["invoices"])

READ_INVOICE_AUTH = Depends(
    auth_guard(
        allowed_llm_scopes=(
            LlmViewScope.AUTHORIZED_DETAIL,
            LlmViewScope.SUMMARY_ONLY,
        ),
        allowed_masking_policies=(
            MaskingPolicy.NONE,
            MaskingPolicy.PARTIAL_MASK,
        ),
        share_mode="deny",
    )
)


class InvoiceSourceFileResponse(BaseModel):
    id: str
    created_at: str
    download_url: str
    file_name: str
    mime_type: str
    preview_url: str | None = None


class InvoiceListItemResponse(BaseModel):
    id: str
    source_file_id: str
    supplier_name: str | None = None
    invoice_number: str | None = None
    invoice_date: str | None = None
    invoice_amount_minor: int | None = None
    currency: str
    invoice_status: str
    verification_status: str
    confirmation_status: str
    ocr_confidence: float | None = None
    suggested_pcg_code: str | None = None
    match_state: str
    source_file: InvoiceSourceFileResponse


class InvoiceListResponse(BaseModel):
    items: list[InvoiceListItemResponse]
    total: int


class InvoiceLineItemResponse(BaseModel):
    description: str
    quantity: float | None = None
    unit_price_minor: int | None = None
    amount_minor: int | None = None
    tva_rate: float | None = None


class InvoiceMatchedTransactionResponse(BaseModel):
    id: str
    booked_at: str | None = None
    amount_minor: int | None = None
    currency: str | None = None
    counterparty_name: str | None = None
    description: str | None = None
    bank_reference: str | None = None
    reconciliation_status: str | None = None
    score: float | None = None
    match_confidence: str | None = None
    match_status: str | None = None


class InvoiceConfirmedFieldsResponse(BaseModel):
    document_type: str | None = None
    document_kind: str | None = None
    supplier_name: str | None = None
    supplier_siren: str | None = None
    supplier_tva_no: str | None = None
    supplier_address: str | None = None
    invoice_number: str | None = None
    invoice_date: str | None = None
    due_date: str | None = None
    amount_ht: float | int | str | None = None
    tva_rate: float | int | str | None = None
    amount_ttc: float | int | str | None = None
    tva_amount: float | int | str | None = None
    currency: str | None = None
    ocr_confidence: float | int | str | None = None
    suggested_category_id: str | None = None
    category_id: str | None = None
    suggested_pcg_code: str | None = None
    pcg_account: str | None = None


class InvoiceDetailResponse(BaseModel):
    invoice: InvoiceListItemResponse
    category_label: str | None = None
    confirmed_fields: InvoiceConfirmedFieldsResponse | None = None
    line_items: list[InvoiceLineItemResponse]
    matched_transaction: InvoiceMatchedTransactionResponse | None = None


class InvoiceCheckerReasonCatalogItemResponse(BaseModel):
    reason_code: str
    severity: str
    category: str
    suggested_action_key: str
    i18n_key: str


class InvoiceCheckerReasonCatalogResponse(BaseModel):
    namespace: str
    items: list[InvoiceCheckerReasonCatalogItemResponse]


@router.get("", response_model=InvoiceListResponse)
def get_invoices(
    auth_context: AuthContext = READ_INVOICE_AUTH,
) -> InvoiceListResponse:
    """读取当前企业的凭证列表。"""

    return InvoiceListResponse(**list_invoices_view(auth_context=auth_context))


@router.get("/checker/reason-catalog", response_model=InvoiceCheckerReasonCatalogResponse)
def get_invoice_checker_reason_catalog(
    auth_context: AuthContext = READ_INVOICE_AUTH,
) -> InvoiceCheckerReasonCatalogResponse:
    """读取凭证 OCR checker reason_code 的展示 metadata。"""

    # AI 编辑注释：catalog 是静态展示注册表，但仍复用 invoice router 的鉴权依赖，
    # 避免在凭证命名空间下新增匿名可访问入口；`auth_context` 只作为依赖门禁，
    # 不参与租户数据读取或 reason_code 过滤。
    _ = auth_context
    return InvoiceCheckerReasonCatalogResponse(
        namespace=INVOICE_CHECKER_REASON_I18N_NAMESPACE,
        items=[
            InvoiceCheckerReasonCatalogItemResponse(**item)
            for item in list_invoice_checker_reason_catalog()
        ],
    )


@router.get("/{invoice_id}", response_model=InvoiceDetailResponse)
def get_invoice_detail(
    invoice_id: str,
    approval_ticket_id: str | None = None,
    auth_context: AuthContext = READ_INVOICE_AUTH,
) -> InvoiceDetailResponse:
    """读取单张凭证详情。"""

    return InvoiceDetailResponse(
        **get_invoice_detail_view(
            auth_context=auth_context,
            invoice_id=invoice_id,
            approval_ticket_id=approval_ticket_id,
        )
    )
