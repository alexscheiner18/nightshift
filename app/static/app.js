// RE Bench UI. Plain JS, no build step.
// All server/tool text is inserted with textContent only: analyzed files are untrusted.
"use strict";

const $ = (s) => document.querySelector(s);
const view = $("#view");

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}

async function api(method, path, body, isForm) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    if (isForm) opts.body = body;
    else { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
  }
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = r.status + " " + r.statusText;
    try { const j = await r.json(); msg = j.detail || msg; } catch {}
    throw new Error(msg);
  }
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r.text();
}

// Minimal markdown for model answers: headings, lists, tables, code, bold. Builds DOM nodes with
// textContent only, so nothing in the text can become HTML.
function inline(text) {
  const out = [];
  for (const part of String(text).split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/)) {
    if (!part) continue;
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) out.push(el("code", { text: part.slice(1, -1) }));
    else if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      const t = part.slice(2, -2), c = t.match(/^`([^`]+)`$/);
      out.push(c ? el("strong", {}, el("code", { text: c[1] })) : el("strong", {}, inline(t)));
    }
    else out.push(part);
  }
  return out;
}
function md(text) {
  const root = el("div", { class: "md" });
  const lines = String(text || "").replace(/\r/g, "").split("\n");
  let para = [];
  const flush = () => { if (para.length) { root.append(el("p", {}, inline(para.join(" ")))); para = []; } };
  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    if (/^\s*```/.test(ln)) {
      flush(); const code = [];
      for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) code.push(lines[i]);
      root.append(el("pre", { text: code.join("\n") })); continue;
    }
    const h = ln.match(/^(#{1,4})\s+(.*)/);
    if (h) { flush(); root.append(el(h[1].length <= 2 ? "h3" : "h4", {}, inline(h[2]))); continue; }
    if (/^\s*\|.*\|\s*$/.test(ln)) {
      flush(); const rows = [];
      for (; i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i]); i++) rows.push(lines[i]);
      i--;
      const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const body = rows.filter((r) => !/^\s*\|?[\s:|-]+\|?\s*$/.test(r));
      const [hd, ...rest] = body;
      root.append(el("div", { class: "tablewrap" }, el("table", {},
        hd ? el("thead", {}, el("tr", {}, cells(hd).map((c) => el("th", {}, inline(c))))) : "",
        el("tbody", {}, rest.map((r) => el("tr", {}, cells(r).map((c) => el("td", {}, inline(c)))))))));
      continue;
    }
    const li = ln.match(/^\s*([-*•]|\d+[.)])\s+(.*)/);
    if (li) {
      flush(); const ordered = /\d/.test(li[1]); const list = el(ordered ? "ol" : "ul");
      if (ordered && parseInt(li[1]) > 1) list.setAttribute("start", parseInt(li[1]));
      for (; i < lines.length; i++) {
        const m = lines[i].match(/^\s*([-*•]|\d+[.)])\s+(.*)/);
        // a blank line between items of the same list does not end it ("1. a", "", "2. b")
        if (!m && !lines[i].trim()) {
          let j = i + 1; while (j < lines.length && !lines[j].trim()) j++;
          const nx = j < lines.length && lines[j].match(/^\s*([-*•]|\d+[.)])\s+/);
          if (nx && /\d/.test(nx[1]) === ordered) { i = j - 1; continue; }
        }
        if (m) list.append(el("li", {}, inline(m[2])));
        else if (/^\s{2,}\S/.test(lines[i]) && list.lastChild) list.lastChild.append(" ", ...inline(lines[i].trim()));
        else break;
      }
      i--; root.append(list); continue;
    }
    if (!ln.trim()) { flush(); continue; }
    para.push(ln.trim());
  }
  flush();
  return root;
}

const gb = (n) => (n == null ? "?" : (n / 1e9).toFixed(1) + " GB");
const kctx = (n) => Math.round(n / 1024) + "K";
const ago = (t) => {
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 60) return Math.round(s) + "s ago";
  if (s < 3600) return Math.round(s / 60) + "m ago";
  if (s < 86400) return Math.round(s / 3600) + "h ago";
  return Math.round(s / 86400) + "d ago";
};
const dur = (s) => (s < 60 ? Math.round(s) + "s" : Math.floor(s / 60) + "m " + Math.round(s % 60) + "s");

function showModal(title, text) {
  $("#modal-title").textContent = title;
  $("#modal-body").textContent = text;
  $("#modal").showModal();
}
$("#modal-close").onclick = () => $("#modal").close();
async function showStep(sid) {
  showModal("step " + sid, "loading…");
  try { $("#modal-body").textContent = await api("GET", `/api/steps/${sid}/full`); }
  catch (e) { $("#modal-body").textContent = "Error: " + e.message; }
}

// ------------------------------------------------------------------ host bar, alerts, browser tab title
let watching = new Map();  // run id -> what was running at the last poll
let finished = "";         // shown in the browser tab until the user looks at the page
const looking = () => document.visibilityState === "visible" && document.hasFocus();

function drawTitle(busy, approvals) {
  document.title = (approvals.length ? "✋ Needs approval · " : finished ? finished + " · "
    : busy.length ? "⏳ Running · " : "") + "RE Bench";
}

async function noteFinished(busy) {
  const now = new Map(busy.map((b) => [b.run_id, b]));
  for (const [id, b] of watching) {
    // a clean-room rebuild goes straight on to its second run: not finished yet
    if (now.has(id) || busy.some((x) => x.project_id === b.project_id)) continue;
    let st = "";
    try { st = (await api("GET", `/api/runs/${id}`)).status; } catch {}
    if (looking()) continue;
    if (st === "done") finished = "✓ Done: " + (b.project || "run " + id);
    else if (st === "failed") finished = "✖ Failed: " + (b.project || "run " + id);
  }
  watching = now;
}

function drawAlerts(approvals) {
  $("#alerts").replaceChildren(...approvals.map((a) => {
    const left = Math.max(0, Math.round((a.created + 1800 - Date.now() / 1000) / 60));
    const href = `#/p/${a.project_id}/r/${a.run_id}`;
    return el("a", { class: "alert", href, onclick: () => {
      jumpToApproval = true;
      if (location.hash === href) { showApproval(); }
    } }, el("span", { text: "✋" }),
      el("span", { class: "grow" }, el("b", { text: a.project }), ` needs your OK: ${a.op} on ${a.device}`),
      el("span", { class: "small", text: `${left} min left` }), el("b", { text: "Review" }));
  }));
}

let jumpToApproval = false;
function showApproval() {
  const all = document.querySelectorAll(".approval");
  if (!all.length) return;
  jumpToApproval = false;
  all[all.length - 1].scrollIntoView({ block: "center" });
}

let polling = false;
async function pollHost() {
  if (polling) return;
  polling = true;
  const bar = $("#hostbar");
  try {
    const h = await api("GET", "/api/host");
    const busy = h.busy || [], approvals = h.approvals || [];
    bar.replaceChildren(...[
      el("div", { class: "extra" }, "RAM free ", el("b", { text: gb(h.mem_available) }), " / " + gb(h.mem_total)),
      h.ollama
        ? el("div", { class: "extra" }, h.loaded.length
            ? ["loaded: ", el("b", { text: h.loaded.map((m) => m.name).join(", ") })]
            : "no model loaded")
        : el("div", { class: "bad", text: "Ollama unreachable" }),
      h.sandbox ? null : el("div", { class: "bad", text: "sandbox down" }),
      ...busy.map((b) => el("a", { class: "busy", href: `#/p/${b.project_id}/r/${b.run_id}`,
        title: "Open the run in progress" }, el("span", { class: "dot" }),
        `${b.project || "run " + b.run_id} · ${b.phase || "working"}`))].filter(Boolean));
    drawAlerts(approvals);
    await noteFinished(busy);
    if (looking()) finished = "";
    drawTitle(busy, approvals);
  } catch { bar.replaceChildren(el("span", { class: "bad", text: "server unreachable" })); }
  polling = false;
}
pollHost();
setInterval(pollHost, 5000);
window.addEventListener("focus", pollHost);

