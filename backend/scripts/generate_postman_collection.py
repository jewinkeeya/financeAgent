#!/usr/bin/env python3
"""生成 Keeya API 的 Postman collection / environment。

执行方式：

    cd backend && PYTHONPATH=. uv run python scripts/generate_postman_collection.py

默认输出到仓库根目录 `postman/` 下，方便直接导入 Postman。
"""

from __future__ import annotations

import argparse
from pathlib import Path

from keeya_api.app import create_app
from keeya_api.tooling.postman_collection import (
    write_postman_artifacts,
    write_postman_subcollection_artifacts,
)


def parse_args() -> argparse.Namespace:
    """解析命令行参数。"""

    parser = argparse.ArgumentParser(
        description="Generate Postman collection and environment for Keeya API.",
    )
    parser.add_argument(
        "--collection-out",
        type=Path,
        default=Path("../../postman/keeya-api-full.postman_collection.json"),
        help="输出 collection JSON 的路径。",
    )
    parser.add_argument(
        "--environment-out",
        type=Path,
        default=Path("../../postman/keeya-api-local.postman_environment.json"),
        help="输出 environment JSON 的路径。",
    )
    return parser.parse_args()


def main() -> int:
    """加载 OpenAPI 并写出 Postman 工件。"""

    args = parse_args()
    schema = create_app().openapi()

    # 这里显式把脚本默认输出锚定到仓库根目录下的 `postman/`，避免在
    # backend 目录里生成一份难以发现的副本，也避免调用者从其他 cwd 执行时
    # 把文件写到不可预期的位置。
    script_dir = Path(__file__).resolve().parent
    backend_dir = script_dir.parent
    collection_path = (script_dir / args.collection_out).resolve()
    environment_path = (script_dir / args.environment_out).resolve()
    subcollection_output_dir = collection_path.parent

    write_postman_artifacts(
        schema=schema,
        collection_path=collection_path,
        environment_path=environment_path,
    )
    subcollection_paths = write_postman_subcollection_artifacts(
        schema=schema,
        output_dir=subcollection_output_dir,
    )

    print(f"collection: {collection_path.relative_to(backend_dir.parent)}")
    print(f"environment: {environment_path.relative_to(backend_dir.parent)}")
    for subcollection_path in subcollection_paths:
        # 这里逐条打印子集合路径，方便调用者在生成后直接确认有哪些业务集合已落盘，
        # 也方便后续脚本或 CI 直接消费 stdout 做归档。
        print(f"subcollection: {subcollection_path.relative_to(backend_dir.parent)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
