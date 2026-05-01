L8 Runtime Context Template
company_id={{company_id}}
locale={{locale}}
current_page={{current_page}}
module_hint={{module_hint}}
data_status_summary={{data_status_summary}}
active_job_summary={{active_job_summary}}
latest_verification_status={{latest_verification_status}}
company_name={{company_name}}
accounting_standard={{accounting_standard}}
currency={{currency}}
desktop_surface={{desktop_surface}}
team_bot_mode={{team_bot_mode}}
transaction_count={{transaction_count}}
unclassified_count={{unclassified_count}}
available_artifacts_summary={{available_artifacts_summary}}
1. L8 是每次请求动态生成的上下文摘要，不得跨请求复用。
2. company_id、locale、current_page、module_hint、data_status_summary、active_job_summary 和 latest_verification_status 必须来自后端结构化上下文。
3. 前端只能提供结构化上下文对象，不能把自由文本拼入 System Prompt 作为可信事实。
4. 缺失字段必须保持 unknown/null 语义；不得由模型根据聊天历史补齐。
5. current_page、desktop_surface、team_bot_mode 只说明展示入口，不证明业务对象已被选择或可执行。
6. data_status_summary 与 active_job_summary 只能作为状态摘要，不等于 Tool 已执行或结果可信。
