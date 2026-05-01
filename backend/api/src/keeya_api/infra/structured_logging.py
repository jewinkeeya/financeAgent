from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum


class StructuredLogPayload(Mapping[str, object]):
    """为结构化日志提供稳定字符串化结果的轻量包装器。"""

    def __init__(self, payload: Mapping[str, object]) -> None:
        self._payload = payload

    def __getitem__(self, key: str) -> object:
        return self._payload[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._payload)

    def __len__(self) -> int:
        return len(self._payload)

    def __str__(self) -> str:
        # AI 编辑注释：项目里很多调试/审计日志沿用 `logger.info("event %s", payload)`
        # 这种写法，测试也会直接读取 `record.args[0]["event_type"]`。这里保留“像
        # Mapping 一样可索引”的调用契约，同时把控制台字符串化统一成排序后的 JSON，
        # 让不同模块、不同 Python 版本和不同 payload 构造顺序下看到的日志文本稳定。
        normalized = _normalize_log_value(self._payload)
        return json.dumps(normalized, ensure_ascii=False, sort_keys=True)


def structured_log_payload(payload: Mapping[str, object]) -> StructuredLogPayload:
    """返回一个可直接传给 logging `%s` 占位符的结构化 payload 包装器。"""

    return StructuredLogPayload(payload)


def _normalize_log_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return _normalize_log_value(value.value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _normalize_log_value(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray, memoryview)
    ):
        return [_normalize_log_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        normalized_items = [_normalize_log_value(item) for item in value]
        return sorted(normalized_items, key=str)
    return str(value)
