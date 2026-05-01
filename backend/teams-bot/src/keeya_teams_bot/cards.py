from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Literal

from keeya_teams_bot.approval_card_i18n import (
    approval_card_copy,
    resolve_approval_card_locale,
)
from keeya_teams_bot.approval_draft_card_payload import (
    APPROVAL_DRAFT_AMOUNT_INPUT_ID,
    APPROVAL_DRAFT_PURPOSE_INPUT_ID,
)

_SUBMITTED_APPROVAL_STATUSES = frozenset(
    {
        "pending_department_head",
        "pending_finance",
        "pending_owner",
    }
)
"""AI 编辑注释：
Teams 审批草稿卡在提交成功后会切到“只读状态卡 + 查看详情”的展示语义。
这里把“已经离开 draft、正式进入审批流但尚未出最终结果”的状态集中列出来，
避免不同 helper 各自维护一份白名单而漏掉 `pending_department_head` 这类真实节点，
再次出现“按钮已是详情态，但 badge 仍显示待提交”的分叉。
"""


def build_notification_card(title: str, deeplink_url: str) -> dict[str, str]:
    return {
        "title": title,
        "deeplink_url": deeplink_url,
        "type": "notification",
    }


def build_approval_submit_adaptive_card(
    *,
    applicant_display_name: str | None,
    approval_submit_card: Mapping[str, object],
    approval_url: str,
    tasks_url: str | None,
    save_action_data: Mapping[str, object] | None,
    refresh_action_data: Mapping[str, object] | None,
    submit_action_data: Mapping[str, object] | None,
) -> dict[str, object]:
    """把审批草稿 payload 转成 Teams Adaptive Card。

    中文说明：
    Web/Main Chat 已经把审批草稿收口成 `approval_submit_card`。Teams 端不能再
    重新推导业务状态，只能把这个受控 payload 映射成 Adaptive Card 展示层，
    否则会让 Teams 和 Web 的审批语义再次分叉。
    """

    ticket_type = _string_or_none(approval_submit_card.get("ticket_type")) or "unknown"
    purpose_description = _string_or_none(approval_submit_card.get("purpose_description")) or "—"
    ticket_status = _string_or_none(approval_submit_card.get("status")) or "draft"
    evidence_rows = _mapping_list(approval_submit_card.get("evidence_rows"))
    currency_text = _string_or_none(approval_submit_card.get("currency")) or "EUR"
    locale = resolve_approval_card_locale(approval_submit_card.get("locale"))
    copy = approval_card_copy(locale)
    is_draft_editable = ticket_status == "draft"
    body: list[dict[str, object]] = [
        {
            "type": "ColumnSet",
            "columns": [
                {
                    "type": "Column",
                    "width": "stretch",
                    "items": [
                        {
                            "type": "TextBlock",
                            "text": _approval_ticket_title(ticket_type, copy=copy),
                            "size": "Large",
                            "weight": "Bolder",
                            "wrap": True,
                            "style": "heading",
                        },
                    ],
                },
                {
                    "type": "Column",
                    "width": "auto",
                    "items": [
                        _approval_status_text(
                            status=ticket_status,
                            evidence_rows=evidence_rows,
                            copy=copy,
                        )
                    ],
                },
            ],
        },
        {
            "type": "TextBlock",
            "text": _approval_intro_text(
                status=ticket_status,
                ticket_type=ticket_type,
                evidence_rows=evidence_rows,
                copy=copy,
            ),
            "wrap": True,
            # 中文注释：
            # 用户要求顶部状态与标题只占第一行，说明文案改成下一行全宽展示，
            # 这样右侧状态不再把说明区域切成窄列，也更接近 Teams 窄宽度下的阅读顺序。
            "spacing": "Medium",
        },
        {
            "type": "ColumnSet",
            "spacing": "Large",
            "columns": [
                {
                    "type": "Column",
                    "width": "stretch",
                    "items": [
                        {
                            "type": "TextBlock",
                            "text": copy["label_applicant"],
                            "weight": "Bolder",
                            "spacing": "None",
                            "wrap": True,
                            "color": "Accent",
                        },
                        _value_container(
                            applicant_display_name or "—",
                            style="emphasis",
                            min_height="40px",
                            vertical_alignment="Center",
                        ),
                    ],
                },
                {
                    "type": "Column",
                    "width": "stretch",
                    "items": [
                        {
                            "type": "TextBlock",
                            # 中文注释：
                            # 用户明确要求把币种放到金额标题里，而不是放在输入框左侧再挤占
                            # 可编辑区域。这样 Teams 受限宽度下，申请人与金额两列更容易对齐。
                            "text": copy["label_amount"].format(currency=currency_text),
                            "weight": "Bolder",
                            "spacing": "None",
                            "wrap": True,
                            "color": "Accent",
                        },
                        _approval_amount_container(
                            amount_minor=approval_submit_card.get("amount_minor"),
                            editable=is_draft_editable,
                        ),
                    ],
                },
            ],
        },
        {
            "type": "TextBlock",
            "text": copy["label_purpose"],
            "weight": "Bolder",
            "spacing": "Large",
        },
        _approval_purpose_container(
            purpose_description=purpose_description,
            editable=is_draft_editable,
        ),
        {
            "type": "TextBlock",
            "text": copy["label_evidence"],
            "weight": "Bolder",
            "spacing": "Large",
        },
    ]
    for row in evidence_rows:
        body.append(_approval_evidence_container(row, copy=copy))

    actions = _approval_actions(
        ticket_status=ticket_status,
        approval_submit_card=approval_submit_card,
        approval_url=approval_url,
        tasks_url=tasks_url,
        save_action_data=save_action_data,
        refresh_action_data=refresh_action_data,
        submit_action_data=submit_action_data,
        copy=copy,
    )

    return {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        # 中文注释：
        # 本轮按用户要求把 Teams 审批卡 schema 版本提升到 `1.6`，用于验证
        # 当前新版 Teams host 是否会对宽度与移动端排版采用不同渲染路径。
        # 这里暂不同时改动卡片结构，避免把“版本差异”和“布局差异”混在一起，方便
        # 后续直接比较同一份 payload 在 `1.4` 与 `1.6` 下的实际显示效果。
        "version": "1.6",
        # 中文注释：
        # Teams host 目前只支持有限的卡片宽度控制；微软文档给出的正式枚举值是
        # `Full`。这里显式使用官方大小写，避免聊天宿主把小写 `full` 当成未知值后
        # 回退到默认窄卡宽度，导致审批卡没有铺满可用消息宽度。
        "msteams": {"width": "Full"},
        "body": body,
        "actions": actions,
    }


