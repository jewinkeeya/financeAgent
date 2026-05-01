-- Wave D ledger posting seed
-- 使用前请先执行 alembic upgrade head。

INSERT INTO pcg_categories (
    pcg_code,
    pcg_class,
    accounting_standard,
    chart_version,
    label_fr,
    label_en,
    label_zh,
    display_name_sme,
    display_name_fr,
    display_name_en,
    display_name_zh,
    balance_direction,
    needs_invoice,
    industry_scope,
    report_bucket,
    allow_manual_classification,
    legal_ref,
    icon,
    color,
    is_active
)
VALUES (
    '4671',
    4,
    'PCG_2026',
    '2026.01',
    'Avances et acomptes du personnel',
    'Employee Clearing',
    '员工往来清算',
    'Employee Clearing',
    'Avances et acomptes du personnel',
    'Employee Clearing',
    '员工往来清算',
    'DEBIT',
    0,
    '["generic"]',
    'employee_clearing',
    1,
    'PCG 2026 Classe 4',
    'users-round',
    '#7c3aed',
    1
)
ON CONFLICT (pcg_code) DO UPDATE SET
    label_fr = excluded.label_fr,
    label_en = excluded.label_en,
    label_zh = excluded.label_zh,
    display_name_sme = excluded.display_name_sme,
    display_name_fr = excluded.display_name_fr,
    display_name_en = excluded.display_name_en,
    display_name_zh = excluded.display_name_zh,
    balance_direction = excluded.balance_direction,
    report_bucket = excluded.report_bucket,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO posting_rule_templates (
    id,
    company_id,
    template_code,
    event_type,
    scenario_code,
    entry_mode,
    line_matrix_json,
    dimension_policy_json,
    active_version,
    is_active
)
SELECT
    'seed-' || companies.id || '-tpl-expense-recognition-v1',
    companies.id,
    'tpl_expense_recognition_v1',
    'expense_recognition',
    'default',
    'recognition',
    '[{"line_no":1,"side":"debit","pcg_selector":"classification_pcg","amount_source":"amount_minor"},{"line_no":2,"side":"credit","pcg_selector":"401","amount_source":"amount_minor"}]',
    '{"requires_ticket":true}',
    1,
    1
FROM companies
ON CONFLICT (company_id, template_code, active_version) DO UPDATE SET
    event_type = excluded.event_type,
    scenario_code = excluded.scenario_code,
    entry_mode = excluded.entry_mode,
    line_matrix_json = excluded.line_matrix_json,
    dimension_policy_json = excluded.dimension_policy_json,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO posting_rule_templates (
    id,
    company_id,
    template_code,
    event_type,
    scenario_code,
    entry_mode,
    line_matrix_json,
    dimension_policy_json,
    active_version,
    is_active
)
SELECT
    'seed-' || companies.id || '-tpl-employee-reimbursement-recognition-v1',
    companies.id,
    'tpl_employee_reimbursement_recognition_v1',
    'employee_reimbursement_recognition',
    'default',
    'recognition',
    '[{"line_no":1,"side":"debit","pcg_selector":"classification_pcg","amount_source":"amount_minor"},{"line_no":2,"side":"credit","pcg_selector":"4671","amount_source":"amount_minor"}]',
    '{"requires_ticket":true,"requires_employee_context":true}',
    1,
    1
FROM companies
ON CONFLICT (company_id, template_code, active_version) DO UPDATE SET
    event_type = excluded.event_type,
    scenario_code = excluded.scenario_code,
    entry_mode = excluded.entry_mode,
    line_matrix_json = excluded.line_matrix_json,
    dimension_policy_json = excluded.dimension_policy_json,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO posting_rule_templates (
    id,
    company_id,
    template_code,
    event_type,
    scenario_code,
    entry_mode,
    line_matrix_json,
    dimension_policy_json,
    active_version,
    is_active
)
SELECT
    'seed-' || companies.id || '-tpl-employee-reimbursement-settlement-v1',
    companies.id,
    'tpl_employee_reimbursement_settlement_v1',
    'employee_reimbursement_settlement',
    'default',
    'settlement',
    '[{"line_no":1,"side":"debit","pcg_selector":"4671","amount_source":"amount_minor"},{"line_no":2,"side":"credit","pcg_selector":"512","amount_source":"amount_minor"}]',
    '{"requires_allocation_group":true,"requires_employee_context":true}',
    1,
    1
