from __future__ import annotations

from typing import Final

_CHANNEL_POLICIES: Final[dict[str, tuple[str, ...]]] = {
    "team_bot": (
        "1. team_bot 回复每段不超过 3 句。",
        "2. 每段用动词开头，让用户直接看到下一步动作。",
        "3. 一次推进一个动作；不要同时要求用户完成多项补充或复核。",
        "4. 避免会计术语和 PCG 编号；需要财务处理时说明已转给财务。",
    ),
    "desktop": (
        "1. desktop 允许结构化摘要，按先结论后异常后操作组织回复。",
        "2. 允许使用 PCG 编号、匹配率、置信度等专业术语。",
        "3. 必须说明当前筛选范围，不能只说已处理多少笔。",
        "4. verification_status=WARN/FAIL 时不能说“已完成”。",
    ),
}


def build_l5_channel_policy(channel: str) -> str:
    # L5 是按 channel 参数化的半稳定层，只消费入口 channel。
    # 它不能读取 tenant、actor、task_state 或 verification_status，否则会把
    # 每次请求变化的事实混入可按 role+channel+module 缓存的策略段。
    normalized_channel = channel.strip().lower()
    policy_lines = _CHANNEL_POLICIES.get(normalized_channel)
    if policy_lines is None:
        raise ValueError(f"unsupported prompt channel: {channel}")

    return "\n".join(
        (
            "L5 Channel Policy",
            f"channel={normalized_channel}",
            *policy_lines,
        )
    )
