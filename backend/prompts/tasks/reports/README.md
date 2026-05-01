# Report Prompts

Put Skill 3 prompt templates here when report flows need model assistance around
explanations or guided follow-up.

Current prompt pack:

- `generate_report.md`: finance desktop route for `generate_report`
- `manifest.json`: prompt IDs, versions, supported contexts, and file mapping

The current report route is a prompt-level guardrail for `finance + desktop`
only. It does not implement report generation, artifact persistence, real
authorization, checker logic, or download behavior.
