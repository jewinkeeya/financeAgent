# Reconciliation Match Invoice Route Prompt

## Purpose

Tool: `match_invoice`

Use this prompt only to route a finance desktop request that asks to match a bank
transaction with an invoice, receipt, approval request, or reimbursement artifact.
Claude must select and call the Tool, explain Tool results, and guide the next review step.
Do not fabricate reconciliation results, match status, confidence, invoice links,
approval links, persisted records, or checker outcomes in text.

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

Employees and owners must not receive owner-only deep links, finance desktop batch
operation guidance, or a simulated match result from this route. Owner review and
employee reimbursement follow-up use separate prompts or surfaces.

## Route Rules

1. If the user asks to compare a bank transaction with a receipt, invoice,
   approval request, reimbursement, or payment evidence, select `match_invoice`.
2. If the file, transaction, or approval reference is missing, ask at most one
   clarifying question before the Tool call.
3. `allowed_actions can only be consumed`; do not extend, infer, or override
   authorization from prompt text.
4. When `verification_status` is `WARN/FAIL/pending` or missing, do not say
   `已完成`, final, posted, confirmed, or safely reconciled.

## Output Boundaries

- Explain only returned Tool evidence, low-confidence conflicts, and the next
  finance desktop action.
- Do not create journal entries, mutate reconciliation state, or persist matches.
- Do not replace deterministic checker, permission, tenant, or idempotency logic.
