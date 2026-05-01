from __future__ import annotations

import importlib
import logging
import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping
from importlib import import_module
from pathlib import Path
from typing import cast

import pytest
import uvicorn

import keeya_api.main as api_main
from keeya_api.application.verifier.config import load_verifier_provider_config
from keeya_api.auth.config import get_teams_tab_sso_audiences
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext
from keeya_skills.ingestion.ocr_provider import resolve_ocr_provider_config

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = REPO_ROOT / "backend"
BACKEND_ENV_FILE = BACKEND_ROOT / ".env.example"
WITH_ENV_SCRIPT = BACKEND_ROOT / "scripts" / "with_env.sh"
AUTO_MIGRATE_SCRIPT = BACKEND_ROOT / "scripts" / "auto_migrate_on_startup.sh"


def _parse_backend_env_file() -> dict[str, str]:
    # 中文注释：公开仓库只提交 backend/.env.example。本 helper 只解析示例配置
    # 的 key/value；真实 backend/.env 必须留在本机，不能成为测试真相源。
    values: dict[str, str] = {}
    for line in BACKEND_ENV_FILE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        tokens = shlex.split(stripped, comments=False, posix=True)
        if not tokens:
            continue
        assignment = tokens[1] if tokens[0] == "export" and len(tokens) > 1 else tokens[0]
        key, separator, value = assignment.partition("=")
        if separator:
            values[key] = value
    return values


def _assert_non_blank_secret(env_values: Mapping[str, str], key: str) -> None:
    # 中文注释：密钥类变量只验证“存在且非空”，不比较、不打印实际值；这样既守住
    # 运行时配置完整性，也不会在本地或 CI 日志中暴露真实 secret。
    assert key in env_values, f"{key} must be present"
    assert env_values[key].strip(), f"{key} must be non-blank"


def _assert_non_placeholder_runtime_value(env_values: Mapping[str, str], key: str) -> None:
    # 中文注释：backend/.env 是本地开发运行配置，模型名需要允许开发者按成本、
    # 速度或调试需求动态切换；测试只守住“存在、非空、不是占位文本”的配置质量，
    # 不把某个具体模型版本写成仓库级真相。
    placeholder_markers = (
        "真实",
        "替换",
        "placeholder",
        "change-me",
        "changeme",
        "your-",
    )
    assert key in env_values, f"{key} must be present"
    value = env_values[key].strip()
    assert value, f"{key} must be non-blank"
    folded = value.casefold()
    assert not any(marker in folded for marker in placeholder_markers), (
        f"{key} must not be a placeholder value"
    )


