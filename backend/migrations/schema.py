# ruff: noqa: E501

# 注释规则：
# 1. 每张表定义前必须使用 `# 表：...` 注明表名与业务含义。
# 2. 每个 Column 字段必须写中文注释，默认放在字段行尾。
# 3. 当“字段定义 + 注释”单行超过 120 字符时，注释放在该字段上一行。
# 4. 枚举字段注释需包含所有枚举值。

from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.sql import text

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

metadata = MetaData(naming_convention=NAMING_CONVENTION)

# 表：companies（公司主数据表）
companies = Table(
    "companies",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("name", String(255), nullable=False),  # 字段：name。
    # 国家代码（ISO 3166-1 alpha-2，如 FR/CN/US）。
    Column("country_code", String(2), nullable=False, server_default=text("'FR'")),
    # 企业首次激活与设置页都已经收口到 `companies` 单表，
    # 因此这些字段直接作为企业主数据的一部分持久化，避免 `companies`
    # 与 `settings` 之间出现 1:1 双表 join 和双真相源漂移。
    Column("main_business_code", String(64), nullable=False, server_default=text("'unknown'")),  # 编码字段。
    Column("company_scale_code", String(32), nullable=False, server_default=text("'1_10'")),  # 编码字段。
    Column("default_locale", String(16), nullable=False, server_default=text("'en-US'")),  # 默认语言地区编码（如 en-US/zh-CN）。
    Column("consent_agreed_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：users（用户账号主表）
users = Table(
    "users",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("email", String(320), nullable=False),  # 邮箱地址。
    Column("password_hash", String(255), nullable=True),  # 哈希值字段。
    Column("name", String(255), nullable=True),  # 字段：name。
    Column("is_active", Boolean(), nullable=False, server_default=text("true")),  # 布尔标记（true/false）。
    Column("last_login_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    UniqueConstraint("email"),  # 唯一约束：邮箱不可重复
)

# 表：user_company_access（用户-公司成员关系表）
user_company_access = Table(
    "user_company_access",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),  # 关联用户ID。
    # 公司内角色（owner/finance/employee/department_head/external_reviewer/system）。
    Column("role", String(64), nullable=False),
    Column("invited_by", String(64), nullable=True),  # 字段：invited_by。
    Column("granted_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 时间戳字段。
    UniqueConstraint("company_id", "user_id", name="uq_user_company_access_company_user"),  # 唯一约束：同一公司同一用户只能有一条成员关系
)

# 表：sessions（会话凭证表）
sessions = Table(
    "sessions",
    metadata,
    Column("id", String(128), primary_key=True),  # 主键ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("actor_id", String(64), nullable=False),  # 关联处理人ID。
    Column("actor_type", String(32), nullable=False, server_default=text("'user'")),  # 参与者类型枚举（user/system/team_bot 等）。
    Column("channel", String(32), nullable=False),  # 字段：channel。
    Column("share_scope", JSON(), nullable=True),  # 范围枚举字段（具体取值见业务域枚举定义）。
    Column("expires_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("revoked_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
)

# 中文注释：`chat_sessions` / `chat_messages` 负责沉淀跨页面、跨端可回放的聊天历史。
# 这里把 `channel` 与 `client_platform` 拆开保存：
# 1. `channel` 继续沿用正式鉴权/权限语义，例如 `desktop`、`team_bot`；
# 2. `client_platform` 只表达具体入口端，例如 `web`、`desktop`、`team_bot`；
# 这样既不会污染既有权限链路，也能满足 Main Chat 在 web/desktop 间物理隔离历史。
# 表：chat_sessions（聊天会话归档表）
chat_sessions = Table(
    "chat_sessions",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),  # 关联用户ID。
    Column("agent_id", String(64), nullable=False),  # 关联agentID。
    Column("thread_id", String(128), nullable=False),  # 关联threadID。
    Column("channel", String(32), nullable=False),  # 字段：channel。
    Column("client_platform", String(32), nullable=False),  # 字段：client_platform。
    Column("entry_point", String(32), nullable=False),  # 字段：entry_point。
    Column("session_ref", String(136), nullable=True),  # 外部引用标识。
    # 时间戳字段。
    Column("last_message_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    UniqueConstraint(
        "company_id",
        "user_id",
        "agent_id",
        "thread_id",
        "client_platform",
        "entry_point",
        name="uq_chat_sessions_scope",
    ),
)
Index(
    "ix_chat_sessions_user_recent",
    chat_sessions.c.company_id,
    chat_sessions.c.user_id,
    chat_sessions.c.client_platform,
    chat_sessions.c.entry_point,
    chat_sessions.c.last_message_at,
)

# 表：chat_messages（聊天消息归档表）
chat_messages = Table(
    "chat_messages",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 关联聊天会话ID。
    Column("chat_session_id", String(64), ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False),
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),  # 关联用户ID。
    Column("agent_id", String(64), nullable=False),  # 关联agentID。
    Column("thread_id", String(128), nullable=False),  # 关联threadID。
    Column("channel", String(32), nullable=False),  # 字段：channel。
    Column("client_platform", String(32), nullable=False),  # 字段：client_platform。
    Column("entry_point", String(32), nullable=False),  # 字段：entry_point。
    Column("message_role", String(32), nullable=False),  # 角色枚举字段（常见值：owner/finance/employee/department_head/system 等）。
    Column("sequence_no", Integer(), nullable=False),  # 字段：sequence_no。
    Column("source_message_id", String(128), nullable=True),  # 关联source_messageID。
    Column("content_json", JSON(), nullable=True),  # JSON 结构化数据。
    Column("metadata_json", JSON(), nullable=True),  # JSON 结构化数据。
    Column("payload_json", JSON(), nullable=False),  # JSON 结构化数据。
    Column("text_preview", Text(), nullable=False, server_default=text("''")),  # 字段：text_preview。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    UniqueConstraint(
        "chat_session_id",
        "sequence_no",
        name="uq_chat_messages_session_sequence",
    ),
)
Index(
    "ix_chat_messages_session_sequence",
    chat_messages.c.chat_session_id,
    chat_messages.c.sequence_no,
)
Index(
    "ix_chat_messages_platform_entry",
    chat_messages.c.client_platform,
    chat_messages.c.entry_point,
)

# 邀请模型已经按单表收口到 `company_activation_invitations`。
# 这张表现在既承载首次企业激活前的临时凭证，也保留激活完成后的历史记录；
# 因此需要允许 `company_id` 在 activated 后回填，而不是像旧方案那样删行。
# 表：company_activation_invitations（企业激活邀请表）
company_activation_invitations = Table(
    "company_activation_invitations",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column(
        "company_id",  # 所属公司ID。
        String(64),
        ForeignKey("companies.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("target_email", String(320), nullable=False),  # 邮箱地址。
    Column("invite_code_digest", String(128), nullable=False),  # 摘要值字段。
    # 投递模式枚举（magic_link/manual_code）。
    Column("delivery_mode", String(32), nullable=False, server_default=text("'magic_link'")),
    Column("status", String(32), nullable=False),  # 邀请状态枚举（pending/expired/activated）。
    Column("expires_at", DateTime(timezone=True), nullable=False),  # 时间戳字段。
    Column("sent_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("last_delivery_error", Text(), nullable=True),  # 字段：last_delivery_error。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    CheckConstraint(
        "status IN ('pending', 'expired', 'activated')",
        name="ck_company_activation_invitations_status",
    ),
    CheckConstraint(
        "delivery_mode IN ('magic_link', 'manual_code')",
        name="ck_company_activation_invitations_delivery_mode",
    ),
)

Index(
    "ux_company_activation_invitations_active_target_email",
    company_activation_invitations.c.target_email,
    unique=True,
    sqlite_where=company_activation_invitations.c.status == "pending",
    postgresql_where=company_activation_invitations.c.status == "pending",
)

Index(
    "ux_company_activation_invitations_pending_code_digest",
    company_activation_invitations.c.invite_code_digest,
    unique=True,
    sqlite_where=company_activation_invitations.c.status == "pending",
    postgresql_where=company_activation_invitations.c.status == "pending",
)

# 表：auth_login_challenges（登录挑战记录表）
auth_login_challenges = Table(
    "auth_login_challenges",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=True),  # 关联用户ID。
    Column("email", String(320), nullable=False),  # 邮箱地址。
    Column("challenge_type", String(32), nullable=False),  # 挑战类型枚举（magic_link/otp 等）。
    Column("secret_hash", String(128), nullable=False),  # 哈希值字段。
    Column("status", String(32), nullable=False),  # 挑战状态枚举（pending/consumed/expired/failed）。
    Column("expires_at", DateTime(timezone=True), nullable=False),  # 时间戳字段。
    Column("consumed_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("attempt_count", Integer(), nullable=False, server_default=text("0")),  # 计数字段。
    Column("max_attempts", Integer(), nullable=False, server_default=text("5")),  # 字段：max_attempts。
    Column("delivery_count", Integer(), nullable=False, server_default=text("1")),  # 计数字段。
    Column("last_sent_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column(
        "superseded_by_challenge_id",  # 关联superseded_by_challengeID。
        String(64),
        ForeignKey("auth_login_challenges.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
)

Index(
    "ux_auth_login_challenges_active_email_type",
    auth_login_challenges.c.company_id,
    auth_login_challenges.c.email,
    auth_login_challenges.c.challenge_type,
    unique=True,
    sqlite_where=auth_login_challenges.c.status == "issued",
)

# 表：teams_user_bindings（Teams 用户绑定表）
teams_user_bindings = Table(
    "teams_user_bindings",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),  # 关联用户ID。
    Column("teams_user_id", String(128), nullable=False),  # 关联teams_userID。
    Column("binding_id", String(320), nullable=True),  # 关联bindingID。
    Column("teams_tenant_id", String(128), nullable=True),  # 关联teams_tenantID。
    Column("teams_object_id", String(128), nullable=True),  # 关联teams_objectID。
    Column("teams_conversation_id", String(128), nullable=True),  # 关联teams_conversationID。
    Column("teams_user_name", String(255), nullable=True),  # 名称字段。
    Column("teams_email", String(320), nullable=True),  # 邮箱地址。
    Column("teams_user_principal_name", String(320), nullable=True),  # 名称字段。
    Column("teams_department", String(255), nullable=True),  # 字段：teams_department。
    Column("teams_job_title", String(255), nullable=True),  # 字段：teams_job_title。
    Column("manager_binding_id", String(320), nullable=True),  # 关联manager_bindingID。
    Column("manager_teams_user_id", String(128), nullable=True),  # 关联manager_teams_userID。
    Column("manager_name", String(255), nullable=True),  # 名称字段。
    Column("manager_email", String(320), nullable=True),  # 邮箱地址。
    Column("teams_photo_storage_key", String(512), nullable=True),  # 业务键/幂等键。
    Column("teams_profile_synced_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("teams_account_enabled", Boolean(), nullable=True),  # 字段：teams_account_enabled。
    Column("teams_office_location", String(255), nullable=True),  # 字段：teams_office_location。
    Column("teams_employee_id", String(128), nullable=True),  # 关联teams_employeeID。
    Column("conversation_reference", JSON(), nullable=True),  # 字段：conversation_reference。
    # 绑定状态枚举（active/inactive/revoked）。
    Column("binding_status", String(64), nullable=False, server_default=text("'active'")),
    # 绑定匹配来源枚举（tid_oid/email/manual 等）。
    Column("matched_by", String(64), nullable=False, server_default=text("'tid_oid'")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    UniqueConstraint("company_id", "user_id", name="uq_teams_user_bindings_company_user"),
    UniqueConstraint(
        "company_id",
        "teams_user_id",
        name="uq_teams_user_bindings_company_teams_user",
    ),
)
Index(
    "ux_teams_user_bindings_company_binding_id_not_null",
    teams_user_bindings.c.company_id,
    teams_user_bindings.c.binding_id,
    unique=True,
    sqlite_where=teams_user_bindings.c.binding_id.is_not(None),
    postgresql_where=teams_user_bindings.c.binding_id.is_not(None),
)

# 表：company_teams_integrations（公司 Teams 集成配置表）
company_teams_integrations = Table(
    "company_teams_integrations",
    metadata,
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True),  # 所属公司ID。
    Column("teams_tenant_id", String(128), nullable=False),  # 关联teams_tenantID。
    Column("client_id", String(128), nullable=False),  # 关联clientID。
    Column("secret_ciphertext", Text(), nullable=False),  # 字段：secret_ciphertext。
    Column("secret_last_four", String(8), nullable=False),  # 字段：secret_last_four。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("connection_status", String(32), nullable=False, server_default=text("'configured'")),
    Column("last_synced_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("last_sync_error", Text(), nullable=True),  # 字段：last_sync_error。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：team_sync_runs（Teams 同步运行记录表）
team_sync_runs = Table(
    "team_sync_runs",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("status", String(32), nullable=False),  # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("started_at", DateTime(timezone=True), nullable=False),  # 时间戳字段。
    Column("finished_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("imported_count", Integer(), nullable=False, server_default=text("0")),  # 计数字段。
    Column("updated_count", Integer(), nullable=False, server_default=text("0")),  # 计数字段。
    Column("failed_count", Integer(), nullable=False, server_default=text("0")),  # 计数字段。
    Column("error_message", Text(), nullable=True),  # 字段：error_message。
)

IDENTITY_TABLE_NAMES: tuple[str, ...] = tuple(metadata.tables.keys())

# 表：source_files（源文件元数据表）
source_files = Table(
    "source_files",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("storage_key", String(512), nullable=False),  # 业务键/幂等键。
    Column("original_filename", String(255), nullable=True),  # 字段：original_filename。
    Column("mime_type", String(255), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("file_size", Integer(), nullable=False),  # 字段：file_size。
    Column("checksum", String(128), nullable=False, index=True),  # 字段：checksum。
    Column("source_channel", String(32), nullable=False),  # 字段：source_channel。
    Column("uploader_id", String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True),  # 关联uploaderID。
    Column("preview_url", Text(), nullable=True),  # 访问地址。
    Column("download_url", Text(), nullable=True),  # 访问地址。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    UniqueConstraint("storage_key", name="uq_source_files_storage_key"),  # 唯一约束：storage_key 不可重复
)

# 表：bank_accounts（银行账户主数据表）
bank_accounts = Table(
    "bank_accounts",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("display_name", String(255), nullable=False),  # 名称字段。
    Column("enterprise_type", String(32), nullable=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    # 国家代码（ISO 3166-1 alpha-2，如 FR/CN/US）。
    Column("country_code", String(2), nullable=False, server_default=text("'FR'")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：invoices（发票结构化结果表）
invoices = Table(
    "invoices",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联源文件ID。
    Column("source_file_id", String(64), ForeignKey("source_files.id", ondelete="CASCADE"), nullable=False, index=True),
    # 校验状态枚举（pending/PASS/WARN/FAIL）。
    Column("verification_status", String(16), nullable=False, server_default=text("'pending'")),
    # 财务确认状态枚举（confirmed/pending_review/pending_upload/rejected，兼容 pending）。
    Column("confirmation_status", String(32), nullable=False, server_default=text("'pending'")),
    Column("supplier_name", String(255), nullable=True),  # 名称字段。
    Column("invoice_number", String(128), nullable=True),  # 字段：invoice_number。
    Column("invoice_date", DateTime(timezone=True), nullable=True),  # 字段：invoice_date。
    Column("invoice_amount_minor", Integer(), nullable=True),  # 金额最小货币单位值（如分）。
    Column("currency", String(3), nullable=False, server_default=text("'EUR'")),  # 币种枚举（如 EUR/USD/CNY）。
    Column("suggested_category_id", String(64), nullable=True),  # 关联suggested_categoryID。
    Column("suggested_pcg_code", String(16), nullable=True),  # 编码字段。
    Column("line_items_json", JSON(), nullable=True),  # JSON 结构化数据。
    Column("ocr_confidence", Float(), nullable=True),  # 字段：ocr_confidence。
    # 发票业务状态枚举（pending_confirmation/confirmed/pending 等）。
    Column("invoice_status", String(32), nullable=False, server_default=text("'pending_confirmation'")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：transactions（银行流水表）
transactions = Table(
    "transactions",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联银行账户ID。
    Column("bank_account_id", String(64), ForeignKey("bank_accounts.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联源文件ID。
    Column("source_file_id", String(64), ForeignKey("source_files.id", ondelete="SET NULL"), nullable=True, index=True),
    Column("booked_at", DateTime(timezone=True), nullable=False),  # 时间戳字段。
    Column("amount_minor", Integer(), nullable=False),  # 金额最小货币单位值（如分）。
    Column("currency", String(3), nullable=False, server_default=text("'EUR'")),  # 币种枚举（如 EUR/USD/CNY）。
    Column("counterparty_name", String(255), nullable=True),  # 名称字段。
    Column("description", Text(), nullable=True),  # 字段：description。
    Column("bank_reference", String(255), nullable=True),  # 字段：bank_reference。
    # 对账状态枚举（pending/matched/partial/unmatched 等）。
    Column("reconciliation_status", String(32), nullable=False, server_default=text("'pending'")),
    Column("original_currency", String(3), nullable=True),  # 字段：original_currency。
    Column("original_amount_minor", Integer(), nullable=True),  # 金额最小货币单位值（如分）。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：pcg_categories（PCG 科目字典表）
pcg_categories = Table(
    "pcg_categories",
    metadata,
    Column("pcg_code", String(16), primary_key=True),  # 编码字段。
    Column("pcg_class", Integer(), nullable=False),  # 字段：pcg_class。
    # 字段：accounting_standard。
    Column("accounting_standard", String(32), nullable=False, server_default=text("'PCG_2026'")),
    Column("chart_version", String(32), nullable=False, server_default=text("'2026.01'")),  # 版本号字段。
    Column("label_fr", Text(), nullable=False),  # 字段：label_fr。
    Column("label_en", Text(), nullable=True),  # 字段：label_en。
    Column("label_zh", Text(), nullable=True),  # 字段：label_zh。
    Column("display_name_sme", Text(), nullable=False),  # 字段：display_name_sme。
    Column("display_name_fr", Text(), nullable=False),  # 字段：display_name_fr。
    Column("display_name_en", Text(), nullable=True),  # 字段：display_name_en。
    Column("display_name_zh", Text(), nullable=True),  # 字段：display_name_zh。
    Column("balance_direction", String(16), nullable=True),  # 字段：balance_direction。
    Column("needs_invoice", Boolean(), nullable=False, server_default=text("true")),  # 字段：needs_invoice。
    Column("industry_scope", JSON(), nullable=False, server_default=text("'[\"generic\"]'")),  # 范围枚举字段（具体取值见业务域枚举定义）。
    Column("report_bucket", String(64), nullable=True),  # 字段：report_bucket。
    # 字段：allow_manual_classification。
    Column("allow_manual_classification", Boolean(), nullable=False, server_default=text("true")),
    Column("legal_ref", Text(), nullable=True),  # 外部引用标识。
    Column("icon", String(32), nullable=True),  # 字段：icon。
    Column("color", String(32), nullable=True),  # 字段：color。
    Column("is_active", Boolean(), nullable=False, server_default=text("true")),  # 布尔标记（true/false）。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：company_accounting_profiles（公司会计档案表）
company_accounting_profiles = Table(
    "company_accounting_profiles",
    metadata,
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True),  # 所属公司ID。
    # 国家代码（ISO 3166-1 alpha-2，如 FR/CN/US）。
    Column("country_code", String(2), nullable=False, server_default=text("'FR'")),
    # 字段：accounting_standard。
    Column("accounting_standard", String(32), nullable=False, server_default=text("'PCG_2026'")),
    Column("chart_version", String(32), nullable=False, server_default=text("'2026.01'")),  # 版本号字段。
    Column("report_regime", String(16), nullable=False, server_default=text("'abrege'")),  # 字段：report_regime。
    Column("industry_type", String(64), nullable=False, server_default=text("'generic'")),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("functional_currency", String(3), nullable=False, server_default=text("'EUR'")),  # 字段：functional_currency。
    # 字段：fiscal_year_start。
    Column("fiscal_year_start", String(10), nullable=False, server_default=text("'2025-01-01'")),
    Column("notes", Text(), nullable=True),  # 字段：notes。
    Column("is_active", Boolean(), nullable=False, server_default=text("true")),  # 布尔标记（true/false）。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：preset_keyword_rules（预置关键词规则表）
preset_keyword_rules = Table(
    "preset_keyword_rules",
    metadata,
    Column("rule_id", String(64), primary_key=True),  # 关联规则ID。
    Column("rule_name", Text(), nullable=False),  # 名称字段。
    Column("keywords", JSON(), nullable=False),  # 字段：keywords。
    # 字段：match_field。
    Column("match_field", String(32), nullable=False, server_default=text("'counterparty_or_description'")),
    Column("match_mode", String(16), nullable=False, server_default=text("'contains_any'")),  # 模式枚举字段（具体取值见业务域枚举定义）。
    # 编码字段。
    Column("default_pcg_code", String(16), ForeignKey("pcg_categories.pcg_code", ondelete="RESTRICT"), nullable=False),
    Column("confidence", Float(), nullable=False),  # 字段：confidence。
    Column("priority", Integer(), nullable=False, server_default=text("100")),  # 字段：priority。
    Column("source_scope", String(16), nullable=False, server_default=text("'system'")),  # 范围枚举字段（具体取值见业务域枚举定义）。
    Column("notes", Text(), nullable=True),  # 字段：notes。
    Column("is_active", Boolean(), nullable=False, server_default=text("true")),  # 布尔标记（true/false）。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：preset_keyword_rule_overrides（预置规则覆盖表）
preset_keyword_rule_overrides = Table(
    "preset_keyword_rule_overrides",
    metadata,
    # 中文注释：生产 PostgreSQL 正式表已经收口为 `override_id BIGSERIAL`。
    # 这里必须与正式库结构保持一致，否则 SQLAlchemy 在 `select(table)` 时会继续
    # 生成 `preset_keyword_rule_overrides.id` 这样的错误列名，触发运行时 500。
    # SQLite 测试库则降级成 `INTEGER PRIMARY KEY` 以保留自增行为。
    Column(
        "override_id",
        BigInteger().with_variant(Integer(), "sqlite"),
        primary_key=True,
        autoincrement=True,
    ),
    Column("rule_id", String(64), ForeignKey("preset_keyword_rules.rule_id", ondelete="CASCADE"), nullable=False),
    Column("industry_type", String(64), nullable=False),
    Column("override_pcg_code", String(16), ForeignKey("pcg_categories.pcg_code", ondelete="RESTRICT"), nullable=False),
    Column("confidence_override", Numeric(4, 3), nullable=True),
    Column("priority_override", Integer(), nullable=True),
    Column("override_reason", Text(), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
    CheckConstraint(
        "confidence_override >= 0 AND confidence_override <= 1",
        name="preset_keyword_rule_overrides_confidence_override_check",
    ),
    UniqueConstraint("rule_id", "industry_type", name="uq_rule_industry_override"),
)
Index(
    "idx_preset_keyword_rule_overrides_industry",
    preset_keyword_rule_overrides.c.industry_type,
)

# 表：classifications（分类结果表）
classifications = Table(
    "classifications",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联流水ID。
    Column("transaction_id", String(64), ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联发票ID。
    Column("invoice_id", String(64), ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, index=True),
    Column("pcg_code", String(16), nullable=True),  # 编码字段。
    Column("pcg_name_fr", Text(), nullable=True),  # 字段：pcg_name_fr。
    Column("pcg_name_en", Text(), nullable=True),  # 字段：pcg_name_en。
    Column("pcg_name_zh", Text(), nullable=True),  # 字段：pcg_name_zh。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("classification_status", String(32), nullable=False, server_default=text("'pending'")),
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("reconciliation_status", String(32), nullable=True),
    Column("confidence", Float(), nullable=True),  # 字段：confidence。
    Column("source", String(32), nullable=True),  # 字段：source。
    Column("reasoning", Text(), nullable=True),  # 字段：reasoning。
    # 关联matched_ruleID。
    Column("matched_rule_id", String(64), ForeignKey("preset_keyword_rules.rule_id", ondelete="SET NULL"), nullable=True),
    Column("industry_type", String(64), nullable=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("created_by", String(32), nullable=False, server_default=text("'system'")),  # 字段：created_by。
    Column("version_no", Integer(), nullable=False, server_default=text("1")),  # 字段：version_no。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("status", String(32), nullable=False, server_default=text("'pending'")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    UniqueConstraint("transaction_id", name="uq_classifications_transaction_id"),
)

# 表：reconciliation_links（对账关联表）
reconciliation_links = Table(
    "reconciliation_links",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联流水ID。
    Column("transaction_id", String(64), ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联发票ID。
    Column("invoice_id", String(64), ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, index=True),
    Column("approval_ticket_id", String(64), nullable=True, index=True),  # 关联approval_ticketID。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("status", String(32), nullable=False, server_default=text("'pending'")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 中文注释：这里显式把匹配表的正式语义收敛为“审批单 <-> 银行流水”的匹配留痕。
# 审批单关联了哪些票据证据，统一回到 `approval_tickets.evidence_source_file_ids`
# 与 OCR evidence resolver 解析，不再在匹配表里复制单张 invoice 外键。
# 表：approval_transaction_matches（审批单-流水匹配表）
approval_transaction_matches = Table(
    "approval_transaction_matches",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联approval_ticketID。
    Column("approval_ticket_id", String(64), ForeignKey("approval_tickets.id", ondelete="SET NULL"), nullable=True, index=True),
    # 关联流水ID。
    Column("transaction_id", String(64), ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True, index=True),
    Column("batch_id", String(64), nullable=True, index=True),  # 关联批次ID。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("match_status", String(32), nullable=False),
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("reconciliation_status", String(32), nullable=False),
    Column("score", Float(), nullable=True),  # 字段：score。
    Column("match_confidence", String(16), nullable=True),  # 字段：match_confidence。
    Column("match_source", String(32), nullable=True),  # 字段：match_source。
    Column("candidate_rank", Integer(), nullable=True),  # 字段：candidate_rank。
    Column("collision_group_key", String(128), nullable=True),  # 业务键/幂等键。
    Column("notes", Text(), nullable=True),  # 字段：notes。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：reconciliation_allocations（对账分摊明细表）
reconciliation_allocations = Table(
    "reconciliation_allocations",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("allocation_group_id", String(64), nullable=False, index=True),  # 关联allocation_groupID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("source_object_type", String(64), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("source_object_id", String(64), nullable=False),  # 关联source_objectID。
    Column("source_line_id", String(64), nullable=False, server_default=text("''")),  # 关联凭证级分摊行ID。
    Column("approval_ticket_id", String(64), ForeignKey("approval_tickets.id", ondelete="CASCADE"), nullable=True, index=True),
    Column("invoice_id", String(64), ForeignKey("invoices.id", ondelete="SET NULL"), nullable=True, index=True),
    Column("source_file_id", String(64), ForeignKey("source_files.id", ondelete="SET NULL"), nullable=True, index=True),
    # 关联bank_transactionID。
    Column("bank_transaction_id", String(64), ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("allocated_amount_minor", Integer(), nullable=False),  # 金额最小货币单位值（如分）。
    Column("currency", String(3), nullable=False, server_default=text("'EUR'")),  # 币种枚举（如 EUR/USD/CNY）。
    Column("allocation_direction", String(16), nullable=False),  # 字段：allocation_direction。
    Column("allocated_pcg_code", String(16), nullable=True),  # 凭证级人工/自动确认科目。
    Column("allocation_basis", String(32), nullable=True),  # 金额分摊依据。
    Column("match_mode", String(16), nullable=False),  # 模式枚举字段（具体取值见业务域枚举定义）。
    Column("match_evidence_json", JSON(), nullable=True),  # JSON 结构化数据。
    Column("confidence", Float(), nullable=True),  # 字段：confidence。
    Column("confirmed_by", String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True),  # 字段：confirmed_by。
    Column("confirmed_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("status", String(16), nullable=False, server_default=text("'draft'")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    UniqueConstraint(
        "company_id",
        "allocation_group_id",
        "source_object_type",
        "source_object_id",
        "source_line_id",
        "bank_transaction_id",
        name="uq_reconciliation_allocations_group_source_line_bank_txn",
    ),
)
# AI 编辑注释：分摊真相可能通过 approval_ticket_id 或 source_object_id 绑定审批单。
# 两条复合索引分别支撑这两种正式关系，避免列表页用 OR 条件拖慢清账状态汇总。
Index(
    "ix_reconciliation_allocations_company_status_approval_ticket",
    reconciliation_allocations.c.company_id,
    reconciliation_allocations.c.status,
    reconciliation_allocations.c.approval_ticket_id,
)
Index(
    "ix_reconciliation_allocations_company_status_source_object",
    reconciliation_allocations.c.company_id,
    reconciliation_allocations.c.status,
    reconciliation_allocations.c.source_object_id,
)

# 表：collection_revenue_links（收款与收入关联桥接表）
collection_revenue_links = Table(
    "collection_revenue_links",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column(
        "collection_ticket_id",  # 关联collection_ticketID。
        String(64),
        ForeignKey("approval_tickets.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "revenue_ticket_id",  # 关联revenue_ticketID。
        String(64),
        ForeignKey("approval_tickets.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("link_type", String(32), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("linked_by", String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True),  # 字段：linked_by。
    Column("linked_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 时间戳字段。
    Column("notes", Text(), nullable=True),  # 字段：notes。
    UniqueConstraint(
        "company_id",
        "collection_ticket_id",
        "revenue_ticket_id",
        name="uq_collection_revenue_links_company_collection_revenue",
    ),
)

Index(
    "ix_collection_revenue_links_company_collection_linked_at",
    collection_revenue_links.c.company_id,
    collection_revenue_links.c.collection_ticket_id,
    collection_revenue_links.c.linked_at,
)

Index(
    "ix_collection_revenue_links_company_revenue_linked_at",
    collection_revenue_links.c.company_id,
    collection_revenue_links.c.revenue_ticket_id,
    collection_revenue_links.c.linked_at,
)

FINANCE_OBJECT_TABLE_NAMES: tuple[str, ...] = (
    "source_files",
    "bank_accounts",
    "invoices",
    "transactions",
    "pcg_categories",
    "company_accounting_profiles",
    "preset_keyword_rules",
    "preset_keyword_rule_overrides",
    "classifications",
    "reconciliation_links",
    "approval_transaction_matches",
    "reconciliation_allocations",
    "collection_revenue_links",
)

# 表：jobs（异步任务主表）
jobs = Table(
    "jobs",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("job_type", String(64), nullable=False, index=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("source_channel", String(32), nullable=False),  # 字段：source_channel。
    Column("initiator_id", String(64), nullable=False),  # 关联initiatorID。
    # 角色枚举字段（常见值：owner/finance/employee/department_head/system 等）。
    Column("required_actor_role", String(32), nullable=True),
    Column("required_actor_ref", String(64), nullable=True),  # 外部引用标识。
    Column("business_ref_type", String(64), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("business_ref_id", String(64), nullable=False),  # 关联business_refID。
    # 任务状态枚举（pending/queued/running/requires_user_action/succeeded/failed/cancelled/expired）。
    Column("task_state", String(32), nullable=False, index=True),
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("verification_status", String(16), nullable=False, server_default=text("'pending'")),
    Column("dedupe_key", String(255), nullable=True),  # 业务键/幂等键。
    Column("job_version", Integer(), nullable=False, server_default=text("1")),  # 版本号字段。
    Column("latest_message", Text(), nullable=True),  # 字段：latest_message。
    Column("deadline_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("expire_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("attempt_count", Integer(), nullable=False, server_default=text("0")),  # 计数字段。
    Column("max_attempts", Integer(), nullable=False, server_default=text("3")),  # 字段：max_attempts。
    Column("retryable", Boolean(), nullable=False, server_default=text("true")),  # 字段：retryable。
    Column("cancel_requested", Boolean(), nullable=False, server_default=text("false")),  # 字段：cancel_requested。
    Column("cancel_requested_by", String(64), nullable=True),  # 字段：cancel_requested_by。
    Column("superseded_by_job_id", String(64), nullable=True),  # 关联superseded_by_jobID。
    Column("timeout_reason", Text(), nullable=True),  # 字段：timeout_reason。
    Column("failure_reason", Text(), nullable=True),  # 字段：failure_reason。
    Column("expired_reason", Text(), nullable=True),  # 字段：expired_reason。
    Column("current_job_item_id", String(64), nullable=True),  # 关联current_job_itemID。
    Column("started_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("finished_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    UniqueConstraint("company_id", "dedupe_key", name="uq_jobs_company_dedupe_key"),  # 唯一约束：同公司同 dedupe_key 只允许一条活跃任务
)

# 表：job_items（任务步骤表）
job_items = Table(
    "job_items",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("job_id", String(64), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True),  # 关联任务ID。
    Column("item_key", String(64), nullable=False),  # 业务键/幂等键。
    Column("seq_no", Integer(), nullable=False),  # 字段：seq_no。
    # 步骤状态枚举（pending/queued/running/requires_user_action/succeeded/failed/cancelled/expired）。
    Column("task_state", String(32), nullable=False),
    Column("job_version", Integer(), nullable=False),  # 版本号字段。
    Column("attempt_count", Integer(), nullable=False, server_default=text("0")),  # 计数字段。
    Column("max_attempts", Integer(), nullable=False, server_default=text("3")),  # 字段：max_attempts。
    Column("retryable", Boolean(), nullable=False, server_default=text("true")),  # 字段：retryable。
    Column("blocked_action_type", String(64), nullable=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("action_token", String(128), nullable=True),  # 令牌字符串。
    Column("action_expires_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("resume_target", String(64), nullable=True),  # 字段：resume_target。
    Column("lease_owner", String(128), nullable=True),  # 字段：lease_owner。
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("heartbeat_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("last_error", Text(), nullable=True),  # 字段：last_error。
    Column("started_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("finished_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    UniqueConstraint("job_id", "item_key", "seq_no", name="uq_job_items_job_key_seq"),  # 唯一约束：同任务内 item_key+seq_no 不可重复
)

# `job_check_results` 是 PRD 4.9 中 `job_check_result`
# 语义对象的正式持久化表。它只记录确定性 checker 的结构化验证结论，
# 供恢复流程回填 `jobs.verification_status`；不能被下游当作业务结果已经
# 生成或业务内容可信的证据。
# 表：job_check_results（任务校验结果表）
job_check_results = Table(
    "job_check_results",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("job_id", String(64), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True),  # 关联任务ID。
    Column("checker_name", String(128), nullable=False),  # 名称字段。
    Column("status", String(16), nullable=False),  # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("reason_code", String(128), nullable=True),  # 编码字段。
    Column("summary", Text(), nullable=False),  # 字段：summary。
    Column("details_json", JSON(), nullable=True),  # JSON 结构化数据。
    Column("checked_version", Integer(), nullable=False),  # 版本号字段。
    Column("rule_version", String(64), nullable=False),  # 版本号字段。
    Column("checked_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    CheckConstraint(
        "status IN ('PASS', 'WARN', 'FAIL')",
        name="job_check_results_status",
    ),
    CheckConstraint(
        "status = 'PASS' OR length(trim(coalesce(reason_code, ''))) > 0",
        name="job_check_results_warn_fail_reason_code",
    ),
    CheckConstraint("checked_version >= 1", name="job_check_results_checked_version_positive"),
)

Index(
    "ix_job_check_results_job_version_checked_at",
    job_check_results.c.job_id,
    job_check_results.c.checked_version,
    job_check_results.c.checked_at,
)
Index(
    "ix_job_check_results_checker_status",
    job_check_results.c.checker_name,
    job_check_results.c.status,
)
Index("ix_job_check_results_reason_code", job_check_results.c.reason_code)

# 表：work_items（待办项表）
work_items = Table(
    "work_items",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("job_id", String(64), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True),  # 关联任务ID。
    Column("object_type", String(64), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("object_id", String(64), nullable=False),  # 关联objectID。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("shell_state", String(32), nullable=False),
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("business_state", String(32), nullable=False),
    Column("required_action_type", String(64), nullable=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    # 关联assignee_userID。
    Column("assignee_user_id", String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    Column("assignee_role", String(32), nullable=True),  # 角色枚举字段（常见值：owner/finance/employee/department_head/system 等）。
    Column("summary", Text(), nullable=True),  # 字段：summary。
    Column("deeplink_url", Text(), nullable=True),  # 访问地址。
    Column("deadline_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("closed_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：notifications（通知主表）
notifications = Table(
    "notifications",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("job_id", String(64), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True),  # 关联任务ID。
    Column("recipient_id", String(64), nullable=False),  # 关联recipientID。
    Column("channel", String(32), nullable=False),  # 字段：channel。
    Column("event_type", String(64), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("job_type", String(64), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    # 通知发送时的任务状态枚举（pending/queued/running/requires_user_action/succeeded/failed/cancelled/expired）。
    Column("task_state", String(32), nullable=False),
    Column("object_type", String(64), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("object_id", String(64), nullable=False),  # 关联objectID。
    Column("summary", Text(), nullable=False),  # 字段：summary。
    # 角色枚举字段（常见值：owner/finance/employee/department_head/system 等）。
    Column("required_actor_role", String(32), nullable=True),
    Column("next_action", String(64), nullable=True),  # 字段：next_action。
    Column("deeplink_url", Text(), nullable=True),  # 访问地址。
    Column("deadline_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("message_version", Integer(), nullable=False, server_default=text("1")),  # 版本号字段。
    Column("dedupe_key", String(255), nullable=False),  # 业务键/幂等键。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    UniqueConstraint("dedupe_key", name="uq_notifications_dedupe_key"),  # 唯一约束：同 dedupe_key 只允许一条通知
)

# 表：notification_logs（通知发送日志表）
notification_logs = Table(
    "notification_logs",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 关联通知ID。
    Column("notification_id", String(64), ForeignKey("notifications.id", ondelete="CASCADE"), nullable=False, index=True),
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("delivery_status", String(32), nullable=False),
    Column("dedupe_key", String(255), nullable=False),  # 业务键/幂等键。
    Column("delivery_attempt", Integer(), nullable=False, server_default=text("1")),  # 字段：delivery_attempt。
    Column("delivered_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("error_code", String(64), nullable=True),  # 编码字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
)

# 表：approval_notify_log（审批通知发送追溯表）
approval_notify_log = Table(
    "approval_notify_log",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("ticket_id", String(64), nullable=False, index=True),
    Column("notify_type", String(64), nullable=False),
    Column("channel", String(32), nullable=False),
    Column("receiver", String(255), nullable=False),
    Column("status", String(32), nullable=False),
    Column("sent_at", DateTime(timezone=True), nullable=False),
    Column("retry_count", Integer(), nullable=False, server_default=text("0")),
    Column("error_message", Text(), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
)

# 表：audit_logs（审计日志表）
audit_logs = Table(
    "audit_logs",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("actor_id", String(64), nullable=False),  # 关联处理人ID。
    Column("actor_role", String(32), nullable=True),  # 角色枚举字段（常见值：owner/finance/employee/department_head/system 等）。
    Column("action", String(64), nullable=False),  # 字段：action。
    Column("object_type", String(64), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("object_id", String(64), nullable=False),  # 关联objectID。
    Column("request_source", String(32), nullable=False),  # 字段：request_source。
    Column("job_id", String(64), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True),  # 关联任务ID。
    Column("reason", Text(), nullable=True),  # 字段：reason。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
)

TASK_AUDIT_TABLE_NAMES: tuple[str, ...] = (
    "jobs",
    "job_items",
    "job_check_results",
    "work_items",
    "notifications",
    "notification_logs",
    "audit_logs",
)

# 表：approval_tickets（审批主表）
# 术语说明：ticket 指审批单（流程实例），不是车票或发票原件。
# 表：approval_tickets（审批单主表）
approval_tickets = Table(
    "approval_tickets",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("ticket_type", String(64), nullable=False, index=True),  # 审批单类型枚举（expense/external_service_purchase）。
    Column("source_doc_id", String(64), nullable=False),  # 关联source_docID。
    # 审批状态枚举（draft/pending_finance/pending_owner/approved/rejected/pending_supplemental/closed）。
    Column("status", String(32), nullable=False, index=True),
    # 当前审批节点枚举（draft/department_review/finance_review/owner_review/applicant_supplement/approval_completed/archived/rejected）。
    Column("current_node", String(64), nullable=True),
    Column("applicant_id", String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True),  # 关联applicantID。
    Column("amount_minor", Integer(), nullable=False),  # 金额最小货币单位值（如分）。
    Column("currency", String(3), nullable=False, server_default=text("'EUR'")),  # 币种枚举（如 EUR/USD/CNY）。
    Column("source_channel", String(32), nullable=False),  # 字段：source_channel。
    Column("counterparty_name", String(255), nullable=True),  # 名称字段。
    Column("expected_date", DateTime(timezone=True), nullable=True),  # 字段：expected_date。
    Column("due_date", DateTime(timezone=True), nullable=True),  # 字段：due_date。
    Column("external_reference", String(255), nullable=True),  # 字段：external_reference。
    Column("evidence_source_file_ids", JSON(), nullable=True),  # 关联evidence_source_fileID集合。
    # 关联matched_transactionID。
    Column("matched_transaction_id", String(64), ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True, index=True),
    # 对账状态枚举（Matched/Partial_Match/Missing_Approval/Missing_Transaction/Missing_Receipt）。
    Column("reconciliation_status", String(32), nullable=True),
    Column("match_score", Integer(), nullable=True),  # 评分/得分字段。
    Column("match_source", String(64), nullable=True),  # 字段：match_source。
    Column("manual_payment_ref", Text(), nullable=True),  # 外部引用标识。
    Column("ticket_version", Integer(), nullable=False, server_default=text("1")),  # 版本号字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
)

# 表：approval_action_logs（审批动作日志表）
approval_action_logs = Table(
    "approval_action_logs",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联审批单ID。
    Column("ticket_id", String(64), ForeignKey("approval_tickets.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("node_code", String(64), nullable=False),  # 编码字段。
    Column("approver_id", String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True),  # 关联approverID。
    Column("action", String(64), nullable=False),  # 字段：action。
    Column("comment", Text(), nullable=True),  # 字段：comment。
    Column("acted_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 时间戳字段。
)
Index(
    "ix_approval_action_logs_company_ticket_acted_id",
    approval_action_logs.c.company_id,
    approval_action_logs.c.ticket_id,
    approval_action_logs.c.acted_at,
    approval_action_logs.c.id,
)

# 表：approval_rule_hits（审批规则命中表）
approval_rule_hits = Table(
    "approval_rule_hits",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    # 关联审批单ID。
    Column("ticket_id", String(64), ForeignKey("approval_tickets.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("rule_code", String(64), nullable=False),  # 编码字段。
    Column("hit_result", String(32), nullable=False),  # 规则命中结果枚举（pass/warning/blocked/context/hit）。
    Column("reason", Text(), nullable=True),  # 字段：reason。
    Column("snapshot_json", JSON(), nullable=False),  # JSON 结构化数据。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
)
Index(
    "ix_approval_rule_hits_company_ticket_created_id",
    approval_rule_hits.c.company_id,
    approval_rule_hits.c.ticket_id,
    approval_rule_hits.c.created_at,
    approval_rule_hits.c.id,
)

APPROVAL_TABLE_NAMES: tuple[str, ...] = (
    "approval_tickets",
    "approval_action_logs",
    "approval_rule_hits",
)

# 表：approval_posting_links（审批与记账桥接表）
approval_posting_links = Table(
    "approval_posting_links",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("ticket_id", String(64), nullable=False, index=True),  # 关联审批单ID。
    Column("ticket_type", String(32), nullable=False, index=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("allocation_group_id", String(64), nullable=True, index=True),  # 关联allocation_groupID。
    Column("payment_execution_ref", String(128), nullable=True, index=True),  # 外部引用标识。
    Column("payment_export_batch_no", String(128), nullable=True),  # 字段：payment_export_batch_no。
    Column("approval_display_ref", String(255), nullable=True),  # 外部引用标识。
    Column("bank_reference_json", JSON(), nullable=True),  # JSON 结构化数据。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("posting_status", String(32), nullable=False, server_default=text("'not_started'")),
    Column("posting_refs_json", JSON(), nullable=False, server_default=text("'{}'")),  # JSON 结构化数据。
    Column("last_posted_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    # 约束说明：该字段直接保存 approval_tickets.ticket_type 的正式枚举，不再保存
    # payment / collection 这类旧桥接大类，避免过账桥接层与审批主单口径分叉。
    CheckConstraint(
        "ticket_type IN ("
        "'expense', "
        "'external_service_purchase', "
        "'vendor_payment', "
        "'reimbursement', "
        "'customer_collection', "
        "'revenue'"
        ")",
        name="approval_posting_links_ticket_type_check",
    ),
    UniqueConstraint("company_id", "ticket_id", "ticket_type", name="uq_approval_posting_links_ticket"),
)

# 表：accounting_periods（会计期间表）
accounting_periods = Table(
    "accounting_periods",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("fiscal_year", Integer(), nullable=False, index=True),  # 字段：fiscal_year。
    Column("period_key", String(16), nullable=False, index=True),  # 业务键/幂等键。
    # 期间状态枚举（open/soft_closed/hard_closed/reopened）。
    Column("status", String(32), nullable=False, server_default=text("'open'")),
    Column("lock_version", Integer(), nullable=False, server_default=text("1")),  # 版本号字段。
    Column("closed_by", String(64), nullable=True),  # 字段：closed_by。
    Column("close_reason", Text(), nullable=True),  # 字段：close_reason。
    Column("closed_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("reopened_by", String(64), nullable=True),  # 字段：reopened_by。
    Column("reopen_reason", Text(), nullable=True),  # 字段：reopen_reason。
    Column("reopened_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    CheckConstraint(
        "status IN ('open', 'soft_closed', 'hard_closed', 'reopened')",
        name="accounting_periods_status",
    ),
    CheckConstraint("lock_version >= 1", name="accounting_periods_lock_version_check"),
    UniqueConstraint(
        "company_id",
        "fiscal_year",
        "period_key",
        name="uq_accounting_periods_company_year_period",
    ),
)

# 表：posting_batches（记账批次表）
posting_batches = Table(
    "posting_batches",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column(
        "period_id",  # 关联期间ID。
        String(64),
        ForeignKey("accounting_periods.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column("batch_code", String(128), nullable=False),  # 编码字段。
    Column("trigger_mode", String(32), nullable=False),  # 模式枚举字段（具体取值见业务域枚举定义）。
    # 批次状态枚举（draft/running/succeeded/failed/rolled_back）。
    Column("status", String(32), nullable=False, server_default=text("'posted'")),
    Column("source_event_ids_json", JSON(), nullable=False, server_default=text("'[]'")),  # JSON 结构化数据。
    Column("template_codes_json", JSON(), nullable=False, server_default=text("'[]'")),  # JSON 结构化数据。
    Column("created_by", String(64), nullable=True),  # 字段：created_by。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    CheckConstraint(
        "trigger_mode IN ('system', 'manual', 'retry', 'period_close')",
        name="posting_batches_trigger_mode",
    ),
    CheckConstraint(
        "status IN ('posted', 'failed')",
        name="posting_batches_status",
    ),
    UniqueConstraint("company_id", "batch_code", name="uq_posting_batches_company_batch_code"),
)

_POSTING_EVENT_TYPE_CHECK_RULE = (
    "event_type IN ("
    "'employee_reimbursement_recognition', "
    "'employee_reimbursement_settlement', "
    "'expense_recognition', "
    "'supplier_settlement', "
    "'revenue_recognition', "
    "'customer_collection', "
    "'direct_bank_expense', "
    "'reversal_or_adjustment', "
    "'period_close'"
    ")"
)

_ACCOUNTING_EVENT_SOURCE_TYPE_CHECK_RULE = (
    "source_type IN ("
    "'approval_ticket', "
    "'approval_voucher', "
    "'bank_transaction', "
    "'allocation_group', "
    "'manual_adjustment', "
    "'close_run'"
    ")"
)

# 表：posting_rule_templates（记账规则模板表）
posting_rule_templates = Table(
    "posting_rule_templates",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("template_code", String(64), nullable=False),  # 编码字段。
    Column("event_type", String(64), nullable=False, index=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("scenario_code", String(64), nullable=False),  # 编码字段。
    Column("entry_mode", String(16), nullable=False),  # 模式枚举字段（具体取值见业务域枚举定义）。
    Column("line_matrix_json", JSON(), nullable=False),  # JSON 结构化数据。
    Column("dimension_policy_json", JSON(), nullable=False, server_default=text("'{}'")),  # JSON 结构化数据。
    Column("active_version", Integer(), nullable=False, server_default=text("1")),  # 版本号字段。
    Column("is_active", Boolean(), nullable=False, server_default=text("true")),  # 布尔标记（true/false）。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    # 中文注释：direct bank expense 已经是当前 Wave D 正式事件类型。
    # schema 元数据必须显式带上这条 check，避免 fresh init / SQLite migration test
    # 继续沿用旧枚举集合，把 runtime 允许的事件类型挡在数据库之外。
    CheckConstraint(
        _POSTING_EVENT_TYPE_CHECK_RULE,
        name="posting_rule_templates_event_type_check",
    ),
    UniqueConstraint(
        "company_id",
        "template_code",
        "active_version",
        name="uq_posting_rule_templates_company_code_version",
    ),
)

# 表：accounting_events（会计事件表）
accounting_events = Table(
    "accounting_events",
    metadata,
    Column("event_id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("event_type", String(64), nullable=False, index=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("source_type", String(32), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("source_id", String(64), nullable=False, index=True),  # 关联sourceID。
    Column("source_version", Integer(), nullable=False, server_default=text("1")),  # 版本号字段。
    Column("scenario_code", String(64), nullable=False),  # 编码字段。
    Column("accounting_date", DateTime(timezone=True), nullable=False, index=True),  # 字段：accounting_date。
    Column("amount_minor", Integer(), nullable=False),  # 金额最小货币单位值（如分）。
    Column("currency", String(3), nullable=False, server_default=text("'EUR'")),  # 币种枚举（如 EUR/USD/CNY）。
    Column("idempotency_key", String(255), nullable=False),  # 业务键/幂等键。
    # 事件状态枚举（pending/posted/failed/reversed）。
    Column("status", String(32), nullable=False, server_default=text("'pending'")),
    Column("payload_json", JSON(), nullable=False, server_default=text("'{}'")),  # JSON 结构化数据。
    Column("created_by", String(64), nullable=False, server_default=text("'system'")),  # 字段：created_by。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    # 中文注释：prepare_posting 对纯银行费用场景会写入 `direct_bank_expense`。
    # 如果这里缺少对应 check 枚举，debug pipeline 和正式过账都会在 insert 时触发 500。
    CheckConstraint(
        _POSTING_EVENT_TYPE_CHECK_RULE,
        name="accounting_events_event_type_check",
    ),
    # AI 编辑注释：`source_type/source_id` 是 accounting event 的业务真相锚点。
    # recognition 可以指向审批单或审批单下的凭证行，settlement 必须指向
    # allocation_group；这里显式约束六值集合，避免 runtime 再把清账事件折叠成
    # bank_transaction 这种丢失 09.05 追溯语义的旧口径。
    CheckConstraint(
        _ACCOUNTING_EVENT_SOURCE_TYPE_CHECK_RULE,
        name="accounting_events_source_type_check",
    ),
    UniqueConstraint("idempotency_key", name="uq_accounting_events_idempotency_key"),
)
# AI 编辑注释：Posting Flow 列表页按 company/status/event_type 批量读取事件头。
# 这里把 read model 的过滤顺序落到 schema 元数据，避免新库只靠单列索引扫描。
Index(
    "ix_accounting_events_company_status_event_type",
    accounting_events.c.company_id,
    accounting_events.c.status,
    accounting_events.c.event_type,
)

# 表：journal_entries（会计分录头表）
journal_entries = Table(
    "journal_entries",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("source_event_id", String(64), nullable=False, index=True),  # 关联source_eventID。
    Column(
        "posting_batch_id",  # 关联posting_batchID。
        String(64),
        ForeignKey("posting_batches.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    ),
    Column("entry_no", String(64), nullable=False),  # 字段：entry_no。
    Column("entry_date", DateTime(timezone=True), nullable=False, index=True),  # 字段：entry_date。
    Column("entry_type", String(32), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("status", String(32), nullable=False, server_default=text("'draft'")),
    Column("currency", String(3), nullable=False, server_default=text("'EUR'")),  # 币种枚举（如 EUR/USD/CNY）。
    Column("description", Text(), nullable=True),  # 字段：description。
    Column("reversal_of_entry_id", String(64), nullable=True),  # 关联reversal_of_entryID。
    Column("total_debit_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("total_credit_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("is_balanced", Boolean(), nullable=False, server_default=text("false")),  # 布尔标记（true/false）。
    Column("posted_at", DateTime(timezone=True), nullable=True),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    CheckConstraint(
        "entry_type IN ('recognition', 'settlement', 'reversal', 'adjustment')",
        name="journal_entries_entry_type",
    ),
    CheckConstraint(
        "status IN ('draft', 'pending_posting', 'posted', 'reversed')",
        name="journal_entries_status",
    ),
    CheckConstraint(
        "total_debit_minor = total_credit_minor",
        name="journal_entries_balanced_totals",
    ),
    UniqueConstraint("company_id", "entry_no", name="uq_journal_entries_company_entry_no"),
)
# AI 编辑注释：Posting Flow 只展示 journal entry header，按事件集合回查 posted entry。
# 复合索引让 company/status/source_event_id 查询不必扫描整张总账凭证头表。
Index(
    "ix_journal_entries_company_status_source_event",
    journal_entries.c.company_id,
    journal_entries.c.status,
    journal_entries.c.source_event_id,
)

# 表：journal_lines（会计分录行表）
journal_lines = Table(
    "journal_lines",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 关联分录ID。
    Column("entry_id", String(64), ForeignKey("journal_entries.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("line_no", Integer(), nullable=False),  # 字段：line_no。
    # 编码字段。
    Column("pcg_code", String(16), ForeignKey("pcg_categories.pcg_code", ondelete="RESTRICT"), nullable=False, index=True),
    Column("debit_amount_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("credit_amount_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("description", Text(), nullable=True),  # 字段：description。
    Column("counterparty_type", String(32), nullable=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("counterparty_id", String(64), nullable=True),  # 关联counterpartyID。
    Column("ticket_id", String(64), nullable=True, index=True),  # 关联审批单ID。
    Column("invoice_id", String(64), nullable=True, index=True),  # 关联发票ID。
    Column("bank_transaction_id", String(64), nullable=True, index=True),  # 关联bank_transactionID。
    Column("allocation_group_id", String(64), nullable=True, index=True),  # 关联allocation_groupID。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    CheckConstraint("line_no >= 1", name="journal_lines_positive_line_no"),
    CheckConstraint(
        "((debit_amount_minor > 0 AND credit_amount_minor = 0) "
        "OR (credit_amount_minor > 0 AND debit_amount_minor = 0))",
        name="journal_lines_single_sided_amount",
    ),
    UniqueConstraint("entry_id", "line_no", name="uq_journal_lines_entry_line_no"),
)

# 表：ledger_account_balances（总账账户余额表）
ledger_account_balances = Table(
    "ledger_account_balances",
    metadata,
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("fiscal_year", Integer(), nullable=False, index=True),  # 字段：fiscal_year。
    Column("period_key", String(16), nullable=False, index=True),  # 业务键/幂等键。
    # 编码字段。
    Column("pcg_code", String(16), ForeignKey("pcg_categories.pcg_code", ondelete="RESTRICT"), nullable=False, index=True),
    Column("opening_debit_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("opening_credit_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("period_debit_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("period_credit_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("closing_debit_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("closing_credit_minor", Integer(), nullable=False, server_default=text("0")),  # 金额最小货币单位值（如分）。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    UniqueConstraint(
        "company_id",
        "fiscal_year",
        "period_key",
        "pcg_code",
        name="uq_ledger_account_balances_company_period_pcg",
    ),
)

# 表：report_artifacts（报表产物表）
report_artifacts = Table(
    "report_artifacts",
    metadata,
    # 该表只保存“已经生成出来的报表快照与导出结果”。
    # 它不承担底层 ledger/classification 的计算真相，因此把快照、warning、trace 和
    # export metadata 作为不可变结果一次性落表，避免后续调用方反查原始业务表时出现
    # “历史报表已变样”的问题。
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 所属公司ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("report_type", String(32), nullable=False, index=True),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("period_key", String(32), nullable=False, index=True),  # 业务键/幂等键。
    Column("period_from", String(10), nullable=False),  # 字段：period_from。
    Column("period_to", String(10), nullable=False),  # 字段：period_to。
    Column("requested_template", String(16), nullable=True),  # 字段：requested_template。
    Column("template_used", String(16), nullable=False),  # 字段：template_used。
    Column("report_family", String(16), nullable=False, server_default=text("'operating'")),  # 字段：report_family。
    Column("strict_mode", Boolean(), nullable=False, server_default=text("false")),  # 模式枚举字段（具体取值见业务域枚举定义）。
    Column("source_mode", String(64), nullable=False),  # 模式枚举字段（具体取值见业务域枚举定义）。
    Column("source_version", String(64), nullable=False),  # 版本号字段。
    Column("trace_version", Integer(), nullable=False, server_default=text("1")),  # 版本号字段。
    Column("version_no", Integer(), nullable=False, server_default=text("1")),  # 字段：version_no。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("verification_status", String(16), nullable=False, server_default=text("'pending'")),
    Column("snapshot_json", JSON(), nullable=False, server_default=text("'{}'")),  # JSON 结构化数据。
    Column("warnings_json", JSON(), nullable=False, server_default=text("'[]'")),  # JSON 结构化数据。
    Column("errors_json", JSON(), nullable=False, server_default=text("'[]'")),  # JSON 结构化数据。
    Column("disclaimer_text", Text(), nullable=True),  # 字段：disclaimer_text。
    Column("trace_refs_json", JSON(), nullable=False, server_default=text("'[]'")),  # JSON 结构化数据。
    Column("export_metadata_json", JSON(), nullable=False, server_default=text("'[]'")),  # JSON 结构化数据。
    Column("generated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 时间戳字段。
    CheckConstraint("trace_version >= 1", name="report_artifacts_trace_version_positive"),
    CheckConstraint("version_no >= 1", name="report_artifacts_version_no_positive"),
    UniqueConstraint(
        "company_id",
        "report_type",
        "period_key",
        "version_no",
        name="uq_report_artifacts_company_type_period_version",
    ),
)

# 表：report_snapshots（报表快照表）
report_snapshots = Table(
    "report_snapshots",
    metadata,
    # 该表保存“定稿版本所绑定的数据快照元信息”。
    # 它只记录快照身份与输入摘要，不重复保存完整报表内容；
    # 完整报表仍留在 report_artifacts.snapshot_json，避免双写两份大 JSON 造成漂移。
    Column("snapshot_id", String(96), primary_key=True),  # 关联快照ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("period_start", String(10), nullable=False),  # 字段：period_start。
    Column("period_end", String(10), nullable=False),  # 字段：period_end。
    Column("report_family", String(16), nullable=False),  # 字段：report_family。
    Column("input_digest", String(64), nullable=False),  # 摘要值字段。
    Column("tx_count", Integer(), nullable=False, server_default=text("0")),  # 计数字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    CheckConstraint("tx_count >= 0", name="report_snapshots_tx_count_non_negative"),
)

Index("ix_report_snapshots_company_id", report_snapshots.c.company_id)
Index(
    "ix_report_snapshots_company_period",
    report_snapshots.c.company_id,
    report_snapshots.c.period_start,
    report_snapshots.c.period_end,
)

# 表：report_versions（报表版本表）
report_versions = Table(
    "report_versions",
    metadata,
    # 该表是一层“定稿版本账本”：把 artifact、快照、规则版本、引擎版本绑定到同一条版本记录。
    # 这样可以回答“同一期间为什么会有 v1/v2 差异”，并区分输入变化与规则变化。
    Column("id", String(64), primary_key=True),  # 主键ID。
    # 关联artifactID。
    Column("artifact_id", String(64), ForeignKey("report_artifacts.id", ondelete="CASCADE"), nullable=False),
    Column("version_no", Integer(), nullable=False),  # 字段：version_no。
    # 关联快照ID。
    Column("snapshot_id", String(96), ForeignKey("report_snapshots.snapshot_id", ondelete="RESTRICT"), nullable=False),
    Column("rule_version", String(64), nullable=False),  # 版本号字段。
    Column("engine_version", String(64), nullable=False),  # 版本号字段。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("status", String(16), nullable=False, server_default=text("'finalized'")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("created_by", String(64), nullable=False),  # 字段：created_by。
    CheckConstraint("version_no >= 1", name="report_versions_version_no_positive"),
    CheckConstraint(
        "status IN ('finalized', 'superseded', 'archived')",
        name="report_versions_status",
    ),
    UniqueConstraint("artifact_id", name="uq_report_versions_artifact_id"),
)

Index("ix_report_versions_snapshot_id", report_versions.c.snapshot_id)
Index("ix_report_versions_created_at", report_versions.c.created_at)

# 表：report_files（报表文件表）
report_files = Table(
    "report_files",
    metadata,
    # 该表维护“版本 -> 交付文件”的映射关系，补齐 PRD 12.9 的文件级追溯锚点。
    # `file_hash`/`file_size` 在 Demo 阶段允许为空：报表定稿时先登记计划文件，
    # 等 export_prepare 产出实体文件后再补齐校验值。
    Column("version_id", String(64), ForeignKey("report_versions.id", ondelete="CASCADE"), nullable=False),  # 关联版本ID。
    Column("file_type", String(16), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("file_path", Text(), nullable=False),  # 字段：file_path。
    Column("file_hash", String(128), nullable=True),  # 哈希值字段。
    Column("file_size", Integer(), nullable=True),  # 字段：file_size。
    CheckConstraint("file_type IN ('pdf', 'excel', 'json')", name="report_files_file_type"),
    CheckConstraint(
        "file_size IS NULL OR file_size >= 0",
        name="report_files_file_size_non_negative",
    ),
    UniqueConstraint("version_id", "file_type", name="uq_report_files_version_type"),
)

Index("ix_report_files_version_id", report_files.c.version_id)

# 表：export_files（导出文件表）
export_files = Table(
    "export_files",
    metadata,
    # 该表是 `export_prepare` 的正式派生结果表，只保存 checker 通过后的可交付文件。
    # 它不保存失败文件或半成品；这能避免下游把损坏文件当作正式导出结果消费。
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("job_id", String(64), ForeignKey("jobs.id"), nullable=False),  # 关联任务ID。
    # 关联artifactID。
    Column("artifact_id", String(64), ForeignKey("report_artifacts.id", ondelete="CASCADE"), nullable=False),
    Column("job_type", String(64), nullable=False, server_default=text("'export_prepare'")),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("export_format", String(16), nullable=False),  # 字段：export_format。
    Column("source_version", String(64), nullable=False),  # 版本号字段。
    Column("file_name", String(255), nullable=False),  # 名称字段。
    Column("mime_type", String(128), nullable=False),  # 类型枚举字段（具体取值见业务域枚举定义）。
    Column("storage_key", Text(), nullable=False),  # 业务键/幂等键。
    Column("download_url", Text(), nullable=False),  # 访问地址。
    Column("checksum", String(128), nullable=False),  # 字段：checksum。
    Column("size_bytes", Integer(), nullable=False),  # 字段：size_bytes。
    # 状态枚举字段（常见值：pending/running/succeeded/failed/cancelled/expired 等）。
    Column("verification_status", String(16), nullable=False, server_default=text("'PASS'")),
    Column("generated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 时间戳字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 更新时间。
    CheckConstraint("export_format IN ('pdf', 'xlsx')", name="export_files_export_format"),
    CheckConstraint("size_bytes > 0", name="export_files_size_bytes_positive"),
    CheckConstraint(
        "verification_status IN ('PASS', 'WARN', 'FAIL')",
        name="export_files_verification_status",
    ),
    UniqueConstraint(
        "company_id",
        "job_type",
        "artifact_id",
        "export_format",
        "source_version",
        name="uq_export_files_company_job_artifact_format_source",
    ),
)

Index("ix_export_files_company_artifact", export_files.c.company_id, export_files.c.artifact_id)
Index("ix_export_files_company_job", export_files.c.company_id, export_files.c.job_id)
Index("ix_export_files_company_format", export_files.c.company_id, export_files.c.export_format)

# 表：analysis_query_logs（分析查询日志表）
analysis_query_logs = Table(
    "analysis_query_logs",
    metadata,
    # T6/NL2SQL 是高风险只读查询链路，日志表是“问题 -> SQL -> 护栏 ->
    # 执行结果”的审计底座。这里不保存任何业务结论真相，只记录当次受控执行事实，
    # 供 benchmark、GIR 护栏回归和越权排查使用。
    Column("id", String(64), primary_key=True),  # 主键ID。
    Column("company_id", String(64), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),  # 所属公司ID。
    Column("actor_id", String(64), nullable=False),  # 关联处理人ID。
    Column("role", String(64), nullable=False),  # 角色枚举字段（常见值：owner/finance/employee/department_head/system 等）。
    Column("channel", String(32), nullable=False),  # 字段：channel。
    Column("question_raw", Text(), nullable=False),  # 字段：question_raw。
    Column("question_normalized", Text(), nullable=False),  # 字段：question_normalized。
    Column("query_intent", String(64), nullable=False),  # 字段：query_intent。
    Column("sql_generated", Text(), nullable=True),  # 字段：sql_generated。
    Column("sql_executed", Text(), nullable=True),  # 字段：sql_executed。
    Column("sql_hash", String(71), nullable=False),  # 哈希值字段。
    Column("guardrail_status", String(32), nullable=False),  # 护栏校验状态枚举（pass/block/review）。
    Column("guardrail_flags", JSON(), nullable=False, server_default=text("'[]'")),  # 字段：guardrail_flags。
    Column("execution_status", String(32), nullable=False),  # 执行状态枚举（pending/succeeded/failed/cancelled）。
    Column("error_category", String(64), nullable=True),  # 字段：error_category。
    Column("error_message", Text(), nullable=True),  # 字段：error_message。
    Column("row_count", Integer(), nullable=False, server_default=text("0")),  # 计数字段。
    Column("latency_ms", Integer(), nullable=False, server_default=text("0")),  # 字段：latency_ms。
    Column("prompt_version", String(64), nullable=False, server_default=text("'t6_nl2sql_v1'")),  # 版本号字段。
    Column("semantic_version", String(64), nullable=False, server_default=text("'nl2sql_semantic_v1'")),  # 版本号字段。
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),  # 创建时间。
    CheckConstraint(
        "guardrail_status IN ('allowed', 'rejected')",
        name="analysis_query_logs_guardrail_status",
    ),
    CheckConstraint(
        "execution_status IN ('succeeded', 'failed', 'not_executed')",
        name="analysis_query_logs_execution_status",
    ),
    CheckConstraint("row_count >= 0", name="analysis_query_logs_row_count_non_negative"),
    CheckConstraint("latency_ms >= 0", name="analysis_query_logs_latency_non_negative"),
)

Index(
    "ix_analysis_query_logs_company_created_at",
    analysis_query_logs.c.company_id,
    analysis_query_logs.c.created_at,
)
Index("ix_analysis_query_logs_sql_hash", analysis_query_logs.c.sql_hash)
Index("ix_analysis_query_logs_guardrail_status", analysis_query_logs.c.guardrail_status)
Index("ix_analysis_query_logs_execution_status", analysis_query_logs.c.execution_status)
Index("ix_analysis_query_logs_error_category", analysis_query_logs.c.error_category)

LEDGER_TABLE_NAMES: tuple[str, ...] = (
    "approval_posting_links",
    "accounting_periods",
    "posting_batches",
    "posting_rule_templates",
    "accounting_events",
    "journal_entries",
    "journal_lines",
    "ledger_account_balances",
)

REPORTING_TABLE_NAMES: tuple[str, ...] = ("report_artifacts", "export_files")
ANALYSIS_TABLE_NAMES: tuple[str, ...] = ("analysis_query_logs",)
