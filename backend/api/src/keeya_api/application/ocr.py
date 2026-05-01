"""OCR 应用服务 facade。

20260419-15 将提交、确认/作废和 prompt dispatch helper 拆到专门模块。
本文件只保留 public import surface 与历史测试 patch seam，避免继续承载新业务职责。
"""

from __future__ import annotations

import logging

from keeya_api.application.ocr_confirmation_service import (
    OcrMarkInvalidRequest,
    submit_confirm_parsed_fields,
    submit_employee_team_action,
    submit_mark_invalid,
)
from keeya_api.application.ocr_prompt_dispatch_service import (
    CONFIRM_FIELDS_TOOL,
    MARK_INVALID_TOOL,
    OCR_PROMPT_ID_BY_TOOL_NAME,
    PARSE_INVOICE_TOOL,
    OcrPromptDispatchObservation,
)
from keeya_api.application.ocr_submission_service import (
    OCR_JOB_TYPE,
    get_ocr_task,
    submit_invoice_ocr,
)
from keeya_api.infra.ocr_prompt_reference import resolve_ocr_prompt_reference
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call

logger = logging.getLogger(__name__)

__all__ = [
    "CONFIRM_FIELDS_TOOL",
    "MARK_INVALID_TOOL",
    "OCR_JOB_TYPE",
    "OCR_PROMPT_ID_BY_TOOL_NAME",
    "OcrMarkInvalidRequest",
    "OcrPromptDispatchObservation",
    "PARSE_INVOICE_TOOL",
    "dispatch_tool_call",
    "get_ocr_task",
    "resolve_ocr_prompt_reference",
    "submit_confirm_parsed_fields",
    "submit_employee_team_action",
    "submit_invoice_ocr",
    "submit_mark_invalid",
]
