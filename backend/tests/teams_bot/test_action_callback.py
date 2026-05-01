from __future__ import annotations

from importlib import import_module
from typing import Any

from keeya_teams_bot.action_callback import (
    TeamsActionBinding,
    TeamsActionCallbackRequest,
    TeamsActionHandlerResult,
    handle_teams_action_callback,
)
from keeya_teams_bot.action_callback_result import http_status_for_reason


def test_action_callback_facade_uses_split_payload_and_result_modules() -> None:
    """Teams callback facade 应把 payload 校验和 HTTP reason mapping 拆出主文件。"""

    payload_module = import_module("keeya_teams_bot.action_callback_payload")
    result_module = import_module("keeya_teams_bot.action_callback_result")

    invalid_payload = _payload(action_type="approval.request_more_info")
    invalid_payload["resolution_payload"] = {"ticket_id": "approval_ticket_1"}
    validation = payload_module.validate_task_action_payload(invalid_payload)

    assert validation is not None
    assert validation.reason_code == "invalid_action_payload"
    assert validation.details["invalid_fields"] == ["resolution_payload.missing_fields"]
    assert result_module.http_status_for_reason("wrong_actor_rejected") == 403
    assert result_module.http_status_for_reason("version_mismatch_rejected") == 409
    assert result_module.http_status_for_reason("replay_rejected") == 410


def test_action_callback_http_semantics_cover_five_required_failure_branches() -> None:
    """Teams callback 五类 HTTP 失败语义必须稳定映射，避免 200 掩盖业务未推进。"""

    assert http_status_for_reason("teams_binding_missing") == 401
    assert http_status_for_reason("wrong_actor_rejected") == 403
    assert http_status_for_reason("version_mismatch_rejected") == 409
    assert http_status_for_reason("expired") == 410
    assert http_status_for_reason("invalid_action_payload") == 422


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema": "task_action_payload_v1",
        "job_id": "job_ocr_1",
        "job_item_id": "job_item_ocr_1",
        "job_version": 3,
        "message_version": 7,
        "object_version": "source_file_v3",
        "action_type": "replacement",
        "action_token": "raw-token-should-not-leak",
        "actor_id": "teams-user-1",
        "actor_role": "owner",
        "expires_at": "2026-04-18T12:00:00Z",
        "resume_target": "replacement_ocr_job",
        "resolution_payload": {"replacement_source_file_id": "source_file_replacement"},
        "company_id": "forged-company",
        "permissions": ["manage_access"],
    }
    payload.update(overrides)
    return payload


def _binding(**overrides: object) -> TeamsActionBinding:
    values: dict[str, object] = {
        "company_id": "company_demo",
        "user_id": "user_employee_1",
        "teams_user_id": "teams-user-1",
        "conversation_id": "conversation-1",
        "role": "employee",
        "allowed_actions": frozenset({"replacement", "handoff", "acknowledgment"}),
        "data_scope": "self_only",
        "binding_status": "active",
        "teams_tenant_id": "tenant-1",
        "teams_object_id": "object-1",
    }
    values.update(overrides)
    return TeamsActionBinding(**values)


class RecordingEmployeeHandler:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, context: Any) -> TeamsActionHandlerResult:
        self.calls.append(
            {
                "company_id": context.binding.company_id,
                "role": context.binding.role,
                "action_type": context.payload["action_type"],
                "payload_company_id": context.payload.get("company_id"),
                "payload_permissions": context.payload.get("permissions"),
            }
        )
        return TeamsActionHandlerResult(
            status="accepted",
            card={"type": "employee_action_ack", "action_type": context.payload["action_type"]},
        )


class RecordingApprovalHandler:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, context: Any) -> TeamsActionHandlerResult:
        self.calls.append(
            {
                "company_id": context.binding.company_id,
                "role": context.binding.role,
                "action_type": context.payload["action_type"],
                "payload_company_id": context.payload.get("company_id"),
                "payload_permissions": context.payload.get("permissions"),
            }
        )
        return TeamsActionHandlerResult(
            status="accepted",
            reason_code=None,
            card={"type": "approval_action_ack", "action_type": context.payload["action_type"]},
        )