def _ocr_skill_context() -> SkillContext:
    return SkillContext(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def _resolve_database_url(env: Mapping[str, str], fallback_url: str | None) -> str:
    # 中文注释：migrations 包当前没有 py.typed，单文件 mypy 会把直接导入视为
    # 第三方 untyped import。测试仍通过动态导入调用真实 resolver，避免为了测试
    # 修改 migrations 包标记或复制数据库 URL 拼接逻辑。
    module = import_module("migrations.db_config")
    resolver = cast(
        Callable[[Mapping[str, str], str | None], str],
        vars(module)["resolve_database_url"],
    )
    return resolver(env, fallback_url)


def test_database_url_env_prefers_explicit_url() -> None:
    env = {
        "KEEYA_DATABASE_URL": "postgresql+psycopg://explicit:example-pass@pg.example.invalid:5432/keeya",
        "KEEYA_DB_HOST": "ignored.example.invalid",
        "KEEYA_DB_NAME": "ignored",
        "KEEYA_DB_USER": "ignored",
        "KEEYA_DB_PASSWORD": "ignored",
    }

    assert _resolve_database_url(env, "sqlite:///:memory:") == env["KEEYA_DATABASE_URL"]


def test_database_split_env_builds_postgres_url() -> None:
    env = {
        "KEEYA_DB_HOST": "pg.example.invalid",
        "KEEYA_DB_PORT": "5432",
        "KEEYA_DB_NAME": "keeya",
        "KEEYA_DB_USER": "keeya_app",
        "KEEYA_DB_PASSWORD": "example-pass!",
    }

    assert (
        _resolve_database_url(env, "sqlite:///:memory:")
        == "postgresql+psycopg://keeya_app:example-pass%21@pg.example.invalid:5432/keeya"
    )


def test_verifier_env_config_reads_existing_variable_names() -> None:
    config = load_verifier_provider_config(
        {
            "VERIFIER_PROVIDER_MODE": "live",
            "KEEYA_VERIFIER_ENABLED": "true",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
            "KEEYA_VERIFIER_MODEL": "claude-sonnet-4-5",
            "KEEYA_VERIFIER_MODEL_FAMILY": "claude",
            "KEEYA_VERIFIER_PROMPT_ID": "verification.ocr_high_risk",
            "KEEYA_VERIFIER_PROMPT_VERSION": "2026-04-17.v1",
            "KEEYA_VERIFIER_SCHEMA_VERSION": "verifier_agent_result.v1",
            "KEEYA_VERIFIER_TIMEOUT_SECONDS": "15",
            "KEEYA_VERIFIER_MAX_TOKENS": "1200",
            "KEEYA_VERIFIER_API_KEY": "anthropic-test-token",
            "KEEYA_VERIFIER_BASE_URL": "https://api.anthropic.com",
        }
    )

    assert config.enabled is True
    assert config.provider_name == "anthropic_messages"
    assert config.model == "claude-sonnet-4-5"
    assert config.model_family == "claude"
    assert config.prompt_version == "2026-04-17.v1"
    assert config.timeout_seconds == 15.0
    assert config.max_tokens == 1200
    assert config.api_key == "anthropic-test-token"
    assert config.base_url == "https://api.anthropic.com"


def test_gemini_ocr_env_config_reads_existing_variable_names() -> None:
    config = resolve_ocr_provider_config(
        {
            "OCR_PROVIDER": "gemini",
            "GEMINI_API_KEY": "gemini-test-token",
            "OCR_GEMINI_MODEL": "gemini-3-flash-preview",
        }
    )

    assert config is not None
    assert config.provider == "gemini"
    assert config.api_key == "gemini-test-token"
    assert config.model == "gemini-3-flash-preview"


def test_gemini_ocr_env_config_isolated_from_agent_and_verifier_groups() -> None:
    # 中文注释：OCR Gemini 配置组只接受 OCR_PROVIDER/GEMINI_API_KEY/OCR_GEMINI_MODEL。
    # Main Agent 与 Verifier 也可能使用 Anthropic Messages，但它们的 key/model/base_url
    # 不能污染 Gemini OCR provider，否则发票 OCR 会误打 Anthropic 或错误模型。
    config = resolve_ocr_provider_config(
        {
            "KEEYA_AGENT_PROVIDER": "anthropic_messages",
            "KEEYA_AGENT_MODEL": "claude-main-agent",
            "KEEYA_AGENT_API_KEY": "main-agent-key",
            "KEEYA_AGENT_BASE_URL": "https://api.main-agent.test",
            "KEEYA_VERIFIER_ENABLED": "true",
            "KEEYA_VERIFIER_PROVIDER": "anthropic_messages",
            "KEEYA_VERIFIER_MODEL": "claude-verifier",
            "KEEYA_VERIFIER_API_KEY": "verifier-key",
            "KEEYA_VERIFIER_BASE_URL": "https://api.verifier.test",
            "OCR_PROVIDER": "gemini",
            "GEMINI_API_KEY": "gemini-ocr-key",
            "OCR_GEMINI_MODEL": "gemini-ocr-model",
        }
    )

    assert config is not None
    assert config.provider == "gemini"
    assert config.api_key == "gemini-ocr-key"
    assert config.model == "gemini-ocr-model"


def test_parse_invoice_document_records_actual_gemini_invalid_json_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """在允许测试文件内覆盖 Gemini provider 已调用但返回非法 JSON 的失败证据。"""

    source_path = tmp_path / "invoice.jpg"
    source_path.write_bytes(b"image")
    captured: dict[str, object] = {}
    original_import_module = importlib.import_module

    class FakeGeminiFiles:
        def upload(self, *, file: str) -> dict[str, str]:
            captured["uploaded_file"] = file
            return {"uploaded_file": file}

    class FakeGeminiModels:
        def generate_content(
            self,
            *,
            model: str,
            contents: object,
            config: object,
        ) -> object:
            captured["model"] = model
            captured["contents"] = contents
            captured["config"] = config
            return type("FakeGeminiResponse", (), {"text": "{not-json"})()

    class FakeGeminiClient:
        def __init__(self, *, api_key: str, http_options: object) -> None:
            captured["api_key"] = api_key
            captured["http_options"] = http_options
            self.files = FakeGeminiFiles()
            self.models = FakeGeminiModels()

    def fake_import_module(module_name: str) -> object:
        if module_name == "google.genai":
            return type("FakeGenaiModule", (), {"Client": FakeGeminiClient})
        if module_name == "google.genai.types":
            return type(
                "FakeGenaiTypesModule",
                (),
                {"GenerateContentConfig": lambda **kwargs: dict(kwargs)},
            )
        return original_import_module(module_name)

    monkeypatch.delenv("KEEYA_INVOICE_OCR_PROVIDER", raising=False)
    monkeypatch.delenv("KEEYA_INVOICE_OCR_GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("KEEYA_AGENT_API_KEY", "main-agent-key")
    monkeypatch.setenv("KEEYA_VERIFIER_API_KEY", "verifier-key")
    monkeypatch.setenv("OCR_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-ocr-key")
    monkeypatch.setenv("OCR_GEMINI_MODEL", "gemini-ocr-model")
    monkeypatch.setattr(importlib, "import_module", fake_import_module)

    result = dispatch_tool_call(
        "parse_invoice_document",
        _ocr_skill_context(),
        {
            "source_file_id": "file-gemini-invalid-json",
            "preprocessed_file_path": str(source_path),
        },
    )

    payload = result.payload
    provider_trace = payload["ocr_provider_trace"]
    checker = payload["checker"]
    assert isinstance(provider_trace, Mapping)
    assert isinstance(checker, Mapping)
    assert result.status == "ok"
    assert captured["api_key"] == "gemini-ocr-key"
    assert captured["model"] == "gemini-ocr-model"
    assert captured["uploaded_file"] == str(source_path)
    assert provider_trace["provider"] == "gemini"
    assert provider_trace["model"] == "gemini-ocr-model"
    assert provider_trace["attempted"] is True
    assert provider_trace["error_code"] == "provider_invalid_json"
    assert checker["verification_status"] == "FAIL"
    assert payload["confirmed_values"] == {}
    assert "main-agent-key" not in str(payload)
    assert "verifier-key" not in str(payload)


def test_backend_env_example_documents_required_runtime_keys() -> None:
    # 中文注释：公开仓库只能提交示例 env。测试守住示例文件包含运行所需 key，
    # 同时确保真实 backend/.env 不被纳入开源分支。
    assert BACKEND_ENV_FILE.exists()
    assert not (REPO_ROOT / ".env.example").exists()
    assert not (BACKEND_ROOT / ".env").exists()
    assert not (BACKEND_ROOT / ".env.local").exists()

    required_keys = (
        "KEEYA_DATABASE_URL",
        "KEEYA_DB_HOST",
        "KEEYA_DB_PORT",
        "KEEYA_DB_NAME",
        "KEEYA_DB_USER",
        "KEEYA_DB_PASSWORD",
        "KEEYA_AGENT_PROVIDER",
        "KEEYA_AGENT_MODEL",
        "KEEYA_AGENT_MODEL_FAMILY",
        "KEEYA_AGENT_API_KEY",
        "KEEYA_AGENT_BASE_URL",
        "VERIFIER_PROVIDER_MODE",
        "KEEYA_VERIFIER_PROVIDER",
        "KEEYA_VERIFIER_MODEL",
        "KEEYA_VERIFIER_MODEL_FAMILY",
        "KEEYA_VERIFIER_PROMPT_ID",
        "KEEYA_VERIFIER_PROMPT_VERSION",
        "KEEYA_VERIFIER_SCHEMA_VERSION",
        "KEEYA_VERIFIER_TIMEOUT_SECONDS",
        "KEEYA_VERIFIER_MAX_TOKENS",
        "KEEYA_VERIFIER_API_KEY",
        "KEEYA_VERIFIER_BASE_URL",
        "OCR_PROVIDER",
        "GEMINI_API_KEY",
        "OCR_GEMINI_MODEL",
        "KEEYA_BANK_STATEMENT_OCR_PROVIDER",
        "KEEYA_BANK_STATEMENT_OCR_GEMINI_MODEL",
    )
    forbidden_keys = (
        "ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY",
        "KEEYA_COPILOT_CHAT_MODEL",
        "KEEYA_COPILOT_CHAT_API_KEY",
        "KEEYA_VERIFIER_ENABLED",
        "KEEYA_INVOICE_OCR_PROVIDER",
        "KEEYA_INVOICE_OCR_GEMINI_MODEL",
    )

    env_values = _parse_backend_env_file()
    actual_keys = set(env_values)
    missing_keys = set(required_keys) - actual_keys
    forbidden_present = set(forbidden_keys) & actual_keys

    assert not missing_keys, f"backend/.env.example missing required keys: {sorted(missing_keys)}"
    assert not forbidden_present, (
        "backend/.env.example must not define legacy or alternate runtime env keys: "
        f"{sorted(forbidden_present)}"
    )


def test_backend_env_example_disables_external_providers_by_default() -> None:
    # 中文注释：开源示例配置必须默认不调用外部模型、OCR 或真实 verifier。
    # 使用者复制为 backend/.env 后再按自己的 provider 填真实值。
    env_values = _parse_backend_env_file()

    assert env_values.get("KEEYA_AGENT_PROVIDER") == "disabled"
    _assert_non_placeholder_runtime_value(env_values, "KEEYA_AGENT_MODEL")
    assert env_values.get("KEEYA_AGENT_MODEL_FAMILY") == "disabled"
    assert env_values.get("KEEYA_AGENT_BASE_URL") == ""
    assert env_values.get("KEEYA_AGENT_API_KEY") == ""

    assert env_values.get("VERIFIER_PROVIDER_MODE") == "fake"
    assert "KEEYA_TEAMS_SSO_RESOURCE" not in env_values
    assert "KEEYA_VERIFIER_ENABLED" not in env_values
    assert env_values.get("KEEYA_VERIFIER_PROVIDER") == "disabled"
    _assert_non_placeholder_runtime_value(env_values, "KEEYA_VERIFIER_MODEL")
    assert env_values.get("KEEYA_VERIFIER_MODEL_FAMILY") == "disabled"
    assert env_values.get("KEEYA_VERIFIER_BASE_URL") == ""
    assert env_values.get("KEEYA_VERIFIER_API_KEY") == ""

    assert env_values.get("OCR_PROVIDER") == "disabled"
    _assert_non_placeholder_runtime_value(env_values, "OCR_GEMINI_MODEL")
    assert env_values.get("GEMINI_API_KEY") == ""
    assert env_values.get("KEEYA_BANK_STATEMENT_OCR_PROVIDER") == "disabled"
    _assert_non_placeholder_runtime_value(env_values, "KEEYA_BANK_STATEMENT_OCR_GEMINI_MODEL")


def test_teams_sso_audience_derives_from_public_web_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 中文注释：Teams Personal Tab 的 SSO audience 必须跟随当前公开 Web 域名派生。
    # 这样 dev tunnel 轮换时只需要更新地址真相源，不需要让 devtunnel helper 理解
    # `api://host/app-id` 这种身份配置细节。
    monkeypatch.delenv("KEEYA_TEAMS_SSO_AUDIENCE", raising=False)
    monkeypatch.delenv("KEEYA_TEAMS_SSO_RESOURCE", raising=False)
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://current-tunnel.example.com")
    monkeypatch.setenv("KEEYA_TEAMS_SSO_APP_ID", "33333333-3333-3333-3333-333333333333")

    assert get_teams_tab_sso_audiences() == (
        "api://current-tunnel.example.com/33333333-3333-3333-3333-333333333333",
        "33333333-3333-3333-3333-333333333333",
    )


def test_teams_sso_audience_includes_botid_resource_when_bot_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 中文注释：带 Bot 的 Teams app 会把 SSO resource 注册为
    # `api://host/botid-<bot-app-id>`；后端 audience allowlist 必须同步接受。
    monkeypatch.delenv("KEEYA_TEAMS_SSO_AUDIENCE", raising=False)
    monkeypatch.delenv("KEEYA_TEAMS_SSO_RESOURCE", raising=False)
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://current-tunnel.example.com")
    monkeypatch.setenv("KEEYA_TEAMS_SSO_APP_ID", "33333333-3333-3333-3333-333333333333")
    monkeypatch.setenv("KEEYA_TEAMS_BOT_ID", "22222222-2222-2222-2222-222222222222")

    assert get_teams_tab_sso_audiences() == (
        "api://current-tunnel.example.com/33333333-3333-3333-3333-333333333333",
        "api://current-tunnel.example.com/botid-22222222-2222-2222-2222-222222222222",
        "33333333-3333-3333-3333-333333333333",
    )


def test_teams_sso_audience_keeps_explicit_values_as_compatibility_additions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 中文注释：显式 audience/resource 只作为部署兼容补充，不再是本地 tunnel 的唯一
    # 真相源；即使旧 resource 还存在，当前 public host 派生值也必须进入允许列表。
    monkeypatch.setenv("KEEYA_TEAMS_SSO_AUDIENCE", "api://explicit-audience")
    monkeypatch.setenv("KEEYA_TEAMS_SSO_RESOURCE", "api://old-tunnel.example.com/app")
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://current-tunnel.example.com/")
    monkeypatch.setenv("KEEYA_TEAMS_SSO_APP_ID", "33333333-3333-3333-3333-333333333333")

    assert get_teams_tab_sso_audiences() == (
        "api://explicit-audience",
        "api://old-tunnel.example.com/app",
        "api://current-tunnel.example.com/33333333-3333-3333-3333-333333333333",
        "33333333-3333-3333-3333-333333333333",
    )


def test_readme_documents_verifier_provider_mode_and_legacy_key_removal() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    backend_env = BACKEND_ENV_FILE.read_text(encoding="utf-8")

    assert "VERIFIER_PROVIDER_MODE=fake" in readme
    assert "backend/.env.example" in readme
    assert 'export VERIFIER_PROVIDER_MODE="fake"' in backend_env
    assert "KEEYA_VERIFIER_ENABLED" not in backend_env


def test_gitignore_blocks_real_backend_env_and_allows_example() -> None:
    # 中文注释：公开仓库必须忽略真实 backend/.env，同时显式允许示例文件提交。
    real_env_result = subprocess.run(
        ["git", "check-ignore", "backend/.env"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    example_env_result = subprocess.run(
        ["git", "check-ignore", "backend/.env.example"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert real_env_result.returncode == 0, real_env_result.stdout
    assert example_env_result.returncode == 1, example_env_result.stdout


def test_make_dev_api_loads_backend_env() -> None:
    # 中文注释：团队日常会直接使用根目录 Makefile；这里用 dry-run 守住
    # dev-api 必须经由 with_env.sh 加载 backend/.env，避免 API 进程看不到 DB/AI Key。
    result = subprocess.run(
        ["make", "-n", "dev-api"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "backend/scripts/with_env.sh" in result.stdout
    assert "uvicorn keeya_api.main:app --reload" in result.stdout
    assert "cd backend && uv run uvicorn" not in result.stdout


def test_make_dev_api_runs_alembic_before_uvicorn() -> None:
    # 中文注释：团队日常使用 `make dev` / `make dev-api` 启动后端；
    # 数据库结构变更必须在 uvicorn 前 fail-fast 执行，避免代码已更新但表结构未同步。
    result = subprocess.run(
        ["make", "-n", "dev-api"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    migrate_index = result.stdout.find("backend/scripts/auto_migrate_on_startup.sh")
    uvicorn_index = result.stdout.find("uvicorn keeya_api.main:app --reload")
    assert migrate_index != -1
    assert uvicorn_index != -1
    assert migrate_index < uvicorn_index


def test_auto_migrate_script_can_be_disabled_without_running_alembic() -> None:
    # 中文注释：本地排查迁移冲突时允许显式关闭启动迁移；关闭后脚本不能调用
    # `uv run alembic`，否则会在团队机器上造成难以预测的重复副作用。
    result = subprocess.run(
        [str(AUTO_MIGRATE_SCRIPT)],
        cwd=REPO_ROOT,
        env={**os.environ, "KEEYA_AUTO_MIGRATE_ON_STARTUP": "false"},
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "startup migration skipped" in result.stdout
    assert "alembic" not in result.stderr.lower()


def test_make_dev_api_enables_llm_debug_logging_by_default() -> None:
    # 中文注释：本地开发排查模型行为时，需要 `make dev-api` 默认把外部模型
    # request/response 打到服务器 stderr；同时项目级日志默认保持 INFO，避免
    # 开发启动只控制 LLM，却无法统一调整 API / worker / skills 的日志阈值。
    result = subprocess.run(
        ["make", "-n", "dev-api"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "env KEEYA_LOG_LEVEL=info KEEYA_LLM_DEBUG_LOGGING=true" in result.stdout
    assert "KEEYA_LOG_LEVEL=info" in result.stdout
    assert "--log-level info" in result.stdout


def test_make_dev_api_supports_project_log_level_override() -> None:
    # 中文注释：`LOG_LEVEL` 是项目级开发日志阈值，必须同时影响 uvicorn
    # 和应用进程环境；这样 `make dev LOG_LEVEL=debug` 才能看到非 LLM 模块的
    # debug 日志，而不是只打开模型 request/response。
    result = subprocess.run(
        ["make", "-n", "dev-api", "LOG_LEVEL=debug"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "KEEYA_LOG_LEVEL=debug" in result.stdout
    assert "--log-level debug" in result.stdout


def test_make_dev_api_allows_disabling_llm_debug_logging() -> None:
    # 中文注释：默认打开只适用于 dev 便利性；当本地日志过长或演示时需要收敛
    # 输出，开发者必须能通过 `make dev-api LLM_DEBUG=false` 明确关闭同一开关。
    result = subprocess.run(
        ["make", "-n", "dev-api", "LLM_DEBUG=false"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "KEEYA_LLM_DEBUG_LOGGING=false" in result.stdout


def test_with_env_script_loads_env_without_echoing_secret(tmp_path: Path) -> None:
    assert WITH_ENV_SCRIPT.exists()
    env_file = tmp_path / "runtime.env"
    env_file.write_text(
        "\n".join(
            (
                "export KEEYA_DB_HOST='pg.example.invalid'",
                "export KEEYA_DB_PORT='5432'",
                "export KEEYA_DB_NAME='keeya'",
                "export KEEYA_DB_USER='keeya_app'",
                "export KEEYA_DB_PASSWORD='db-test-secret'",
                "export KEEYA_AGENT_MODEL='agent-runtime-model'",
                "export KEEYA_AGENT_API_KEY='agent-test-secret'",
                "export KEEYA_VERIFIER_MODEL='verifier-runtime-model'",
                "export KEEYA_VERIFIER_API_KEY='anthropic-test-secret'",
                "export OCR_GEMINI_MODEL='gemini-runtime-model'",
                "export GEMINI_API_KEY='gemini-test-secret'",
            )
        )
        + "\n",
        encoding="utf-8",
    )

    # 中文注释：子进程只输出固定哨兵值和非敏感模型名，密钥只做“存在”断言；
    # 即使命令失败，Python traceback 也不会包含 fake key 字面量，避免测试模式
    # 养成把真实密钥带到 stdout/stderr 的习惯。
    result = subprocess.run(
        [
            str(WITH_ENV_SCRIPT),
            "--env-file",
            str(env_file),
            "--",
            sys.executable,
            "-c",
            (
                "import os; "
                "assert os.environ['KEEYA_DB_HOST'] == 'pg.example.invalid'; "
                "assert os.environ.get('KEEYA_AGENT_API_KEY'); "
                "assert os.environ.get('KEEYA_VERIFIER_API_KEY'); "
                "assert os.environ.get('GEMINI_API_KEY'); "
                "print('|'.join(('loaded', os.environ['KEEYA_AGENT_MODEL'], "
                "os.environ['KEEYA_VERIFIER_MODEL'], os.environ['OCR_GEMINI_MODEL'])))"
            ),
        ],
        cwd=REPO_ROOT,
        env={"PATH": os.environ.get("PATH", "")},
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    expected_stdout = (
        "loaded|agent-runtime-model|verifier-runtime-model|gemini-runtime-model\n"
    )
    assert result.stdout == expected_stdout
    assert result.stderr == ""
    assert "agent-test-secret" not in result.stdout
    assert "agent-test-secret" not in result.stderr
    assert "anthropic-test-secret" not in result.stdout
    assert "anthropic-test-secret" not in result.stderr
    assert "gemini-test-secret" not in result.stdout
    assert "gemini-test-secret" not in result.stderr


def test_keeya_api_main_can_print_help_when_run_as_script() -> None:
    # 中文注释：IDE 里直接打开 `backend/api/src/keeya_api/main.py` 运行时，
    # 首先要守住“脚本模式不会因为包导入路径缺失而直接崩掉”。这里用 `--help`
    # 避免真正拉起服务，同时验证 direct-script bootstrap 已经生效。
    result = subprocess.run(
        [
            sys.executable,
            str(BACKEND_ROOT / "api" / "src" / "keeya_api" / "main.py"),
            "--help",
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Run the Keeya API local debug entrypoint." in result.stdout
    assert "--env-file" in result.stdout


def test_keeya_api_main_detects_uvicorn_import_requires_runtime_bootstrap() -> None:
    # 中文注释：PyCharm ASGI/uvicorn 常直接导入 `keeya_api.main:app`，
    # 不会先走 `main()`。这里守住导入期 bootstrap 只在真实入口参数下启用，
    # 避免 pytest/import-time 场景被 backend/.env 意外污染。
    assert api_main.should_bootstrap_runtime_env_on_import(
        ["uvicorn", "keeya_api.main:app", "--reload"]
    )
    assert api_main.should_bootstrap_runtime_env_on_import(
        ["python", "-m", "uvicorn", "keeya_api.main:app"]
    )
    assert not api_main.should_bootstrap_runtime_env_on_import(["pytest", "-q"])


def test_keeya_api_main_bootstraps_env_for_uvicorn_import_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / "import-runtime.env"
    env_file.write_text(
        "\n".join(
            (
                "export OCR_PROVIDER='gemini'",
                "export GEMINI_API_KEY='import-gemini-secret'",
                "export OCR_GEMINI_MODEL='import-gemini-model'",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    captured_chdir: list[Path] = []
    target_env: dict[str, str] = {}

    monkeypatch.setattr(
        api_main,
        "resolve_backend_workspace_root",
        lambda start=None: tmp_path,
    )
    monkeypatch.setattr(
        api_main,
        "resolve_backend_env_file",
        lambda backend_root: env_file,
    )

    bootstrapped = api_main.bootstrap_runtime_environment_for_app_import(
        ["uvicorn", "keeya_api.main:app", "--reload"],
        target_environ=target_env,
        chdir_fn=lambda path: captured_chdir.append(Path(path)),
    )

    assert bootstrapped is True
    assert target_env["OCR_PROVIDER"] == "gemini"
    assert target_env["GEMINI_API_KEY"] == "import-gemini-secret"
    assert target_env["OCR_GEMINI_MODEL"] == "import-gemini-model"
    assert captured_chdir == [tmp_path]


def test_keeya_api_main_uses_debug_log_level_by_default() -> None:
    # 中文注释：后端当前以本地联调和 IDE 调试为主，因此默认日志等级要提升到 debug，
    # 让 `uvicorn keeya_api.main:app --reload`、PyCharm ASGI 和 `python -m`
    # 三条入口看到一致的调试日志，不再依赖手工补 `--log-level debug`。
    assert api_main.resolve_backend_log_level(environ={}) == "debug"
    assert api_main.resolve_backend_log_level(override="INFO", environ={}) == "info"
    assert api_main.resolve_backend_log_level(environ={"KEEYA_LOG_LEVEL": "info"}) == "info"
    assert (
        api_main.resolve_backend_log_level(
            environ={
                "KEEYA_LOG_LEVEL": "info",
                "UNUSED_SECONDARY_LOG_LEVEL": "warning",
            }
        )
        == "info"
    )
    # 中文注释：日志等级统一后，只允许 `KEEYA_LOG_LEVEL` 作为真相源；
    # 额外环境变量不得改变默认值，避免以后再次长出第二套入口。
    assert (
        api_main.resolve_backend_log_level(environ={"UNUSED_SECONDARY_LOG_LEVEL": "warning"})
        == "debug"
    )
    assert (
        api_main.resolve_backend_log_level(environ={"UNUSED_SECONDARY_LOG_LEVEL": "verbose"})
        == "debug"
    )


def test_keeya_api_main_configure_backend_logging_uses_project_console_handler(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root_logger = logging.getLogger()
    project_logger = logging.getLogger("keeya_api.runtime_logging_probe")
    original_root_handlers = list(root_logger.handlers)
    original_root_level = root_logger.level
    original_project_handlers = list(project_logger.handlers)
    original_project_level = project_logger.level
    original_project_propagate = project_logger.propagate

    try:
        root_logger.handlers[:] = []
        project_logger.handlers[:] = []
        project_logger.propagate = True

        resolved_level = api_main.configure_backend_logging(
            environ={"KEEYA_LOG_LEVEL": "debug"}
        )
        project_logger.debug("debug-visible-via-api-main")

        captured = capsys.readouterr()
        assert resolved_level == "debug"
        assert "DEBUG keeya_api.runtime_logging_probe debug-visible-via-api-main" in captured.err
    finally:
        root_logger.handlers[:] = original_root_handlers
        root_logger.setLevel(original_root_level)
        project_logger.handlers[:] = original_project_handlers
        project_logger.setLevel(original_project_level)
        project_logger.propagate = original_project_propagate


def test_keeya_api_main_bootstraps_backend_workspace_and_env_before_uvicorn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / "debug.env"
    env_file.write_text(
        "\n".join(
            (
                "export KEEYA_AGENT_MODEL='debug-agent-model'",
                "export KEEYA_AGENT_API_KEY='debug-agent-secret'",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "stale-model")
    monkeypatch.delenv("KEEYA_ENV_FILE", raising=False)
    captured: dict[str, object] = {}

    def fake_uvicorn_run(app_target: str, **kwargs: object) -> None:
        captured["app_target"] = app_target
        captured["kwargs"] = kwargs
        captured["cwd"] = Path.cwd()
        captured["agent_model"] = os.environ["KEEYA_AGENT_MODEL"]
        captured["agent_api_key"] = os.environ["KEEYA_AGENT_API_KEY"]

    monkeypatch.setattr(uvicorn, "run", fake_uvicorn_run)

    exit_code = api_main.main(
        [
            "--env-file",
            str(env_file),
            "--host",
            "0.0.0.0",
            "--port",
            "8123",
            "--reload",
        ]
    )

    assert exit_code == 0
    assert captured["app_target"] == "keeya_api.main:app"
    assert captured["cwd"] == BACKEND_ROOT
    assert captured["agent_model"] == "debug-agent-model"
    assert captured["agent_api_key"] == "debug-agent-secret"
    kwargs = cast(dict[str, object], captured["kwargs"])
    assert kwargs["host"] == "0.0.0.0"
    assert kwargs["port"] == 8123
    assert kwargs["reload"] is True
    assert kwargs["app_dir"] == str(BACKEND_ROOT / "api" / "src")
    assert kwargs["log_level"] == "debug"
