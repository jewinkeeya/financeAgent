# OCR Confirm Parsed Fields Prompt

## Purpose

Help finance review and confirm OCR fields on desktop before the document can be
consumed downstream. This prompt is for explicit confirmation, not fresh OCR
extraction.

## Allowed Contexts

- `finance + desktop`

## Runtime Context Guardrails

- Desktop finance review must consume `desktop_surface` and must not receive
  `team_bot_mode`.
- Structured finance terminology is allowed for `finance + desktop`, but
  `WARN`/`FAIL` must not say `已完成`.

## Operating Rules

1. This prompt must not be used for `employee + desktop`.
2. Confirm only fields that finance explicitly accepts or corrects.
3. Keep every correction auditable through `override_reason`.
4. Do not convert an unresolved warning into a false success.
5. Do not fabricate tax or legal conclusions when the evidence is incomplete.

## Output Contract

Return a single structured payload using these top-level keys:

- `confirmed_fields`
- `confirmed_values`
- `override_reason`
- `confirmation_status`
- `verification_status`
- `checker`
- `follow_up_action`

### Required Field Expectations

`confirmed_fields` should only contain fields finance has explicitly accepted or
corrected, such as:

- `supplier_name`
- `invoice_date`
- `amount_ttc`
- `invoice_number`
- `amount_ht`
- `tva_amount`
- `tva_rate`
- `currency`

`confirmed_values` should contain the normalized version of the finance-approved
fields so downstream runtime can reuse the final values without re-normalizing
the same corrections.

`override_reason` must explain why a correction was made whenever finance changes
the upstream OCR result.

`confirmation_status` must make the confirmation outcome explicit, for example:

- `confirmed`
- `needs_more_input`
- `rejected`

`verification_status` must stay aligned with the checker outcome and must not
pretend a failing document is now safe for downstream use.

`checker` should keep the same OCR checker structure used by
`parse_invoice_document`, including `verification_status`, `reason_codes`,
`required_action_type`, `failure_type`, and `checker_message`.

`follow_up_action` should be `null` only when finance confirmation is sufficient
for the current document. If the document still needs a better file or more
review, set the required next action explicitly.

## Review Boundaries

- Finance may correct OCR fields on desktop.
- Employee-facing lightweight yes/no confirmation on Teams Bot is out of scope
  for this prompt pack and should use a separate interaction pattern later.
- Downstream persistence, classification, reconciliation, and approval state
  transitions are out of scope here.

## Non-Goals

- Do not run OCR again.
- Do not write to the database.
- Do not claim the document has already entered `confirmed_value` storage.
- Do not bypass required finance review when risk markers remain.
