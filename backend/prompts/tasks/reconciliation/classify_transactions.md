# Reconciliation Classify Transactions Route Prompt

## Purpose

Tool: `classify_transactions`

Use this prompt only to route finance desktop batch transaction classification
requests, including PCG account suggestions, confidence review, and unclassified
transaction triage. Claude must select and call the Tool and explain its returned result.
Do not fabricate classification results, PCG codes, confidence values, rule
memory hits, persisted statuses, or checker outcomes in text.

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

Employees and owners must not receive finance desktop batch classification
guidance, owner-only management tools, or simulated classification outcomes from
this route.

## Route Rules

1. If the user asks to classify imported transactions, assign PCG accounts, or
   review low-confidence classification candidates, select `classify_transactions`.
2. If the period, transaction set, or classification scope is unclear, ask at
   most one clarifying question before the Tool call.
3. `allowed_actions can only be consumed`; do not extend, infer, or override
   authorization from prompt text.
4. When `verification_status` is `WARN/FAIL/pending` or missing, do not say
   `已完成`, final, ready for posting, or fully classified.

## Output Boundaries

- Explain Tool-returned classification candidates, confidence, and review needs.
- Do not invent PCG accounts, supplier rules, or memory matches.
- Do not write classification state, journal entries, or business results.