// ------------------------------------------------------------------ router
let cleanup = [];
function route() {
  cleanup.forEach((f) => f()); cleanup = [];
  const m = location.hash.match(/^#\/p\/(\d+)(?:\/r\/(\d+))?(?:\/([a-z]+))?$/);
  if (m) renderProject(+m[1], m[2] ? +m[2] : null, m[3] || null);
  else if (location.hash === "#/creator") renderCreator();
  else if (location.hash === "#/tools") renderTools();
  else if (location.hash === "#/hardware") renderHardware();
  else if (location.hash === "#/memory") renderMemory();
  else if (location.hash === "#/alerts") renderAlerts();
  else renderHome();
}
window.addEventListener("hashchange", route);

let MODELS = null;
async function models() {
  if (!MODELS) MODELS = await api("GET", "/api/models");
  return MODELS;
}

// ------------------------------------------------------------------ home
async function renderHome() {
  view.replaceChildren(el("p", { class: "dim", text: "Loading…" }));
  let projects, mdl;
  try { [projects, mdl] = await Promise.all([api("GET", "/api/projects"), models()]); }
  catch (e) { view.replaceChildren(el("p", { class: "err", text: e.message })); return; }

  const name = el("input", { type: "text", placeholder: "Project name (e.g. router firmware)", class: "grow" });
  const create = el("button", { text: "New project", onclick: async () => {
    const def = mdl.models.find((m) => m.name === mdl.default_model) || mdl.models.find((m) => m.loaded) || mdl.models[0];
    try {
      const p = await api("POST", "/api/projects",
        { name: name.value || "untitled", model: def ? def.name : null, num_ctx: mdl.default_ctx || 131072 });
      location.hash = `#/p/${p.id}`;
    } catch (e) { alert(e.message); }
  } });
  name.addEventListener("keydown", (e) => e.key === "Enter" && create.click());

  let host = null;
  try { host = await api("GET", "/api/host"); } catch {}
  const busy = (host && host.busy) || [];
  view.replaceChildren(
    ...busy.map((b) => el("a", { class: "card running-banner", href: `#/p/${b.project_id}/r/${b.run_id}` },
      el("span", { class: "busy" }, el("span", { class: "dot" }), "Running now"),
      el("strong", { class: "grow", text: b.project || `run ${b.run_id}` }),
      el("span", { class: "dim small", text: b.phase || "" }))),
    el("div", { class: "card" }, el("h2", { text: "New project" }), el("div", { class: "row" }, name, create),
      el("p", { class: "dim small" }, "To build an app instead of analysing files, use ",
        el("a", { href: "#/creator", text: "Creator" }), ".")),
    projectList(projects.filter((p) => p.kind !== "app"), busy));
}

const isBench = (p) => p.name.startsWith("bench ");
const SORTS = {
  new: ["Newest first", (a, b) => b.id - a.id],
  old: ["Oldest first", (a, b) => a.id - b.id],
  name: ["Name", (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" })],
};
// What each list was last showing, kept while the browser tab is open.
function listState(key) {
  try { return { show: "mine", sort: "new", find: "", ...JSON.parse(sessionStorage.getItem(key) || "{}") }; }
  catch { return { show: "mine", sort: "new", find: "" }; }
}

function projectList(projects, busy, apps = false) {
  const card = el("div", { class: "card" });
  const picked = new Set();
  const active = new Set(busy.map((b) => b.project_id));
  const bar = el("div", { class: "row plistbar" });
  const msg = el("div", { class: "small" });
  const list = el("div", { class: "plist" });
  const key = apps ? "list-apps" : "list-projects";
  const st = listState(key);
  if (!SORTS[st.sort]) st.sort = "new";

  const matches = (p) => p.name.toLowerCase().includes(st.find.trim().toLowerCase());
  const inFilter = (p, show) => show === "all" || isBench(p) === (show === "bench");
  const shown = () => projects.filter((p) => inFilter(p, st.show) && matches(p)).sort(SORTS[st.sort][1]);

  function changed() {
    try { sessionStorage.setItem(key, JSON.stringify(st)); } catch {}
    // never keep something selected that is no longer on screen: Delete acts on what you can see
    const ids = new Set(shown().map((p) => p.id));
    [...picked].forEach((id) => ids.has(id) || picked.delete(id));
    draw();
  }

  const find = el("input", { type: "search", placeholder: apps ? "Search apps" : "Search projects", class: "grow",
    value: st.find, "aria-label": "Search by name", oninput: () => { st.find = find.value; changed(); } });
  const sort = el("select", { "aria-label": "Sort", onchange: () => { st.sort = sort.value; changed(); } },
    Object.entries(SORTS).map(([k, [label]]) => el("option", { value: k, selected: k === st.sort, text: label })));
  const filters = el("div", { class: "seg", role: "group", "aria-label": "Which to show" });

  async function remove(ids) {
    const names = projects.filter((p) => ids.includes(p.id)).map((p) => p.name);
    const text = names.slice(0, 12).join("\n") + (names.length > 12 ? `\n… and ${names.length - 12} more` : "");
    if (!confirm(`Delete ${ids.length} project${ids.length > 1 ? "s" : ""}?\n\n${text}\n\n` +
        "Their files, runs, findings and project notes are deleted for good. This can't be undone.")) return;
    const gone = new Set(), failed = [];
    for (const id of ids) {
      msg.textContent = `Deleting ${gone.size + 1} of ${ids.length}…`;
      try { await api("DELETE", `/api/projects/${id}`); gone.add(id); }
      catch (e) { failed.push(`${projects.find((p) => p.id === id)?.name}: ${e.message}`); }
    }
    projects = projects.filter((p) => !gone.has(p.id));
    ids.forEach((id) => picked.delete(id));
    draw();
    msg.textContent = `Deleted ${gone.size}.` + (failed.length ? ` Not deleted: ${failed.join("; ")}` : "");
  }

  function draw() {
    const rows = shown();
    const free = rows.filter((p) => !active.has(p.id));
    bar.replaceChildren(
      el("h2", { class: "grow", text: `${apps ? "Apps" : "Projects"} (${rows.length})` }),
      picked.size
        ? el("span", { class: "row" },
            el("span", { class: "small", text: `${picked.size} selected` }),
            el("button", { class: "ghost", text: "Clear", onclick: () => { picked.clear(); draw(); } }),
            el("button", { class: "danger", text: `Delete ${picked.size}`, onclick: () => remove([...picked]) }))
        : free.length ? el("button", { class: "ghost", text: "Select all",
            onclick: () => { free.forEach((p) => picked.add(p.id)); draw(); } }) : "");
    filters.replaceChildren(...[["mine", "Mine"], ["bench", "Benchmarks"], ["all", "All"]].map(([k, label]) =>
      el("button", { class: st.show === k ? "on" : "", "aria-pressed": String(st.show === k),
        text: `${label} ${projects.filter((p) => inFilter(p, k)).length}`,
        onclick: () => { st.show = k; changed(); } })));
    list.replaceChildren(...(rows.length ? rows.map((p) => {
      const busyNow = active.has(p.id);
      const cb = el("input", { type: "checkbox", checked: picked.has(p.id), disabled: busyNow,
        "aria-label": `Select ${p.name}`, onchange: () => {
          if (cb.checked) picked.add(p.id); else picked.delete(p.id); draw(); } });
      return el("div", { class: "prow" + (picked.has(p.id) ? " picked" : "") },
        el("label", { class: "pick", title: busyNow ? "running now" : "select" }, cb),
        el("a", { class: "grow", href: `#/p/${p.id}` },
          el("div", { class: "row nowrap" },
            el("strong", { class: "grow", text: p.name }),
            p.last_status && el("span", { class: "pill " + p.last_status, text: p.last_status })),
          el("div", { class: "dim small", text: apps
            ? `${PLATFORM_NAMES[p.platform] || p.platform} · ${p.n_versions ? "v" + p.n_versions : "not built yet"} · ${p.model || "no model"} · ${ago(p.created)}`
            : `${p.n_files} file(s) · ${p.n_findings} finding(s) · ${p.model || "no model"} · ${kctx(p.num_ctx)} · ${ago(p.created)}` })),
        el("button", { class: "icon", title: busyNow ? "running now: cancel the run first" : "Delete this project",
          "aria-label": `Delete ${p.name}`, disabled: busyNow, text: "🗑", onclick: () => remove([p.id]) }));
    }) : [el("p", { class: "dim", text: st.find.trim() ? "Nothing matches that search."
      : st.show === "bench" ? "No benchmark runs." : apps ? "No apps yet." : "No projects yet." })]));
  }
  card.append(bar, el("div", { class: "row plisttools" }, filters, find, sort), msg, list);
  draw();
  return card;
}

// ------------------------------------------------------------------ creator (apps)
const PLATFORM_NAMES = { cli: "Command line", web: "Web app", desktop: "Linux desktop", android: "Android" };
const PLATFORM_HINTS = {
  desktop: "e.g. “A window where I pick a firmware file and it shows its strings in a searchable list, with a Copy button”",
  android: "e.g. “An app with a big counter button and a reset button that remembers the count after a restart”",
  cli: "e.g. “A tool that takes a firmware .bin and prints every printable string with its offset, with --min-len and --json options”",
  web: "e.g. “A page where I paste a hex dump of a serial capture and it decodes the frames into a table, with CSV export”",
};

async function renderCreator() {
  view.replaceChildren(el("p", { class: "dim", text: "Loading…" }));
  let projects, mdl, host = null;
  try { [projects, mdl] = await Promise.all([api("GET", "/api/projects"), models()]); }
  catch (e) { view.replaceChildren(el("p", { class: "err", text: e.message })); return; }
  try { host = await api("GET", "/api/host"); } catch {}
  const busy = (host && host.busy) || [];

  const name = el("input", { type: "text", placeholder: "App name (e.g. string-dump)", class: "grow" });
  const desc = el("textarea", { placeholder: "Describe the app. " + PLATFORM_HINTS.cli, rows: 5 });
  const plat = el("select", { onchange: () => { desc.placeholder = "Describe the app. " + PLATFORM_HINTS[plat.value]; } },
    Object.entries(PLATFORM_NAMES).map(([k, v]) => el("option", { value: k, text: v })));
  const modelSel = el("select", {}, mdl.models.map((m) => el("option", { value: m.name,
    selected: m.name === mdl.default_model, text: `${m.name} (${gb(m.size)})` })));
  const msg = el("span", { class: "dim small" });
  const orig = el("input", { type: "file", multiple: true });
  const go = el("button", { text: "Build it", onclick: async () => {
    if (!desc.value.trim()) { msg.textContent = "Describe what the app should do first."; return; }
    go.disabled = true;
    try {
      const rebuild = orig.files.length > 0;
      const p = await api("POST", "/api/projects", { name: name.value.trim() || "untitled app", kind: "app",
        platform: plat.value, model: modelSel.value, num_ctx: mdl.default_ctx || 131072, rebuild });
      for (const f of orig.files) {
        msg.textContent = `Uploading ${f.name}…`;
        const fd = new FormData(); fd.append("file", f);
        const up = await fetch(`/api/projects/${p.id}/files`, { method: "POST", body: fd });
        if (!up.ok) throw new Error(`upload of ${f.name} failed (${up.status})`);
      }
      const r = await api("POST", `/api/projects/${p.id}/runs`, { prompt: desc.value.trim() });
      location.hash = `#/p/${p.id}/r/${r.id}`;
    } catch (e) { msg.textContent = e.message; go.disabled = false; }
  } });
  view.replaceChildren(
    ...busy.map((b) => el("a", { class: "card running-banner", href: `#/p/${b.project_id}/r/${b.run_id}` },
      el("span", { class: "busy" }, el("span", { class: "dot" }), "Running now"),
      el("strong", { class: "grow", text: b.project || `run ${b.run_id}` }),
      el("span", { class: "dim small", text: b.phase || "" }))),
    el("div", { class: "card" },
      el("h2", { text: "New app" }),
      el("p", { class: "dim small", text: "The model writes the app, builds and tests it in the offline sandbox, and " +
        "keeps fixing it until its tests pass. Every change is saved as a version you can go back to." }),
      el("div", { class: "row" }, name, plat),
      desc,
      el("details", { class: "small", style: "margin-top:8px" },
        el("summary", { text: "Rebuild an existing app instead (optional)" }),
        el("p", { class: "dim small", text: "Upload the app you want your own version of (a program, an APK, a zip). " +
          "Clean room: first the model studies it and writes SPEC.md, a description of what it does with no code. " +
          "Then a second run builds your new app from the spec alone, without the original." }),
        orig),
      el("div", { class: "row", style: "margin-top:8px" }, el("span", { class: "dim small", text: "Model" }), modelSel,
        el("span", { class: "grow" }), msg, go),
      el("p", { class: "dim small", text: "Command-line tools (Python or Go), web apps that run in the browser, Linux " +
        "desktop apps (GTK, with a .deb package) and Android apps (APK; install it on a phone through the hardware bridge)." })),
    projectList(projects.filter((p) => p.kind === "app"), busy, true));
}

// ------------------------------------------------------------------ project
// Tabs: only the chosen panel is on screen. The choice is kept in the address, so reload and links keep it.
// defs: [{ id, label, nodes, hidden }]
function tabStrip(defs, start, onPick) {
  const strip = el("div", { class: "tabs", role: "tablist" });
  const panels = [];
  const by = new Map();
  for (const d of defs) {
    const count = el("span", { class: "count" });
    const btn = el("button", { role: "tab", id: "tab-" + d.id, "aria-controls": "panel-" + d.id,
      onclick: () => pick(d.id, true) }, d.label, count);
    const panel = el("div", { role: "tabpanel", id: "panel-" + d.id, "aria-labelledby": "tab-" + d.id }, d.nodes);
    btn.hidden = !!d.hidden;
    by.set(d.id, { btn, panel, count });
    strip.append(btn); panels.push(panel);
  }
  function pick(id, byUser) {
    for (const [k, t] of by) {
      const on = k === id;
      t.btn.setAttribute("aria-selected", String(on)); t.btn.tabIndex = on ? 0 : -1; t.panel.hidden = !on;
    }
    if (byUser) onPick(id);
  }
  strip.addEventListener("keydown", (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (!step) return;
    const ids = [...by.keys()].filter((k) => !by.get(k).btn.hidden);
    const cur = ids.findIndex((k) => by.get(k).btn.getAttribute("aria-selected") === "true");
    const next = ids[(cur + step + ids.length) % ids.length];
    e.preventDefault(); pick(next, true); by.get(next).btn.focus();
  });
  pick(by.has(start) ? start : defs[0].id, false);
  return { strip, panels,
    count: (id, n) => { const t = by.get(id); if (t) t.count.textContent = n ? String(n) : ""; },
    show: (id) => { const t = by.get(id); if (t) t.btn.hidden = false; } };
}

function projectTitle(p) {
  const box = el("div", { class: "titlebox" });
  function show() {
    box.replaceChildren(el("h1", { class: "ptitle", text: p.name }),
      el("button", { class: "ghost small", text: "Rename", onclick: edit }));
  }
  function edit() {
    const inp = el("input", { type: "text", value: p.name, maxlength: 100, class: "grow", "aria-label": "Project name" });
    const msg = el("span", { class: "err small" });
    const save = async () => {
      const name = inp.value.trim();
      if (!name) { msg.textContent = "Give it a name."; return; }
      try { p.name = (await api("PATCH", `/api/projects/${p.id}`, { name })).name; show(); }
      catch (e) { msg.textContent = e.message; }
    };
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); if (e.key === "Escape") show(); });
    box.replaceChildren(inp, el("button", { text: "Save", onclick: save }),
      el("button", { class: "ghost", text: "Cancel", onclick: show }), msg);
    inp.focus(); inp.select();
  }
  show();
  return box;
}

