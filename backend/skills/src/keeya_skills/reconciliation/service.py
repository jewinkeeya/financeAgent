from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from keeya_api.application.copilot_chat_config import load_copilot_chat_provider_config
from keeya_api.application.copilot_chat_provider import (
    CopilotChatProviderError,
    build_copilot_chat_provider_from_config,
    get_copilot_chat_provider_config_error,
)
from keeya_api.auth.policy import build_role_policy, normalize_role, parse_session_identifier
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ManualClassificationUpsertRequestContract,
    MatchInvoiceRequestContract,
    RunClassificationRequestContract,
)
from keeya_domain import ActorType, AppRole, Channel, RequestSource
from keeya_skills.context import SkillContext

_SUCCESS_STATUS = "ok"
_ERROR_STATUS = "error"
_LLM_FALLBACK_SKIPPED_STATUS = "skipped"
_ROLE_ALIASES = {
    "finance": "finance",
    "owner": "owner",
    "employee": "employee",
}
logger = logging.getLogger(__name__)


def build_match_invoice_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """调用正式对账应用服务，并把响应转成 SkillResult payload。"""

    # 这层 adapter 只负责把 tool runtime 的轻量上下文转换成正式服务入参；
    # 真正的匹配算法、状态回写、telemetry 和 company guard 仍完全留在 API
    # application service，避免 skill runtime 复制第二套对账业务逻辑。
    try:
        auth_context = _build_skill_auth_context(context)
        request = _build_match_invoice_request(context, arguments)
        classification_app = _load_classification_app()
        response = classification_app.run_reconciliation_matching(
            auth_context=auth_context,
            request=request,
        )
    except Exception as exc:  # noqa: BLE001
        return _error_payload(context, arguments, exc)
    return _success_payload(context, arguments, response.model_dump(mode="json"))


def build_classification_batch_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """调用正式分类批处理服务，并把响应转成 SkillResult payload。"""

    # 分类批处理是 PRD09 的核心链路，adapter 不能自行分类或绕开“先对账后分类”；
    # 因此这里只做 contract 校验和 auth 组装，随后交给既有 run_classification_batch。
    try:
        auth_context = _build_skill_auth_context(context)
        request = _build_classification_request(context, arguments)
        classification_app = _load_classification_app()
        response = classification_app.run_classification_batch(
            auth_context=auth_context,
            request=request,
        )
    except Exception as exc:  # noqa: BLE001
        return _error_payload(context, arguments, exc)
    return _success_payload(context, arguments, response.model_dump(mode="json"))


def build_update_classification_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """调用正式人工分类修正服务，并把响应转成 SkillResult payload。"""

    # update_classification 的 transaction_id 是 tool adapter 参数，不属于
    # ManualClassificationUpsertRequestContract；这里先取出交易 ID，再用 contract
    # 校验 PCG、reasoning 和 apply_to_future，防止把 adapter 字段误传进正式契约。
    try:
        auth_context = _build_skill_auth_context(context)
        transaction_id, request = _build_manual_classification_request(context, arguments)
        classification_app = _load_classification_app()
        response = classification_app.upsert_manual_classification(
            auth_context=auth_context,
            transaction_id=transaction_id,
            request=request,
        )
    except Exception as exc:  # noqa: BLE001
        return _error_payload(context, arguments, exc)
    return _success_payload(context, arguments, response.model_dump(mode="json"))