def _approval_actions(
    *,
    ticket_status: str,
    approval_submit_card: Mapping[str, object],
    approval_url: str,
    tasks_url: str | None,
    save_action_data: Mapping[str, object] | None,
    refresh_action_data: Mapping[str, object] | None,
    submit_action_data: Mapping[str, object] | None,
    copy: Mapping[str, str],
) -> list[dict[str, object]]:
    submit_action = _mapping(approval_submit_card.get("submit_action")) or {}
    submit_enabled = bool(submit_action.get("enabled")) and ticket_status == "draft"
    actions: list[dict[str, object]] = []
    if ticket_status == "draft":
        # 中文注释：
        # Teams 里的审批草稿卡被重新定义为“状态卡 + 最终提交入口”，不再承担
        # 桌面端那种可反复保存的草稿编辑器职责。这里即便仍然保留
        # `save_action_data` 形参，也明确忽略它，避免旧调用方误把“保存草稿”
        # 动作重新渲染回卡面。
        if submit_enabled and submit_action_data is not None:
            actions.append(
                {
                    "type": "Action.Submit",
                    "title": copy["action_submit"],
                    "data": dict(submit_action_data),
                }
            )
        # 中文注释：
        # 用户明确要求 Teams 端增加一个“丢弃本地未保存编辑并回到服务端最新审批单”
        # 的入口。这里把刷新保留在草稿态，并与提交拆成独立动作，避免用户误以为
        # 点击刷新也会推进审批状态机。
        if refresh_action_data is not None:
            actions.append(
                {
                    "type": "Action.Submit",
                    "title": copy["action_refresh"],
                    "data": dict(refresh_action_data),
                }
            )
        return actions
    actions.append(
        {
            "type": "Action.OpenUrl",
            "title": copy["action_view_detail"],
            "url": approval_url,
        }
    )
    if refresh_action_data is not None:
        # 中文注释：
        # 用户希望提交后的审批卡仍然能主动向后端拉一次 canonical detail。
        # 这里把“刷新审批单”保留在非 closed 的只读状态卡上，让申请人即使没有等到
        # 后台主动推送，也能手动把 `pending_* / approved / rejected / supplement`
        # 等最新状态同步回同一张 Teams 卡，而不是只能跳详情页自行判断。
        actions.append(
            {
                "type": "Action.Submit",
                "title": copy["action_refresh"],
                "data": dict(refresh_action_data),
            }
        )
    if not actions and tasks_url:
        actions.append(
            {
                "type": "Action.OpenUrl",
                "title": copy["action_open_tasks"],
                "url": tasks_url,
            }
        )
    return actions


