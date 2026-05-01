from __future__ import annotations

import json
from datetime import UTC, datetime

from keeya_api.application.task_action_token_validator import (
    ACTION_TOKEN_LIFECYCLE_AUDIT_SCHEMA,
    ACTION_TOKEN_PAYLOAD_REQUIRED_FIELDS,
    ACTION_TOKEN_PAYLOAD_SCHEMA,
    ActionTokenContext,
    ValidationError,
    action_token_lifecycle_reason_matches,
    build_action_token_lifecycle_audit_reason,
    safe_action_token_id,
    validate_action_token,
)

CONSUMED_TOKENS_META_KEY = "_consumed_action_tokens"


def test_task_action_payload_contract_uses_fixed_schema_and_required_fields() -> None:
    """
    测试说明：
    守护本任务与下游 confirmation promotion 约定的本地 action payload schema。
    字段集合变化会影响 OCR、银行流水和 Task 3 消费侧，因此必须先红测再改实现。
    """
    assert ACTION_TOKEN_PAYLOAD_SCHEMA == "task_action_payload_v1"
    assert ACTION_TOKEN_PAYLOAD_REQUIRED_FIELDS == (
        "schema",
        "job_id",
        "job_item_id",
        "job_version",
        "object_version",
        "action_type",
        "action_token",
        "actor_id",
        "actor_role",
        "expires_at",
        "resume_target",
        "resolution_payload",
    )


def test_safe_action_token_id_never_returns_raw_token() -> None:
    """
    测试说明：
    telemetry / audit 只能记录安全 token_id，不能把 raw action_token 写入日志。
    这里固定断言哈希稳定且不含原始 token，防止后续直接回填 raw token。
    """
    raw_token = "raw-action-token-secret"

    token_id = safe_action_token_id(raw_token)

    assert token_id is not None
    assert token_id.startswith("sha256:")
    assert raw_token not in token_id
    assert safe_action_token_id(raw_token) == token_id
    assert safe_action_token_id(None) is None


def test_build_action_token_lifecycle_audit_reason_uses_safe_contract() -> None:
    """
    测试说明：
    action token 生命周期 audit 必须能被排障检索，同时不能保存 raw token
    或用户提交的 resolution_payload，避免把一次性凭证和敏感财务字段写入日志。
    """
    raw_token = "raw-action-token-secret"

    reason = build_action_token_lifecycle_audit_reason(
        company_id="company_demo",
        job_id="job_1",
        job_item_id="item_run_checker",
        job_version=3,
        message_version=5,
        object_version="candidate-hash-1",
        action_type="confirm_fields",
        action_token=raw_token,
        actor_id="user_finance_1",
        actor_role="finance",
        resume_target="finance_confirm_fields",
        reason_code="action_token_consumed",
        job_type="invoice_ocr",
        occurred_at=datetime(2026, 4, 18, 9, 30, tzinfo=UTC),
        expires_at=datetime(2026, 4, 18, 10, 0, tzinfo=UTC),
        resolution_payload={"amount_ttc": "120.50"},
    )

    payload = json.loads(reason)
    assert payload["schema"] == ACTION_TOKEN_LIFECYCLE_AUDIT_SCHEMA
    assert payload["version"] == 1
    assert payload["reason_code"] == "action_token_consumed"
    assert payload["lifecycle_reason_code"] == "action_token_consumed"
    assert payload["safe_action_token_id"] == safe_action_token_id(raw_token)
    assert payload["company_id"] == "company_demo"
    assert payload["job_id"] == "job_1"
    assert payload["job_item_id"] == "item_run_checker"
    assert payload["job_version"] == 3
    assert payload["message_version"] == 5
    assert payload["object_version"] == "candidate-hash-1"
    assert payload["action_type"] == "confirm_fields"
    assert payload["actor_id"] == "user_finance_1"
    assert payload["actor_role"] == "finance"
    assert payload["resume_target"] == "finance_confirm_fields"
    assert payload["job_type"] == "invoice_ocr"
    assert payload["occurred_at"] == "2026-04-18T09:30:00Z"
    assert payload["expires_at"] == "2026-04-18T10:00:00Z"
    assert "resolution_payload" not in payload
    assert payload["resolution_payload_hash"].startswith("sha256:")
    assert raw_token not in reason
    assert "120.50" not in reason


