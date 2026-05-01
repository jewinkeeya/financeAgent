# Ingestion Result Summary Fragment

## ocr.result_summary PASS
供应商：{{vendor}}；凭证日期：{{invoice_date}}；TTC：{{amount_ttc}} {{currency}}。凭证 OCR 结果可作为审批卡的已识别证据展示；这不是审批提交结果，也不代表已进入 PRD09。

## ocr.result_summary WARN
{{vendor}} {{invoice_date}} 的发票解析结果包含以下风险：
{{warnings}}
请人工确认上述字段后再用于下游处理。

## ocr.result_summary FAIL
发票解析未通过校验，原因如下：
{{failure_reasons}}
未生成业务结果，需要重新上传 / 修正后重试。

## bank_statement.result_summary PASS
已识别该银行流水（{{period_start}} 至 {{period_end}}），共 {{row_count}} 笔交易，支出合计 {{total_debit}}，收入合计 {{total_credit}}。{{prd09_status_text}} 当前结果仅供复核，不作为最终财务结论。

## bank_statement.result_summary WARN
银行流水 {{period_start}} 至 {{period_end}} 的解析结果包含以下风险：
{{warnings}}
请人工确认上述交易行和金额后再用于下游处理。

## bank_statement.result_summary FAIL
银行流水解析未通过校验，原因如下：
{{failure_reasons}}
未生成业务结果，需要重新上传 / 修正后重试。
