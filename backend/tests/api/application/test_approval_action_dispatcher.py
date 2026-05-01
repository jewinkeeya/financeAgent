from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import create_engine

from keeya_api.application.approval_action_dispatcher import (
    dispatch_approval_task_action_from_teams,
)
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_contracts.shared import ApprovalReturnRequestContract
from keeya_domain import AppRole, Channel, TaskState
from keeya_teams_bot.action_callback import TeamsActionBinding, TeamsActionDispatchContext
from migrations.schema import companies, job_items, jobs, metadata, users


def test_dispatcher_split_modules_are_real_and_main_file_is_below_gate() -> None:
    """dispatcher 主文件必须完成真实职责拆分，避免继续堆叠审批副作用逻辑。"""

    application_dir = Path(__file__).parents[3] / "api" / "src" / "keeya_api" / "application"
    main_file = application_dir / "approval_action_dispatcher.py"
    split_module_names = (
        "approval_action_dispatcher_router",
        "approval_action_dispatcher_validator",
        "approval_action_dispatcher_token_store",
        "approval_action_dispatcher_executor",
        "approval_action_dispatcher_telemetry",
    )

    assert len(main_file.read_text(encoding="utf-8").splitlines()) < 550
    for module_name in split_module_names:
        module = import_module(f"keeya_api.application.{module_name}")
        module_path = application_dir / f"{module_name}.py"
        source = module_path.read_text(encoding="utf-8")
        assert hasattr(module, "__all__")
        assert len(source.splitlines()) <= 400
        assert "职责边界占位" not in source
        assert "保持兼容承接" not in source


def _binding(**overrides: object) -> TeamsActionBinding:
    values: dict[str, object] = {
        "company_id": "company_demo",
        "user_id": "user_owner_1",
        "teams_user_id": "teams-user-1",
        "conversation_id": "conversation-1",
        "role": "owner",
        "allowed_actions": frozenset({"approval.approve", "approval.request_more_info"}),
        "data_scope": "company_all",
        "binding_status": "active",
        "teams_tenant_id": "tenant-1",
        "teams_object_id": "object-1",
    }
    values.update(overrides)
    return TeamsActionBinding(**values)


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema": "task_action_payload_v1",
        "job_id": "job_approval_1",
        "job_item_id": "job_item_approval_1",
        "job_version": 2,
        "message_version": 4,
        "object_version": "approval_ticket_v2",
        "action_type": "approval.approve",
        "action_token": "raw-token-should-not-leak",
        "actor_id": "teams-user-1",
        "actor_role": "owner",
        "expires_at": "2026-04-19T12:00:00Z",
        "resume_target": "owner_approval",
        "resolution_payload": {
            "ticket_id": "approval_ticket_1",
            "comment": "Looks valid.",
        },
    }
    payload.update(overrides)
    return payload


def _seed_action_token_db(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    action_token: str = "raw-token-should-not-leak",
    blocked_action_type: str = "approval.approve",
    expires_at: datetime | None = None,
    job_version: int = 2,
    job_state: str = "requires_user_action",
    job_item_state: str = "requires_user_action",
    required_actor_role: str = "owner",
    required_actor_ref: str = "user_owner_1",
) -> str:
    database_url = f"sqlite:///{tmp_path / 'approval_action_dispatcher.db'}"
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    engine = create_engine(database_url)
    metadata.create_all(engine)
    current_expires_at = expires_at or datetime.now(UTC) + timedelta(days=1)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_owner_1", email="owner@example.com"))
        connection.execute(
            jobs.insert().values(
                id="job_approval_1",
                company_id="company_demo",
                job_type="approval",
                source_channel="team_bot",
                initiator_id="user_employee_1",
                required_actor_role=required_actor_role,
                required_actor_ref=required_actor_ref,
                business_ref_type="approval_ticket",
                business_ref_id="approval_ticket_1",
                task_state=job_state,
                verification_status="PASS",
                job_version=job_version,
                current_job_item_id="job_item_approval_1",
            )
        )
        connection.execute(
            job_items.insert().values(
                id="job_item_approval_1",
                job_id="job_approval_1",
                item_key="approval",
                seq_no=1,
                task_state=job_item_state,
                job_version=job_version,
                blocked_action_type=blocked_action_type,
                action_token=action_token,
                action_expires_at=current_expires_at,
                resume_target="owner_approval",
            )
        )
    engine.dispose()
    return current_expires_at.isoformat().replace("+00:00", "Z")


