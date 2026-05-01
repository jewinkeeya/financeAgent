from __future__ import annotations

from calendar import monthrange
from collections.abc import Mapping
from datetime import date

from fastapi import HTTPException

from keeya_api.application.reporting import ReportingError, generate_report_artifact
from keeya_api.auth.policy import normalize_role, parse_session_identifier
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ReportGenerateRequestContract
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from keeya_skills.context import SkillContext


def build_generate_report_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    request = _build_generate_report_request(arguments)
    auth_context = _build_skill_auth_context(context)
    try:
        response = generate_report_artifact(
            auth_context=auth_context,
            request=request,
        )
    except ReportingError as exc:
        return {
            "result_status": "error",
            "message": exc.detail,
            "error_code": exc.detail,
            "context": context.snapshot(),
            "requested_arguments": dict(arguments),
        }
    except HTTPException as exc:
        return {
            "result_status": "error",
            "message": str(exc.detail),
            "error_code": str(exc.detail),
            "context": context.snapshot(),
            "requested_arguments": dict(arguments),
        }
    return {
        "result_status": "ok",
        **response.model_dump(mode="json"),
        "context": context.snapshot(),
        "requested_arguments": dict(arguments),
    }


def _build_generate_report_request(
    arguments: Mapping[str, object],
) -> ReportGenerateRequestContract:
    normalized = dict(arguments)
    if "period" in normalized and (
        "period_from" not in normalized or "period_to" not in normalized
    ):
        period_from, period_to = _resolve_period_alias(str(normalized["period"]))
        normalized["period_from"] = period_from
        normalized["period_to"] = period_to
    normalized.pop("period", None)
    if ("period_from" in normalized) ^ ("period_to" in normalized):
        #         # skill 层允许“两个都不传”，让 reporting service 走“最近一个完整月”默认逻辑；
        # 但不允许只传单边日期，否则后端会在 period 校验阶段无法确定闭区间，必须提前拦截。
        raise HTTPException(status_code=422, detail="period_range_required")
    normalized.setdefault("requested_template", "auto")
    # 不传 `export_format` 时按后端默认回退到 pdf，避免 skill 调用方必须每次显式传参。
    normalized.setdefault("export_format", "pdf")
    normalized.setdefault("report_family", "operating")
    normalized.setdefault("strict_mode", False)
    return ReportGenerateRequestContract.model_validate(normalized)


def _build_skill_auth_context(context: SkillContext) -> AuthContext:
    role = _resolve_context_role(context.role)
    if role not in {AppRole.OWNER, AppRole.FINANCE}:
        raise HTTPException(status_code=403, detail="report.generate_not_allowed")

    session_channel = Channel(context.channel)
    narrowed_actions = _intersect_report_allowed_actions(
        ["report.generate", "report.export"],
        context.metadata.get("allowed_actions"),
    )
    return AuthContext(
        user_id=f"skill-{role.value}",
        actor_id=f"skill-{role.value}",
        actor_type=ActorType.USER,
        company_id=context.company_id,
        role=role,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=narrowed_actions,
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=session_channel,
        session_id=parse_session_identifier(
            f"skill:{session_channel.value}:{role.value}",
            session_channel,
        ),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _intersect_report_allowed_actions(
    hardcoded_actions: list[str],
    metadata_actions: object,
) -> list[str]:
    if not isinstance(metadata_actions, list) or not metadata_actions:
        return list(hardcoded_actions)
    upstream_set = {
        str(action)
        for action in metadata_actions
        if isinstance(action, str) and action.strip()
    }
    if not upstream_set:
        return list(hardcoded_actions)
    narrowed = [action for action in hardcoded_actions if action in upstream_set]
    if not narrowed:
        return ["task.view_self"]
    return narrowed


def _resolve_context_role(raw_role: str) -> AppRole:
    role_alias = raw_role
    if raw_role == "finance":
        role_alias = "finance"
    elif raw_role == "owner":
        role_alias = "owner"
    elif raw_role == "employee":
        role_alias = "employee"
    return normalize_role(role_alias)


def _resolve_period_alias(raw_period: str) -> tuple[str, str]:
    if len(raw_period) == 7 and raw_period[4] == "-" and raw_period[5:7].isdigit():
        year = int(raw_period[:4])
        month = int(raw_period[5:7])
        last_day = monthrange(year, month)[1]
        return date(year, month, 1).isoformat(), date(year, month, last_day).isoformat()
    if len(raw_period) == 4 and raw_period.isdigit():
        year = int(raw_period)
        return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat()
    if len(raw_period) == 7 and raw_period[4:6] == "-Q":
        year = int(raw_period[:4])
        quarter = int(raw_period[6])
        month = (quarter - 1) * 3 + 1
        last_month = month + 2
        last_day = monthrange(year, last_month)[1]
        return date(year, month, 1).isoformat(), date(year, last_month, last_day).isoformat()
    raise HTTPException(status_code=422, detail="unsupported_period_alias")
