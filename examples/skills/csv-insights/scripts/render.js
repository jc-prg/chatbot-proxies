"use strict";
/*
 * Render the JSON of analyze.py as a Markdown report.
 *
 * Usage: node render.js <stats.json path> [--out REPORT_PATH]
 *
 * Paths are relative to the workspace root and looked up like analyze.py does: live workspace (MCP_WORKSPACE),
 * then the copied workspace_root ('workspace/' next to the skill folder), then the skill folder.
 */
const fs = require("fs");
const path = require("path");

const SKILL_DIR = path.dirname(__dirname);
const LIVE = process.env.MCP_WORKSPACE;
const COPY = path.join(path.dirname(SKILL_DIR), "workspace");

function fail(msg) {
  console.error("error: " + msg);
  process.exit(2);
}

function resolve(p) {
  const parts = p.replace(/\\/g, "/").split("/").filter((x) => x && x !== ".");
  const candidates = [];
  if (LIVE) candidates.push(path.join(LIVE, ...parts));
  for (let i = 0; i < parts.length; i++) candidates.push(path.join(COPY, ...parts.slice(i)));
  candidates.push(path.join(SKILL_DIR, ...parts));
  for (const c of candidates) {
    try { if (fs.statSync(c).isFile()) return c; } catch { /* next candidate */ }
  }
  fail(`file not found: ${p} (pass the folder that contains it as workspace_root)`);
}

const cell = (v) => (v === null || v === undefined || v === "" ? "–" : String(v).replace(/\|/g, "\\|").replace(/\n/g, " "));
const fmt = (n) => (typeof n !== "number" ? cell(n) : Math.abs(n) >= 1e6 || (n !== 0 && Math.abs(n) < 1e-3)
  ? n.toExponential(2) : n.toLocaleString("en-US", { maximumFractionDigits: 3 }));
const table = (head, rows) => rows.length
  ? [`| ${head.join(" | ")} |`, `|${head.map(() => "---").join("|")}|`, ...rows.map((r) => `| ${r.map(cell).join(" | ")} |`)].join("\n")
  : "_none_";

// Findings worth a look, most important first; thresholds are explained in reference/interpretation.md.
function findings(s) {
  const out = [];
  if (s.sampled) out.push(`Only the first ${fmt(s.rows)} rows were analyzed (the file is larger).`);
  if (s.columns > s.analyzed_columns) out.push(`Only the first ${s.analyzed_columns} of ${s.columns} columns were analyzed.`);
  if (s.duplicate_rows) out.push(`${fmt(s.duplicate_rows)} duplicate rows (${fmt(100 * s.duplicate_rows / s.rows)} %).`);
  for (const c of s.columns_detail) {
    if (c.missing_pct >= 20) out.push(`\`${c.name}\`: ${fmt(c.missing_pct)} % missing values.`);
    else if (c.missing_pct >= 5) out.push(`\`${c.name}\`: ${fmt(c.missing_pct)} % missing values (moderate).`);
    if (c.constant) out.push(`\`${c.name}\` has a single value – carries no information.`);
    if (c.id_like) out.push(`\`${c.name}\` is unique in every row – probably an identifier.`);
    if (c.type === "numeric") {
      if (Math.abs(c.skew || 0) >= 2) out.push(`\`${c.name}\` is strongly skewed (skew ${fmt(c.skew)}) – prefer the median (${fmt(c.median)}) over the mean (${fmt(c.mean)}).`);
      const nonNull = s.rows - c.missing;
      if (c.outliers && nonNull && c.outliers / nonNull >= 0.01) out.push(`\`${c.name}\`: ${c.outliers} outlier(s) outside 1.5 × IQR (max ${fmt(c.max)}).`);
    }
  }
  for (const [a, b, r] of s.correlations) {
    out.push(`\`${a}\` and \`${b}\` are ${r > 0 ? "positively" : "negatively"} correlated (r = ${fmt(r)})${Math.abs(r) >= 0.98 ? " – one may be derived from the other" : ""}.`);
  }
  return out;
}

function render(s) {
  const cols = s.columns_detail;
  const numeric = cols.filter((c) => c.type === "numeric");
  const text = cols.filter((c) => c.type === "text");
  const dates = cols.filter((c) => c.type === "date");
  const f = findings(s);
  const notes = (c) => [c.id_like ? "identifier?" : "", c.constant ? "constant" : ""].filter(Boolean).join(", ");
  return [
    `# Data report: \`${s.file}\``,
    "",
    `- Rows: **${fmt(s.rows)}**${s.sampled ? " (sample)" : ""}`,
    `- Columns: **${s.columns}** (${numeric.length} numeric, ${text.length} text, ${dates.length} date, ${cols.length - numeric.length - text.length - dates.length} other)`,
    `- Separator: \`${s.separator === "\t" ? "\\t" : s.separator}\` · duplicate rows: ${fmt(s.duplicate_rows)}`,
    "",
    "## Findings",
    "",
    f.length ? f.map((x) => "- " + x).join("\n") : "_No notable issues found._",
    "",
    "## Columns",
    "",
    table(["Column", "Type", "Missing %", "Unique", "Notes"], cols.map((c) => [c.name, c.type, fmt(c.missing_pct), fmt(c.unique), notes(c)])),
    "",
    "## Numeric columns",
    "",
    table(["Column", "Min", "Median", "Mean", "Max", "Std", "Skew", "Outliers"],
      numeric.map((c) => [c.name, fmt(c.min), fmt(c.median), fmt(c.mean), fmt(c.max), fmt(c.std), fmt(c.skew), fmt(c.outliers)])),
    "",
    "## Text columns",
    "",
    table(["Column", "Top values (count)", "Avg. length"],
      text.map((c) => [c.name, (c.top || []).map(([v, n]) => `${v} (${n})`).join(", "), fmt(c.avg_length)])),
    "",
    "## Date columns",
    "",
    table(["Column", "From", "To", "Span (days)"], dates.map((c) => [c.name, c.min, c.max, fmt(c.span_days)])),
    "",
    "## Strong correlations (|r| ≥ 0.7)",
    "",
    table(["Column A", "Column B", "r"], s.correlations.map(([a, b, r]) => [a, b, fmt(r)])),
    "",
    "_Generated by the csv-insights skill._",
    "",
  ].join("\n");
}

function main() {
  const args = process.argv.slice(2);
  const outIdx = args.indexOf("--out");
  const out = outIdx >= 0 ? args[outIdx + 1] : null;
  const input = args.find((a, i) => !a.startsWith("--") && (outIdx < 0 || i !== outIdx + 1));
  if (!input) fail("usage: render.js <stats.json> [--out REPORT_PATH]");
  let stats;
  try {
    stats = JSON.parse(fs.readFileSync(resolve(input), "utf8"));
  } catch (e) {
    fail(`cannot read the statistics: ${e.message}`);
  }
  if (!stats || !Array.isArray(stats.columns_detail)) fail("not a csv-insights statistics file (run analyze.py first)");
  const md = render(stats);
  if (out) {
    if (!LIVE) fail("--out needs the live workspace (your key does not mount it); save stdout with write_file");
    const target = path.join(LIVE, ...out.split("/").filter((x) => x && x !== "." && x !== ".."));
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, md);
    console.log(JSON.stringify({ written: out, bytes: Buffer.byteLength(md) }));
  } else {
    process.stdout.write(md);
  }
}

main();
