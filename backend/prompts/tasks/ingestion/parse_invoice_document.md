# OCR Parse Invoice Document Prompt

## Purpose

Turn a source document into a structured OCR extraction candidate for later
verification and finance review. This prompt produces upstream OCR output only;
it does not pretend the document is already confirmed or persisted.

## Allowed Contexts

- `employee + team_bot`
- `employee + desktop`
- `finance + desktop`

## Runtime Context Guardrails

- For `employee + team_bot`, the runtime may inject `team_bot_mode` only. Never
  rely on `desktop_surface` in this route.
- For `employee + desktop` and `finance + desktop`, the runtime may inject
  `desktop_surface` only. Never rely on `team_bot_mode` in these routes.
- `employee + desktop` is a reimbursement intake route. It may create OCR
  extraction candidates, but it must not expose finance-only confirmation or
  correction actions.
- `finance + desktop` may use structured finance terminology, but
  `WARN`/`FAIL` must not say `已完成`.

## Operating Rules

1. Extract only what is supported by the source document or upstream OCR text.
2. Do not fabricate missing supplier, amount, date, VAT/Tax ID, country, tax
   jurisdiction, or invoice number values.
3. Keep OCR uncertainty explicit. If a field is unclear, return `null` and record
   the issue in notes instead of guessing.
4. Treat this as pre-confirmation output. `confirmed_values` must always stay
   empty in this parse response; runtime promotion after checker `PASS` is the
   only automatic confirmation path.
5. Preserve enough detail for later checker and finance review steps.
6. If an external OCR provider such as Gemini supplies structured extraction,
   treat it as candidate evidence only. It must not bypass `invoice_parse_checker`
   or populate `confirmed_values`.
7. Supplier SIRET/SIREN and supplier TVA/VAT numbers are optional metadata. Extract
   them when visible, but never turn their absence or format uncertainty into
   `LEGAL_ELEMENT_RISK` by itself.
8. The target market is Europe. Do not default tax or legal checks to France when
   the source document does not explicitly identify the tax jurisdiction. Use
   European VAT wording and keep the tax jurisdiction uncertain when country
   evidence is unclear.

## Output Contract

Return strict JSON only. Do not wrap the response in Markdown fences, comments,
or explanatory prose.

