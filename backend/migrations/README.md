# Migration Scope and Bootstrap

当前目录用于承接共享 migration 边界、Alembic bootstrap 和正式 revision。

## 0. 当前状态

- Alembic bootstrap 已可运行。
- 当前支持两种数据库配置方式：
  - `KEEYA_DATABASE_URL`
  - `KEEYA_DB_HOST / KEEYA_DB_PORT / KEEYA_DB_NAME / KEEYA_DB_USER / KEEYA_DB_PASSWORD`
- 首个正式 revision 已创建：
  - `20260411_0001_create_identity_foundation`
- 第二个正式 revision 已创建：
  - `20260411_0002_create_finance_object_foundation`
- 第三个正式 revision 已创建：
  - `20260411_0003_create_task_audit_foundation`
- 第四个正式 revision 已创建：
  - `20260411_0004_create_approval_foundation`
- 当前已固定四批数据库基线：
  - identity foundation：租户、成员、会话和设置
  - finance object foundation：文件、账户、票据、流水、分类、对账关联
  - task audit foundation：任务、任务项、工作项、通知、通知日志、审计日志
  - approval foundation：审批单、审批动作留痕、规则命中解释

## 1. 首批表范围

### 1.1 租户与成员

- `companies`
- `users`
- `user_company_access`
- `sessions`
- `company_activation_invitations`
- `teams_user_bindings`

其中 `company_activation_invitations` 是当前唯一的邀请表，用于承接首次企业激活邀请。
`users` 当前只承载用户基础资料与账号状态，企业内真实访问边界与角色真相仍由
`user_company_access(company_id, user_id)` 负责。

### 1.2 文件与财务主对象

- `source_files`
- `bank_accounts`
- `invoices`
- `transactions`
- `classifications`
- `reconciliation_links`

以上表已进入第二个正式 revision。
`source_files.original_filename` 保存用户上传时的原始展示文件名；`storage_key` 仍由服务端 `source_file_id` 构造，不能使用用户文件名作为存储路径主键。

### 1.3 执行与审计

- `jobs`
- `job_items`
- `work_items`
- `notifications`
- `notification_logs`
- `audit_logs`

以上表已进入第三个正式 revision。

### 1.4 审批、报表与分析

- `approval_tickets`
- `approval_action_logs`
- `approval_rule_hits`
- `report_artifacts`
- `analysis_query_logs`

其中 `approval_tickets / approval_action_logs / approval_rule_hits` 已进入第四个正式 revision。
`report_artifacts / analysis_query_logs` 仍保留到后续 revision。

## 2. 当前不进入 DDL 的保留结构

以下对象只保留概念，不进入当前已落地 revision：

- `payment_orders`
- `payment_receipts`
- `collection_revenue_links`
- 完整 memory markdown-file-system 索引表

## 3. 迁移约束

- 共享枚举必须与 `backend/domain` 中的值集合保持强一致。
- `source_file` 是 canonical 文件实体；任何“附件”语义都只能通过引用 `source_file_id` 表达。
- `bank_accounts.enterprise_type` 是报表模板路由真相源。
- `payment_execution` 当前不得进入首批任务表或 executor 路径。

## 4. 最小回滚说明

- 若 `M2` 发现对象命名或边界仍需调整，优先在未创建正式 revision 前直接修正文档与 shared contracts。
- 当前已创建首个 Alembic revision，后续枚举扩展只能追加，不允许静默重写既有枚举值。
- 若必须回滚 `M1` 共享口径，必须同时回滚：
  - `backend/domain`
  - `backend/contracts`
  - `frontend/contracts`
  - 相关 PRD / guide 文档

## 5. 常用命令

```bash
uv run alembic -c alembic.ini current
uv run alembic -c alembic.ini upgrade heads
uv run alembic -c alembic.ini downgrade base
```

### 5.1 迁移后自动导出行内注释展示版 DDL

- 从本次改造开始，`upgrade/downgrade` 在线迁移结束后会自动导出展示版 DDL。
- 默认输出文件：`backend/output/all-tables-inline-comment-onlyRead.sql`
- 默认导出范围：`public` schema 下全部表。
- 可通过环境变量覆盖：

```bash
# 关闭自动导出（默认开启）
export KEEYA_EXPORT_INLINE_DDL_AFTER_MIGRATION=0

# 覆盖导出 schema（默认 public）
export KEEYA_INLINE_DDL_SCHEMA=public

# 覆盖输出路径（相对 backend 目录，或绝对路径）
export KEEYA_INLINE_DDL_OUTPUT=output/custom-inline-ddl.sql
```

若只想验证第四个 revision 的回滚边界，可在临时数据库上执行：

```bash
export KEEYA_DATABASE_URL='sqlite:///output/m2_2_smoke.db'
uv run alembic -c alembic.ini upgrade heads
uv run alembic -c alembic.ini downgrade 20260411_0003
```

## 6. Managed PostgreSQL validation

If you validate a managed PostgreSQL instance, run the migration command from a host that can reach that database. Use placeholders locally and keep real passwords outside Git:

```bash
export KEEYA_DB_HOST=postgres.example.invalid
export KEEYA_DB_PORT=5432
export KEEYA_DB_NAME=keeya
export KEEYA_DB_USER=keeya_app
export KEEYA_DB_PASSWORD='<password>'
uv run alembic -c alembic.ini upgrade heads
uv run alembic -c alembic.ini current
```

Do not write real passwords, private hosts, or provider keys into the repository or `.env.example`.
