# Approval Intake Prompt Pack

This prompt pack isolates Main Chat approval-preparation behavior from formal
approval decisions.

- Module hint: `approval_intake`
- Prompt id: `approval_intake.prepare_approval_submission_card`
- Supported context: `employee / department_head / finance / owner + all channels`
- Allowed tool: `prepare_approval_submission_card`

The prompt can prepare a draft card from confirmed OCR evidence through the
backend intake service. It must not submit approvals, make approval decisions,
execute payments, or create accounting/posting side effects. Runtime still
requires `expense.submit` in `allowed_actions`, and channel only affects
display/runtime metadata instead of access gating.
