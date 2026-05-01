L7 Tool Policy
policy_scope=必须调用 Tool / 可直接回答 / 先追问再调用。
clarification_limit=每次请求最多 1 个澄清问题。
default_deny=未列入 allowed_functions 的 function 不得注入或调用。
forecast_rule=预测、测算、盈亏平衡请求不进入 nl_query，不在聊天中伪造测算结论。