def is_llm_fallback_mode(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> bool:
    """判断当前 classify_transactions 调用是否来自内部 LLM fallback。"""

    # API 分类服务的最后一层兜底也会 dispatch 同名 tool；如果这里继续回调
    # run_classification_batch，就会形成 classify -> fallback -> classify 的递归。
    # 因此只要任一来源标记为 llm_fallback，就必须在 functions.py 入口先短路。
    return (
        str(arguments.get("mode") or "") == "llm_fallback"
        or str(context.metadata.get("mode") or "") == "llm_fallback"
    )


def build_llm_fallback_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """执行 classify_transactions 的真实 provider fallback。

    中文注释：这里仍然保持“内部兜底分支”的窄边界。正常分类批处理继续走
    `run_classification_batch`；只有 API 分类服务明确以 `mode=llm_fallback`
    调到这个 adapter 时，才允许走模型建议，并且输出仍必须是受控 JSON。
    """

    transaction = _mapping_arg(arguments, "transaction")
    candidate_categories = _sequence_of_mappings(arguments.get("candidate_pcg_categories"))
    if transaction is None or not candidate_categories:
        return _llm_fallback_skipped_payload(
            context,
            arguments,
            error_code="llm_fallback_invalid_arguments",
            message="LLM fallback requires transaction and candidate_pcg_categories.",
        )

    provider_config = load_copilot_chat_provider_config()
    provider = build_copilot_chat_provider_from_config(provider_config)
    if provider is None:
        return _llm_fallback_skipped_payload(
            context,
            arguments,
            error_code=(
                get_copilot_chat_provider_config_error(provider_config)
                or "llm_fallback_runtime_unavailable"
            ),
            message="LLM fallback provider is unavailable.",
        )

    try:
        generated_reply = provider.generate_reply(
            model=provider_config.model,
            system_prompt=_build_llm_fallback_system_prompt(),
            user_prompt=_build_llm_fallback_user_prompt(
                context=context,
                arguments=arguments,
                transaction=transaction,
                candidate_categories=candidate_categories,
            ),
            tools=[],
        )
    except CopilotChatProviderError as exc:
        return _llm_fallback_skipped_payload(
            context,
            arguments,
            error_code=exc.code,
            message=exc.detail,
        )

    parsed_payload = _parse_llm_fallback_reply(generated_reply.text)
    if parsed_payload is None:
        return _llm_fallback_skipped_payload(
            context,
            arguments,
            error_code="llm_fallback_response_invalid",
            message="LLM fallback response was not a valid JSON object.",
        )

    pcg_code = _nullable_str(parsed_payload.get("pcg_code"))
    confidence = parsed_payload.get("confidence")
    reasoning = _nullable_str(parsed_payload.get("reasoning"))
    allowed_pcg_codes = {
        str(category.get("pcg_code"))
        for category in candidate_categories
        if _nullable_str(category.get("pcg_code")) is not None
    }
    if pcg_code is None or pcg_code not in allowed_pcg_codes:
        return _llm_fallback_skipped_payload(
            context,
            arguments,
            error_code="llm_fallback_pcg_out_of_scope",
            message="LLM fallback selected a pcg_code outside the visible candidate set.",
        )
    if not isinstance(confidence, (int, float)):
        return _llm_fallback_skipped_payload(
            context,
            arguments,
            error_code="llm_fallback_confidence_invalid",
            message="LLM fallback response omitted a numeric confidence.",
        )

    normalized_confidence = float(confidence)
    if normalized_confidence <= 0 or normalized_confidence > 1:
        return _llm_fallback_skipped_payload(
            context,
            arguments,
            error_code="llm_fallback_confidence_out_of_range",
            message="LLM fallback confidence must be within (0, 1].",
        )

    return {
        "result_status": _SUCCESS_STATUS,
        "pcg_code": pcg_code,
        "confidence": normalized_confidence,
        "reasoning": reasoning or "llm fallback classification suggestion",
        "context": context.snapshot(),
        "requested_arguments": dict(arguments),
    }


def _build_llm_fallback_system_prompt() -> str:
    """构造 provider fallback 的 system prompt。"""

    return "\n".join(
        [
            "You are the controlled LLM fallback for Keeya transaction classification.",
            "Return exactly one JSON object and no extra prose.",
            'Required keys: "pcg_code", "confidence", "reasoning".',
            "pcg_code must be chosen only from candidate_pcg_categories.",
            "confidence must be a number within (0, 1].",
            "Do not invent new categories or claim accounting work is complete.",
        ]
    )


def _build_llm_fallback_user_prompt(
    *,
    context: SkillContext,
    arguments: Mapping[str, object],
    transaction: Mapping[str, object],
    candidate_categories: Sequence[Mapping[str, object]],
) -> str:
    """序列化 fallback 输入，避免在 adapter 内拼自由文本规则。"""

    payload = {
        "company_id": context.company_id,
        "locale": context.locale,
        "industry_type": _nullable_str(arguments.get("industry_type")),
        "transaction": dict(transaction),
        "candidate_pcg_categories": [dict(category) for category in candidate_categories],
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)


def _parse_llm_fallback_reply(raw_text: str) -> dict[str, object] | None:
    """尽量从 provider 输出中提取单个 JSON 对象。"""

    try:
        payload = json.loads(raw_text)
    except ValueError:
        start = raw_text.find("{")
        end = raw_text.rfind("}")
        if start < 0 or end <= start:
            logger.warning("classification_llm_fallback_invalid_json %s", {"raw_text": raw_text})
            return None
        try:
            payload = json.loads(raw_text[start : end + 1])
        except ValueError:
            logger.warning("classification_llm_fallback_invalid_json %s", {"raw_text": raw_text})
            return None
    return dict(payload) if isinstance(payload, Mapping) else None


def _llm_fallback_skipped_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
    *,
    error_code: str,
    message: str,
) -> dict[str, object]:
    """统一构造 fallback 未命中/不可用时的跳过结果。"""

    return {
        "result_status": _LLM_FALLBACK_SKIPPED_STATUS,
        "message": message,
        "error_code": error_code,
        "context": context.snapshot(),
        "requested_arguments": dict(arguments),
    }