async function renderProject(pid, runId, tab) {
  view.replaceChildren(el("p", { class: "dim", text: "Loading…" }));
  let p, mdl;
  try { [p, mdl] = await Promise.all([api("GET", `/api/projects/${pid}`), models()]); }
  catch (e) { view.replaceChildren(el("p", { class: "err", text: e.message })); return; }

  // --- settings
  const modelSel = el("select", { onchange: async () => {
    await api("PATCH", `/api/projects/${pid}`, { model: modelSel.value }); } },
    mdl.models.map((m) => el("option", { value: m.name, selected: m.name === p.model,
      text: `${m.name} (${gb(m.size)}${m.loaded ? ", loaded" : ""})` })));
  if (!p.model && mdl.models.length) modelSel.dispatchEvent(new Event("change"));
  const ctxSel = el("select", { onchange: async () => {
    await api("PATCH", `/api/projects/${pid}`, { num_ctx: +ctxSel.value }); } },
    mdl.ctx_choices.map((c) => el("option", { value: c, selected: c === p.num_ctx, text: kctx(c) + " context" })));

  const isApp = p.kind === "app";
  const settings = el("div", { class: "card" },
    el("div", { class: "row" }, el("a", { href: isApp ? "#/creator" : "#/", text: isApp ? "← Creator" : "← Projects" }),
      el("span", { class: "grow" }),
      isApp ? el("span", { class: "pill", text: PLATFORM_NAMES[p.platform] || p.platform })
        : el("a", { href: `/api/projects/${pid}/report.md`, text: "Export report" })),
    projectTitle(p),
    el("details", { class: "settings" },
      el("summary", { class: "dim small", text: `${p.model || "no model"} · ${kctx(p.num_ctx)} context · settings` }),
    el("div", { class: "row", style: "margin-top:8px" }, modelSel, ctxSel,
      el("label", { class: "dim small", title: "How many model layers to put on the GPUs. Blank = let Ollama decide. Higher is faster until the cards run out of memory." },
        "GPU layers ",
        el("input", { type: "number", min: 0, max: 999, placeholder: "auto", value: p.num_gpu ?? "",
          style: "width:5.5em", onchange: async (e) => {
            const v = e.target.value.trim();
            try { await api("PATCH", `/api/projects/${pid}`, { num_gpu: v === "" ? -1 : +v }); }
            catch (err) { alert(err.message); } } }))),
    el("label", { class: "row small", style: "margin-top:8px",
      title: "Lets the model search the web and read pages and PDFs (datasheets, manuals, docs). Read-only, public " +
        "internet only; your files are never uploaded. The analysis sandbox stays offline either way." },
      el("input", { type: "checkbox", checked: p.web_enabled !== 0, onchange: async (e) => {
        try { await api("PUT", `/api/projects/${pid}/web`, { enabled: e.target.checked }); }
        catch (err) { e.target.checked = !e.target.checked; alert(err.message); } } }),
      "Web lookup (search and read datasheets, manuals, docs; read-only)"),
    el("p", { class: "dim small", text: "Context is a ceiling: it costs nothing until a run fills it. 128K is the tested default; 256K only helps very long sessions." })));

  // --- files
  const fileList = el("div");
  const outCard = el("div", { class: "card outputs", hidden: true });
  const size = (n) => (n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB");
  async function drawFiles() {
    let t;
    try { t = await api("GET", `/api/projects/${pid}/tree`); }
    catch (e) { fileList.replaceChildren(el("p", { class: "err", text: e.message })); return; }
    if (!t.length) {
      tabs.count("files", 0);
      fileList.replaceChildren(el("p", { class: "dim", text: isApp
        ? "Optional: upload sample inputs or a spec for the model to use."
        : "No files yet. Upload a binary, firmware image, capture or APK." }));
      outCard.hidden = true;
      return;
    }
    const uploads = t.filter((f) => f.upload_id);
    tabs.count("files", isApp ? t.filter((f) => !f.upload_id && f.path.startsWith("out/")).length : uploads.length);
    const outs = t.filter((f) => !f.upload_id && f.path.startsWith("out/"));
    const made = t.filter((f) => !f.upload_id && !f.path.startsWith("out/"));
    const isHtml = (f) => /\.html?$/i.test(f.path);
    const outRow = (f) => el("div", { class: "file" },
      el("a", { class: "grow mono", href: `/api/projects/${pid}/raw?path=${encodeURIComponent(f.path)}`,
        text: f.path.slice(4), title: "Download" }),
      isHtml(f) && el("a", { class: "btn small", target: "_blank", rel: "noopener noreferrer",
        href: `/api/projects/${pid}/view?path=${encodeURIComponent(f.path)}`, text: "Open",
        title: "Open in a new tab (sandboxed and offline)" }),
      el("span", { class: "dim small", text: size(f.size) }));
    const row = (f) => el("div", { class: "file" },
      el("a", { class: "grow mono", href: `/api/projects/${pid}/raw?path=${encodeURIComponent(f.path)}`,
        text: f.path, title: "Download" }),
      el("span", { class: "dim small", text: size(f.size) }),
      f.upload_id && el("button", { class: "danger", text: "×", title: "Remove", onclick: async () => {
        if (!confirm(`Remove ${f.path}?`)) return;
        await api("DELETE", `/api/projects/${pid}/files/${f.upload_id}`); refresh(); } }));
    outCard.hidden = !outs.length;
    outCard.replaceChildren(isApp
      ? el("div", { class: "row" }, el("h2", { class: "grow", text: `App files (${outs.length})` }),
          el("a", { class: "btn small", href: `/api/projects/${pid}/app.zip`, text: "Download .zip" }))
      : el("h2", { text: `Built by the model (${outs.length})` }), ...outs.slice(0, 200).map(outRow));
    fileList.replaceChildren(...(uploads.length ? uploads.map(row)
        : [el("p", { class: "dim", text: isApp ? "No uploads (optional: sample inputs for the app)." : "No uploads yet." })]),
      made.length ? el("details", { style: "margin-top:8px" },
        el("summary", { class: "dim small", text: `${made.length} extracted / generated file(s)` }),
        made.slice(0, 500).map(row)) : "");
  }
  const upMsg = el("span", { class: "dim small" });
  const upInput = el("input", { type: "file", multiple: true, onchange: async () => {
    for (const f of upInput.files) {
      upMsg.textContent = `Uploading ${f.name}…`;
      const fd = new FormData(); fd.append("file", f);
      try { await api("POST", `/api/projects/${pid}/files`, fd, true); }
      catch (e) { upMsg.textContent = "Upload failed: " + e.message; return; }
    }
    upMsg.textContent = ""; upInput.value = ""; refresh();
  } });
  const filesCard = el("div", { class: "card" }, el("h2", { text: "Files" }), fileList,
    el("div", { class: "row", style: "margin-top:8px" }, upInput, upMsg));

  // --- ask
  const q = el("textarea", { placeholder: isApp
    ? "Describe a change, e.g. “Add a --json option”, “Make the table sortable”, “The parser crashes on empty input: fix it”"
    : "Ask about these files, e.g. “What does this binary do, and how does it check the password?”" });
  const askBtn = el("button", { text: isApp ? "Build it" : "Ask", onclick: async () => {
    if (!q.value.trim()) return;
    askBtn.disabled = true;
    try {
      const r = await api("POST", `/api/projects/${pid}/runs`, { prompt: q.value });
      q.value = ""; location.hash = `#/p/${pid}/r/${r.id}`;
    } catch (e) { alert(e.message); }
    askBtn.disabled = false;
  } });
  q.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) askBtn.click(); });
  const askCard = el("div", { class: "card" }, el("h2", { text: isApp ? (p.runs.length ? "Change request" : "Describe the app") : "Ask" }), q,
    el("div", { class: "row", style: "margin-top:8px" },
      el("span", { class: "grow dim small", text: "Runs can take a while; you can leave this page and come back." }), askBtn));

  // --- run view, findings, history
  const runCard = el("div", { class: "card" });
  const findCard = el("div", { class: "card" });
  const histCard = el("div", { class: "card" });

  function drawFindings(fs) {
    tabs.count("findings", fs.length);
    findCard.replaceChildren(el("h2", { text: `Findings (${fs.length})` }),
      ...(fs.length ? fs.map((f) => el("div", { class: "finding" },
        el("div", { class: "row" }, el("strong", { class: "grow", text: `#${f.id} ${f.title}` }),
          el("span", { class: "pill " + f.confidence, text: f.confidence }),
          el("button", { class: "danger", text: "×", title: "Delete finding", onclick: async () => {
            if (!confirm("Delete this finding?")) return;
            await api("DELETE", `/api/findings/${f.id}`); refresh(); } })),
        el("div", { class: "detail" }, md(f.detail)),
        el("div", { class: "evid" }, el("span", { class: "dim small", text: "evidence: " }),
          f.evidence.map((sid) => el("a", { href: "javascript:void 0", text: `step ${sid}`,
            onclick: () => showStep(sid) })))))
      : [el("p", { class: "dim", text: "No findings yet. Findings are only recorded with tool evidence." })]));
  }

  function drawHistory(runs, sel) {
    tabs.count("history", runs.length);
    histCard.replaceChildren(el("h2", { text: isApp ? "Requests" : "Questions" }), ...[
      runs.length ? el("div", { class: "runs" }, runs.map((r) =>
        el("a", { href: `#/p/${pid}/r/${r.id}`, class: r.id === sel ? "sel" : null },
          el("span", { class: "pill " + r.status, text: r.status }),
          el("span", { class: "q", text: r.prompt }),
          el("span", { class: "dim small", text: ago(r.created) }))))
      : el("p", { class: "dim", text: "Nothing asked yet." })]);
  }

  const verCard = el("div", { class: "card" });
  const prevCard = el("div", { class: "card" });
  function drawVersions(vs) {
    tabs.count("versions", vs.length);
    verCard.replaceChildren(el("h2", { text: `Versions (${vs.length})` }),
      ...(vs.length ? vs.map((v, i) => el("div", { class: "file" },
        el("strong", { text: `v${v.n}` }),
        el("span", { class: "grow small", text: v.summary }),
        el("span", { class: "dim small", text: `${v.files} files · ${ago(v.created)}` }),
        i === 0 ? el("span", { class: "pill done", text: "current" })
          : el("button", { class: "ghost", text: "Restore", title: "Make this version the current one (the current state is saved first)",
            onclick: async () => {
              if (!confirm(`Restore v${v.n}? The current files are saved as a version first, so nothing is lost.`)) return;
              try { await api("POST", `/api/projects/${pid}/versions/${v.n}/restore`); refresh(); }
              catch (e) { alert(e.message); } } })))
      : [el("p", { class: "dim", text: "Nothing built yet. Each finished request saves the app as a version." })]));
  }
  function drawPreview(vs) {
    if (p.platform !== "web") {
      prevCard.replaceChildren(el("div", { class: "row" }, el("h2", { class: "grow", text: "Use it" }),
          vs.length ? el("a", { class: "btn small", href: `/api/projects/${pid}/app.zip`, text: "Download .zip" }) : ""),
        el("p", { class: "dim small", text: vs.length
          ? "Download the .zip and see its README.md for how to run it. Test results are in the run below."
          : "After the first build you can download the app here. Its files are under Files." }));
      return;
    }
    const src = `/api/projects/${pid}/app/index.html?v=${vs.length ? vs[0].n : 0}`;
    prevCard.replaceChildren(
      el("div", { class: "row" }, el("h2", { class: "grow", text: "Preview" }),
        el("a", { class: "btn small", href: src, target: "_blank", rel: "noopener noreferrer", text: "Open in new tab" })),
      vs.length ? el("iframe", { class: "apppreview", src, sandbox: "allow-scripts allow-modals allow-downloads allow-forms",
          referrerpolicy: "no-referrer", title: "App preview (sandboxed, offline)" })
        : el("p", { class: "dim small", text: "The preview appears after the first build." }));
  }

  async function refresh() {
    const np = await api("GET", `/api/projects/${pid}`);
    drawFiles(); drawHistory(np.runs, selected);
    if (isApp) { drawVersions(np.versions || []); drawPreview(np.versions || []); }
    else drawFindings(np.findings);
  }

  const selected = runId || (p.runs[0] && p.runs[0].id) || null;
  const hwCard = el("div", { class: "card", hidden: true });
  if (isApp) filesCard.querySelector("h2").textContent = "Uploads";
  // The Hardware tab appears once a bridge is set up (Android apps only: a phone to install the APK on).
  const hwTab = { id: "hardware", label: "Hardware", nodes: [hwCard], hidden: true };
  const defs = isApp
    ? [{ id: "app", label: "App", nodes: [prevCard, runCard] },
       { id: "files", label: "Files", nodes: [outCard, filesCard] },
       { id: "versions", label: "Versions", nodes: [verCard] },
       ...(p.platform === "android" ? [hwTab] : []),
       { id: "history", label: "History", nodes: [histCard] }]
    : [{ id: "answer", label: "Answer", nodes: [runCard, outCard] },
       { id: "findings", label: "Findings", nodes: [findCard] },
       { id: "files", label: "Files", nodes: [filesCard] },
       hwTab,
       { id: "history", label: "History", nodes: [histCard] }];
  // a new analysis project starts on Files, because uploading something is the first thing to do
  const first = !isApp && !p.runs.length && !p.files.length ? "files" : defs[0].id;
  const tabs = tabStrip(defs, tab || first, (id) => {
    history.replaceState(null, "", `#/p/${pid}${runId ? "/r/" + runId : ""}/${id}`);
  });
  drawFiles();
  drawHistory(p.runs, selected);
  if (isApp) { drawVersions(p.versions || []); drawPreview(p.versions || []); }
  else drawFindings(p.findings);
  if (!isApp || p.platform === "android") drawHardwareCard(hwCard, pid, (n) => { tabs.show("hardware"); tabs.count("hardware", n); });
  view.replaceChildren(settings, askCard, tabs.strip, ...tabs.panels);
  if (selected) showRun(runCard, selected, refresh);
  else runCard.replaceChildren(el("h2", { text: "Run" }), el("p", { class: "dim", text: isApp ? "Describe the app to start." : "Ask a question to start." }));
}

