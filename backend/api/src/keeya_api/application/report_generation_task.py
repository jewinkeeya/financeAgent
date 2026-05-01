from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.report_task_store import (
    REPORT_GENERATION_BUSINESS_REF_TYPE,
    REPORT_GENERATION_JOB_TYPE,
    ReportGenerationTaskJobRecord,
    ReportGenerationTaskSubmission,
    create_report_generation_task_submission,
    parse_report_generation_dedupe_fields,
    parse_report_generation_source_version_from_dedupe,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ReportGenerateRequestContract, ReportGenerateResponseContract
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    SourceChannel,
    VerificationStatus,
)

REPORT_GENERATION_RESULT_REF_TYPE = "report_artifact"
REPORT_GENERATION_OPERATION = "generate_report"
_REQUEST_SOURCE_BY_SOURCE_CHANNEL = {
    SourceChannel.DESKTOP: RequestSource.PAGE_ACTION,
    SourceChannel.TEAM_BOT: RequestSource.BOT_CARD,
    SourceChannel.SHARE: RequestSource.WEBHOOK,
    SourceChannel.SYSTEM: RequestSource.SCHEDULER,
}


@dataclass(frozen=True, slots=True)
class ReportGenerationTaskEnvelope:
    job_id: str
    job_type: str
    business_ref_type: str
    business_ref_id: str
    request_source: RequestSource
    operation: str
    created_at: str
    occurred_at: str

    def to_metadata(self) -> dict[str, str]:
        return {
            "job_id": self.job_id,
            "job_type": self.job_type,
            "business_ref_type": self.business_ref_type,
            "business_ref_id": self.business_ref_id,
            "request_source": self.request_source.value,
            "operation": self.operation,
            "created_at": self.created_at,
            "occurred_at": self.occurred_at,
        }


def build_report_generation_task_envelope(
    *,
    company_id: str,
    request_source: str | RequestSource,
    request: ReportGenerateRequestContract,
    job_id: str | None = None,
    created_at: str | None = None,
    occurred_at: str | None = None,
) -> ReportGenerationTaskEnvelope:
    # 这个 envelope 继续服务既有同步 `/reports/generate` 兼容路径；
    # 本任务新增的异步闭环走 `create_report_generation_submission()` 写统一 jobs 表。
    # 两条入口都保留 `job_id + business_ref`，避免把 report_artifacts 本身误当任务记录。
    timestamp = occurred_at or created_at or _utc_now_isoformat()
    return ReportGenerationTaskEnvelope(
        job_id=job_id or str(uuid4()),
        job_type=REPORT_GENERATION_JOB_TYPE,
        business_ref_type=REPORT_GENERATION_BUSINESS_REF_TYPE,
        business_ref_id=build_report_generation_business_ref_id(
            company_id=company_id,
            request=request,
        ),
        request_source=RequestSource(request_source),
        operation=REPORT_GENERATION_OPERATION,
        created_at=created_at or timestamp,
        occurred_at=occurred_at or timestamp,
    )


def create_report_generation_submission(
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    request: ReportGenerateRequestContract,
) -> ReportGenerationTaskSubmission:
    # application facade 只做请求规范化与任务受理委托，不在这里手写 SQL。
    # source_version 由 infra store 在同一 DB 事务里根据 period 分类结果 fingerprint 计算；
    # 这样调用方不能通过 request body 覆盖数据版本，也不会把聊天文本当任务真相源。
    period_from = _require_report_period_value(request.period_from, field_name="period_from")
    period_to = _require_report_period_value(request.period_to, field_name="period_to")
    return create_report_generation_task_submission(
        company_id=company_id,
        initiator_id=initiator_id,
        source_channel=source_channel,
        report_type=_normalize_ref_value(request.report_type),
        export_format=_normalize_ref_value(request.export_format),
        report_family=_normalize_ref_value(request.report_family),
        requested_template=_normalize_optional_ref_value(request.requested_template),
        strict_mode=request.strict_mode,
        compare_previous=request.compare_previous,
        period_from=period_from,
        period_to=period_to,
        accepted_message="report generation accepted",
    )


def build_report_generation_business_ref_id(
    *,
    company_id: str,
    request: ReportGenerateRequestContract,
) -> str:
    # business ref 需要把期间、报表类型和报表家族全部编码进去，
    # 否则同一期间内的 `all/pnl/bilan` 或 `operating/statutory` 请求会在日志侧混淆。
    parts = [
        company_id,
        _normalize_ref_value(request.period_from),
        _normalize_ref_value(request.period_to),
        _normalize_ref_value(request.report_type),
        _normalize_ref_value(request.report_family),
        _normalize_ref_value(request.export_format),
    ]
    if request.compare_previous:
        # compare_previous=true 会改变生成语义（多一段前期对比计算），
        # 这里追加轻量标记，避免日志/审计里把“仅本期”与“含前期对比”混为同一业务锚点。
        parts.append("compare_previous")
    return ":".join(parts)