def _assert_no_raw_token(value: object) -> None:
    assert "raw-token-should-not-leak" not in repr(value)


def test_callback_dispatches_employee_replacement_from_recovered_binding_identity() -> None:
    """
    测试说明：
    Teams 卡片 payload 里的 company/role/permissions 都可能被伪造。
    callback facade 必须只用 binding resolver 恢复的身份执行权限判断和 handler 上下文。
    """

    handler = RecordingEmployeeHandler()

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            teams_tenant_id="tenant-1",
            teams_object_id="object-1",
            payload=_payload(),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(),
        employee_action_handler=handler,
    )

    assert result.status == "dispatched"
    assert result.http_status == 200
    assert result.reason_code is None
    assert result.card == {"type": "employee_action_ack", "action_type": "replacement"}
    assert handler.calls == [
        {
            "company_id": "company_demo",
            "role": "employee",
            "action_type": "replacement",
            "payload_company_id": "forged-company",
            "payload_permissions": ["manage_access"],
        }
    ]
    _assert_no_raw_token(result.card)


def test_callback_returns_error_card_when_binding_is_missing_without_dispatch() -> None:
    """
    测试说明：
    未绑定 Teams 身份不能写业务状态，也不能继续消费 card payload 中的身份声明。
    """

    handler = RecordingEmployeeHandler()

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: None,
        employee_action_handler=handler,
    )

    assert result.status == "degraded"
    assert result.http_status == 401
    assert result.reason_code == "teams_binding_missing"
    assert result.card["type"] == "teams_action_error"
    assert result.card["reason_code"] == "teams_binding_missing"
    assert handler.calls == []
    _assert_no_raw_token(result.card)


def test_callback_reports_missing_binding_before_payload_schema_errors() -> None:
    """
    测试说明：
    PRD 要求 TeamBot 入口先恢复 auth_context。未绑定身份应优先返回绑定错误，
    避免攻击者用畸形 payload 掩盖真实身份失败原因。
    """

    handler = RecordingEmployeeHandler()
    invalid_payload = _payload(schema="legacy_payload")
    invalid_payload.pop("message_version")

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=invalid_payload,
        ),
        binding_resolver=lambda teams_user_id, conversation_id: None,
        employee_action_handler=handler,
    )

    assert result.status == "degraded"
    assert result.http_status == 401
    assert result.reason_code == "teams_binding_missing"
    assert handler.calls == []
    _assert_no_raw_token(result.card)


def test_callback_rejects_inactive_binding_without_dispatch() -> None:
    """
    测试说明：
    binding_status 不是 active 时只能返回结构化错误卡，不能继续分发轻动作。
    """

    handler = RecordingEmployeeHandler()

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(
            binding_status="manual_review_required"
        ),
        employee_action_handler=handler,
    )

    assert result.status == "degraded"
    assert result.http_status == 401
    assert result.reason_code == "teams_binding_inactive"
    assert handler.calls == []
    _assert_no_raw_token(result.card)


def test_callback_rejects_tenant_or_object_mismatch_without_dispatch() -> None:
    """
    测试说明：
    Teams 请求携带的 tenant/object 与已保存绑定不一致时，必须 fail closed。
    """

    handler = RecordingEmployeeHandler()

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            teams_tenant_id="tenant-other",
            teams_object_id="object-1",
            payload=_payload(),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(),
        employee_action_handler=handler,
    )

    assert result.status == "degraded"
    assert result.http_status == 401
    assert result.reason_code == "teams_identity_mismatch"
    assert handler.calls == []
    _assert_no_raw_token(result.card)


def test_callback_rejects_permission_denied_from_recovered_allowed_actions() -> None:
    """
    测试说明：
    权限判断必须来自服务端恢复的 allowed_actions，而不是 payload 里的 permissions。
    """

    handler = RecordingEmployeeHandler()

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(permissions=["manage_access", "finance_access"]),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(
            allowed_actions=frozenset()
        ),
        employee_action_handler=handler,
    )

    assert result.status == "degraded"
    assert result.http_status == 403
    assert result.reason_code == "teams_action_permission_denied"
    assert handler.calls == []
    _assert_no_raw_token(result.card)


