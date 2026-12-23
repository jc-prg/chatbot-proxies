"use strict";

const $ = (id) => document.getElementById(id);
const state = { token: sessionStorage.getItem("adminToken") || "", config: null, keys: [], editing: null,
  logOffset: 0, logLimit: 100, logTotal: 0, dirPath: "", logSession: "", session: null };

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

// icon buttons: the label is the tooltip (title) and the accessible name; path data on a 24×24 grid (stroked)
const ICONS = {
  edit: "M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4",
  copy: "M9 9h11v11H9zM5 15H4V4h11v1",
  logs: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01",
  disable: "M12 3v9M6.3 6.3a8 8 0 1 0 11.4 0",
  enable: "M8 5v14l11-7z",
  test: "M14 3h7v7M21 3l-9 9M19 14v6H4V5h6",
  plug: "M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4",
  open: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6",
};
function iconButton(icon, label, attrs = {}) {
  const b = el("button", { type: "button", "aria-label": label, title: label, ...attrs,
    class: "icon-btn" + (attrs.class ? " " + attrs.class : "") });
  b.innerHTML = `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="${ICONS[icon]}" fill="none"`
    + ` stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  return b;
}

const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : "–");
const fmtUptime = (sec) => {
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
  return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : m ? `${m} min` : "< 1 min";
};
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

const VIEW_TITLES = { overview: "Overview", keys: "Access keys", edit: "Access keys", servers: "MCP servers",
  "server-edit": "MCP servers", sessions: "Sessions", session: "Sessions", logs: "Logs", config: "Server config", login: "" };

function show(view) {
  document.body.classList.toggle("editing", view === "edit");   // fixed editor frame, see style.css
  $("view-title").textContent = VIEW_TITLES[view] || "";
  closeMenu();
  // remembered for a page reload; editors and detail views fall back to their list
  const parent = { edit: "keys", "server-edit": "servers", session: "sessions" }[view] || view;
  if (view !== "login") sessionStorage.setItem("adminView", parent);
  else { loadLoginInfo(); setTimeout(() => $("login-token").focus(), 0); }
  for (const v of ["login", "overview", "keys", "edit", "servers", "server-edit", "sessions", "session", "logs", "config"]) $("view-" + v).hidden = v !== view;
  document.querySelectorAll("#nav .tab").forEach((b) =>
    b.classList.toggle("active", b.dataset.view === view || (view === "edit" && b.dataset.view === "keys")
      || (view === "server-edit" && b.dataset.view === "servers") || (view === "session" && b.dataset.view === "sessions")));
}

// the login dialog's footer: version and reachability from the public /health endpoint
async function loadLoginInfo() {
  const status = $("login-status");
  try {
    const res = await fetch("/health", { cache: "no-store" });
    const data = await res.json();
    $("login-version").textContent = data.version ? `Ollama Proxy Admin v${data.version}` : "Ollama Proxy Admin";
    status.className = "login-status ok";
    status.textContent = "server running";
  } catch {
    status.className = "login-status down";
    status.textContent = "server not reachable";
  }
}

function logout() {
  sessionStorage.removeItem("adminToken");
  state.token = "";
  $("menu-wrap").hidden = true;
  show("login");
}

async function start() {
  try {
    state.config = await api("GET", "/api/config");
  } catch (e) {
    $("login-error").textContent = e.message;
    return logout();
  }
  $("menu-wrap").hidden = false;
  const toolSel = $("l-tool");
  toolSel.replaceChildren(el("option", { value: "" }, "Any tool"),
    ...state.config.tools.map((t) => el("option", { value: t.name }, t.name)));
  renderConfig();
  await loadServers();
  const saved = sessionStorage.getItem("adminView");
  navigate(saved && $("view-" + saved) && saved !== "login" ? saved : "overview");
  loadKeys();
}

// ---------------------------------------------------------------- keys

async function loadKeys() {
  state.keys = (await api("GET", "/api/keys")).keys;
  const body = $("keys-body");
  body.replaceChildren();
  if (!state.keys.length) {
    body.append(el("tr", {}, el("td", { colspan: 6, class: "muted" }, "No keys yet. Create one with “New key”.")));
  }
  for (const k of state.keys) {
    const expired = k.expires_at && k.expires_at * 1000 < Date.now();
    const status = !k.enabled ? el("span", { class: "badge off" }, "disabled")
      : expired ? el("span", { class: "badge off" }, "expired") : el("span", { class: "badge ok" }, "active");
    body.append(el("tr", {},
      el("td", { class: "name" }, el("strong", {}, k.name), " ", el("code", { class: "muted small" }, k.prefix + "…"),
        k.description ? el("div", { class: "muted small" }, k.description) : null),
      el("td", {}, el("div", {}, k.rights.mode === "read_write" ? "read & write" : "read-only"),
        el("div", { class: "small" }, el("span", { class: "muted" }, "Folder: "),
          el("code", {}, k.rights.folder || k.folder || "?"),
          k.rights.folder ? el("span", { class: "muted" }, " (custom)") : null),
        fileModesNote(k.rights.file_mode, k.rights.session_ttl_days)),
      el("td", {}, k.rights.tools === null ? "all" : `${k.rights.tools.length} selected`,
        k.rights.skills ? el("div", { class: "muted small" },
          (k.rights.skills === true ? "+ all skills" : `+ ${k.rights.skills.length} skill(s)`)
          + (k.rights.create_skills ? " · may create" : "")) : null,
        (k.rights.mcp_servers || []).length ? el("div", { class: "muted small" },
          "+ MCP: " + k.rights.mcp_servers.join(", ")) : null,
        Array.isArray(k.rights.models) ? el("div", { class: "muted small" },
          k.rights.models.length ? "+ models: " + k.rights.models.join(", ") : "+ models: none") : null,
        k.rights.run_code ? el("div", { class: "muted small" }, "+ code" + [
          k.rights.run_workspace ? "live workspace" : "", k.rights.run_local_network ? "local network" : "",
          k.rights.run_internet ? "internet" : ""].filter(Boolean).map((g) => " · " + g).join("")) : null),
      el("td", {}, status, k.expires_at ? el("div", { class: "muted small" }, "until " + fmtTime(k.expires_at)) : null,
        el("div", { class: "muted small" }, k.last_used_at ? "used " + fmtTime(k.last_used_at) : "never used")),
      el("td", { class: "num" }, `${k.calls_24h} / `, el("span", { class: k.failures_24h ? "error" : "" }, k.failures_24h)),
      el("td", { class: "actions" },
        iconButton("edit", "Edit", { onclick: () => openEditor(k) }),
        iconButton("copy", "Copy – a new key with the same settings", { onclick: () => openEditor(null, k) }),
        iconButton("logs", "Logs of this key", { onclick: () => showLogsFor(k.id) }),
        iconButton(k.enabled ? "disable" : "enable", k.enabled ? "Disable" : "Enable", { onclick: () => toggleKey(k) }),
        testClientButton(k, expired))));
  }
  const sel = $("l-key");
  const cur = sel.value;
  sel.replaceChildren(el("option", { value: "" }, "All keys"), el("option", { value: "none" }, "Unauthenticated"),
    ...state.keys.map((k) => el("option", { value: k.id }, `${k.name} (${k.prefix}…)`)));
  sel.value = cur;
  const ss = $("sess-key");
  const scur = ss.value;
  ss.replaceChildren(el("option", { value: "" }, "All keys"),
    ...state.keys.map((k) => el("option", { value: k.id }, `${k.name} (${k.prefix}…)`)));
  ss.value = scur;
}

function fileModesNote(mode, ttl) {
  if (mode !== "session") return null;
  return el("div", { class: "muted small" }, "session mode" + (ttl ? ` (${ttl} d)` : ""));
}

// "Test client": the proxy's test client in a new tab, acting with this key's rights (a short-lived test session
// token replaces the proxy key and the MCP key; it is passed in the URL fragment, which is never sent to a server).
function testClientButton(k, expired) {
  const why = !state.config.config.test_sessions_enabled
    ? "Test sessions are off: set TEST_SESSION_SECRET (scripts/init-env.sh) and restart the stack"
    : !k.enabled ? "The key is disabled" : expired ? "The key has expired" : null;
  const b = iconButton("test", why ? "Test client: " + why
    : "Test client – opens the proxy's test client with this key's rights (no proxy key or MCP key needed)",
    { onclick: () => openTestClient(k), disabled: !!why });
  return b;
}

async function openTestClient(k) {
  $("keys-error").textContent = "";
  const win = window.open("about:blank", "_blank");   // opened right away, so popup blockers allow it
  try {
    const s = await api("POST", `/api/keys/${k.id}/test-session`);
    const base = s.proxy_url || `${location.protocol}//${location.hostname}:${s.proxy_port}`;
    const frag = new URLSearchParams({ session: s.token, name: s.key.name, exp: String(s.expires_at) });
    const url = `${base}/#${frag}`;
    if (win) { win.opener = null; win.location.href = url; } else window.open(url, "_blank", "noopener");
  } catch (e) {
    if (win) win.close();
    $("keys-error").textContent = `Test client for “${k.name}”: ${e.message}`;
  }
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
    const group = el("div", { class: "tool-group" }, el("h4", {}, cat));
    for (const t of tools) {
      group.append(el("label", { title: t.description },
        el("input", { type: "checkbox", value: t.name, checked: selected === null || selected.includes(t.name) }),
        t.name, t.writes ? el("span", { class: "w" }, "write") : null));
    }
    box.append(group);
  }
  $("f-alltools").checked = selected === null;
  syncAllTools();
}

