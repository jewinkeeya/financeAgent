"""Application services for company settings and Teams sync."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy.engine import RowMapping

from keeya_api.auth.repository import insert_audit_log
from keeya_api.auth.tokens import (
    build_teams_binding_source_id,
    generate_short_id,
    generate_teams_binding_id,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.teams_profile_asset_store import write_teams_profile_photo
from keeya_api.security.secrets import (
    SecretConfigurationError,
    SecretDecryptionError,
    decrypt_secret,
    describe_secret_storage_status,
    encrypt_secret,
)
from keeya_api.settings.errors import SettingsFlowError
from keeya_api.settings.repository import (
    MissingSettingsTableError,
    find_user_by_email,
    finish_team_sync_run,
    insert_manual_user,
    insert_manual_user_company_access,
    insert_team_sync_run,
    list_team_members,
    load_company_settings,
    load_teams_integration,
    load_user_company_access_for_user,
    update_company_settings,
    update_team_member,
    update_teams_integration_sync_state,
    upsert_synced_teams_binding,
    upsert_synced_user,
    upsert_synced_user_company_access,
    upsert_teams_integration,
)
from keeya_api.teams.sync import (
    TeamsSyncConfigurationError,
    TeamsSyncProviderError,
    get_teams_sync_provider,
)
from keeya_contracts.auth import AuthContext

SUPPORTED_LOCALES = ("en-US", "fr-FR")
CUSTOMER_TEAM_MEMBER_ROLES = ("owner", "finance", "employee", "department_head")
TEAM_SETTINGS_STORAGE_NOT_READY_DETAIL = (
    "Team settings storage is not initialized. Run the latest backend migrations."
)

def get_company_profile(auth_context: AuthContext) -> dict[str, object]:
    """Return the company profile payload consumed by the web settings page."""

    with get_engine().begin() as connection:
        company_row = load_company_settings(
            connection=connection,
            company_id=auth_context.company_id,
        )
    if company_row is None:
        raise SettingsFlowError(status_code=404, detail="company profile not found")
    return _build_company_profile(company_row=company_row)


def patch_company_profile(
    *,
    auth_context: AuthContext,
    company_name: str,
    main_business_code: str,
    company_scale_code: str,
    default_locale: str,
) -> dict[str, object]:
    """Update company profile settings and return a fresh snapshot."""

    if not company_name.strip():
        raise SettingsFlowError(status_code=400, detail="company name is required")
    if not main_business_code.strip():
        raise SettingsFlowError(status_code=400, detail="main business is required")
    if not company_scale_code.strip():
        raise SettingsFlowError(status_code=400, detail="company scale is required")
    if default_locale not in SUPPORTED_LOCALES:
        raise SettingsFlowError(status_code=400, detail="default locale is not supported")

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        # 设置页只允许维护 profile 字段；consent 时间属于激活审计，不在这里覆盖。
        update_company_settings(
            connection=connection,
            company_id=auth_context.company_id,
            company_name=company_name.strip(),
            main_business_code=main_business_code.strip(),
            company_scale_code=company_scale_code.strip(),
            default_locale=default_locale,
            updated_at=now,
        )
    return get_company_profile(auth_context)


def get_team_settings_snapshot(auth_context: AuthContext) -> dict[str, object]:
    """Return team settings and member list for the current company."""

    with get_engine().begin() as connection:
        try:
            integration_row = load_teams_integration(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except MissingSettingsTableError:
            # `/settings/team` 需要在“代码已升级、库还没补迁移”的现场
            # 继续可读，否则用户连 Settings 页面都打不开。这里把缺表视为
            # “尚未配置 Teams 集成”，让页面先展示默认空态并引导后续补迁移。
            integration_row = None
        member_rows = list_team_members(
            connection=connection,
            company_id=auth_context.company_id,
        )
    return _build_team_snapshot(integration_row=integration_row, member_rows=member_rows)


def save_team_integration(
    *,
    auth_context: AuthContext,
    teams_tenant_id: str,
    client_id: str,
    client_secret: str,
) -> dict[str, object]:
    """Store encrypted Teams credentials and return the updated team snapshot."""

    if not teams_tenant_id.strip() or not client_id.strip():
        raise SettingsFlowError(status_code=400, detail="Teams integration fields are required")

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        try:
            existing_integration = load_teams_integration(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except MissingSettingsTableError as exc:
            raise SettingsFlowError(
                status_code=503,
                detail=TEAM_SETTINGS_STORAGE_NOT_READY_DETAIL,
            ) from exc

        if client_secret:
            try:
                secret_ciphertext = encrypt_secret(client_secret)
            except SecretConfigurationError as exc:
                raise SettingsFlowError(status_code=503, detail=str(exc)) from exc
            secret_last_four = client_secret[-4:]
        else:
            if existing_integration is None:
                raise SettingsFlowError(
                    status_code=400,
                    detail="Client secret is required when configuring Teams integration",
                )
            # 中文注释：管理员只编辑 tenant/client 元数据时必须允许沿用既有 secret。
            # 这里显式复用库里已有的密文和尾号，避免前端抽屉每次保存都强制重新粘贴 secret。
            secret_ciphertext = str(existing_integration["secret_ciphertext"])
            secret_last_four = str(existing_integration["secret_last_four"])

        try:
            # 只保存密文和尾号；API 响应永远不回传 secret 明文或密文。
            upsert_teams_integration(
                connection=connection,
                company_id=auth_context.company_id,
                teams_tenant_id=teams_tenant_id.strip(),
                client_id=client_id.strip(),
                secret_ciphertext=secret_ciphertext,
                secret_last_four=secret_last_four,
                now=now,
            )
        except MissingSettingsTableError as exc:
            raise SettingsFlowError(
                status_code=503,
                detail=TEAM_SETTINGS_STORAGE_NOT_READY_DETAIL,
            ) from exc
    return get_team_settings_snapshot(auth_context)


def resync_team_members(auth_context: AuthContext) -> dict[str, object]:
    """Run Teams member sync and return a fresh team snapshot."""

    now = datetime.now(UTC)
    run_id = generate_short_id("team_sync")
    with get_engine().begin() as connection:
        try:
            integration_row = load_teams_integration(
                connection=connection,
                company_id=auth_context.company_id,
            )
        except MissingSettingsTableError as exc:
            raise SettingsFlowError(
                status_code=503,
                detail=TEAM_SETTINGS_STORAGE_NOT_READY_DETAIL,
            ) from exc
        if integration_row is None:
            raise SettingsFlowError(status_code=409, detail="Teams integration is not configured")

    try:
        # AI 编辑注释：
        # secret storage 缺失或密文无法解开时，这次调用连 provider 都无法安全启动。
        # 因此必须在插入 `team_sync_runs` 之前先完成解密前置检查，避免把“尚未具备执行条件”
        # 的请求落成一条 `running -> failed` 历史记录，污染 run history。
        client_secret = decrypt_secret(str(integration_row["secret_ciphertext"]))
    except (SecretConfigurationError, SecretDecryptionError) as exc:
        raise SettingsFlowError(status_code=503, detail=str(exc)) from exc

    with get_engine().begin() as connection:
        insert_team_sync_run(
            connection=connection,
            payload={
                "id": run_id,
                "company_id": auth_context.company_id,
                "status": "running",
                "started_at": now,
            },
        )

    try:
        provider = get_teams_sync_provider()
        members = provider.fetch_members(
            teams_tenant_id=str(integration_row["teams_tenant_id"]),
            client_id=str(integration_row["client_id"]),
            client_secret=client_secret,
        )
    except (
        TeamsSyncConfigurationError,
        TeamsSyncProviderError,
    ) as exc:
        _finish_failed_sync(
            company_id=auth_context.company_id,
            run_id=run_id,
            error_message=str(exc),
        )
        raise SettingsFlowError(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        # 同步 run 一旦插入就必须落到终态；即使未来 provider 抛出未分类的
        # HTTP/SDK 异常，也不能让数据库里长期停留 running。
        _finish_failed_sync(
            company_id=auth_context.company_id,
            run_id=run_id,
            error_message=str(exc) or exc.__class__.__name__,
        )
        raise SettingsFlowError(status_code=503, detail="Teams sync failed") from exc

    imported_count = 0
    updated_count = 0
    finished_at = datetime.now(UTC)
    manager_teams_user_ids = {
        member.manager_teams_user_id
        for member in members
        if member.manager_teams_user_id
    }
    with get_engine().begin() as connection:
        try:
            # 同步按邮箱幂等 upsert 用户和公司访问关系，再按 Teams user id upsert binding。
            for member in members:
                email = member.email.strip().lower()
                user_id, user_inserted = upsert_synced_user(
                    connection=connection,
                    user_id=generate_short_id("user"),
                    email=email,
                    name=member.display_name,
                )
                access_inserted = upsert_synced_user_company_access(
                    connection=connection,
                    access_id=generate_short_id("access"),
                    company_id=auth_context.company_id,
                    user_id=user_id,
                    # 中文注释：当前没有独立“角色维护后台”，因此把 Teams 目录里
                    # 被其他成员引用为 manager 的账号自动收敛为 department_head。
                    # owner/finance 会在 repository 层保持优先级，不会被这里覆盖。
                    target_role=(
                        "department_head"
                        if member.teams_user_id in manager_teams_user_ids
                        else "employee"
                    ),
                    invited_by=auth_context.user_id,
                    granted_at=finished_at,
                )
                if user_inserted or access_inserted:
                    imported_count += 1
                else:
                    updated_count += 1
                internal_binding_row_id = generate_teams_binding_id(
                    company_id=auth_context.company_id,
                    teams_user_id=member.teams_user_id,
                )
                binding_source_id = build_teams_binding_source_id(
                    teams_tenant_id=member.teams_tenant_id,
                    teams_object_id=member.teams_object_id,
                )
                teams_photo_storage_key = None
                if member.photo_bytes is not None:
                    # 中文注释：
                    # 头像是目录画像资源，不适合直接塞进 `teams_user_bindings`。
                    # 这里把原始字节落到本地资源目录，再把稳定 `storage_key`
                    # 回写到绑定表，既满足当前展示需求，也为未来对象存储迁移留出口。
                    teams_photo_storage_key = write_teams_profile_photo(
                        company_id=auth_context.company_id,
                        binding_id=binding_source_id or internal_binding_row_id,
                        content=member.photo_bytes,
                        content_type=member.photo_content_type,
                    )
                upsert_synced_teams_binding(
                    connection=connection,
                    # 中文注释：`teams_user_bindings.id` 是 `varchar(64)`。
                    # resync 不能再把 company_id 和长 Graph user id 直接拼进主键，
                    # 否则生产环境里会在 insert 阶段触发长度溢出。
                    # 这里统一改用稳定摘要 ID，既保留幂等定位能力，也满足 schema 上限。
                    row_id=internal_binding_row_id,
                    company_id=auth_context.company_id,
                    user_id=user_id,
                    teams_user_id=member.teams_user_id,
                    binding_id=binding_source_id,
                    teams_tenant_id=member.teams_tenant_id,
                    teams_object_id=member.teams_object_id,
                    teams_user_name=member.display_name,
                    teams_email=member.teams_email,
                    teams_user_principal_name=member.teams_user_principal_name,
                    teams_department=member.teams_department,
                    teams_job_title=member.teams_job_title,
                    manager_binding_id=member.manager_binding_id,
                    manager_teams_user_id=member.manager_teams_user_id,
                    manager_name=member.manager_name,
                    manager_email=member.manager_email,
                    teams_photo_storage_key=teams_photo_storage_key,
                    teams_profile_synced_at=finished_at,
                    teams_account_enabled=member.teams_account_enabled,
                    teams_office_location=member.teams_office_location,
                    teams_employee_id=member.teams_employee_id,
                    updated_at=finished_at,
                )
            finish_team_sync_run(
                connection=connection,
                run_id=run_id,
                values={
                    "status": "success",
                    "finished_at": finished_at,
                    "imported_count": imported_count,
                    "updated_count": updated_count,
                    "failed_count": 0,
                    "error_message": None,
                },
            )
            update_teams_integration_sync_state(
                connection=connection,
                company_id=auth_context.company_id,
                connection_status="connected",
                last_synced_at=finished_at,
                last_sync_error=None,
                updated_at=finished_at,
            )
        except MissingSettingsTableError as exc:
            raise SettingsFlowError(
                status_code=503,
                detail=TEAM_SETTINGS_STORAGE_NOT_READY_DETAIL,
            ) from exc
    return get_team_settings_snapshot(auth_context)


def patch_team_member(
    *,
    auth_context: AuthContext,
    member_id: str,
    binding_status: str | None,
    role: str | None,
) -> dict[str, object]:
    """Update a team member role and return a fresh team settings snapshot."""

    db_binding_status = _to_db_binding_status(binding_status)
    normalized_role = role.strip() if role is not None else None
    if normalized_role is not None and normalized_role not in CUSTOMER_TEAM_MEMBER_ROLES:
        raise SettingsFlowError(status_code=400, detail="team member role is not supported")
    with get_engine().begin() as connection:
        update_team_member(
            connection=connection,
            company_id=auth_context.company_id,
            member_id=member_id,
            binding_status=db_binding_status,
            role=normalized_role,
        )
    return get_team_settings_snapshot(auth_context)


def create_team_member(
    *,
    auth_context: AuthContext,
    email: str,
    name: str,
    role: str,
) -> dict[str, object]:
    """Create a manually managed company member and return a fresh snapshot."""

    normalized_email = email.strip().lower()
    normalized_name = name.strip()
    normalized_role = role.strip()
    if not normalized_email or "@" not in normalized_email:
        raise SettingsFlowError(status_code=400, detail="team member email is required")
    if not normalized_name:
        raise SettingsFlowError(status_code=400, detail="team member name is required")
    if normalized_role not in CUSTOMER_TEAM_MEMBER_ROLES:
        raise SettingsFlowError(status_code=400, detail="team member role is not supported")

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        existing_user = find_user_by_email(connection=connection, email=normalized_email)
        if existing_user is None:
            user_id = insert_manual_user(
                connection=connection,
                user_id=generate_short_id("user"),
                email=normalized_email,
                name=normalized_name,
            )
        else:
            user_id = str(existing_user["id"])

        existing_access = load_user_company_access_for_user(
            connection=connection,
            company_id=auth_context.company_id,
            user_id=user_id,
        )
        if existing_access is not None:
            raise SettingsFlowError(status_code=409, detail="team member already exists")

        access_id = generate_short_id("access")
        # AI 编辑注释：手动添加只授予当前公司的成员关系；
        # 不写 Teams binding、不生成 conversation reference，也不根据邮箱推断
        # Teams 身份，避免把管理员人工录入误提升为 Teams 已验证绑定。
        insert_manual_user_company_access(
            connection=connection,
            access_id=access_id,
            company_id=auth_context.company_id,
            user_id=user_id,
            role=normalized_role,
            invited_by=auth_context.user_id or auth_context.actor_id,
            granted_at=now,
        )
        insert_audit_log(
            connection=connection,
            company_id=auth_context.company_id,
            actor_id=auth_context.actor_id,
            actor_role=auth_context.role.value,
            action="settings.team_member.created",
            object_type="user_company_access",
            object_id=access_id,
            request_source=auth_context.request_source,
            reason=json.dumps(
                {
                    "email": normalized_email,
                    "name": normalized_name,
                    "role": normalized_role,
                    "user_id": user_id,
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
        )
    return get_team_settings_snapshot(auth_context)


def _build_company_profile(*, company_row: RowMapping) -> dict[str, object]:
    # `/company/profile` 只暴露 companies 表上的基础资料。
    # 用户名、邮箱、角色等会话态字段统一从 `/auth/context` 获取，避免这个接口
    # 再去拼 page-only 的 personal_account / locale_options 之类冗余结构。
    return {
        "activation_invite_code": company_row["activation_invite_code"],
        "company_id": company_row["company_id"],
        "company_name": company_row["company_name"],
        "main_business_code": company_row["main_business_code"],
        "company_scale_code": company_row["company_scale_code"],
        "default_locale": company_row["default_locale"],
        "consent_agreed_at": _to_iso_or_none(company_row["consent_agreed_at"]),
        "updated_at": _to_iso_or_none(company_row["updated_at"]),
    }


def _build_team_snapshot(
    *,
    integration_row: RowMapping | None,
    member_rows: list[RowMapping],
) -> dict[str, object]:
    members = [_build_member(row) for row in member_rows]
    bound_count = sum(1 for member in members if member["binding_status"] == "Bound")
    pending_count = len(members) - bound_count
    integration_ready, integration_block_reason = describe_secret_storage_status()
    connection_status = (
        str(integration_row["connection_status"])
        if integration_row is not None
        else "not_configured"
    )
    return {
        "connection_status": connection_status,
        "description": "Manage Teams-synced and manually added members.",
        "integration_block_reason": integration_block_reason,
        "integration_ready": integration_ready,
        "last_synced_at": (
            _to_iso_or_none(integration_row["last_synced_at"])
            if integration_row is not None
            else None
        ),
        "members": members,
        "source_label": "Microsoft Teams + manual",
        "summary": {
            "bound": bound_count,
            "pending": pending_count,
            "total": len(members),
        },
        "sync_label": "Sync members",
        "title": "Team members",
    }


def _build_member(row: RowMapping) -> dict[str, object]:
    email = str(row["email"]) if row["email"] is not None else ""
    name = (
        str(row["name"])
        if row["name"] is not None
        else email
    )
    return {
        "action_label": "Manage",
        "binding_status": _to_ui_binding_status(row["binding_status"]),
        "email": email,
        "id": str(row["member_id"]),
        "name": name,
        # 中文注释：permission package 已被移除，设置页只暴露 canonical role，
        # 前端展示文案统一从角色翻译表派生，避免再次生成一层会漂移的权限抽象。
        "role": str(row["role"]),
    }


def _finish_failed_sync(*, company_id: str, run_id: str, error_message: str) -> None:
    finished_at = datetime.now(UTC)
    with get_engine().begin() as connection:
        finish_team_sync_run(
            connection=connection,
            run_id=run_id,
            values={
                "status": "failed",
                "finished_at": finished_at,
                "imported_count": 0,
                "updated_count": 0,
                "failed_count": 1,
                "error_message": error_message,
            },
        )
        try:
            update_teams_integration_sync_state(
                connection=connection,
                company_id=company_id,
                connection_status="error",
                last_synced_at=None,
                last_sync_error=error_message,
                updated_at=finished_at,
            )
        except MissingSettingsTableError:
            # 如果旧环境缺少 Teams integration 表，provider 失败时至少也要
            # 让 `team_sync_runs` 落到终态，避免再次引入 stale-running 记录。
            return


def _to_ui_binding_status(raw_value: object) -> str:
    return "Bound" if raw_value == "active" else "Pending"


def _to_db_binding_status(raw_value: str | None) -> str | None:
    if raw_value is None:
        return None
    return "active" if raw_value == "Bound" else "pending"


def _to_iso_or_none(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        return raw_value.isoformat()
    return str(raw_value)