def test_dispatcher_calls_approval_service_with_recovered_binding_identity(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    Teams payload 只提供动作参数；company/user/role/channel 必须来自已恢复的 binding。
    dispatcher 成功后返回可用于 Teams card refresh 的结构化结果，不能回显 raw token。
    """

    calls: list[dict[str, object]] = []

    def fake_approve(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            message="Approval approved.",
            ticket=SimpleNamespace(id="approval_ticket_1", status="approved"),
        )

    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher_executor.approve_expense_approval",
        fake_approve,
    )
    expires_at = _seed_action_token_db(tmp_path, monkeypatch)

    result = dispatch_approval_task_action_from_teams(
        TeamsActionDispatchContext(binding=_binding(), payload=_payload(expires_at=expires_at))
    )

    assert result.status == "accepted"
    assert result.reason_code is None
    assert result.card["type"] == "approval_action_updated"
    assert result.card["action_type"] == "approval.approve"
    assert result.card["ticket_id"] == "approval_ticket_1"
    assert result.card["ticket_status"] == "approved"
    assert "raw-token-should-not-leak" not in repr(result.card)
    assert len(calls) == 1
    auth_context = calls[0]["auth_context"]
    assert auth_context.company_id == "company_demo"
    assert auth_context.actor_id == "user_owner_1"
    assert auth_context.role is AppRole.OWNER
    assert auth_context.channel is Channel.TEAM_BOT
    assert calls[0]["ticket_id"] == "approval_ticket_1"


def test_dispatcher_routes_request_more_info_to_return_for_supplement(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    PRD 11 的 request_more_info 在后端仍复用退回补件状态机，但 Teams 入口必须
    明确保留补件清单，后续 approve 会被 pending_supplemental 状态阻断。
    """

    calls: list[dict[str, object]] = []

    def fake_return(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            message="Approval needs more information.",
            ticket=SimpleNamespace(id="approval_ticket_1", status="pending_supplemental"),
        )

    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher_executor.return_expense_approval_for_supplement",
        fake_return,
    )
    expires_at = _seed_action_token_db(
        tmp_path,
        monkeypatch,
        blocked_action_type="approval.request_more_info",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
    )

    result = dispatch_approval_task_action_from_teams(
        TeamsActionDispatchContext(
            binding=_binding(
                user_id="user_finance_1",
                role="finance",
                allowed_actions=frozenset({"approval.request_more_info"}),
            ),
            payload=_payload(
                action_type="approval.request_more_info",
                actor_role="finance",
                expires_at=expires_at,
                resolution_payload={
                    "ticket_id": "approval_ticket_1",
                    "comment": "Need original receipt.",
                    "missing_fields": ["receipt_pdf", "merchant_name"],
                },
            ),
        )
    )

    assert result.status == "accepted"
    assert result.card["ticket_status"] == "pending_supplemental"
    assert len(calls) == 1
    request = calls[0]["request"]
    assert isinstance(request, ApprovalReturnRequestContract)
    assert request.comment == "Need original receipt."
    assert request.missing_fields == ["receipt_pdf", "merchant_name"]


def test_dispatcher_rejects_owner_request_more_info_before_token_consumption(
    monkeypatch: Any,
) -> None:
    """owner_review 节点不能走退回补件，Teams 入口必须在写状态前拒绝。"""

    calls: list[dict[str, object]] = []

    def fake_return(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            message="Approval needs more information.",
            ticket=SimpleNamespace(id="approval_ticket_1", status="pending_supplemental"),
        )

    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher_executor.return_expense_approval_for_supplement",
        fake_return,
    )

    result = dispatch_approval_task_action_from_teams(
        TeamsActionDispatchContext(
            binding=_binding(allowed_actions=frozenset({"approval.request_more_info"})),
            payload=_payload(
                action_type="approval.request_more_info",
                resolution_payload={
                    "ticket_id": "approval_ticket_1",
                    "comment": "Need original receipt.",
                    "missing_fields": ["receipt_pdf"],
                },
            ),
        )
    )

    assert result.status == "failed"
    assert result.reason_code == "actor_role_forbidden"
    assert calls == []


def test_dispatcher_rejects_request_more_info_without_field_names() -> None:
    """
    测试说明：
    补件动作必须携带具体缺失字段名；不能用一个笼统 invalid payload 掩盖问题。
    """

    result = dispatch_approval_task_action_from_teams(
        TeamsActionDispatchContext(
            binding=_binding(allowed_actions=frozenset({"approval.request_more_info"})),
            payload=_payload(
                action_type="approval.request_more_info",
                resolution_payload={"ticket_id": "approval_ticket_1", "comment": "Need more."},
            ),
        )
    )

    assert result.status == "failed"
    assert result.reason_code == "invalid_action_payload"
    assert result.card["details"] == {"invalid_fields": ["resolution_payload.missing_fields"]}


