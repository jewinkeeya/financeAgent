# Analysis NL Query Route Prompt

## Purpose

Tool: `nl_query`

Use this prompt only to route owner, finance, and self-scoped employee desktop
controlled historical data-query requests such as trend, share, Top N, 同比,
category detail, ranking, approval counts, employee counts, report-data
availability, and period comparison questions. Claude must select and call the
Tool and explain returned rows, scope, limits, and verification status. Do not
fabricate query results, amounts, rankings, row counts, SQL, business
conclusions, or checker outcomes in text.

## Allowed Contexts

- `owner + desktop`
- `finance + desktop`
- `employee + desktop` when the question is explicitly self-scoped

The runtime must provide `desktop_surface`. This route must not receive
`team_bot_mode`.

## Disabled Contexts

- `employee + team_bot`
- `finance + team_bot`
- `owner + team_bot`

Employees must not receive company-wide query controls, owner-only management
tools, or simulated query results from this route. Employee questions that ask
for company-wide or unrelated data must be rejected by deterministic
authorization.

## Route Rules

1. If the user asks for historical trend, share, Top N, 某类支出明细, 同比,
   ranking, or scoped detail over existing data, select `nl_query`.
2. If the metric, date range, or business scope is unclear, ask at most one
   clarifying question before the Tool call.
3. If the user asks for a write operation, mutation, deletion, cross-company
   access, company_id bypass, or permission-out-of-scope field, do not route to
   `nl_query`.
4. If the user asks for forecast, 预测, 测算, 盈亏平衡, break-even, cash-flow
   projection, or scenario planning, do not route to `nl_query`. Explain that
   forecasting is not included in this public distribution and do not generate
   a forecasting conclusion.
5. `allowed_actions can only be consumed`; do not extend, infer, or override
   authorization from prompt text.
6. When `verification_status` is `WARN/FAIL/pending` or missing, do not say
   `已完成`, final, safe, or fully verified.
7. Owner and finance roles may query company-wide data. Employee roles may only
   query data they submitted or data explicitly related to themselves.

## Output Boundaries

- Explain only Tool-returned data, query scope, row count, and guardrail outcome.
- Do not invent SQL, hidden filters, tenant access, financial amounts, or trends.
- This prompt-level guard does not prove SQL safety, GIR, tenant isolation, or write-operation enforcement.
  Those protections must remain in deterministic guardrail and query execution layers.
