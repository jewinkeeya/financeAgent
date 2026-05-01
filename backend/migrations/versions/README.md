# Alembic Versions

当前目录已经开始承接正式 revision。

- `20260411_0001_create_identity_foundation.py`：创建初始 `companies / users / memberships / sessions / company_activation_invitations / teams_user_bindings / settings`
- `20260411_0002_create_finance_object_foundation.py`：创建 `source_files / bank_accounts / invoices / transactions / classifications / reconciliation_links`
- `20260411_0003_create_task_audit_foundation.py`：创建 `jobs / job_items / work_items / notifications / notification_logs / audit_logs`
- `20260411_0004_create_approval_foundation.py`：创建 `approval_tickets / approval_action_logs / approval_rule_hits`
- `20260414_0005_wave_a_auth_foundation.py`：补齐 `sessions.actor_type / sessions.share_scope` 以及 `teams_user_bindings` 的 `tid + oid / conversation_reference / 临时邮箱补绑` 字段
- `20260414_0005_wave_a_auth_seed.sql`：Wave A 最小可验证 seed，覆盖本地 session 与 Teams 身份补绑场景
- `20260421_0025_normalize_role_aliases.py`：把历史 `sme_*` 角色别名收敛到 canonical role
- `20260421_0025a_expand_chat_session_ref.py`：把 `chat_sessions.session_ref` 长度从 128 扩到 136
- `20260421_0025b_merge_role_aliases_and_chat_session_ref.py`：合流上面两条 `0025` 分支，恢复单头主链
- `20260421_0026_users_user_company_access_role_model.py`：把 `users + memberships` 演进到 PRD06 的 `users + user_company_access` 鉴权模型，并收敛 `users` 为无 role 的身份表
- `20260421_0027_drop_users_role_column.py`：清理早期工作树或调试库里遗留的 `users.role` 漂移列
- `20260422_0028_approval_tickets_ticket_version.py`：为 `approval_tickets` 增加 `ticket_version` 并从 workflow 快照回填历史版本号
- `20260423_0029_source_files_original_filename.py`：为 `source_files` 增加 `original_filename`，保存上传展示文件名
- `20260423_0030_approval_module_comments.py`：补齐审批主链路表/字段中文注释（PostgreSQL COMMENT）
- `20260423_0032_sync_schema_comments_from_schema_py.py`：把 `schema.py` 的全量表/字段中文注释同步到 PostgreSQL COMMENT
- `20260423_0033_accounting_events_event_id.py`：把 `accounting_events.id` 正式收敛为 `event_id`，并合流 `0031/0032` 两条迁移分支
- `20260424_0034_repair_posting_event_type_checks.py`：修复 `accounting_events / posting_rule_templates` 的旧 `event_type` check，补齐 `direct_bank_expense`
- `20260430_0039_sync_schema_approval_notify_log.py`：回填已直接应用到库内的 `approval_notify_log` schema 迁移链补钉
- `20260430_0040_approval_detail_perf_indexes.py`：为审批详情页的动作日志和规则命中读取补齐复合索引
- `20260430_0041_expand_accounting_events_source_identity.py`：修复 `accounting_events.source_type/source_id` 旧库口径，允许凭证级 recognition 和 allocation group settlement 作为正式 source
- 后续 revision 继续按 [README.md](../README.md) 的范围逐步补齐 `reports / analysis`
