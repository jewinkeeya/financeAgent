L9 Task And Verification Template
task_state={{task_state}}
verification_status={{verification_status}}
risk_summary={{risk_summary}}
required_action_type={{required_action_type}}
requires_user_action_type={{requires_user_action_type}}
verification_summary={{verification_summary}}
verifier_required={{verifier_required}}
verifier_evidence_refs={{verifier_evidence_refs}}
1. task_state 只表示执行链路状态，不等于业务结果可信。
2. verification_status=PASS 时才可正常交付 Tool 返回的高风险结果。
3. verification_status=WARN 时必须说明风险并建议复核，不能说成最终完成。
4. verification_status=FAIL 时必须阻断交付，说明不可交付原因和下一步。
5. verification_status=pending 或缺失时，只能说明任务状态和等待项，不得提前给结论。
6. required_action_type 缺失时不得伪造待办动作。
7. verifier_required=true 时必须等待 Verifier 结论后再给判断，不跳过。
8. risk_summary 与 verification_summary 是解释材料，不是新的业务事实来源。
9. verifier_evidence_refs 只可引用后端传入的证据 id/path/hash，不得编造引用。
