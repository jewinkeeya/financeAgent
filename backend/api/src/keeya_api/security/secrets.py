"""Reversible secret protection helpers for integration credentials."""

from __future__ import annotations

import base64
import hashlib
from os import environ

from cryptography.fernet import Fernet, InvalidToken

from keeya_api.infra.local_config import load_application_local_config, read_string_from_config


class SecretConfigurationError(RuntimeError):
    """Raised when secret encryption cannot run safely."""


class SecretDecryptionError(RuntimeError):
    """Raised when stored secret ciphertext cannot be decrypted."""


SECRET_ENCRYPTION_KEY_ENV = "KEEYA_SECRET_ENCRYPTION_KEY"
SECRET_ENCRYPTION_KEY_CONFIG_PATHS = (
    ("security", "secret_encryption_key"),
    ("security", "secret-encryption-key"),
)
SECRET_STORAGE_NOT_CONFIGURED_DETAIL = (
    "Teams secret storage is not configured. Set KEEYA_SECRET_ENCRYPTION_KEY or "
    "security.secret-encryption-key in config/application-local.yml."
)


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a plaintext secret for database storage.

    Teams 同步需要在服务端再次使用 client secret，因此这里必须是可逆加密，
    不能只保存 hash；密钥来自部署环境，不进入数据库。
    """

    return _load_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a stored secret for server-side provider calls."""

    try:
        return _load_fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretDecryptionError("stored secret could not be decrypted") from exc


def describe_secret_storage_status() -> tuple[bool, str | None]:
    """Report whether reversible secret storage is ready for Teams integration."""

    try:
        _resolve_secret_encryption_key()
    except SecretConfigurationError as exc:
        return False, str(exc)
    return True, None


def _load_fernet() -> Fernet:
    raw_key = _resolve_secret_encryption_key()
    # Fernet 需要 32 字节 urlsafe base64 key；部署只需提供任意高熵字符串，
    # 这里统一派生成 Fernet key，避免把具体格式要求泄漏到运维手册外。
    key = base64.urlsafe_b64encode(hashlib.sha256(raw_key.encode("utf-8")).digest())
    return Fernet(key)


def _resolve_secret_encryption_key() -> str:
    raw_key = environ.get(SECRET_ENCRYPTION_KEY_ENV, "").strip()
    if raw_key:
        return raw_key
    # Teams client secret 属于“服务端需要再次取回使用”的密文材料。
    # 运行时先读显式 env，便于生产/SIT 接入正式密钥管理；本地开发再回退到
    # `config/application-local.yml`，让 Settings 页面不必靠 shell 手工 export。
    local_config = load_application_local_config()
    local_key = read_string_from_config(local_config, paths=SECRET_ENCRYPTION_KEY_CONFIG_PATHS)
    if local_key:
        return local_key
    raise SecretConfigurationError(SECRET_STORAGE_NOT_CONFIGURED_DETAIL)
