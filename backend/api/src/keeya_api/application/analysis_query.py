"""Controlled NL2SQL query application facade.

本文件保留既有 public import surface；语义解析、SQL 护栏、解释与 telemetry
已拆到 `analysis_query_*.py` 模块，避免继续把 NL2SQL 职责堆在单文件里。
"""

from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter

from pydantic import Field

from keeya_api.application.analysis_query_checker import (
    evaluate_analysis_query_checker_response,
)
from keeya_api.application.analysis_query_result_explainer import (
    build_follow_up_question,
    build_interpretation,
    normalize_requested_visualization,
    resolve_visualization,
)
from keeya_api.application.analysis_query_semantic_layer import (
    AnalysisQueryIntent,
    normalize_analysis_query_question,
    resolve_analysis_query_intent,
)
from keeya_api.application.analysis_query_sql_builder import (
    apply_sql_guardrail,
    build_sql_for_intent,
    hash_sql,
)
from keeya_api.application.analysis_query_telemetry import (
    insert_analysis_query_log,
    record_analysis_query_intent,
)
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.analysis_query_store import AnalysisQueryStore
from keeya_api.infra.analysis_query_task_store import (
    AnalysisQueryCheckerResult,
    AnalysisQueryTaskJobRecord,
    AnalysisQueryTaskReplayPayload,
    AnalysisQueryTaskSubmission,
    create_analysis_query_task_submission,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.base import StrictContractModel
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    SourceChannel,
)

PROMPT_VERSION = "t6_nl2sql_v1"
SEMANTIC_VERSION = "nl2sql_semantic_v1"
QUESTION_LOG_MAX_LENGTH = 1000
COMPANY_WIDE_ANALYSIS_ROLES = frozenset({AppRole.OWNER, AppRole.FINANCE})
SELF_ONLY_DENIAL_MESSAGE = "当前账号只能查询本人提交或与本人相关的数据，不能查询公司全量数据。"


class AnalysisQueryRequest(StrictContractModel):
    question: str = Field(min_length=1)
    sql_draft: str | None = None
    visualization: str = "auto"
    period_from: str | None = None
    period_to: str | None = None
    gold_label: str | None = None


class AnalysisQueryResponse(StrictContractModel):
    status: str
    question_normalized: str
    sql_generated: str | None = None
    sql_executed: str | None = None
    sql_hash: str
    result_data: list[dict[str, object]] = Field(default_factory=list)
    row_count: int = 0
    interpretation: str | None = None
    visualization: dict[str, object] = Field(default_factory=dict)
    canvas_view: str | None = None
    suggested_follow_up_question: str | None = None
    guardrail_status: str
    guardrail_flags: list[str] = Field(default_factory=list)
    execution_status: str
    error_category: str | None = None
    error_message: str | None = None
    query_intent: str
    business_trustworthy: bool = False
    meta: dict[str, object] = Field(default_factory=dict)


class AnalysisQueryLogDetailResponse(StrictContractModel):
    id: str
    company_id: str
    actor_id: str
    role: str
    channel: str
    question_raw: str
    question_normalized: str
    query_intent: str
    sql_generated: str | None = None
    sql_executed: str | None = None
    sql_hash: str
    guardrail_status: str
    guardrail_flags: list[str] = Field(default_factory=list)
    execution_status: str
    error_category: str | None = None
    error_message: str | None = None
    row_count: int
    latency_ms: int
    prompt_version: str
    semantic_version: str
    created_at: str


@dataclass(frozen=True, slots=True)
class _AnalysisQueryScopeDecision:
    allowed: bool
    effective_scope: str
    apply_self_scope: bool
    error_category: str | None = None
    error_message: str | None = None