def build_teams_action_error_card(
    *,
    reason_code: str,
    title: str,
    body: str,
    details: dict[str, object] | None = None,
) -> dict[str, object]:
    """构造 Teams 动作失败卡片，且只暴露可审计的结构化错误。

    中文说明：
    callback 失败路径不能把 raw action token、secret、用户提交的原始 payload
    或权限声明回显给 Teams。这里的 details 只承载调用方显式传入的安全字段，
    例如缺失字段列表或 safe_action_token_id；调用方不得传入原始 token。
    """

    card: dict[str, object] = {
        "type": "teams_action_error",
        "title": title,
        "body": body,
        "reason_code": reason_code,
    }
    if details is not None:
        card["details"] = details
    return card


def build_teams_action_handoff_card(
    *,
    reason_code: str,
    action_type: str,
    title: str,
    body: str,
) -> dict[str, object]:
    """构造需要回到桌面端处理的 Teams 动作卡片。

    中文说明：
    OCR 字段确认、分类人工修正、报表 finalize 等正式财务动作需要完整
    桌面端上下文和后端 action-token consumer。本轮 Teams facade 只返回
    handoff 指引，不在 Bot 侧推进业务状态。
    """

    return {
        "type": "teams_action_handoff",
        "title": title,
        "body": body,
        "reason_code": reason_code,
        "action_type": action_type,
    }


def build_teams_action_unsupported_card(
    *,
    reason_code: str,
    action_type: str,
    title: str,
    body: str,
) -> dict[str, object]:
    """构造本轮不支持的正式动作卡片。

    中文说明：
    owner approval 等动作虽然未来可能出现在 Teams，但本任务明确不推进
    approval 业务状态。返回 unsupported 能让调用方 fail closed，并避免
    用户误以为审批已经完成。
    """

    return {
        "type": "teams_action_unsupported",
        "title": title,
        "body": body,
        "reason_code": reason_code,
        "action_type": action_type,
    }


OcrTaskCardState = Literal[
    "confirm_fields",
    "upload_missing_file",
    "finance_handoff",
    "expired",
    "superseded",
]


def build_ocr_task_card(
    *,
    task_code: str,
    task_state: OcrTaskCardState,
    deeplink_url: str,
    latest_deeplink_url: str | None = None,
) -> dict[str, str]:
    target_url = latest_deeplink_url or deeplink_url

    if task_state == "confirm_fields":
        return {
            "title": f"{task_code} needs your confirmation",
            "body": (
                "Review the OCR summary in Teams. You can confirm it or mark it incorrect, "
                "but only finance can edit fields."
            ),
            "button_label": "Open task",
            "deeplink_url": deeplink_url,
            "state": task_state,
            "type": "ocr_task",
        }

    if task_state == "upload_missing_file":
        return {
            "title": f"{task_code} needs a clearer file",
            "body": (
                "Upload the missing or clearer file from Teams so OCR can create a fresh version "
                "for finance review."
            ),
            "button_label": "Open task",
            "deeplink_url": deeplink_url,
            "state": task_state,
            "type": "ocr_task",
        }

    if task_state == "finance_handoff":
        return {
            "title": f"{task_code} is with finance",
            "body": (
                "Your incorrect feedback was recorded and finance is correcting the OCR fields "
                "in desktop. Track the next update in Personal Tab."
            ),
            "button_label": "View status",
            "deeplink_url": deeplink_url,
            "state": task_state,
            "type": "ocr_task",
        }

    if task_state == "superseded":
        return {
            "title": f"{task_code} was updated",
            "body": (
                "This action card is no longer current. Open the latest version in Personal Tab "
                "before you continue."
            ),
            "button_label": "Open latest task",
            "deeplink_url": target_url,
            "state": task_state,
            "type": "ocr_task",
        }

    return {
        "title": f"{task_code} expired",
        "body": (
            "This action is no longer active. Open the latest Personal Tab task before you "
            "upload or confirm anything else."
        ),
        "button_label": "Open latest task",
        "deeplink_url": target_url,
        "state": task_state,
        "type": "ocr_task",
    }


