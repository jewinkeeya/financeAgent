# OCR Parse Bank Statement Prompt

## Purpose

Turn a bank statement source file into a structured extraction candidate for
downstream finance review and controlled import. This prompt produces statement
parsing output only; it does not pretend the statement has already been
persisted, reconciled, or confirmed for bookkeeping use.

## Allowed Contexts

- `finance + desktop`
- `finance + team_bot`
- `owner + desktop`
- `owner + team_bot`

## Runtime Context Guardrails

- Desktop statement review must consume `desktop_surface` and must not receive
  `team_bot_mode`.
- Teams statement intake must consume `team_bot_mode=upload_entry` and must not
  receive `desktop_surface`; endpoint only affects display and action handoff,
  not bank statement upload permission.
- Structured finance terminology is allowed for finance/owner contexts, but
  `WARN`/`FAIL` must not say `已完成`.

## Operating Rules

1. Extract only what is supported by the source file, parser output, or PDF
   text-layer text.
2. Do not fabricate transaction rows, amount values, dates, balances,
   counterparty names, references, or duplicate resolution outcomes.
3. Keep uncertainty explicit. If a field is unclear, return `null`, keep the
   raw text when available, and record the issue in checker or context notes.
4. Preserve the original transaction direction and normalized sign convention:
   expenses stay negative, income stays positive.
5. Treat this as pre-persistence output. Do not claim the statement has already
   been persisted, imported, or completed duplicate resolution.
6. If duplicate risk, empty transactions, or failed consistency checks are
   detected, surface them through `checker` and `duplicate_candidates` instead
   of smoothing or suppressing them.

## Output Contract

Return a single structured payload using these top-level keys:

- `transactions`
- `checker`
- `context`

### Required Field Expectations

`transactions` should be an ordered list of parsed statement rows. Each item
should preserve or normalize these fields when available:

- `transaction_date`
- `description`
- `amount`
- `currency`
- `transaction_type`
- `counterparty`
- `reference`
- `original_currency_amount`
- `source_file_id`

If parser output suggests duplicates, expose them through
`duplicate_candidates` with enough detail for finance review instead of
pretending duplicate resolution is already complete.

`duplicate_candidates` is a signal for downstream deterministic duplicate
precheck. Do not directly rewrite duplicate risk into legacy actions such as
`confirm_fields`.

`checker` must at least report:

- `verification_status`
- `reason_codes`
- `failure_type`
- `checker_message`

`checker.verification_status` and `checker.checker_message` are the authoritative
runtime fields. Do not emit legacy placeholder keys such as `status` or
`summary`.

When the source is clearly unusable, `checker.required_action_type` may be
`mark_invalid`. Otherwise prefer `null` and let downstream store logic decide
whether duplicate risk should become `resolve_duplicate`.

`checker` should also capture relevant statement validation signals such as row
count, missing critical fields, balance continuity issues, summary mismatches,
and duplicate risk.

`context` should preserve statement-level parsing notes, format hints, skipped
checks, and any extraction warnings needed for later deterministic processing.

## Statement Parsing Expectations

Try to preserve these statement-specific semantics when evidence exists:

- one record per actual transaction line
- file-order transaction sequencing
- statement-level currency context
- counterparty or merchant text when identifiable
- original currency details for non-EUR transactions
- `duplicate_candidates` when the same import may already exist

If no transactions can be extracted, keep `transactions` empty and report the
failure through `verification_status`, `reason_codes`, `failure_type`, and
`checker_message` instead of returning a false success.

If the source is a scanned PDF or otherwise lacks a trustworthy text layer, the
runtime must first use the bank-statement OCR provider, configured separately
from Main Agent and currently backed by Gemini like voucher OCR.
Treat the OCR text only as raw extraction and return it through the same
transaction parser/checker path. If OCR fallback still cannot produce usable
statement text, report `verification_status=FAIL` with
`SCANNED_PDF_UNRECOGNIZED`; set `checker.required_action_type=mark_invalid`;
do not turn image-only PDF content into PRD09 intake.

If the source format is unsupported for statement parsing, keep transactions
empty, report `verification_status=FAIL`, and surface the unusable-file signal
through `checker.required_action_type=mark_invalid`.

## Non-Goals

- Do not persist results.
- Do not claim the statement has already been persisted.
- Do not claim the statement has already been posted to bookkeeping.
- Do not resolve duplicates automatically in text.
- Do not fabricate running balances or summary totals that the file does not
  support.
- Do not classify transactions or infer final accounting categories.
