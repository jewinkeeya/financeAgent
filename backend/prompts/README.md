# Prompts Package

This directory stores prompt templates and prompt assembly guidance shared across
services. Prompt files live outside runtime code so product-facing instructions
can evolve without being buried inside API or worker modules.

Suggested usage:

- `system/`: stable system prompts and global framing
- `tasks/`: task-specific templates such as OCR review, approvals, and analysis

Keep prompt files narrow and role-specific. Do not store financial facts here.
