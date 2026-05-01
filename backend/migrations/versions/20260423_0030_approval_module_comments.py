"""Add approval-module table/column comments for PostgreSQL.

中文说明：
把审批模块主链路涉及的表与字段中文注释写入 PostgreSQL 元数据（COMMENT ON），
便于在远程库直接查看表意图、字段语义与状态值口径。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# 中文注释：远端已经占用了 `20260423_0029`（source_files_original_filename），
# 这里改为顺延到 `20260423_0030` 并依赖远端 `0029`，避免 revision id 重复。
revision = "20260423_0030"
down_revision = "20260423_0029"
branch_labels = None
depends_on = None

_TABLE_COMMENTS: dict[str, str] = {
    "users": "用户账号主表，保存登录身份与账号状态。",
    "user_company_access": "用户-公司成员关系表，决定公司内角色与权限边界。",
    "source_files": "源文件元数据表，审批证据与OCR输入的文件真相源。",
    "invoices": "OCR发票/凭证结构化结果表，审批证据可消费性判定依赖该表。",
    "jobs": "异步任务主表，审批卡片动作和任务状态推进以此为真相源。",
    "job_items": "任务步骤表，action token并发校验与步骤级状态在此落库。",
    "notifications": "任务通知表，消息版本与去重键用于防重放与去重。",
    "audit_logs": "审计日志表，记录审批动作、权限拒绝和token消费等关键事件。",
    "approval_tickets": "审批主表，承载审批单当前状态与关键追溯锚点。",
    "approval_action_logs": "审批动作日志表，记录谁在何时做了什么动作。",
    "approval_rule_hits": "审批规则命中与上下文快照表，用于解释与审计追溯。",
}

_COLUMN_COMMENTS: dict[str, dict[str, str]] = {
    "users": {
        "id": "主键：用户ID。",
        "email": "登录邮箱（全局唯一）。",
        "password_hash": "密码哈希，允许为空以兼容免密登录。",
        "name": "用户显示名。",
        "is_active": "账号是否启用（true=启用，false=禁用）。",
        "last_login_at": "最近登录时间。",
        "created_at": "创建时间。",
    },
    "user_company_access": {
        "id": "主键：成员关系ID。",
        "company_id": "关联公司ID。",
        "user_id": "关联用户ID。",
        "role": "公司内角色（owner/finance/employee/department_head/external_reviewer/system）。",
        "invited_by": "邀请人用户ID。",
        "granted_at": "授权生效时间。",
    },
    "source_files": {
        "id": "主键：源文件ID。",
        "company_id": "文件所属公司ID。",
        "storage_key": "对象存储键，唯一定位文件实体。",
        "original_filename": "原始文件名（用于展示和追溯）。",
        "mime_type": "MIME类型（文件内容类型）。",
        "file_size": "文件大小（字节）。",
        "checksum": "文件内容校验和，用于幂等与防重复。",
        "source_channel": "上传来源渠道（desktop/team_bot/share/system）。",
        "uploader_id": "上传人用户ID，系统代传可为空。",
        "preview_url": "预览地址。",
        "download_url": "下载地址。",
        "created_at": "创建时间。",
        "updated_at": "更新时间。",
    },
    "invoices": {
        "id": "主键：发票记录ID。",
        "company_id": "发票所属公司ID。",
        "source_file_id": "来源文件ID（审批证据锚点）。",
        "verification_status": "校验状态（pending/PASS/WARN/FAIL）。",
        "confirmation_status": (
            "财务确认状态（confirmed/pending_review/pending_upload/rejected，"
            "兼容旧值pending）。"
        ),
        "supplier_name": "供应商名称。",
        "invoice_number": "发票号。",
        "invoice_date": "发票日期。",
        "invoice_amount_minor": "发票金额（分）。",
        "currency": "币种（ISO 4217，如EUR）。",
        "suggested_category_id": "建议分类ID。",
        "suggested_pcg_code": "建议PCG科目编码。",
        "line_items_json": "行项目明细JSON。",
        "ocr_confidence": "OCR置信度（提示值，不等同业务可信）。",
        "invoice_status": "业务状态（常见值：pending_confirmation/confirmed/pending）。",
        "created_at": "创建时间。",
        "updated_at": "更新时间。",
    },
    "jobs": {
        "id": "主键：任务ID。",
        "company_id": "任务所属公司ID。",
        "job_type": "任务类型（审批链路常见approval）。",
        "source_channel": "任务来源（desktop/team_bot/share/system）。",
        "initiator_id": "发起人用户ID。",
        "required_actor_role": "当前要求处理角色。",
        "required_actor_ref": "当前要求处理人（用户ID，可为空）。",
        "business_ref_type": "业务对象类型（审批链路常见approval_ticket）。",
        "business_ref_id": "业务对象ID。",
        "task_state": (
            "任务状态（pending/queued/running/requires_user_action/"
            "succeeded/failed/cancelled/expired）。"
        ),
        "verification_status": "可信状态（pending/PASS/WARN/FAIL）。",
        "dedupe_key": "幂等去重键。",
        "job_version": "任务版本号（并发控制）。",
        "latest_message": "最新任务摘要消息。",
        "deadline_at": "截止时间。",
        "expire_at": "过期时间。",
        "attempt_count": "已尝试次数。",
        "max_attempts": "最大尝试次数。",
        "retryable": "是否允许重试。",
        "cancel_requested": "是否已请求取消。",
        "cancel_requested_by": "请求取消的用户ID。",
        "superseded_by_job_id": "被替代时的新任务ID。",
        "timeout_reason": "超时原因。",
        "failure_reason": "失败原因。",
        "expired_reason": "过期原因。",
        "current_job_item_id": "当前执行步骤ID（关联job_items.id）。",
        "started_at": "开始执行时间。",
        "finished_at": "完成时间。",
        "created_at": "创建时间。",
        "updated_at": "更新时间。",
    },
    "job_items": {
        "id": "主键：任务步骤ID。",
        "job_id": "所属任务ID。",
        "item_key": "步骤键（逻辑步骤名）。",
        "seq_no": "步骤序号（同item_key可多次重入）。",
        "task_state": (
            "步骤状态（pending/queued/running/requires_user_action/"
            "succeeded/failed/cancelled/expired）。"
        ),
        "job_version": "对应任务版本号。",
        "attempt_count": "当前步骤已尝试次数。",
        "max_attempts": "当前步骤最大尝试次数。",
        "retryable": "当前步骤是否允许重试。",
        "blocked_action_type": "阻塞动作类型（如approve_request/return_for_supplement）。",
        "action_token": "人工动作令牌（防重放）。",
        "action_expires_at": "动作令牌过期时间。",
        "resume_target": "恢复执行目标（通常是步骤路由名）。",
        "lease_owner": "worker租约持有者。",
        "lease_expires_at": "worker租约过期时间。",
        "heartbeat_at": "worker心跳时间。",
        "last_error": "最近一次错误信息。",
        "started_at": "步骤开始时间。",
        "finished_at": "步骤完成时间。",
        "created_at": "创建时间。",
        "updated_at": "更新时间。",
    },
    "notifications": {
        "id": "主键：通知ID。",
        "company_id": "通知所属公司ID。",
        "job_id": "关联任务ID。",
        "recipient_id": "接收人标识（用户ID或角色标识）。",
        "channel": "通知渠道（desktop/team_bot/share/system）。",
        "event_type": "事件类型（如requires_user_action/completed）。",
        "job_type": "任务类型快照。",
        "task_state": (
            "发送时任务状态（pending/queued/running/requires_user_action/"
            "succeeded/failed/cancelled/expired）。"
        ),
        "object_type": "业务对象类型。",
        "object_id": "业务对象ID。",
        "summary": "通知摘要。",
        "required_actor_role": "当前待处理角色。",
        "next_action": "下一步动作编码。",
        "deeplink_url": "前端跳转地址。",
        "deadline_at": "动作截止时间。",
        "message_version": "消息版本号（与action token共同防重放）。",
        "dedupe_key": "幂等去重键。",
        "created_at": "创建时间。",
    },
    "audit_logs": {
        "id": "主键：审计日志ID。",
        "company_id": "审计所属公司ID。",
        "actor_id": "操作人ID。",
        "actor_role": "操作人角色。",
        "action": "审计动作编码（如task.action_token.consumed）。",
        "object_type": "被操作对象类型。",
        "object_id": "被操作对象ID。",
        "request_source": "请求来源（chat/bot_card/page_action/webhook/scheduler）。",
        "job_id": "关联任务ID（非任务事件可为空）。",
        "reason": "详细原因（通常是JSON字符串）。",
        "created_at": "创建时间。",
    },
    "approval_tickets": {
        "id": "主键：审批单ID。",
        "company_id": "审批单所属公司ID。",
        "ticket_type": "审批单类型（expense/external_service_purchase）。",
        "source_doc_id": "上游业务单据或证据锚点（兼容invoice/source_file）。",
        "status": (
            "审批状态（draft/pending_finance/pending_owner/approved/rejected/"
            "pending_supplemental/closed）。"
        ),
        "current_node": (
            "当前节点（draft/department_review/finance_review/owner_review/"
            "applicant_supplement/approval_completed/archived/rejected）。"
        ),
        "applicant_id": "申请人用户ID。",
        "amount_minor": "申请金额（分）。",
        "currency": "币种（ISO 4217，如EUR）。",
        "source_channel": "申请来源渠道（desktop/team_bot/share/system）。",
        "counterparty_name": "对方主体名称（收款方/供应商等）。",
        "expected_date": "预计处理日期。",
        "due_date": "截止日期。",
        "external_reference": "外部系统参考号。",
        "evidence_source_file_ids": "审批证据文件ID列表（source_file_id数组）。",
        "matched_transaction_id": "已匹配银行流水ID。",
        "reconciliation_status": (
            "对账状态（Matched/Partial_Match/Missing_Approval/"
            "Missing_Transaction/Missing_Receipt）。"
        ),
        "match_score": "匹配分数（用于对账解释）。",
        "match_source": "匹配来源（规则/人工/模型等）。",
        "manual_payment_ref": "人工付款参考信息（渠道/流水号/执行人等）。",
        "ticket_version": "并发版本号（补件后递增，审批提交据此做乐观并发校验）。",
        "created_at": "创建时间。",
        "updated_at": "更新时间。",
    },
    "approval_action_logs": {
        "id": "主键：审批动作日志ID。",
        "company_id": "审批所属公司ID。",
        "ticket_id": "关联审批单ID。",
        "node_code": "动作发生节点（finance_review/owner_review/applicant_supplement等）。",
        "approver_id": "动作执行人用户ID（系统动作可为空）。",
        "action": (
            "动作编码（submit/re-submit/approval.approve/approval.reject/"
            "approval.return/approval.close等）。"
        ),
        "comment": "审批意见、驳回原因或退回原因。",
        "acted_at": "动作发生时间。",
    },
    "approval_rule_hits": {
        "id": "主键：规则命中记录ID。",
        "company_id": "审批所属公司ID。",
        "ticket_id": "关联审批单ID。",
        "rule_code": "规则编码（workflow_context_snapshot/ocr_evidence_precheck等）。",
        "hit_result": "命中结果（pass/warning/blocked/context/hit）。",
        "reason": "命中解释说明。",
        "snapshot_json": "规则执行上下文快照JSON（风险标签、阈值、缺失字段等）。",
        "created_at": "记录创建时间。",
    },
}


def _escape_sql_literal(value: str) -> str:
    return value.replace("'", "''")


def _has_table(table_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return table_name in set(inspector.get_table_names())


def _has_column(table_name: str, column_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table_name not in set(inspector.get_table_names()):
        return False
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def _set_table_comment(table_name: str, comment: str) -> None:
    if not _has_table(table_name):
        return
    escaped = _escape_sql_literal(comment)
    op.execute(sa.text(f"COMMENT ON TABLE {table_name} IS '{escaped}'"))


def _set_column_comment(table_name: str, column_name: str, comment: str) -> None:
    # 中文注释：迁移链在历史环境可能停在不同分支，字段集合不完全一致。
    # 为避免注释迁移因“某字段在该环境不存在”而中断，这里改为存在即注释、缺失即跳过。
    if not _has_column(table_name, column_name):
        return
    escaped = _escape_sql_literal(comment)
    op.execute(sa.text(f"COMMENT ON COLUMN {table_name}.{column_name} IS '{escaped}'"))


def _clear_table_comment(table_name: str) -> None:
    if not _has_table(table_name):
        return
    op.execute(sa.text(f"COMMENT ON TABLE {table_name} IS NULL"))


def _clear_column_comment(table_name: str, column_name: str) -> None:
    if not _has_column(table_name, column_name):
        return
    op.execute(sa.text(f"COMMENT ON COLUMN {table_name}.{column_name} IS NULL"))


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for table_name, comment in _TABLE_COMMENTS.items():
        _set_table_comment(table_name, comment)
    for table_name, column_map in _COLUMN_COMMENTS.items():
        for column_name, comment in column_map.items():
            _set_column_comment(table_name, column_name, comment)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for table_name, column_map in _COLUMN_COMMENTS.items():
        for column_name in column_map:
            _clear_column_comment(table_name, column_name)
    for table_name in _TABLE_COMMENTS:
        _clear_table_comment(table_name)