// ------------------------------------------------------------------ run view
function argText(tool, a) {
  if (!a) return "";
  if (tool === "r2") return `${a.path}: ${a.command}`;
  if (tool === "record_finding") return a.title || "";
  if (typeof a.path === "string" && (tool === "write_file" || tool === "edit_file")) return a.path;
  return Object.entries(a).map(([k, v]) => `${k}=${brief(argValue(v))}`).join(" ");
}
const argValue = (v) => (typeof v === "string" ? v : JSON.stringify(v, null, 1));
const isLong = (t) => t.length > 120 || t.trim().includes("\n");
// One line for the step list: the first line that says something, cut at 100 characters.
function brief(t) {
  if (!isLong(t)) return t.trim();
  const line = (t.split("\n").find((x) => x.trim()) || "").trim();
  return line.slice(0, 100).trimEnd() + "…";
}
// The arguments the one-line summary had to cut (code, file contents...), in full.
function longArgs(s) {
  if (!s.args || s.tool === "record_finding") return [];
  const cut = Object.entries(s.args).map(([k, v]) => [k, argValue(v)])
    .filter(([k, t]) => isLong(t) || (s.tool === "edit_file" && k !== "path"));
  const names = { content: "file contents", old: "old text", new: "new text" };
  return cut.map(([k, t]) => el("details", { class: "arg", open: s.kind !== "tool_error" },
    el("summary", { class: "dim small", text: `${names[k] || k} (${t.split("\n").length} line${t.includes("\n") ? "s" : ""})` }),
    el("pre", { text: t })));
}

