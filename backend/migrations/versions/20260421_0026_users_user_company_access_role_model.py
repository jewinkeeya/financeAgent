"""Evolve users and memberships into PRD06 role-auth data model.

迁移目标：
1. 把 `users` 演进为 `password_hash / name / is_active / last_login_at` 模型；
2. 把 `memberships` 正式替换为 `user_company_access`；
3. 迁移期间保留现有成员资源主键 `id`，避免 settings/team 等入口失去稳定行标识，
   但运行时权限真相仍然以 `(company_id, user_id)` 复合键为准。
"""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa
from alembic import op

revision = "20260421_0026"
# 中文注释：`0026` 依赖 `0025b` 合流点，确保角色别名归一化与 chat session_ref 扩容
# 两个历史分支都已执行，避免线上环境因分支漂移出现 head 解析冲突。
down_revision = "20260421_0025b"
branch_labels = None
depends_on = None


def _table_names() -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return set(inspector.get_table_names())


def _column_names(table_name: str) -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in set(inspector.get_table_names()):
        return set()
    return {column["name"] for column in inspector.get_columns(table_name)}


def _index_names(table_name: str) -> set[str]:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in set(inspector.get_table_names()):
        return set()
    return {index["name"] for index in inspector.get_indexes(table_name)}


def _role_alias_to_canonical(raw_role: object) -> str | None:
    if raw_role is None:
        return None
    normalized = str(raw_role).strip()
    if normalized == "":
        return None
    return {
        "sme_owner": "owner",
        "sme_finance": "finance",
        "sme_employee": "employee",
    }.get(normalized, normalized)


def _ensure_users_columns() -> None:
    bind = op.get_bind()
    existing_columns = _column_names("users")

    if "display_name" in existing_columns and "name" not in existing_columns:
        # 中文注释：当前所有活跃运行时都已经切到 `users.name`。
        # 这里优先做原地 rename，避免同一张用户表短时间内同时暴露两套展示名列。
        op.alter_column("users", "display_name", new_column_name="name")
        existing_columns.remove("display_name")
        existing_columns.add("name")

    if "password_hash" not in existing_columns:
        op.add_column("users", sa.Column("password_hash", sa.String(length=255), nullable=True))
        existing_columns.add("password_hash")
    if "is_active" not in existing_columns:
        op.add_column(
            "users",
            sa.Column(
                "is_active",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("true"),
            ),
        )
        existing_columns.add("is_active")
    if "last_login_at" not in existing_columns:
        op.add_column(
            "users",
            sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        )
        existing_columns.add("last_login_at")
    if "name" not in existing_columns:
        op.add_column("users", sa.Column("name", sa.String(length=255), nullable=True))
        existing_columns.add("name")

    user_table = sa.table(
        "users",
        sa.column("id", sa.String(length=64)),
        sa.column("email", sa.String(length=320)),
        sa.column("name", sa.String(length=255)),
        sa.column("is_active", sa.Boolean()),
    )
    bind.execute(
        sa.update(user_table)
        .where(user_table.c.name.is_(None))
        .values(name=user_table.c.email)
    )
    bind.execute(
        sa.update(user_table)
        .where(user_table.c.is_active.is_(None))
        .values(is_active=True)
    )


def _create_user_company_access_table() -> None:
    op.create_table(
        "user_company_access",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("invited_by", sa.String(length=64), nullable=True),
        sa.Column(
            "granted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_user_company_access_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_company_access_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_company_access")),
        sa.UniqueConstraint(
            "company_id",
            "user_id",
            name="uq_user_company_access_company_user",
        ),
    )


