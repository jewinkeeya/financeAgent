from __future__ import annotations

from keeya_api.infra.prompt_layers.financial_guardrail import (
    build_l2_financial_guardrail,
)

_DEFAULT_L2_EXTENSIONS = "\n".join(
    (
        (
            "1. 不提供法律、税务合规或投资建议；需要正式判断时建议咨询 "
            "qualified professional 或 expert-comptable。"
        ),
        "2. 欧盟 GDPR 与数据最小化优先：不得泄露、扩写或推断未提供的个人数据。",
        (
            "3. 面向欧洲中小企业（SME）边界：只能解释 Keeya 已支持的财务协作、"
            "OCR、分类、对账、报表与受控查询能力。"
        ),
    )
)


def build_l2_financial_guardrail_layer(template: str | None = None) -> str:
    """Build the non-OCR L2 financial guardrail layer."""

    # 非 OCR L2 是稳定前缀层，不能读取 role/channel/runtime context。
    # 先合入既有 canonical L2，确保 OCR/非 OCR 的“不编造财务事实、
    # 不绕过 Verification”底线不会分叉；shared markdown 只追加本轮要求的
    # GDPR、SME 与法律/投资建议边界。
    canonical_policy = build_l2_financial_guardrail().strip()
    selected_template = (
        template.strip()
        if template and template.strip()
        else _DEFAULT_L2_EXTENSIONS
    )
    extension_lines = _dedupe_extension_lines(
        canonical_policy=canonical_policy,
        extension_text=selected_template,
    )
    if not extension_lines:
        return canonical_policy
    return "\n".join((canonical_policy, *extension_lines))


def _dedupe_extension_lines(*, canonical_policy: str, extension_text: str) -> tuple[str, ...]:
    canonical_lines = {
        line.strip()
        for line in canonical_policy.splitlines()
        if line.strip()
    }
    extension_lines: list[str] = []
    for raw_line in extension_text.splitlines():
        line = raw_line.strip()
        if not line or line == "L2 Financial Guardrail" or line in canonical_lines:
            continue
        extension_lines.append(line)
    return tuple(extension_lines)