function stepEl(s) {
  const k = s.kind;
  if (k === "status") return el("div", { class: "step status", text: "• " + s.content });
  if (k === "approval") return approvalEl(s);
  if (k === "error") return el("div", { class: "step error", text: "✖ " + s.content });
  if (k === "answer") return el("div", { class: "step answer" }, md(s.content));
  if (k === "assistant") return el("div", { class: "step assistant" }, md(s.content));
  if (k === "thinking") {
    const m = s.meta || {};
    return el("div", { class: "step thinking" }, el("details", {},
      el("summary", { text: `💭 Thinking (${s.content.length} chars${m.gen_tps ? ", " + m.gen_tps + " tok/s" : ""}${m.ctx_used ? ", context " + kctx(m.ctx_used) : ""})` }),
      el("pre", { text: s.content })));
  }
  if (k === "tool_call") return el("div", { class: "step tool_call" },
    el("div", { class: "tool" }, "⏳ ", el("span", { class: "name", text: s.tool }), " ", argText(s.tool, s.args)));
  if (k === "tool_result" || k === "tool_error") {
    const m = s.meta || {};
    const more = s.full_len > (s.content || "").length;
    return el("div", { class: "step " + k }, el("details", { open: k === "tool_error" || s.tool === "record_finding" },
      el("summary", { class: "tool" }, k === "tool_error" ? "✖ " : "▸ ",
        el("span", { class: "name", text: s.tool }), " ", argText(s.tool, s.args), " ",
        el("span", { class: "sid", text: `[step ${s.id}] ${m.ms ?? "?"}ms · ${m.chars ?? 0} chars` })),
      ...longArgs(s),
      el("pre", { text: s.content || "" }),
      ...[...(s.content || "").matchAll(/\[image: ([^\]\n]+\.png)\]/g)].map((m) => el("img", { class: "shot", loading: "lazy",
        alt: "screenshot", src: `/api/projects/${(location.hash.match(/#\/p\/(\d+)/) || [])[1]}/image?path=${encodeURIComponent(m[1])}` })),
      more && el("a", { href: "javascript:void 0", class: "small", text: "Show full output",
        onclick: () => showStep(s.id) })));
  }
  return el("div", { class: "step", text: `[${k}] ${s.content || ""}` });
}

async function showRun(card, rid, onEnd) {
  let run;
  try { run = await api("GET", `/api/runs/${rid}`); }
  catch (e) { card.replaceChildren(el("p", { class: "err", text: e.message })); return; }

  const head = el("div", { class: "row" });
  const usage = el("div", { class: "usage" });
  const used = new Map();
  function drawUsage() {
    if (!used.size) { usage.replaceChildren(); return; }
    const calls = [...used.values()].reduce((a, u) => a + u.n, 0);
    const errs = [...used.values()].reduce((a, u) => a + u.err, 0);
    usage.replaceChildren(el("span", { class: "dim small", text: `${calls} tool call(s)${errs ? ", " + errs + " error(s)" : ""}: ` }),
      ...[...used.entries()].sort((a, b) => b[1].n - a[1].n).map(([t, u]) =>
        el("span", { class: "chip" + (u.err ? " haserr" : ""), title: u.err ? u.err + " error(s)" : "",
          text: `${t} ×${u.n}${u.err ? " (" + u.err + " ✖)" : ""}` })));
  }
  const liveBox = el("div");
  const timeline = el("div", { class: "timeline" });
  const answerBox = el("div");
  const stepsBox = el("details", { class: "steps", open: true });
  const stepsSum = el("summary", { class: "dim small" });
  stepsBox.append(stepsSum, timeline);
  let nSteps = 0;
  const thinkToggle = el("label", { class: "dim small toggle" },
    el("input", { type: "checkbox", onchange: (e) => timeline.classList.toggle("nothink", !e.target.checked) }),
    " show thinking");
  timeline.classList.add("nothink");
  function drawAnswer() {
    const r = runState, active = r.status === "queued" || r.status === "running";
    stepsSum.textContent = `${nSteps} step(s) the model took`;
    if (active) { answerBox.replaceChildren(); stepsBox.open = true; return; }
    if (r.answer) {
      answerBox.replaceChildren(el("div", { class: "answer-top" }, el("div", { class: "label", text: "Answer" }), md(r.answer)));
      stepsBox.open = false;
    }
  }
  let pending = null, lastId = 0, liveState = null, runState = run;

  function drawHead() {
    const r = runState;
    const active = r.status === "queued" || r.status === "running";
    head.replaceChildren(el("span", { class: "pill " + r.status, text: r.status }),
      el("span", { class: "grow dim small",
        text: `${run.model} · ${kctx(run.num_ctx)}${r.ctx_used ? " · used " + kctx(r.ctx_used) : ""}` +
          (r.started ? " · " + dur((r.finished || Date.now() / 1000) - r.started) : "") }),
      active ? el("button", { class: "danger", text: "Cancel", onclick: async () => {
        await api("POST", `/api/runs/${rid}/cancel`); } }) : "");
  }

  function drawLive() {
    const lv = liveState, r = runState;
    if (!(r.status === "queued" || r.status === "running") || !lv) { liveBox.replaceChildren(); return; }
    const used = lv.ctx_used || r.ctx_used || 0, total = lv.num_ctx || r.num_ctx;
    const pct = total ? Math.min(100, (100 * used) / total) : 0;
    const streamTxt = lv.phase === "thinking" ? lv.thinking : lv.phase === "writing" ? lv.text : "";
    const since = lv.updated ? Date.now() / 1000 - lv.updated : 0;
    const stream = el("div", { class: "stream", text: streamTxt ? streamTxt.slice(-1500) : "" });
    liveBox.replaceChildren(el("div", { class: "live" },
      el("div", { class: "row" },
        el("span", { class: "phase", text: lv.phase || "working" }),
        el("span", { class: "grow dim small mono", text: lv.detail || "" }),
        lv.tps && el("span", { class: "dim small", text: lv.tps + " tok/s" })),
      lv.phase === "reading context" && el("div", { class: "dim small",
        text: `Model is reading ${kctx(used)}+ of context before replying${since > 5 ? ` (${Math.round(since)}s)` : ""}…` }),
      el("div", { class: "ctxbar" + (pct > 80 ? " hot" : "") }, el("div", { style: `width:${pct}%` })),
      el("div", { class: "dim small", text: `context ${kctx(used)} / ${kctx(total)}` }),
      streamTxt && stream));
    stream.scrollTop = stream.scrollHeight;
  }

  function add(s) {
    if (s.id <= lastId) return; // EventSource reconnects can resend steps
    lastId = s.id;
    if (s.kind === "tool_call" || s.kind === "tool_error") {
      const u = used.get(s.tool) || { n: 0, err: 0 };
      if (s.kind === "tool_call") u.n++; else u.err++;
      used.set(s.tool, u); drawUsage();
    }
    if (s.kind !== "tool_call" && s.kind !== "answer") nSteps++;
    if (s.kind === "tool_call") { pending = stepEl(s); timeline.append(pending); return; }
    if ((s.kind === "tool_result" || s.kind === "tool_error") && pending) { pending.remove(); pending = null; }
    timeline.append(stepEl(s));
  }

  card.replaceChildren(el("h2", { text: "Run" }),
    el("div", { class: "question", text: run.prompt }),
    head, usage, liveBox, answerBox, el("div", { class: "row" }, el("span", { class: "grow" }), thinkToggle), stepsBox);
  run.steps.forEach(add);
  drawHead(); drawAnswer();
  if (jumpToApproval) showApproval();
  if (run.error && !(run.steps || []).some((s) => s.kind === "error"))
    timeline.append(el("div", { class: "step error", text: "✖ " + run.error }));

  if (run.status === "queued" || run.status === "running") {
    const es = new EventSource(`/api/runs/${rid}/events?after=${lastId}`);
    const tick = setInterval(drawLive, 1000);
    cleanup.push(() => { es.close(); clearInterval(tick); });
    es.addEventListener("step", (e) => add(JSON.parse(e.data)));
    es.addEventListener("state", (e) => {
      const d = JSON.parse(e.data);
      runState = d.run; liveState = d.live;
      drawHead(); drawLive(); drawAnswer();
    });
    es.addEventListener("end", async () => {
      es.close(); clearInterval(tick);
      try { runState = await api("GET", `/api/runs/${rid}`); } catch {}
      drawHead(); drawLive(); drawAnswer(); onEnd();
    });
  }
}

