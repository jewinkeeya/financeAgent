# Contributing

Thanks for contributing to Finance Agent.

Before opening a pull request:

- Keep product requirements, private plans, customer data, secrets, and deployment details out of commits.
- Copy `backend/.env.example` to `backend/.env` for local development.
- Run focused backend and frontend checks for the area you changed.
- Keep financial calculations and business truth in backend services, not frontend presentation code.
- Do not add real provider keys, private endpoints, or generated runtime output.

Useful commands:

```bash
make install
make test-py
make typecheck-web
make build-web-production
```
