# OCR Benchmark Fixtures

These fixtures define the minimum offline benchmark skeleton for the OCR subdomain.

Scope:
- Capture sample metadata and checker expectations for invoice OCR and statement OCR fixtures
- Provide stable sample IDs and expected outcomes for regression checks
- Keep the benchmark layer independent from runtime API, worker, and database code
- Carry deterministic `input_payload` data so pytest can execute an offline regression
- Track `owner` and `trigger_tags` to align with chapter 15 sample governance

Non-goals:
- No real OCR model execution
- No real source file uploads or binary assets
- No replacement for production business truth sources

Planned future attachment points:
- `backend/skills/src/keeya_skills/ingestion/functions.py` deterministic OCR stub outputs
- Checker rules are represented as public synthetic expectations in this fixture folder.
- API telemetry and release benchmark examples use redacted, synthetic metadata only.

Fixture authors should keep `sample_id` stable across revisions so benchmark
results remain comparable over time.

Each OCR fixture must include:
- `chain`
- `owner`
- `trigger_tags`
- `input_payload`
- `expected_reason_codes`

The current minimal OCR benchmark set must keep these stable sample IDs:
- `ocr_auto_confirm_invoice_v1`
- `ocr_requires_review_invoice_v1`
- `ocr_requires_review_invalid_siret_invoice_v1`
- `ocr_requires_review_siren_only_invoice_v1`
- `ocr_fail_invalid_invoice_v1`
- `ocr_fail_non_formal_invoice_v1`
- `ocr_statement_normal_v1`
- `ocr_statement_warn_v1`
- `ocr_statement_fail_v1`
- `ocr_statement_unsupported_format_v1`
- `ocr_statement_duplicate_candidates_v1`

Current chain coverage:
- `invoice`: baseline auto-confirm, review-required, core-field hard-fail, non-formal-document hard-fail
- `statement`: electronic PDF pass, warning path, scanned PDF fail, unsupported format fail, duplicate candidate review

Action-protection regression now covers the OCR / bank statement action matrix directly:
- `core_field_missing -> upload_missing_file`
- `non_formal_document -> mark_invalid`
- `SCANNED_PDF_DETECTED -> mark_invalid`
- `UNSUPPORTED_FORMAT -> mark_invalid`
- `duplicate_candidates -> resolve_duplicate`
