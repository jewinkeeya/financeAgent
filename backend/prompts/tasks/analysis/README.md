# Analysis Prompts

Put Skill 4 prompt templates here, such as controlled NL query planning prompts.

Current prompt pack:

- `nl_query.md`: finance desktop route for controlled historical data queries
- `manifest.json`: prompt IDs, versions, supported contexts, and file mapping

The current analysis route is a prompt-level guardrail for `finance + desktop`
only. It does not implement SQL generation, GIR, tenant isolation,
write-operation enforcement, real authorization, or query execution.