def test_action_token_lifecycle_reason_matches_replay_identity() -> None:
    """
    测试说明：
    同一 job_item 的 replay 判断只能匹配 token 安全摘要和动作身份字段，
    不能因为 job_id 相同就把不同 actor 或 action_type 的提交当成同一次动作。
    """
    reason = build_action_token_lifecycle_audit_reason(
        company_id="company_demo",
        job_id="job_1",
        job_item_id="item_run_checker",
        job_version=3,
        message_version=5,
        object_version="candidate-hash-1",
        action_type="confirm_fields",
        action_token="raw-action-token-secret",
        actor_id="user_finance_1",
        actor_role="finance",
        resume_target="finance_confirm_fields",
        reason_code="action_token_consumed",
        job_type="invoice_ocr",
        occurred_at=datetime(2026, 4, 18, 9, 30, tzinfo=UTC),
    )

    assert action_token_lifecycle_reason_matches(
        reason,
        company_id="company_demo",
        job_id="job_1",
        job_item_id="item_run_checker",
        job_version=3,
        message_version=5,
        action_type="confirm_fields",
        action_token="raw-action-token-secret",
        actor_id="user_finance_1",
    )
    assert not action_token_lifecycle_reason_matches(
        reason,
        company_id="company_demo",
        job_id="job_1",
        job_item_id="item_run_checker",
        job_version=3,
        message_version=5,
        action_type="mark_invalid",
        action_token="raw-action-token-secret",
        actor_id="user_finance_1",
    )
    assert not action_token_lifecycle_reason_matches(
        reason,
        company_id="company_demo",
        job_id="job_1",
        job_item_id="item_run_checker",
        job_version=3,
        message_version=5,
        action_type="confirm_fields",
        action_token="different-token",
        actor_id="user_finance_1",
    )
    assert not action_token_lifecycle_reason_matches(
        reason,
        company_id="company_other",
        job_id="job_1",
        job_item_id="item_run_checker",
        job_version=3,
        message_version=5,
        action_type="confirm_fields",
        action_token="raw-action-token-secret",
        actor_id="user_finance_1",
    )


def _build_context(
    *,
    action_token: str = "token-1",
    job_version: int = 3,
    object_version: int = 7,
    actor_role: str | frozenset[str] = "finance",
    expires_at: datetime | None = None,
    required_fields: tuple[str, ...] = ("resolution_payload", "decision"),
) -> ActionTokenContext:
    return ActionTokenContext(
        action_token=action_token,
        job_version=job_version,
        object_version=object_version,
        actor_role=actor_role,
        expires_at=expires_at or datetime(2026, 4, 14, 12, 0, tzinfo=UTC),
        required_fields=required_fields,
    )


def test_validate_action_token_rejects_missing_required_fields_before_later_checks() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_action_token_rejects_missing_required_fields_before_later_checks
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submitted = _build_context()
    current = _build_context(
        action_token="token-2",
        expires_at=datetime(2026, 4, 14, 11, 0, tzinfo=UTC),
        actor_role=frozenset({"finance"}),
    )

    outcome = validate_action_token(
        submitted=submitted,
        current=current,
        now=datetime(2026, 4, 14, 12, 30, tzinfo=UTC),
        actual_input={"resolution_payload": {"confirmed": True}},
    )

    assert outcome.is_valid is False
    assert outcome.error is ValidationError.MISSING_REQUIRED_FIELD


def test_validate_action_token_rejects_stale_job_version_before_token_checks() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_action_token_rejects_stale_job_version_before_token_checks
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submitted = _build_context(job_version=2)
    current = _build_context(action_token="token-2")

    outcome = validate_action_token(
        submitted=submitted,
        current=current,
        now=datetime(2026, 4, 14, 11, 0, tzinfo=UTC),
        actual_input={
            "resolution_payload": {"confirmed": True},
            "decision": "approve",
        },
    )

    assert outcome.is_valid is False
    assert outcome.error is ValidationError.STALE_JOB_VERSION


