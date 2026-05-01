"""memory 路由入口。

本模块暴露 memory runtime 状态、topic recall、maintenance tick 与
rule topic 管理接口，并在路由层显式落实 share/reviewer 的最小 allow-path。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from keeya_api.auth import auth_guard
from keeya_api.memory.config import load_memory_settings
from keeya_api.memory.generic_topics import (
    GenericTopicListItem,
    GenericTopicMutationResult,
    GenericTopicRecord,
    GenericTopicStatusMutationResult,
    archive_generic_topic,
    create_generic_topic,
    get_generic_topic,
    list_generic_topics,
    reactivate_generic_topic,
    update_generic_topic,
)
from keeya_api.memory.rule_topics import (
    RuleTopicMutationResult,
    RuleTopicRecord,
    RuleTopicStatusMutationResult,
    archive_rule_topic,
    create_rule_topic,
    get_rule_topic,
    list_rule_topics,
    reactivate_rule_topic,
    update_rule_topic,
)
from keeya_api.memory.runtime import (
    get_runtime_status,
    run_maintenance_tick,
    run_recall_runtime,
)
from keeya_api.memory.scope import MemoryScope, build_memory_scope
from keeya_contracts.auth import AuthContext
from keeya_domain import LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/api/memory", tags=["memory"])
MEMORY_MANAGEMENT_AUTH = Depends(
    auth_guard(
        required_actions=("memory.rule_write",),
        allowed_llm_scopes=(LlmViewScope.AUTHORIZED_DETAIL,),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)
# recall 是本包唯一允许对 share/reviewer 开例外的入口，因此不能复用上面的
# `share_mode="deny"` 管理面依赖。这里先放行到 route，再由
# `_authorize_memory_recall_access()` 把 allow-path 精确收敛到
# `approval_context_only + task.view_self`，避免 future refactor 误把整个
# `/api/memory/**` 前缀都视为 share-allowed。
MEMORY_RECALL_AUTH = Depends(
    auth_guard(
        allowed_llm_scopes=(
            LlmViewScope.AUTHORIZED_DETAIL,
            LlmViewScope.SHARE_LIMITED,
        ),
        allowed_masking_policies=(
            MaskingPolicy.NONE,
            MaskingPolicy.PARTIAL_MASK,
            MaskingPolicy.STRICT_MASK,
        ),
        share_mode="allow",
    )
)


class MemoryRuntimeSettingsResponse(BaseModel):
    root: str
    enabled: bool
    recall_enabled: bool
    consolidation_enabled: bool
    scheduler_interval_minutes: int
    company_scan_throttle_minutes: int
    min_hours_since_last_consolidation: int
    min_touched_sessions: int
    lock_stale_hours: int


class MemoryScopeResponse(BaseModel):
    company_id: str
    actor_id: str
    session_root: str
    topics_root: str


class MemoryBookkeepingResponse(BaseModel):
    path: str
    exists: bool
    due: bool
    last_scanned_at: str | None
    last_consolidated_at: str | None
    last_run_status: str | None
    last_blocked_by: str | None
    last_summary: str | None


class MemoryRuntimeStatusResponse(BaseModel):
    settings: MemoryRuntimeSettingsResponse
    scope: MemoryScopeResponse
    bookkeeping: MemoryBookkeepingResponse


class MemoryRecallRequest(BaseModel):
    query: str
    top_k: int = Field(default=5, ge=1, le=20)
    already_surfaced: list[str] = Field(default_factory=list)
    surfaced_bytes: int = Field(default=0, ge=0)


class MemoryRecallHitResponse(BaseModel):
    slug: str
    relative_path: str
    topic_type: str
    description: str
    excerpt: str
    updated_at: str | None
    score: int


class MemoryRecallResponse(BaseModel):
    executed: bool
    blocked_by: str | None
    hits: list[MemoryRecallHitResponse]
    recalled_memory_path: str | None
    scope: MemoryScopeResponse


class MemoryMaintenanceTickRequest(BaseModel):
    force: bool = False


class MemoryMaintenanceTickResponse(BaseModel):
    company_id: str
    run_status: str
    executed: bool
    blocked_by: str | None
    touched_sessions_since_last: int
    bookkeeping_path: str
    last_scanned_at: str | None
    last_consolidated_at: str | None
    summary: str | None


class RuleTopicResponse(BaseModel):
    slug: str
    relative_path: str
    name: str
    description: str
    company_id: str
    status: str
    source: str
    source_channel: str
    counterparty_normalized: str
    industry_type: str
    pcg_code: str
    apply_to_future: bool
    confidence: float
    hit_count: int
    created_at: str
    updated_at: str
    tags: list[str]
    body: str


class RuleTopicListItemResponse(BaseModel):
    slug: str
    relative_path: str
    name: str
    description: str
    company_id: str
    status: str
    counterparty_normalized: str
    industry_type: str
    pcg_code: str
    updated_at: str
    tags: list[str]


class RuleTopicListResponse(BaseModel):
    items: list[RuleTopicListItemResponse]


class RuleTopicDetailResponse(BaseModel):
    rule: RuleTopicResponse


class RuleTopicLifecycleResponse(BaseModel):
    changed: bool
    rule: RuleTopicResponse


class RuleTopicMutationRequest(BaseModel):
    counterparty_name: str
    industry_type: str | None = None
    pcg_code: str
    reasoning: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    apply_to_future: bool = True


class RuleTopicMutationResponse(BaseModel):
    created: bool
    updated: bool
    rule: RuleTopicResponse


class GenericTopicResponse(BaseModel):
    slug: str
    relative_path: str
    directory_name: str
    name: str
    description: str
    topic_type: str
    company_id: str
    status: str
    source: str
    source_channel: str
    actor_id: str | None
    created_at: str
    updated_at: str
    tags: list[str]
    metadata: dict[str, str | list[str]]
    body: str


class GenericTopicListItemResponse(BaseModel):
    slug: str
    relative_path: str
    directory_name: str
    name: str
    description: str
    topic_type: str
    company_id: str
    status: str
    updated_at: str
    tags: list[str]


class GenericTopicListResponse(BaseModel):
    items: list[GenericTopicListItemResponse]


class GenericTopicDetailResponse(BaseModel):
    topic: GenericTopicResponse


class GenericTopicLifecycleResponse(BaseModel):
    changed: bool
    topic: GenericTopicResponse


class GenericTopicMutationRequest(BaseModel):
    topic_type: str
    name: str
    description: str
    body: str
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, object] = Field(default_factory=dict)
    slug: str | None = None


class GenericTopicMutationResponse(BaseModel):
    created: bool
    updated: bool
    topic: GenericTopicResponse


@router.get("/runtime", response_model=MemoryRuntimeStatusResponse)
def get_memory_runtime_status(
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> MemoryRuntimeStatusResponse:
    """返回当前请求作用域下的 memory runtime 状态。"""

    return MemoryRuntimeStatusResponse.model_validate(get_runtime_status(auth_context))


@router.post("/recall", response_model=MemoryRecallResponse)
def post_memory_recall(
    request: MemoryRecallRequest,
    auth_context: AuthContext = MEMORY_RECALL_AUTH,
) -> MemoryRecallResponse:
    """执行一次 recall，并把结果写入当前 session 的 `recalled-memory.md`。"""

    # route 级 auth 这里只负责允许 share session 进入 recall 分支，真正的业务准入
    # 必须再做一次精确收口。这样 runtime/tick/rules 仍保持统一 deny，而 recall 只放开
    # merge-plan 批准的最小 reviewer 场景，不会因为依赖复用而放大边界。
    guarded_context = _authorize_memory_recall_access(auth_context)
    return MemoryRecallResponse.model_validate(
        run_recall_runtime(
            guarded_context,
            query=request.query,
            top_k=request.top_k,
            already_surfaced=set(request.already_surfaced),
            surfaced_bytes=request.surfaced_bytes,
        )
    )


@router.post("/maintenance/tick", response_model=MemoryMaintenanceTickResponse)
def post_memory_maintenance_tick(
    request: MemoryMaintenanceTickRequest,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> MemoryMaintenanceTickResponse:
    """触发一次企业级 maintenance tick，供内部管理面手动诊断。"""

    return MemoryMaintenanceTickResponse.model_validate(
        run_maintenance_tick(auth_context, force=request.force)
    )


@router.get("/rules", response_model=RuleTopicListResponse)
def get_memory_rule_topics(
    status: str | None = Query(default=None),
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> RuleTopicListResponse:
    """列出供内部管理面使用的 rule topic 列表。

    这里显式允许看到 archived topic，是因为产品管理面需要完成最小生命周期闭环；
    但这不改变 recall / classification 只消费 active topic 的既有语义。
    """

    scope = _build_memory_scope_from_auth(auth_context)
    try:
        records = list_rule_topics(scope, status=status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RuleTopicListResponse(
        items=[_serialize_rule_topic_list_item(record) for record in records]
    )


@router.post("/rules", response_model=RuleTopicMutationResponse, status_code=201)
def post_memory_rule_topic_create(
    request: RuleTopicMutationRequest,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> RuleTopicMutationResponse:
    """为内部规则库白盒新增 rule topic。"""

    scope = _build_memory_scope_from_auth(auth_context)
    return _serialize_rule_topic_mutation(
        _write_rule_topic(
            scope,
            request=request,
            auth_context=auth_context,
            slug=None,
        )
    )


@router.get("/rules/{slug}", response_model=RuleTopicDetailResponse)
def get_memory_rule_topic_detail(
    slug: str,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> RuleTopicDetailResponse:
    """按 slug 读取单个 rule topic，并允许查看 archived 记录。"""

    scope = _build_memory_scope_from_auth(auth_context)
    return RuleTopicDetailResponse(rule=_serialize_rule_topic(_load_rule_topic(scope, slug=slug)))


@router.put("/rules/{slug}", response_model=RuleTopicMutationResponse)
def put_memory_rule_topic_update(
    slug: str,
    request: RuleTopicMutationRequest,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> RuleTopicMutationResponse:
    """为内部规则库白盒更新已有 rule topic。"""

    scope = _build_memory_scope_from_auth(auth_context)
    return _serialize_rule_topic_mutation(
        _write_rule_topic(
            scope,
            request=request,
            auth_context=auth_context,
            slug=slug,
        )
    )


@router.post("/rules/{slug}/archive", response_model=RuleTopicLifecycleResponse)
def post_memory_rule_topic_archive(
    slug: str,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> RuleTopicLifecycleResponse:
    """通过原地切换 frontmatter `status` 归档一个 rule topic。"""

    scope = _build_memory_scope_from_auth(auth_context)
    return _serialize_rule_topic_lifecycle(_mutate_rule_topic(scope, slug=slug, action="archive"))


@router.post("/rules/{slug}/reactivate", response_model=RuleTopicLifecycleResponse)
def post_memory_rule_topic_reactivate(
    slug: str,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> RuleTopicLifecycleResponse:
    """通过原地切换 frontmatter `status` 重新启用一个 archived rule topic。"""

    scope = _build_memory_scope_from_auth(auth_context)
    return _serialize_rule_topic_lifecycle(
        _mutate_rule_topic(scope, slug=slug, action="reactivate")
    )


@router.get("/topics", response_model=GenericTopicListResponse)
def get_memory_generic_topics(
    topic_type: str | None = Query(default=None),
    status: str | None = Query(default=None),
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> GenericTopicListResponse:
    """列出 generic / writeback-managed topic，补齐非 rule 类型管理面。"""

    scope = _build_memory_scope_from_auth(auth_context)
    try:
        records = list_generic_topics(scope, topic_type=topic_type, status=status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return GenericTopicListResponse(
        items=[_serialize_generic_topic_list_item(record) for record in records]
    )


@router.post("/topics", response_model=GenericTopicMutationResponse, status_code=201)
def post_memory_generic_topic_create(
    request: GenericTopicMutationRequest,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> GenericTopicMutationResponse:
    """创建允许人工维护的 generic topic。"""

    scope = _build_memory_scope_from_auth(auth_context)
    return _serialize_generic_topic_mutation(
        _write_generic_topic(
            scope,
            request=request,
            auth_context=auth_context,
            directory_name=None,
            slug=None,
        )
    )


@router.get("/topics/{directory_name}/{slug}", response_model=GenericTopicDetailResponse)
def get_memory_generic_topic_detail(
    directory_name: str,
    slug: str,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> GenericTopicDetailResponse:
    """按目录与 slug 读取一个 generic topic。"""

    scope = _build_memory_scope_from_auth(auth_context)
    topic = _load_generic_topic(scope, directory_name=directory_name, slug=slug)
    return GenericTopicDetailResponse(
        topic=_serialize_generic_topic(topic)
    )


@router.put("/topics/{directory_name}/{slug}", response_model=GenericTopicMutationResponse)
def put_memory_generic_topic_update(
    directory_name: str,
    slug: str,
    request: GenericTopicMutationRequest,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> GenericTopicMutationResponse:
    """更新允许人工维护的 generic topic。"""

    scope = _build_memory_scope_from_auth(auth_context)
    return _serialize_generic_topic_mutation(
        _write_generic_topic(
            scope,
            request=request,
            auth_context=auth_context,
            directory_name=directory_name,
            slug=slug,
        )
    )


@router.post(
    "/topics/{directory_name}/{slug}/archive",
    response_model=GenericTopicLifecycleResponse,
)
def post_memory_generic_topic_archive(
    directory_name: str,
    slug: str,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> GenericTopicLifecycleResponse:
    """归档一个 generic / writeback-managed topic。"""

    scope = _build_memory_scope_from_auth(auth_context)
    return _serialize_generic_topic_lifecycle(
        _mutate_generic_topic(scope, directory_name=directory_name, slug=slug, action="archive")
    )


@router.post(
    "/topics/{directory_name}/{slug}/reactivate",
    response_model=GenericTopicLifecycleResponse,
)
def post_memory_generic_topic_reactivate(
    directory_name: str,
    slug: str,
    auth_context: AuthContext = MEMORY_MANAGEMENT_AUTH,
) -> GenericTopicLifecycleResponse:
    """重新启用一个已归档的 generic / writeback-managed topic。"""

    scope = _build_memory_scope_from_auth(auth_context)
    return _serialize_generic_topic_lifecycle(
        _mutate_generic_topic(
            scope,
            directory_name=directory_name,
            slug=slug,
            action="reactivate",
        )
    )


def _build_memory_scope_from_auth(auth_context: AuthContext) -> MemoryScope:
    """为当前请求推导 canonical memory scope。

    router 不直接拼路径，统一复用 runtime 与分类链路已经在用的 scope 解析规则，
    这样才能确保管理面看到的 company / topics 布局与 recall、rule_memory 完全一致。
    """

    settings = load_memory_settings()
    return build_memory_scope(auth_context, root=settings.root)


def _authorize_memory_recall_access(auth_context: AuthContext) -> AuthContext:
    """校验唯一被批准的 share/reviewer memory allow-path。

    这次扩面只允许 `POST /api/memory/recall` 在审批/审核上下文里对 reviewer 开放，
    不能顺手把整个 `/api/memory/**` 都放开。因此这里把 recall 的准入规则显式写死：
    - internal owner/finance 仍按既有 `memory.rule_write` 继续访问；
    - share/reviewer 只有 `approval_context_only + task.view_self` 才能走 recall；
    - generic share / report share 继续 fail-closed。
    """

    if auth_context.share_scope is None:
        if "memory.rule_write" not in auth_context.allowed_actions:
            raise HTTPException(status_code=403, detail="required action is not allowed")
        return auth_context
    if auth_context.share_scope.scope_code != "approval_context_only":
        raise HTTPException(status_code=403, detail="share scope is not allowed for memory recall")
    if "task.view_self" not in auth_context.allowed_actions:
        raise HTTPException(status_code=403, detail="share scope is not allowed for memory recall")
    return auth_context


def _load_rule_topic(scope: MemoryScope, *, slug: str) -> RuleTopicRecord:
    """读取指定 slug 的 rule topic，并把文件级错误映射为 HTTP 语义。"""

    try:
        return get_rule_topic(scope, slug=slug)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="rule topic not found") from exc
    except ValueError as exc:
        # frontmatter 非法时必须显式失败，避免路由替用户“修文件”或静默降级。
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _load_generic_topic(
    scope: MemoryScope,
    *,
    directory_name: str,
    slug: str,
) -> GenericTopicRecord:
    """读取指定 generic topic，并把文件级错误映射为 HTTP 语义。"""

    try:
        return get_generic_topic(scope, directory_name=directory_name, slug=slug)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="generic topic not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _mutate_rule_topic(
    scope: MemoryScope,
    *,
    slug: str,
    action: str,
) -> RuleTopicStatusMutationResult:
    """执行 rule topic 生命周期变更，并把异常统一映射为路由错误。"""

    try:
        if action == "archive":
            return archive_rule_topic(scope, slug=slug)
        if action == "reactivate":
            return reactivate_rule_topic(scope, slug=slug)
        raise ValueError(f"unsupported rule topic action: {action}")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="rule topic not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _mutate_generic_topic(
    scope: MemoryScope,
    *,
    directory_name: str,
    slug: str,
    action: str,
) -> GenericTopicStatusMutationResult:
    """执行 generic topic 生命周期变更。"""

    try:
        if action == "archive":
            return archive_generic_topic(scope, directory_name=directory_name, slug=slug)
        if action == "reactivate":
            return reactivate_generic_topic(scope, directory_name=directory_name, slug=slug)
        raise ValueError(f"unsupported generic topic action: {action}")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="generic topic not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _serialize_rule_topic_list_item(record: RuleTopicRecord) -> RuleTopicListItemResponse:
    """把 rule topic 序列化为列表页使用的轻量响应结构。"""

    return RuleTopicListItemResponse(
        slug=record.slug,
        relative_path=record.relative_path,
        name=record.name,
        description=record.description,
        company_id=record.company_id,
        status=record.status,
        counterparty_normalized=record.counterparty_normalized,
        industry_type=record.industry_type,
        pcg_code=record.pcg_code,
        updated_at=record.updated_at,
        tags=list(record.tags),
    )


def _serialize_generic_topic_list_item(
    record: GenericTopicListItem,
) -> GenericTopicListItemResponse:
    """把 generic topic 序列化为列表页轻量结构。"""

    return GenericTopicListItemResponse(
        slug=record.slug,
        relative_path=record.relative_path,
        directory_name=record.directory_name,
        name=record.name,
        description=record.description,
        topic_type=record.topic_type,
        company_id=record.company_id,
        status=record.status,
        updated_at=record.updated_at,
        tags=list(record.tags),
    )


def _serialize_rule_topic(record: RuleTopicRecord) -> RuleTopicResponse:
    """把完整 rule topic 序列化为详情或生命周期响应结构。"""

    return RuleTopicResponse(
        slug=record.slug,
        relative_path=record.relative_path,
        name=record.name,
        description=record.description,
        company_id=record.company_id,
        status=record.status,
        source=record.source,
        source_channel=record.source_channel,
        counterparty_normalized=record.counterparty_normalized,
        industry_type=record.industry_type,
        pcg_code=record.pcg_code,
        apply_to_future=record.apply_to_future,
        confidence=record.confidence,
        hit_count=record.hit_count,
        created_at=record.created_at,
        updated_at=record.updated_at,
        tags=list(record.tags),
        body=record.body,
    )


def _serialize_generic_topic(record: GenericTopicRecord) -> GenericTopicResponse:
    """把 generic topic 序列化为详情或生命周期响应结构。"""

    return GenericTopicResponse(
        slug=record.slug,
        relative_path=record.relative_path,
        directory_name=record.directory_name,
        name=record.name,
        description=record.description,
        topic_type=record.topic_type,
        company_id=record.company_id,
        status=record.status,
        source=record.source,
        source_channel=record.source_channel,
        actor_id=record.actor_id,
        created_at=record.created_at,
        updated_at=record.updated_at,
        tags=list(record.tags),
        metadata=dict(record.metadata),
        body=record.body,
    )


def _serialize_rule_topic_lifecycle(
    result: RuleTopicStatusMutationResult,
) -> RuleTopicLifecycleResponse:
    """把生命周期变更结果包装成统一响应模型。"""

    return RuleTopicLifecycleResponse(
        changed=result.changed,
        rule=_serialize_rule_topic(result.rule),
    )


def _serialize_generic_topic_lifecycle(
    result: GenericTopicStatusMutationResult,
) -> GenericTopicLifecycleResponse:
    """把 generic topic 生命周期变更结果包装成统一响应模型。"""

    return GenericTopicLifecycleResponse(
        changed=result.changed,
        topic=_serialize_generic_topic(result.topic),
    )


def _serialize_rule_topic_mutation(
    result: RuleTopicMutationResult,
) -> RuleTopicMutationResponse:
    """把 create/update helper 结果映射成统一管理面响应结构。"""

    return RuleTopicMutationResponse(
        created=result.created,
        updated=result.updated,
        rule=_serialize_rule_topic(result.rule),
    )


def _serialize_generic_topic_mutation(
    result: GenericTopicMutationResult,
) -> GenericTopicMutationResponse:
    """把 generic topic create/update 结果映射成统一响应。"""

    return GenericTopicMutationResponse(
        created=result.created,
        updated=result.updated,
        topic=_serialize_generic_topic(result.topic),
    )


def _write_rule_topic(
    scope: MemoryScope,
    *,
    request: RuleTopicMutationRequest,
    auth_context: AuthContext,
    slug: str | None,
) -> RuleTopicMutationResult:
    """把路由层 request 映射到 rule helper，并统一处理文件级失败。"""

    try:
        if slug is None:
            return create_rule_topic(
                scope,
                counterparty_name=request.counterparty_name,
                industry_type=request.industry_type,
                pcg_code=request.pcg_code,
                reasoning=request.reasoning,
                actor_id=auth_context.actor_id,
                source_channel=auth_context.channel.value,
                confidence=request.confidence,
                apply_to_future=request.apply_to_future,
            )
        return update_rule_topic(
            scope,
            slug=slug,
            counterparty_name=request.counterparty_name,
            industry_type=request.industry_type,
            pcg_code=request.pcg_code,
            reasoning=request.reasoning,
            actor_id=auth_context.actor_id,
            source_channel=auth_context.channel.value,
            confidence=request.confidence,
            apply_to_future=request.apply_to_future,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="rule topic not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _write_generic_topic(
    scope: MemoryScope,
    *,
    request: GenericTopicMutationRequest,
    auth_context: AuthContext,
    directory_name: str | None,
    slug: str | None,
) -> GenericTopicMutationResult:
    """把路由层 request 映射到 generic topic helper。"""

    try:
        if directory_name is None or slug is None:
            return create_generic_topic(
                scope,
                topic_type=request.topic_type,
                name=request.name,
                description=request.description,
                body=request.body,
                tags=request.tags,
                metadata=dict(request.metadata),
                actor_id=auth_context.actor_id,
                source_channel=auth_context.channel.value,
                slug=request.slug,
            )
        return update_generic_topic(
            scope,
            directory_name=directory_name,
            slug=slug,
            topic_type=request.topic_type,
            name=request.name,
            description=request.description,
            body=request.body,
            tags=request.tags,
            metadata=dict(request.metadata),
            actor_id=auth_context.actor_id,
            source_channel=auth_context.channel.value,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="generic topic not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