FROM companies
ON CONFLICT (company_id, template_code, active_version) DO UPDATE SET
    event_type = excluded.event_type,
    scenario_code = excluded.scenario_code,
    entry_mode = excluded.entry_mode,
    line_matrix_json = excluded.line_matrix_json,
    dimension_policy_json = excluded.dimension_policy_json,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO posting_rule_templates (
    id,
    company_id,
    template_code,
    event_type,
    scenario_code,
    entry_mode,
    line_matrix_json,
    dimension_policy_json,
    active_version,
    is_active
)
SELECT
    'seed-' || companies.id || '-tpl-supplier-settlement-v1',
    companies.id,
    'tpl_supplier_settlement_v1',
    'supplier_settlement',
    'default',
    'settlement',
    '[{"line_no":1,"side":"debit","pcg_selector":"401","amount_source":"amount_minor"},{"line_no":2,"side":"credit","pcg_selector":"512","amount_source":"amount_minor"}]',
    '{"requires_allocation_group":true}',
    1,
    1
FROM companies
ON CONFLICT (company_id, template_code, active_version) DO UPDATE SET
    event_type = excluded.event_type,
    scenario_code = excluded.scenario_code,
    entry_mode = excluded.entry_mode,
    line_matrix_json = excluded.line_matrix_json,
    dimension_policy_json = excluded.dimension_policy_json,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO posting_rule_templates (
    id,
    company_id,
    template_code,
    event_type,
    scenario_code,
    entry_mode,
    line_matrix_json,
    dimension_policy_json,
    active_version,
    is_active
)
SELECT
    'seed-' || companies.id || '-tpl-revenue-recognition-v1',
    companies.id,
    'tpl_revenue_recognition_v1',
    'revenue_recognition',
    'default',
    'recognition',
    '[{"line_no":1,"side":"debit","pcg_selector":"411","amount_source":"amount_minor"},{"line_no":2,"side":"credit","pcg_selector":"classification_pcg","amount_source":"amount_minor"}]',
    '{"requires_ticket":true,"requires_customer_context":true}',
    1,
    1
FROM companies
ON CONFLICT (company_id, template_code, active_version) DO UPDATE SET
    event_type = excluded.event_type,
    scenario_code = excluded.scenario_code,
    entry_mode = excluded.entry_mode,
    line_matrix_json = excluded.line_matrix_json,
    dimension_policy_json = excluded.dimension_policy_json,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO posting_rule_templates (
    id,
    company_id,
    template_code,
    event_type,
    scenario_code,
    entry_mode,
    line_matrix_json,
    dimension_policy_json,
    active_version,
    is_active
)
SELECT
    'seed-' || companies.id || '-tpl-customer-collection-v1',
    companies.id,
    'tpl_customer_collection_v1',
    'customer_collection',
    'default',
    'settlement',
    '[{"line_no":1,"side":"debit","pcg_selector":"512","amount_source":"amount_minor"},{"line_no":2,"side":"credit","pcg_selector":"411","amount_source":"amount_minor"}]',
    '{"requires_allocation_group":true,"requires_customer_context":true}',
    1,
    1
FROM companies
ON CONFLICT (company_id, template_code, active_version) DO UPDATE SET
    event_type = excluded.event_type,
    scenario_code = excluded.scenario_code,
    entry_mode = excluded.entry_mode,
    line_matrix_json = excluded.line_matrix_json,
    dimension_policy_json = excluded.dimension_policy_json,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO posting_rule_templates (
    id,
    company_id,
    template_code,
    event_type,
    scenario_code,
    entry_mode,
    line_matrix_json,
    dimension_policy_json,
    active_version,
    is_active
)
SELECT
    'seed-' || companies.id || '-tpl-direct-bank-expense-v1',
    companies.id,
    'tpl_direct_bank_expense_v1',
    'direct_bank_expense',
    'default',
    'recognition',
    '[{"line_no":1,"side":"debit","pcg_selector":"classification_pcg","amount_source":"amount_minor"},{"line_no":2,"side":"credit","pcg_selector":"512","amount_source":"amount_minor"}]',
    '{"requires_transaction":true}',
    1,
    1
FROM companies
ON CONFLICT (company_id, template_code, active_version) DO UPDATE SET
    event_type = excluded.event_type,
    scenario_code = excluded.scenario_code,
    entry_mode = excluded.entry_mode,
    line_matrix_json = excluded.line_matrix_json,
    dimension_policy_json = excluded.dimension_policy_json,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;