def test_validate_action_token_treats_object_version_mismatch_as_stale_submission() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_action_token_treats_object_version_mismatch_as_stale_submission
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submitted = _build_context(object_version=6)
    current = _build_context(object_version=7)

    outcome = validate_action_token(
        submitted=submitted,
        current=current,
        now=datetime(2026, 4, 14, 11, 0, tzinfo=UTC),
        actual_input={
            "resolution_payload": {"confirmed": True},
            "decision": "approve",
        },
    )

    assert outcome.is_valid is False
    assert outcome.error is ValidationError.STALE_JOB_VERSION


def test_validate_action_token_rejects_token_mismatch_before_consumed_or_expired() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_action_token_rejects_token_mismatch_before_consumed_or_expired
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submitted = _build_context(action_token="token-1")
    current = _build_context(
        action_token="token-2",
        expires_at=datetime(2026, 4, 14, 11, 0, tzinfo=UTC),
    )

    outcome = validate_action_token(
        submitted=submitted,
        current=current,
        now=datetime(2026, 4, 14, 12, 30, tzinfo=UTC),
        actual_input={
            "resolution_payload": {"confirmed": True},
            "decision": "approve",
            CONSUMED_TOKENS_META_KEY: {"token-1"},
        },
    )

    assert outcome.is_valid is False
    assert outcome.error is ValidationError.ACTION_TOKEN_MISMATCH


def test_validate_action_token_rejects_consumed_token_before_expiry() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_action_token_rejects_consumed_token_before_expiry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submitted = _build_context(expires_at=datetime(2026, 4, 14, 11, 0, tzinfo=UTC))
    current = _build_context(expires_at=datetime(2026, 4, 14, 11, 0, tzinfo=UTC))

    outcome = validate_action_token(
        submitted=submitted,
        current=current,
        now=datetime(2026, 4, 14, 12, 30, tzinfo=UTC),
        actual_input={
            "resolution_payload": {"confirmed": True},
            "decision": "approve",
            CONSUMED_TOKENS_META_KEY: {"token-1"},
        },
    )

    assert outcome.is_valid is False
    assert outcome.error is ValidationError.ACTION_TOKEN_CONSUMED


def test_validate_action_token_rejects_expired_action_before_role_check() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_action_token_rejects_expired_action_before_role_check
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submitted = _build_context(actor_role="employee")
    current = _build_context(
        actor_role=frozenset({"finance"}),
        expires_at=datetime(2026, 4, 14, 11, 0, tzinfo=UTC),
    )

    outcome = validate_action_token(
        submitted=submitted,
        current=current,
        now=datetime(2026, 4, 14, 12, 30, tzinfo=UTC),
        actual_input={
            "resolution_payload": {"confirmed": True},
            "decision": "approve",
        },
    )

    assert outcome.is_valid is False
    assert outcome.error is ValidationError.ACTION_EXPIRED


def test_validate_action_token_rejects_forbidden_actor_role_after_earlier_checks_pass() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_action_token_rejects_forbidden_actor_role_after_earlier_checks_pass
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submitted = _build_context(actor_role="employee")
    current = _build_context(actor_role=frozenset({"finance", "owner"}))

    outcome = validate_action_token(
        submitted=submitted,
        current=current,
        now=datetime(2026, 4, 14, 11, 30, tzinfo=UTC),
        actual_input={
            "resolution_payload": {"confirmed": True},
            "decision": "approve",
        },
    )

    assert outcome.is_valid is False
    assert outcome.error is ValidationError.ACTOR_ROLE_FORBIDDEN


def test_validate_action_token_accepts_valid_submission() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_action_token_accepts_valid_submission
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submitted = _build_context(actor_role="finance")
    current = _build_context(actor_role=frozenset({"finance", "owner"}))

    outcome = validate_action_token(
        submitted=submitted,
        current=current,
        now=datetime(2026, 4, 14, 11, 30, tzinfo=UTC),
        actual_input={
            "resolution_payload": {"confirmed": True},
            "decision": "approve",
            CONSUMED_TOKENS_META_KEY: set(),
        },
    )

    assert outcome.is_valid is True
    assert outcome.error is None