def _load_classification_app() -> Any:
    """延迟加载 API application，避免 dispatcher 注册阶段出现循环 import。"""

    # keeya_api.application.classification 会导入 tool dispatcher；如果在模块顶层导入，
    # registry 正在加载 reconciliation skill 时可能形成循环依赖。延迟到实际调用时再导入，
    # 可以保持 runtime registry 初始化路径稳定。
    from keeya_api.application import classification as classification_app

    return classification_app


def _build_match_invoice_request(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> MatchInvoiceRequestContract:
    normalized = _arguments_with_company_default(context, arguments)
    return MatchInvoiceRequestContract.model_validate(normalized)


def _build_classification_request(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> RunClassificationRequestContract:
    normalized = _arguments_with_company_default(context, arguments)
    return RunClassificationRequestContract.model_validate(normalized)


def _build_manual_classification_request(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> tuple[str, ManualClassificationUpsertRequestContract]:
    _assert_company_context(context)
    normalized = dict(arguments)
    transaction_id = _nullable_str(normalized.pop("transaction_id", None))
    if transaction_id is None:
        raise ValueError("transaction_id_required")
    requested_company_id = _nullable_str(normalized.pop("company_id", None))
    if requested_company_id is not None and requested_company_id != context.company_id:
        raise HTTPException(
            status_code=403,
            detail="request company_id does not match auth context",
        )
    request = ManualClassificationUpsertRequestContract.model_validate(normalized)
    return transaction_id, request


def _arguments_with_company_default(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    _assert_company_context(context)
    normalized = dict(arguments)
    normalized.setdefault("company_id", context.company_id)
    return normalized


def _build_skill_auth_context(context: SkillContext) -> AuthContext:
    _assert_company_context(context)
    role = _resolve_context_role(context.role)
    channel = Channel(context.channel)
    policy = build_role_policy(role, None)
    actor_id = _metadata_string(context.metadata, "actor_id") or _metadata_string(
        context.metadata,
        "user_id",
    )
    if actor_id is None:
        actor_id = f"skill-{role.value}"
    actor_type = _resolve_actor_type(context, role)
    user_id = _metadata_string(context.metadata, "user_id")
    if user_id is None and actor_type is ActorType.USER:
        user_id = actor_id
    raw_session_id = _metadata_string(context.metadata, "session_id") or (
        f"skill:{channel.value}:{actor_id}"
    )

    # 权限来自现有 role policy，但允许上游 runtime 在 metadata 中传入更窄的
    # allowed_actions。显式传空列表时收敛到 task.view_self，避免“空权限”被误判为
    # 未提供权限后又回退成完整 finance 权限。
    return AuthContext(
        user_id=user_id,
        actor_id=actor_id,
        actor_type=actor_type,
        company_id=context.company_id,
        role=role,
        data_scope=policy.data_scope,
        allowed_actions=_resolve_allowed_actions(context.metadata, policy.allowed_actions),
        llm_view_scope=policy.llm_view_scope,
        masking_policy=policy.masking_policy,
        channel=channel,
        session_id=parse_session_identifier(raw_session_id, channel),
        request_source=_resolve_request_source(context, channel),
        share_scope=None,
    )


def _assert_company_context(context: SkillContext) -> None:
    if not context.company_id.strip():
        raise ValueError("company_context_required")


def _resolve_context_role(raw_role: str) -> AppRole:
    return normalize_role(_ROLE_ALIASES.get(raw_role, raw_role))


def _resolve_actor_type(context: SkillContext, role: AppRole) -> ActorType:
    raw_actor_type = _metadata_string(context.metadata, "actor_type")
    if raw_actor_type is not None:
        return ActorType(raw_actor_type)
    if role is AppRole.SYSTEM or context.channel == Channel.SYSTEM.value:
        return ActorType.SYSTEM
    if context.channel == Channel.SHARE.value:
        return ActorType.REVIEWER
    return ActorType.USER


def _resolve_allowed_actions(
    metadata: Mapping[str, object],
    policy_actions: Sequence[str],
) -> list[str]:
    if "allowed_actions" not in metadata:
        return list(policy_actions)
    raw_actions = metadata["allowed_actions"]
    if not isinstance(raw_actions, Sequence) or isinstance(raw_actions, str):
        return ["task.view_self"]
    actions = [str(action) for action in raw_actions if str(action)]
    return actions or ["task.view_self"]


def _resolve_request_source(context: SkillContext, channel: Channel) -> RequestSource:
    raw_request_source = _metadata_string(context.metadata, "request_source")
    if raw_request_source is not None:
        return RequestSource(raw_request_source)
    if channel is Channel.TEAM_BOT:
        return RequestSource.BOT_CARD
    if channel is Channel.SYSTEM:
        return RequestSource.SCHEDULER
    if channel is Channel.SHARE:
        return RequestSource.WEBHOOK
    return RequestSource.PAGE_ACTION


def _success_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
    response_payload: Mapping[str, object],
) -> dict[str, object]:
    return {
        "result_status": _SUCCESS_STATUS,
        **dict(response_payload),
        "context": context.snapshot(),
        "requested_arguments": dict(arguments),
    }


def _error_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
    exc: Exception,
) -> dict[str, object]:
    error_code, message, errors = _normalize_exception(exc)
    payload: dict[str, object] = {
        "result_status": _ERROR_STATUS,
        "message": message,
        "error_code": error_code,
        "context": context.snapshot(),
        "requested_arguments": dict(arguments),
    }
    if errors is not None:
        payload["errors"] = errors
    return payload


def _normalize_exception(exc: Exception) -> tuple[str, str, object | None]:
    if isinstance(exc, HTTPException):
        detail = str(exc.detail)
        return detail, detail, None
    if isinstance(exc, ValidationError):
        return "validation_error", "request validation failed", exc.errors()
    if isinstance(exc, ValueError):
        detail = str(exc)
        return detail, detail, None
    return "runtime_error", str(exc), None


def _metadata_string(metadata: Mapping[str, object], key: str) -> str | None:
    value = metadata.get(key)
    if value is None:
        return None
    return str(value)


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _mapping_arg(arguments: Mapping[str, object], key: str) -> dict[str, object] | None:
    payload = arguments.get(key)
    return dict(payload) if isinstance(payload, Mapping) else None


def _sequence_of_mappings(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]