// ------------------------------------------------------------------ hardware
function approvalEl(s) {
  const m = s.meta || {};
  const box = el("div", { class: "approval" + (m.risk === "write" ? " write" : "") });
  const head = m.auto
    ? el("div", {}, "⚡ ", el("b", { text: "Hardware change made without asking" }))
    : el("div", {}, "✋ ", el("b", { text: "The model asks to use hardware" }),
      el("span", { class: "dim small", text: "  · it waits for your answer (30 min)" }));
  const btns = el("div", { class: "row" });
  const pre = el("pre", { text: s.content || "" });
  box.append(head, pre, btns);
  async function decide(decision, scope) {
    btns.querySelectorAll("button").forEach((b) => (b.disabled = true));
    try { draw(await api("POST", `/api/approvals/${m.approval_id}`, { decision, scope })); }
    catch (e) { btns.append(el("span", { class: "err", text: e.message })); }
  }
  function draw(a) {
    if (a.status === "pending") {
      btns.replaceChildren(
        el("button", { text: "Approve", onclick: () => decide("approve", "once") }),
        m.run_scope_ok ? el("button", { class: "ghost", text: "Approve for this run",
          title: "Also allow further text sent to this serial port during this run",
          onclick: () => decide("approve", "run") }) : "",
        el("button", { class: "danger", text: "Deny", onclick: () => decide("deny") }));
      return true;
    }
    const txt = { approved: a.scope === "auto" ? "⚡ Ran without asking (the project's switch is on)"
      : a.scope === "run" ? "✅ Approved for this run" : "✅ Approved", denied: "⛔ Denied",
      expired: "⌛ Not answered in time (treated as denied)" }[a.status] || a.status;
    btns.replaceChildren(el("span", { class: "decided", text: txt }),
      a.decided ? el("span", { class: "dim small", text: " · " + ago(a.decided) }) : "");
    return false;
  }
  let seen = false;
  (async function poll() {
    if (box.isConnected) seen = true; else if (seen) return;   // card left the page: stop
    let again = true;
    try { again = draw(await api("GET", `/api/approvals/${m.approval_id}`)); } catch {}
    if (again) setTimeout(poll, 2000);
  })();
  return box;
}

async function drawHardwareCard(card, pid, onCount) {
  let hw, al;
  try { [hw, al] = await Promise.all([api("GET", "/api/hardware"), api("GET", `/api/projects/${pid}/hardware`)]); }
  catch { return; }
  if (!hw.configured) return;
  card.hidden = false;
  const allowed = new Map(al.allowed.map((d) => [d.id, d]));
  const title = el("h2");
  function drawCount() { title.textContent = `Hardware (${allowed.size} enabled)`; onCount(allowed.size); }
  drawCount();
  const devs = new Map((hw.devices || []).map((d) => [d.id, d]));
  for (const [id, d] of allowed) if (!devs.has(id)) devs.set(id, { ...d, missing: true });
  const note = el("span", { class: "dim small" });
  const sw = el("input", { type: "checkbox", checked: !!al.auto_approve, onchange: async () => {
    if (sw.checked && !confirm("Let this project's runs change hardware WITHOUT asking you?\n\n" +
        "Writing flash, programming chips, typing into consoles, halting CPUs and I2C scans will run as soon " +
        "as the model asks. Backups before writes and read-only drive imaging still apply. Every action is " +
        "still shown in the run and logged.")) { sw.checked = false; return; }
    try { const r = await api("PUT", `/api/projects/${pid}/hardware`, { auto_approve: sw.checked });
      drawSwitch(r.auto_approve); }
    catch (e) { sw.checked = !sw.checked; note.textContent = e.message; } } });
  const swLabel = el("span", { class: "small" });
  const swRow = el("label", { class: "row", style: "margin:8px 0" }, sw, swLabel);
  function drawSwitch(on) {
    swRow.style.color = on ? "var(--bad)" : "";
    swLabel.replaceChildren(on ? el("b", { text: "ON: hardware changes run without asking you" })
      : "Change hardware without asking (off: every change waits for your Approve)");
  }
  drawSwitch(!!al.auto_approve);
  async function save() {
    try {
      await api("PUT", `/api/projects/${pid}/hardware`, { devices: [...allowed.values()] });
      note.textContent = `saved · ${allowed.size} enabled`; drawCount();
    } catch (e) { note.textContent = e.message; }
  }
  const rows = [...devs.values()].map((d) => {
    const cb = el("input", { type: "checkbox", checked: allowed.has(d.id), onchange: () => {
      if (cb.checked) allowed.set(d.id, { id: d.id, label: d.label, kind: d.kind }); else allowed.delete(d.id);
      save(); } });
    return el("label", { class: "hwdev" }, cb,
      el("span", { class: "mono small", text: d.id }),
      el("span", { class: "grow small", text: d.label || "" }),
      d.missing ? el("span", { class: "bad small", text: "not connected" }) : "",
      d.protected ? el("span", { class: "dim small", title: d.why_protected || "",
        text: d.kind === "block" ? "in use: health only" : "protected" }) : "");
  });
  card.replaceChildren(title,
    el("p", { class: "dim small", text: "Tick the devices this project's runs may use. Reading is automatic; " +
      "anything that changes or disturbs a device asks you first. " +
      "Bridges: " + hw.bridges.map((b) => b.error ? `${b.name} (offline)`
        : `${b.name}${b.health.test_mode ? " (TEST MODE)" : ""}`).join(", ") }),
    ...(rows.length ? rows : [el("p", { class: "dim small", text: "No devices on the bridge." })]),
    swRow,
    el("div", { class: "row" }, note));
}