// ---------------------------------------------------------------- key editor layout: overview, sections, changes

const SECTIONS = { general: "General", access: "Workspace access", tools: "Tools", code: "Running code",
  skills: "Skills", servers: "Other MCP servers", models: "Models", restrictions: "Restrictions", limits: "Limits" };
const COLLAPSED_KEY = "keyEditorCollapsed";
const VIEW_KEY = "keyEditorView";   // "one" (default): only the selected section is open; "free": each on its own
const fmtBytes = (n) => n >= 1e6 ? `${+(n / 1e6).toFixed(1)} MB` : n >= 1e3 ? `${+(n / 1e3).toFixed(1)} kB` : `${n} B`;

function checkedTools() {
  return [...$("f-tools").querySelectorAll("input:checked")].map((i) => i.value);
}

// one-line summary per section: [text, risky?]
function sectionSummaries() {
  const cfg = state.config;
  const rw = $("f-mode").value === "read_write";
  const exp = $("f-expires").value;
  const all = $("f-alltools").checked;
  const tools = checkedTools();
  const writes = cfg.tools.filter((t) => t.writes).map((t) => t.name);
  const selWrites = all ? writes : tools.filter((t) => writes.includes(t));
  const grants = [["f-runws", "live workspace"], ["f-runlocal", "local network"], ["f-runinet", "internet"]]
    .filter(([id]) => $(id).checked).map(([, n]) => n);
  const skillsMode = $("f-skills-mode").value;
  let skillCount = 0;
  if (skillsMode === "list") {
    skillCount = new Set([...$("f-skills-found").querySelectorAll("input:checked")].map((i) => i.value)
      .concat(lines($("f-skills-names").value))).size;
  }
  const servers = [...$("f-servers").querySelectorAll("input:checked")].map((i) => i.value);
  const allModels = $("f-allmodels").checked;
  const modelNames = allModels ? [] : selectedModelNames();
  const ex = lines($("f-excludes").value).length, allow = lines($("f-urlallow").value).length,
    deny = lines($("f-urldeny").value).length;
  const limits = [["f-maxread", "read"], ["f-maxwrite", "write"], ["f-maxdownload", "download"]]
    .filter(([id]) => $(id).value).map(([id, n]) => `${n} ${fmtBytes(Number($(id).value))}`);
  return {
    general: [[$("f-enabled").checked ? "enabled" : "disabled",
      exp ? "expires " + new Date(exp).toLocaleString() : "never expires"].join(" · "), !$("f-enabled").checked],
    access: [(rw ? "read & write" : "read-only") + " · "
      + ($("f-subdir").value.trim() ? "/" + $("f-subdir").value.trim() : "own folder"
        + (state.editing && state.editing.folder ? " " + state.editing.folder : ""))
      + (state.subdirMissing ? " (missing!)" : "")
      + ($("f-fm-session").checked ? " · session mode"
        + ` (${$("f-session-ttl").value ? $("f-session-ttl").value + " d" : "default"})` : " · workspace mode"),
      !!state.subdirMissing || !collectFileModes().length],
    tools: [all ? "all tools" : `${tools.length} of ${$("f-tools").querySelectorAll("input").length} selected`
      + (selWrites.length ? (rw ? ` · ${selWrites.length} write` : " · write tools inactive (read-only)") : ""), false],
    code: [!$("f-runcode").checked ? "off" : !cfg.config.runner_enabled ? "on – runner not configured"
      : "on" + (grants.length ? " · " + grants.join(" · ") : " · sandbox copy, no network"),
      $("f-runcode").checked && grants.length > 0],
    skills: [(skillsMode === "off" ? "off" : skillsMode === "all" ? "all skills" : `${skillCount} selected`)
      + (skillsMode !== "off" && $("f-createskills").checked ? " · may create" : ""), false],
    servers: [servers.length ? servers.join(", ") : (state.servers || []).length ? "none" : "none defined", false],
    models: [allModels ? "all models" : `${modelNames.length}${state.ollamaModels?.length ? ` of ${state.ollamaModels.length}` : ""} selected`, false],
    restrictions: [ex || allow || deny ? [ex ? `${ex} excluded` : "", allow ? `allow ${allow} host(s)` : "",
      deny ? `deny ${deny} host(s)` : ""].filter(Boolean).join(" · ") : "none", false],
    limits: [limits.length ? limits.join(" · ") : "server limits", false],
  };
}

function updateOverview() {
  if (!state.config || $("view-edit").hidden) return;
  const sums = sectionSummaries();
  const base = state.editorBaseline || {};
  const now = editorSnapshot();
  const nav = $("edit-nav");
  if (!nav.childElementCount) {
    nav.append(el("div", { class: "muted small", style: "padding: 4px 8px 6px" }, "Overview"),
      ...Object.entries(SECTIONS).map(([id, title]) => el("a", { href: "#", "data-sec": id,
        onclick: (ev) => { ev.preventDefault(); gotoSection(id); } },
        el("span", { class: "nav-title" }, title), el("span", { class: "nav-sum" }))));
  }
  for (const [id, [text, risk]] of Object.entries(sums)) {
    const a = nav.querySelector(`a[data-sec="${id}"]`);
    a.querySelector(".nav-sum").textContent = text;
    a.querySelector(".nav-sum").classList.toggle("risk", !!risk);
    a.classList.toggle("changed", !!base[id] && base[id] !== now[id]);
    const head = document.querySelector(`.esec[data-sec="${id}"] .esec-sum`);
    head.textContent = text;
    head.classList.toggle("risk", !!risk);
  }
  const dirty = !!state.editorBaseline && JSON.stringify(base) !== JSON.stringify(now);
  $("edit-dirty").hidden = !dirty;
  const rw = $("f-mode").value === "read_write";
  const writes = state.config.tools.filter((t) => t.writes).map((t) => t.name);
  $("f-tools-rowarn").hidden = rw || $("f-alltools").checked || !checkedTools().some((t) => writes.includes(t));
  $("f-tools-quick").hidden = $("f-alltools").checked;
}

// per-section snapshot of the form values, to mark changed sections and unsaved changes
function editorSnapshot() {
  const out = {};
  document.querySelectorAll("#edit-form .esec").forEach((sec) => {
    out[sec.dataset.sec] = JSON.stringify([...sec.querySelectorAll("input, select, textarea")]
      .filter((i) => !i.closest("#dir-picker"))   // the folder name of "Create folder" is not a key setting
      .map((i) => (i.type === "checkbox" ? i.checked : i.value)));
  });
  return out;
}

function editorDirty() {
  return !!state.editorBaseline && JSON.stringify(state.editorBaseline) !== JSON.stringify(editorSnapshot());
}

function collapsedSections() {
  try { return new Set(JSON.parse(localStorage.getItem(COLLAPSED_KEY)) || ["restrictions", "limits"]); }
  catch { return new Set(); }
}

const editorSections = () => [...document.querySelectorAll("#edit-form .esec")];
const viewMode = () => localStorage.getItem(VIEW_KEY) === "free" ? "free" : "one";

