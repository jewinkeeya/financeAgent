"""Add collection_revenue_links bridge table.

迁移边界：
1. 本 revision 只补 `collection_revenue_links` 这张 ticket-pair bridge 表；
2. 它只表达 `customer_collection` 审批单到 `revenue` 审批单的归属桥接，
   不承载金额分摊、allocation group，也不承载 posting refs；
3. 该表是 additive-only 扩展，不回写既有 `approval_posting_links` /
   `reconciliation_allocations` 语义。

回滚说明：
- downgrade 仅删除本 revision 新增的桥接表与索引；
- 若上层代码已经开始读取 bridge traceability，请先回滚应用代码，再执行 downgrade，
  避免旧代码继续访问已删除表。
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "20260415_0012"
down_revision = "20260415_0011"
branch_labels = None
depends_on = None

COLLECTION_REVENUE_LINK_TABLE = "collection_revenue_links"
COLLECTION_REVENUE_COLLECTION_INDEX = (
    "ix_collection_revenue_links_company_collection_linked_at"
)
COLLECTION_REVENUE_REVENUE_INDEX = "ix_collection_revenue_links_company_revenue_linked_at"
COLLECTION_REVENUE_UNIQUE = "uq_collection_revenue_links_company_collection_revenue"


def _repair_legacy_collection_revenue_link_id_column() -> None:
    """把历史库 `link_id` 主键列修正为运行时使用的 `id`。

    部分历史 PostgreSQL 开发库在该表上使用 `link_id` 作为主键列名，
    但当前 ORM/runtime 与迁移都以 `id` 为真相字段。若不在迁移里做兼容修正，
    启动后查询 `collection_revenue_links.c.id` 会直接失败。
    """

    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns(COLLECTION_REVENUE_LINK_TABLE)}
    if "link_id" in columns and "id" not in columns:
        op.alter_column(
            COLLECTION_REVENUE_LINK_TABLE,
            "link_id",
            new_column_name="id",
        )


def _create_collection_revenue_links_table() -> None:
    """创建 bridge 表。"""

    op.create_table(
        COLLECTION_REVENUE_LINK_TABLE,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("collection_ticket_id", sa.String(length=64), nullable=False),
        sa.Column("revenue_ticket_id", sa.String(length=64), nullable=False),
        sa.Column("link_type", sa.String(length=32), nullable=False),
        sa.Column("linked_by", sa.String(length=64), nullable=True),
        sa.Column(
            "linked_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_collection_revenue_links_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["collection_ticket_id"],
            ["approval_tickets.id"],
            name=op.f(
                "fk_collection_revenue_links_collection_ticket_id_approval_tickets"
            ),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["revenue_ticket_id"],
            ["approval_tickets.id"],
            name=op.f("fk_collection_revenue_links_revenue_ticket_id_approval_tickets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["linked_by"],
            ["users.id"],
            name=op.f("fk_collection_revenue_links_linked_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_collection_revenue_links")),
        sa.UniqueConstraint(
            "company_id",
            "collection_ticket_id",
            "revenue_ticket_id",
            name=COLLECTION_REVENUE_UNIQUE,
        ),
    )


def _has_unique_combo(
    unique_constraints: list[dict[str, Any]],
    indexes: list[dict[str, Any]],
    columns: list[str],
) -> bool:
    """判断目标列组合是否已有唯一约束或唯一索引（不关心名称）。"""

    expected = tuple(columns)
    for unique_constraint in unique_constraints:
        current_columns = tuple(unique_constraint.get("column_names", []) or [])
        if current_columns == expected:
            return True
    for index in indexes:
        current_columns = tuple(index.get("column_names", []) or [])
        is_unique = bool(index.get("unique", False))
        if is_unique and current_columns == expected:
            return True
    return False


def _has_index_combo(indexes: list[dict[str, Any]], columns: list[str]) -> bool:
    """判断目标列组合是否已有索引（不关心索引名）。"""

    expected = tuple(columns)
    for index in indexes:
        current_columns = tuple(index.get("column_names", []) or [])
        if current_columns == expected:
            return True
    return False


def _ensure_collection_revenue_links_schema() -> None:
    """确保 bridge 表在历史脏库和 fresh 库都可升级到可用形态。"""

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(COLLECTION_REVENUE_LINK_TABLE):
        _create_collection_revenue_links_table()
    else:
        _repair_legacy_collection_revenue_link_id_column()

    # 上面可能刚创建/重命名过表结构，这里重新拿 inspector，
    # 避免读到旧缓存导致误判索引/约束状态。
    inspector = sa.inspect(op.get_bind())

    # 按列组合判断索引/唯一约束是否存在，兼容历史命名差异（idx_/uq_）。
    current_indexes: list[dict[str, Any]] = [
        dict(index) for index in inspector.get_indexes(COLLECTION_REVENUE_LINK_TABLE)
    ]
    current_uniques: list[dict[str, Any]] = [
        dict(unique_constraint)
        for unique_constraint in inspector.get_unique_constraints(COLLECTION_REVENUE_LINK_TABLE)
    ]
    if not _has_unique_combo(
        current_uniques,
        current_indexes,
        ["company_id", "collection_ticket_id", "revenue_ticket_id"],
    ):
        if op.get_bind().dialect.name == "sqlite":
            # SQLite 不支持直接 ALTER TABLE ADD CONSTRAINT；
            # 这里退化为唯一索引，维持同等唯一性约束。
            op.create_index(
                COLLECTION_REVENUE_UNIQUE,
                COLLECTION_REVENUE_LINK_TABLE,
                ["company_id", "collection_ticket_id", "revenue_ticket_id"],
                unique=True,
            )
        else:
            op.create_unique_constraint(
                COLLECTION_REVENUE_UNIQUE,
                COLLECTION_REVENUE_LINK_TABLE,
                ["company_id", "collection_ticket_id", "revenue_ticket_id"],
            )
    if not _has_index_combo(
        current_indexes,
        ["company_id", "collection_ticket_id", "linked_at"],
    ):
        op.create_index(
            COLLECTION_REVENUE_COLLECTION_INDEX,
            COLLECTION_REVENUE_LINK_TABLE,
            ["company_id", "collection_ticket_id", "linked_at"],
            unique=False,
        )
    if not _has_index_combo(
        current_indexes,
        ["company_id", "revenue_ticket_id", "linked_at"],
    ):
        op.create_index(
            COLLECTION_REVENUE_REVENUE_INDEX,
            COLLECTION_REVENUE_LINK_TABLE,
            ["company_id", "revenue_ticket_id", "linked_at"],
            unique=False,
        )


def upgrade() -> None:
    """Create the minimal ticket-pair bridge for collection to revenue traceability."""

    _ensure_collection_revenue_links_schema()


def downgrade() -> None:
    """Drop the minimal collection to revenue bridge table."""

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(COLLECTION_REVENUE_LINK_TABLE):
        return

    current_indexes = {
        index["name"]
        for index in inspector.get_indexes(COLLECTION_REVENUE_LINK_TABLE)
    }
    if COLLECTION_REVENUE_REVENUE_INDEX in current_indexes:
        op.drop_index(
            COLLECTION_REVENUE_REVENUE_INDEX,
            table_name=COLLECTION_REVENUE_LINK_TABLE,
        )
    if COLLECTION_REVENUE_COLLECTION_INDEX in current_indexes:
        op.drop_index(
            COLLECTION_REVENUE_COLLECTION_INDEX,
            table_name=COLLECTION_REVENUE_LINK_TABLE,
        )
    op.drop_table(COLLECTION_REVENUE_LINK_TABLE)
