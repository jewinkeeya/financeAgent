from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_CONFIG_PATH = REPO_ROOT / "alembic.ini"
DATABASE_COMPATIBILITY_REVISION = "20260430_0039"
EXPECTED_PARENT_REVISION = "20260429_0038"


def test_runtime_database_stamp_is_registered_in_local_revision_graph() -> None:
    """
    测试说明：
    测试场景标识：
    test_runtime_database_stamp_is_registered_in_local_revision_graph
    确认当前开发数据库已记录的 Alembic revision 在本地代码 revision graph 中可解析。
    若失败，`make dev-api` 会在启动前迁移阶段报 Can't locate revision。
    """

    config = Config(str(ALEMBIC_CONFIG_PATH))
    script = ScriptDirectory.from_config(config)

    # AI 编辑注释：这个 revision 来自当前共享开发库的 `alembic_version`。
    # 启动脚本会先执行 `alembic upgrade heads`，若本地缺少这个 revision，
    # `make dev-api` 会在 API 进程启动前失败，因此这里固定守住共享库 stamp。
    # 测试只校验 revision graph，不连接外部数据库，避免在 CI 或本地测试里产生迁移副作用。
    revision = script.get_revision(DATABASE_COMPATIBILITY_REVISION)

    assert revision.revision == DATABASE_COMPATIBILITY_REVISION
    assert revision.down_revision == EXPECTED_PARENT_REVISION
    assert script.get_current_head() == DATABASE_COMPATIBILITY_REVISION
