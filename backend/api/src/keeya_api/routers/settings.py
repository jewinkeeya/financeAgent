from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from keeya_api.auth import auth_guard, get_auth_context
from keeya_api.settings.accounting_profile_service import (
    get_accounting_profile,
    patch_accounting_profile,
)
from keeya_api.settings.bank_account_settings_service import (
    create_bank_account_settings,
    list_bank_account_settings_snapshot,
    patch_bank_account_settings,
)
from keeya_api.settings.errors import SettingsFlowError
from keeya_api.settings.pcg_service import (
    create_pcg_category,
    list_pcg_settings_snapshot,
    patch_pcg_category,
)
from keeya_api.settings.service import (
    create_team_member,
    get_company_profile,
    get_team_settings_snapshot,
    patch_company_profile,
    patch_team_member,
    resync_team_members,
    save_team_integration,
)
from keeya_api.settings.team_binding_diagnostics_service import (
    get_team_binding_diagnostics,
)
from keeya_api.settings.team_sync_runs_service import get_team_sync_run_history
from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole, LlmViewScope, MaskingPolicy

router = APIRouter(tags=["settings"])
AUTH_CONTEXT_DEPENDENCY = Depends(get_auth_context)
ACCOUNTING_PROFILE_READ_DEPENDENCY = Depends(
    auth_guard(
        allowed_llm_scopes=(
            LlmViewScope.AUTHORIZED_DETAIL,
            LlmViewScope.SUMMARY_ONLY,
        ),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)
MANAGE_DEPENDENCY = Depends(
    auth_guard(
        required_actions=("team.manage",),
        allowed_llm_scopes=(LlmViewScope.AUTHORIZED_DETAIL,),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)
ACCOUNTING_PROFILE_WRITE_BASE_DEPENDENCY = Depends(
    auth_guard(
        # 中文注释：这里先允许普通登录态进入专用写权限判断，再由下方函数明确区分
        # finance/manage 与 employee。否则 employee 会被更早的 LLM scope 门禁挡住，
        # 调用方拿不到会计画像专属的越权原因。
        allowed_llm_scopes=(LlmViewScope.AUTHORIZED_DETAIL, LlmViewScope.SUMMARY_ONLY),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)


def _accounting_profile_write_dependency(
    auth_context: AuthContext = ACCOUNTING_PROFILE_WRITE_BASE_DEPENDENCY,
) -> AuthContext:
    """允许财务或管理员维护会计画像设置。"""

    # 中文注释：这里不能复用 MANAGE_DEPENDENCY，因为财务角色没有 `team.manage`，
    # 但会计画像直接影响分类、报表默认值和模板路由，是财务执行者的工作范围。
    # 分享态、LLM 可见范围和脱敏策略仍先由基础 auth_guard 收口。权限包字段已从
    # 运行时契约移除，这里直接用 canonical role 与 allowed_actions 表达写权限。
    has_accounting_profile_permission = (
        auth_context.role is AppRole.FINANCE
        or "team.manage" in auth_context.allowed_actions
    )
    if not has_accounting_profile_permission:
        raise HTTPException(
            status_code=403,
            detail="required accounting profile permission is not allowed",
        )
    return auth_context


ACCOUNTING_PROFILE_WRITE_DEPENDENCY = Depends(_accounting_profile_write_dependency)


class CompanyProfileUpdateRequest(BaseModel):
    company_name: str
    main_business_code: str
    company_scale_code: str
    default_locale: str


class TeamIntegrationRequest(BaseModel):
    teams_tenant_id: str
    client_id: str
    client_secret: str


class TeamMemberUpdateRequest(BaseModel):
    binding_status: str | None = None
    role: str | None = None


class TeamMemberCreateRequest(BaseModel):
    email: str
    name: str
    role: str


class AccountingProfileUpdateRequest(BaseModel):
    country_code: str
    accounting_standard: str
    chart_version: str
    report_regime: str
    industry_type: str
    functional_currency: str
    fiscal_year_start: str
    notes: str | None = None
    is_active: bool = True


class PcgCategoryPayloadRequest(BaseModel):
    pcg_class: int
    accounting_standard: str = "PCG_2026"
    chart_version: str = "2026.01"
    label_fr: str
    label_en: str | None = None
    label_zh: str | None = None
    display_name_sme: str
    display_name_fr: str
    display_name_en: str | None = None
    display_name_zh: str | None = None
    balance_direction: str | None = None
    needs_invoice: bool = True
    industry_scope: list[str]
    report_bucket: str | None = None
    allow_manual_classification: bool = True
    legal_ref: str | None = None
    icon: str | None = None
    color: str | None = None
    is_active: bool = True


class PcgCategoryCreateRequest(PcgCategoryPayloadRequest):
    pcg_code: str


class BankAccountSettingsUpsertRequest(BaseModel):
    display_name: str
    enterprise_type: str | None
    country_code: str


@router.get("/company/profile")
def company_profile(
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> dict[str, object]:
    try:
        return get_company_profile(auth_context)
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.patch("/company/profile")
def company_profile_update(
    request: CompanyProfileUpdateRequest,
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    try:
        return patch_company_profile(
            auth_context=auth_context,
            company_name=request.company_name,
            main_business_code=request.main_business_code,
            company_scale_code=request.company_scale_code,
            default_locale=request.default_locale,
        )
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/settings/team")
def settings_team(
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    try:
        return get_team_settings_snapshot(auth_context)
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/settings/team/binding-diagnostics")
def settings_team_binding_diagnostics(
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    """返回当前企业的 Teams 绑定诊断快照。"""

    try:
        return get_team_binding_diagnostics(auth_context)
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/settings/team/sync-runs")
def settings_team_sync_runs(
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    """返回当前企业的 Teams 同步运行历史。"""

    try:
        return get_team_sync_run_history(auth_context)
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/settings/accounting-profile")
def settings_accounting_profile(
    auth_context: AuthContext = ACCOUNTING_PROFILE_READ_DEPENDENCY,
) -> dict[str, object]:
    """返回当前租户的会计画像与模板路由诊断快照。"""

    try:
        return get_accounting_profile(auth_context)
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/settings/bank-accounts")
def settings_bank_accounts(
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    """返回当前公司银行账户基础配置快照。

    中文注释：
    这条 GET 也统一走 `MANAGE_DEPENDENCY`，因为页面会展示可编辑的银行账户真相源，
    读写权限必须和写入口保持一致，避免只读用户通过页面看到可操作字段。
    """

    try:
        return list_bank_account_settings_snapshot(auth_context)
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/settings/bank-accounts")
def settings_bank_accounts_create(
    request: BankAccountSettingsUpsertRequest,
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    """创建新的银行账户基础配置。"""

    try:
        return create_bank_account_settings(
            auth_context=auth_context,
            display_name=request.display_name,
            enterprise_type=request.enterprise_type,
            country_code=request.country_code,
        )
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.patch("/settings/bank-accounts/{bank_account_id}")
def settings_bank_accounts_update(
    bank_account_id: str,
    request: BankAccountSettingsUpsertRequest,
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    """更新现有银行账户基础配置。"""

    try:
        return patch_bank_account_settings(
            auth_context=auth_context,
            bank_account_id=bank_account_id,
            display_name=request.display_name,
            enterprise_type=request.enterprise_type,
            country_code=request.country_code,
        )
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.patch("/settings/accounting-profile")
def settings_accounting_profile_update(
    request: AccountingProfileUpdateRequest,
    auth_context: AuthContext = ACCOUNTING_PROFILE_WRITE_DEPENDENCY,
) -> dict[str, object]:
    """更新当前租户的会计画像。"""

    try:
        return patch_accounting_profile(
            auth_context=auth_context,
            country_code=request.country_code,
            accounting_standard=request.accounting_standard,
            chart_version=request.chart_version,
            report_regime=request.report_regime,
            industry_type=request.industry_type,
            functional_currency=request.functional_currency,
            fiscal_year_start=request.fiscal_year_start,
            notes=request.notes,
            is_active=request.is_active,
        )
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/settings/team/integration")
def settings_team_integration(
    request: TeamIntegrationRequest,
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    try:
        return save_team_integration(
            auth_context=auth_context,
            teams_tenant_id=request.teams_tenant_id,
            client_id=request.client_id,
            client_secret=request.client_secret,
        )
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/settings/team/resync")
def settings_team_resync(
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    try:
        return resync_team_members(auth_context)
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/settings/team/members")
def settings_team_member_create(
    request: TeamMemberCreateRequest,
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    """手动补录当前企业成员，不伪造 Teams 绑定状态。"""

    try:
        return create_team_member(
            auth_context=auth_context,
            email=request.email,
            name=request.name,
            role=request.role,
        )
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.patch("/settings/team/members/{member_id}")
def settings_team_member_update(
    member_id: str,
    request: TeamMemberUpdateRequest,
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    try:
        return patch_team_member(
            auth_context=auth_context,
            member_id=member_id,
            binding_status=request.binding_status,
            role=request.role,
        )
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/settings/pcg-categories")
def settings_pcg_categories(
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    """返回 PCG 主数据维护页所需的完整目录。"""

    try:
        return list_pcg_settings_snapshot()
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/settings/pcg-categories")
def settings_pcg_categories_create(
    request: PcgCategoryCreateRequest,
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    """创建一条新的 PCG 主数据。"""

    try:
        # settings router 只做 HTTP 入参适配与错误码映射，真正的字段校验、
        # 唯一键冲突处理和落库逻辑全部下沉到 `pcg_service`，避免后续页面再复制一套。
        return create_pcg_category(request.model_dump())
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.patch("/settings/pcg-categories/{pcg_code}")
def settings_pcg_categories_update(
    pcg_code: str,
    request: PcgCategoryPayloadRequest,
    auth_context: AuthContext = MANAGE_DEPENDENCY,
) -> dict[str, object]:
    """更新一条既有 PCG 主数据。"""

    try:
        return patch_pcg_category(pcg_code, request.model_dump())
    except SettingsFlowError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
