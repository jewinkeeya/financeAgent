"""create approval foundation"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20260411_0004"
down_revision = "20260411_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "approval_tickets",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("ticket_type", sa.String(length=64), nullable=False),
        sa.Column("source_doc_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("current_node", sa.String(length=64), nullable=True),
        sa.Column("applicant_id", sa.String(length=64), nullable=True),
        sa.Column("amount_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default=sa.text("'EUR'")),
        sa.Column("source_channel", sa.String(length=32), nullable=False),
        sa.Column("evidence_source_file_ids", sa.JSON(), nullable=True),
        sa.Column("matched_transaction_id", sa.String(length=64), nullable=True),
        sa.Column("reconciliation_status", sa.String(length=32), nullable=True),
        sa.Column("match_score", sa.Integer(), nullable=True),
        sa.Column("match_source", sa.String(length=64), nullable=True),
        sa.Column("manual_payment_ref", sa.Text(), nullable=True),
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
            ["applicant_id"],
            ["users.id"],
            name=op.f("fk_approval_tickets_applicant_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_approval_tickets_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["matched_transaction_id"],
            ["transactions.id"],
            name=op.f("fk_approval_tickets_matched_transaction_id_transactions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_tickets")),
    )
    op.create_index(op.f("ix_approval_tickets_company_id"), "approval_tickets", ["company_id"], unique=False)
    op.create_index(op.f("ix_approval_tickets_ticket_type"), "approval_tickets", ["ticket_type"], unique=False)
    op.create_index(op.f("ix_approval_tickets_status"), "approval_tickets", ["status"], unique=False)
    op.create_index(
        op.f("ix_approval_tickets_matched_transaction_id"),
        "approval_tickets",
        ["matched_transaction_id"],
        unique=False,
    )

    op.create_table(
        "approval_action_logs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("ticket_id", sa.String(length=64), nullable=False),
        sa.Column("node_code", sa.String(length=64), nullable=False),
        sa.Column("approver_id", sa.String(length=64), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "acted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["approver_id"],
            ["users.id"],
            name=op.f("fk_approval_action_logs_approver_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_approval_action_logs_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["approval_tickets.id"],
            name=op.f("fk_approval_action_logs_ticket_id_approval_tickets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_action_logs")),
    )
    op.create_index(
        op.f("ix_approval_action_logs_company_id"),
        "approval_action_logs",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_approval_action_logs_ticket_id"),
        "approval_action_logs",
        ["ticket_id"],
        unique=False,
    )

    op.create_table(
        "approval_rule_hits",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("ticket_id", sa.String(length=64), nullable=False),
        sa.Column("rule_code", sa.String(length=64), nullable=False),
        sa.Column("hit_result", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_approval_rule_hits_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id"],
            ["approval_tickets.id"],
            name=op.f("fk_approval_rule_hits_ticket_id_approval_tickets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approval_rule_hits")),
    )
    op.create_index(op.f("ix_approval_rule_hits_company_id"), "approval_rule_hits", ["company_id"], unique=False)
    op.create_index(op.f("ix_approval_rule_hits_ticket_id"), "approval_rule_hits", ["ticket_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_approval_rule_hits_ticket_id"), table_name="approval_rule_hits")
    op.drop_index(op.f("ix_approval_rule_hits_company_id"), table_name="approval_rule_hits")
    op.drop_table("approval_rule_hits")

    op.drop_index(op.f("ix_approval_action_logs_ticket_id"), table_name="approval_action_logs")
    op.drop_index(op.f("ix_approval_action_logs_company_id"), table_name="approval_action_logs")
    op.drop_table("approval_action_logs")

    op.drop_index(op.f("ix_approval_tickets_matched_transaction_id"), table_name="approval_tickets")
    op.drop_index(op.f("ix_approval_tickets_status"), table_name="approval_tickets")
    op.drop_index(op.f("ix_approval_tickets_ticket_type"), table_name="approval_tickets")
    op.drop_index(op.f("ix_approval_tickets_company_id"), table_name="approval_tickets")
    op.drop_table("approval_tickets")
