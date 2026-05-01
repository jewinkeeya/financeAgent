"""认证与权限链路测试。

这个文件验证会话恢复、请求防伪、分享态限制和 Teams 身份解析。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.app import app
from keeya_api.auth.policy import (
    PolicyDeny,
    PolicyTarget,
    PolicyTargetType,
    evaluate_secondary_policy,
)
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_contracts.auth import AuthContext, SessionIdentifierContract, ShareScopeContract
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from migrations.schema import (
    audit_logs,
    auth_login_challenges,
    companies,
    company_accounting_profiles,
    company_activation_invitations,
    metadata,
    sessions,
    source_files,
    teams_user_bindings,
    user_company_access,
    users,
)


def _seed_auth_runtime_db(tmp_path: Path) -> str:
    """初始化认证测试需要的最小运行时数据库。"""
    database_url = f"sqlite:///{tmp_path / 'wave_a_auth.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_owner_1", "email": "owner@example.com"},
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_owner_1",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "web:desktop:owner-session",
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "share:report:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                },
                {
                    "id": "teams:chat:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "teams-user-finance",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
            ],
        )
        connection.execute(
            teams_user_bindings.insert().values(
                id="binding_company_demo_finance",
                company_id="company_demo",
                user_id="user_finance_1",
                teams_user_id="teams-user-finance",
                teams_tenant_id="tenant-finance",
                teams_object_id="object-finance",
                teams_conversation_id="conversation-finance",
                teams_user_name="Finance User",
                conversation_reference={
                    "service_url": "https://service.example.com",
                    "conversation_id": "conversation-finance",
                    "bot_id": "bot-1",
                },
                binding_status="active",
                matched_by="tid_oid",
            )
        )
        connection.execute(
            source_files.insert().values(
                id="file_auth_1",
                company_id="company_demo",
                storage_key="uploads/file_auth_1.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-file-auth-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
        )

    engine.dispose()
    return database_url


def _issue_invitation(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, object]:
    deliveries = _capture_invitation_delivery(monkeypatch)
    response = client.post(
        "/auth/invitations/issue",
        json={
            "target_email": "new-owner@example.com",
            "delivery_mode": "magic_link",
        },
    )
    assert response.status_code == 200
    payload = cast(dict[str, object], response.json())
    assert deliveries, "invitation email should be delivered in tests"
    delivered = deliveries[-1]
    parsed_url = urlparse(str(delivered["magic_link_url"]))
    payload["delivered_invite_code"] = delivered["invite_code"]
    payload["delivered_magic_link_url"] = str(delivered["magic_link_url"])
    payload["delivered_magic_link_token"] = parse_qs(parsed_url.query)["token"][0]
    return payload


def _capture_invitation_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> list[dict[str, object]]:
    """替换真实邮件适配器，记录本次测试发送的 Magic Link 内容。"""

    deliveries: list[dict[str, object]] = []

    def fake_send_invitation_email(**payload: object) -> None:
        deliveries.append(dict(payload))

    monkeypatch.setattr(
        "keeya_api.auth.real_flow.send_invitation_email",
        fake_send_invitation_email,
    )
    return deliveries


def _capture_login_challenge_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> list[dict[str, object]]:
    """捕获登录挑战邮件，保证测试从投递边界而不是 API 响应拿 secret。"""

    deliveries: list[dict[str, object]] = []

    def fake_send_login_challenge_email(**payload: object) -> None:
        deliveries.append(dict(payload))

    monkeypatch.setattr(
        "keeya_api.auth.real_flow.send_login_challenge_email",
        fake_send_login_challenge_email,
    )
    return deliveries


def _parse_utc_timestamp(value: str) -> datetime:
    """把 API 返回的 UTC 时间字符串解析成带时区的 `datetime`。"""

    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _assert_session_expiry_is_seven_days(
    *,
    expires_at: str,
    request_started_at: datetime,
    request_finished_at: datetime,
) -> None:
    """断言真实 auth session 的过期时间由服务端按“签发时刻 + 7 天”计算。

    中文注释：这里不用冻结时间，而是用请求前后的真实窗口做夹逼断言，
    这样既能覆盖 activation/login verify 两条签发链路共享的 TTL 逻辑，
    也能避免测试把“前端本地拼 expires_at”误判成正确实现。
    """

    parsed_expires_at = _parse_utc_timestamp(expires_at)
    earliest_expected_expiry = request_started_at + timedelta(days=7)
    latest_expected_expiry = request_finished_at + timedelta(days=7)
    assert earliest_expected_expiry <= parsed_expires_at <= latest_expected_expiry


def _build_auth_context(
    *,
    actor_id: str,
    role: AppRole,
    allowed_actions: list[str],
) -> AuthContext:
    return AuthContext(
        user_id=actor_id,
        actor_id=actor_id,
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=role,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=allowed_actions,
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=SessionIdentifierContract(
            raw=f"web:desktop:{actor_id}",
            namespace="web",
            channel=Channel.DESKTOP,
            subject="desktop",
            opaque_id=actor_id,
        ),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


@pytest.fixture(autouse=True)
def auth_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """为每个测试准备隔离数据库并重置 engine 缓存。"""

    # 本模块需要显式控制“是否允许预览登录验证码”这个调试开关。
    # 先把宿主环境里的残留值清掉，避免本机 shell/export 污染到默认测试分支；
    # 需要开启预览的测试再各自用 monkeypatch.setenv 覆盖即可。
    monkeypatch.delenv("KEEYA_AUTH_DEBUG_LOGIN_CODE_PREVIEW", raising=False)
    database_url = _seed_auth_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_auth_context_endpoint_requires_session_when_runtime_has_no_explicit_auth_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """即使没有显式 AUTH_ENABLED，也必须要求真实 session。"""
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    client = TestClient(app)

    response = client.get("/auth/context", headers={"X-Keeya-Request-Source": "chat"})

    assert response.status_code == 401
    assert response.json()["detail"] == "missing session id header"


def test_auth_context_endpoint_requires_session_when_auth_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AUTH 开启时，缺少会话头应返回 401。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.get("/auth/context")

    assert response.status_code == 401
    assert response.json()["detail"] == "missing session id header"


def test_auth_context_endpoint_restores_structured_session_when_auth_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AUTH 开启时，应从结构化 session 恢复上下文。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.get(
        "/auth/context",
        headers={
            "X-Keeya-Session-Id": "web:desktop:finance-session",
            "X-Keeya-Request-Source": "page_action",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["company"] == {
        "id": "company_demo",
        "name": "Demo Company",
    }
    assert payload["user"] == {
        "id": "user_finance_1",
        "name": "finance@example.com",
        "email": "finance@example.com",
    }
    assert payload["actor"] == {
        "id": "user_finance_1",
        "type": "user",
        "role": "finance",
        "is_current_node_actor": None,
    }
    assert payload["session"] == {
        "id": {
            "raw": "web:desktop:finance-session",
            "namespace": "web",
            "channel": "desktop",
            "subject": "desktop",
            "opaque_id": "finance-session",
        },
        "channel": "desktop",
        "request_source": "page_action",
        "share_scope": None,
    }
    assert payload["permissions"]["llm_view_scope"] == "authorized_detail"
    assert payload["permissions"]["masking_policy"] == "partial_mask"


@pytest.mark.parametrize(
    ("request_source_header", "expected_request_source"),
    [
        ("web", "page_action"),
        ("desktop", "page_action"),
        ("teams", "bot_card"),
    ],
)
def test_auth_context_endpoint_accepts_legacy_request_source_aliases(
    monkeypatch: pytest.MonkeyPatch,
    request_source_header: str,
    expected_request_source: str,
) -> None:
    """旧 Postman/header 别名仍应被归一成正式 RequestSource。"""

    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.get(
        "/auth/context",
        headers={
            "X-Keeya-Session-Id": "web:desktop:finance-session",
            "X-Keeya-Request-Source": request_source_header,
        },
    )

    assert response.status_code == 200
    assert response.json()["session"]["request_source"] == expected_request_source


def test_secondary_policy_marks_owner_as_current_approval_node_actor() -> None:
    """
    测试说明：
    测试场景标识：
    test_secondary_policy_marks_owner_as_current_approval_node_actor
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    auth_context = _build_auth_context(
        actor_id="user_owner_1",
        role=AppRole.OWNER,
        allowed_actions=["approval.approve"],
    )

    guarded_context = evaluate_secondary_policy(
        auth_context=auth_context,
        target=PolicyTarget(
            object_type=PolicyTargetType.APPROVAL_TICKET,
            object_id="approval_ticket_1",
            company_id="company_demo",
            applicant_id="user_employee_1",
            approval_required_role=AppRole.OWNER,
            approval_required_actor_id=None,
            approval_ticket_id="approval_ticket_1",
        ),
        intent="approval.read",
        required_actions=("approval.approve",),
    )

    assert guarded_context.data_scope is DataScope.APPROVAL_CONTEXT_ONLY
    assert guarded_context.llm_view_scope is LlmViewScope.APPROVAL_CONTEXT
    assert guarded_context.is_current_node_actor is True