def create_analysis_query_submission(
    *,
    request: AnalysisQueryRequest,
    auth_context: AuthContext,
) -> AnalysisQueryTaskSubmission:
    # 中文注释：异步任务入口只写统一 jobs envelope，不执行 SQL，也不读取
    # 前端缓存文本；worker 后续只能从持久化 payload 重放请求。
    if "analysis.query" not in set(auth_context.allowed_actions):
        raise PermissionError("analysis_query_not_allowed")
    source_channel = _source_channel_from_auth_context(auth_context)
    normalized_question = normalize_analysis_query_question(request.question)
    return create_analysis_query_task_submission(
        company_id=auth_context.company_id,
        initiator_id=auth_context.actor_id,
        source_channel=source_channel,
        question=request.question,
        normalized_question_hash=build_normalized_question_hash(normalized_question),
        sql_draft=request.sql_draft,
        visualization=request.visualization,
        period_from=request.period_from,
        period_to=request.period_to,
        accepted_message="analysis query accepted",
    )


def build_normalized_question_hash(normalized_question: str) -> str:
    if not normalized_question:
        raise ValueError("analysis query question is required")
    return hash_sql(normalized_question)


def analysis_query_request_from_replay_payload(
    payload: AnalysisQueryTaskReplayPayload,
) -> AnalysisQueryRequest:
    # 中文注释：worker 重放只使用 job 创建时保存的 versioned envelope；
    # latest_message 和通知摘要不参与业务输入，避免把 UI 文案误当查询条件。
    return AnalysisQueryRequest(
        question=payload.question,
        sql_draft=payload.sql_draft,
        visualization=payload.visualization,
        period_from=payload.period_from,
        period_to=payload.period_to,
    )


def build_analysis_query_worker_auth_context(job: AnalysisQueryTaskJobRecord) -> AuthContext:
    # 中文注释：worker 恢复最小授权上下文，且只允许 desktop/team_bot 来源；
    # 不支持的来源 fail closed，不能把 system/share 任务提升为可查询身份。
    if job.source_channel not in {SourceChannel.DESKTOP, SourceChannel.TEAM_BOT}:
        raise ValueError("analysis_query_unsupported_source_channel")
    channel = Channel(job.source_channel.value)
    request_source = (
        RequestSource.BOT_CARD
        if job.source_channel is SourceChannel.TEAM_BOT
        else RequestSource.PAGE_ACTION
    )
    return AuthContext(
        user_id=job.initiator_id,
        actor_id=job.initiator_id,
        actor_type=ActorType.USER,
        company_id=job.company_id,
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=channel,
        session_id=parse_session_identifier(
            f"worker:{channel.value}:{job.initiator_id}",
            channel,
        ),
        request_source=request_source,
        share_scope=None,
    )


def evaluate_analysis_query_checker(
    response: AnalysisQueryResponse,
) -> AnalysisQueryCheckerResult:
    return evaluate_analysis_query_checker_response(response)


