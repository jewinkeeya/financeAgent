# Skills Package

This package is the runtime home for Keeya skills.

Each skill owns:

- function entrypoints exposed to the model runtime
- deterministic service orchestration
- runtime static assets such as mappings, rules, and knowledge files

Boundaries:

- Do not put HTTP routing here. Keep that in `backend/api`.
- Do not put async job runners here. Keep that in `backend/worker`.
- Do not put prompt text here. Keep prompt templates in `backend/prompts`.
- Do not treat the repository root `memory/` directory as a runtime dependency. It remains product research until it is moved under `docs/`.
