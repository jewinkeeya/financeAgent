"""Add classifications.pcg_name_zh for persisted Chinese display names.

中文说明：
1. `classifications` 现有真相行只保留 `pcg_code / pcg_name_fr / pcg_name_en`；
2. 为了让中文界面、导出和调试查询直接消费正式分类真相，本次新增 `pcg_name_zh`；
3. 历史已有分类结果按 `pcg_code -> pcg_categories.display_name_zh` 一次性回填，
   后续所有新写入都由应用层统一维护，不依赖人工补数。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260427_0037"
down_revision = "20260425_0036"
branch_labels = None
depends_on = None


def _has_column(table_name: str, column_name: str) -> bool:
    """检查目标字段是否已存在，避免升级链路重复加列。"""

    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return False
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def upgrade() -> None:
    """新增中文科目展示名字段并回填既有数据。"""

    if not _has_column("classifications", "pcg_name_zh"):
        with op.batch_alter_table("classifications", schema=None) as batch_op:
            batch_op.add_column(sa.Column("pcg_name_zh", sa.Text(), nullable=True))
    # 共享开发库可能已由其他初始化路径先建出该列，但 Alembic revision 仍停在 0036。
    # 这里必须继续执行回填和注释，确保库结构与字段语义都收敛到同一正式状态。

    op.execute(
        """
        UPDATE classifications AS c
        SET pcg_name_zh = p.display_name_zh
        FROM pcg_categories AS p
        WHERE c.pcg_code = p.pcg_code
          AND c.pcg_code IS NOT NULL
          AND c.pcg_name_zh IS NULL
        """
    )
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            "COMMENT ON COLUMN classifications.pcg_name_zh IS '最终分类到的中文界面展示名称，对应 pcg_categories.display_name_zh。'"
        )


def downgrade() -> None:
    """回滚中文科目展示名字段。"""

    if not _has_column("classifications", "pcg_name_zh"):
        return
    with op.batch_alter_table("classifications", schema=None) as batch_op:
        batch_op.drop_column("pcg_name_zh")