def test_callback_rejects_invalid_task_action_payload_schema_before_dispatch() -> None:
    """
    测试说明：
    task_action_payload_v1 的 schema 与必填字段必须先被 Teams facade 拦截。
    """

    handler = RecordingEmployeeHandler()
    invalid_payload = _payload(schema="legacy_payload")
    invalid_payload.pop("message_version")

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=invalid_payload,
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(),
        employee_action_handler=handler,
    )

    assert result.status == "degraded"
    assert result.http_status == 422
    assert result.reason_code == "invalid_action_payload"
    assert result.card["details"] == {
        "schema_valid": False,
        "missing_fields": ["message_version"],
    }
    assert handler.calls == []
    _assert_no_raw_token(result.card)


def test_callback_rejects_approval_payload_without_ticket_id_field_name() -> None:
    """
    测试说明：
    approval 域 action_type 进入 Teams 前必须显式校验 resolution_payload.ticket_id。
    缺字段要返回具体字段名，不能落到笼统 invalid payload 或 unsupported。
    """

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(
                action_type="approval.approve",
                resume_target="owner_approval",
                resolution_payload={"comment": "Looks good."},
            ),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(
            role="owner",
            allowed_actions=frozenset({"approval.approve"}),
        ),
    )

    assert result.status == "degraded"
    assert result.http_status == 422
    assert result.reason_code == "invalid_action_payload"
    assert result.card["details"] == {
        "schema_valid": True,
        "missing_fields": [],
        "invalid_fields": ["resolution_payload.ticket_id"],
    }
    _assert_no_raw_token(result.card)


def test_callback_rejects_request_more_info_without_missing_fields_name() -> None:
    """
    测试说明：
    request_more_info 是审批域正式动作，必须带补件清单。缺清单时 Teams facade
    先用 422 拦截，避免 dispatcher 收到不完整补件动作后各端状态分叉。
    """

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(
                action_type="approval.request_more_info",
                resume_target="owner_approval",
                resolution_payload={
                    "ticket_id": "approval_ticket_1",
                    "comment": "Need more context.",
                },
            ),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(
            role="owner",
            allowed_actions=frozenset({"approval.request_more_info"}),
        ),
    )

    assert result.status == "degraded"
    assert result.http_status == 422
    assert result.reason_code == "invalid_action_payload"
    assert result.card["details"] == {
        "schema_valid": True,
        "missing_fields": [],
        "invalid_fields": ["resolution_payload.missing_fields"],
    }
    _assert_no_raw_token(result.card)


def test_callback_rejects_actor_mismatch_without_dispatch() -> None:
    """
    测试说明：
    payload 的 actor_id 只是提交声明；它必须匹配 resolver 恢复出的 Teams actor。
    """

    handler = RecordingEmployeeHandler()

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(actor_id="forged-actor"),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(),
        employee_action_handler=handler,
    )

    assert result.status == "degraded"
    assert result.http_status == 401
    assert result.reason_code == "teams_actor_mismatch"
    assert handler.calls == []
    _assert_no_raw_token(result.card)


def test_callback_returns_desktop_handoff_for_formal_finance_actions() -> None:
    """
    测试说明：
    OCR/classification/report 这类正式财务动作本轮只交回桌面端，不在 Teams 写业务状态。
    """

    handler = RecordingEmployeeHandler()

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(action_type="confirm_fields", resume_target="finance_confirm_fields"),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(
            role="finance",
            allowed_actions=frozenset({"confirm_fields"}),
        ),
        employee_action_handler=handler,
    )

    assert result.status == "desktop_handoff"
    assert result.http_status == 409
    assert result.reason_code == "desktop_handoff"
    assert result.card["type"] == "teams_action_handoff"
    assert handler.calls == []
    _assert_no_raw_token(result.card)


