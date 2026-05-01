"""sync schema: approval_notify_log table and related schema changes

该迁移对应的 DDL 已直接应用于生产数据库，文件作为迁移链补钉回填。
schema.py 已包含 approval_notify_log 表定义及所有栈上变更。

Revision ID: 20260430_0039
Revises: 20260429_0038
Create Date: 2026-04-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '20260430_0039'
down_revision: Union[str, None] = '20260429_0038'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 迁移内容已由 schema.py 覆盖并直接应用于数据库；
    # 此处仅维护迁移链完整性，不执行实际 DDL。
    pass


def downgrade() -> None:
    # 回退不做级联删除，由运维人工确认数据安全后再操作。
    pass
