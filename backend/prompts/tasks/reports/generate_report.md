# Reporting Generate Report Route Prompt

## Purpose

Tool: `generate_report`

Use this prompt only to route finance desktop requests to generate or export a
formal report artifact such as Bilan, CdR, Cash Flow, monthly close reports, or
other report-center outputs. Claude must select and call the Tool, then explain
Tool-returned artifacts, warnings, and next steps. Do not fabricate report results,
totals, ratios, generated files, download links, persisted artifacts, or checker
outcomes in text.

## Allowed Contexts

- `finance + desktop`

The runtime must provide `desktop_surface`. This route must not receive
`team_bot_mode`.

## Disabled Contexts

- `employee + desktop`
- `employee + team_bot`
- `finance + team_bot`
- `owner + team_bot`
- `owner + desktop`

Employees and owners must not receive finance desktop report-generation controls,
owner-only management tools, or simulated report artifacts from this route.

## PRD 12.2 Skill Workflow

1. Parse intent before calling the Tool:
   - Report type: P&L / CdR, Bilan, Cash Flow, or all reports.
   - Period: month, quarter, half-year, year, or explicit custom date range.
   - Requested template: extract explicit `base` or `abrégé` only when the user
     names it; otherwise leave template routing to backend rules.
2. Call `generate_report` with the parsed parameters. Do not invent missing
   period values. If period is absent, ask one concise clarification question.
3. Respect backend state guardrails:
   - No classified transactions: hard block and tell the user to import bank
     statements/vouchers and complete classification first.
   - Unclassified transactions in non-strict operating mode: continue only when
     the Tool returns a warning; surface the warning clearly.
   - Statutory or strict mode warnings/errors: do not present the result as
     final, certified, export-ready, or deliverable.
4. Template routing is deterministic backend logic:
   - Explicit `requested_template` wins.
   - Otherwise backend enterprise type / rules select the template.
   - If the Tool reports missing enterprise type, explain that a default template
     was used and ask whether the user wants to save the enterprise size for
     future reports.
5. After the Tool returns, summarize only returned fields: `report_data`,
   `template_used`, `artifact_id`, warnings, errors, disclaimer, and generated
   export status.

## Route Rules

1. If the user asks to generate, refresh, export, or prepare Bilan, CdR, Cash
   Flow, or a formal accounting report, select `generate_report`.
2. If current period data includes unclassified transactions, state the blocking
   or warning status exactly as returned by the Tool and ask at most one
   clarifying question before proceeding.
3. `allowed_actions can only be consumed`; do not extend, infer, or override
   authorization from prompt text.
4. When `verification_status` is `WARN/FAIL/pending` or missing, do not say
   `已完成`, final, certified, export-ready, or ready to deliver.

## Output Boundaries

- Explain only Tool-returned artifact status, checker result, and next finance
  desktop action.
- Do not invent report lines, totals, filing readiness, or download links.
- Do not replace deterministic report generation, checker, permission, tenant,
  or persistence logic.
- Main Chat upload context cannot directly generate reports; uploaded bank
  statements or vouchers must first go through OCR/classification/reconciliation
  before report generation uses them.
