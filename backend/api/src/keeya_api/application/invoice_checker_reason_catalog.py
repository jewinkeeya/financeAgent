"""Invoice OCR checker reason catalog for UI i18n registration."""

from __future__ import annotations

from typing import Final

from keeya_skills.ingestion.invoice_ocr_checker import list_invoice_checker_reason_codes

INVOICE_CHECKER_REASON_I18N_NAMESPACE: Final[str] = "invoice_checker_reason"


def list_invoice_checker_reason_catalog() -> tuple[dict[str, str], ...]:
    """返回前端启动 warm-up 与离线 i18n 校验可复用的稳定 catalog。"""

    # AI 编辑注释：API 层不重新定义 reason_code 集合，避免 checker metadata 和
    # router 返回 shape 分叉。这里仅把 skills 暴露的 frozen dataclass snapshot
    # 转成 JSON 友好的 dict tuple，handler 不承载业务判断或 i18n 文案。
    return tuple(item.snapshot() for item in list_invoice_checker_reason_codes())
