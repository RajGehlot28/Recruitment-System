import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function loadEnvFile(filePath) {
  const env = {};
  if (!fs.existsSync(filePath)) return env;
  for (const rawLine of fs.readFileSync(filePath, "utf-8").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const eq = line.indexOf("=");
    if (eq === -1) continue;
    const key = line.slice(0, eq).trim();
    const val = line.slice(eq + 1).trim();
    if (key) env[key] = val;
  }
  return env;
}

const fileEnv = loadEnvFile(path.join(__dirname, ".env"));
const PORT = Number(process.env.PORT || fileEnv.PORT || 3000);
const API_URL =
  process.env.API_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  fileEnv.API_URL ||
  fileEnv.NEXT_PUBLIC_API_URL ||
  "http://localhost:8000";

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
};

const ROUTE_ALIASES = {
  "/": "index.html",
  "/job": "job.html",
  "/login": "login.html",
  "/admin": "admin.html",
  "/hr": "hr.html",
  "/eval": "eval.html",
  "/audit": "audit.html",
  "/talent": "talent.html",
  "/insights": "insights.html",
  "/unsubscribe": "unsubscribe.html",
  "/chatbot": "chatbot.html",
  "/interviewer": "interviewer.html",
  "/portal/login": "portal/login.html",
  "/portal/dashboard": "portal/dashboard.html",
};

const server = http.createServer((req, res) => {
  const urlPath = (req.url || "/").split("?")[0];

  if (urlPath === "/config.js") {
    res.writeHead(200, { "Content-Type": "application/javascript; charset=utf-8" });
    res.end(`window.HIREFLOW_API_URL = ${JSON.stringify(API_URL)};\n`);
    return;
  }

  const mapped = ROUTE_ALIASES[urlPath] || urlPath.replace(/^\/+/, "");
  const resolved = path.resolve(__dirname, mapped);
  if (
    !resolved.startsWith(__dirname + path.sep) ||
    path.basename(resolved).startsWith(".env")
  ) {
    res.writeHead(403, { "Content-Type": "text/plain" });
    res.end("Forbidden");
    return;
  }

  let target = resolved;
  if (!fs.existsSync(target) || fs.statSync(target).isDirectory()) {
    const withHtml = `${target}.html`;
    if (fs.existsSync(withHtml)) {
      target = withHtml;
    } else {
      res.writeHead(404, { "Content-Type": "text/plain" });
      res.end("Not Found");
      return;
    }
  }

  const ext = path.extname(target).toLowerCase();
  const stats = fs.statSync(target);
  const etag = `W/"${stats.size.toString(16)}-${Math.trunc(stats.mtimeMs).toString(16)}"`;
  const headers = {
    "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
    "Cache-Control": "no-cache",
    ETag: etag,
    Vary: "Accept-Encoding",
    "X-Content-Type-Options": "nosniff",
  };
  if (req.headers["if-none-match"] === etag) {
    res.writeHead(304, headers);
    res.end();
    return;
  }
  const compressible = [".html", ".css", ".js", ".json", ".svg"].includes(ext);
  if (compressible && /\bgzip\b/.test(req.headers["accept-encoding"] || "")) {
    res.writeHead(200, { ...headers, "Content-Encoding": "gzip" });
    fs.createReadStream(target).pipe(zlib.createGzip()).pipe(res);
    return;
  }
  res.writeHead(200, headers);
  fs.createReadStream(target).pipe(res);
});

server.listen(PORT, "0.0.0.0", () => {
  console.log(`HireFlow HTML/CSS/JS frontend running at http://localhost:${PORT} (API: ${API_URL})`);
});