def test_dispatcher_rejects_expired_action_token_before_approval_service(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    Teams approval dispatcher 必须先消费 task_action_token_validator 的生命周期判断。
    token 已过期时不能调用审批服务，也不能返回 200 伪成功。
    """

    calls: list[dict[str, object]] = []

    def fake_approve(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            message="Approval approved.",
            ticket=SimpleNamespace(id="approval_ticket_1", status="approved"),
        )

    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher_executor.approve_expense_approval",
        fake_approve,
    )
    _seed_action_token_db(tmp_path, monkeypatch)

    result = dispatch_approval_task_action_from_teams(
        TeamsActionDispatchContext(
            binding=_binding(),
            payload=_payload(expires_at="2020-01-01T00:00:00Z"),
        )
    )

    assert result.status == "failed"
    assert result.reason_code == "expired"
    assert result.card["reason_code"] == "expired"
    assert calls == []


def test_dispatcher_rejects_forged_action_token_against_current_job_item(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    payload 即使字段自洽，也必须和当前 job_item 的 action_token 匹配；
    否则拥有审批权限的 Teams 用户仍可能用伪造 token 推进审批状态。
    """

    calls: list[dict[str, object]] = []

    def fake_approve(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            message="Approval approved.",
            ticket=SimpleNamespace(id="approval_ticket_1", status="approved"),
        )

    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher_executor.approve_expense_approval",
        fake_approve,
    )
    expires_at = _seed_action_token_db(
        tmp_path,
        monkeypatch,
        action_token="current-token-from-db",
    )

    result = dispatch_approval_task_action_from_teams(
        TeamsActionDispatchContext(
            binding=_binding(),
            payload=_payload(action_token="forged-token", expires_at=expires_at),
        )
    )

    assert result.status == "failed"
    assert result.reason_code == "action_token_mismatch"
    assert result.card["reason_code"] == "action_token_mismatch"
    assert calls == []


def test_dispatcher_rejects_actor_ref_mismatch_against_current_job(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    同角色用户不能只凭 token 推进别人当前待办；required_actor_ref 必须匹配
    resolver 恢复出的绑定 user_id。
    """

    calls: list[dict[str, object]] = []

    def fake_approve(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            message="Approval approved.",
            ticket=SimpleNamespace(id="approval_ticket_1", status="approved"),
        )

    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher_executor.approve_expense_approval",
        fake_approve,
    )
    expires_at = _seed_action_token_db(
        tmp_path,
        monkeypatch,
        required_actor_ref="user_owner_other",
    )

    result = dispatch_approval_task_action_from_teams(
        TeamsActionDispatchContext(
            binding=_binding(),
            payload=_payload(expires_at=expires_at),
        )
    )

    assert result.status == "failed"
    assert result.reason_code == "wrong_actor_rejected"
    assert calls == []


def test_dispatcher_rejects_non_actionable_job_state_before_approval_service(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    终态或非 requires_user_action 的任务不能继续消费旧 action token。
    """

    calls: list[dict[str, object]] = []

    def fake_approve(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            message="Approval approved.",
            ticket=SimpleNamespace(id="approval_ticket_1", status="approved"),
        )

    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher_executor.approve_expense_approval",
        fake_approve,
    )
    expires_at = _seed_action_token_db(
        tmp_path,
        monkeypatch,
        job_state="succeeded",
        job_item_state="succeeded",
    )

    result = dispatch_approval_task_action_from_teams(
        TeamsActionDispatchContext(
            binding=_binding(),
            payload=_payload(expires_at=expires_at),
        )
    )

    assert result.status == "failed"
    assert result.reason_code == "late_action_rejected"
    assert calls == []


def test_dispatcher_rejects_racing_callback_before_approval_service(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    模拟另一个 callback 在 token 校验后、审批服务调用前已经 CAS 预占 token。
    当前请求必须在 reserve 阶段失败，不能继续写审批日志或发通知。
    """

    calls: list[dict[str, object]] = []

    def fake_approve(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        return SimpleNamespace(
            message="Approval approved.",
            ticket=SimpleNamespace(id="approval_ticket_1", status="approved"),
        )

    def fake_validate(**kwargs: object) -> None:
        _ = kwargs
        with get_engine().begin() as connection:
            connection.execute(
                job_items.update()
                .where(job_items.c.id == "job_item_approval_1")
                .values(task_state=TaskState.RUNNING.value, action_token=None)
            )
            connection.execute(
                jobs.update()
                .where(jobs.c.id == "job_approval_1")
                .values(task_state=TaskState.RUNNING.value)
            )
        return None

    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher_executor.approve_expense_approval",
        fake_approve,
    )
    monkeypatch.setattr(
        "keeya_api.application.approval_action_dispatcher._validate_action_token_payload",
        fake_validate,
    )
    expires_at = _seed_action_token_db(tmp_path, monkeypatch)

    result = dispatch_approval_task_action_from_teams(
        TeamsActionDispatchContext(
            binding=_binding(),
            payload=_payload(expires_at=expires_at),
        )
    )

    assert result.status == "failed"
    assert result.reason_code == "lock_lost"
    assert calls == []