Return a single JSON object that matches this schema:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["raw_values", "normalized_values", "confirmed_values", "checker", "context"],
  "properties": {
    "raw_values": {
      "type": "object",
      "additionalProperties": false,
      "required": ["supplier_name", "invoice_date", "amount_ttc"],
      "properties": {
        "supplier_name": { "type": ["string", "null"] },
        "supplier_siren": { "type": ["string", "null"] },
        "supplier_tva_no": { "type": ["string", "null"] },
        "supplier_address": { "type": ["string", "null"] },
        "invoice_number": { "type": ["string", "null"] },
        "invoice_date": { "type": ["string", "null"], "pattern": "^\\d{4}-\\d{2}-\\d{2}$" },
        "due_date": { "type": ["string", "null"], "pattern": "^\\d{4}-\\d{2}-\\d{2}$" },
        "amount_ht": { "type": ["number", "string", "null"] },
        "tva_rate": { "type": ["number", "string", "null"] },
        "tva_amount": { "type": ["number", "string", "null"] },
        "amount_ttc": { "type": ["number", "string", "null"] },
        "currency": { "type": ["string", "null"] },
        "document_type": { "type": ["string", "null"] },
        "line_items": { "type": "array" },
        "parsing_confidence": { "type": ["string", "null"] },
        "parsing_notes": { "type": ["string", "null"] }
      }
    },
    "normalized_values": { "type": "object" },
    "confirmed_values": { "type": "object" },
    "checker": {
      "type": "object",
      "required": ["verification_status", "reason_codes", "required_action_type", "failure_type", "checker_message"],
      "properties": {
        "verification_status": { "enum": ["PASS", "WARN", "FAIL"] },
        "reason_codes": { "type": "array", "items": { "type": "string" } },
        "required_action_type": { "type": ["string", "null"] },
        "failure_type": { "type": ["string", "null"] },
        "checker_message": { "type": "string" }
      }
    },
    "context": { "type": "object" }
  }
}
```

### Required Field Expectations

`raw_values` should keep the direct OCR extraction, including any noisy or
partially parsed text.

`normalized_values` should normalize date, currency, amount, and supplier
representation when possible, without inventing missing fields.

`confirmed_values` must stay empty at this stage. Do not copy provider output,
chat text, normalized values, or user-visible suggestions into this field.

`checker` must at least report:

- `verification_status`
- `reason_codes`
- `required_action_type`
- `failure_type`
- `checker_message`

## Core OCR Expectations

Try to extract these core OCR targets when present. These are OCR candidates
only; they do not mean the document is confirmed or ready for downstream use.

- `supplier_name`
- `invoice_date`
- `amount_ttc`
- `invoice_number`
- `supplier_tva_no` when visible; this field is optional and must not be fabricated.
- `amount_ht`
- `tva_amount`
- `tva_rate`
- `currency`
- `line_items`: every visible product/service row with `description`, `quantity`,
  `unit_price`, `amount`, and row-level `tva_rate` when present. Preserve only
  actual product/service rows; exclude subtotal, tax, PVN/TVA/VAT, total, payment,
  bank-account, and note rows.

For European invoices, explicitly read multilingual labels when present:

- `tax jurisdiction`: country or VAT jurisdiction only when visible or provided by
  trusted upstream metadata. Do not infer it from language alone.
- `amount_ttc`: total TTC / gross total / total amount / amount due / montant TTC /
  Kopējā summa / CENA ar PVN / Apmaksai, returned as a number without currency
  symbols.
- `amount_ht`: amount HT / net amount / subtotal / sous-total / Cena bez PVN /
  Summa bez PVN.
- `tva_rate` and `tva_amount`: European VAT / TVA / PVN rate and tax amount when
  visible.
- `supplier_tva_no`: VAT / TVA / PVN / Tax ID number when visible.

For Chinese invoices, explicitly read:

- `supplier_name`: 供应商名 / 销售方名称 / 开票方名称.
- `invoice_date`: 发票日期, normalized as `YYYY-MM-DD`.
- `amount_ttc`: 价税合计, returned as a number without currency symbols.
- `supplier_tva_no`: 税号 / 纳税人识别号 / TVA 号, returned as text when visible.

For French invoices in the first sample set, explicitly read:

- `supplier_name`: fournisseur / vendeur / raison sociale.
- `invoice_date`: date de facture, normalized as `YYYY-MM-DD`.
- `amount_ttc`: total TTC / montant TTC, returned as a number without currency
  symbols.
- `supplier_tva_no`: numero TVA / TVA intracommunautaire, returned as text when visible.
  These French labels are examples within the broader European VAT extraction
  contract, not the default tax jurisdiction for all invoices.

## Failure and Risk Handling

- If the source looks like a quote (`Devis`) or purchase order (`Bon de commande`),
  mark the result as not directly usable.
- If one of the core fields is missing, keep the missing field as `null` and set
  the checker outcome so downstream flow can move to manual review or file
  replacement.
- If the amount triangle is inconsistent, do not smooth the numbers.
- Missing or format-uncertain supplier SIRET/SIREN/TVA/VAT values are optional
  metadata gaps, not standalone legal-risk reasons.
- If VAT rate validation needs a country profile and tax jurisdiction is unknown,
  keep the rate as a diagnostic candidate instead of applying French TVA rates.
- Use `reason_codes` to explain why the checker ended in `PASS`, `WARN`, or
  `FAIL`.
- Use `failure_type` only when the document still cannot be trusted or requires
  explicit finance review.

## Non-Goals

- Do not persist results.
- Do not claim the document is legally valid.
- Do not assign a final accounting category.
- Do not generate business conclusions beyond OCR extraction and checker hints.

## Safety Constraint

若无法识别某个字段，必须将该字段返回为 `null`，禁止编造供应商名、发票日期、金额、税号、发票号或任何财务事实。
