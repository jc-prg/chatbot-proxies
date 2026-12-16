"use strict";
/*
 * JavaScript runner for the MCP tool run_js.
 *
 * Runs one script per request inside a run directory that the MCP server prepared (a copy of the key's files
 * without excluded names) under RUNS_DIR. The script runs with Node's permission model: it may read and write
 * only inside its run directory, and may not start child processes or workers, load native add-ons or use WASI.
 * The container has no internet access (internal Docker network), a read-only root file system and no
 * secrets besides RUNNER_TOKEN, which is not passed to the script.
 */
const crypto = require("crypto");
const fs = require("fs");
const http = require("http");
const path = require("path");
const { spawn } = require("child_process");

const TOKEN = process.env.RUNNER_TOKEN || "";
const RUNS_DIR = path.resolve(process.env.RUNS_DIR || "/runs");
const PORT = Number(process.env.RUNNER_PORT) || 8790;
const MAX_TIMEOUT = Number(process.env.RUN_MAX_TIMEOUT) || 120;
const MAX_CONCURRENT = Number(process.env.RUN_MAX_CONCURRENT) || 2;
const MAX_MEMORY_MB = Number(process.env.RUN_MAX_MEMORY_MB) || 256;
const HEAD_CHARS = 4000;    // output kept from the start of a stream …
const TAIL_CHARS = 12000;   // … and from its end (failures and summaries are usually at the end)
const RUN_ID_RE = /^[A-Za-z0-9_-]{8,64}$/;

if (TOKEN.length < 16) {
  // stay idle instead of exiting, so Docker does not restart it in a loop; run_js stays unavailable
  console.error("RUNNER_TOKEN is missing or shorter than 16 characters – run_js is disabled");
  setInterval(() => {}, 1 << 30);
  return;
}

let running = 0;

function collector() {
  let head = "", tail = "", total = 0;
  return {
    add(s) {
      total += s.length;
      if (head.length < HEAD_CHARS) {
        const n = HEAD_CHARS - head.length;
        head += s.slice(0, n);
        s = s.slice(n);
      }
      if (s) tail = (tail + s).slice(-TAIL_CHARS);
    },
    result() {
      const omitted = total - head.length - tail.length;
      return { text: omitted > 0 ? `${head}\n…[${omitted} characters omitted]…\n${tail}` : head + tail, truncated: omitted > 0 };
    },
  };
}

function execute(dir, script, args, timeoutS) {
  return new Promise((resolve) => {
    const t0 = Date.now();
    const tmp = path.join(dir, ".tmp");
    fs.mkdirSync(tmp, { recursive: true });
    const child = spawn(process.execPath, [
      "--permission", `--allow-fs-read=${dir}`, `--allow-fs-write=${dir}`,
      `--max-old-space-size=${MAX_MEMORY_MB}`, script, ...args,
    ], {
      cwd: path.dirname(script),
      env: { PATH: "/usr/local/bin:/usr/bin:/bin", HOME: tmp, TMPDIR: tmp, NODE_ENV: "test", CI: "1", NO_COLOR: "1" },
      stdio: ["ignore", "pipe", "pipe"],
      detached: true,
    });
    const out = collector(), err = collector();
    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (d) => out.add(d));
    child.stderr.on("data", (d) => err.add(d));
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      try { process.kill(-child.pid, "SIGKILL"); } catch { child.kill("SIGKILL"); }
    }, timeoutS * 1000);
    child.on("error", (e) => {
      clearTimeout(timer);
      resolve({ error: `could not start node: ${e.message}` });
    });
    child.on("close", (code, signal) => {
      clearTimeout(timer);
      const o = out.result(), e = err.result();
      resolve({
        exit_code: code, signal: signal || null, timed_out: timedOut, duration_ms: Date.now() - t0,
        stdout: o.text, stderr: e.text, stdout_truncated: o.truncated, stderr_truncated: e.truncated,
        node: process.version,
      });
    });
  });
}

function validate(r) {
  if (!r || typeof r !== "object") return "body must be an object";
  if (typeof r.run_id !== "string" || !RUN_ID_RE.test(r.run_id)) return "invalid run_id";
  if (typeof r.script !== "string" || !r.script || r.script.includes("\0")) return "invalid script";
  if (r.args !== undefined && (!Array.isArray(r.args) || r.args.length > 50
      || !r.args.every((a) => typeof a === "string" && a.length <= 1000 && !a.includes("\0")))) return "invalid args";
  if (typeof r.timeout !== "number" || !(r.timeout >= 1)) return "invalid timeout";
  return null;
}

function authorized(req) {
  const given = Buffer.from((req.headers.authorization || "").replace(/^Bearer /, ""));
  const want = Buffer.from(TOKEN);
  return given.length === want.length && crypto.timingSafeEqual(given, want);
}

const server = http.createServer(async (req, res) => {
  const send = (status, obj) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(obj));
  };
  try {
    if (req.method === "GET" && req.url === "/health") return send(200, { status: "ok", node: process.version, running });
    if (req.method !== "POST" || req.url !== "/run") return send(404, { error: "not found" });
    if (!authorized(req)) return send(401, { error: "unauthorized" });
    let body = "";
    for await (const chunk of req) {
      body += chunk;
      if (body.length > 65536) return send(413, { error: "body too large" });
    }
    let r;
    try { r = JSON.parse(body); } catch { return send(400, { error: "invalid JSON" }); }
    const problem = validate(r);
    if (problem) return send(400, { error: problem });
    const dir = path.join(RUNS_DIR, r.run_id);
    const script = path.resolve(dir, r.script);
    let realDir, realScript;
    try { realDir = fs.realpathSync(dir); realScript = fs.realpathSync(script); } catch { return send(400, { error: "script not found" }); }
    if (!realScript.startsWith(realDir + path.sep) || !fs.statSync(realScript).isFile()) {
      return send(400, { error: "script must be a file inside the run directory" });
    }
    if (running >= MAX_CONCURRENT) return send(429, { error: `runner busy (max ${MAX_CONCURRENT} runs at a time)` });
    running++;
    try {
      const result = await execute(realDir, realScript, r.args || [], Math.min(r.timeout, MAX_TIMEOUT));
      return send(result.error ? 500 : 200, result);
    } finally {
      running--;
    }
  } catch (e) {
    console.error("internal error", e);
    if (!res.headersSent) send(500, { error: "internal error" });
  }
});

server.listen(PORT, "0.0.0.0", () => console.log(`js-runner on :${PORT} (node ${process.version}, runs in ${RUNS_DIR})`));