def report_generation_request_from_job(
    job: ReportGenerationTaskJobRecord,
) -> ReportGenerateRequestContract:
    # worker 重放请求时只解析 jobs 中持久化的 business_ref/dedupe，
    # 不能读取 latest_message、页面缓存或临时输出。完整请求语义放在 dedupe 中，
    # business_ref_id 只是 64 字符内的短引用，避免生产 schema 截断。
    fields = parse_report_generation_dedupe_fields(job.dedupe_key)
    if fields.company_id != job.company_id:
        raise ValueError(f"report_generation business_ref company mismatch for job_id={job.job_id}")
    return ReportGenerateRequestContract(
        report_type=fields.report_type,
        export_format=fields.export_format,
        requested_template=fields.requested_template,
        report_family=fields.report_family,
        strict_mode=fields.strict_mode,
        period_from=fields.period_from,
        period_to=fields.period_to,
        compare_previous=fields.compare_previous,
    )


def report_generation_source_version_from_job(job: ReportGenerationTaskJobRecord) -> str:
    return parse_report_generation_source_version_from_dedupe(job.dedupe_key)


def build_report_generation_worker_auth_context(
    job: ReportGenerationTaskJobRecord,
) -> AuthContext:
    # worker 以持久化 job 的 initiator/source_channel 恢复最小鉴权上下文。
    # system 任务不伪造成用户；desktop/team/share 任务则保留原 initiator，确保审计、
    # telemetry 与通知都能追溯到提交人。
    if job.source_channel is SourceChannel.SYSTEM:
        channel = Channel.SYSTEM
        return AuthContext(
            user_id=None,
            actor_id=job.initiator_id,
            actor_type=ActorType.SYSTEM,
            company_id=job.company_id,
            role=AppRole.SYSTEM,
            data_scope=DataScope.SYSTEM_SCOPE,
            allowed_actions=["reports.generate"],
            llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
            masking_policy=MaskingPolicy.NONE,
            channel=channel,
            session_id=parse_session_identifier(
                f"worker:{channel.value}:{job.initiator_id}",
                channel,
            ),
            request_source=RequestSource.SCHEDULER,
            share_scope=None,
        )

    channel = Channel(job.source_channel.value)
    return AuthContext(
        user_id=job.initiator_id,
        actor_id=job.initiator_id,
        actor_type=ActorType.USER,
        company_id=job.company_id,
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["reports.generate"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=channel,
        session_id=parse_session_identifier(
            f"worker:{channel.value}:{job.initiator_id}",
            channel,
        ),
        request_source=_REQUEST_SOURCE_BY_SOURCE_CHANNEL[job.source_channel],
        share_scope=None,
    )


def resolve_report_generation_verification_status(
    response: ReportGenerateResponseContract,
) -> VerificationStatus:
    # 正式可交付性仍然以 artifact 自身的 verification_status 为主；
    # response 级 warnings/errors 只是把同一轮结果摘要抬到外层，方便 API 使用方消费。
    artifact_statuses = [
        VerificationStatus(artifact.verification_status) for artifact in response.artifacts
    ]
    if response.errors or VerificationStatus.FAIL in artifact_statuses:
        return VerificationStatus.FAIL
    if response.warnings or VerificationStatus.WARN in artifact_statuses:
        return VerificationStatus.WARN
    return VerificationStatus.PASS


def extract_report_generation_reason_codes(
    response: ReportGenerateResponseContract,
) -> tuple[str, ...]:
    seen_codes: set[str] = set()
    ordered_codes: list[str] = []
    for issue in [
        *response.errors,
        *response.warnings,
        *[issue for artifact in response.artifacts for issue in artifact.errors],
        *[issue for artifact in response.artifacts for issue in artifact.warnings],
    ]:
        code = str(issue.code)
        if code in seen_codes:
            continue
        seen_codes.add(code)
        ordered_codes.append(code)
    return tuple(ordered_codes)


def resolve_report_generation_result_ref_id(
    response: ReportGenerateResponseContract,
) -> str | None:
    if not response.artifacts:
        return None
    artifact = response.artifacts[0]
    # 只有定稿 artifact 才是“已持久化业务结果”。
    # 预览态（is_finalized=False）不应该触发 business.result_persisted 事件。
    if not artifact.is_finalized:
        return None
    return artifact.id


def _utc_now_isoformat() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _normalize_ref_value(raw_value: str | None) -> str:
    if raw_value is None:
        return "missing"
    normalized = raw_value.strip()
    return normalized or "missing"


def _normalize_optional_ref_value(raw_value: str | None) -> str | None:
    if raw_value is None:
        return None
    normalized = raw_value.strip()
    return normalized or None


def _require_report_period_value(raw_value: str | None, *, field_name: str) -> str:
    if raw_value is None or not raw_value.strip():
        raise ValueError(f"{field_name} is required for report_generation task submission")
    return raw_value.strip()
