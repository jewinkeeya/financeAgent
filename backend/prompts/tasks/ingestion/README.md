# Ingestion Prompts

Put OCR and ingestion prompt assets here. Keep prompt text and prompt metadata
separate from runtime code.

Current OCR prompt pack:

- `parse_invoice_document.md`: upstream OCR extraction prompt for
  `employee + team_bot`, `employee + desktop`, and `finance + desktop`
- `parse_bank_statement.md`: bank statement extraction prompt for
  `finance/owner + desktop/team_bot` only
- `confirm_parsed_fields.md`: finance-only desktop confirmation prompt
- `manifest.json`: prompt IDs, versions, supported contexts, and file mapping

Current status:

- These prompt assets are wired through the OCR runtime, which resolves manifest
  metadata, loads prompt bodies, injects runtime context, and forwards prompt
  references to tool execution.
- `parse_invoice_document`, `parse_bank_statement`, and `confirm_parsed_fields`
  all resolve through the same manifest-backed OCR prompt runtime.
- The integration point stays in the OCR runtime / ingestion layer, not API
  handlers.
- Prompt files must stay aligned with the OCR runtime role and channel rules.
