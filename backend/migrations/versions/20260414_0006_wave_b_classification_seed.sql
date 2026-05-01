-- Wave B classification / reconciliation seed
-- 参考 PRD09，补齐 PCG 科目主数据与首批关键词规则。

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
) VALUES
    ('401', 4, 'PCG_2026', '2026.01', 'Fournisseurs', 'Suppliers', '供应商', 'Supplier Payables', 'Fournisseurs', 'Suppliers', '供应商应付款', 'CREDIT', 0, '["generic"]', 'suppliers', 1, 'PCG 2026 Classe 4', 'briefcase', '#475569', 1),
    ('411', 4, 'PCG_2026', '2026.01', 'Clients', 'Customers', '客户', 'Customer Receivables', 'Clients', 'Customers', '客户应收款', 'DEBIT', 0, '["generic"]', 'customers', 1, 'PCG 2026 Classe 4', 'users', '#2563eb', 1),
    ('512', 5, 'PCG_2026', '2026.01', 'Banques', 'Bank Accounts', '银行存款', 'Bank Balance', 'Banques', 'Bank Accounts', '银行账户', 'DEBIT', 0, '["generic"]', 'cash_and_bank', 1, 'PCG 2026 Classe 5', 'wallet', '#0f766e', 1),
    ('6061', 6, 'PCG_2026', '2026.01', 'Fournitures non stockables - Eau, energie', 'Utilities', '水电能源', 'Utilities', 'Eau et energie', 'Utilities', '水电能源', 'DEBIT', 1, '["generic"]', 'utilities', 1, 'PCG 2026 Classe 6', 'zap', '#ea580c', 1),
    ('6064', 6, 'PCG_2026', '2026.01', 'Fournitures administratives', 'Office Supplies', '办公用品', 'Office Supplies', 'Fournitures administratives', 'Office Supplies', '办公用品', 'DEBIT', 1, '["generic"]', 'office_supplies', 1, 'PCG 2026 Classe 6', 'archive', '#d97706', 1),
    ('6132', 6, 'PCG_2026', '2026.01', 'Locations immobilieres', 'Rent', '房屋租赁', 'Rent', 'Locations immobilieres', 'Rent', '房租', 'DEBIT', 1, '["generic"]', 'rent', 1, 'PCG 2026 Classe 6', 'home', '#334155', 1),
    ('6135', 6, 'PCG_2026', '2026.01', 'Locations mobiliere et charges assimilables', 'Software and Equipment Rentals', '设备与软件租赁', 'Software & Equipment', 'Locations mobiliere et charges assimilables', 'Software and Equipment Rentals', '设备与软件租赁', 'DEBIT', 1, '["service","generic"]', 'software_and_tools', 1, 'PCG 2026 Classe 6', 'monitor', '#1d4ed8', 1),
    ('616', 6, 'PCG_2026', '2026.01', 'Primes d assurances', 'Insurance', '保险费', 'Insurance', 'Primes d assurances', 'Insurance', '保险', 'DEBIT', 1, '["generic"]', 'insurance', 1, 'PCG 2026 Classe 6', 'shield', '#0f766e', 1),
    ('6226', 6, 'PCG_2026', '2026.01', 'Honoraires', 'Professional Fees', '专业服务费', 'Professional Fees', 'Honoraires', 'Professional Fees', '专业服务费', 'DEBIT', 1, '["generic"]', 'professional_fees', 1, 'PCG 2026 Classe 6', 'scale', '#7c2d12', 1),
    ('6251', 6, 'PCG_2026', '2026.01', 'Voyages et deplacements', 'Travel and Transport', '差旅交通费', 'Travel & Transport', 'Voyages et deplacements', 'Travel and Transport', '差旅交通', 'DEBIT', 1, '["generic"]', 'travel', 1, 'PCG 2026 Classe 6', 'car', '#0369a1', 1),
    ('626', 6, 'PCG_2026', '2026.01', 'Frais postaux et telecommunications', 'Telecom and Internet', '通信网络费', 'Telecom & Internet', 'Frais postaux et telecommunications', 'Telecom and Internet', '通信与网络', 'DEBIT', 1, '["generic","service"]', 'telecom', 1, 'PCG 2026 Classe 6', 'phone', '#2563eb', 1),
    ('627', 6, 'PCG_2026', '2026.01', 'Services bancaires et assimiles', 'Bank Fees', '银行手续费', 'Bank Fees', 'Services bancaires et assimiles', 'Bank Fees', '银行手续费', 'DEBIT', 0, '["generic"]', 'bank_fees', 1, 'PCG 2026 Classe 6', 'landmark', '#0891b2', 1),
    ('635', 6, 'PCG_2026', '2026.01', 'Autres impots, taxes et versements assimiles', 'Taxes and Duties', '税费', 'Taxes & Duties', 'Impots et taxes', 'Taxes and Duties', '税费', 'DEBIT', 0, '["generic"]', 'taxes', 1, 'PCG 2026 Classe 6', 'receipt', '#7c2d12', 1),
    ('641', 6, 'PCG_2026', '2026.01', 'Remunerations du personnel', 'Payroll', '工资薪酬', 'Payroll', 'Remunerations du personnel', 'Payroll', '工资薪酬', 'DEBIT', 0, '["generic"]', 'payroll', 1, 'PCG 2026 Classe 6', 'badge-euro', '#4338ca', 1),
    ('645', 6, 'PCG_2026', '2026.01', 'Charges de securite sociale et de prevoyance', 'Social Contributions', '社保缴费', 'Social Contributions', 'Charges sociales', 'Social Contributions', '社保缴费', 'DEBIT', 0, '["generic"]', 'social_charges', 1, 'PCG 2026 Classe 6', 'heart-pulse', '#dc2626', 1),
    ('6616', 6, 'PCG_2026', '2026.01', 'Interets bancaires et sur operations de financement', 'Interest Expense', '利息支出', 'Interest Expense', 'Interets bancaires', 'Interest Expense', '利息支出', 'DEBIT', 0, '["generic"]', 'financial_charges', 1, 'PCG 2026 Classe 6', 'percent', '#7c3aed', 1),
    ('706', 7, 'PCG_2026', '2026.01', 'Prestations de services', 'Service Revenue', '服务收入', 'Service Revenue', 'Prestations de services', 'Service Revenue', '服务收入', 'CREDIT', 0, '["service","generic"]', 'service_revenue', 1, 'PCG 2026 Classe 7', 'briefcase-business', '#15803d', 1),
    ('707', 7, 'PCG_2026', '2026.01', 'Ventes de marchandises', 'Sales Revenue', '销售收入', 'Sales Revenue', 'Ventes de marchandises', 'Sales Revenue', '销售收入', 'CREDIT', 0, '["commerce","generic"]', 'goods_revenue', 1, 'PCG 2026 Classe 7', 'shopping-cart', '#16a34a', 1)
