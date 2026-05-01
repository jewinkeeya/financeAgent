from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from os import environ

from keeya_api.application.approval_mail_delivery_config_yaml import (
    first_non_empty_env,
    parse_bool_env,
    parse_bool_value,
    parse_int_env,
    parse_int_value,
    parse_simple_yaml_mapping,
    read_string_from_config,
    read_value_from_config,
)
from keeya_api.application.approval_mail_delivery_config_yaml import (
    nullable_str as nullable_str,
)
from keeya_api.infra.local_config import resolve_application_local_config_path

logger = logging.getLogger(__name__)

APPROVAL_MAIL_PROVIDER_ENV = "KEEYA_APPROVAL_MAIL_PROVIDER"
DEFAULT_APPROVAL_MAIL_PROVIDER = "aliyun"
APPROVAL_MAIL_CONFIG_FILE_ENV = "KEEYA_APPROVAL_MAIL_CONFIG_FILE"

DEFAULT_ALIYUN_MAIL_ENDPOINT = "https://dm.aliyuncs.com/"
DEFAULT_ALIYUN_REGION_ID = "cn-hangzhou"


@dataclass(frozen=True, slots=True)
class AliyunMailConfig:
    enabled: bool
    access_key_id: str
    access_key_secret: str
    region_id: str
    account_name: str
    from_alias: str
    reply_to_address: bool
    address_type: int
    endpoint: str

    @property
    def is_available(self) -> bool:
        """校验阿里云 DirectMail 配置是否足以真实发送。"""
        return (
            self.enabled
            and bool(self.access_key_id.strip())
            and bool(self.access_key_secret.strip())
            and bool(self.account_name.strip())
        )


@dataclass(frozen=True, slots=True)
class SmtpMailConfig:
    enabled: bool
    host: str
    port: int
    username: str
    password: str
    sender: str
    use_starttls: bool
    use_ssl: bool

    @property
    def is_available(self) -> bool:
        """校验 SMTP 配置是否足以尝试发信。"""
        return self.enabled and bool(self.host.strip()) and bool(self.sender.strip())


def load_aliyun_mail_config() -> AliyunMailConfig:
    """读取阿里云邮件配置。

    中文说明：
    配置优先级固定为环境变量 > 本地 YAML > 默认值，避免 sender 层分散读取
    secret。这里不记录密钥值，只返回结构化配置对象。
    """

    local_config = load_local_mail_config()
    return AliyunMailConfig(
        enabled=resolve_bool_setting(
            env_key="KEEYA_ALIYUN_MAIL_ENABLED",
            config_paths=(
                ("aliyun", "mail", "enabled"),
                ("approval_mail", "aliyun", "enabled"),
            ),
            default=True,
            local_config=local_config,
        ),
        access_key_id=resolve_string_setting(
            env_keys=("KEEYA_ALIYUN_ACCESS_KEY_ID", "ALIYUN_ACCESS_KEY_ID"),
            config_paths=(
                ("aliyun", "mail", "access_key_id"),
                ("aliyun", "access_key_id"),
                ("approval_mail", "aliyun", "access_key_id"),
            ),
            default="",
            local_config=local_config,
        ),
        access_key_secret=resolve_string_setting(
            env_keys=("KEEYA_ALIYUN_ACCESS_KEY_SECRET", "ALIYUN_ACCESS_KEY_SECRET"),
            config_paths=(
                ("aliyun", "mail", "access_key_secret"),
                ("aliyun", "access_key_secret"),
                ("approval_mail", "aliyun", "access_key_secret"),
            ),
            default="",
            local_config=local_config,
        ),
        region_id=resolve_string_setting(
            env_keys=("KEEYA_ALIYUN_REGION_ID", "ALIYUN_REGION_ID"),
            config_paths=(
                ("aliyun", "mail", "region_id"),
                ("aliyun", "region_id"),
                ("approval_mail", "aliyun", "region_id"),
            ),
            default=DEFAULT_ALIYUN_REGION_ID,
            local_config=local_config,
        ),
        account_name=resolve_string_setting(
            env_keys=("KEEYA_ALIYUN_MAIL_ACCOUNT_NAME", "ALIYUN_MAIL_ACCOUNT_NAME"),
            config_paths=(
                ("aliyun", "mail", "account_name"),
                ("approval_mail", "aliyun", "account_name"),
            ),
            default="",
            local_config=local_config,
        ),
        from_alias=resolve_string_setting(
            env_keys=("KEEYA_ALIYUN_MAIL_FROM_ALIAS", "ALIYUN_MAIL_FROM_ALIAS"),
            config_paths=(
                ("aliyun", "mail", "from_alias"),
                ("approval_mail", "aliyun", "from_alias"),
            ),
            default="Keeya审批系统",
            local_config=local_config,
        ),
        reply_to_address=resolve_bool_setting(
            env_key="KEEYA_ALIYUN_MAIL_REPLY_TO_ADDRESS",
            config_paths=(
                ("aliyun", "mail", "reply_to_address"),
                ("approval_mail", "aliyun", "reply_to_address"),
            ),
            default=False,
            local_config=local_config,
        ),
        address_type=resolve_int_setting(
            env_key="KEEYA_ALIYUN_MAIL_ADDRESS_TYPE",
            config_paths=(
                ("aliyun", "mail", "address_type"),
                ("approval_mail", "aliyun", "address_type"),
            ),
            default=1,
            local_config=local_config,
        ),
        endpoint=normalize_endpoint(
            resolve_string_setting(
                env_keys=("KEEYA_ALIYUN_MAIL_ENDPOINT",),
                config_paths=(
                    ("aliyun", "mail", "endpoint"),
                    ("approval_mail", "aliyun", "endpoint"),
                ),
                default=DEFAULT_ALIYUN_MAIL_ENDPOINT,
                local_config=local_config,
            )
        ),
    )


