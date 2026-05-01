from __future__ import annotations

import argparse
import os
import shlex
import sys
from collections.abc import Callable, MutableMapping, Sequence
from pathlib import Path

# 中文注释：当开发者在 IDE 里直接运行 `backend/api/src/keeya_api/main.py`
# 时，Python 会把脚本所在目录当作 `sys.path[0]`，此时 `keeya_api` 包根目录
# (`backend/api/src`) 并不一定在导入路径中，`from keeya_api.app import create_app`
# 可能直接失败。这里仅在“脚本直跑”模式下补齐包根目录，保证 F5 调试与
# `python path/to/main.py` 都能复用同一份入口文件。
if __package__ in {None, ""}:
    _CURRENT_FILE = Path(__file__).resolve()
    _API_SRC_ROOT = _CURRENT_FILE.parents[2]
    if str(_API_SRC_ROOT) not in sys.path:
        sys.path.insert(0, str(_API_SRC_ROOT))

import uvicorn

from keeya_api.app import create_app
from keeya_api.infra.logging_config import configure_project_logging, resolve_project_log_level_name

DEFAULT_API_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8000
BACKEND_ENV_FILE_ENV = "KEEYA_ENV_FILE"
DEFAULT_BACKEND_LOG_LEVEL = "debug"
_IMPORT_BOOTSTRAP_MARKERS = (
    "uvicorn",
    "keeya_api.main:app",
    "keeya_api.main",
    "keeya_api/main.py",
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Keeya API local debug entrypoint.")
    parser.add_argument(
        "--host",
        default=DEFAULT_API_HOST,
        help="Host interface for the local API server.",
    )
    parser.add_argument(
        "--port",
        type=_parse_port,
        default=DEFAULT_API_PORT,
        help="Port for the local API server.",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload. Keep disabled when stepping through breakpoints.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional env file path. Defaults to KEEYA_ENV_FILE or backend/.env.",
    )
    parser.add_argument(
        "--log-level",
        default=None,
        help="Override backend log level. Defaults to KEEYA_LOG_LEVEL or debug.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    backend_root = resolve_backend_workspace_root()
    api_src_root = backend_root / "api" / "src"
    env_file = args.env_file or resolve_backend_env_file(backend_root)

    # 中文注释：现有 shell 入口 `backend/scripts/run_api.sh` 在真正启动 uvicorn 前会：
    # 1) 切到 `backend/` 工作区根目录；
    # 2) source `backend/.env`，把数据库与 AI provider 配置注入当前进程。
    # 这里把同一语义迁到 Python 入口，确保 IDE 直接调试、`python -m keeya_api.main`
    # 和 shell 入口看到的是同一套相对路径与环境变量边界，而不是各自漂移。
    os.chdir(backend_root)
    load_shell_env_file(env_file)
    log_level = resolve_backend_log_level(override=args.log_level)
    configure_backend_logging(log_level)

    uvicorn.run(
        "keeya_api.main:app",
        host=args.host,
        port=args.port,
        reload=bool(args.reload),
        app_dir=str(api_src_root),
        log_level=log_level,
    )
    return 0


def resolve_backend_workspace_root(start: Path | None = None) -> Path:
    probe = (start or Path(__file__).resolve()).resolve()
    for candidate in [probe.parent, *probe.parents]:
        if (candidate / "pyproject.toml").exists() and (candidate / "api" / "src").exists():
            return candidate
    raise RuntimeError(f"Unable to locate backend workspace root from {probe}")


def resolve_backend_env_file(backend_root: Path) -> Path:
    configured_path = os.environ.get(BACKEND_ENV_FILE_ENV, "").strip()
    if configured_path:
        return Path(configured_path)
    return backend_root / ".env"


def resolve_backend_log_level(
    *,
    override: str | None = None,
    environ: MutableMapping[str, str] | None = None,
) -> str:
    # 中文注释：API 启动入口统一复用项目级日志解析逻辑，避免 `KEEYA_LOG_LEVEL`
    # 在 API 入口和共享 infra 之间再分出第二套默认值、合法枚举或解析分支。
    # 这里仍保留 `resolve_backend_log_level()` 这个旧函数名，是为了不打断现有测试、
    # shell 入口和 IDE 断点调试代码路径；实际真相源已经收口到
    # `keeya_api.infra.logging_config`。
    env = os.environ if environ is None else environ
    return resolve_project_log_level_name(
        env,
        override=override,
        default_level=DEFAULT_BACKEND_LOG_LEVEL,
    )


def configure_backend_logging(
    log_level: str | None = None,
    *,
    environ: MutableMapping[str, str] | None = None,
) -> str:
    """把 API 入口的日志配置委托到项目级共享实现。"""

    env = os.environ if environ is None else environ
    # 中文注释：之前这里仅仅 set logger level，不负责安装 root console handler，
    # 导致 `make dev LOG_LEVEL=debug` 虽然把环境变量传进来了，项目自身
    # `keeya_api.*` / `keeya_worker.*` 的 debug 日志仍然没有输出通道。
    # 现在直接走共享 `configure_project_logging()`，让 uvicorn import 路径、
    # `python -m keeya_api.main` 和 IDE ASGI 调试都看到同一套项目日志行为。
    return configure_project_logging(
        env,
        override=log_level,
        default_level=DEFAULT_BACKEND_LOG_LEVEL,
    )


def should_bootstrap_runtime_env_on_import(argv: Sequence[str] | None = None) -> bool:
    args = list(argv if argv is not None else sys.argv)
    if not args:
        return False

    for raw_arg in args:
        normalized_arg = str(raw_arg).strip().casefold().replace("\\", "/")
        if not normalized_arg:
            continue
        if any(marker in normalized_arg for marker in _IMPORT_BOOTSTRAP_MARKERS):
            return True
    return False


def bootstrap_runtime_environment_for_app_import(
    argv: Sequence[str] | None = None,
    *,
    target_environ: MutableMapping[str, str] | None = None,
    chdir_fn: Callable[[Path], None] | None = None,
) -> bool:
    if not should_bootstrap_runtime_env_on_import(argv):
        return False

    backend_root = resolve_backend_workspace_root()
    env_file = resolve_backend_env_file(backend_root)
    resolved_chdir = os.chdir if chdir_fn is None else chdir_fn

    # 中文注释：PyCharm 的 ASGI 配置和 `uvicorn keeya_api.main:app`
    # 都会在 import 阶段直接取全局 `app`，不会先进入 `main()`。因此必须在
    # `app = create_app()` 之前把 backend 工作目录与 `.env` 对齐到 shell 入口，
    # 否则 SQLite/source-file 相对路径会漂到仓库根，OCR provider 也会因为读不到
    # `backend/.env` 被误判成 disabled，最终收口成误导性的“核心字段不足”。
    resolved_chdir(backend_root)
    if not env_file.exists():
        configure_backend_logging(environ=target_environ)
        return True
    load_shell_env_file(env_file, target_environ=target_environ)
    configure_backend_logging(environ=target_environ)
    return True


def load_shell_env_file(
    env_file: Path,
    *,
    target_environ: MutableMapping[str, str] | None = None,
) -> None:
    env_target = os.environ if target_environ is None else target_environ
    if not env_file.exists():
        raise FileNotFoundError(f"env file not found: {env_file}")

    # 中文注释：`backend/.env` 当前沿用 shell 风格写法，支持 `export KEY=value`
    # 与带引号的值。这里用和测试一致的 `shlex` 语义做轻量解析，并显式覆盖已有值，
    # 对齐 `with_env.sh` 的 `source` 行为，避免“shell 启动能读到新配置、IDE 调试
    # 仍旧沿用旧环境变量”的分叉。
    for key, value in parse_shell_env_assignments(env_file.read_text(encoding="utf-8")).items():
        env_target[key] = value


def parse_shell_env_assignments(raw_text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        tokens = shlex.split(stripped, comments=False, posix=True)
        if not tokens:
            continue
        assignment = tokens[1] if tokens[0] == "export" and len(tokens) > 1 else tokens[0]
        key, separator, value = assignment.partition("=")
        if separator and key:
            values[key] = value
    return values


def _parse_port(raw_value: str) -> int:
    value = int(raw_value)
    if value < 1 or value > 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return value


_BOOTSTRAPPED_RUNTIME_ENV = bootstrap_runtime_environment_for_app_import()
app = create_app()


if __name__ == "__main__":
    raise SystemExit(main())
