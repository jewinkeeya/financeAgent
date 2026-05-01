from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

APPROVAL_DRAFT_CARD_PAYLOAD_SCHEMA = "approval_draft_card_v1"
# 中文注释：
# 刷新动作必须和保存/提交共用同一受控 schema，runtime 才能继续复用已有的
# actor/ticket 校验与版本冲突兜底逻辑；这里显式把 refresh 加进白名单，避免它被
# 当成普通聊天消息回落到 Bot 文本回复链路。
APPROVAL_DRAFT_CARD_ACTIONS = frozenset(
    {
        "approval.draft_save",
        "approval.refresh_draft",
        "approval.submit_draft",
    }
)
APPROVAL_DRAFT_AMOUNT_INPUT_ID = "approval_draft_amount_display"
APPROVAL_DRAFT_PURPOSE_INPUT_ID = "approval_draft_purpose_description"


@dataclass(frozen=True, slots=True)
class ApprovalDraftCardSubmission:
    """Teams 审批草稿卡回传的最小受控动作参数。"""

    action_type: str
    ticket_id: str
    ticket_version: int
    actor_id: str
    amount_minor: int | None
    purpose_description: str | None


def build_approval_draft_card_action_data(
    *,
    action_type: str,
    ticket_id: str,
    ticket_version: int,
    actor_id: str,
) -> dict[str, object]:
    """构造草稿卡 Action.Submit 隐藏 data。

    中文说明：
    Teams Adaptive Card 的输入值会和 `data` 合并后回传。这里把只读元信息固定在
    data 中，避免前端或用户输入覆盖 ticket/action 真相。
    """

    return {
        "schema": APPROVAL_DRAFT_CARD_PAYLOAD_SCHEMA,
        "action_type": action_type,
        "ticket_id": ticket_id,
        "ticket_version": ticket_version,
        "actor_id": actor_id,
    }


def parse_approval_draft_card_submission(
    payload: Mapping[str, object],
) -> ApprovalDraftCardSubmission | None:
    """解析 Teams 草稿卡 Action.Submit 回传值。

    中文说明：
    这里只接受我们自己生成的 `approval_draft_card_v1`，并把金额文本转换成
    后端统一使用的 `amount_minor`。任何缺失主键或非法动作都直接返回 None，
    让上层决定回退成错误提示还是忽略。
    """

    if _string_value(payload.get("schema")) != APPROVAL_DRAFT_CARD_PAYLOAD_SCHEMA:
        return None
    action_type = _string_value(payload.get("action_type"))
    ticket_id = _string_value(payload.get("ticket_id"))
    actor_id = _string_value(payload.get("actor_id"))
    ticket_version = _int_value(payload.get("ticket_version"))
    if (
        action_type not in APPROVAL_DRAFT_CARD_ACTIONS
        or ticket_id is None
        or actor_id is None
        or ticket_version is None
    ):
        return None
    return ApprovalDraftCardSubmission(
        action_type=action_type,
        ticket_id=ticket_id,
        ticket_version=ticket_version,
        actor_id=actor_id,
        amount_minor=_amount_minor_from_input(payload.get(APPROVAL_DRAFT_AMOUNT_INPUT_ID)),
        purpose_description=_string_value(payload.get(APPROVAL_DRAFT_PURPOSE_INPUT_ID)),
    )


def _amount_minor_from_input(value: object) -> int | None:
    text = _string_value(value)
    if text is None:
        return None
    normalized = text.replace(",", "").replace(" ", "")
    if normalized.upper().startswith("EUR"):
        normalized = normalized[3:].strip()
    try:
        decimal_value = Decimal(normalized)
    except (InvalidOperation, ValueError):
        return None
    if decimal_value <= 0:
        return None
    return int((decimal_value * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _string_value(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _int_value(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip():
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None