def _copy_memberships_into_user_company_access() -> None:
    bind = op.get_bind()
    memberships_columns = _column_names("memberships")
    membership_table = sa.table(
        "memberships",
        sa.column("id", sa.String(length=64)),
        sa.column("company_id", sa.String(length=64)),
        sa.column("user_id", sa.String(length=64)),
        sa.column("role", sa.String(length=64)),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    rows = bind.execute(
        sa.select(
            membership_table.c.id,
            membership_table.c.company_id,
            membership_table.c.user_id,
            membership_table.c.role,
            membership_table.c.created_at,
        )
    ).mappings()
    user_company_access_table = sa.table(
        "user_company_access",
        sa.column("id", sa.String(length=64)),
        sa.column("company_id", sa.String(length=64)),
        sa.column("user_id", sa.String(length=64)),
        sa.column("role", sa.String(length=64)),
        sa.column("invited_by", sa.String(length=64)),
        sa.column("granted_at", sa.DateTime(timezone=True)),
    )
    payloads: list[dict[str, object]] = []
    for row in rows:
        payloads.append(
            {
                "id": str(row["id"]),
                "company_id": str(row["company_id"]),
                "user_id": str(row["user_id"]),
                "role": _role_alias_to_canonical(row["role"]) or "employee",
                "invited_by": None,
                "granted_at": (
                    row["created_at"]
                    if "created_at" in memberships_columns and row["created_at"] is not None
                    else None
                ),
            }
        )
    if payloads:
        bind.execute(user_company_access_table.insert(), payloads)


def _ensure_user_company_access_table() -> None:
    tables = _table_names()
    if "user_company_access" not in tables:
        _create_user_company_access_table()
        if "memberships" in tables:
            _copy_memberships_into_user_company_access()
            op.drop_table("memberships")
        return

    existing_columns = _column_names("user_company_access")
    if "invited_by" not in existing_columns:
        op.add_column(
            "user_company_access",
            sa.Column("invited_by", sa.String(length=64), nullable=True),
        )
    if "granted_at" not in existing_columns:
        op.add_column(
            "user_company_access",
            sa.Column(
                "granted_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
        )
    if "created_at" in existing_columns and "granted_at" in _column_names("user_company_access"):
        access_table = sa.table(
            "user_company_access",
            sa.column("id", sa.String(length=64)),
            sa.column("created_at", sa.DateTime(timezone=True)),
            sa.column("granted_at", sa.DateTime(timezone=True)),
        )
        bind = op.get_bind()
        bind.execute(
            sa.update(access_table)
            .where(access_table.c.granted_at.is_(None))
            .values(granted_at=access_table.c.created_at)
        )
        op.drop_column("user_company_access", "created_at")

    if "uq_user_company_access_company_user" not in _index_names("user_company_access"):
        # 中文注释：SQLite 对 unique constraint 的 inspector 会以 index 形式返回。
        # 这里仅保留显式分支，提醒维护者当前 revision 预期已经具备复合唯一约束，
        # 避免误以为还需要在这个迁移里重复追加 constraint。
        pass


def upgrade() -> None:
    """Apply the PRD06 users + user_company_access model."""

    _ensure_users_columns()
    _ensure_user_company_access_table()


def _iter_user_company_access_rows() -> Iterable[dict[str, object]]:
    bind = op.get_bind()
    access_table = sa.table(
        "user_company_access",
        sa.column("id", sa.String(length=64)),
        sa.column("company_id", sa.String(length=64)),
        sa.column("user_id", sa.String(length=64)),
        sa.column("role", sa.String(length=64)),
        sa.column("granted_at", sa.DateTime(timezone=True)),
    )
    rows = bind.execute(
        sa.select(
            access_table.c.id,
            access_table.c.company_id,
            access_table.c.user_id,
            access_table.c.role,
            access_table.c.granted_at,
        )
    ).mappings()
    for row in rows:
        yield {
            "id": str(row["id"]),
            "company_id": str(row["company_id"]),
            "user_id": str(row["user_id"]),
            "role": str(row["role"]),
            "created_at": row["granted_at"],
        }


def downgrade() -> None:
    """Restore the pre-PRD06 users + memberships structure."""

    tables = _table_names()
    if "memberships" not in tables:
        op.create_table(
            "memberships",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("company_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("role", sa.String(length=64), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.ForeignKeyConstraint(
                ["company_id"],
                ["companies.id"],
                name=op.f("fk_memberships_company_id_companies"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["users.id"],
                name=op.f("fk_memberships_user_id_users"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_memberships")),
            sa.UniqueConstraint("company_id", "user_id", name="uq_memberships_company_user"),
        )
        membership_table = sa.table(
            "memberships",
            sa.column("id", sa.String(length=64)),
            sa.column("company_id", sa.String(length=64)),
            sa.column("user_id", sa.String(length=64)),
            sa.column("role", sa.String(length=64)),
            sa.column("created_at", sa.DateTime(timezone=True)),
        )
        payloads = list(_iter_user_company_access_rows())
        if payloads:
            op.get_bind().execute(membership_table.insert(), payloads)

    if "user_company_access" in tables:
        op.drop_table("user_company_access")

    existing_columns = _column_names("users")
    if "name" in existing_columns and "display_name" not in existing_columns:
        op.alter_column("users", "name", new_column_name="display_name")
        existing_columns.remove("name")
        existing_columns.add("display_name")
    elif "name" in existing_columns and "display_name" in existing_columns:
        user_table = sa.table(
            "users",
            sa.column("display_name", sa.String(length=255)),
            sa.column("name", sa.String(length=255)),
        )
        bind = op.get_bind()
        bind.execute(
            sa.update(user_table)
            .where(user_table.c.display_name.is_(None))
            .values(display_name=user_table.c.name)
        )
        op.drop_column("users", "name")

    for column_name in ("password_hash", "role", "is_active", "last_login_at"):
        if column_name in _column_names("users"):
            op.drop_column("users", column_name)
