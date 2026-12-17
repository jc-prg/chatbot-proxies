"use strict";

const $ = (id) => document.getElementById(id);
const state = { token: sessionStorage.getItem("adminToken") || "", config: null, keys: [], editing: null,
  logOffset: 0, logLimit: 100, logTotal: 0, dirPath: "" };

// ---------------------------------------------------------------- helpers

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined) e.append(c instanceof Node ? c : String(c));
  return e;
}

const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : "–");
const lines = (s) => s.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);
const numOrNull = (v) => (v === "" ? null : Number(v));

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: { "Authorization": "Bearer " + state.token, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (res.status === 401) { logout(); throw new Error("Not signed in"); }
  if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
  return data;
}

// ---------------------------------------------------------------- views

function show(view) {
  for (const v of ["login", "keys", "edit", "servers", "server-edit", "logs", "config"]) $("view-" + v).hidden = v !== view;
  document.querySelectorAll("#nav .tab").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === view || (view === "edit" && b.dataset.view === "keys")
      || (view === "server-edit" && b.dataset.view === "servers")));
}

function logout() {
  sessionStorage.removeItem("adminToken");
  state.token = "";
  $("nav").hidden = true;
  show("login");
}

async function start() {
  try {
    state.config = await api("GET", "/api/config");
  } catch (e) {
    $("login-error").textContent = e.message;
    return logout();
  }
  $("nav").hidden = false;
  const toolSel = $("l-tool");
  toolSel.replaceChildren(el("option", { value: "" }, "Any tool"),
    ...state.config.tools.map((t) => el("option", { value: t.name }, t.name)));
  renderConfig();
  await loadServers();
  await loadKeys();
  show("keys");
}

// ---------------------------------------------------------------- keys

async function loadKeys() {
  state.keys = (await api("GET", "/api/keys")).keys;
  const body = $("keys-body");
  body.replaceChildren();
  if (!state.keys.length) {
    body.append(el("tr", {}, el("td", { colspan: 9, class: "muted" }, "No keys yet. Create one with “New key”.")));
  }
  for (const k of state.keys) {
    const expired = k.expires_at && k.expires_at * 1000 < Date.now();
    const status = !k.enabled ? el("span", { class: "badge off" }, "disabled")
      : expired ? el("span", { class: "badge off" }, "expired") : el("span", { class: "badge ok" }, "active");
    body.append(el("tr", {},
      el("td", {}, el("strong", {}, k.name), k.description ? el("div", { class: "muted small" }, k.description) : null),
      el("td", {}, el("code", {}, k.prefix + "…")),
      el("td", {}, k.rights.mode === "read_write" ? "read & write" : "read-only"),
      el("td", {}, k.rights.subdir ? el("code", {}, k.rights.subdir) : el("span", { class: "muted" }, "(all)")),
      el("td", {}, k.rights.tools === null ? "all" : `${k.rights.tools.length} selected`,
        k.rights.skills ? el("div", { class: "muted small" },
          k.rights.skills === true ? "+ all skills" : `+ ${k.rights.skills.length} skill(s)`) : null,
        (k.rights.mcp_servers || []).length ? el("div", { class: "muted small" },
          "+ MCP: " + k.rights.mcp_servers.join(", ")) : null,
        k.rights.run_code ? el("div", { class: "muted small" }, "+ code" + [
          k.rights.run_workspace ? "live workspace" : "", k.rights.run_local_network ? "local network" : "",
          k.rights.run_internet ? "internet" : ""].filter(Boolean).map((g) => " · " + g).join("")) : null),
      el("td", {}, status, k.expires_at ? el("div", { class: "muted small" }, "until " + fmtTime(k.expires_at)) : null),
      el("td", {}, fmtTime(k.last_used_at)),
      el("td", {}, `${k.calls_24h} / `, el("span", { class: k.failures_24h ? "error" : "" }, k.failures_24h)),
      el("td", {},
        el("button", { onclick: () => openEditor(k) }, "Edit"), " ",
        el("button", { onclick: () => showLogsFor(k.id) }, "Logs"), " ",
        el("button", { onclick: () => toggleKey(k) }, k.enabled ? "Disable" : "Enable"))));
  }
  const sel = $("l-key");
  const cur = sel.value;
  sel.replaceChildren(el("option", { value: "" }, "All keys"), el("option", { value: "none" }, "Unauthenticated"),
    ...state.keys.map((k) => el("option", { value: k.id }, `${k.name} (${k.prefix}…)`)));
  sel.value = cur;
}

