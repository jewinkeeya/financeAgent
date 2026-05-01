"""Teams 用户头像本地存储辅助函数。

当前阶段我们只需要一个轻量可测的本地适配层：
1. 把 Graph 拉下来的头像字节落到隔离目录；
2. 对上层只暴露稳定的 `storage_key`，避免 service 直接操作文件系统；
3. 保留未来替换成对象存储时的单一切入点。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

DEFAULT_TEAMS_PROFILE_ASSET_DIR = "output/teams_profile_assets"
_SAFE_SEGMENT_PATTERN = re.compile(r"[^A-Za-z0-9_.-]+")


def resolve_teams_profile_asset_root() -> Path:
    """返回 Teams 头像本地存储根目录。"""

    return Path(
        os.environ.get(
            "KEEYA_TEAMS_PROFILE_ASSET_DIR",
            DEFAULT_TEAMS_PROFILE_ASSET_DIR,
        )
    )


def resolve_teams_profile_asset_path(storage_key: str) -> Path:
    """把相对 storage key 解析到实际文件路径，并防止路径逃逸。"""

    root = resolve_teams_profile_asset_root().resolve()
    path = (root / storage_key).resolve()
    if root != path and root not in path.parents:
        raise ValueError("teams profile asset storage key escapes store root")
    return path


def write_teams_profile_photo(
    *,
    company_id: str,
    binding_id: str,
    content: bytes,
    content_type: str | None,
) -> str:
    """把头像字节写入本地存储，并返回稳定的 storage key。

    中文注释：
    这里故意不把头像写进数据库 BLOB：
    - 头像是展示资源，不适合作为关系表字段承载；
    - `teams_user_bindings` 只保存 `storage_key`，后续更换到对象存储时不用改表结构；
    - 以 company/binding 生成稳定 key，可以让重复 resync 直接覆盖旧头像，避免堆积。
    """

    storage_key = build_teams_profile_photo_storage_key(
        company_id=company_id,
        binding_id=binding_id,
        content_type=content_type,
    )
    target_path = resolve_teams_profile_asset_path(storage_key)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(content)
    return storage_key


def build_teams_profile_photo_storage_key(
    *,
    company_id: str,
    binding_id: str,
    content_type: str | None,
) -> str:
    """构造 Teams 头像稳定 storage key。"""

    safe_company_id = _sanitize_segment(company_id)
    safe_binding_id = _sanitize_segment(binding_id)
    suffix = _suffix_for_content_type(content_type)
    return f"teams_profile_photos/{safe_company_id}/{safe_binding_id}{suffix}"


def _sanitize_segment(value: str) -> str:
    """把任意业务标识清洗成适合文件路径的安全片段。"""

    normalized = _SAFE_SEGMENT_PATTERN.sub("_", value.strip())
    return normalized.strip("._") or "unknown"


def _suffix_for_content_type(content_type: str | None) -> str:
    """根据头像 MIME type 生成文件后缀。"""

    normalized = str(content_type or "").strip().lower()
    if normalized == "image/jpeg":
        return ".jpg"
    if normalized == "image/png":
        return ".png"
    if normalized == "image/gif":
        return ".gif"
    return ".bin"