def test_secondary_policy_marks_exact_ocr_required_actor_as_current_node_actor() -> None:
    """
    测试说明：
    测试场景标识：
    test_secondary_policy_marks_exact_ocr_required_actor_as_current_node_actor
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    auth_context = _build_auth_context(
        actor_id="user_finance_1",
        role=AppRole.FINANCE,
        allowed_actions=["task.view_self"],
    )

    guarded_context = evaluate_secondary_policy(
        auth_context=auth_context,
        target=PolicyTarget(
            object_type=PolicyTargetType.OCR_JOB,
            object_id="ocr_job_1",
            company_id="company_demo",
            required_actor_role=AppRole.FINANCE,
            required_actor_id="user_finance_1",
            initiator_actor_id="user_employee_1",
        ),
        intent="ocr.task.read",
        required_actions=("task.view_self",),
    )

    assert guarded_context.is_current_node_actor is True
    assert guarded_context.data_scope is DataScope.APPROVAL_CONTEXT_ONLY
    assert guarded_context.llm_view_scope is LlmViewScope.APPROVAL_CONTEXT


def test_secondary_policy_denies_share_scope_before_required_action_check() -> None:
    """secondary guard 必须先返回 share deny，避免把分享态误报成缺 action。"""
    auth_context = _build_auth_context(
        actor_id="reviewer@example.com",
        role=AppRole.FINANCE,
        allowed_actions=["task.view_self"],
    ).model_copy(
        update={
            "share_scope": ShareScopeContract(
                share_link_id="share_link_1",
                scope_code="report_detail",
                permissions=["task.view_self"],
                reviewer_email="reviewer@example.com",
            )
        }
    )

    with pytest.raises(PolicyDeny) as exc_info:
        evaluate_secondary_policy(
            auth_context=auth_context,
            target=PolicyTarget(
                object_type=PolicyTargetType.TRANSACTION,
                object_id="txn_1",
                company_id="company_demo",
                transaction_id="txn_1",
            ),
            intent="transaction.classify.write",
            required_actions=("classification.reclassify",),
        )

    assert exc_info.value.detail == "share scoped session cannot access this route"
    assert exc_info.value.reason_code == "share_scope_not_supported"
    assert exc_info.value.event_type == "auth.share_scope_denied"


def test_secondary_policy_denies_unresolved_target_before_required_action_check() -> None:
    """secondary guard 必须先返回 unresolved deny，避免把缺失对象误报成缺 action。"""
    auth_context = _build_auth_context(
        actor_id="user_finance_1",
        role=AppRole.FINANCE,
        allowed_actions=["task.view_self"],
    )

    with pytest.raises(PolicyDeny) as exc_info:
        evaluate_secondary_policy(
            auth_context=auth_context,
            target=PolicyTarget(
                object_type=PolicyTargetType.TRANSACTION,
                object_id="missing-transaction",
                company_id="company_demo",
                transaction_id="missing-transaction",
                resolved=False,
            ),
            intent="posting.run.write",
            required_actions=("posting.run",),
        )

    assert exc_info.value.detail == "authorization target could not be resolved"
    assert exc_info.value.reason_code == "object_target_unresolved"
    assert exc_info.value.event_type == "auth.object_target_unresolved"


def test_auth_context_endpoint_resolves_team_bot_actor_id_to_internal_user_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 会话应把外部 actor_id 关联到内部 user_id。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.get(
        "/auth/context",
        headers={
            "X-Keeya-Session-Id": "teams:chat:finance-session",
            "X-Keeya-Request-Source": "bot_card",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["company"] == {
        "id": "company_demo",
        "name": "Demo Company",
    }
    assert payload["user"] == {
        "id": "user_finance_1",
        "name": "finance@example.com",
        "email": "finance@example.com",
    }
    assert payload["actor"] == {
        "id": "teams-user-finance",
        "type": "user",
        "role": "finance",
        "is_current_node_actor": None,
    }
    assert payload["session"]["channel"] == "team_bot"
    assert payload["session"]["request_source"] == "bot_card"


def test_teams_tab_session_bootstrap_issues_session_for_existing_tid_oid_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams Personal Tab 命中稳定 `tid/oid` 绑定时应直接签发 session。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    monkeypatch.setattr(
        "keeya_api.auth.service.verify_teams_tab_sso_token",
        lambda _token: {
            "email": "finance@example.com",
            "teams_object_id": "object-finance",
            "teams_tenant_id": "tenant-finance",
        },
        raising=False,
    )

    response = client.post(
        "/auth/teams/tab-session/bootstrap",
        json={"sso_token": "teams-sso-token"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "authenticated"
    assert payload["company_id"] == "company_demo"
    assert payload["user_id"] == "user_finance_1"
    assert payload["email"] == "finance@example.com"
    assert payload["matched_by"] == "tid_oid"

    with get_engine().begin() as connection:
        session_row = connection.execute(
            select(sessions).where(sessions.c.id == payload["session_id"])
        ).mappings().one()

    assert session_row["company_id"] == "company_demo"
    assert session_row["actor_id"] == "user_finance_1"
    assert session_row["channel"] == "team_bot"


def test_teams_tab_session_bootstrap_backfills_binding_via_email_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams Personal Tab 没有稳定绑定时，应按邮箱匹配成员并自动补绑。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    monkeypatch.setattr(
        "keeya_api.auth.service.verify_teams_tab_sso_token",
        lambda _token: {
            "email": "employee@example.com",
            "teams_object_id": "object-employee-tab",
            "teams_tenant_id": "tenant-employee-tab",
        },
        raising=False,
    )

    response = client.post(
        "/auth/teams/tab-session/bootstrap",
        json={"sso_token": "teams-sso-token"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "authenticated"
    assert payload["company_id"] == "company_demo"
    assert payload["user_id"] == "user_employee_1"
    assert payload["email"] == "employee@example.com"
    assert payload["matched_by"] == "email"

    with get_engine().begin() as connection:
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == "company_demo",
                teams_user_bindings.c.user_id == "user_employee_1",
                teams_user_bindings.c.teams_tenant_id == "tenant-employee-tab",
                teams_user_bindings.c.teams_object_id == "object-employee-tab",
            )
        ).mappings().one()

    assert binding_row["teams_email"] == "employee@example.com"
    assert binding_row["binding_status"] == "active"
    assert binding_row["matched_by"] == "email"


def test_teams_tab_session_bootstrap_rejects_external_user_without_binding_or_email_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams Personal Tab 不能为未同步成员或外部用户创建 session。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    monkeypatch.setattr(
        "keeya_api.auth.service.verify_teams_tab_sso_token",
        lambda _token: {
            "email": "external@example.com",
            "teams_object_id": "object-external-tab",
            "teams_tenant_id": "tenant-external-tab",
        },
        raising=False,
    )

    response = client.post(
        "/auth/teams/tab-session/bootstrap",
        json={"sso_token": "teams-sso-token"},
    )

    assert response.status_code == 403
    assert (
        response.json()["detail"]
        == "teams personal tab access is limited to synced company members"
    )

    with get_engine().begin() as connection:
        session_rows = connection.execute(select(sessions)).mappings().all()
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.teams_object_id == "object-external-tab",
            )
        ).mappings().one_or_none()

    assert len(session_rows) == 4
    assert binding_row is None


def test_ocr_route_rejects_share_limited_session_even_when_payload_requests_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """share 范围会话不能访问 OCR 路由。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.post(
        "/ocr/parse-invoice",
        headers={"X-Keeya-Session-Id": "share:report:reviewer-session"},
        json={
            "source_file_id": "file_auth_1",
            "source_channel": "desktop",
            "actor_id": "spoofed_actor",
            "role": "finance",
            "channel": "desktop",
            "locale": "fr-FR",
            "company_id": "spoofed_company",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "share scoped session cannot access this route"


def test_ocr_route_rejects_request_context_spoofing_even_when_session_is_valid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """即使 session 有效，也必须拒绝请求体伪造 actor_id。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.post(
        "/ocr/parse-invoice",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
        json={
            "source_file_id": "file_auth_1",
            "source_channel": "desktop",
            "actor_id": "spoofed_actor",
            "role": "finance",
            "channel": "desktop",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "request actor_id does not match auth context"


def test_ocr_task_route_rejects_company_query_spoofing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """查询参数 company_id 与 auth context 不一致时应拒绝。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.get(
        "/ocr/tasks/fake-job-id",
        params={"company_id": "spoofed_company"},
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "request company_id does not match auth context"


def test_teams_identity_resolution_endpoint_requires_trusted_auth_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 身份解析接口必须有可信 auth context。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.post(
        "/auth/teams/resolve",
        json={
            "company_id": "company_demo",
            "teams_user_id": "teams-user-1",
            "email": "employee@example.com",
        },
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "missing session id header"


def test_teams_identity_resolution_endpoint_backfills_temporary_email_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """邮箱兜底匹配时，应写入 temporary_email_match 绑定。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.post(
        "/auth/teams/resolve",
        headers={"X-Keeya-Session-Id": "web:desktop:owner-session"},
        json={
            "company_id": "company_demo",
            "teams_user_id": "teams-user-1",
            "email": "employee@example.com",
            "teams_conversation_id": "conversation-1",
            "teams_user_name": "Employee One",
            "conversation_reference": {
                "service_url": "https://service.example.com",
                "conversation_id": "conversation-1",
                "bot_id": "bot-1",
            },
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert payload["user_id"] == "user_employee_1"
    assert payload["binding_status"] == "temporary_email_match"
    assert payload["matched_by"] == "email"

    with get_engine().begin() as connection:
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == "company_demo",
                teams_user_bindings.c.teams_user_id == "teams-user-1",
            )
        ).mappings().one()

    assert binding_row["user_id"] == "user_employee_1"
    assert binding_row["binding_status"] == "temporary_email_match"
    assert binding_row["matched_by"] == "email"


def test_teams_identity_resolution_endpoint_uses_schema_safe_binding_id_for_long_provider_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """邮箱补绑也必须生成满足 `teams_user_bindings.id` 长度约束的稳定主键。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)
    long_teams_user_id = "teams-user-" + ("x" * 80)

    response = client.post(
        "/auth/teams/resolve",
        headers={"X-Keeya-Session-Id": "web:desktop:owner-session"},
        json={
            "company_id": "company_demo",
            "teams_user_id": long_teams_user_id,
            "email": "employee@example.com",
            "teams_conversation_id": "conversation-1",
            "teams_user_name": "Employee One",
        },
    )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == "company_demo",
                teams_user_bindings.c.teams_user_id == long_teams_user_id,
            )
        ).mappings().one()

    assert len(cast(str, binding_row["id"])) <= 64


def test_teams_identity_resolution_endpoint_persists_binding_source_id_when_tid_oid_is_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """带 `tid/oid` 的 Teams 补绑必须回填稳定的外部身份键。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.post(
        "/auth/teams/resolve",
        headers={"X-Keeya-Session-Id": "web:desktop:owner-session"},
        json={
            "company_id": "company_demo",
            "teams_user_id": "teams-user-2",
            "teams_tenant_id": "tenant-2",
            "teams_object_id": "object-2",
            "email": "employee@example.com",
            "teams_user_name": "Employee Two",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["binding_status"] == "active"
    assert payload["matched_by"] == "email"

    with get_engine().begin() as connection:
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == "company_demo",
                teams_user_bindings.c.teams_user_id == "teams-user-2",
            )
        ).mappings().one()

    assert binding_row["binding_id"] == "tenant-2:object-2"
    assert binding_row["teams_email"] == "employee@example.com"


def test_teams_identity_resolution_endpoint_rejects_cross_company_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """跨公司请求必须被拒绝。"""
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.post(
        "/auth/teams/resolve",
        headers={"X-Keeya-Session-Id": "web:desktop:owner-session"},
        json={
            "company_id": "company_other",
            "teams_user_id": "teams-user-2",
            "email": "employee@example.com",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "request company_id does not match auth context"


def test_invitation_issue_records_only_invitation_and_resolves_with_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_issue_records_only_invitation_and_resolves_with_code
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://app.keeya.test")
    client = TestClient(app)

    issue_payload = _issue_invitation(client, monkeypatch)

    assert issue_payload["status"] == "issued"
    assert issue_payload["delivery_mode"] == "magic_link"
    assert issue_payload["delivery_status"] == "sent"
    # issue 响应是运营人工兜底的唯一同步出口：它必须直接携带真实可用的
    # 邀请码和 Magic Link URL，但不能泄露内部 invitation id、company id 或 raw token。
    assert issue_payload["invite_code"] == issue_payload["delivered_invite_code"]
    assert issue_payload["magic_link_url"] == issue_payload["delivered_magic_link_url"]
    assert "company_id" not in issue_payload
    assert "invitation_id" not in issue_payload
    assert "magic_link_token" not in issue_payload
    assert str(issue_payload["delivered_magic_link_url"]).startswith(
        "https://app.keeya.test/activate?token="
    )

    resolve_response = client.post(
        "/auth/invitations/resolve",
        json={"invite_code": issue_payload["invite_code"]},
    )

    assert resolve_response.status_code == 200
    resolve_payload = resolve_response.json()
    assert resolve_payload["status"] == "ready"
    assert resolve_payload["company_id"] is None
    assert resolve_payload["target_email"] == "new-owner@example.com"
    assert resolve_payload["company_name"] is None

    with get_engine().begin() as connection:
        company_count = len(connection.execute(select(companies)).mappings().all())
        invitation_row = connection.execute(
            select(company_activation_invitations).where(
                company_activation_invitations.c.target_email == "new-owner@example.com"
            )
        ).mappings().one()

    # issue 阶段只落 invitation，不提前创建正式 company。
    assert company_count == 1
    # `invite_code_digest` 是历史列名；本次需求要求新 invitation
    # 直接把人工输入的邀请码明文落库，因此这里要锁定“列名不变、值改明文”
    # 的行为，避免后续实现又悄悄回到 digest/HMAC 持久化。
    assert invitation_row["invite_code_digest"] == issue_payload["invite_code"]
    assert invitation_row["target_email"] == "new-owner@example.com"
    assert invitation_row["status"] == "pending"
    assert invitation_row["sent_at"] is not None


def test_invitation_issue_prefers_current_request_origin_over_configured_public_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_issue_prefers_current_request_origin_over_configured_public_url
    确认邀请 Magic Link 跟随当前访问 Web Origin，而不是复用旧 devtunnel 配置。
    若失败通常说明邮件/接口返回的激活地址又退回到环境变量单一真相源。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://old-devtunnel.example.test")
    deliveries = _capture_invitation_delivery(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/auth/invitations/issue",
        headers={"Origin": "http://localhost:3000"},
        json={
            "target_email": "current-origin-owner@example.com",
            "delivery_mode": "magic_link",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    # AI 编辑注释：本测试守住 Demo 邀请页的用户可见不变量：
    # 用户在哪个 Web Origin 打开 `/demo/invite`，返回给前端和发送到邮件里的
    # 激活链接就必须回到同一个 Origin；`KEEYA_PUBLIC_WEB_BASE_URL` 只作为
    # 无浏览器请求来源时的部署兜底，不能覆盖当前访问地址。
    assert str(payload["magic_link_url"]).startswith("http://localhost:3000/activate?token=")
    assert payload["magic_link_url"] == deliveries[0]["magic_link_url"]
    assert "old-devtunnel.example.test" not in str(payload["magic_link_url"])


def test_invitation_issue_returns_manual_delivery_materials_without_internal_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_issue_returns_manual_delivery_materials_without_internal_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://app.keeya.test")
    _capture_invitation_delivery(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/auth/invitations/issue",
        json={
            "target_email": "admin-copy-link@example.com",
            "delivery_mode": "magic_link",
        },
    )

    assert response.status_code == 200
    payload = response.json()

    # 成功签发后，平台侧需要拿到真实 code/link 以便邮件链路异常时人工转发；
    # raw token 仍只嵌在 URL 中，不作为独立响应字段暴露。
    assert payload["delivery_status"] == "sent"
    assert payload["invite_code"]
    assert payload["magic_link_url"].startswith("http")
    assert "magic_link_token" not in payload
    assert "company_id" not in payload
    assert "invitation_id" not in payload


def test_invitation_issue_ignores_preview_secret_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_issue_ignores_preview_secret_switch
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_AUTH_PREVIEW_SECRETS_ENABLED", "true")
    deliveries = _capture_invitation_delivery(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/auth/invitations/issue",
        json={
            "target_email": "preview-owner@example.com",
            "delivery_mode": "magic_link",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    # preview 开关不能重新引入 raw token；正式 issue 响应只允许人工可转发的 code/link。
    assert payload["invite_code"] == deliveries[0]["invite_code"]
    assert payload["magic_link_url"] == deliveries[0]["magic_link_url"]
    assert "magic_link_token" not in payload
    assert deliveries[0]["target_email"] == "preview-owner@example.com"
    assert "/activate?token=" in str(deliveries[0]["magic_link_url"])


def test_invitation_issue_records_delivery_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_issue_records_delivery_failure
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://app.keeya.test")

    def fail_delivery(**_: object) -> None:
        raise RuntimeError("smtp unavailable")

    monkeypatch.setattr("keeya_api.auth.real_flow.send_invitation_email", fail_delivery)
    client = TestClient(app)

    response = client.post(
        "/auth/invitations/issue",
        json={
            "target_email": "delivery-failure@example.com",
            "delivery_mode": "magic_link",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    # 自动邮件失败不应吞掉本次签发出来的手动发送材料；平台侧可以根据
    # delivery_status 进入人工转发，同时后端仍把具体 adapter 错误写入 DB。
    assert payload["status"] == "issued"
    assert payload["delivery_status"] == "failed"
    assert payload["invite_code"]
    assert payload["magic_link_url"].startswith("http")
    assert "company_id" not in payload
    assert "invitation_id" not in payload
    assert "magic_link_token" not in payload

    with get_engine().begin() as connection:
        invitation_row = connection.execute(
            select(company_activation_invitations).where(
                company_activation_invitations.c.target_email == "delivery-failure@example.com"
            )
        ).mappings().one()

    assert invitation_row["sent_at"] is None
    assert invitation_row["last_delivery_error"] == "smtp unavailable"


def test_activation_complete_creates_owner_session_and_audit_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_activation_complete_creates_owner_session_and_audit_record
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)
    issue_payload = _issue_invitation(client, monkeypatch)

    activation_request_started_at = datetime.now(UTC)
    activation_response = client.post(
        "/auth/activations/complete",
        json={
            "invite_code": issue_payload["invite_code"],
            "company_name": "Activated Co",
            "company_scale_code": "10_50",
            "main_business_code": "651",
            "default_locale": "fr-FR",
            "consent_agreed": True,
        },
    )
    activation_request_finished_at = datetime.now(UTC)

    assert activation_response.status_code == 200
    activation_payload = activation_response.json()
    assert activation_payload["status"] == "activated"
    assert activation_payload["email"] == "new-owner@example.com"
    assert activation_payload["company_id"]
    assert activation_payload["session_id"].startswith("web:desktop:")
    # 中文注释：企业首次激活和普通重新登录都走真实 session 签发，
    # 这里显式守住产品要求的 7 天有效期，避免共享 TTL 常量回退到旧的 12 小时。
    _assert_session_expiry_is_seven_days(
        expires_at=activation_payload["expires_at"],
        request_started_at=activation_request_started_at,
        request_finished_at=activation_request_finished_at,
    )

    auth_context_response = client.get(
        "/auth/context",
        headers={"X-Keeya-Session-Id": activation_payload["session_id"]},
    )
    assert auth_context_response.status_code == 200
    auth_context_payload = auth_context_response.json()
    assert auth_context_payload["company"]["id"] == activation_payload["company_id"]
    # 中文注释：对外会话上下文从这一轮开始只输出统一后的 canonical role，
    # 不再把历史 `sme_*` 内部别名暴露给前端和集成方。
    assert auth_context_payload["actor"]["role"] == "owner"
    assert auth_context_payload["user"]["email"] == "new-owner@example.com"

    with get_engine().begin() as connection:
        invitation_row = connection.execute(
            select(company_activation_invitations).where(
                company_activation_invitations.c.target_email == "new-owner@example.com"
            )
        ).mappings().one_or_none()
        access_row = connection.execute(
            select(user_company_access).where(
                user_company_access.c.company_id == activation_payload["company_id"],
                user_company_access.c.user_id == activation_payload["user_id"],
            )
        ).mappings().one()
        company_row = connection.execute(
            select(companies).where(companies.c.id == activation_payload["company_id"])
        ).mappings().one()
        accounting_profile_row = connection.execute(
            select(company_accounting_profiles).where(
                company_accounting_profiles.c.company_id == activation_payload["company_id"]
            )
        ).mappings().one()
        audit_row = connection.execute(
            select(audit_logs).where(
                audit_logs.c.company_id == activation_payload["company_id"],
                audit_logs.c.action == "auth.activation.complete",
            )
        ).mappings().one()

    assert invitation_row is not None
    assert invitation_row["status"] == "activated"
    assert invitation_row["company_id"] == activation_payload["company_id"]
    assert access_row["role"] == "owner"
    assert company_row["company_scale_code"] == "10_50"
    assert company_row["main_business_code"] == "651"
    assert company_row["default_locale"] == "fr-FR"
    assert company_row["consent_agreed_at"] is not None
    # 企业激活是企业主数据初始化边界：后续分类、报表和期间计算读取
    # company_accounting_profiles，而不是把财务画像混回 companies。
    assert accounting_profile_row["industry_type"] == "651"
    assert accounting_profile_row["accounting_standard"] == "PCG_2026"
    assert accounting_profile_row["chart_version"] == "2026.01"
    assert accounting_profile_row["functional_currency"] == "EUR"
    assert accounting_profile_row["is_active"] is True
    assert audit_row["actor_id"] == activation_payload["user_id"]
    assert audit_row["object_type"] == "company_invitation"
    assert audit_row["object_id"]


def test_activation_complete_accepts_signed_magic_link_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_activation_complete_accepts_signed_magic_link_token
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)
    issue_payload = _issue_invitation(client, monkeypatch)

    resolve_response = client.post(
        "/auth/invitations/resolve",
        json={"magic_link_token": issue_payload["delivered_magic_link_token"]},
    )

    assert resolve_response.status_code == 200
    assert resolve_response.json()["company_id"] is None

    activation_response = client.post(
        "/auth/activations/complete",
        json={
            "magic_link_token": issue_payload["delivered_magic_link_token"],
            "company_name": "Magic Link Activated Co",
            "company_scale_code": "10_50",
            "main_business_code": "651",
            "default_locale": "fr-FR",
            "consent_agreed": True,
        },
    )

    assert activation_response.status_code == 200
    assert activation_response.json()["status"] == "activated"


def test_invitation_resolve_rejects_malformed_magic_link_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_resolve_rejects_malformed_magic_link_token
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.post(
        "/auth/invitations/resolve",
        json={"magic_link_token": "not-valid-雪"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "invitation was not found"


def test_activation_complete_rejects_removed_chinese_locale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_activation_complete_rejects_removed_chinese_locale
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)
    issue_payload = _issue_invitation(client, monkeypatch)

    response = client.post(
        "/auth/activations/complete",
        json={
            "invite_code": issue_payload["invite_code"],
            "company_name": "Activated Co",
            "company_scale_code": "10_50",
            "main_business_code": "651",
            "default_locale": "zh-CN",
            "consent_agreed": True,
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "default locale is not supported"


def test_activation_replay_rejects_consumed_invitation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_activation_replay_rejects_consumed_invitation
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)
    issue_payload = _issue_invitation(client, monkeypatch)

    first_activation = client.post(
        "/auth/activations/complete",
        json={
            "invite_code": issue_payload["invite_code"],
            "company_name": "Replay Co",
            "company_scale": "1-10 employees (Micro)",
            "company_type": "Software/Internet",
            "consent_agreed": True,
        },
    )
    assert first_activation.status_code == 200
    replay_activation = client.post(
        "/auth/activations/complete",
        json={
            "invite_code": issue_payload["invite_code"],
            "company_name": "Replay Co",
            "company_scale": "1-10 employees (Micro)",
            "company_type": "Software/Internet",
            "consent_agreed": True,
        },
    )
    assert replay_activation.status_code == 409
    assert replay_activation.json()["detail"] == "invitation is not active"


def test_activation_replay_stays_rejected_when_previous_session_was_revoked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_activation_replay_stays_rejected_when_previous_session_was_revoked
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)
    issue_payload = _issue_invitation(client, monkeypatch)

    first_activation = client.post(
        "/auth/activations/complete",
        json={
            "invite_code": issue_payload["invite_code"],
            "company_name": "Revoked Replay Co",
            "company_scale": "1-10 employees (Micro)",
            "company_type": "Software/Internet",
            "consent_agreed": True,
        },
    )
    assert first_activation.status_code == 200
    first_payload = first_activation.json()

    with get_engine().begin() as connection:
        connection.execute(
            sessions.update()
            .where(sessions.c.id == first_payload["session_id"])
            .values(revoked_at=datetime.now(UTC))
        )

    replay_activation = client.post(
        "/auth/activations/complete",
        json={
            "invite_code": issue_payload["invite_code"],
            "company_name": "Revoked Replay Co",
            "company_scale": "1-10 employees (Micro)",
            "company_type": "Software/Internet",
            "consent_agreed": True,
        },
    )
    assert replay_activation.status_code == 409
    assert replay_activation.json()["detail"] == "invitation is not active"


def test_activation_replay_stays_rejected_when_previous_session_expired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_activation_replay_stays_rejected_when_previous_session_expired
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)
    issue_payload = _issue_invitation(client, monkeypatch)

    first_activation = client.post(
        "/auth/activations/complete",
        json={
            "invite_code": issue_payload["invite_code"],
            "company_name": "Expired Replay Co",
            "company_scale": "1-10 employees (Micro)",
            "company_type": "Software/Internet",
            "consent_agreed": True,
        },
    )
    assert first_activation.status_code == 200
    first_payload = first_activation.json()

    with get_engine().begin() as connection:
        connection.execute(
            sessions.update()
            .where(sessions.c.id == first_payload["session_id"])
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )

    replay_activation = client.post(
        "/auth/activations/complete",
        json={
            "invite_code": issue_payload["invite_code"],
            "company_name": "Expired Replay Co",
            "company_scale": "1-10 employees (Micro)",
            "company_type": "Software/Internet",
            "consent_agreed": True,
        },
    )
    assert replay_activation.status_code == 409
    assert replay_activation.json()["detail"] == "invitation is not active"


def test_login_challenge_issue_masks_unknown_email_and_skips_db_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_challenge_issue_masks_unknown_email_and_skips_db_write
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "unknown@example.com",
            "challenge_type": "email_code",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "accepted"
    assert payload["email"] == "unknown@example.com"
    assert payload["preview_code"] is None
    assert payload["preview_magic_link_token"] is None

    with get_engine().begin() as connection:
        challenge_rows = connection.execute(select(auth_login_challenges)).mappings().all()

    assert challenge_rows == []


def test_login_email_code_challenge_cannot_be_replayed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_challenge_cannot_be_replayed
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    issue_response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )
    assert issue_response.status_code == 200
    issue_payload = issue_response.json()
    assert issue_payload["preview_code"] == deliveries[0]["code"]
    assert deliveries[0]["code"]

    verify_request_started_at = datetime.now(UTC)
    verify_response = client.post(
        "/auth/login-challenges/verify",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
            "code": deliveries[0]["code"],
        },
    )
    verify_request_finished_at = datetime.now(UTC)
    assert verify_response.status_code == 200
    verify_payload = verify_response.json()
    assert verify_payload["status"] == "authenticated"
    # 中文注释：邮箱验证码登录成功后签发的 desktop session 也必须复用同一条
    # 7 天 TTL 规则；这里和 activation 分别守住两条真实签发入口。
    _assert_session_expiry_is_seven_days(
        expires_at=verify_payload["expires_at"],
        request_started_at=verify_request_started_at,
        request_finished_at=verify_request_finished_at,
    )
    with get_engine().begin() as connection:
        challenge_rows = connection.execute(
            select(auth_login_challenges).where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
        ).mappings().all()
    # AI 编辑注释：验证码登录成功代表 secret 已经完成一次性消费；
    # 后端必须物理删除已用 challenge，避免验证码明文继续留在登录挑战表里。
    assert challenge_rows == []

    replay_response = client.post(
        "/auth/login-challenges/verify",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
            "code": deliveries[0]["code"],
        },
    )
    assert replay_response.status_code == 401
    assert replay_response.json()["detail"] == "invalid login challenge"


def test_login_email_code_issue_returns_preview_code_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_issue_returns_preview_code_by_default
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "accepted"
    # AI 编辑注释：本项目当前是封闭 Demo 登录链路，`preview_code` 需要默认
    # 回传本次签发的邮箱验证码，方便前端和接口调试不再依赖额外 debug 环境变量。
    assert payload["preview_code"] == deliveries[0]["code"]
    assert payload["preview_magic_link_token"] is None


def test_login_email_code_issue_logs_plaintext_code_only_in_local_debug_mode(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_issue_logs_plaintext_code_only_in_local_debug_mode
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_AUTH_MAIL_MODE", "preview")
    monkeypatch.setenv("KEEYA_AUTH_DEBUG_LOGIN_CODE_PREVIEW", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    caplog.set_level(logging.INFO, logger="keeya_api.auth.real_flow")

    response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert response.status_code == 200
    plaintext_logs = [
        record.getMessage()
        for record in caplog.records
        if "debug preview login code issued" in record.getMessage()
    ]
    assert len(plaintext_logs) == 1
    assert deliveries[0]["code"] in plaintext_logs[0]
    assert "finance@example.com" in plaintext_logs[0]


def test_login_email_code_issue_does_not_log_plaintext_code_when_debug_preview_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_issue_does_not_log_plaintext_code_when_debug_preview_is_disabled
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_AUTH_MAIL_MODE", "preview")
    monkeypatch.delenv("KEEYA_AUTH_DEBUG_LOGIN_CODE_PREVIEW", raising=False)
    _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    caplog.set_level(logging.INFO, logger="keeya_api.auth.real_flow")

    response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert response.status_code == 200
    assert not [
        record.getMessage()
        for record in caplog.records
        if "debug preview login code issued" in record.getMessage()
    ]


def test_login_email_code_issue_persists_plaintext_secret_in_local_debug_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_issue_persists_plaintext_secret_in_local_debug_mode
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_AUTH_MAIL_MODE", "preview")
    monkeypatch.setenv("KEEYA_AUTH_DEBUG_LOGIN_CODE_PREVIEW", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    issue_response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert issue_response.status_code == 200
    preview_code = issue_response.json()["preview_code"]
    with get_engine().begin() as connection:
        challenge_row = connection.execute(
            select(auth_login_challenges).where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
        ).mappings().one()

    assert preview_code == deliveries[0]["code"]
    assert challenge_row["secret_hash"] == deliveries[0]["code"]

    verify_response = client.post(
        "/auth/login-challenges/verify",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
            "code": deliveries[0]["code"],
        },
    )
    assert verify_response.status_code == 200
    assert verify_response.json()["status"] == "authenticated"


def test_login_email_code_issue_persists_plaintext_secret_even_when_debug_preview_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_issue_persists_plaintext_secret_even_when_debug_preview_is_disabled
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_AUTH_MAIL_MODE", "preview")
    monkeypatch.delenv("KEEYA_AUTH_DEBUG_LOGIN_CODE_PREVIEW", raising=False)
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        challenge_row = connection.execute(
            select(auth_login_challenges).where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
        ).mappings().one()

    assert response.json()["preview_code"] == deliveries[0]["code"]
    # preview 开关现在只允许影响“是否写明文验证码日志”，不能再影响
    # 接口回显或数据库持久化语义；无论是否开启 debug preview，新 challenge
    # 都必须按用户可提交的明文值落表，保证不同环境下的校验路径一致。
    assert challenge_row["secret_hash"] == deliveries[0]["code"]

    verify_response = client.post(
        "/auth/login-challenges/verify",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
            "code": deliveries[0]["code"],
        },
    )

    assert verify_response.status_code == 200
    assert verify_response.json()["status"] == "authenticated"


def test_login_email_code_issue_keeps_unknown_email_masked_even_in_local_debug_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_issue_keeps_unknown_email_masked_even_in_local_debug_mode
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_AUTH_MAIL_MODE", "preview")
    monkeypatch.setenv("KEEYA_AUTH_DEBUG_LOGIN_CODE_PREVIEW", "true")
    client = TestClient(app)

    response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "unknown@example.com",
            "challenge_type": "email_code",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "accepted"
    assert payload["preview_code"] is None
    assert payload["preview_magic_link_token"] is None


def test_login_email_code_issue_hides_server_timing_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_issue_hides_server_timing_metadata
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    # 验证码有效期和后端冷却窗口属于服务端风控细节，不能作为前端倒计时的
    # 数据来源暴露出去；前端只需要知道请求已被接受，再启动自己的 UI countdown。
    assert payload["status"] == "accepted"
    assert payload["preview_code"] == deliveries[0]["code"]
    assert len(deliveries) == 1
    assert "expires_at" not in payload
    assert "delivery_count" not in payload
    assert "cooldown_seconds" not in payload
    assert "resend_available_at" not in payload


def test_login_email_code_issue_holds_existing_challenge_during_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_issue_holds_existing_challenge_during_cooldown
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    first_issue = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )
    assert first_issue.status_code == 200
    second_issue = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert second_issue.status_code == 200
    second_payload = second_issue.json()
    # 冷却期内点击 Send Code 不刷新验证码，也不把冷却剩余时间暴露给前端；
    # UI 倒计时是前端本地状态，后端只负责内部节流和状态不变。
    # AI 编辑注释：冷却期复用旧 challenge 时，preview 也必须回传当前
    # 仍有效的验证码，而不是让前端拿到空值后误以为签发失败。
    assert second_payload["preview_code"] == deliveries[0]["code"]
    assert len(deliveries) == 1
    assert "expires_at" not in second_payload
    assert "delivery_count" not in second_payload
    assert "cooldown_seconds" not in second_payload
    assert "resend_available_at" not in second_payload

    with get_engine().begin() as connection:
        challenge_rows = connection.execute(
            select(auth_login_challenges).where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
        ).mappings().all()

    assert len(challenge_rows) == 1
    assert challenge_rows[0]["delivery_count"] == 1
    assert challenge_rows[0]["status"] == "issued"


def test_login_email_code_resend_after_cooldown_increases_cooldown_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_email_code_resend_after_cooldown_increases_cooldown_window
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    first_issue = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )
    assert first_issue.status_code == 200
    first_code = deliveries[0]["code"]

    with get_engine().begin() as connection:
        challenge_row = connection.execute(
            select(auth_login_challenges).where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
        ).mappings().one()
        connection.execute(
            auth_login_challenges.update()
            .where(auth_login_challenges.c.id == challenge_row["id"])
            .values(last_sent_at=datetime.now(UTC) - timedelta(seconds=61))
        )

    second_issue = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert second_issue.status_code == 200
    second_payload = second_issue.json()
    assert second_payload["preview_code"] == deliveries[1]["code"]
    assert deliveries[1]["code"] != first_code
    assert "expires_at" not in second_payload
    assert "delivery_count" not in second_payload
    assert "cooldown_seconds" not in second_payload
    assert "resend_available_at" not in second_payload

    with get_engine().begin() as connection:
        challenge_rows = connection.execute(
            select(auth_login_challenges)
            .where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
            .order_by(auth_login_challenges.c.created_at.asc())
        ).mappings().all()

    assert len(challenge_rows) == 2
    assert challenge_rows[0]["status"] == "superseded"
    assert challenge_rows[1]["delivery_count"] == 2


def test_login_challenge_marks_attempts_exhausted_after_max_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_challenge_marks_attempts_exhausted_after_max_failures
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    issue_response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )
    assert issue_response.status_code == 200
    issued_code = deliveries[0]["code"]

    for _ in range(5):
        invalid_response = client.post(
            "/auth/login-challenges/verify",
            json={
                "email": "finance@example.com",
                "challenge_type": "email_code",
                "code": "000000",
            },
        )
        assert invalid_response.status_code == 401
        assert invalid_response.json()["detail"] == "invalid login challenge"

    with get_engine().begin() as connection:
        challenge_row = connection.execute(
            select(auth_login_challenges).where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
        ).mappings().one()

    assert challenge_row["status"] == "attempts_exhausted"
    assert challenge_row["attempt_count"] == 5

    exhausted_response = client.post(
        "/auth/login-challenges/verify",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
            "code": issued_code,
        },
    )
    assert exhausted_response.status_code == 401
    assert exhausted_response.json()["detail"] == "login challenge is no longer active"


def test_login_challenge_supersedes_previous_active_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_challenge_supersedes_previous_active_secret
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    first_issue = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )
    assert first_issue.status_code == 200
    with get_engine().begin() as connection:
        first_challenge_row = connection.execute(
            select(auth_login_challenges).where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
        ).mappings().one()
        connection.execute(
            auth_login_challenges.update()
            .where(auth_login_challenges.c.id == first_challenge_row["id"])
            .values(last_sent_at=datetime.now(UTC) - timedelta(seconds=61))
        )

    second_issue = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert second_issue.status_code == 200
    first_code = deliveries[0]["code"]
    second_payload = second_issue.json()
    second_code = deliveries[1]["code"]
    assert second_payload["preview_code"] == second_code
    assert first_code != second_code

    old_verify = client.post(
        "/auth/login-challenges/verify",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
            "code": first_code,
        },
    )
    assert old_verify.status_code == 401
    assert old_verify.json()["detail"] == "login challenge is no longer active"

    new_verify = client.post(
        "/auth/login-challenges/verify",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
            "code": second_code,
        },
    )
    assert new_verify.status_code == 200
    assert new_verify.json()["status"] == "authenticated"

    with get_engine().begin() as connection:
        challenge_rows = connection.execute(
            select(auth_login_challenges)
            .where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
            .order_by(auth_login_challenges.c.created_at.asc())
        ).mappings().all()

    # AI 编辑注释：第二个验证码成功登录后会物理删除已用 challenge；
    # 表里只保留未被登录成功消费的 superseded 历史记录，不能再期待
    # 新验证码以 consumed 状态留存。
    assert len(challenge_rows) == 1
    assert challenge_rows[0]["status"] == "superseded"
    assert challenge_rows[0]["secret_hash"] == first_code


def test_login_challenge_sets_supersede_pointer_after_replacement_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_challenge_sets_supersede_pointer_after_replacement_exists
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    from keeya_api.auth import real_flow as auth_real_flow

    original_update_login_challenge = auth_real_flow.update_login_challenge

    def guarded_update_login_challenge(
        *,
        connection: object,
        challenge_id: str,
        values: dict[str, object],
    ) -> None:
        # 这个守卫显式模拟 Postgres 的即时外键约束：如果 real_flow 在新
        # challenge 真正落库之前，就先把旧 challenge 的
        # superseded_by_challenge_id 指向一个尚不存在的 ID，这里必须直接
        # 失败。这样测试就能稳定守住“先插新行，再回写 supersede 指针”
        # 的事务顺序，而不依赖具体测试库是否启用自引用 FK 校验。
        replacement_id = values.get("superseded_by_challenge_id")
        if replacement_id is not None:
            replacement_row = cast(
                str | None,
                connection.execute(
                    select(auth_login_challenges.c.id).where(
                        auth_login_challenges.c.id == replacement_id
                    )
                ).scalar_one_or_none(),
            )
            assert replacement_row == replacement_id
        original_update_login_challenge(
            connection=connection,
            challenge_id=challenge_id,
            values=values,
        )

    monkeypatch.setattr(
        "keeya_api.auth.real_flow.update_login_challenge",
        guarded_update_login_challenge,
    )

    first_issue = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )
    assert first_issue.status_code == 200
    with get_engine().begin() as connection:
        first_challenge_row = connection.execute(
            select(auth_login_challenges).where(
                auth_login_challenges.c.email == "finance@example.com",
                auth_login_challenges.c.challenge_type == "email_code",
            )
        ).mappings().one()
        connection.execute(
            auth_login_challenges.update()
            .where(auth_login_challenges.c.id == first_challenge_row["id"])
            .values(last_sent_at=datetime.now(UTC) - timedelta(seconds=61))
        )

    second_issue = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "email_code",
        },
    )

    assert second_issue.status_code == 200
    assert len(deliveries) == 2


def test_login_magic_link_challenge_authenticates_successfully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_magic_link_challenge_authenticates_successfully
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    issue_response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "magic_link",
        },
    )

    assert issue_response.status_code == 200
    issue_payload = issue_response.json()
    assert issue_payload["preview_magic_link_token"] is None
    parsed_url = urlparse(str(deliveries[0]["magic_link_url"]))
    magic_link_token = parse_qs(parsed_url.query)["token"][0]

    verify_response = client.post(
        "/auth/login-challenges/verify",
        json={
            "email": "finance@example.com",
            "challenge_type": "magic_link",
            "magic_link_token": magic_link_token,
        },
    )

    assert verify_response.status_code == 200
    verify_payload = verify_response.json()
    assert verify_payload["status"] == "authenticated"
    assert verify_payload["email"] == "finance@example.com"


def test_login_magic_link_issue_prefers_current_request_origin_over_configured_public_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_login_magic_link_issue_prefers_current_request_origin_over_configured_public_url
    确认登录 Magic Link 与邀请链接一样跟随当前访问 Web Origin。
    若失败通常说明 auth 邮件链接仍会被旧 devtunnel 配置污染。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://old-devtunnel.example.test")
    deliveries = _capture_login_challenge_delivery(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/auth/login-challenges/issue",
        headers={"Origin": "http://localhost:3000"},
        json={
            "email": "finance@example.com",
            "challenge_type": "magic_link",
        },
    )

    assert response.status_code == 200
    # AI 编辑注释：登录 Magic Link 也是用户从当前 Web 页面触发的邮件跳转。
    # 这里专门覆盖邀请之外的第二条签发入口，避免只修 `/activate` 而让
    # `/login` 链接继续指向旧 devtunnel，造成同一会话链路前后域名不一致。
    assert str(deliveries[0]["magic_link_url"]).startswith(
        "http://localhost:3000/login?email=finance%40example.com&token="
    )
    assert "old-devtunnel.example.test" not in str(deliveries[0]["magic_link_url"])


def test_invitation_issue_reuses_active_invitation_without_creating_conflicts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_issue_reuses_active_invitation_without_creating_conflicts
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    first_issue = _issue_invitation(client, monkeypatch)
    resolve_response = client.post(
        "/auth/invitations/resolve",
        json={"invite_code": first_issue["invite_code"]},
    )
    assert resolve_response.status_code == 200

    second_issue = _issue_invitation(client, monkeypatch)

    assert "invitation_id" not in first_issue
    assert "company_id" not in first_issue
    assert "invitation_id" not in second_issue
    assert "company_id" not in second_issue
    # 重复发送仍处在同一个有效 invitation 窗口内时，平台运营和收件人看到的
    # 激活材料必须保持稳定。否则第一次邮件里的邀请码/Magic Link 会被第二次
    # 发送悄悄作废，用户按旧邮件激活时会误报无效邀请。
    assert second_issue["invite_code"] == first_issue["invite_code"]
    assert second_issue["magic_link_url"] == first_issue["magic_link_url"]
    assert second_issue["delivered_invite_code"] == first_issue["delivered_invite_code"]
    assert second_issue["delivered_magic_link_url"] == first_issue["delivered_magic_link_url"]
    assert second_issue["delivered_magic_link_token"] == first_issue["delivered_magic_link_token"]
    assert second_issue["expires_at"] == first_issue["expires_at"]
    assert "magic_link_token" not in second_issue

    repeat_resolve_response = client.post(
        "/auth/invitations/resolve",
        json={"invite_code": first_issue["invite_code"]},
    )
    assert repeat_resolve_response.status_code == 200

    with get_engine().begin() as connection:
        invitation_rows = connection.execute(
            select(company_activation_invitations).where(
                company_activation_invitations.c.target_email == "new-owner@example.com"
            )
        ).mappings().all()

    assert len(invitation_rows) == 1
    assert invitation_rows[0]["status"] == "pending"
    assert invitation_rows[0]["invite_code_digest"]


def test_invitation_issue_replaces_expired_pending_invitation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invitation_issue_replaces_expired_pending_invitation
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    first_issue = _issue_invitation(client, monkeypatch)
    expired_at = datetime.now(UTC) - timedelta(minutes=1)
    with get_engine().begin() as connection:
        connection.execute(
            company_activation_invitations.update()
            .where(company_activation_invitations.c.target_email == "new-owner@example.com")
            .values(expires_at=expired_at, updated_at=expired_at)
        )

    second_issue = _issue_invitation(client, monkeypatch)

    # “复用”只适用于当前邀请码仍有效的窗口。过期 pending 行必须转为
    # expired 后重新签发，避免后端为了绕过唯一索引而继续延长过期凭证。
    assert second_issue["invite_code"] != first_issue["invite_code"]
    assert second_issue["delivered_magic_link_token"] != first_issue["delivered_magic_link_token"]

    expired_resolve_response = client.post(
        "/auth/invitations/resolve",
        json={"invite_code": first_issue["invite_code"]},
    )
    assert expired_resolve_response.status_code == 410

    fresh_resolve_response = client.post(
        "/auth/invitations/resolve",
        json={"invite_code": second_issue["invite_code"]},
    )
    assert fresh_resolve_response.status_code == 200

    with get_engine().begin() as connection:
        invitation_rows = connection.execute(
            select(company_activation_invitations).where(
                company_activation_invitations.c.target_email == "new-owner@example.com"
            )
        ).mappings().all()

    assert sorted(str(row["status"]) for row in invitation_rows) == ["expired", "pending"]


def test_auth_context_rejects_expired_and_revoked_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_auth_context_rejects_expired_and_revoked_sessions
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            sessions.insert().values(
                id="web:desktop:expired-session",
                company_id="company_demo",
                actor_id="user_finance_1",
                actor_type="user",
                channel="desktop",
                expires_at=now - timedelta(minutes=1),
            )
        )
        connection.execute(
            sessions.insert().values(
                id="web:desktop:revoked-session",
                company_id="company_demo",
                actor_id="user_finance_1",
                actor_type="user",
                channel="desktop",
                expires_at=now + timedelta(hours=1),
                revoked_at=now,
            )
        )
    client = TestClient(app)

    expired_response = client.get(
        "/auth/context",
        headers={"X-Keeya-Session-Id": "web:desktop:expired-session"},
    )
    revoked_response = client.get(
        "/auth/context",
        headers={"X-Keeya-Session-Id": "web:desktop:revoked-session"},
    )

    assert expired_response.status_code == 401
    assert expired_response.json()["detail"] == "session has expired"
    assert revoked_response.status_code == 401
    assert revoked_response.json()["detail"] == "session has been revoked"


def test_logout_revokes_session_and_blocks_follow_up_auth_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_logout_revokes_session_and_blocks_follow_up_auth_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    client = TestClient(app)

    logout_response = client.post(
        "/auth/logout",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
    )

    assert logout_response.status_code == 200
    assert logout_response.json() == {"status": "revoked"}

    auth_context_response = client.get(
        "/auth/context",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
    )
    assert auth_context_response.status_code == 401
    assert auth_context_response.json()["detail"] == "session has been revoked"


def test_real_flow_endpoints_keep_working_without_runtime_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_real_flow_endpoints_keep_working_without_runtime_local_mode
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    client = TestClient(app)

    issue_payload = _issue_invitation(client, monkeypatch)
    assert issue_payload["status"] == "issued"

    activation_response = client.post(
        "/auth/activations/complete",
        json={
            "invite_code": issue_payload["invite_code"],
            "company_name": "Disabled Auth Co",
            "company_scale": "1-10 employees (Micro)",
            "company_type": "Software/Internet",
            "consent_agreed": True,
        },
    )
    assert activation_response.status_code == 200
    assert activation_response.json()["status"] == "activated"

    login_deliveries = _capture_login_challenge_delivery(monkeypatch)
    issue_login_response = client.post(
        "/auth/login-challenges/issue",
        json={
            "email": "finance@example.com",
            "challenge_type": "magic_link",
        },
    )
    assert issue_login_response.status_code == 200
    assert issue_login_response.json()["preview_magic_link_token"] is None
    parsed_url = urlparse(str(login_deliveries[0]["magic_link_url"]))
    magic_link_token = parse_qs(parsed_url.query)["token"][0]

    verify_login_response = client.post(
        "/auth/login-challenges/verify",
        json={
            "email": "finance@example.com",
            "challenge_type": "magic_link",
            "magic_link_token": magic_link_token,
        },
    )
    assert verify_login_response.status_code == 200
    assert verify_login_response.json()["status"] == "authenticated"


def test_logout_requires_real_session_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_logout_requires_real_session_header
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    client = TestClient(app)

    logout_response = client.post("/auth/logout")

    assert logout_response.status_code == 401
    assert logout_response.json()["detail"] == "missing session id header"