async function toggleKey(k) {
  await api("PATCH", `/api/keys/${k.id}`, { enabled: !k.enabled });
  await loadKeys();
}

function showSecret(secret) {
  $("secret-value").textContent = secret;
  $("secret-box").hidden = false;
}

function toLocalInput(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function renderToolChecks(selected) {
  const box = $("f-tools");
  box.replaceChildren();
  const cats = {};
  for (const t of state.config.tools) (cats[t.category] ||= []).push(t);
  for (const [cat, tools] of Object.entries(cats)) {
    box.append(el("h4", {}, cat));
    for (const t of tools) {
      box.append(el("label", { title: t.description },
        el("input", { type: "checkbox", value: t.name, checked: selected === null || selected.includes(t.name) }),
        t.name, t.writes ? el("span", { class: "w" }, "write") : null));
    }
  }
  $("f-alltools").checked = selected === null;
  syncAllTools();
}

// the script grants only matter with "Allow running code"
function syncGrants() {
  const on = $("f-runcode").checked;
  $("f-grants").classList.toggle("off", !on);
  $("f-grants").querySelectorAll("input").forEach((i) => { i.disabled = !on; });
}

function syncAllTools() {
  const all = $("f-alltools").checked;
  $("f-tools").querySelectorAll("input").forEach((i) => { i.disabled = all; if (all) i.checked = true; });
}

function openEditor(k) {
  state.editing = k || null;
  const r = k ? k.rights : state.config.default_rights;
  $("edit-title").textContent = k ? `Edit key “${k.name}”` : "New key";
  $("f-name").value = k ? k.name : "";
  $("f-description").value = k ? k.description : "";
  $("f-expires").value = toLocalInput(k && k.expires_at);
  $("f-enabled").checked = k ? k.enabled : true;
  $("f-mode").value = r.mode;
  $("f-subdir").value = r.subdir || "";
  $("f-excludes").value = (r.extra_excludes || []).join("\n");
  $("f-urlallow").value = (r.url_allow || []).join("\n");
  $("f-urldeny").value = (r.url_deny || []).join("\n");
  $("f-maxread").value = r.max_read_bytes ?? "";
  $("f-maxwrite").value = r.max_write_bytes ?? "";
  $("f-maxdownload").value = r.max_download_bytes ?? "";
  renderToolChecks(r.tools);
  renderServerChecks(r.mcp_servers || []);
  $("f-runcode").checked = !!r.run_code;
  $("f-runws").checked = !!r.run_workspace;
  $("f-runlocal").checked = !!r.run_local_network;
  $("f-runinet").checked = !!r.run_internet;
  syncGrants();
  $("f-runcode-off").hidden = !!state.config.config.runner_enabled;
  const sk = r.skills;
  $("f-skills-mode").value = sk === true ? "all" : Array.isArray(sk) && sk.length ? "list" : "off";
  state.skillNames = Array.isArray(sk) ? sk : [];
  state.skillsFound = [];
  state.skillWarnings = [];
  renderSkills();
  if (k) loadKeySkills(k.id);
  $("edit-danger").hidden = !k;
  $("edit-error").textContent = "";
  $("dir-picker").hidden = true;
  show("edit");
}

function collectForm() {
  const tools = $("f-alltools").checked ? null
    : [...$("f-tools").querySelectorAll("input:checked")].map((i) => i.value);
  const expires = $("f-expires").value;
  return {
    name: $("f-name").value.trim(),
    description: $("f-description").value.trim(),
    enabled: $("f-enabled").checked,
    expires_at: expires ? new Date(expires).getTime() / 1000 : null,
    rights: {
      mode: $("f-mode").value,
      subdir: $("f-subdir").value.trim(),
      tools,
      extra_excludes: lines($("f-excludes").value),
      url_allow: lines($("f-urlallow").value),
      url_deny: lines($("f-urldeny").value),
      max_read_bytes: numOrNull($("f-maxread").value),
      max_write_bytes: numOrNull($("f-maxwrite").value),
      max_download_bytes: numOrNull($("f-maxdownload").value),
      run_code: $("f-runcode").checked,
      run_workspace: $("f-runws").checked,
      run_local_network: $("f-runlocal").checked,
      run_internet: $("f-runinet").checked,
      skills: collectSkills(),
      mcp_servers: [...$("f-servers").querySelectorAll("input:checked")].map((i) => i.value),
    },
  };
}

async function saveKey(ev) {
  ev.preventDefault();
  $("edit-error").textContent = "";
  try {
    const data = collectForm();
    if (state.editing) {
      await api("PATCH", `/api/keys/${state.editing.id}`, data);
    } else {
      const res = await api("POST", "/api/keys", data);
      showSecret(res.secret);
    }
    await loadKeys();
    show("keys");
  } catch (e) {
    $("edit-error").textContent = e.message;
  }
}

async function rotateKey() {
  if (!confirm("Create a new secret for this key? The old secret stops working immediately.")) return;
  const res = await api("POST", `/api/keys/${state.editing.id}/rotate`);
  showSecret(res.secret);
  await loadKeys();
  show("keys");
}

async function deleteKey() {
  if (!confirm(`Delete key “${state.editing.name}”? Its log entries are kept.`)) return;
  await api("DELETE", `/api/keys/${state.editing.id}`);
  await loadKeys();
  show("keys");
}

// ---------------------------------------------------------------- skills

async function loadKeySkills(id) {
  try {
    const res = await api("GET", `/api/keys/${id}/skills`);
    if (!state.editing || state.editing.id !== id) return;
    state.skillsFound = res.skills;
    state.skillWarnings = res.warnings;
  } catch (e) {
    state.skillWarnings = ["Could not load the skills: " + e.message];
  }
  renderSkills();
}

function renderSkills() {
  const mode = $("f-skills-mode").value;
  const found = state.skillsFound || [];
  const foundNames = found.map((s) => s.name);
  $("f-skills-names-wrap").hidden = mode !== "list";
  $("f-skills-names").value = (state.skillNames || []).filter((n) => !foundNames.includes(n)).join("\n");
  const box = $("f-skills-found");
  box.replaceChildren();
  if (state.editing) {
    box.append(el("h4", {}, found.length ? `Skills found for this key (${found.length})` : "No skills found for this key"));
  } else {
    box.append(el("h4", {}, "Save the key to see the skills found for its subdirectory"));
  }
  for (const s of found) {
    const checked = mode === "all" || (mode === "list" && (state.skillNames || []).includes(s.name));
    box.append(el("label", { title: `${s.description}\n\n${s.location}` },
      el("input", { type: "checkbox", value: s.name, checked, disabled: mode !== "list",
        onchange: (ev) => {
          const names = new Set(state.skillNames || []);
          ev.target.checked ? names.add(s.name) : names.delete(s.name);
          state.skillNames = [...names];
        } }),
      s.name, el("span", { class: "muted small" }, s.origin === "key" ? "key folder" : "workspace")));
  }
  const warns = state.editing ? (state.skillWarnings || []) : [];
  $("f-skills-warn").hidden = !warns.length;
  $("f-skills-warn").replaceChildren(el("strong", {}, "⚠ Skill warnings"),
    el("ul", {}, warns.map((w) => el("li", {}, w))));
}

function collectSkills() {
  const mode = $("f-skills-mode").value;
  if (mode === "off") return false;
  if (mode === "all") return true;
  const names = [...$("f-skills-found").querySelectorAll("input:checked")].map((i) => i.value)
    .concat(lines($("f-skills-names").value));
  if (!names.length) throw new Error("Select at least one skill or choose “off”.");
  return [...new Set(names)];
}

// ---------------------------------------------------------------- subdir picker

async function loadDirs(path) {
  try {
    const res = await api("GET", "/api/dirs?path=" + encodeURIComponent(path));
    state.dirPath = res.path;
    $("dir-current").textContent = "/" + res.path;
    $("dir-list").replaceChildren(...(res.dirs.length ? res.dirs.map((d) =>
      el("li", { onclick: () => loadDirs(res.path ? `${res.path}/${d}` : d) }, "📁 " + d))
      : [el("li", { class: "muted" }, "(no subdirectories)")]));
  } catch (e) {
    $("edit-error").textContent = e.message;
  }
}

// ---------------------------------------------------------------- other MCP servers

async function loadServers() {
  state.servers = (await api("GET", "/api/mcp-servers")).servers;
  const body = $("servers-body");
  body.replaceChildren();
  if (!state.servers.length) {
    body.append(el("tr", {}, el("td", { colspan: 6, class: "muted" }, "No MCP servers yet. Add one with “New MCP server”.")));
  }
  for (const s of state.servers) {
    body.append(el("tr", {},
      el("td", {}, el("strong", {}, s.name), s.description ? el("div", { class: "muted small" }, s.description) : null),
      el("td", {}, el("code", {}, s.url)),
      el("td", {}, s.headers.length ? s.headers.map((h) => el("div", {}, el("code", {}, h.name),
        el("span", { class: "muted small" }, h.env ? " (from environment)" : " (stored)"))) : el("span", { class: "muted" }, "–")),
      el("td", {}, s.enabled ? el("span", { class: "badge ok" }, "enabled") : el("span", { class: "badge off" }, "disabled")),
      el("td", {}, s.keys.length ? s.keys.map((k) => k.name).join(", ") : el("span", { class: "muted" }, "none")),
      el("td", {},
        el("button", { onclick: () => testServer(s) }, "Test"), " ",
        el("button", { onclick: () => openServerEditor(s) }, "Edit"))));
  }
}

function renderServerChecks(selected) {
  const box = $("f-servers");
  const servers = state.servers || [];
  box.replaceChildren(...(servers.length ? servers.map((s) => el("label", { title: s.description || s.url },
    el("input", { type: "checkbox", value: s.name, checked: selected.includes(s.name) }),
    s.name, s.enabled ? null : el("span", { class: "w" }, "disabled")))
    : [el("span", { class: "muted small" }, "No MCP servers defined (tab “MCP servers”).")]));
  // granted servers that no longer exist are dropped on save
}

async function testServer(s) {
  const box = $("server-test");
  box.hidden = false;
  box.replaceChildren(el("strong", {}, `Testing “${s.name}”…`));
  try {
    const res = await api("POST", `/api/mcp-servers/${encodeURIComponent(s.name)}/test`);
    if (!res.ok) {
      box.replaceChildren(el("strong", { class: "error" }, `“${s.name}”: ${res.error}`), el("div", { class: "muted small" }, `${res.duration_ms} ms`));
      return;
    }
    const info = res.server_info ? `${res.server_info.name} ${res.server_info.version || ""}`.trim() : "";
    box.replaceChildren(
      el("strong", {}, `“${s.name}” works – ${res.tools.length} tool(s)`),
      el("span", { class: "muted small" }, ` ${info ? "· " + info + " " : ""}· ${res.duration_ms} ms`),
      el("ul", {}, res.tools.map((t) => el("li", {},
        t.exposed_as ? el("code", {}, t.exposed_as) : el("span", { class: "error" }, `${t.name} (name too long – not offered)`),
        t.read_only ? el("span", { class: "muted small" }, " read-only") : null,
        t.description ? el("div", { class: "muted small" }, t.description) : null))));
  } catch (e) {
    box.replaceChildren(el("strong", { class: "error" }, e.message));
  }
}

function headerRow(h) {
  const row = el("div", { class: "header-row" },
    el("input", { placeholder: "Authorization", value: h ? h.name : "", "data-role": "name", "aria-label": "Header name" }),
    el("input", { type: "password", autocomplete: "new-password", "data-role": "value",
      "aria-label": "Header value",
      placeholder: h ? (h.env ? "value from environment – type to replace" : "stored – type to replace") : "Bearer <access key>" }),
    el("button", { type: "button", onclick: () => row.remove() }, "Remove"));
  return row;
}

function openServerEditor(s) {
  state.editingServer = s || null;
  $("s-title").textContent = s ? `Edit MCP server “${s.name}”` : "New MCP server";
  $("s-name").value = s ? s.name : "";
  $("s-name").readOnly = !!s;
  $("s-url").value = s ? s.url : "";
  $("s-description").value = s ? s.description : "";
  $("s-timeout").value = s ? s.timeout : 60;
  $("s-enabled").checked = s ? s.enabled : true;
  $("s-headers").replaceChildren(...(s ? s.headers.map(headerRow) : [headerRow(null)]));
  $("s-danger").hidden = !s;
  $("s-error").textContent = "";
  show("server-edit");
}

async function saveServer(ev) {
  ev.preventDefault();
  $("s-error").textContent = "";
  // an empty value keeps the stored value (null); a row without a name is ignored
  const headers = [...$("s-headers").querySelectorAll(".header-row")].map((r) => ({
    name: r.querySelector('[data-role="name"]').value.trim(),
    value: r.querySelector('[data-role="value"]').value || null,
  })).filter((h) => h.name);
  const data = { url: $("s-url").value.trim(), description: $("s-description").value.trim(),
    timeout: Number($("s-timeout").value) || 60, enabled: $("s-enabled").checked, headers };
  try {
    if (state.editingServer) await api("PATCH", `/api/mcp-servers/${encodeURIComponent(state.editingServer.name)}`, data);
    else await api("POST", "/api/mcp-servers", { name: $("s-name").value.trim(), ...data });
    await loadServers();
    show("servers");
    testServer(state.servers.find((x) => x.name === (state.editingServer ? state.editingServer.name : $("s-name").value.trim())));
  } catch (e) {
    $("s-error").textContent = e.message;
  }
}

async function deleteServer() {
  const s = state.editingServer;
  if (!confirm(`Delete MCP server “${s.name}”? It is removed from all keys (${s.keys.length}).`)) return;
  await api("DELETE", `/api/mcp-servers/${encodeURIComponent(s.name)}`);
  await loadServers();
  await loadKeys();
  show("servers");
}

// ---------------------------------------------------------------- logs

function showLogsFor(keyId) {
  $("l-key").value = String(keyId);
  state.logOffset = 0;
  show("logs");
  loadLogs();
}

function argsText(args) {
  if (!args) return "";
  return Object.entries(args).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join("  ");
}

async function loadLogs() {
  const q = new URLSearchParams({ limit: state.logLimit, offset: state.logOffset });
  for (const [id, name] of [["l-key", "key_id"], ["l-status", "status"], ["l-tool", "tool"]]) {
    if ($(id).value) q.set(name, $(id).value);
  }
  const res = await api("GET", "/api/logs?" + q);
  state.logTotal = res.total;
  const names = Object.fromEntries(state.keys.map((k) => [k.id, k.name]));
  $("logs-body").replaceChildren(...(res.logs.length ? res.logs.map((l) =>
    el("tr", { class: l.status !== "ok" ? "failed" : "" },
      el("td", {}, fmtTime(l.ts)),
      el("td", {}, l.key_id ? (names[l.key_id] || `#${l.key_id} (deleted)`) : el("span", { class: "muted" }, l.key_prefix || "–")),
      el("td", {}, l.event),
      el("td", {}, l.tool || ""),
      el("td", { class: "args" }, argsText(l.args)),
      el("td", {}, el("span", { class: "badge " + l.status }, l.status)),
      el("td", {}, l.error || ""),
      el("td", {}, l.duration_ms ?? ""),
      el("td", {}, l.bytes ?? ""),
      el("td", {}, l.client_ip || "")))
    : [el("tr", {}, el("td", { colspan: 10, class: "muted" }, "No log entries."))]));
  const from = res.total ? state.logOffset + 1 : 0;
  $("l-info").textContent = `${from}–${state.logOffset + res.logs.length} of ${res.total}`;
  $("l-prev").disabled = state.logOffset === 0;
  $("l-next").disabled = state.logOffset + res.logs.length >= res.total;
}

// ---------------------------------------------------------------- config

function renderConfig() {
  const rows = Object.entries(state.config.config).map(([k, v]) =>
    el("tr", {}, el("td", {}, k), el("td", {}, el("code", {}, Array.isArray(v) ? v.join(", ") : String(v)))));
  $("config-body").replaceChildren(...rows);
}

// ---------------------------------------------------------------- wiring

$("login-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  state.token = $("login-token").value.trim();
  sessionStorage.setItem("adminToken", state.token);
  $("login-error").textContent = "";
  start();
});
$("logout").addEventListener("click", logout);
document.querySelectorAll("#nav .tab").forEach((b) => b.addEventListener("click", () => {
  show(b.dataset.view);
  if (b.dataset.view === "logs") { state.logOffset = 0; loadLogs(); }
  if (b.dataset.view === "keys") loadKeys();
  if (b.dataset.view === "servers") { $("server-test").hidden = true; loadServers(); }
}));
$("new-server").addEventListener("click", () => openServerEditor(null));
$("server-form").addEventListener("submit", saveServer);
$("s-cancel").addEventListener("click", () => show("servers"));
$("s-delete").addEventListener("click", deleteServer);
$("s-add-header").addEventListener("click", () => $("s-headers").append(headerRow(null)));
$("new-key").addEventListener("click", () => openEditor(null));
$("edit-form").addEventListener("submit", saveKey);
$("edit-cancel").addEventListener("click", () => show("keys"));
$("edit-rotate").addEventListener("click", rotateKey);
$("edit-delete").addEventListener("click", deleteKey);
$("f-alltools").addEventListener("change", syncAllTools);
$("f-runcode").addEventListener("change", syncGrants);
$("f-skills-mode").addEventListener("change", () => {
  state.skillNames = [...new Set((state.skillNames || []).concat(lines($("f-skills-names").value)))];
  renderSkills();
});
$("pick-subdir").addEventListener("click", () => { $("dir-picker").hidden = false; loadDirs($("f-subdir").value.trim()); });
$("dir-up").addEventListener("click", () => loadDirs(state.dirPath.split("/").slice(0, -1).join("/")));
$("dir-choose").addEventListener("click", () => { $("f-subdir").value = state.dirPath; $("dir-picker").hidden = true; });
$("secret-copy").addEventListener("click", () => navigator.clipboard.writeText($("secret-value").textContent));
$("secret-close").addEventListener("click", () => { $("secret-box").hidden = true; $("secret-value").textContent = ""; });
$("log-filter").addEventListener("submit", (ev) => { ev.preventDefault(); state.logOffset = 0; loadLogs(); });
$("l-refresh").addEventListener("click", loadLogs);
$("l-prev").addEventListener("click", () => { state.logOffset = Math.max(0, state.logOffset - state.logLimit); loadLogs(); });
$("l-next").addEventListener("click", () => { state.logOffset += state.logLimit; loadLogs(); });

if (state.token) start(); else show("login");