def load_smtp_mail_config() -> SmtpMailConfig:
    """读取 SMTP 邮件配置，兼容旧 spring.mail 本地配置路径。"""

    local_config = load_local_mail_config()
    username = resolve_string_setting(
        env_keys=("KEEYA_SMTP_USERNAME",),
        config_paths=(
            ("spring", "mail", "username"),
            ("smtp", "username"),
            ("approval_mail", "smtp", "username"),
        ),
        default="",
        local_config=local_config,
    )
    return SmtpMailConfig(
        enabled=resolve_bool_setting(
            env_key="KEEYA_APPROVAL_SMTP_ENABLED",
            config_paths=(
                ("workflow", "mail", "spring", "enabled"),
                ("smtp", "enabled"),
                ("approval_mail", "smtp", "enabled"),
            ),
            default=False,
            local_config=local_config,
        ),
        host=resolve_string_setting(
            env_keys=("KEEYA_SMTP_HOST",),
            config_paths=(
                ("spring", "mail", "host"),
                ("smtp", "host"),
                ("approval_mail", "smtp", "host"),
            ),
            default="",
            local_config=local_config,
        ),
        port=resolve_int_setting(
            env_key="KEEYA_SMTP_PORT",
            config_paths=(
                ("spring", "mail", "port"),
                ("smtp", "port"),
                ("approval_mail", "smtp", "port"),
            ),
            default=587,
            local_config=local_config,
        ),
        username=username,
        password=resolve_string_setting(
            env_keys=("KEEYA_SMTP_PASSWORD",),
            config_paths=(
                ("spring", "mail", "password"),
                ("smtp", "password"),
                ("approval_mail", "smtp", "password"),
            ),
            default="",
            local_config=local_config,
        ),
        sender=resolve_string_setting(
            env_keys=("KEEYA_SMTP_FROM",),
            config_paths=(
                ("spring", "mail", "from"),
                ("spring", "mail", "from_address"),
                ("smtp", "from"),
                ("approval_mail", "smtp", "from"),
            ),
            default=username,
            local_config=local_config,
        ),
        use_starttls=resolve_bool_setting(
            env_key="KEEYA_SMTP_USE_STARTTLS",
            config_paths=(
                ("spring", "mail", "properties", "mail", "smtp", "starttls", "enable"),
                ("smtp", "use_starttls"),
                ("approval_mail", "smtp", "use_starttls"),
            ),
            default=True,
            local_config=local_config,
        ),
        use_ssl=resolve_bool_setting(
            env_key="KEEYA_SMTP_USE_SSL",
            config_paths=(
                ("spring", "mail", "properties", "mail", "smtp", "ssl", "enable"),
                ("smtp", "use_ssl"),
                ("approval_mail", "smtp", "use_ssl"),
            ),
            default=False,
            local_config=local_config,
        ),
    )


def resolve_mail_provider(override_provider: str | None) -> str:
    """解析邮件发送通道配置：参数 > 环境变量 > 本地 YAML > 默认值。"""

    if override_provider is not None and override_provider.strip():
        return override_provider
    env_provider = environ.get(APPROVAL_MAIL_PROVIDER_ENV)
    if env_provider is not None and env_provider.strip():
        return env_provider
    config_provider = read_string_from_config(
        load_local_mail_config(),
        paths=(("workflow", "mail", "provider"), ("approval_mail", "provider")),
    )
    return config_provider or DEFAULT_APPROVAL_MAIL_PROVIDER


def resolve_string_setting(
    *,
    env_keys: Sequence[str],
    config_paths: Sequence[tuple[str, ...]],
    default: str,
    local_config: Mapping[str, object],
) -> str:
    env_value = first_non_empty_env(*env_keys)
    if env_value:
        return env_value
    config_value = read_string_from_config(local_config, paths=config_paths)
    if config_value is not None:
        return config_value
    return default


def resolve_bool_setting(
    *,
    env_key: str,
    config_paths: Sequence[tuple[str, ...]],
    default: bool,
    local_config: Mapping[str, object],
) -> bool:
    env_raw = environ.get(env_key)
    if env_raw is not None:
        return parse_bool_env(env_raw, default=default)
    config_value = read_value_from_config(local_config, paths=config_paths)
    return parse_bool_value(config_value, default=default)


def resolve_int_setting(
    *,
    env_key: str,
    config_paths: Sequence[tuple[str, ...]],
    default: int,
    local_config: Mapping[str, object],
) -> int:
    env_raw = environ.get(env_key)
    if env_raw is not None:
        return parse_int_env(env_raw, default=default)
    config_value = read_value_from_config(local_config, paths=config_paths)
    return parse_int_value(config_value, default=default)


def load_local_mail_config() -> Mapping[str, object]:
    """读取 operator-maintained 本地 YAML，缺失时返回空配置。"""

    config_path = resolve_application_local_config_path(env_var_name=APPROVAL_MAIL_CONFIG_FILE_ENV)
    if not config_path.exists():
        return {}
    try:
        raw_text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("读取本地邮件配置文件失败，path=%s, error=%s", config_path, exc)
        return {}
    return parse_simple_yaml_mapping(raw_text)


def normalize_provider(value: str) -> str:
    normalized = value.strip().lower()
    return normalized or DEFAULT_APPROVAL_MAIL_PROVIDER


def normalize_endpoint(endpoint: str) -> str:
    normalized = endpoint.strip()
    if not normalized:
        return DEFAULT_ALIYUN_MAIL_ENDPOINT
    return f"{normalized.rstrip('/')}/"