function setCollapsed(sec, collapsed, remember = true) {
  sec.classList.toggle("collapsed", collapsed);
  sec.querySelector(".esec-head").setAttribute("aria-expanded", String(!collapsed));
  if (!remember || viewMode() === "one") return;
  const set = collapsedSections();
  collapsed ? set.add(sec.dataset.sec) : set.delete(sec.dataset.sec);
  localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...set]));
}

// "Show one": open just this section and close the others
function showOnly(id) {
  state.oneOpen = id;
  editorSections().forEach((s) => setCollapsed(s, s.dataset.sec !== id));
  document.querySelectorAll("#edit-nav a").forEach((a) => a.classList.toggle("active", a.dataset.sec === id));
}

function setViewMode(mode, apply) {
  localStorage.setItem(VIEW_KEY, mode);
  $("edit-one").classList.toggle("active", mode === "one");
  $("edit-expand").classList.toggle("active", apply === "expand");
  $("edit-collapse").classList.toggle("active", apply === "collapse");
  if (mode === "one") showOnly(state.oneOpen || "general");
  else if (apply) editorSections().forEach((s) => setCollapsed(s, apply === "collapse"));
}

// sections as they were when the editor opened: one section, or the remembered open/closed states
function applyViewMode() {
  if (viewMode() === "one") return setViewMode("one");
  const collapsed = collapsedSections();
  editorSections().forEach((s) => setCollapsed(s, collapsed.has(s.dataset.sec), false));
  setViewMode("free");
}

// the sections scroll in their own column on wide screens, with the page on narrow ones
function scrollEditorTop() {
  $("edit-main").scrollTop = 0;
  window.scrollTo(0, 0);
}

function gotoSection(id) {
  const sec = document.querySelector(`.esec[data-sec="${id}"]`);
  if (viewMode() === "one") showOnly(id); else setCollapsed(sec, false);
  if (viewMode() === "one") scrollEditorTop();
  else sec.scrollIntoView({ behavior: "smooth", block: "start" });
  sec.classList.add("flash");
  setTimeout(() => sec.classList.remove("flash"), 700);
  document.querySelectorAll("#edit-nav a").forEach((a) => a.classList.toggle("active", a.dataset.sec === id));
}

function initEditorLayout() {
  editorSections().forEach((sec) => {
    const head = sec.querySelector(".esec-head");
    head.tabIndex = 0;
    head.setAttribute("role", "button");
    const toggle = () => {
      if (viewMode() === "one" && sec.classList.contains("collapsed")) showOnly(sec.dataset.sec);
      else setCollapsed(sec, !sec.classList.contains("collapsed"));
    };
    head.addEventListener("click", toggle);
    head.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); toggle(); } });
  });
  $("edit-one").addEventListener("click", () => setViewMode("one"));
  $("edit-expand").addEventListener("click", () => setViewMode("free", "expand"));
  $("edit-collapse").addEventListener("click", () => setViewMode("free", "collapse"));
  $("edit-form").addEventListener("input", updateOverview);
  $("edit-form").addEventListener("change", updateOverview);
  $("f-tools-quick").addEventListener("click", (ev) => {
    const pick = ev.target.dataset && ev.target.dataset.pick;
    if (!pick) return;
    const writes = new Set(state.config.tools.filter((t) => t.writes).map((t) => t.name));
    $("f-tools").querySelectorAll("input").forEach((i) => {
      i.checked = pick === "all" || (pick === "read" && !writes.has(i.value));
    });
    updateOverview();
  });
  window.addEventListener("beforeunload", (ev) => {
    if (!$("view-edit").hidden && editorDirty()) { ev.preventDefault(); ev.returnValue = ""; }
  });
}

