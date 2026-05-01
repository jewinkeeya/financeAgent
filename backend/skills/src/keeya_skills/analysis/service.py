from __future__ import annotations

from collections.abc import Mapping

from fastapi import HTTPException

from keeya_api.application.analysis_query import AnalysisQueryRequest, AnalysisQueryService
from keeya_api.auth.policy import build_role_policy, normalize_role, parse_session_identifier
from keeya_contracts.auth import AuthContext
from keeya_domain import ActorType, Channel, RequestSource
from keeya_skills.context import SkillContext


def build_nl_query_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """执行 analysis.nl_query 的最小受控只读查询链路。

    skill 层只做 Tool runtime 适配，把轻量 `SkillContext` 转成正式
    `AuthContext` 后交给 API application service。SQL 护栏、company scope 注入和
    日志落库都在 service 层完成，避免函数入口堆叠高风险业务逻辑。
    """

    try:
        request = _build_analysis_query_request(arguments)
        response = AnalysisQueryService().execute(
            request,
            auth_context=_build_skill_auth_context(context),
        )
    except HTTPException as exc:
        return {
            "status": "error",
            "error_category": str(exc.detail),
            "message": str(exc.detail),
            "context": context.snapshot(),
            "requested_arguments": dict(arguments),
        }
    return {
        **response.model_dump(mode="json"),
        "context": context.snapshot(),
        "requested_arguments": dict(arguments),
    }


def _build_analysis_query_request(arguments: Mapping[str, object]) -> AnalysisQueryRequest:
    question = arguments.get("question")
    if not isinstance(question, str) or not question.strip():
        raise HTTPException(status_code=422, detail="analysis_question_required")
    normalized: dict[str, object] = {"question": question}
    for optional_key in ("sql_draft", "visualization", "period_from", "period_to"):
        optional_value = arguments.get(optional_key)
        if isinstance(optional_value, str) and optional_value.strip():
            normalized[optional_key] = optional_value
    return AnalysisQueryRequest.model_validate(normalized)


def _build_skill_auth_context(context: SkillContext) -> AuthContext:
    role = normalize_role(context.role)
    policy = build_role_policy(role, share_scope=None)
    channel = Channel(context.channel)
    narrowed_actions = _intersect_allowed_actions(
        policy.allowed_actions,
        context.metadata.get("allowed_actions"),
    )
    return AuthContext(
        user_id=f"skill-{role.value}",
        actor_id=f"skill-{role.value}",
        actor_type=ActorType.USER,
        company_id=context.company_id,
        role=role,
        data_scope=policy.data_scope,
        allowed_actions=narrowed_actions,
        llm_view_scope=policy.llm_view_scope,
        masking_policy=policy.masking_policy,
        channel=channel,
        session_id=parse_session_identifier(
            f"skill:{channel.value}:{role.value}",
            channel,
        ),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )


def _intersect_allowed_actions(
    policy_actions: list[str],
    metadata_actions: object,
) -> list[str]:
    """将上游 runtime 传入的窄化 allowed_actions 与角色策略取交集。

    若上游未传入窄化动作（metadata_actions 为空/非列表），
    则沿用角色策略的完整权限作为默认值。
    """
    if not isinstance(metadata_actions, list) or not metadata_actions:
        return list(policy_actions)
    upstream_set = {
        str(action)
        for action in metadata_actions
        if isinstance(action, str) and action.strip()
    }
    if not upstream_set:
        return list(policy_actions)
    return [action for action in policy_actions if action in upstream_set]
