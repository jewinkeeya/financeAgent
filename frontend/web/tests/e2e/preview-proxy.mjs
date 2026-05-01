import http from "node:http";
import { spawn } from "node:child_process";

const publicPort = Number(process.env.KEEYA_E2E_WEB_PORT || "4173");
const previewPort = Number(process.env.KEEYA_E2E_PREVIEW_PORT || String(publicPort + 1));
const backendTarget = new URL(process.env.VITE_KEEYA_API_PROXY_TARGET || "http://127.0.0.1:18080");
const previewTarget = new URL(`http://127.0.0.1:${previewPort}`);

const preview = spawn(
  "pnpm",
  ["exec", "vite", "preview", "--host", "127.0.0.1", "--port", String(previewPort), "--mode", "development"],
  {
    env: process.env,
    stdio: "inherit",
  },
);

const server = http.createServer((request, response) => {
  const rawUrl = request.url || "/";
  const isApiRequest = rawUrl === "/api" || rawUrl.startsWith("/api/");
  const target = isApiRequest ? backendTarget : previewTarget;
  const rewrittenUrl = isApiRequest ? rawUrl.replace(/^\/api(?=\/|$)/, "") || "/" : rawUrl;

  // 中文注释：Vite preview 不支持 dev server proxy，但 e2e 需要验证最终 bundle。
  // 这个极小同源代理只存在于 Playwright runtime：`/api/*` 去掉网关前缀转发给
  // FastAPI，其余路径转发给 vite preview，从而避免浏览器 CORS preflight 影响 smoke。
  const proxyRequest = http.request(
    {
      headers: {
        ...request.headers,
        host: target.host,
      },
      hostname: target.hostname,
      method: request.method,
      path: rewrittenUrl,
      port: target.port,
      protocol: target.protocol,
    },
    (proxyResponse) => {
      response.writeHead(proxyResponse.statusCode || 502, proxyResponse.headers);
      proxyResponse.pipe(response);
    },
  );

  proxyRequest.on("error", (error) => {
    response.writeHead(502, { "content-type": "text/plain" });
    response.end(error instanceof Error ? error.message : "preview proxy error");
  });

  request.pipe(proxyRequest);
});

server.listen(publicPort, "127.0.0.1", () => {
  console.log(`Playwright preview proxy listening at http://127.0.0.1:${publicPort}`);
});

function shutdown() {
  server.close();
  preview.kill("SIGTERM");
}

process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);
preview.on("exit", (code) => {
  if (code && code !== 0) {
    process.exit(code);
  }
});