ON CONFLICT (pcg_code) DO UPDATE SET
    pcg_class = excluded.pcg_class,
    accounting_standard = excluded.accounting_standard,
    chart_version = excluded.chart_version,
    label_fr = excluded.label_fr,
    label_en = excluded.label_en,
    label_zh = excluded.label_zh,
    display_name_sme = excluded.display_name_sme,
    display_name_fr = excluded.display_name_fr,
    display_name_en = excluded.display_name_en,
    display_name_zh = excluded.display_name_zh,
    balance_direction = excluded.balance_direction,
    needs_invoice = excluded.needs_invoice,
    industry_scope = excluded.industry_scope,
    report_bucket = excluded.report_bucket,
    allow_manual_classification = excluded.allow_manual_classification,
    legal_ref = excluded.legal_ref,
    icon = excluded.icon,
    color = excluded.color,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO preset_keyword_rules (
    rule_id,
    rule_name,
    keywords,
    match_field,
    match_mode,
    default_pcg_code,
    confidence,
    priority,
    source_scope,
    notes,
    is_active
) VALUES
    ('rule_rent', '租金 / 房租支出', '["LOYER","RENT","BAIL"]', 'counterparty_or_description', 'contains_any', '6132', 0.95, 100, 'system', 'Rent and lease expenses', 1),
    ('rule_payroll', '工资薪酬支出', '["SALAI","PAYROLL","GRS"]', 'counterparty_or_description', 'contains_any', '641', 0.98, 100, 'system', 'Payroll expenses', 1),
    ('rule_social', '社保与雇主缴费支出', '["CPF","COTISATION","SOCIAL"]', 'counterparty_or_description', 'contains_any', '645', 0.98, 100, 'system', 'Employer social contribution expenses', 1),
    ('rule_telecom', '通讯与网络费用', '["TELECOMMUNI","TELECOM","ORANGE","SFR","FREE","SINGTEL"]', 'counterparty_or_description', 'contains_any', '626', 0.93, 90, 'system', 'Telecom and internet expenses', 1),
    ('rule_bank_fee', '银行手续费', '["BANK CHARGE","COMM & CHARGES","OTT CHG"]', 'counterparty_or_description', 'contains_any', '627', 0.99, 100, 'system', 'Bank service fees', 1),
    ('rule_interest', '利息支出', '["INTEREST","INTERET"]', 'counterparty_or_description', 'contains_any', '6616', 0.97, 95, 'system', 'Interest expenses', 1),
    ('rule_sales', '销售收入 / 服务收入', '["VENTE","SALES","INVOICE","INV/","SUBSCRIPTION"]', 'counterparty_or_description', 'contains_any', '707', 0.90, 85, 'system', 'Revenue classification, with service-industry override', 1)
