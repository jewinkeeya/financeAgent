# ruff: noqa: E501
"""freeze wave b classification and reconciliation foundation"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260414_0006"
down_revision = "20260414_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pcg_categories",
        sa.Column("pcg_code", sa.String(length=16), nullable=False),
        sa.Column("pcg_class", sa.Integer(), nullable=False),
        sa.Column("accounting_standard", sa.String(length=32), nullable=False, server_default=sa.text("'PCG_2026'")),
        sa.Column("chart_version", sa.String(length=32), nullable=False, server_default=sa.text("'2026.01'")),
        sa.Column("label_fr", sa.Text(), nullable=False),
        sa.Column("label_en", sa.Text(), nullable=True),
        sa.Column("label_zh", sa.Text(), nullable=True),
        sa.Column("display_name_sme", sa.Text(), nullable=False),
        sa.Column("display_name_fr", sa.Text(), nullable=False),
        sa.Column("display_name_en", sa.Text(), nullable=True),
        sa.Column("display_name_zh", sa.Text(), nullable=True),
        sa.Column("balance_direction", sa.String(length=16), nullable=True),
        sa.Column("needs_invoice", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("industry_scope", sa.JSON(), nullable=False, server_default=sa.text("'[\"generic\"]'")),
        sa.Column("report_bucket", sa.String(length=64), nullable=True),
        sa.Column("allow_manual_classification", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("legal_ref", sa.Text(), nullable=True),
        sa.Column("icon", sa.String(length=32), nullable=True),
        sa.Column("color", sa.String(length=32), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("pcg_code", name=op.f("pk_pcg_categories")),
    )
    op.create_index(op.f("ix_pcg_categories_pcg_class"), "pcg_categories", ["pcg_class"], unique=False)
    op.create_index(op.f("ix_pcg_categories_report_bucket"), "pcg_categories", ["report_bucket"], unique=False)

    op.create_table(
        "company_accounting_profiles",
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("country_code", sa.String(length=2), nullable=False, server_default=sa.text("'FR'")),
        sa.Column("accounting_standard", sa.String(length=32), nullable=False, server_default=sa.text("'PCG_2026'")),
        sa.Column("chart_version", sa.String(length=32), nullable=False, server_default=sa.text("'2026.01'")),
        sa.Column("report_regime", sa.String(length=16), nullable=False, server_default=sa.text("'abrege'")),
        sa.Column("industry_type", sa.String(length=64), nullable=False, server_default=sa.text("'generic'")),
        sa.Column("functional_currency", sa.String(length=3), nullable=False, server_default=sa.text("'EUR'")),
        sa.Column("fiscal_year_start", sa.String(length=10), nullable=False, server_default=sa.text("'2025-01-01'")),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_company_accounting_profiles_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("company_id", name=op.f("pk_company_accounting_profiles")),
    )
    op.create_index(
        op.f("ix_company_accounting_profiles_industry_type"),
        "company_accounting_profiles",
        ["industry_type"],
        unique=False,
    )

    op.create_table(
        "preset_keyword_rules",
        sa.Column("rule_id", sa.String(length=64), nullable=False),
        sa.Column("rule_name", sa.Text(), nullable=False),
        sa.Column("keywords", sa.JSON(), nullable=False),
        sa.Column(
            "match_field",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'counterparty_or_description'"),
        ),
        sa.Column(
            "match_mode",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'contains_any'"),
        ),
        sa.Column("default_pcg_code", sa.String(length=16), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default=sa.text("100")),
        sa.Column("source_scope", sa.String(length=16), nullable=False, server_default=sa.text("'system'")),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["default_pcg_code"],
            ["pcg_categories.pcg_code"],
            name=op.f("fk_preset_keyword_rules_default_pcg_code_pcg_categories"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("rule_id", name=op.f("pk_preset_keyword_rules")),
    )
    op.create_index(op.f("ix_preset_keyword_rules_priority"), "preset_keyword_rules", ["priority"], unique=False)

    op.create_table(
        "preset_keyword_rule_overrides",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("rule_id", sa.String(length=64), nullable=False),
        sa.Column("industry_type", sa.String(length=64), nullable=False),
        sa.Column("override_pcg_code", sa.String(length=16), nullable=False),
        sa.Column("confidence_override", sa.Float(), nullable=True),
        sa.Column("priority_override", sa.Integer(), nullable=True),
        sa.Column("override_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["override_pcg_code"],
            ["pcg_categories.pcg_code"],
            name=op.f("fk_preset_keyword_rule_overrides_override_pcg_code_pcg_categories"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["preset_keyword_rules.rule_id"],
            name=op.f("fk_preset_keyword_rule_overrides_rule_id_preset_keyword_rules"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_preset_keyword_rule_overrides")),
        sa.UniqueConstraint("rule_id", "industry_type", name="uq_preset_keyword_rule_overrides_rule_industry"),
    )
    op.create_index(
        op.f("ix_preset_keyword_rule_overrides_rule_id"),
        "preset_keyword_rule_overrides",
        ["rule_id"],
        unique=False,
    )

    with op.batch_alter_table("invoices") as batch_op:
        batch_op.add_column(sa.Column("supplier_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("invoice_number", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("invoice_date", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("invoice_amount_minor", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'EUR'")))
        batch_op.add_column(sa.Column("suggested_category_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("suggested_pcg_code", sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column("line_items_json", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("ocr_confidence", sa.Float(), nullable=True))
        batch_op.add_column(
            sa.Column("invoice_status", sa.String(length=32), nullable=False, server_default=sa.text("'pending_confirmation'"))
        )

    with op.batch_alter_table("transactions") as batch_op:
        batch_op.add_column(sa.Column("counterparty_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("description", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("bank_reference", sa.String(length=255), nullable=True))
        batch_op.add_column(
            sa.Column("reconciliation_status", sa.String(length=32), nullable=False, server_default=sa.text("'pending'"))
        )
        batch_op.add_column(sa.Column("original_currency", sa.String(length=3), nullable=True))
        batch_op.add_column(sa.Column("original_amount_minor", sa.Integer(), nullable=True))

    with op.batch_alter_table("classifications") as batch_op:
        batch_op.add_column(sa.Column("invoice_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("pcg_name_fr", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("pcg_name_en", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("classification_status", sa.String(length=32), nullable=False, server_default=sa.text("'pending'"))
        )
        batch_op.add_column(sa.Column("reconciliation_status", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("confidence", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("source", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("reasoning", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("matched_rule_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("industry_type", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("created_by", sa.String(length=32), nullable=False, server_default=sa.text("'system'"))
        )
        batch_op.add_column(sa.Column("version_no", sa.Integer(), nullable=False, server_default=sa.text("1")))
    op.create_index("uq_classifications_transaction_id", "classifications", ["transaction_id"], unique=True)

    with op.batch_alter_table("approval_tickets") as batch_op:
        batch_op.add_column(sa.Column("counterparty_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("expected_date", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("due_date", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("external_reference", sa.String(length=255), nullable=True))

    op.create_table(
        "invoice_transaction_matches",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("approval_ticket_id", sa.String(length=64), nullable=True),
        sa.Column("invoice_id", sa.String(length=64), nullable=True),
        sa.Column("transaction_id", sa.String(length=64), nullable=True),
        sa.Column("batch_id", sa.String(length=64), nullable=True),
        sa.Column("match_status", sa.String(length=32), nullable=False),
        sa.Column("reconciliation_status", sa.String(length=32), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("match_confidence", sa.String(length=16), nullable=True),
        sa.Column("match_source", sa.String(length=32), nullable=True),
        sa.Column("candidate_rank", sa.Integer(), nullable=True),
        sa.Column("collision_group_key", sa.String(length=128), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["approval_ticket_id"],
            ["approval_tickets.id"],
            name=op.f("fk_invoice_transaction_matches_approval_ticket_id_approval_tickets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_invoice_transaction_matches_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_invoice_transaction_matches_invoice_id_invoices"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["transactions.id"],
            name=op.f("fk_invoice_transaction_matches_transaction_id_transactions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoice_transaction_matches")),
    )
    op.create_index(
        op.f("ix_invoice_transaction_matches_company_id"),
        "invoice_transaction_matches",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_invoice_transaction_matches_batch_id"),
        "invoice_transaction_matches",
        ["batch_id"],
        unique=False,
    )

    op.create_table(
        "reconciliation_allocations",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("allocation_group_id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("source_object_type", sa.String(length=64), nullable=False),
        sa.Column("source_object_id", sa.String(length=64), nullable=False),
        sa.Column("bank_transaction_id", sa.String(length=64), nullable=False),
        sa.Column("allocated_amount_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'EUR'")),
        sa.Column("allocation_direction", sa.String(length=16), nullable=False),
        sa.Column("match_mode", sa.String(length=16), nullable=False),
        sa.Column("match_evidence_json", sa.JSON(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("confirmed_by", sa.String(length=64), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'draft'")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["bank_transaction_id"],
            ["transactions.id"],
            name=op.f("fk_reconciliation_allocations_bank_transaction_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_reconciliation_allocations_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["confirmed_by"],
            ["users.id"],
            name=op.f("fk_reconciliation_allocations_confirmed_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reconciliation_allocations")),
        sa.UniqueConstraint(
            "company_id",
            "allocation_group_id",
            "source_object_type",
            "source_object_id",
            "bank_transaction_id",
            name="uq_reconciliation_allocations_group_source_bank_txn",
        ),
    )
    op.create_index(
        op.f("ix_reconciliation_allocations_allocation_group_id"),
        "reconciliation_allocations",
        ["allocation_group_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_reconciliation_allocations_company_id"),
        "reconciliation_allocations",
        ["company_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_reconciliation_allocations_company_id"), table_name="reconciliation_allocations")
    op.drop_index(op.f("ix_reconciliation_allocations_allocation_group_id"), table_name="reconciliation_allocations")
    op.drop_table("reconciliation_allocations")

    op.drop_index(op.f("ix_invoice_transaction_matches_batch_id"), table_name="invoice_transaction_matches")
    op.drop_index(op.f("ix_invoice_transaction_matches_company_id"), table_name="invoice_transaction_matches")
    op.drop_table("invoice_transaction_matches")

    with op.batch_alter_table("approval_tickets") as batch_op:
        batch_op.drop_column("external_reference")
        batch_op.drop_column("due_date")
        batch_op.drop_column("expected_date")
        batch_op.drop_column("counterparty_name")

    op.drop_index("uq_classifications_transaction_id", table_name="classifications")
    with op.batch_alter_table("classifications") as batch_op:
        batch_op.drop_column("version_no")
        batch_op.drop_column("created_by")
        batch_op.drop_column("industry_type")
        batch_op.drop_column("matched_rule_id")
        batch_op.drop_column("reasoning")
        batch_op.drop_column("source")
        batch_op.drop_column("confidence")
        batch_op.drop_column("reconciliation_status")
        batch_op.drop_column("classification_status")
        batch_op.drop_column("pcg_name_en")
        batch_op.drop_column("pcg_name_fr")
        batch_op.drop_column("invoice_id")

    with op.batch_alter_table("transactions") as batch_op:
        batch_op.drop_column("original_amount_minor")
        batch_op.drop_column("original_currency")
        batch_op.drop_column("reconciliation_status")
        batch_op.drop_column("bank_reference")
        batch_op.drop_column("description")
        batch_op.drop_column("counterparty_name")

    with op.batch_alter_table("invoices") as batch_op:
        batch_op.drop_column("invoice_status")
        batch_op.drop_column("ocr_confidence")
        batch_op.drop_column("line_items_json")
        batch_op.drop_column("suggested_pcg_code")
        batch_op.drop_column("suggested_category_id")
        batch_op.drop_column("currency")
        batch_op.drop_column("invoice_amount_minor")
        batch_op.drop_column("invoice_date")
        batch_op.drop_column("invoice_number")
        batch_op.drop_column("supplier_name")

    op.drop_index(op.f("ix_preset_keyword_rule_overrides_rule_id"), table_name="preset_keyword_rule_overrides")
    op.drop_table("preset_keyword_rule_overrides")

    op.drop_index(op.f("ix_preset_keyword_rules_priority"), table_name="preset_keyword_rules")
    op.drop_table("preset_keyword_rules")

    op.drop_index(
        op.f("ix_company_accounting_profiles_industry_type"),
        table_name="company_accounting_profiles",
    )
    op.drop_table("company_accounting_profiles")

    op.drop_index(op.f("ix_pcg_categories_report_bucket"), table_name="pcg_categories")
    op.drop_index(op.f("ix_pcg_categories_pcg_class"), table_name="pcg_categories")
    op.drop_table("pcg_categories")