class AnalysisQueryService:
    """NL2SQL 受控查询应用服务 facade。

    该服务编排语义层、SQL 护栏、只读执行、解释和审计。成功响应只代表查询执行
    和日志落库成功，不代表财务结果已被 checker/verifier 证明为正式业务结论。
    """

    def __init__(self, store: AnalysisQueryStore | None = None) -> None:
        self._store = store or AnalysisQueryStore()

    def get_log_detail(
        self,
        *,
        company_id: str,
        query_id: str,
    ) -> AnalysisQueryLogDetailResponse | None:
        payload = self._store.get_log_detail(company_id=company_id, query_id=query_id)
        return None if payload is None else AnalysisQueryLogDetailResponse.model_validate(payload)

    def execute(
        self,
        request: AnalysisQueryRequest,
        *,
        auth_context: AuthContext,
    ) -> AnalysisQueryResponse:
        started_at = perf_counter()
        question_raw = _truncate_for_audit(request.question)
        intent = resolve_analysis_query_intent(
            request.question,
            sql_draft=request.sql_draft,
            period_from=request.period_from,
            period_to=request.period_to,
        )
        record_analysis_query_intent(
            auth_context=auth_context,
            raw_query=question_raw,
            intent_label=intent.query_intent,
            gold_label=request.gold_label,
        )
        if "analysis.query" not in set(auth_context.allowed_actions):
            return self._reject_and_log(
                auth_context=auth_context,
                question_raw=question_raw,
                question_normalized=intent.question_normalized,
                query_intent=intent.query_intent,
                sql_generated=None,
                sql_hash=hash_sql(""),
                guardrail_flags=("permission_denied",),
                error_category="analysis_query_not_allowed",
                latency_ms=_elapsed_ms(started_at),
            )

        if intent.error_category is not None:
            return self._reject_and_log(
                auth_context=auth_context,
                question_raw=question_raw,
                question_normalized=intent.question_normalized,
                query_intent=intent.query_intent,
                sql_generated=None,
                sql_hash=hash_sql(""),
                guardrail_flags=(intent.error_category or "unsupported_intent",),
                error_category=intent.error_category or "unsupported_intent",
                error_message=intent.error_message,
                latency_ms=_elapsed_ms(started_at),
            )

        scope_decision = _resolve_analysis_query_scope(intent=intent, auth_context=auth_context)
        if not scope_decision.allowed:
            scope_error_category = (
                scope_decision.error_category or "analysis_query_scope_not_allowed"
            )
            return self._reject_and_log(
                auth_context=auth_context,
                question_raw=question_raw,
                question_normalized=intent.question_normalized,
                query_intent=intent.query_intent,
                sql_generated=None,
                sql_hash=hash_sql(""),
                guardrail_flags=(scope_error_category,),
                error_category=scope_error_category,
                error_message=scope_decision.error_message,
                latency_ms=_elapsed_ms(started_at),
                effective_query_scope=scope_decision.effective_scope,
            )

        sql_generated = build_sql_for_intent(
            intent,
            apply_self_scope=scope_decision.apply_self_scope,
        )
        sql_hash = hash_sql(sql_generated or "")
        if sql_generated is None:
            return self._reject_and_log(
                auth_context=auth_context,
                question_raw=question_raw,
                question_normalized=intent.question_normalized,
                query_intent=intent.query_intent,
                sql_generated=None,
                sql_hash=sql_hash,
                guardrail_flags=("unsupported_intent",),
                error_category="unsupported_intent",
                error_message="unsupported_intent",
                latency_ms=_elapsed_ms(started_at),
                effective_query_scope=scope_decision.effective_scope,
            )

        guardrail = apply_sql_guardrail(sql_generated)
        if not guardrail.allowed:
            return self._reject_and_log(
                auth_context=auth_context,
                question_raw=question_raw,
                question_normalized=intent.question_normalized,
                query_intent=intent.query_intent,
                sql_generated=sql_generated,
                sql_hash=guardrail.sql_hash,
                guardrail_flags=guardrail.guardrail_flags,
                error_category=guardrail.error_category or "guardrail_rejected",
                error_message=guardrail.error_message,
                latency_ms=_elapsed_ms(started_at),
                effective_query_scope=scope_decision.effective_scope,
            )

        try:
            result_data = self._store.execute_readonly_query(
                sql=str(guardrail.sql_executed),
                parameters={
                    "company_id": auth_context.company_id,
                    "actor_id": auth_context.actor_id,
                },
            )
        except Exception:
            latency_ms = _elapsed_ms(started_at)
            response = self._build_response(
                status="error",
                question_normalized=intent.question_normalized,
                query_intent=intent.query_intent,
                sql_generated=sql_generated,
                sql_executed=guardrail.sql_executed,
                sql_hash=guardrail.sql_hash,
                guardrail_status="allowed",
                guardrail_flags=guardrail.guardrail_flags,
                execution_status="failed",
                error_category="query_execution_failed",
                error_message="query_execution_failed",
                latency_ms=latency_ms,
                requested_visualization=request.visualization,
                effective_query_scope=scope_decision.effective_scope,
            )
            return self._insert_log_or_error_response(
                response=response,
                auth_context=auth_context,
                question_raw=question_raw,
                latency_ms=latency_ms,
            )

        latency_ms = _elapsed_ms(started_at)
        response = self._build_response(
            status="success",
            question_normalized=intent.question_normalized,
            query_intent=intent.query_intent,
            sql_generated=sql_generated,
            sql_executed=guardrail.sql_executed,
            sql_hash=guardrail.sql_hash,
            result_data=result_data,
            row_count=len(result_data),
            guardrail_status="allowed",
            guardrail_flags=guardrail.guardrail_flags,
            execution_status="succeeded",
            latency_ms=latency_ms,
            requested_visualization=request.visualization,
            effective_query_scope=scope_decision.effective_scope,
        )
        return self._insert_log_or_error_response(
            response=response,
            auth_context=auth_context,
            question_raw=question_raw,
            latency_ms=latency_ms,
        )

    def _reject_and_log(
        self,
        *,
        auth_context: AuthContext,
        question_raw: str,
        question_normalized: str,
        query_intent: str,
        sql_generated: str | None,
        sql_hash: str,
        guardrail_flags: tuple[str, ...],
        error_category: str,
        latency_ms: int,
        error_message: str | None = None,
        effective_query_scope: str = "company",
    ) -> AnalysisQueryResponse:
        response = self._build_response(
            status="rejected",
            question_normalized=question_normalized,
            query_intent=query_intent,
            sql_generated=sql_generated,
            sql_executed=None,
            sql_hash=sql_hash,
            guardrail_status="rejected",
            guardrail_flags=guardrail_flags,
            execution_status="not_executed",
            error_category=error_category,
            error_message=error_message or error_category,
            latency_ms=latency_ms,
            requested_visualization="auto",
            effective_query_scope=effective_query_scope,
        )
        return self._insert_log_or_error_response(
            response=response,
            auth_context=auth_context,
            question_raw=question_raw,
            latency_ms=latency_ms,
        )

    def _insert_log_or_error_response(
        self,
        *,
        response: AnalysisQueryResponse,
        auth_context: AuthContext,
        question_raw: str,
        latency_ms: int,
    ) -> AnalysisQueryResponse:
        try:
            insert_analysis_query_log(
                store=self._store,
                auth_context=auth_context,
                question_raw=question_raw,
                question_normalized=response.question_normalized,
                query_intent=response.query_intent,
                sql_generated=response.sql_generated,
                sql_executed=response.sql_executed,
                sql_hash=response.sql_hash,
                guardrail_status=response.guardrail_status,
                guardrail_flags=tuple(response.guardrail_flags),
                execution_status=response.execution_status,
                error_category=response.error_category,
                error_message=response.error_message,
                row_count=response.row_count,
                latency_ms=latency_ms,
                prompt_version=PROMPT_VERSION,
                semantic_version=SEMANTIC_VERSION,
            )
            return response
        except Exception:
            # 中文注释：无审计不成功。即便 SQL 已执行，只要日志没落库，
            # 调用方就不能拿到 success，避免高风险查询不可追溯。
            return self._build_response(
                status="error",
                question_normalized=response.question_normalized,
                query_intent=response.query_intent,
                sql_generated=response.sql_generated,
                sql_executed=response.sql_executed,
                sql_hash=response.sql_hash,
                result_data=response.result_data,
                row_count=response.row_count,
                guardrail_status=response.guardrail_status,
                guardrail_flags=tuple(response.guardrail_flags),
                execution_status=response.execution_status,
                error_category="log_persistence_failed",
                error_message="log_persistence_failed",
                latency_ms=latency_ms,
                requested_visualization="auto",
                effective_query_scope=str(response.meta.get("effective_query_scope") or "company"),
            )

    def _build_response(
        self,
        *,
        status: str,
        question_normalized: str,
        query_intent: str,
        sql_generated: str | None,
        sql_executed: str | None,
        sql_hash: str,
        guardrail_status: str,
        guardrail_flags: tuple[str, ...],
        execution_status: str,
        latency_ms: int,
        result_data: list[dict[str, object]] | None = None,
        row_count: int = 0,
        error_category: str | None = None,
        error_message: str | None = None,
        requested_visualization: str = "auto",
        effective_query_scope: str = "company",
    ) -> AnalysisQueryResponse:
        rows = result_data or []
        normalized_visualization = normalize_requested_visualization(requested_visualization)
        return AnalysisQueryResponse(
            status=status,
            question_normalized=question_normalized,
            sql_generated=sql_generated,
            sql_executed=sql_executed,
            sql_hash=sql_hash,
            result_data=rows,
            row_count=row_count,
            interpretation=build_interpretation(
                status=status,
                row_count=row_count,
                query_intent=query_intent,
                error_message=error_message,
                rows=rows,
            ),
            visualization=resolve_visualization(
                requested_visualization=normalized_visualization,
                rows=rows,
            ),
            canvas_view="chart" if status == "success" else "none",
            suggested_follow_up_question=build_follow_up_question(
                status=status,
                row_count=row_count,
                query_intent=query_intent,
            ),
            guardrail_status=guardrail_status,
            guardrail_flags=list(guardrail_flags),
            execution_status=execution_status,
            error_category=error_category,
            error_message=error_message,
            query_intent=query_intent,
            business_trustworthy=False,
            meta={
                "prompt_version": PROMPT_VERSION,
                "semantic_version": SEMANTIC_VERSION,
                "latency_ms": latency_ms,
                "trust_boundary": "controlled_readonly_query_executed_only",
                "requested_visualization": normalized_visualization,
                "effective_query_scope": effective_query_scope,
            },
        )


