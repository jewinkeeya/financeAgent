"""本地应用配置路径解析测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from keeya_api.infra.local_config import (
    APPLICATION_LOCAL_CONFIG_FILE_ENV,
    load_application_local_config,
    parse_simple_yaml_mapping,
    read_string_from_config,
)


def test_load_application_local_config_reads_backend_config_when_running_from_repo_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """仓库根目录启动时，也应能读取 `backend/config/application-local.yml`。"""

    # 中文注释：本地开发常见启动方式是站在仓库根目录执行
    # `uv --project backend run uvicorn ...`。此时当前工作目录是 repo root，
    # 但真实配置文件落在 `backend/config/application-local.yml`。
    # 这个测试守住“默认查找逻辑必须兼容 repo root 启动”的运行时不变量。
    config_file = tmp_path / "backend" / "config" / "application-local.yml"
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(
        'security:\n  secret-encryption-key: "repo-root-local-secret"\n',
        encoding="utf-8",
    )
    monkeypatch.delenv(APPLICATION_LOCAL_CONFIG_FILE_ENV, raising=False)
    monkeypatch.chdir(tmp_path)

    config = load_application_local_config()

    assert read_string_from_config(
        config,
        paths=(("security", "secret-encryption-key"),),
    ) == "repo-root-local-secret"


def test_parse_simple_yaml_mapping_resolves_env_placeholder_scalar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`${ENV:default}` 标量应按环境变量优先、默认值兜底解析。"""

    # 中文注释：本地 `application-local.yml` 允许写 Spring Boot 风格占位符，
    # 但 Python 轻量解析器不会自动获得框架能力。这个测试守住密钥字段的关键语义：
    # 环境变量已配置时读取环境变量，环境变量不存在时读取冒号后的默认值。
    monkeypatch.setenv("KEEYA_DEMO_SECRET", "env-secret")
    config = parse_simple_yaml_mapping(
        "\n".join(
            [
                "aliyun:",
                "  mail:",
                "    access-key-secret: ${KEEYA_DEMO_SECRET:local-secret}",
            ]
        )
    )

    assert read_string_from_config(
        config,
        paths=(("aliyun", "mail", "access-key-secret"),),
    ) == "env-secret"


def test_parse_simple_yaml_mapping_uses_placeholder_default_when_env_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """环境变量缺失时，应使用 `${ENV:default}` 中的默认值。"""

    # 中文注释：空默认值用于把真实密钥迁移到 `backend/.env` 后的配置文件占位。
    # 如果这里仍返回 `${...}` 字面量，邮件配置会误判为已配置并尝试真实发信。
    monkeypatch.delenv("KEEYA_MISSING_SECRET", raising=False)
    config = parse_simple_yaml_mapping(
        "\n".join(
            [
                "aliyun:",
                "  mail:",
                "    access-key-id: ${KEEYA_MISSING_SECRET:}",
            ]
        )
    )

    assert read_string_from_config(
        config,
        paths=(("aliyun", "mail", "access-key-id"),),
    ) is None