ON CONFLICT (rule_id) DO UPDATE SET
    rule_name = excluded.rule_name,
    keywords = excluded.keywords,
    match_field = excluded.match_field,
    match_mode = excluded.match_mode,
    default_pcg_code = excluded.default_pcg_code,
    confidence = excluded.confidence,
    priority = excluded.priority,
    source_scope = excluded.source_scope,
    notes = excluded.notes,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO preset_keyword_rule_overrides (
    rule_id,
    industry_type,
    override_pcg_code,
    confidence_override,
    priority_override,
    override_reason
) VALUES
    ('rule_sales', 'service', '706', 0.95, 120, 'Service companies classify revenue as service revenue')
ON CONFLICT (rule_id, industry_type) DO UPDATE SET
    override_pcg_code = excluded.override_pcg_code,
    confidence_override = excluded.confidence_override,
    priority_override = excluded.priority_override,
    override_reason = excluded.override_reason,
    updated_at = CURRENT_TIMESTAMP;

INSERT INTO company_accounting_profiles (
    company_id,
    country_code,
    accounting_standard,
    chart_version,
    report_regime,
    industry_type,
    functional_currency,
    fiscal_year_start,
    notes,
    is_active
)
SELECT
    companies.id,
    'FR',
    'PCG_2026',
    '2026.01',
    'base',
    CASE
        WHEN settings.industry_type IS NOT NULL AND settings.industry_type <> 'unknown' THEN settings.industry_type
        ELSE 'generic'
    END,
    'EUR',
    '2025-01-01',
    'Wave B default accounting profile seed',
    1
FROM companies
LEFT JOIN settings ON settings.company_id = companies.id
ON CONFLICT (company_id) DO UPDATE SET
    country_code = excluded.country_code,
    accounting_standard = excluded.accounting_standard,
    chart_version = excluded.chart_version,
    report_regime = excluded.report_regime,
    industry_type = excluded.industry_type,
    functional_currency = excluded.functional_currency,
    fiscal_year_start = excluded.fiscal_year_start,
    notes = excluded.notes,
    is_active = excluded.is_active,
    updated_at = CURRENT_TIMESTAMP;