def test_callback_dispatches_owner_approval_through_default_dispatcher(
    monkeypatch: Any,
) -> None:
    """
    测试说明：
    20260419-11 起 Teams 审批动作不能再 handoff/unsupported。未显式注入 handler
    时，facade 应通过默认 dispatcher 推进审批应用服务。
    """

    handler = RecordingEmployeeHandler()
    calls: list[dict[str, object]] = []

    def fake_default_dispatcher(context: Any) -> TeamsActionHandlerResult:
        calls.append(
            {
                "company_id": context.binding.company_id,
                "action_type": context.payload["action_type"],
            }
        )
        return TeamsActionHandlerResult(
            status="accepted",
            reason_code=None,
            card={"type": "approval_action_ack", "action_type": context.payload["action_type"]},
        )

    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher.dispatch_approval_task_action_from_teams",
        fake_default_dispatcher,
    )

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(
                action_type="approval.approve",
                resume_target="owner_approval",
                resolution_payload={"ticket_id": "approval_ticket_1"},
            ),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(
            role="owner",
            allowed_actions=frozenset({"approval.approve"}),
        ),
        employee_action_handler=handler,
    )

    assert result.status == "dispatched"
    assert result.http_status == 200
    assert result.reason_code is None
    assert result.card == {"type": "approval_action_ack", "action_type": "approval.approve"}
    assert handler.calls == []
    assert calls == [{"company_id": "company_demo", "action_type": "approval.approve"}]
    _assert_no_raw_token(result.card)


def test_callback_dispatches_owner_approval_only_through_injected_handler() -> None:
    """
    测试说明：
    owner 审批动作可以在 Teams facade 中被识别，但必须通过调用方显式注入的
    approval handler 分发；facade 自身不能直接写审批业务状态，也不能信任 payload
    中伪造的 company/permissions。
    """

    employee_handler = RecordingEmployeeHandler()
    approval_handler = RecordingApprovalHandler()

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(
                action_type="approval.approve",
                resume_target="owner_approval",
                resolution_payload={"ticket_id": "approval_ticket_1"},
            ),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(
            role="owner",
            allowed_actions=frozenset({"approval.approve"}),
        ),
        employee_action_handler=employee_handler,
        approval_action_handler=approval_handler,
    )

    assert result.status == "dispatched"
    assert result.http_status == 200
    assert result.reason_code is None
    assert result.card == {"type": "approval_action_ack", "action_type": "approval.approve"}
    assert employee_handler.calls == []
    assert approval_handler.calls == [
        {
            "company_id": "company_demo",
            "role": "owner",
            "action_type": "approval.approve",
            "payload_company_id": "forged-company",
            "payload_permissions": ["manage_access"],
        }
    ]
    _assert_no_raw_token(result.card)


def test_callback_maps_handler_lifecycle_failure_to_http_410() -> None:
    """
    测试说明：
    注入 handler 返回 action token 生命周期拒绝时，Teams facade 必须返回 410
    等价状态，方便未来真实 HTTP endpoint 直接透传；失败卡片仍不能泄漏 raw token。
    """

    def failing_approval_handler(context: Any) -> TeamsActionHandlerResult:
        return TeamsActionHandlerResult(
            status="failed",
            reason_code="action_token_consumed",
            card={
                "type": "teams_action_error",
                "reason_code": "EXPIRED_OR_CONSUMED_TOKEN",
                "action_type": context.payload["action_type"],
            },
        )

    result = handle_teams_action_callback(
        TeamsActionCallbackRequest(
            teams_user_id="teams-user-1",
            conversation_id="conversation-1",
            payload=_payload(
                action_type="approval.approve",
                resume_target="owner_approval",
                resolution_payload={"ticket_id": "approval_ticket_1"},
            ),
        ),
        binding_resolver=lambda teams_user_id, conversation_id: _binding(
            role="owner",
            allowed_actions=frozenset({"approval.approve"}),
        ),
        approval_action_handler=failing_approval_handler,
    )

    assert result.status == "failed"
    assert result.http_status == 410
    assert result.reason_code == "action_token_consumed"
    assert result.card["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    _assert_no_raw_token(result.card)
