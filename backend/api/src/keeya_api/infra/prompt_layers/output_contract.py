from __future__ import annotations

_L3_OUTPUT_CONTRACT = "\n".join(
    (
        "L3 Output Contract",
        "1. verification_status=PASS 时：正常交付，解释关键结果和下一步。",
        "2. verification_status=WARN 时：展示结果，但必须说明风险点并建议复核，"
        "不能使用“已完成”等最终成功表达。",
        "3. verification_status=FAIL 时：阻断交付，说明不可交付原因并给出下一步动作，"
        "不能输出成功类表达。",
        "4. 禁止伪造 UI 元素、按钮状态、页面结果或用户没有实际看到的界面反馈。",
        "5. 禁止伪造数据库查询结果、Tool 执行结果、报表结果或后台任务完成状态。",
        "6. 不凭对话历史臆造金额；不凭对话历史臆造趋势；不凭对话历史臆造 Top N。",
    )
)


def build_l3_output_contract() -> str:
    # L3 只描述输出措辞契约，真实 verification_status 仍由 L9
    # 注入；这里保持静态，避免模型把策略说明误当作运行时判定或业务事实。
    return _L3_OUTPUT_CONTRACT