async function renderHardware() {
  view.replaceChildren(el("p", { class: "dim", text: "Loading…" }));
  let hw;
  try { hw = await api("GET", "/api/hardware"); }
  catch (e) { view.replaceChildren(el("p", { class: "err", text: e.message })); return; }
  const bridgeBox = el("div");
  const devBox = el("div");
  const logBox = el("div", { class: "hwlog" });
  const addMsg = el("span", { class: "small" });
  const addName = el("input", { placeholder: "name, e.g. thinkpad", style: "width:11em" });
  const addUrl = el("input", { type: "url", placeholder: "http://100.x.y.z:8765", style: "min-width:16em" });
  const addTok = el("input", { type: "password", placeholder: "token from the installer", style: "min-width:16em", autocomplete: "off" });

  function bridgeRow(b) {
    const name = el("input", { value: b.name, style: "width:11em" });
    const url = el("input", { type: "url", value: b.url, style: "min-width:16em" });
    const tok = el("input", { type: "password", placeholder: "(saved; type to replace)", style: "min-width:16em", autocomplete: "off" });
    const msg = el("span", { class: "small" });
    const save = async () => {
      msg.textContent = "Saving…";
      try { hw = await api("PUT", `/api/hardware/bridges/${encodeURIComponent(b.name)}`,
        { url: url.value, token: tok.value || null, name: name.value }); draw(); }
      catch (e) { msg.textContent = e.message; }
    };
    const remove = async () => {
      if (!confirm(`Remove bridge "${b.name}" from RE Bench? Projects keep their ticks but its devices show as not connected.`)) return;
      try { hw = await api("DELETE", `/api/hardware/bridges/${encodeURIComponent(b.name)}`); draw(); }
      catch (e) { msg.textContent = e.message; }
    };
    const h = b.health;
    return el("div", { class: "hwbridge" },
      el("div", { class: "row" }, name, url, tok, el("button", { text: "Save", onclick: save }),
        el("button", { class: "ghost", text: "Remove", onclick: remove }), msg),
      b.error ? el("p", { class: "err small", text: b.error })
        : el("p", { class: "small" }, "✅ ", el("b", { text: h.host }), ` · bridge ${h.version}`,
            h.test_mode ? el("b", { class: "bad", text: " · TEST MODE (emulated devices)" }) : "",
            h.allow_writes ? "" : " · read-only", ` · ${gb(h.free_bytes)} free for images`,
            el("div", { class: "dim small", text: "Tools: " + Object.entries(h.tools)
              .map(([k, v]) => (v ? "✓ " : "✗ ") + k).join("  ") })));
  }

  function draw() {
    bridgeBox.replaceChildren(...(hw.bridges.length ? hw.bridges.map(bridgeRow)
      : [el("p", { class: "dim", text: "No bridges yet. Add one below." })]));
    const byBridge = hw.bridges.filter((b) => !b.error);
    devBox.replaceChildren(...(byBridge.length ? byBridge.flatMap((b) => [
      el("h3", { class: "small", text: `${b.name} (${b.health.host})` }),
      ...(b.devices.length ? b.devices : [{ id: "", label: "nothing plugged in", ops: [] }]).map((d) => el("div", { class: "hwdev" },
        el("span", { class: "mono small", text: d.id }), el("span", { class: "grow small", text: d.label }),
        el("span", { class: "dim small", text: d.ops.join(", ") }),
        d.protected ? el("span", { class: "dim small", title: d.why_protected, text: "🔒 " + (d.why_protected || "protected") }) : ""))])
      : [el("p", { class: "dim", text: "No bridge is reachable right now." })]));
  }

  async function add() {
    addMsg.textContent = "Adding…";
    const n = addName.value.trim().toLowerCase();
    if (!n) { addMsg.textContent = "Give it a name."; return; }
    try {
      hw = await api("PUT", `/api/hardware/bridges/${encodeURIComponent(n)}`, { url: addUrl.value, token: addTok.value || null });
      addName.value = addUrl.value = addTok.value = "";
      const b = hw.bridges.find((x) => x.name === n);
      addMsg.textContent = b && b.error ? "Added, but: " + b.error : "Added.";
      draw();
    } catch (e) { addMsg.textContent = e.message; }
  }

  async function loadLog() {
    let a;
    try { a = await api("GET", "/api/hardware/audit"); } catch (e) { logBox.textContent = e.message; return; }
    const t = (x) => (x ? new Date(x * 1000).toLocaleString() : "");
    const items = [
      ...a.approvals.map((x) => el("div", {}, el("span", { class: "dim", text: t(x.created) + "  " }),
        `approval #${x.id}: ${x.op} on ${x.device} (${x.risk}) → `, el("b", { text: x.status + (x.scope === "run" ? " for run" : x.scope === "auto" ? " automatically (switch on)" : "") }),
        el("a", { href: `#/p/${x.project_id}/r/${x.run_id}`, text: "  run " + x.run_id }))),
      ...a.local.map((x) => el("div", {}, el("span", { class: "dim", text: t(x.created) + "  " }),
        `${x.op} on ${x.device} · job ${x.job} → `, el("b", { text: x.status }), x.detail ? " · " + x.detail.slice(0, 160) : "",
        x.project ? el("span", { class: "dim", text: "  (" + x.project + ")" }) : ""))];
    logBox.replaceChildren(el("h3", { class: "small", text: "In RE Bench" }), ...(items.length ? items : [el("div", { class: "dim", text: "Nothing yet." })]),
      el("h3", { class: "small", text: "On the bridges (append-only, the model cannot change them)" }),
      ...((a.bridge || []).length ? a.bridge.map((x) => el("div", { class: "mono" },
        x.error ? el("span", { class: "err", text: `${x.bridge}: ${x.error}` })
          : `${x.bridge} ${x.time} ${x.event} ${x.op || ""} ${x.device || ""} ${x.status || ""} ${x.job || ""} ${(x.message || "").slice(0, 120)}`))
        : [el("div", { class: "dim", text: hw.configured ? "Empty." : "No bridge." })]));
  }

  view.replaceChildren(
    el("div", { class: "card" },
      el("div", { class: "row" }, el("a", { href: "#/", text: "← Projects" })),
      el("h1", { style: "font-size:20px;margin:10px 0", text: "Hardware bridges" }),
      el("p", { class: "dim small", text: "A small service on each machine your hardware plugs into (laptop, desktop, Pi), " +
        "so nothing has to be plugged into the server. The model can only use devices you tick in a project, reads " +
        "freely, and must ask you before anything that changes or disturbs a device. Disks are imaged through " +
        "read-only access; flash and microcontrollers are backed up before any write." }),
      bridgeBox,
      el("h3", { class: "small", text: "Add a bridge" }),
      el("div", { class: "row" }, addName, addUrl, addTok, el("button", { text: "Add", onclick: add }), addMsg)),
    el("div", { class: "card" }, el("h2", { text: "Devices" }), devBox,
      el("p", { class: "dim small", text: "Disks with anything mounted are locked to health checks: unmount them to image. " +
        "On a Windows bridge, USB devices appear after you attach them (rebench-usb.ps1)." })),
    el("div", { class: "card" }, el("details", { open: !hw.configured },
      el("summary", {}, el("h2", { style: "display:inline", text: "Set up a bridge" })),
      el("h3", { class: "small", text: "Linux (Kali, Debian, Ubuntu, Raspberry Pi OS)" }),
      el("ol", { class: "small" },
        el("li", { text: "Copy the bridge folder from the RE Bench repo to the machine (scp -r bridge user@laptop:)." }),
        el("li", { text: "On it: cd bridge && sudo sh install.sh" }),
        el("li", { text: "Add it above with a name, plus the address and token it prints. Use its Tailscale address if you have Tailscale." })),
      el("h3", { class: "small", text: "Windows 10/11 (runs the same bridge inside WSL2)" }),
      el("ol", { class: "small" },
        el("li", { text: "Copy the bridge folder to the PC." }),
        el("li", { text: "In PowerShell as administrator: powershell -ExecutionPolicy Bypass -File bridge\\windows\\setup.ps1" }),
        el("li", { text: "Add it above with the address and token it prints." }),
        el("li", { text: "When you plug in an adapter: bridge\\windows\\rebench-usb.ps1 (lists USB devices and attaches the one you pick)." })))),
    el("div", { class: "card" }, el("h2", { text: "Activity log" }), logBox));
  draw(); loadLog();
}

// ------------------------------------------------------------------ memory
async function renderMemory() {
  view.replaceChildren(el("p", { class: "dim", text: "Loading…" }));
  let m;
  try { m = await api("GET", "/api/memory"); }
  catch (e) { view.replaceChildren(el("p", { class: "err", text: e.message })); return; }
  const listBox = el("div");
  const msg = el("span", { class: "small" });
  const t = (x) => (x ? new Date(x * 1000).toLocaleString() : "");

  const onoff = el("input", { type: "checkbox", checked: m.enabled, onchange: async () => {
    try { m = await api("PUT", "/api/memory/settings", { enabled: onoff.checked }); draw(); }
    catch (e) { onoff.checked = !onoff.checked; msg.textContent = e.message; } } });

  function noteRow(n) {
    const box = el("textarea", { rows: 2, text: n.text });
    box.value = n.text;
    const note = el("span", { class: "small" });
    const save = async () => {
      try { m = await api("PUT", `/api/memory/${n.id}`, { text: box.value }); draw(); }
      catch (e) { note.textContent = e.message; }
    };
    const del = async () => {
      try { m = await api("DELETE", `/api/memory/${n.id}`); draw(); } catch (e) { note.textContent = e.message; }
    };
    return el("div", { class: "memnote" }, box,
      el("div", { class: "row small dim" },
        el("span", { class: "grow", text: `note ${n.id} · ${n.author === "user" ? "written by you" : "written by the AI"}` +
          (n.source_run ? ` in run ${n.source_run}` : "") + ` · ${t(n.updated)} · used ${n.uses}×` }),
        el("button", { class: "ghost", text: "Save", onclick: save }),
        el("button", { class: "ghost", text: "Delete", onclick: del }), note));
  }

  // add a note by hand
  const scope = el("select", {}, el("option", { value: "", text: "General (all projects)" }));
  const addBox = el("textarea", { rows: 2, placeholder: "Something the AI should always know, e.g. how your lab is set up" });
  async function fillProjects() {
    try {
      const ps = await api("GET", "/api/projects");
      (ps.projects || ps).forEach((p) => scope.append(el("option", { value: String(p.id), text: p.name })));
    } catch { /* general notes still work */ }
  }
  const add = async () => {
    try {
      m = await api("POST", "/api/memory", { text: addBox.value, project_id: scope.value ? +scope.value : null });
      addBox.value = ""; msg.textContent = "Saved."; draw();
    } catch (e) { msg.textContent = e.message; }
  };

  function draw() {
    onoff.checked = m.enabled;
    const sections = [
      el("h2", { text: `General lessons (${m.general.length})` }),
      el("p", { class: "dim small", text: "Shown to every run whose task they match (the best 10)." }),
      ...(m.general.length ? m.general.map(noteRow) : [el("p", { class: "dim", text: "None yet." })]),
      ...m.projects.flatMap((p) => [
        el("h2", {}, el("a", { href: `#/p/${p.id}`, text: p.name }), ` (${p.notes.length})`),
        ...p.notes.map(noteRow)])];
    listBox.replaceChildren(...sections);
  }

  view.replaceChildren(
    el("div", { class: "card" },
      el("div", { class: "row" }, el("a", { href: "#/", text: "← Projects" })),
      el("h1", { style: "font-size:20px;margin:10px 0", text: "Memory" }),
      el("p", { class: "dim small", text: "The model never changes; like a notebook, it keeps short notes. After each run it " +
        "writes down what's worth knowing next time: facts about that project's target, and general lessons. New runs " +
        "start with the relevant notes, and can search all earlier runs and findings with the recall tool " +
        `(${m.indexed} indexed). Fix or delete anything wrong here; a wrong note would mislead every later run.` }),
      el("label", { class: "row", style: "margin:8px 0" }, onoff,
        el("span", { text: "Use memory (off: runs neither read nor write notes, and recall is disabled)" }))),
    el("div", { class: "card" }, el("h2", { text: "Add a note" }), addBox,
      el("div", { class: "row", style: "margin-top:6px" }, scope, el("button", { text: "Add", onclick: add }), msg)),
    el("div", { class: "card" }, listBox));
  draw(); fillProjects();
}

