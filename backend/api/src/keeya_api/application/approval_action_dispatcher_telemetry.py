from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import uuid4

from sqlalchemy.engine import Connection

from keeya_api.application.approval_action_dispatcher_models import ReservedApprovalActionToken
from keeya_api.application.approval_action_dispatcher_validator import (
    int_value,
    mapping_value,
    string_value,
)
from keeya_api.application.task_action_token_validator import (
    build_action_token_lifecycle_audit_reason,
)
from keeya_domain import RequestSource
from migrations.schema import audit_logs


def insert_action_token_consumed_audit(
    *,
    connection: Connection,
    reserved_token: ReservedApprovalActionToken,
    actor_user_id: str,
    payload: Mapping[str, object],
    occurred_at: datetime,
) -> None:
    """写入审批 action token 成功消费审计行。"""

    action_type = string_value(payload.get("action_type"))
    connection.execute(
        audit_logs.insert().values(
            id=f"audit_{uuid4().hex}",
            company_id=reserved_token.company_id,
            actor_id=actor_user_id,
            actor_role=string_value(payload.get("actor_role")),
            action="task.action_token.consumed",
            object_type="job_item",
            object_id=reserved_token.job_item_id,
            request_source=RequestSource.BOT_CARD.value,
            job_id=reserved_token.job_id,
            reason=build_action_token_lifecycle_audit_reason(
                company_id=reserved_token.company_id,
                job_id=reserved_token.job_id,
                job_item_id=reserved_token.job_item_id,
                job_version=reserved_token.job_version,
                message_version=int_value(payload.get("message_version")),
                object_version=string_value(payload.get("object_version")),
                action_type=action_type,
                action_token=reserved_token.action_token,
                actor_id=actor_user_id,
                actor_role=string_value(payload.get("actor_role")),
                resume_target=reserved_token.resume_target,
                reason_code="action_token_consumed",
                job_type=reserved_token.job_type,
                occurred_at=occurred_at,
                expires_at=reserved_token.action_expires_at,
                resolution_payload=mapping_value(payload.get("resolution_payload")),
            ),
            created_at=occurred_at,
        )
    )


__all__ = ["insert_action_token_consumed_audit"]