function leaveEditor() {
  if (editorDirty() && !confirm("Discard the unsaved changes?")) return;
  state.editorBaseline = null;
  show("keys");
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

// copyOf: a key whose settings the new key starts with ("Copy"); the copy gets its own folder (a custom folder
// cannot be shared) and the source's CLAUDE.md / WORKSPACE.md and .skills/, no files, sessions or temporary tools
function openEditor(k, copyOf) {
  state.editing = k || null;
  state.copyOf = !k && copyOf ? copyOf : null;
  const src = k || state.copyOf;
  const r = src ? src.rights : state.config.default_rights;
  $("edit-title").textContent = k ? `Edit key “${k.name}”` : state.copyOf ? `Copy of key “${state.copyOf.name}”` : "New key";
  $("f-name").value = k ? k.name : state.copyOf ? `${state.copyOf.name} (copy)` : "";
  $("f-description").value = src ? src.description : "";
  $("f-expires").value = toLocalInput(src && src.expires_at);
  $("f-enabled").checked = src ? src.enabled : true;
  $("f-mode").value = r.mode;
  $("f-subdir").value = k ? r.folder || "" : "";
  $("f-copy-note").hidden = !state.copyOf;
  if (state.copyOf) {
    $("f-copy-note").textContent = `Starts with the settings of “${state.copyOf.name}”. The copy gets its own folder`
      + (state.copyOf.rights.folder ? ` (the custom folder “/${state.copyOf.rights.folder}” cannot be shared)` : "")
      + " and its CLAUDE.md / WORKSPACE.md and skills (.skills/); files, sessions and temporary tools are not copied.";
  }
  $("f-fm-directory").checked = r.file_mode !== "session";
  $("f-fm-session").checked = r.file_mode === "session";
  $("f-fm-hint").hidden = true;
  fillSessionTtl(r.session_ttl_days);
  $("f-excludes").value = (r.extra_excludes || []).join("\n");
  $("f-urlallow").value = (r.url_allow || []).join("\n");
  $("f-urldeny").value = (r.url_deny || []).join("\n");
  $("f-maxread").value = r.max_read_bytes ?? "";
  $("f-maxwrite").value = r.max_write_bytes ?? "";
  $("f-maxdownload").value = r.max_download_bytes ?? "";
  renderToolChecks(r.tools);
  renderServerChecks(r.mcp_servers || []);
  const models = r.models ?? null;   // keys from before the right existed have no field: that means all
  $("f-allmodels").checked = models === null;
  state.modelNames = Array.isArray(models) ? [...models] : [];
  renderModelChecks();
  loadOllamaModels();
  $("f-runcode").checked = !!r.run_code;
  $("f-runws").checked = !!r.run_workspace;
  $("f-runlocal").checked = !!r.run_local_network;
  $("f-runinet").checked = !!r.run_internet;
  syncGrants();
  $("f-runcode-off").hidden = !!state.config.config.runner_enabled;
  const sk = r.skills;
  $("f-skills-mode").value = sk === true ? "all" : Array.isArray(sk) && sk.length ? "list" : "off";
  $("f-createskills").checked = !!r.create_skills;
  state.skillNames = Array.isArray(sk) ? sk : [];
  state.skillsFound = [];
  state.skillWarnings = [];
  renderSkills();
  if (src) loadKeySkills(src.id);
  $("edit-danger").hidden = !k;
  $("edit-error").textContent = "";
  $("dir-picker").hidden = true;
  const c = state.config.config;
  $("f-limits-server").textContent = `Server limits: read ${fmtBytes(c.max_read_bytes)} · write ${fmtBytes(c.max_write_bytes)}`
    + ` · download ${fmtBytes(c.max_download_bytes)}. A key can only lower them.`;
  show("edit");
  state.editorBaseline = editorSnapshot();
  updateOverview();
  document.querySelectorAll("#edit-nav a").forEach((a) => a.classList.remove("active"));
  state.oneOpen = "general";
  state.subdirMissing = false;
  $("f-subdir-hint").hidden = true;
  checkSubdir();
  applyViewMode();
  scrollEditorTop();
}

function collectForm() {
  const tools = $("f-alltools").checked ? null
    : [...$("f-tools").querySelectorAll("input:checked")].map((i) => i.value);
  const expires = $("f-expires").value;
  const models = $("f-allmodels").checked ? null : [...new Set(selectedModelNames())];
  return {
    name: $("f-name").value.trim(),
    description: $("f-description").value.trim(),
    enabled: $("f-enabled").checked,
    expires_at: expires ? new Date(expires).getTime() / 1000 : null,
    rights: {
      mode: $("f-mode").value,
      folder: $("f-subdir").value.trim(),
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
      create_skills: $("f-createskills").checked,
      mcp_servers: [...$("f-servers").querySelectorAll("input:checked")].map((i) => i.value),
      file_mode: collectFileModes()[0] === "session" ? "session" : "workspace",
      session_ttl_days: $("f-session-ttl").value ? Number($("f-session-ttl").value) : null,
      models,
    },
  };
}

// "Sessions are deleted after": empty = the server default (SESSION_TTL_DAYS), else 1–30 days
function fillSessionTtl(value) {
  const c = state.config.config, [lo, hi] = c.session_ttl_range || [1, 30];
  const days = (d) => (d === 1 ? "1 day" : `${d} days`);
  const opts = [el("option", { value: "" }, `server default (${days(c.session_ttl_days || 7)})`)];
  for (let d = lo; d <= hi; d++) opts.push(el("option", { value: d }, days(d)));
  $("f-session-ttl").replaceChildren(...opts);
  $("f-session-ttl").value = value ? String(value) : "";
  syncSessionTtl();
}
function syncSessionTtl() {
  $("f-session-ttl").disabled = !$("f-fm-session").checked;
  $("f-ttl-wrap").classList.toggle("muted", !$("f-fm-session").checked);
}

function collectFileModes() {
  return [["f-fm-directory", "directory"], ["f-fm-session", "session"]].filter(([id]) => $(id).checked).map(([, m]) => m);
}

async function saveKey(ev) {
  ev.preventDefault();
  $("edit-error").textContent = "";
  if (!$("f-name").value.trim()) {
    gotoSection("general");
    $("f-name").focus();
    $("edit-error").textContent = "A name is required.";
    return;
  }
  if (!collectFileModes().length) {
    gotoSection("access");
    $("f-fm-hint").hidden = false;
    $("edit-error").textContent = "Choose at least one file mode.";
    return;
  }
  try {
    const data = collectForm();
    if (state.editing) {
      await api("PATCH", `/api/keys/${state.editing.id}`, data);
    } else {
      if (state.copyOf) data.copy_of = state.copyOf.id;
      const res = await api("POST", "/api/keys", data);
      state.copyOf = null;
      showSecret(res.secret);
    }
    state.editorBaseline = null;
    await loadKeys();
    show("keys");
  } catch (e) {
    $("edit-error").textContent = e.message;
  }
}

async function rotateKey() {
  if (!confirm("Create a new secret for this key? The old secret stops working immediately.")) return;
  const res = await api("POST", `/api/keys/${state.editing.id}/rotate`);
  state.editorBaseline = null;
  showSecret(res.secret);
  await loadKeys();
  show("keys");
}

async function deleteKey() {
  if (!confirm(`Delete key “${state.editing.name}”? Its log entries are kept.`)) return;
  const custom = !!state.editing.rights.folder;
  const trash = confirm(custom
    ? `Also move its sessions, skills and temporary tools to .trash/? The files in “/${state.editing.rights.folder}” stay.`
    : `Also move its folder “${state.editing.folder}” (workspace, sessions, skills, temporary tools) to .trash/?`
      + " Cancel keeps the folder.");
  await api("DELETE", `/api/keys/${state.editing.id}` + (trash ? "?delete_data=1" : ""));
  state.editorBaseline = null;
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
  // the found skills add checkboxes: they belong to the loaded state, not to the user's changes
  const untouched = state.editorBaseline && state.editorBaseline.skills === editorSnapshot().skills;
  renderSkills();
  if (untouched) state.editorBaseline.skills = editorSnapshot().skills;
  updateOverview();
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
    box.append(el("h4", {}, "Save the key to see the skills found for its folder"));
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

// ---------------------------------------------------------------- models (the key's "models" right)

const selectedModelNames = () => [...$("f-models").querySelectorAll("input:checked")].map((i) => i.value)
  .concat(lines($("f-modelnames").value));

async function loadOllamaModels() {
  try {
    const res = await api("GET", "/api/ollama-models");
    state.ollamaModels = res.models || [];
    state.ollamaDefault = res.default_model || null;
    state.ollamaError = res.message || null;
  } catch (e) {
    state.ollamaModels = [];
    state.ollamaDefault = null;
    state.ollamaError = "Could not load the models: " + e.message;
  }
  if ($("view-edit").hidden) return;   // the editor was left meanwhile: the list stays cached for the next open
  // what the textarea holds (typed or not installed) belongs to the selection, not to the loaded list
  const names = new Set(state.modelNames || []);
  for (const n of lines($("f-modelnames").value)) names.add(n);
  state.modelNames = [...names];
  // the checkboxes belong to the loaded state, not to the user's changes: keep the baseline when untouched
  const untouched = state.editorBaseline && state.editorBaseline.models === editorSnapshot().models;
  renderModelChecks();
  if (untouched) state.editorBaseline.models = editorSnapshot().models;
  updateOverview();
}

function renderModelChecks() {
  const all = $("f-allmodels").checked;
  const models = state.ollamaModels || [];
  const box = $("f-models");
  box.replaceChildren();
  box.append(el("h4", {}, models.length ? `Installed models (${models.length})` : "No models listed"));
  if (!models.length) {
    box.append(el("p", { class: "muted small" }, state.ollamaError
      || "The models of the proxy's Ollama appear here when it is reachable."));
  }
  for (const m of models) {
    const details = [m.family, m.parameter_size, m.size ? fmtBytes(m.size) : null].filter(Boolean).join(" · ");
    box.append(el("label", { title: details || m.name },
      el("input", { type: "checkbox", value: m.name, checked: (state.modelNames || []).includes(m.name),
        disabled: all, onchange: (ev) => {
          const names = new Set(state.modelNames || []);
          ev.target.checked ? names.add(m.name) : names.delete(m.name);
          state.modelNames = [...names];
          syncAllModels();
        } }),
      m.name, m.name === state.ollamaDefault ? el("span", { class: "muted small" }, "default") : null));
  }
  // the key's names that are not installed stay in the textarea (like the skill names)
  const installed = new Set(models.map((m) => m.name));
  $("f-modelnames").value = (state.modelNames || []).filter((n) => !installed.has(n)).join("\n");
  syncAllModels();
}

function syncAllModels() {
  const all = $("f-allmodels").checked;
  $("f-models").querySelectorAll("input").forEach((i) => { i.disabled = all; });
  $("f-modelnames-wrap").hidden = all;
  $("f-models-nonearn").hidden = all || selectedModelNames().length > 0;
}

// ---------------------------------------------------------------- folder picker (custom key folder)

async function loadDirs(path) {
  $("dir-error").textContent = "";
  try {
    const res = await api("GET", "/api/dirs?path=" + encodeURIComponent(path));
    state.dirPath = res.path;
    $("dir-current").textContent = "/" + res.path;
    const sub = (d) => (res.path ? `${res.path}/${d}` : d);
    const entries = res.entries || res.dirs.map((d) => ({ name: d, empty: false }));
    $("dir-list").replaceChildren(...(entries.length ? entries.map((d) =>
      el("li", { onclick: () => loadDirs(sub(d.name)), title: "Open " + sub(d.name) },
        el("span", { class: "dir-name" }, "📁 " + d.name),
        d.empty ? el("button", { type: "button", class: "dir-del danger", title: "Delete this empty folder",
          onclick: (ev) => { ev.stopPropagation(); deleteDir(sub(d.name)); } }, "Delete") : null))
      : [el("li", { class: "muted" }, "(no subdirectories)")]));
    $("dir-new").hidden = !res.can_create;
    $("dir-new-off").hidden = !!res.can_create;
  } catch (e) {
    $("dir-error").textContent = e.message;
  }
}

// hint below the subdirectory field when the folder does not exist (saving would be refused)
let subdirTimer = null;
function checkSubdirSoon() {
  clearTimeout(subdirTimer);
  subdirTimer = setTimeout(checkSubdir, 300);
}

async function checkSubdir() {
  const raw = $("f-subdir").value.trim().replace(/^\/+|\/+$/g, "");
  const hint = $("f-subdir-hint");
  let missing = false, notFound = false, text = "";
  if (raw) {
    try {
      await api("GET", "/api/dirs?path=" + encodeURIComponent(raw));
    } catch (e) {
      missing = true;
      notFound = e.message === "not found";
      text = notFound
        ? `The folder “/${raw}” does not exist (or is excluded or reserved) – the key cannot be saved with it.`
        : `Folder: ${e.message}`;
    }
  }
  if ($("f-subdir").value.trim().replace(/^\/+|\/+$/g, "") !== raw) return;   // changed meanwhile
  state.subdirMissing = missing;
  hint.replaceChildren(text);
  const parts = raw.split("/").filter(Boolean);
  if (notFound && parts.length <= 2) {
    hint.append(" ", el("button", { type: "button", class: "link", onclick: async () => {
      try {
        await api("POST", "/api/dirs", { path: parts.join("/") });
        checkSubdir();
        if (!$("dir-picker").hidden) loadDirs(state.dirPath);
      } catch (err) { hint.replaceChildren(`Could not create “/${raw}”: ${err.message}`); }
    } }, "Create it now"));
  }
  hint.hidden = !missing;
  updateOverview();
}

async function createDir() {
  const name = $("dir-new-name").value.trim();
  if (!name) { $("dir-new-name").focus(); return; }
  $("dir-error").textContent = "";
  const path = state.dirPath ? `${state.dirPath}/${name}` : name;
  try {
    await api("POST", "/api/dirs", { path });
    $("dir-new-name").value = "";
    await loadDirs(state.dirPath);
    checkSubdir();
  } catch (e) {
    $("dir-error").textContent = e.message;
  }
}

async function deleteDir(path) {
  if (!confirm(`Delete the empty folder “/${path}”?`)) return;
  $("dir-error").textContent = "";
  try {
    await api("DELETE", "/api/dirs?path=" + encodeURIComponent(path));
    await loadDirs(state.dirPath);
    checkSubdir();
  } catch (e) {
    $("dir-error").textContent = e.message;
  }
}

// ---------------------------------------------------------------- other MCP servers

async function loadServers() {
  state.servers = (await api("GET", "/api/mcp-servers")).servers;
  const body = $("servers-body");
  body.replaceChildren();
  if (!state.servers.length) {
    body.append(el("div", { class: "card muted" }, "No MCP servers yet. Add one with “New MCP server”."));
  }
  for (const s of state.servers) body.append(serverCard(s));
  const focus = state.focusServer;   // set by the link in the key editor
  state.focusServer = null;
  if (focus) {
    const card = body.querySelector(`[data-server="${CSS.escape(focus)}"]`);
    if (card) { card.querySelector("button.expand").click(); card.scrollIntoView({ block: "start" }); }
  }
}

function serverCard(s) {
  const chips = el("div", { class: "server-tools" }, el("span", { class: "muted small" }, "loading…"));
  const detail = el("div", { class: "server-detail" });
  detail.hidden = true;
  const toggle = el("button", { type: "button", class: "link expand", title: "Show the tools with their descriptions",
    onclick: () => { detail.hidden = !detail.hidden; toggle.textContent = detail.hidden ? "▸" : "▾"; } }, "▸");
  const row = (label, ...content) => [el("div", { class: "label" }, label), el("div", {}, ...content)];
  const headers = s.headers.length ? s.headers.map((h) => el("div", {}, el("code", {}, h.name),
    el("span", { class: "muted small" }, h.env ? " (from environment)" : " (stored)"))) : [el("span", { class: "muted" }, "–")];
  fillServerTools(s, chips, detail);
  return el("div", { class: "card server-card" + (s.enabled ? "" : " disabled"), "data-server": s.name },
    el("div", { class: "server-head" }, toggle,
      el("strong", {}, s.name),
      s.enabled ? el("span", { class: "badge ok" }, "enabled") : el("span", { class: "badge off" }, "disabled"),
      el("span", { class: "spacer" }),
      iconButton("plug", "Test – connect and list the tools now", { onclick: () => testServer(s) }),
      iconButton("copy", "Copy – a new MCP server with the same settings", { onclick: () => openServerEditor(null, s) }),
      iconButton("edit", "Edit", { onclick: () => openServerEditor(s) })),
    s.description ? el("div", { class: "muted small" }, s.description) : null,
    el("div", { class: "server-kv" },
      ...row("URL", el("code", {}, s.url)),
      ...row("Headers", ...headers),
      ...row("Keys", s.keys.length ? s.keys.map((k) => k.name).join(", ") : el("span", { class: "muted" }, "none")),
      ...row("Tools", chips)),
    detail);
}

// tool chips (description on mouseover) and the detailed list, filled in once the cached tool list has arrived
function fillServerTools(s, chips, detail) {
  api("GET", `/api/mcp-servers/${encodeURIComponent(s.name)}/tools`).then((res) => {
    if (!res.ok) {
      chips.replaceChildren(el("span", { class: "error small", title: res.error }, "not reachable"));
      detail.replaceChildren(el("span", { class: "error small" }, "Not reachable: " + res.error));
    } else if (!res.tools.length) {
      chips.replaceChildren(el("span", { class: "muted" }, "none"));
      detail.replaceChildren(el("span", { class: "muted" }, "This server offers no tools."));
    } else {
      chips.replaceChildren(...res.tools.map((t) => el("code", {
        class: t.exposed_as ? "tool-name" : "tool-name error",
        title: (t.description || "(no description)") + (t.exposed_as ? "" : "\n\nName too long – not offered"),
      }, t.name)));
      detail.replaceChildren(el("dl", { class: "server-tool-list" }, ...res.tools.flatMap((t) => [
        el("dt", {}, el("code", { class: t.exposed_as ? "" : "error" }, t.name),
          t.exposed_as ? null : el("span", { class: "muted small" }, " name too long – not offered")),
        el("dd", {}, t.description || el("span", { class: "muted" }, "(no description)"))])));
    }
  }).catch((e) => { chips.replaceChildren(el("span", { class: "error small", title: e.message }, "error")); });
}

function renderServerChecks(selected) {
  const box = $("f-servers");
  const servers = state.servers || [];
  box.replaceChildren(...(servers.length ? servers.map((s) => el("label", { title: s.description || s.url },
    el("input", { type: "checkbox", value: s.name, checked: selected.includes(s.name) }),
    s.name, s.enabled ? null : el("span", { class: "w" }, "disabled"),
    el("a", { href: "#", class: "small", title: "Show this server and its tools", onclick: (ev) => {
      ev.preventDefault(); ev.stopPropagation(); state.focusServer = s.name; navigate("servers"); } }, "details ↗")))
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
    loadServers();   // the test refreshed the cached tool list: update the "Tools" column
  } catch (e) {
    box.replaceChildren(el("strong", { class: "error" }, e.message));
  }
}

// copied: a header of the source server whose stored value the copy keeps unless a new one is typed
function headerRow(h, copied) {
  const row = el("div", { class: "header-row" },
    el("input", { placeholder: "Authorization", value: h ? h.name : "", "data-role": "name", "aria-label": "Header name" }),
    el("input", { type: "password", autocomplete: "new-password", "data-role": "value",
      "aria-label": "Header value",
      placeholder: h ? (h.env ? "value from environment – type to replace" : copied ? "copied – type to replace"
        : "stored – type to replace") : "Bearer <access key>" }),
    el("button", { type: "button", onclick: () => row.remove() }, "Remove"));
  return row;
}

// copyOf: a server whose settings the new one starts with ("Copy"); its stored header values come along
// (copy_of, the browser never sees them), the keys that use the source are not granted the copy
function openServerEditor(s, copyOf) {
  state.editingServer = s || null;
  state.copyServer = !s && copyOf ? copyOf : null;
  const src = s || state.copyServer;
  $("s-title").textContent = s ? `Edit MCP server “${s.name}”` : copyOf ? `Copy of MCP server “${copyOf.name}”` : "New MCP server";
  $("s-name").value = s ? s.name : copyOf ? copyName(copyOf.name) : "";
  $("s-name").readOnly = !!s;
  $("s-url").value = src ? src.url : "";
  $("s-description").value = src ? src.description : "";
  $("s-timeout").value = src ? src.timeout : 60;
  $("s-enabled").checked = src ? src.enabled : true;
  $("s-headers").replaceChildren(...(src && src.headers.length ? src.headers.map((h) => headerRow(h, !s)) : [headerRow(null)]));
  $("s-copy-note").hidden = !state.copyServer;
  if (state.copyServer) {
    $("s-copy-note").textContent = `Starts with the settings of “${copyOf.name}”, stored header values included; `
      + "no key is granted the copy.";
  }
  $("s-danger").hidden = !s;
  $("s-error").textContent = "";
  show("server-edit");
}

// a free name "<name>-copy", "<name>-copy-2", … within the 30 characters a name may have
function copyName(name) {
  const taken = new Set((state.servers || []).map((x) => x.name));
  for (let i = 1; ; i++) {
    const suffix = i === 1 ? "-copy" : `-copy-${i}`;
    const n = name.slice(0, 30 - suffix.length).replace(/-+$/, "") + suffix;
    if (!taken.has(n)) return n;
  }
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
    else await api("POST", "/api/mcp-servers", { name: $("s-name").value.trim(), ...data,
      ...(state.copyServer ? { copy_of: state.copyServer.name } : {}) });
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
  state.logSession = "";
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
  if (state.logSession) q.set("session_id", state.logSession);
  const chip = $("l-session");
  chip.hidden = !state.logSession;
  chip.replaceChildren(...(state.logSession ? ["Session " + state.logSession, el("button", { type: "button", class: "link",
    title: "Show all sessions", onclick: () => { state.logSession = ""; state.logOffset = 0; loadLogs(); } }, "✕")] : []));
  const res = await api("GET", "/api/logs?" + q);
  state.logTotal = res.total;
  const names = Object.fromEntries(state.keys.map((k) => [k.id, k.name]));
  $("logs-body").replaceChildren(...(res.logs.length ? res.logs.map((l) =>
    el("tr", { class: l.status !== "ok" ? "failed" : "" },
      el("td", {}, fmtTime(l.ts)),
      el("td", {}, l.key_id ? (names[l.key_id] || `#${l.key_id} (deleted)`) : el("span", { class: "muted" }, l.key_prefix || "–")),
      el("td", {}, l.session_id ? el("a", { href: "#", title: l.session_id,
        onclick: (ev) => { ev.preventDefault(); openSession(l.session_id); } }, l.session_id.slice(-10)) : ""),
      el("td", {}, l.event),
      el("td", {}, l.tool || ""),
      el("td", { class: "args" }, argsText(l.args)),
      el("td", {}, el("span", { class: "badge " + l.status }, l.status)),
      el("td", {}, l.error || ""),
      el("td", {}, l.duration_ms ?? ""),
      el("td", {}, l.bytes ?? ""),
      el("td", {}, l.client_ip || "")))
    : [el("tr", {}, el("td", { colspan: 11, class: "muted" }, "No log entries."))]));
  const from = res.total ? state.logOffset + 1 : 0;
  $("l-info").textContent = `${from}–${state.logOffset + res.logs.length} of ${res.total}`;
  $("l-prev").disabled = state.logOffset === 0;
  $("l-next").disabled = state.logOffset + res.logs.length >= res.total;
}

// ---------------------------------------------------------------- sessions

const ttlLeft = (ts) => {
  const d = (ts * 1000 - Date.now()) / 86400000;
  return d < 0 ? "expired" : d < 1 ? `in ${Math.max(1, Math.round(d * 24))} h` : `in ${Math.round(d)} days`;
};

async function loadSessions() {
  $("sess-error").textContent = "";
  if (!state.keys.length) await loadKeys();
  const q = new URLSearchParams();
  if ($("sess-key").value) q.set("key_id", $("sess-key").value);
  if ($("sess-q").value.trim()) q.set("q", $("sess-q").value.trim());
  let res;
  try { res = await api("GET", "/api/sessions?" + q); } catch (e) { $("sess-error").textContent = e.message; return; }
  state.sessionTtl = { days: res.ttl_days, range: res.ttl_range };
  $("sess-body").replaceChildren(...(res.sessions.length ? res.sessions.map((s) => el("tr", {},
    el("td", {}, el("a", { href: "#", onclick: (ev) => { ev.preventDefault(); openSession(s.id); } }, s.title || "(untitled)"),
      el("div", { class: "muted small" }, el("code", {}, s.id))),
    el("td", {}, s.key_deleted ? el("span", { class: "muted" }, `${s.key_name} (deleted key)`) : s.key_name),
    el("td", {}, fmtTime(s.created_at)),
    el("td", {}, fmtTime(s.last_used_at)),
    el("td", {}, fmtTime(s.expires_at), el("div", { class: "muted small" }, ttlLeft(s.expires_at))),
    el("td", {}, s.turns),
    el("td", {}, fmtBytes(s.bytes)),
    el("td", { class: "actions" }, iconButton("open", "Open – conversation and files", { onclick: () => openSession(s.id) }),
      iconButton("trash", "Delete the session with its folder and conversation",
        { class: "danger", onclick: () => deleteSession(s.id, false) }))))
    : [el("tr", {}, el("td", { colspan: 8, class: "muted" }, "No sessions."))]));
}

async function openSession(id) {
  let s;
  try { s = await api("GET", "/api/sessions/" + encodeURIComponent(id)); } catch (e) { alert(e.message); return; }
  state.session = s;
  $("sd-title").textContent = "Session: " + (s.title || "(untitled)");
  $("sd-error").textContent = "";
  $("sd-meta").replaceChildren(...[
    ["Id", el("code", {}, s.id)],
    ["Key", s.key_deleted ? `${s.key_name} (deleted key)` : s.key_name],
    ["Created", fmtTime(s.created_at)], ["Last used", fmtTime(s.last_used_at)],
    ["Expires", `${fmtTime(s.expires_at)} (${ttlLeft(s.expires_at)})`],
    ["Turns", String(s.turns)], ["Transcript size", fmtBytes(s.bytes)],
    ["Directory", el("code", {}, `sessions/${s.id}/files`)],
  ].map(([k, v]) => el("tr", {}, el("td", {}, k), el("td", {}, v))));
  const range = (state.sessionTtl && state.sessionTtl.range) || (state.config.config.session_ttl_range) || [1, 30];
  const owner = state.keys.find((k) => k.id === s.key_id);
  const def = (owner && owner.rights.session_ttl_days) || (state.sessionTtl && state.sessionTtl.days)
    || state.config.config.session_ttl_days || 7;
  const opts = [];
  for (let d = range[0]; d <= range[1]; d++) opts.push(el("option", { value: d }, d === 1 ? "1 day" : `${d} days`));
  $("sd-ttl").replaceChildren(...opts);
  $("sd-ttl").value = String(def);
  $("sd-files").replaceChildren(...(s.files.length ? s.files.map((f) => el("li", {},
    el("a", { href: "#", onclick: (ev) => { ev.preventDefault(); downloadSessionFile(s.id, f.path); } }, f.path),
    el("span", { class: "muted small" }, fmtBytes(f.size)), el("span", { class: "muted small" }, fmtTime(f.modified))))
    : [el("li", { class: "muted" }, "No files.")]).concat(s.truncated ? [el("li", { class: "muted" }, "… more files not listed")] : []));
  $("sd-turns").replaceChildren(...(s.transcript.length ? s.transcript.map(renderTurn)
    : [el("p", { class: "muted" }, "No turns recorded.")]));
  show("session");
}

function renderTurn(t, i) {
  const answer = t.answer === undefined ? null : typeof t.answer === "string" ? t.answer : JSON.stringify(t.answer, null, 2);
  const tools = (t.tool_calls || []).map((c) => c.name + (c.path ? ` (${c.path})` : "") + (c.ok ? "" : " ✗"));
  return el("div", { class: "turn" + (t.error ? " failed" : "") },
    el("div", { class: "muted small" }, `#${i + 1} · ${fmtTime(t.ts)}` + (t.model ? ` · ${t.model}` : "")
      + (t.duration_ms ? ` · ${(t.duration_ms / 1000).toFixed(1)} s` : "")),
    el("div", { class: "who" }, "User"), el("div", { class: "text" }, t.prompt || ""),
    (t.attachments || []).length ? el("div", { class: "tools" }, "Attachments: " + t.attachments.map((a) => a.path).join(", ")) : null,
    tools.length ? el("div", { class: "tools" }, "Tools: " + tools.join(" · ")) : null,
    answer !== null ? [el("div", { class: "who" }, "Assistant"), el("div", { class: "text" }, answer)] : null,
    t.request_not_finished ? el("div", { class: "tools warn-text" }, "Not finished: " + (t.unfinished_reason || "")) : null,
    t.error ? el("div", { class: "error" }, t.error) : null);
}

async function downloadSessionFile(id, path) {
  try {
    const res = await fetch(`/api/sessions/${encodeURIComponent(id)}/file?path=${encodeURIComponent(path)}`,
      { headers: { "Authorization": "Bearer " + state.token } });
    if (!res.ok) throw new Error(((await res.json().catch(() => null)) || {}).error || `HTTP ${res.status}`);
    const url = URL.createObjectURL(await res.blob());
    const a = el("a", { href: url, download: path.split("/").pop() });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (e) { $("sd-error").textContent = e.message; }
}

async function setSessionExpiry() {
  try {
    await api("PATCH", "/api/sessions/" + encodeURIComponent(state.session.id), { ttl_days: Number($("sd-ttl").value) });
    await openSession(state.session.id);
  } catch (e) { $("sd-error").textContent = e.message; }
}

async function deleteSession(id, fromDetail) {
  if (!confirm("Delete this session with all its files and the conversation?")) return;
  try {
    await api("DELETE", "/api/sessions/" + encodeURIComponent(id));
  } catch (e) { (fromDetail ? $("sd-error") : $("sess-error")).textContent = e.message; return; }
  show("sessions");
  loadSessions();
}

// ---------------------------------------------------------------- overview

const fmtGB = (n) => (n == null ? "–" : n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : fmtBytes(n));
const stateBadge = (ok, text) => el("span", { class: "badge " + (ok === true ? "ok" : ok === false ? "error" : "") }, text);

// a summary tile that opens its section
function areaTile(title, main, lines, onclick, warn) {
  return el("button", { type: "button", class: "card ov-tile" + (warn ? " warn" : ""), onclick, title: "Open " + title },
    el("div", { class: "ov-tile-head" }, title), el("div", { class: "ov-tile-main" }, main),
    el("div", { class: "ov-lines" }, ...lines.filter(Boolean).map((l) => el("div", { class: "muted small" }, l))));
}

function renderAreas(a) {
  const k = a.keys, s = a.servers, se = a.sessions, l = a.logs;
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const failed = l.denied + l.error;
  const off = [k.disabled ? `${k.disabled} disabled` : "", k.expired ? `${k.expired} expired` : ""].filter(Boolean).join(" · ");
  $("ov-areas").replaceChildren(
    areaTile("Access keys", `${k.active} of ${k.total} active`, [off || "last use " + fmtTime(k.last_used)],
      () => navigate("keys"), k.expired > 0),
    areaTile("MCP servers", s.total ? `${s.enabled} of ${s.total} enabled` : "none defined",
      [s.total ? `used by ${plural(s.keys_using, "key", "keys")}` : "tools of other MCP servers"], () => navigate("servers")),
    areaTile("Sessions", plural(se.active, "session", "sessions"), [`${se.created_24h} new in 24 h`], () => navigate("sessions")),
    areaTile("Logs (24 h)", plural(l.total, "entry", "entries"), [failed ? `${failed} failed` : "no failures"],
      () => navigate("logs", () => { state.logSession = ""; $("l-key").value = ""; $("l-tool").value = ""; $("l-status").value = ""; }),
      failed > 0));
}

function tile(title, ok, main, detail) {
  return el("div", { class: "card ov-tile " + (ok === true ? "ok" : ok === false ? "bad" : "off") },
    el("div", { class: "ov-tile-head" }, el("span", { class: "dot" }), title),
    el("div", { class: "ov-tile-main" }, main), el("div", { class: "muted small" }, detail || "\u00a0"));
}

function ollamaModelsTable(models, marks) {
  if (!models || !models.length) return el("p", { class: "muted" }, "No models installed.");
  return el("table", { class: "grid" },
    el("thead", {}, el("tr", {}, ...["Model", "Details", "Size", "Capabilities", "Loaded"].map((h) => el("th", {}, h)))),
    el("tbody", {}, ...models.map((m) => el("tr", {},
      el("td", {}, el("code", {}, m.name), ...(marks[m.name] || []).map((t) => [" ", el("span", { class: "badge" }, t)])),
      el("td", { class: "muted" }, [m.family, m.parameter_size, m.quantization].filter(Boolean).join(" · ") || "–"),
      el("td", {}, fmtGB(m.size)),
      el("td", {}, (m.capabilities || []).join(", ") || "–"),
      el("td", {}, m.loaded ? el("span", { class: "badge ok", title: m.loaded.expires_at ? "unloads at "
        + new Date(m.loaded.expires_at).toLocaleTimeString() : "" }, `loaded · ${fmtGB(m.loaded.size_vram)}`) : "")))));
}

function ollamaCard(box, title, o, extra) {
  const head = el("div", { class: "toolbar" }, el("h3", {}, title),
    o.ok ? stateBadge(true, `running · Ollama ${o.version || "?"}`) : stateBadge(false, "not reachable"));
  const kv = el("table", { class: "kv" }, ...[["URL (from the proxy)", o.url], ...extra]
    .map(([k, v]) => el("tr", {}, el("td", {}, k), el("td", {}, v instanceof Node ? v : el("code", {}, String(v))))));
  box.replaceChildren(head, kv);
  if (!o.ok) box.append(el("p", { class: "error" }, o.message || "not reachable"));
}

// switch the image model among those installed on the image Ollama (the proxy remembers the choice)
function imageModelPicker(img) {
  const current = img.model.includes(":") ? img.model : img.model + ":latest";
  const names = img.models.map((m) => m.name);
  if (!names.includes(current)) names.unshift(current);   // configured but not installed
  const sel = el("select", {}, ...names.map((n) => el("option", { value: n }, n + (img.models.some((m) => m.name === n) ? "" : " (not installed)"))));
  sel.value = current;
  const only = names.length < 2;
  const note = el("span", { class: "muted small" }, only ? ["Only one model is installed – add another with ", el("code", {}, "scripts/ollama-imagegen.sh link-model <name>:<tag>")] : "");
  const btn = el("button", { disabled: only }, "Use this model");
  btn.addEventListener("click", async () => {
    btn.disabled = true; note.textContent = "Saving …";
    try {
      const r = await api("PUT", "/api/image-model", { model: sel.value });
      note.textContent = r.persisted ? "Saved." : "In use until the proxy restarts (no writable /data).";
      loadOverview();
    } catch (e) { note.textContent = e.message; btn.disabled = false; }
  });
  return el("div", { class: "picker" }, sel, btn, note);
}

async function loadOverview() {
  $("ov-time").textContent = "Checking …";
  let d;
  try { d = await api("GET", "/api/overview"); } catch (e) { $("ov-time").textContent = e.message; return; }
  $("ov-time").textContent = "Checked " + new Date(d.checked_at * 1000).toLocaleTimeString();
  const m = d.mcp, r = d.runner, p = d.proxy;
  if (d.areas) renderAreas(d.areas);
  const chat = p.ok ? p.ollama : null, img = p.ok ? p.image_ollama : null;
  const imgOff = !img || img.configured === false;
  const auto = d.image_autostart;   // true / false / null (never set)
  const autoText = auto === true ? "starts at login" : auto === false ? "no autostart" : "autostart unknown";
  const imgOk = img && !imgOff ? img.ok && img.model_installed : null;

  $("ov-tiles").replaceChildren(
    tile("MCP server", true, `v${m.version}`,
      m.started_at ? `started ${new Date(m.started_at * 1000).toLocaleString([], { day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" })} · running ${fmtUptime(Date.now() / 1000 - m.started_at)}` : null),
    tile("Code runner", r.configured ? r.ok : null, !r.configured ? "not configured" : r.ok ? "running" : "not reachable",
      r.ok ? `${r.running} runs active · network ${r.network ? "on" : "off"}` : r.message),
    tile("Proxy", p.configured ? p.ok : null, !p.configured ? "not configured" : p.ok ? (p.proxy.busy ? "busy" : "idle") : "not reachable",
      p.ok ? `${p.proxy.version ? "v" + p.proxy.version + " · " : ""}default model ${p.proxy.default_model} · max ${p.proxy.max_concurrent} parallel` : p.message || p.url),
    tile("Ollama (chat)", chat ? chat.ok && chat.default_model_installed : null,
      chat ? (chat.ok ? `Ollama ${chat.version}` : "not reachable") : "unknown",
      chat ? (chat.ok ? `${chat.models.length} models · ${chat.models.filter((x) => x.loaded).length} loaded`
        + (chat.default_model_installed ? "" : " · default model missing") : chat.message) : "proxy not reachable"),
    tile("Ollama (images)", imgOk, !p.ok ? "unknown" : imgOff ? "not configured" : img.ok ? `Ollama ${img.version}` : "not running",
      !p.ok ? "proxy not reachable" : imgOff ? "OLLAMA_IMAGE_URL is empty" : img.ok
        ? (img.model_installed ? `${img.model} ready` : `model ${img.model} missing`) + ` · ${autoText}` : `generate_image fails until it runs · ${autoText}`));

  const chatBox = $("ov-chat"), imgBox = $("ov-image");
  chatBox.hidden = !chat; imgBox.hidden = !p.ok;
  if (chat) {
    ollamaCard(chatBox, "Ollama – chat models", chat, [["Default model", chat.default_model + (chat.default_model_installed ? "" : " (not installed)")],
      ["Allowed models", (p.proxy.allowed_models || ["all installed"]).join(", ")]]);
    if (chat.ok) {
      const marks = {}; (marks[chat.default_model] = marks[chat.default_model] || []).push("default");
      chatBox.append(ollamaModelsTable(chat.models, marks));
    }
  }
  if (p.ok) {
    if (imgOff) {
      imgBox.replaceChildren(el("div", { class: "toolbar" }, el("h3", {}, "Ollama – image generation"), stateBadge(null, "not configured")),
        el("p", { class: "muted" }, "Set OLLAMA_IMAGE_URL in .env to offer the tool generate_image (see proxy-ollama/docs/image-generation.md)."));
    } else {
      ollamaCard(imgBox, "Ollama – image generation", img, [["Image model", img.ok ? imageModelPicker(img) : img.model],
        ["Autostart", auto === true ? "on – starts at every login (scripts/ollama-imagegen.sh autostart off)"
          : auto === false ? "off – scripts/ollama-imagegen.sh autostart on" : "unknown – scripts/ollama-imagegen.sh autostart on|off sets it"]]);
      if (img.ok) imgBox.append(ollamaModelsTable(img.models, { [img.model.includes(":") ? img.model : img.model + ":latest"]: ["image model"] }));
      else imgBox.append(el("p", { class: "muted small" }, "On the Mac: ", el("code", {}, "scripts/ollama-imagegen.sh start"),
        " – until then the model gets an error from generate_image."));
    }
  }

  const kv = [["Workspace", m.workspace], ["Server mode", m.server_mode], ["Access keys", `${m.keys_active} active of ${m.keys}`],
    ["Calls (24 h)", `${m.calls_24h} (${m.failures_24h} failed)`], ["Other MCP servers", `${m.mcp_servers_enabled} enabled of ${m.mcp_servers}`],
    ["Test sessions", m.test_sessions ? "on" : "off (TEST_SESSION_SECRET is empty)"]];
  if (p.ok) kv.push(["Proxy → MCP", `${p.proxy.mcp_url}${p.proxy.mcp_key_configured ? "" : " (MCP_ACCESS_KEY missing)"}`],
    ["Proxy URL (from this server)", p.url],
    ["Parallel requests (MAX_CONCURRENT)", `max ${p.proxy.max_concurrent} – more get 429 busy; now ${p.proxy.busy ? "all slots in use" : "a slot is free"}`]);
  $("ov-mcp").replaceChildren(el("h3", {}, "MCP server and proxy"), el("table", { class: "kv" },
    ...kv.map(([k, v]) => el("tr", {}, el("td", {}, k), el("td", {}, el("code", {}, String(v)))))));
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
// opens a section (menu, overview tiles); leaving the key editor with unsaved changes asks first
function navigate(view, prepare) {
  closeMenu();
  if (!$("view-edit").hidden && editorDirty() && !confirm("Discard the unsaved changes?")) return;
  state.editorBaseline = null;
  if (prepare) prepare();
  show(view);
  if (view === "overview") loadOverview();
  if (view === "logs") { state.logOffset = 0; loadLogs(); }
  if (view === "sessions") loadSessions();
  if (view === "keys") loadKeys();
  if (view === "servers") { $("server-test").hidden = true; loadServers(); }
}
document.querySelectorAll("#nav .tab[data-view]").forEach((b) => b.addEventListener("click", () => navigate(b.dataset.view)));
const title = document.querySelector("h1");
title.setAttribute("role", "link"); title.tabIndex = 0; title.title = "Overview";
title.addEventListener("click", () => navigate("overview"));
title.addEventListener("keydown", (e) => { if (e.key === "Enter") navigate("overview"); });

// burger menu: opens below the button; closed by a choice, Esc or a click elsewhere
function closeMenu() {
  if (!$("nav") || $("nav").hidden) return;
  $("nav").hidden = true;
  $("menu-btn").setAttribute("aria-expanded", "false");
}
$("menu-btn").addEventListener("click", (e) => {
  e.stopPropagation();
  const open = $("nav").hidden;
  $("nav").hidden = !open;
  $("menu-btn").setAttribute("aria-expanded", String(open));
  if (open) ($("nav").querySelector(".tab.active") || $("nav").querySelector(".tab")).focus();
});
document.addEventListener("click", (e) => { if (!e.target.closest("#menu-wrap")) closeMenu(); });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("nav").hidden) { closeMenu(); $("menu-btn").focus(); }
});
$("ov-refresh").addEventListener("click", loadOverview);
$("new-server").addEventListener("click", () => openServerEditor(null));
$("server-form").addEventListener("submit", saveServer);
$("s-cancel").addEventListener("click", () => show("servers"));
$("s-delete").addEventListener("click", deleteServer);
$("s-add-header").addEventListener("click", () => $("s-headers").append(headerRow(null)));
$("new-key").addEventListener("click", () => openEditor(null));
$("edit-form").addEventListener("submit", saveKey);
$("edit-cancel").addEventListener("click", leaveEditor);
initEditorLayout();
$("edit-rotate").addEventListener("click", rotateKey);
$("edit-copy").addEventListener("click", () => {
  if (editorDirty() && !confirm("Copy the saved settings of this key? Unsaved changes are discarded.")) return;
  const k = state.editing;
  state.editorBaseline = null;
  openEditor(null, k);
});
$("edit-delete").addEventListener("click", deleteKey);
$("f-alltools").addEventListener("change", syncAllTools);
$("f-allmodels").addEventListener("change", syncAllModels);
$("f-modelnames").addEventListener("change", syncAllModels);
$("f-runcode").addEventListener("change", syncGrants);
$("f-skills-mode").addEventListener("change", () => {
  state.skillNames = [...new Set((state.skillNames || []).concat(lines($("f-skills-names").value)))];
  renderSkills();
});
$("pick-subdir").addEventListener("click", () => { $("dir-picker").hidden = false; loadDirs($("f-subdir").value.trim()); });
$("dir-create").addEventListener("click", createDir);
$("dir-new-name").addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); createDir(); } });
$("dir-up").addEventListener("click", () => loadDirs(state.dirPath.split("/").slice(0, -1).join("/")));
$("dir-choose").addEventListener("click", () => { $("f-subdir").value = state.dirPath; $("dir-picker").hidden = true; checkSubdir(); });
$("f-subdir").addEventListener("input", checkSubdirSoon);
for (const id of ["f-fm-directory", "f-fm-session"]) {
  $(id).addEventListener("change", () => { $("f-fm-hint").hidden = collectFileModes().length > 0; syncSessionTtl(); });
}
$("secret-copy").addEventListener("click", () => navigator.clipboard.writeText($("secret-value").textContent));
$("secret-close").addEventListener("click", () => { $("secret-box").hidden = true; $("secret-value").textContent = ""; });
$("log-filter").addEventListener("submit", (ev) => { ev.preventDefault(); state.logOffset = 0; loadLogs(); });
$("l-refresh").addEventListener("click", loadLogs);
$("sess-filter").addEventListener("submit", (ev) => { ev.preventDefault(); loadSessions(); });
$("sess-refresh").addEventListener("click", loadSessions);
$("sd-back").addEventListener("click", () => { show("sessions"); loadSessions(); });
$("sd-ttl-save").addEventListener("click", setSessionExpiry);
$("sd-delete").addEventListener("click", () => deleteSession(state.session.id, true));
$("sd-logs").addEventListener("click", () => {
  state.logSession = state.session.id;
  $("l-key").value = "";
  state.logOffset = 0;
  show("logs");
  loadLogs();
});
$("l-prev").addEventListener("click", () => { state.logOffset = Math.max(0, state.logOffset - state.logLimit); loadLogs(); });
$("l-next").addEventListener("click", () => { state.logOffset += state.logLimit; loadLogs(); });

if (state.token) start(); else show("login");