def _source_channel_from_auth_context(auth_context: AuthContext) -> SourceChannel:
    try:
        source_channel = SourceChannel(auth_context.channel.value)
    except ValueError as exc:
        raise ValueError("analysis_query_unsupported_source_channel") from exc
    if source_channel not in {SourceChannel.DESKTOP, SourceChannel.TEAM_BOT}:
        raise ValueError("analysis_query_unsupported_source_channel")
    return source_channel


def _truncate_for_audit(question: str) -> str:
    normalized = question.strip()
    if len(normalized) <= QUESTION_LOG_MAX_LENGTH:
        return normalized
    return normalized[:QUESTION_LOG_MAX_LENGTH]


def _resolve_analysis_query_scope(
    *,
    intent: AnalysisQueryIntent,
    auth_context: AuthContext,
) -> _AnalysisQueryScopeDecision:
    """把自然语言主语和角色权限合并成最终查询范围。"""

    if (
        auth_context.role in COMPANY_WIDE_ANALYSIS_ROLES
        and auth_context.data_scope is DataScope.COMPANY_ALL
    ):
        if intent.subject_scope == "self" and intent.self_scope_supported:
            return _AnalysisQueryScopeDecision(
                allowed=True,
                effective_scope="self",
                apply_self_scope=True,
            )
        return _AnalysisQueryScopeDecision(
            allowed=True,
            effective_scope="company",
            apply_self_scope=False,
        )

    if auth_context.data_scope is DataScope.SELF_ONLY:
        if intent.self_scope_supported and intent.subject_scope == "self":
            return _AnalysisQueryScopeDecision(
                allowed=True,
                effective_scope="self",
                apply_self_scope=True,
            )
        return _AnalysisQueryScopeDecision(
            allowed=False,
            effective_scope="self",
            apply_self_scope=False,
            error_category="analysis_query_scope_not_allowed",
            error_message=SELF_ONLY_DENIAL_MESSAGE,
        )

    return _AnalysisQueryScopeDecision(
        allowed=False,
        effective_scope="none",
        apply_self_scope=False,
        error_category="analysis_query_scope_not_allowed",
        error_message=SELF_ONLY_DENIAL_MESSAGE,
    )


def _elapsed_ms(started_at: float) -> int:
    return max(0, int((perf_counter() - started_at) * 1000))
