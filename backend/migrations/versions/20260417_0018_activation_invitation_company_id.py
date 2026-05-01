"""Persist activated company linkage on kept invitation history rows.

迁移目标：
1. 为 ``company_activation_invitations`` 增加可空 ``company_id``；
2. 激活成功后 invitation 行不再删除，而是保留历史并回填正式 company；
3. 通过外键保证已激活 invitation 与正式 company 的引用一致性。

兼容性说明：
- ``company_id`` 对历史未激活 invitation 保持可空，不影响既有 pending / expired 行；
- 外键采用 ``ON DELETE SET NULL``，避免极端清库场景把历史 invitation 统计一并级联删除；
- downgrade 仅移除新增列与外键，不回滚“保留 invitation 历史”的业务语义。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260417_0018"
down_revision = "20260416_0017"
branch_labels = None
depends_on = None

INVITATION_TABLE = "company_activation_invitations"
INVITATION_COMPANY_FK = "fk_company_activation_invitations_company_id_companies"
INVITATION_STATUS_CK = "ck_company_activation_invitations_status"
INVITATION_DELIVERY_MODE_CK = "ck_company_activation_invitations_delivery_mode"
INVITATION_STATUS_RULE = "status IN ('pending', 'expired', 'activated')"
INVITATION_DELIVERY_MODE_RULE = "delivery_mode IN ('magic_link', 'manual_code')"


def upgrade() -> None:
    """Add nullable company linkage to kept activation invitation rows."""

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    invitation_columns = {
        column["name"] for column in inspector.get_columns(INVITATION_TABLE)
    }
    invitation_foreign_keys = {
        foreign_key["name"] for foreign_key in inspector.get_foreign_keys(INVITATION_TABLE)
    }
    invitation_checks = {
        check["name"]: (check.get("sqltext") or "")
        for check in inspector.get_check_constraints(INVITATION_TABLE)
    }

    needs_company_id = "company_id" not in invitation_columns
    needs_company_fk = INVITATION_COMPANY_FK not in invitation_foreign_keys
    existing_status_check = invitation_checks.get(INVITATION_STATUS_CK, "")
    existing_delivery_mode_check = invitation_checks.get(INVITATION_DELIVERY_MODE_CK, "")
    needs_status_check = "activated" not in existing_status_check
    needs_delivery_mode_check = not existing_delivery_mode_check

    if (
        needs_company_id
        or needs_company_fk
        or needs_status_check
        or needs_delivery_mode_check
    ):
        # 这里统一走一次 batch recreate，把“补 company_id 外键”和
        # “修正 status check 允许 activated”收在同一轮表重建里，避免某些环境
        # 只补了列却保留旧约束，继续在 activation complete 时因 check 失败而 500。
        with op.batch_alter_table(INVITATION_TABLE, recreate="always") as batch_op:
            if INVITATION_STATUS_CK in invitation_checks:
                batch_op.drop_constraint(INVITATION_STATUS_CK, type_="check")
            if INVITATION_DELIVERY_MODE_CK in invitation_checks:
                batch_op.drop_constraint(INVITATION_DELIVERY_MODE_CK, type_="check")
            batch_op.create_check_constraint(
                INVITATION_STATUS_CK,
                INVITATION_STATUS_RULE,
            )
            batch_op.create_check_constraint(
                INVITATION_DELIVERY_MODE_CK,
                INVITATION_DELIVERY_MODE_RULE,
            )
            if needs_company_id:
                # 显式保持列可空，因为 pending 邀请在企业正式激活前
                # 还没有 company 真相源可回填。
                batch_op.add_column(sa.Column("company_id", sa.String(length=64), nullable=True))
            if needs_company_fk:
                # 激活成功后的 invitation 需要指向正式 company，但历史统计又不能
                # 因 company 被清理而整行消失，所以外键使用 ON DELETE SET NULL。
                batch_op.create_foreign_key(
                    INVITATION_COMPANY_FK,
                    "companies",
                    ["company_id"],
                    ["id"],
                    ondelete="SET NULL",
                )


def downgrade() -> None:
    """Drop the persisted company linkage column from invitation history."""

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    invitation_columns = {
        column["name"] for column in inspector.get_columns(INVITATION_TABLE)
    }
    invitation_foreign_keys = {
        foreign_key["name"] for foreign_key in inspector.get_foreign_keys(INVITATION_TABLE)
    }
    invitation_checks = {
        check["name"] for check in inspector.get_check_constraints(INVITATION_TABLE)
    }

    with op.batch_alter_table(INVITATION_TABLE, recreate="always") as batch_op:
        if INVITATION_COMPANY_FK in invitation_foreign_keys:
            batch_op.drop_constraint(INVITATION_COMPANY_FK, type_="foreignkey")
        if INVITATION_STATUS_CK in invitation_checks:
            batch_op.drop_constraint(INVITATION_STATUS_CK, type_="check")
        if INVITATION_DELIVERY_MODE_CK in invitation_checks:
            batch_op.drop_constraint(INVITATION_DELIVERY_MODE_CK, type_="check")
        batch_op.create_check_constraint(
            INVITATION_STATUS_CK,
            "status IN ('pending', 'expired')",
        )
        batch_op.create_check_constraint(
            INVITATION_DELIVERY_MODE_CK,
            INVITATION_DELIVERY_MODE_RULE,
        )
        if "company_id" in invitation_columns:
            batch_op.drop_column("company_id")
