from __future__ import annotations

from keeya_api.application.classification_task_scheduler import (
    CLASSIFICATION_SOURCE_PREFIX,
    RECONCILIATION_ACTIVE_PREFIX,
    RECONCILIATION_SOURCE_PREFIX,
    REQUEST_SOURCE_BY_SOURCE_CHANNEL,
    parse_len_prefixed_scope,
    parse_len_prefixed_value,
)
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.classification_task_store import (
    CLASSIFICATION_JOB_TYPE,
    ClassificationTaskJobRecord,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import MatchInvoiceRequestContract, RunClassificationRequestContract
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


def classification_request_from_job(
    job: ClassificationTaskJobRecord,
) -> RunClassificationRequestContract:
    if job.dedupe_key.startswith(CLASSIFICATION_SOURCE_PREFIX):
        return _classification_source_request_from_dedupe(
            company_id=job.company_id,
            dedupe_key=job.dedupe_key,
        )

    parts = job.dedupe_key.split(":")
    if (
        len(parts) != 6
        or parts[0] != "classification"
        or parts[1] != "v1"
        or parts[2] != "p"
        or parts[5] != "active"
    ):
        raise ValueError(f"invalid classification dedupe key: {job.dedupe_key}")
    # worker 只信任 jobs row 中的 company_id 与可逆 dedupe scope。
    # API request body 不再参与重放，避免外部 payload 覆盖公司域。
    return RunClassificationRequestContract(
        company_id=job.company_id,
        period_from=parts[3],
        period_to=parts[4],
    )


def reconciliation_request_from_job(
    job: ClassificationTaskJobRecord,
) -> MatchInvoiceRequestContract:
    dedupe_key = job.dedupe_key
    if dedupe_key.startswith(RECONCILIATION_SOURCE_PREFIX):
        return _reconciliation_source_request_from_dedupe(
            company_id=job.company_id,
            dedupe_key=dedupe_key,
        )
    if dedupe_key == "reconciliation:v1:b:active":
        return MatchInvoiceRequestContract(company_id=job.company_id, batch_mode=True)
    if not dedupe_key.startswith(RECONCILIATION_ACTIVE_PREFIX) or not dedupe_key.endswith(
        ":active"
    ):
        raise ValueError(f"invalid reconciliation dedupe key: {dedupe_key}")
    scope_payload = dedupe_key[len(RECONCILIATION_ACTIVE_PREFIX) : -len(":active")]
    scope_kind, scope_value = parse_len_prefixed_scope(scope_payload, dedupe_key=dedupe_key)
    if scope_kind == "a":
        return MatchInvoiceRequestContract(
            company_id=job.company_id,
            approval_ticket_id=scope_value,
            batch_mode=False,
        )
    if scope_kind == "t":
        return MatchInvoiceRequestContract(
            company_id=job.company_id,
            transaction_id=scope_value,
            batch_mode=False,
        )
    raise ValueError(f"invalid reconciliation dedupe key: {dedupe_key}")


def build_worker_auth_context(job: ClassificationTaskJobRecord) -> AuthContext:
    action = (
        "classification.run"
        if job.job_type == CLASSIFICATION_JOB_TYPE
        else "reconciliation.run"
    )
    if job.source_channel is SourceChannel.SYSTEM:
        channel = Channel.SYSTEM
        return AuthContext(
            user_id=None,
            actor_id=job.initiator_id,
            actor_type=ActorType.SYSTEM,
            company_id=job.company_id,
            role=AppRole.SYSTEM,
            data_scope=DataScope.SYSTEM_SCOPE,
            allowed_actions=[action],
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
        allowed_actions=[action],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=channel,
        session_id=parse_session_identifier(
            f"worker:{channel.value}:{job.initiator_id}",
            channel,
        ),
        request_source=REQUEST_SOURCE_BY_SOURCE_CHANNEL[job.source_channel],
        share_scope=None,
    )


def _classification_source_request_from_dedupe(
    *,
    company_id: str,
    dedupe_key: str,
) -> RunClassificationRequestContract:
    # source-intake key 只为 PRD09 内部幂等和追溯携带 source_file_id。
    # worker 重放仍返回现有 RunClassificationRequestContract，不扩展共享契约。
    if not dedupe_key.endswith(":active"):
        raise ValueError(f"invalid classification dedupe key: {dedupe_key}")
    payload = dedupe_key[len(CLASSIFICATION_SOURCE_PREFIX) : -len(":active")]
    _source_file_id, remainder = parse_len_prefixed_value(payload, dedupe_key=dedupe_key)
    if not remainder.startswith(":p:"):
        raise ValueError(f"invalid classification dedupe key: {dedupe_key}")
    period_parts = remainder[len(":p:") :].split(":")
    if len(period_parts) != 2:
        raise ValueError(f"invalid classification dedupe key: {dedupe_key}")
    return RunClassificationRequestContract(
        company_id=company_id,
        period_from=period_parts[0],
        period_to=period_parts[1],
    )


def _reconciliation_source_request_from_dedupe(
    *,
    company_id: str,
    dedupe_key: str,
) -> MatchInvoiceRequestContract:
    # source 级 reconciliation job 只表达“某个已确认来源触发 batch 重评估”。
    # 解析时必须要求 batch 后缀，避免把非法 source key 放宽成其他 scope。
    if not dedupe_key.endswith(":b:active"):
        raise ValueError(f"invalid reconciliation dedupe key: {dedupe_key}")
    payload = dedupe_key[len(RECONCILIATION_SOURCE_PREFIX) : -len(":b:active")]
    _source_file_id, remainder = parse_len_prefixed_value(payload, dedupe_key=dedupe_key)
    if remainder != "":
        raise ValueError(f"invalid reconciliation dedupe key: {dedupe_key}")
    return MatchInvoiceRequestContract(company_id=company_id, batch_mode=True)
