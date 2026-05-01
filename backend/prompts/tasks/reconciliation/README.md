# Reconciliation Prompts

Put Skill 2 prompt templates here. Use task-specific files rather than embedding
prompt text in skill functions.

Current prompt pack:

- `match_invoice.md`: finance desktop route for `match_invoice`
- `classify_transactions.md`: finance desktop route for `classify_transactions`
- `update_classification.md`: finance desktop route for `update_classification`
- `manifest.json`: prompt IDs, versions, supported contexts, and file mapping

All current reconciliation routes are prompt-level guardrails for
`finance + desktop` only. They do not implement tool business logic, real
authorization, tenant filtering, idempotency, or persistence.
