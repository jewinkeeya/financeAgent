"""Teams 目录同步边界与 Microsoft Graph 适配器。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

import httpx

from keeya_api.auth.tokens import build_teams_binding_source_id

GRAPH_SCOPE = "https://graph.microsoft.com/.default"
GRAPH_USERS_URL = "https://graph.microsoft.com/v1.0/users"
GRAPH_USER_SELECT = (
    "id,displayName,mail,userPrincipalName,department,jobTitle,"
    "officeLocation,employeeId,accountEnabled"
)
GRAPH_MANAGER_SELECT = "id,displayName,mail,userPrincipalName"


class TeamsSyncConfigurationError(RuntimeError):
    """表示当前环境没有可用的 Teams 目录同步配置。"""


class TeamsSyncProviderError(RuntimeError):
    """表示已配置的 Teams provider 无法完成同步。"""


@dataclass(frozen=True, slots=True)
class TeamsDirectoryMember:
    """同步阶段抽象出的 Teams 成员快照。

    中文注释：
    这层数据结构不只服务“按邮箱导入成员”，还要承担后续审批链和设置页展示
    所需的本地目录快照。因此除了最小身份字段，还显式承载部门、经理、岗位、
    账号状态和头像字节等扩展信息，避免 service/repository 直接依赖 Graph 原始 JSON。
    """

    email: str
    display_name: str
    teams_user_id: str
    teams_tenant_id: str | None = None
    teams_object_id: str | None = None
    teams_email: str | None = None
    teams_user_principal_name: str | None = None
    teams_department: str | None = None
    teams_job_title: str | None = None
    manager_binding_id: str | None = None
    manager_teams_user_id: str | None = None
    manager_name: str | None = None
    manager_email: str | None = None
    teams_account_enabled: bool | None = None
    teams_office_location: str | None = None
    teams_employee_id: str | None = None
    photo_bytes: bytes | None = None
    photo_content_type: str | None = None


@dataclass(frozen=True, slots=True)
class _GraphManagerProfile:
    """Graph manager 关系归一化后的最小结构。"""

    binding_id: str
    teams_user_id: str
    display_name: str | None
    email: str | None


class TeamsSyncProvider:
    """具体 Teams 目录 provider 需要实现的统一接口。"""

    def fetch_members(
        self,
        *,
        teams_tenant_id: str,
        client_id: str,
        client_secret: str,
    ) -> list[TeamsDirectoryMember]:
        """拉取指定 Teams tenant 的成员列表。"""

        raise TeamsSyncConfigurationError("Teams sync provider is not configured")


class MicrosoftGraphTeamsSyncProvider(TeamsSyncProvider):
    """通过 Microsoft Graph 拉取企业目录成员。

    该实现使用 Azure AD client-credentials flow 换取 Graph token，再分页读取
    `/users`。对外只返回项目需要的稳定字段，避免 settings service 直接依赖
    Microsoft Graph 的响应结构。
    """

    def __init__(self, http_client: httpx.Client | None = None) -> None:
        """使用可选的 `httpx.Client` 初始化 provider，方便测试注入。"""

        self._http_client = http_client

    def fetch_members(
        self,
        *,
        teams_tenant_id: str,
        client_id: str,
        client_secret: str,
    ) -> list[TeamsDirectoryMember]:
        """返回单个 Microsoft tenant 下的目录成员列表。"""

        tenant_id = teams_tenant_id.strip()
        resolved_client_id = client_id.strip()
        if not tenant_id or not resolved_client_id or not client_secret:
            raise TeamsSyncConfigurationError("Teams integration fields are required")

        if self._http_client is None:
            with httpx.Client(timeout=15) as http_client:
                return self._fetch_members_with_client(
                    http_client=http_client,
                    teams_tenant_id=tenant_id,
                    client_id=resolved_client_id,
                    client_secret=client_secret,
                )
        return self._fetch_members_with_client(
            http_client=self._http_client,
            teams_tenant_id=tenant_id,
            client_id=resolved_client_id,
            client_secret=client_secret,
        )

    def _fetch_members_with_client(
        self,
        *,
        http_client: httpx.Client,
        teams_tenant_id: str,
        client_id: str,
        client_secret: str,
    ) -> list[TeamsDirectoryMember]:
        """复用同一个 client 拉取 token 和用户列表，便于测试接入 MockTransport。"""

        access_token = self._fetch_access_token(
            http_client=http_client,
            teams_tenant_id=teams_tenant_id,
            client_id=client_id,
            client_secret=client_secret,
        )
        return self._fetch_graph_users(
            http_client=http_client,
            teams_tenant_id=teams_tenant_id,
            access_token=access_token,
        )

    def _fetch_access_token(
        self,
        *,
        http_client: httpx.Client,
        teams_tenant_id: str,
        client_id: str,
        client_secret: str,
    ) -> str:
        """使用 client credentials 向 Microsoft Graph 换取访问 token。"""

        token_url = f"https://login.microsoftonline.com/{teams_tenant_id}/oauth2/v2.0/token"
        try:
            response = http_client.post(
                token_url,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "client_credentials",
                    "scope": GRAPH_SCOPE,
                },
            )
        except httpx.HTTPError as exc:
            raise TeamsSyncProviderError("Microsoft Graph token request failed") from exc
        if response.status_code >= 400:
            raise TeamsSyncProviderError(
                f"Microsoft Graph token request failed with status {response.status_code}"
            )

        token_payload = _parse_graph_json(response)
        access_token = str(token_payload.get("access_token") or "").strip()
        if not access_token:
            raise TeamsSyncProviderError(
                "Microsoft Graph token response did not include access token"
            )
        return access_token

    def _fetch_graph_users(
        self,
        *,
        http_client: httpx.Client,
        teams_tenant_id: str,
        access_token: str,
    ) -> list[TeamsDirectoryMember]:
        """分页读取 Graph 用户，并归一为项目内部的成员结构。"""

        members: list[TeamsDirectoryMember] = []
        next_url: str | None = GRAPH_USERS_URL
        params: dict[str, str] | None = {
            "$select": GRAPH_USER_SELECT,
            "$top": "999",
        }
        while next_url is not None:
            try:
                response = http_client.get(
                    next_url,
                    headers={"Authorization": f"Bearer {access_token}"},
                    params=params,
                )
            except httpx.HTTPError as exc:
                raise TeamsSyncProviderError("Microsoft Graph users request failed") from exc
            if response.status_code >= 400:
                raise TeamsSyncProviderError(
                    f"Microsoft Graph users request failed with status {response.status_code}"
                )

            payload = _parse_graph_json(response)
            users = payload.get("value")
            if not isinstance(users, list):
                raise TeamsSyncProviderError("Microsoft Graph users response is malformed")
            for user in users:
                member = _build_directory_member(user=user, teams_tenant_id=teams_tenant_id)
                if member is not None:
                    members.append(
                        self._enrich_directory_member(
                            http_client=http_client,
                            access_token=access_token,
                            member=member,
                        )
                    )
            raw_next_url = payload.get("@odata.nextLink")
            next_url = str(raw_next_url).strip() if raw_next_url else None
            # Graph 的 nextLink 已经包含后续查询参数；继续传首次 params 会破坏分页 URL。
            params = None
        return members

    def _enrich_directory_member(
        self,
        *,
        http_client: httpx.Client,
        access_token: str,
        member: TeamsDirectoryMember,
    ) -> TeamsDirectoryMember:
        """补齐单个成员的可选画像字段，但不让可选字段失败阻断整次同步。

        中文注释：
        经理信息和头像属于“高价值但非同步主链路必需”的扩展数据。
        如果这里像 token/users 主接口一样 fail-close，任何一个人的头像 404 或
        manager 权限差异都会让整次 resync 失败，管理员体验会很差。
        因此 enrichment 只在成功时补值，失败时优雅降级到 `None`。
        """

        manager = self._fetch_graph_manager(
            http_client=http_client,
            access_token=access_token,
            member=member,
        )
        photo = self._fetch_graph_photo(
            http_client=http_client,
            access_token=access_token,
            member=member,
        )
        return replace(
            member,
            manager_binding_id=manager.binding_id if manager is not None else None,
            manager_teams_user_id=manager.teams_user_id if manager is not None else None,
            manager_name=manager.display_name if manager is not None else None,
            manager_email=manager.email if manager is not None else None,
            photo_bytes=photo[0] if photo is not None else None,
            photo_content_type=photo[1] if photo is not None else None,
        )

    def _fetch_graph_manager(
        self,
        *,
        http_client: httpx.Client,
        access_token: str,
        member: TeamsDirectoryMember,
    ) -> _GraphManagerProfile | None:
        """读取单个 Graph 用户的直属经理信息。"""

        manager_url = f"{GRAPH_USERS_URL}/{member.teams_user_id}/manager"
        try:
            response = http_client.get(
                manager_url,
                headers={"Authorization": f"Bearer {access_token}"},
                params={"$select": GRAPH_MANAGER_SELECT},
            )
        except httpx.HTTPError:
            return None
        if response.status_code >= 400:
            return None
        payload = _parse_graph_json(response)
        manager_user_id = _normalize_optional_string(payload.get("id"))
        manager_binding_id = build_teams_binding_source_id(
            teams_tenant_id=member.teams_tenant_id,
            teams_object_id=manager_user_id,
        )
        if manager_user_id is None or manager_binding_id is None:
            return None
        return _GraphManagerProfile(
            binding_id=manager_binding_id,
            teams_user_id=manager_user_id,
            display_name=_normalize_optional_string(payload.get("displayName")),
            email=(
                _normalize_optional_email(payload.get("mail"))
                or _normalize_optional_email(payload.get("userPrincipalName"))
            ),
        )

    def _fetch_graph_photo(
        self,
        *,
        http_client: httpx.Client,
        access_token: str,
        member: TeamsDirectoryMember,
    ) -> tuple[bytes, str | None] | None:
        """读取单个 Graph 用户头像原始字节。"""

        photo_url = f"{GRAPH_USERS_URL}/{member.teams_user_id}/photo/$value"
        try:
            response = http_client.get(
                photo_url,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        except httpx.HTTPError:
            return None
        if response.status_code >= 400 or not response.content:
            return None
        return response.content, response.headers.get("content-type")


def _parse_graph_json(response: httpx.Response) -> dict[str, Any]:
    """解析 Graph JSON 响应，并统一转换为 provider 级错误。"""

    try:
        payload = response.json()
    except ValueError as exc:
        raise TeamsSyncProviderError("Microsoft Graph response was not valid JSON") from exc
    if not isinstance(payload, dict):
        raise TeamsSyncProviderError("Microsoft Graph response was malformed")
    return payload


def _build_directory_member(
    *,
    user: object,
    teams_tenant_id: str,
) -> TeamsDirectoryMember | None:
    """把单个 Graph user 对象归一为同步成员。

    Graph tenant 中可能包含服务账号或资料不完整的用户。这里会跳过缺少稳定对象 ID
    或缺少类邮箱登录标识的记录，保证同步链路保持幂等，不会创建无法登录的项目用户。
    """

    if not isinstance(user, dict):
        return None
    teams_user_id = str(user.get("id") or "").strip()
    teams_email = _normalize_optional_email(user.get("mail"))
    teams_user_principal_name = _normalize_optional_email(user.get("userPrincipalName"))
    email = teams_email or teams_user_principal_name or ""
    if not teams_user_id or not email:
        return None
    display_name = str(user.get("displayName") or email).strip() or email
    return TeamsDirectoryMember(
        email=email,
        display_name=display_name,
        teams_user_id=teams_user_id,
        teams_tenant_id=teams_tenant_id,
        teams_object_id=teams_user_id,
        teams_email=teams_email or email,
        teams_user_principal_name=teams_user_principal_name,
        teams_department=_normalize_optional_string(user.get("department")),
        teams_job_title=_normalize_optional_string(user.get("jobTitle")),
        teams_account_enabled=(
            user.get("accountEnabled")
            if isinstance(user.get("accountEnabled"), bool)
            else None
        ),
        teams_office_location=_normalize_optional_string(user.get("officeLocation")),
        teams_employee_id=_normalize_optional_string(user.get("employeeId")),
    )


def _normalize_optional_string(value: object) -> str | None:
    """把可选 Graph 字段规范成去空格后的字符串。"""

    normalized = str(value or "").strip()
    return normalized or None


def _normalize_optional_email(value: object) -> str | None:
    """把可选 Graph 邮箱字段规范成小写邮箱。"""

    normalized = str(value or "").strip().lower()
    return normalized or None


def get_teams_sync_provider() -> TeamsSyncProvider:
    """返回当前配置下应使用的 Teams provider。

    settings service 通过这个工厂拿 provider，测试可以 monkeypatch 此入口；
    生产默认使用 Microsoft Graph client-credentials provider。
    """

    return MicrosoftGraphTeamsSyncProvider()
