import http from "node:http";

const port = Number.parseInt(process.argv[2] ?? "18081", 10);

function writeJson(response, statusCode, payload) {
  response.writeHead(statusCode, {
    "content-type": "application/json; charset=utf-8",
  });
  response.end(JSON.stringify(payload));
}

const server = http.createServer((request, response) => {
  if (request.method === "GET" && request.url === "/health") {
    writeJson(response, 200, { status: "ok" });
    return;
  }

  if (request.method !== "POST" || request.url !== "/v1/messages") {
    writeJson(response, 404, { error: "not_found" });
    return;
  }

  let body = "";
  request.setEncoding("utf8");
  request.on("data", (chunk) => {
    body += chunk;
  });
  request.on("end", () => {
    // 中文注释：e2e 只验证浏览器主链与后端 gate 能稳定闭环，不把
    // mock Verifier 的判断写进业务实现。这里返回 Anthropic Messages 兼容
    // envelope，让后端真实 provider adapter、schema parser 和 promotion
    // 路径照常运行，同时避免测试环境访问外部模型。
    const verdict = {
      status: "PASS",
      reason_code: "playwright_e2e_verifier_pass",
      summary: "Playwright e2e verifier accepted the deterministic fake OCR fields.",
      suggested_action: "ALLOW_CONTINUE",
      conflict_detected: false,
      evidence_refs: ["checker_status: PASS", "provider: fake_success"],
    };
    writeJson(response, 200, {
      id: "msg_playwright_e2e_verifier_1",
      content: [{ type: "text", text: JSON.stringify(verdict) }],
      usage: { input_tokens: Math.max(1, Math.ceil(body.length / 4)), output_tokens: 24 },
    });
  });
});

server.listen(port, "127.0.0.1", () => {
  console.log(`Playwright verifier mock listening on http://127.0.0.1:${port}`);
});

function shutdown() {
  server.close(() => process.exit(0));
}

process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);
