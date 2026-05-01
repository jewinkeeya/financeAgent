-- Wave A 鉴权与 Teams 绑定基线 seed
-- 使用前请先执行 alembic upgrade head。

INSERT INTO companies (id, name, country_code)
VALUES ('company_demo', 'Keeya Demo Company', 'FR');

INSERT INTO users (id, email, name, is_active)
VALUES
  ('user_owner_1', 'owner@example.com', 'Owner One', TRUE),
  ('user_department_head_1', 'manager@example.com', 'Manager One', TRUE),
  ('user_finance_1', 'finance@example.com', 'Finance One', TRUE),
  ('user_employee_1', 'employee@example.com', 'Employee One', TRUE);

INSERT INTO user_company_access (id, company_id, user_id, role, invited_by)
VALUES
  ('access_owner_1', 'company_demo', 'user_owner_1', 'owner', NULL),
  ('access_department_head_1', 'company_demo', 'user_department_head_1', 'department_head', 'user_owner_1'),
  ('access_finance_1', 'company_demo', 'user_finance_1', 'finance', 'user_owner_1'),
  ('access_employee_1', 'company_demo', 'user_employee_1', 'employee', 'user_owner_1');

INSERT INTO sessions (id, company_id, actor_id, actor_type, channel)
VALUES
  ('web:desktop:department-head-session', 'company_demo', 'user_department_head_1', 'user', 'desktop'),
  ('web:desktop:finance-session', 'company_demo', 'user_finance_1', 'user', 'desktop'),
  ('share:report:reviewer-session', 'company_demo', 'reviewer@example.com', 'reviewer', 'share');

INSERT INTO teams_user_bindings (
  id,
  company_id,
  user_id,
  teams_user_id,
  teams_tenant_id,
  teams_object_id,
  teams_conversation_id,
  teams_user_name,
  conversation_reference,
  binding_status,
  matched_by
)
VALUES (
  'binding_company_demo_employee',
  'company_demo',
  'user_employee_1',
  'teams-user-1',
  NULL,
  NULL,
  'conversation-1',
  'Employee One',
  '{"service_url":"https://service.example.com","conversation_id":"conversation-1","bot_id":"bot-1"}',
  'temporary_email_match',
  'email'
);