def _value_container(
    value: str,
    *,
    style: str = "emphasis",
    min_height: str | None = None,
    vertical_alignment: str | None = None,
) -> dict[str, object]:
    container: dict[str, object] = {
        "type": "Container",
        "style": style,
        "items": [
            {
                "type": "TextBlock",
                "text": value,
                "wrap": True,
                "weight": "Bolder",
                "size": "Medium",
            }
        ],
    }
    if min_height is not None:
        container["minHeight"] = min_height
    if vertical_alignment is not None:
        container["verticalContentAlignment"] = vertical_alignment
    return container


def _approval_ticket_title(ticket_type: str, *, copy: Mapping[str, str]) -> str:
    if ticket_type in {"expense", "expense_claim"}:
        return copy["ticket_title_expense"]
    if ticket_type in {"external_service_purchase", "service_purchase_request"}:
        return copy["ticket_title_service_purchase"]
    if _is_collection_ticket_type(ticket_type):
        return copy["ticket_title_collection"]
    return copy["ticket_title_generic"]


def _approval_status_badge_text(
    *,
    status: str,
    evidence_rows: Sequence[Mapping[str, object]],
    copy: Mapping[str, str],
) -> str:
    if status == "draft":
        return copy["status_draft"]
    if status in _SUBMITTED_APPROVAL_STATUSES:
        return copy["status_submitted"]
    if status == "pending_supplemental":
        return copy["status_pending_supplemental"]
    if status == "approved":
        return copy["status_approved"]
    if status == "rejected":
        return copy["status_rejected"]
    if status == "closed":
        return copy["status_closed"]
    return copy["status_draft"]


def _approval_status_badge_color(
    *,
    status: str,
    evidence_rows: Sequence[Mapping[str, object]],
) -> str:
    if status == "draft":
        return "Warning"
    if status in _SUBMITTED_APPROVAL_STATUSES:
        return "Good"
    if status == "pending_supplemental":
        return "Warning"
    if status in {"rejected", "closed"}:
        return "Attention"
    if status == "approved":
        return "Good"
    return "Good"


def _approval_intro_text(
    *,
    status: str,
    ticket_type: str,
    evidence_rows: Sequence[Mapping[str, object]],
    copy: Mapping[str, str],
) -> str:
    if status in _SUBMITTED_APPROVAL_STATUSES:
        return copy["intro_submitted"]
    if status == "pending_supplemental":
        return copy["intro_pending_supplemental"]
    if status == "approved":
        return copy["intro_approved"]
    if status == "rejected":
        return copy["intro_rejected"]
    if status == "closed":
        return copy["intro_closed"]
    # 中文注释：
    # 按 PRD，draft 顶部说明应表达“用户现在需要确认什么”，而不是把凭证状态升级成
    # 顶部警报文案。具体哪一行是处理中 / 需核实 / 提示，交给下方凭证结果列表承接。
    if ticket_type in {"expense", "expense_claim"}:
        return copy["intro_expense_draft"]
    if ticket_type in {"external_service_purchase", "service_purchase_request"}:
        return copy["intro_service_draft"]
    if _is_collection_ticket_type(ticket_type):
        return copy["intro_collection_draft"]
    return copy["intro_generic_draft"]


def _is_collection_ticket_type(ticket_type: str) -> bool:
    """判断 Teams 展示层是否应按回款审批渲染。

    中文说明：
    `customer_collection` 是后端正式枚举，`collection_followup` / `collection`
    是历史原型和旧 payload 中可能出现的展示键。这里统一只做展示归一，
    不引入旧数据读取分支，也不改变审批提交、状态流转或 action token 语义。
    """

    return ticket_type in {"customer_collection", "collection_followup", "collection"}


def _approval_dominant_state(evidence_rows: Sequence[Mapping[str, object]]) -> str:
    card_statuses = [
        _string_or_none(row.get("card_status")) or _string_or_none(row.get("display_status")) or ""
        for row in evidence_rows
    ]
    if any(status == "processing" or status == "处理中" for status in card_statuses):
        return "processing"
    if any(status == "needs_review" or status == "需核实" for status in card_statuses):
        return "needs_review"
    if any(status == "hint" or status == "提示" for status in card_statuses):
        return "hint"
    return "ready"


def _approval_amount_text(*, amount_minor: object) -> str:
    amount_value = _decimal_amount_minor(amount_minor)
    if amount_value is None:
        return "0.00"
    return str(amount_value.quantize(Decimal("0.01")))


