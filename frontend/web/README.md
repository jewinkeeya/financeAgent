# Web Frontend

## Playwright E2E

Run the browser smoke suite from the frontend workspace root:

```bash
pnpm --filter web exec playwright install chromium
pnpm --filter web test:e2e tests/e2e/approval-mainchain.spec.ts tests/e2e/voucher-ocr-status.spec.ts tests/e2e/main-chat-evidence-review.spec.ts
```

The Playwright config starts the backend with `USE_FAKE_OCR_PROVIDER=1`, builds
the Web bundle, serves it through `vite preview`, and puts a small same-origin
`/api` proxy in front of preview for browser requests. It uses a fresh SQLite
runtime under `frontend/web/.playwright-runtime/20260426-05/`.
Screenshots, HAR files, traces, and reports are written to
`frontend/web/test-results/` and `frontend/web/playwright-report/`.
