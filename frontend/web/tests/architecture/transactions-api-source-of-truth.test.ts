import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { relative } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const repoRoot = fileURLToPath(new URL("../../..", import.meta.url));
const webSourceRoot = `${repoRoot}/web/src`;
const desktopSourceRoot = `${repoRoot}/desktop/src`;
const transactionsApiPath = `${webSourceRoot}/lib/transactions-api.ts`;

const forbiddenForkPatterns = [
  /^\s*(?:export\s+)?type\s+BankTransaction\s*=/m,
  /^\s*(?:export\s+)?interface\s+BankTransaction\s*\{/m,
  /^\s*(?:export\s+)?type\s+InvoiceRecord\s*=/m,
  /^\s*(?:export\s+)?interface\s+InvoiceRecord\s*\{/m,
  /^\s*(?:export\s+)?type\s+OcrIntakeResult\s*=/m,
  /^\s*(?:export\s+)?interface\s+OcrIntakeResult\s*\{/m,
  /^\s*(?:export\s+)?type\s+TransactionDetailSnapshot\s*=/m,
  /^\s*(?:export\s+)?interface\s+TransactionDetailSnapshot\s*\{/m,
  /^\s*(?:export\s+)?type\s+TransactionDetailRecord\s*=/m,
  /^\s*(?:export\s+)?interface\s+TransactionDetailRecord\s*\{/m,
];

function listSourceFiles(root: string): string[] {
  if (!existsSync(root)) {
    return [];
  }
  const entries = readdirSync(root).flatMap((entry) => {
    const path = `${root}/${entry}`;
    if (path.includes("/node_modules/")) {
      return [];
    }
    if (statSync(path).isDirectory()) {
      return listSourceFiles(path);
    }
    if (/\.(ts|tsx)$/.test(path)) {
      return [path];
    }
    return [];
  });
  return entries;
}

describe("transactions api source of truth", () => {
  it("keeps transaction-facing types centralized in web/src/lib/transactions-api.ts", () => {
    // 三端交易、流水和凭证消费只能复用 transactions-api 的类型与路径构造；
    // 这里阻断页面或 desktop shell 重新定义同名业务类型形成隐形 fork。
    const offenders = [...listSourceFiles(webSourceRoot), ...listSourceFiles(desktopSourceRoot)]
      .filter((path) => path !== transactionsApiPath)
      .filter((path) => {
        const source = readFileSync(path, "utf8");
        return forbiddenForkPatterns.some((pattern) => pattern.test(source));
      })
      .map((path) => relative(repoRoot, path));

    expect(offenders).toEqual([]);
  });

  it("routes transaction http calls through the shared adapter", () => {
    // 页面代码不允许手写 `/api/transactions`，否则 Web/Desktop/Teams 会再次出现路径分叉。
    const directCallOffenders = listSourceFiles(webSourceRoot)
      .filter((path) => path !== transactionsApiPath)
      .filter((path) => readFileSync(path, "utf8").includes("/api/transactions"))
      .map((path) => relative(repoRoot, path));

    expect(directCallOffenders).toEqual([]);
  });

  it("requires transaction surfaces to import the shared adapter when they consume transactions", () => {
    const surfaceRoots = [
      `${webSourceRoot}/app/app/artifacts/transactions`,
      `${webSourceRoot}/app/teams`,
      `${desktopSourceRoot}/app/app/bank`,
      `${desktopSourceRoot}/app/app/invoice`,
      `${desktopSourceRoot}/app/app/ocr`,
    ];
    const transactionConsumers = surfaceRoots
      .flatMap(listSourceFiles)
      .filter((path) => /transaction|invoice|ocr|bank/i.test(readFileSync(path, "utf8")));
    const missingAdapterImports = transactionConsumers
      .filter((path) => !readFileSync(path, "utf8").includes("lib/transactions-api"))
      .map((path) => relative(repoRoot, path));

    expect(missingAdapterImports).toEqual([]);
  });
});