def _approval_amount_display(*, amount_minor: object) -> str:
    amount_value = _decimal_amount_minor(amount_minor)
    if amount_value is None:
        return ""
    return str(amount_value.quantize(Decimal("0.01")))


def _approval_amount_container(
    *,
    amount_minor: object,
    editable: bool,
) -> dict[str, object]:
    if editable:
        return {
            "type": "Container",
            "minHeight": "50px",
            "verticalContentAlignment": "Center",
            "items": [
                {
                    "type": "Input.Text",
                    "id": APPROVAL_DRAFT_AMOUNT_INPUT_ID,
                    "value": _approval_amount_display(amount_minor=amount_minor),
                    "placeholder": "0.00",
                    "height": "stretch",
                }
            ],
        }
    return _value_container(
        _approval_amount_text(amount_minor=amount_minor),
        # 中文注释：
        # Teams 已提交态里，金额块应该和申请人块保持同一只读视觉语义；
        # 否则同一行会出现一边是灰底强调框、一边是普通白底文本框的错位感。
        # 这里直接复用申请人字段的容器参数，避免不同 host 对默认容器高度/底色解释不一致。
        style="emphasis",
        min_height="40px",
        vertical_alignment="Center",
    )


def _approval_purpose_container(
    *,
    purpose_description: str,
    editable: bool,
) -> dict[str, object]:
    if editable:
        return {
            "type": "Container",
            "items": [
                {
                    "type": "Input.Text",
                    "id": APPROVAL_DRAFT_PURPOSE_INPUT_ID,
                    "value": purpose_description,
                    "isMultiline": True,
                }
            ],
        }
    return _value_container(purpose_description)


def _decimal_amount_minor(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value) / Decimal(100)
    if isinstance(value, float):
        return Decimal(str(value)) / Decimal(100)
    if isinstance(value, str) and value.strip():
        try:
            return Decimal(value.strip()) / Decimal(100)
        except Exception:
            return None
    return None


def _approval_evidence_container(
    row: Mapping[str, object],
    *,
    copy: Mapping[str, str],
) -> dict[str, object]:
    source_name = _string_or_none(row.get("source_name")) or copy["fallback_source_name"]
    file_type_text = _approval_evidence_file_type_text(row, source_name=source_name)
    amount_text = _approval_evidence_amount_display_text(row, copy=copy)
    date_text = _approval_evidence_date_display_text(row, copy=copy)
    status_text = _string_or_none(row.get("display_status")) or copy["fallback_processing"]
    severity = _string_or_none(row.get("severity")) or "warning"
    evidence_columns: list[dict[str, object]] = [
        {
            "type": "Column",
            "width": "72px",
            "targetWidth": "atLeast:standard",
            "items": [
                {
                    "type": "Container",
                    # 中文注释：
                    # 用户补充要求 Teams 在 standard 及以上宽度恢复文件类型图标。
                    # 这里继续保留固定宽度徽章，但按最新反馈把宽高再放大一档，并把文字改成
                    # 深色中号，尽量避免 host 把 `PDF` 这类短文件类型压成 `P...`。
                    # 同时仍只展示文件类型，不把商户/类型重新带回主信息列；通过 targetWidth
                    # 让窄宽度 host 自动收起，避免再次挤坏金额和状态。
                    "style": "accent",
                    "minHeight": "52px",
                    "verticalContentAlignment": "Center",
                    "items": [
                        {
                            "type": "TextBlock",
                            "text": file_type_text,
                            "horizontalAlignment": "Center",
                            "wrap": False,
                            "weight": "Bolder",
                            "color": "Dark",
                            "size": "Medium",
                        }
                    ],
                }
            ],
        },
        {
            "type": "Column",
            "width": "stretch",
            "items": [
                {
                    "type": "TextBlock",
                    "text": source_name,
                    "weight": "Bolder",
                    "wrap": True,
                    # 中文注释：
                    # 文件类型图标恢复后，文件名列继续承担主信息展示，并保持 stretch。
                    # 这样 standard+ 宽度下图标、文件名、金额日期、状态仍按同一行扫描，
                    # 窄宽度下图标自动隐藏时，文件名也能无缝接管被释放出来的空间。
                    "maxLines": 2,
                    "size": "Medium",
                }
            ],
        },
        {
            "type": "Column",
            "width": "auto",
            "items": [
                {
                    "type": "TextBlock",
                    # 中文注释：
                    # Teams 凭证行现在和 Main Chat 一样，只保留“金额在上、日期在下”两行。
                    # 不再展示商户/类型，避免聊天卡片横向信息过载；金额和日期仍只读后端字段，
                    # 不做前端拼接推断，保证这次改动只是展示裁剪，不改变 evidence 真相源。
                    "text": amount_text,
                    "wrap": True,
                    "weight": "Bolder",
                },
                {
                    "type": "TextBlock",
                    "text": date_text,
                    "wrap": True,
                    "spacing": "Small",
                }
            ],
        },
        {
            "type": "Column",
            "width": "auto",
            "items": [
                _status_pill(text=status_text, severity=severity),
            ],
        },
    ]
    return {
        "type": "Container",
        "style": "emphasis",
        "spacing": "Medium",
        "separator": True,
        "items": [
            {
                "type": "ColumnSet",
                "columns": evidence_columns,
            }
        ],
    }


