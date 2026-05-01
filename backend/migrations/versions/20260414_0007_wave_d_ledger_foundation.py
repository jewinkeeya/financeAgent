# ruff: noqa: E501
"""add wave d ledger posting foundation"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260414_0007"
down_revision = "20260414_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "approval_posting_links",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("ticket_id", sa.String(length=64), nullable=False),
        sa.Column("ticket_type", sa.String(length=32), nullable=False),
        sa.Column("allocation_group_id", sa.String(length=64), nullable=True),
        sa.Column("payment_execution_ref", sa.String(length=128), nullable=True),
        sa.Column("approval_display_ref", sa.String(length=255), nullable=True),
        sa.Column("bank_reference_json", sa.JSON(), nullable=True),
        sa.Column(
            "posting_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'not_started'"),
        ),
        sa.Column(
            "posting_refs_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("last_posted_at", sa.DateTime(timezone=True), nullable=True),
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
            name=op.f("fk_approval_posting_links_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_posting_links")),
        sa.UniqueConstraint(
            "company_id",
            "ticket_id",
            "ticket_type",
            name="uq_approval_posting_links_ticket",
        ),
    )
    op.create_index(
        op.f("ix_approval_posting_links_company_id"),
        "approval_posting_links",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_approval_posting_links_ticket_id"),
        "approval_posting_links",
        ["ticket_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_approval_posting_links_ticket_type"),
        "approval_posting_links",
        ["ticket_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_approval_posting_links_allocation_group_id"),
        "approval_posting_links",
        ["allocation_group_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_approval_posting_links_payment_execution_ref"),
        "approval_posting_links",
        ["payment_execution_ref"],
        unique=False,
    )

    op.create_table(
        "posting_rule_templates",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("template_code", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("scenario_code", sa.String(length=64), nullable=False),
        sa.Column("entry_mode", sa.String(length=16), nullable=False),
        sa.Column("line_matrix_json", sa.JSON(), nullable=False),
        sa.Column(
            "dimension_policy_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("active_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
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
            name=op.f("fk_posting_rule_templates_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_posting_rule_templates")),
        sa.UniqueConstraint(
            "company_id",
            "template_code",
            "active_version",
            name="uq_posting_rule_templates_company_code_version",
        ),
    )
    op.create_index(
        op.f("ix_posting_rule_templates_company_id"),
        "posting_rule_templates",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_posting_rule_templates_event_type"),
        "posting_rule_templates",
        ["event_type"],
        unique=False,
    )

    op.create_table(
        "accounting_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_id", sa.String(length=64), nullable=False),
        sa.Column("source_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("scenario_code", sa.String(length=64), nullable=False),
        sa.Column("accounting_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'EUR'")),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "payload_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "created_by",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'system'"),
        ),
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
            name=op.f("fk_accounting_events_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounting_events")),
        sa.UniqueConstraint("idempotency_key", name="uq_accounting_events_idempotency_key"),
    )
    op.create_index(
        op.f("ix_accounting_events_company_id"),
        "accounting_events",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_accounting_events_event_type"),
        "accounting_events",
        ["event_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_accounting_events_source_id"),
        "accounting_events",
        ["source_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_accounting_events_accounting_date"),
        "accounting_events",
        ["accounting_date"],
        unique=False,
    )

    op.create_table(
        "journal_entries",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("source_event_id", sa.String(length=64), nullable=False),
        sa.Column("entry_no", sa.String(length=64), nullable=False),
        sa.Column("entry_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_type", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'draft'"),
        ),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'EUR'")),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("reversal_of_entry_id", sa.String(length=64), nullable=True),
        sa.Column("total_debit_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_credit_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_balanced", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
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
            name=op.f("fk_journal_entries_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "entry_type IN ('recognition', 'settlement', 'reversal', 'adjustment')",
            name=op.f("ck_journal_entries_journal_entries_entry_type"),
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'pending_posting', 'posted', 'reversed')",
            name=op.f("ck_journal_entries_journal_entries_status"),
        ),
        sa.CheckConstraint(
            "total_debit_minor = total_credit_minor",
            name=op.f("ck_journal_entries_journal_entries_balanced_totals"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_journal_entries")),
        sa.UniqueConstraint("company_id", "entry_no", name="uq_journal_entries_company_entry_no"),
    )
    op.create_index(
        op.f("ix_journal_entries_company_id"),
        "journal_entries",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_journal_entries_source_event_id"),
        "journal_entries",
        ["source_event_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_journal_entries_entry_date"),
        "journal_entries",
        ["entry_date"],
        unique=False,
    )

    op.create_table(
        "journal_lines",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("entry_id", sa.String(length=64), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("pcg_code", sa.String(length=16), nullable=False),
        sa.Column("debit_amount_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("credit_amount_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("counterparty_type", sa.String(length=32), nullable=True),
        sa.Column("counterparty_id", sa.String(length=64), nullable=True),
        sa.Column("ticket_id", sa.String(length=64), nullable=True),
        sa.Column("invoice_id", sa.String(length=64), nullable=True),
        sa.Column("bank_transaction_id", sa.String(length=64), nullable=True),
        sa.Column("allocation_group_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["entry_id"],
            ["journal_entries.id"],
            name=op.f("fk_journal_lines_entry_id_journal_entries"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["pcg_code"],
            ["pcg_categories.pcg_code"],
            name=op.f("fk_journal_lines_pcg_code_pcg_categories"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "line_no >= 1",
            name=op.f("ck_journal_lines_journal_lines_positive_line_no"),
        ),
        sa.CheckConstraint(
            "((debit_amount_minor > 0 AND credit_amount_minor = 0) "
            "OR (credit_amount_minor > 0 AND debit_amount_minor = 0))",
            name=op.f("ck_journal_lines_journal_lines_single_sided_amount"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_journal_lines")),
        sa.UniqueConstraint("entry_id", "line_no", name="uq_journal_lines_entry_line_no"),
    )
    op.create_index(op.f("ix_journal_lines_entry_id"), "journal_lines", ["entry_id"], unique=False)
    op.create_index(op.f("ix_journal_lines_pcg_code"), "journal_lines", ["pcg_code"], unique=False)
    op.create_index(op.f("ix_journal_lines_ticket_id"), "journal_lines", ["ticket_id"], unique=False)
    op.create_index(op.f("ix_journal_lines_invoice_id"), "journal_lines", ["invoice_id"], unique=False)
    op.create_index(
        op.f("ix_journal_lines_bank_transaction_id"),
        "journal_lines",
        ["bank_transaction_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_journal_lines_allocation_group_id"),
        "journal_lines",
        ["allocation_group_id"],
        unique=False,
    )

    op.create_table(
        "ledger_account_balances",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("pcg_code", sa.String(length=16), nullable=False),
        sa.Column("opening_debit_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("opening_credit_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("period_debit_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("period_credit_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("closing_debit_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("closing_credit_minor", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_ledger_account_balances_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["pcg_code"],
            ["pcg_categories.pcg_code"],
            name=op.f("fk_ledger_account_balances_pcg_code_pcg_categories"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ledger_account_balances")),
        sa.UniqueConstraint(
            "company_id",
            "fiscal_year",
            "period_key",
            "pcg_code",
            name="uq_ledger_account_balances_company_period_pcg",
        ),
    )
    op.create_index(
        op.f("ix_ledger_account_balances_company_id"),
        "ledger_account_balances",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_ledger_account_balances_fiscal_year"),
        "ledger_account_balances",
        ["fiscal_year"],
        unique=False,
    )
    op.create_index(
        op.f("ix_ledger_account_balances_period_key"),
        "ledger_account_balances",
        ["period_key"],
        unique=False,
    )
    op.create_index(
        op.f("ix_ledger_account_balances_pcg_code"),
        "ledger_account_balances",
        ["pcg_code"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_ledger_account_balances_pcg_code"), table_name="ledger_account_balances")
    op.drop_index(op.f("ix_ledger_account_balances_period_key"), table_name="ledger_account_balances")
    op.drop_index(op.f("ix_ledger_account_balances_fiscal_year"), table_name="ledger_account_balances")
    op.drop_index(op.f("ix_ledger_account_balances_company_id"), table_name="ledger_account_balances")
    op.drop_table("ledger_account_balances")

    op.drop_index(op.f("ix_journal_lines_allocation_group_id"), table_name="journal_lines")
    op.drop_index(op.f("ix_journal_lines_bank_transaction_id"), table_name="journal_lines")
    op.drop_index(op.f("ix_journal_lines_invoice_id"), table_name="journal_lines")
    op.drop_index(op.f("ix_journal_lines_ticket_id"), table_name="journal_lines")
    op.drop_index(op.f("ix_journal_lines_pcg_code"), table_name="journal_lines")
    op.drop_index(op.f("ix_journal_lines_entry_id"), table_name="journal_lines")
    op.drop_table("journal_lines")

    op.drop_index(op.f("ix_journal_entries_entry_date"), table_name="journal_entries")
    op.drop_index(op.f("ix_journal_entries_source_event_id"), table_name="journal_entries")
    op.drop_index(op.f("ix_journal_entries_company_id"), table_name="journal_entries")
    op.drop_table("journal_entries")

    op.drop_index(op.f("ix_accounting_events_accounting_date"), table_name="accounting_events")
    op.drop_index(op.f("ix_accounting_events_source_id"), table_name="accounting_events")
    op.drop_index(op.f("ix_accounting_events_event_type"), table_name="accounting_events")
    op.drop_index(op.f("ix_accounting_events_company_id"), table_name="accounting_events")
    op.drop_table("accounting_events")

    op.drop_index(op.f("ix_posting_rule_templates_event_type"), table_name="posting_rule_templates")
    op.drop_index(op.f("ix_posting_rule_templates_company_id"), table_name="posting_rule_templates")
    op.drop_table("posting_rule_templates")

    op.drop_index(
        op.f("ix_approval_posting_links_payment_execution_ref"),
        table_name="approval_posting_links",
    )
    op.drop_index(
        op.f("ix_approval_posting_links_allocation_group_id"),
        table_name="approval_posting_links",
    )
    op.drop_index(op.f("ix_approval_posting_links_ticket_type"), table_name="approval_posting_links")
    op.drop_index(op.f("ix_approval_posting_links_ticket_id"), table_name="approval_posting_links")
    op.drop_index(op.f("ix_approval_posting_links_company_id"), table_name="approval_posting_links")
    op.drop_table("approval_posting_links")