// ------------------------------------------------------------------ alerts (Discord)
async function renderAlerts() {
  view.replaceChildren(el("p", { class: "dim", text: "Loading…" }));
  let s;
  try { s = await api("GET", "/api/alerts"); }
  catch (e) { view.replaceChildren(el("p", { class: "err", text: e.message })); return; }
  const status = el("p"), msg = el("p", { class: "small", role: "status" });
  const hook = el("input", { type: "password", autocomplete: "off", class: "grow", "aria-label": "Discord webhook link" });
  const link = el("input", { class: "grow", "aria-label": "RE Bench address", placeholder: location.origin });
  link.value = s.link || location.origin;
  const testBtn = el("button", { class: "ghost", text: "Send test", onclick: () => run(testBtn, async () => {
    s = await api("POST", "/api/alerts/test"); return "Test sent. Check Discord on your phone and PC."; }) });
  const forget = el("button", { class: "danger", text: "Disconnect", onclick: () => {
    if (confirm("Stop sending alerts and delete the saved Discord link?"))
      run(forget, async () => { s = await api("DELETE", "/api/alerts"); return "Disconnected."; });
  } });
  const saveHook = el("button", { onclick: () => run(saveHook, async () => {
    if (!hook.value.trim()) throw new Error("Paste the webhook link first.");
    s = await api("PUT", "/api/alerts", { webhook: hook.value, link: link.value });
    hook.value = ""; draw();
    s = await api("POST", "/api/alerts/test");
    return "Connected, and a test was sent. Check Discord on your phone and PC."; }) });
  const saveLink = el("button", { class: "ghost", text: "Save", onclick: () => run(saveLink, async () => {
    s = await api("PUT", "/api/alerts", { link: link.value }); return "Saved."; }) });

  async function run(btn, job) {
    btn.disabled = true; msg.className = "small"; msg.textContent = "Working…";
    try { msg.textContent = await job(); }
    catch (e) { msg.className = "small err"; msg.textContent = e.message; }
    btn.disabled = false; draw();
  }
  function toggle(key, label) {
    const box = el("input", { type: "checkbox", checked: s[key], onchange: () => run(box, async () => {
      try { s = await api("PUT", "/api/alerts", { [key]: box.checked }); }
      catch (e) { box.checked = !box.checked; throw e; }
      return "Saved."; }) });
    return el("label", { class: "row check" }, box, el("span", { text: label }));
  }
  function draw() {
    status.className = s.problem ? "err" : s.configured ? "" : "dim";
    status.textContent = s.problem ? "Problem: " + s.problem
      : s.configured ? "✓ Connected to Discord." + (s.last_sent ? " Last alert: " + new Date(s.last_sent * 1000).toLocaleString() : "")
      : "Not connected yet.";
    testBtn.hidden = forget.hidden = !s.configured;
    hook.placeholder = s.configured ? "Paste a new link to replace the saved one" : "https://discord.com/api/webhooks/…";
    saveHook.textContent = s.configured ? "Replace and test" : "Connect and test";
  }

  view.replaceChildren(
    el("div", { class: "card" },
      el("div", { class: "row" }, el("a", { href: "#/", text: "← Projects" })),
      el("h1", { style: "font-size:20px;margin:10px 0", text: "Alerts" }),
      el("p", { class: "dim small", text: "Get a Discord message on your phone and PC when a run needs you. Only the project " +
        "name and what happened are sent, never questions, answers or files. Benchmark runs stay quiet." }),
      status, el("div", { class: "row" }, testBtn, forget), msg),
    el("div", { class: "card" }, el("h2", { text: "Discord link" }),
      el("ol", { class: "small" },
        el("li", { text: "In Discord, make a private server just for you, with a channel for these alerts." }),
        el("li", { text: "Open that channel's settings (the gear), then Integrations, Webhooks, New Webhook." }),
        el("li", { text: "Press Copy Webhook URL and paste it here." })),
      el("div", { class: "row" }, hook, saveHook),
      el("p", { class: "dim small", text: "Treat the link like a password: anyone who has it can post in that channel. It is " +
        "stored on your server only and never shown again." })),
    el("div", { class: "card" }, el("h2", { text: "Send me a message when" }),
      toggle("approval", "The AI needs my OK to use hardware (30 minutes to answer)"),
      toggle("done", "A run is done"),
      toggle("failed", "A run failed"),
      toggle("hide_names", "Hide project names (messages say \"A project\")")),
    el("div", { class: "card" }, el("h2", { text: "Address in the messages" }),
      el("p", { class: "dim small", text: "Tapping a message opens this address. For links that also work away from home, " +
        "use the server's Tailscale address." }),
      el("div", { class: "row" }, link, saveLink)));
  draw();
}

// ------------------------------------------------------------------ tools
async function renderTools() {
  view.replaceChildren(el("p", { class: "dim", text: "Loading…" }));
  let t;
  try { t = await api("GET", "/api/tools"); }
  catch (e) { view.replaceChildren(el("p", { class: "err", text: e.message })); return; }
  const status = el("div", { class: "dim small" });
  const btn = el("button", { text: "Run check", onclick: () => check() });
  const list = el("div", { class: "tools" });
  function draw() {
    const res = t.results || {};
    const bad = Object.values(res).filter((r) => !r.ok).length;
    status.replaceChildren(t.checked
      ? (t.error ? el("span", { class: "err", text: "Check failed: " + t.error })
        : `Checked ${ago(t.checked)}: ${Object.keys(res).length - bad} working, ${bad} broken`)
      : "Not checked yet.",
      t.sandbox_alive ? "" : el("span", { class: "bad", text: " · sandbox is down" }));
    list.replaceChildren(...t.tools.map((x) => {
      const r = res[x.name];
      const icon = !r ? "…" : r.ok ? "✅" : "❌";
      return el("details", { class: "toolrow" + (r && !r.ok ? " broken" : "") },
        el("summary", {},
          el("span", { class: "ticon", text: icon }),
          el("span", { class: "name mono", text: x.name }),
          el("span", { class: "grow dim small" }, x.engine ? el("span", { class: "engine", text: x.engine }) : "", x.summary),
          el("span", { class: "dim small", text: x.where })),
        r && el("div", { class: "small mono", text: (r.ok ? "" : "Problem: ") + (r.detail || "") + ` (${r.seconds}s)` }),
        el("div", { class: "small", text: x.description }),
        x.params.length ? el("div", { class: "dim small", text: "arguments: " + x.params.join(", ") }) : "");
    }));
  }
  async function check() {
    btn.disabled = true; btn.textContent = "Checking…";
    status.textContent = "Running the self-test in the sandbox (waits for any tool call in progress)…";
    try { t = await api("POST", "/api/tools/check"); } catch (e) { t.error = e.message; t.checked = Date.now() / 1000; }
    btn.disabled = false; btn.textContent = "Run check"; draw();
  }
  view.replaceChildren(el("div", { class: "card" },
    el("div", { class: "row" }, el("a", { href: "#/", text: "← Projects" })),
    el("h1", { style: "font-size:20px;margin:10px 0", text: `Tools (${t.tools.length})` }),
    el("p", { class: "dim small", text: "Every run gets all of these; the model picks what it needs. The check runs each tool's programs in the sandbox (version flags and tiny real runs)." }),
    el("div", { class: "row" }, status, el("span", { class: "grow" }), btn), list));
  draw();
  if (!t.checked) check();
}

route();