def _mapping_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    output: list[dict[str, object]] = []
    for item in value:
        if isinstance(item, Mapping):
            output.append({str(key): entry for key, entry in item.items()})
    return output


def _mapping(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        return {str(key): entry for key, entry in value.items()}
    return None


def _status_pill(*, text: str, severity: str = "default") -> dict[str, object]:
    return {
        "type": "Container",
        "style": _status_pill_style(severity),
        "minHeight": "32px",
        "verticalContentAlignment": "Center",
        "items": [
            {
                "type": "TextBlock",
                "text": text,
                "weight": "Bolder",
                "wrap": True,
                "color": _status_pill_text_color(severity),
            }
        ],
    }


def _approval_status_text(
    *,
    status: str,
    evidence_rows: Sequence[Mapping[str, object]],
    copy: Mapping[str, str],
) -> dict[str, object]:
    return {
        "type": "TextBlock",
        # 中文注释：
        # 顶部审批状态改成和标题同一行的纯文字标签，不再使用 badge 容器背景，
        # 避免在 Teams 移动端形成一块突兀的浅色方块，同时仍保留状态颜色作为视觉锚点。
        "text": _approval_status_badge_text(
            status=status,
            evidence_rows=evidence_rows,
            copy=copy,
        ),
        "color": _approval_status_badge_color(status=status, evidence_rows=evidence_rows),
        "weight": "Bolder",
        "wrap": True,
        "horizontalAlignment": "Right",
    }


def _status_pill_style(severity: str) -> str:
    if severity == "success":
        return "good"
    if severity == "warning":
        return "warning"
    if severity == "error":
        return "attention"
    if severity == "accent":
        return "accent"
    return "emphasis"


def _status_pill_text_color(severity: str) -> str:
    if severity == "accent":
        return "Light"
    if severity == "warning":
        return "Warning"
    if severity == "success":
        return "Good"
    if severity == "error":
        return "Attention"
    return "Default"


def _approval_evidence_amount_text(row: Mapping[str, object]) -> str | None:
    amount_value = row.get("amount_ttc")
    currency_text = _string_or_none(row.get("currency"))
    if amount_value is None:
        return None
    amount_text = _string_or_none(amount_value)
    if amount_text is None:
        return None
    if currency_text is None:
        return amount_text
    return f"{amount_text} {currency_text}"


def _approval_evidence_file_type_text(
    row: Mapping[str, object],
    *,
    source_name: str,
) -> str:
    # 中文注释：Teams 图标块优先读取后端显式 file_type；若没有，只按文件名后缀做
    # 最小展示兜底。这里不从 OCR 字段、聊天文本或审批类型推导文件类型，避免展示层
    # 借机引入新的业务推断。
    explicit_type = _string_or_none(row.get("file_type")) or _string_or_none(row.get("fileType"))
    if explicit_type is not None:
        return explicit_type.upper()
    dot_index = source_name.rfind(".")
    if dot_index >= 0 and dot_index + 1 < len(source_name):
        return source_name[dot_index + 1 :].upper()
    return "FILE"

def _approval_evidence_amount_display_text(
    row: Mapping[str, object],
    *,
    copy: Mapping[str, str],
) -> str:
    return _approval_evidence_amount_text(row) or copy["fallback_missing_value"]


def _approval_evidence_date_display_text(
    row: Mapping[str, object],
    *,
    copy: Mapping[str, str],
) -> str:
    return _string_or_none(row.get("invoice_date")) or copy["fallback_missing_value"]


def _string_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
