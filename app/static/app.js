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
// "qwen4-uncensored:35b-q4" -> "qwen4-uncensored:35b": short, but the two models stay easy to tell apart
const shortModel = (n) => (n || "no model").replace(/^([^:]+:\d+(?:\.\d+)?b)\b.*$/i, "$1");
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
let onHost = null;         // the open project page listens in on every poll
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
  const chat = $("#tab-chat");
  if (chat && chat.offsetParent) chat.click();   // phones: the conversation may be behind another tab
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
    const names = h.loaded.map((m) => m.name), run = busy[0];
    const model = names.length ? names.map(shortModel).join(" + ") : run ? "Loading model" : "No model loaded";
    const state = !names.length ? "" : run ? "working" : "ready";
    bar.replaceChildren(...[
      !h.ollama ? el("span", { class: "bad", text: "Ollama unreachable" })
        : el(run ? "a" : "span", { class: "model", href: run && `#/p/${run.project_id}/r/${run.run_id}`,
            title: (names.length ? "In memory: " + names.join(", ") : "The model loads when a run starts") +
              (run ? `. Working on: ${run.project || "run " + run.run_id} (${run.phase || "working"}). Click to open it.` : "") },
          el("span", { class: "sdot " + (run ? "live" : names.length ? "ok" : "") }), el("b", { text: model }), state && " " + state),
      el("span", { text: `${Math.floor(h.mem_available / 1e9)} GB free`, title: `Memory free: ${gb(h.mem_available)} of ${gb(h.mem_total)}` }),
      h.sandbox ? null : el("span", { class: "bad", text: "sandbox down" })].filter(Boolean));
    if (onHost) onHost(h);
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
let cleanup = [], routeSeq = 0;
function route() {
  routeSeq++;
  cleanup.forEach((f) => f()); cleanup = [];
  const more = $("details.more");
  more.open = false;
  document.body.classList.toggle("workspace", location.hash.startsWith("#/p/"));
  document.querySelectorAll("nav a.navlink").forEach((a) => a.classList.toggle("on", a.getAttribute("href") === (location.hash || "#/")));
  more.classList.toggle("on", !!more.querySelector("a.on"));
  const m = location.hash.match(/^#\/p\/(\d+)(?:\/r\/(\d+))?(?:\/([a-z]+))?$/);
  document.body.classList.toggle("home", !m && !/^#\/(creator|tools|hardware|memory|alerts)$/.test(location.hash));
  if (m) renderProject(+m[1], m[2] ? +m[2] : null, m[3] || null);
  else if (location.hash === "#/creator") renderCreator();
  else if (location.hash === "#/tools") renderTools();
  else if (location.hash === "#/hardware") renderHardware();
  else if (location.hash === "#/memory") renderMemory();
  else if (location.hash === "#/alerts") renderAlerts();
  else renderHome();
}
window.addEventListener("hashchange", route);
// the More and Settings menus close on a click elsewhere or Escape
const closeMenus = (keep) => document.querySelectorAll("details.more[open], details.settings[open]").forEach((d) => {
  if (!keep || !d.contains(keep)) d.open = false; });
document.addEventListener("click", (e) => closeMenus(e.target));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenus(); });

let MODELS = null;
async function models() {
  if (!MODELS) MODELS = await api("GET", "/api/models");
  return MODELS;
}

// ------------------------------------------------------------------ home
// The first real sentence of an answer, as plain text.
function gist(text) {
  let code = false;
  for (const raw of (text || "").split("\n")) {
    if (/^\s*```/.test(raw)) { code = !code; continue; }
    if (code || /^\s*(#{1,6}\s|\||[-*_]{3,}\s*$|\*\*[^*]{1,40}\*\*:?\s*$)/.test(raw)) continue;   // headings, tables, lines
    const t = raw.replace(/^\s*(?:[-*>]|\d+\.)\s+/, "").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").replace(/\*\*|__|`/g, "").trim();
    if (t) return t;
  }
  return "";
}
let jumpToFinding = 0;   // set by a finding on Home, used once its project has opened

async function renderHome() {
  const my = routeSeq;
  view.replaceChildren(el("p", { class: "dim", text: "Loading…" }));
  let projects, mdl, found, host = null;
  try {
    [projects, mdl, found, host] = await Promise.all([api("GET", "/api/projects"), models(),
      api("GET", "/api/findings/recent").catch(() => []), api("GET", "/api/host").catch(() => null)]);
  } catch (e) { if (my === routeSeq) view.replaceChildren(el("p", { class: "err", text: e.message })); return; }
  if (my !== routeSeq) return;   // the user already went somewhere else

  // --- start box: a question, files, or both. A project is only made when you press the button.
  let files = [], made = null;
  const chips = el("div", { class: "chips" });
  const msg = el("div", { class: "small", role: "status" });
  const q = el("textarea", { rows: 2, "aria-label": "Your question", placeholder: "Drop a file here, or just ask something" });
  const name = el("input", { type: "text", maxlength: 100, class: "grow", "aria-label": "Project name (optional)",
    placeholder: "Name (or it names itself)" });
  const picker = el("input", { type: "file", multiple: true, hidden: true, onchange: () => { add(picker.files); picker.value = ""; } });
  const go = el("button", { onclick: start });
  // hardware for the new project: nothing is ticked until you tick it, and it is saved before the first run starts
  const hwPick = new Map();
  const hwBox = el("div", { class: "hwpick", hidden: true });
  const hwBtn = el("button", { class: "ghost", "aria-expanded": "false", onclick: async () => {
    hwBox.hidden = !hwBox.hidden;
    hwBtn.setAttribute("aria-expanded", String(!hwBox.hidden));
    if (!hwBox.hidden) await drawHw();
  } });
  async function drawHw() {
    hwBox.replaceChildren(el("p", { class: "dim small", text: "Looking for connected devices…" }));
    let hw;
    try { hw = await api("GET", "/api/hardware"); }
    catch (e) { hwBox.replaceChildren(el("p", { class: "err small", text: e.message })); return; }
    hwBox.replaceChildren(...(hw.configured
      ? [el("div", { class: "row nowrap" }, el("p", { class: "dim small grow", text: "Tick what this project may use. Anything that changes a device still asks you first." }),
          el("button", { class: "ghost small", text: "Look again", onclick: drawHw })), ...deviceGroups(hw, hwPick, draw)]
      : [el("p", { class: "dim small" }, "No computer with hardware is connected yet. Set one up on the ", el("a", { href: "#/hardware", text: "Hardware" }), " page.")]));
  }
  function add(list) { files.push(...list); msg.textContent = ""; draw(); q.focus({ preventScroll: true }); }
  function draw() {
    chips.hidden = !files.length && !hwPick.size;
    hwBtn.textContent = "Hardware" + (hwPick.size ? ` (${hwPick.size})` : "");
    chips.replaceChildren(...files.map((f) => el("span", { class: "filechip" }, el("span", { class: "cut", text: f.name }),
      el("button", { class: "link", text: "×", title: "Leave this file out", "aria-label": `Leave out ${f.name}`,
        onclick: () => { files = files.filter((x) => x !== f); draw(); } }))),
      ...[...hwPick.values()].map((d) => el("span", { class: "filechip hw", title: d.id }, el("span", { class: "cut", text: d.label || d.id }),
        el("button", { class: "link", text: "×", title: "Leave this device out", "aria-label": `Leave out ${d.label || d.id}`,
          onclick: () => { hwPick.delete(d.id); draw(); if (!hwBox.hidden) drawHw(); } }))));
    go.textContent = q.value.trim() ? "Start" : files.length || hwPick.size ? "Create project" : "Blank project";
    go.classList.toggle("ghost", !q.value.trim() && !files.length && !hwPick.size);
    q.style.height = "auto"; q.style.height = Math.min(q.scrollHeight, 260) + "px";
  }
  async function start() {
    if (go.disabled) return;
    go.disabled = true;
    const text = q.value.trim();
    const say = (t, bad) => { msg.className = "small " + (bad ? "err" : "dim"); msg.textContent = t; };
    try {
      if (!made) {   // after a failed upload, trying again goes on with the same project
        const def = mdl.models.find((m) => m.name === mdl.default_model) || mdl.models.find((m) => m.loaded) || mdl.models[0];
        made = await api("POST", "/api/projects", {
          name: name.value.trim() || (files.length ? nameFromFile(files[0].name) : nameFromText(text)) || "untitled",
          model: def ? def.name : null, num_ctx: mdl.default_ctx || 131072 });
      }
      if (hwPick.size) await api("PUT", `/api/projects/${made.id}/hardware`, { devices: [...hwPick.values()] });
      while (files.length) {
        say(`Uploading ${files[0].name}…`);
        const fd = new FormData(); fd.append("file", files[0]);
        await api("POST", `/api/projects/${made.id}/files`, fd, true);
        files.shift(); draw(); go.textContent = "Starting…";
      }
      const r = text ? await api("POST", `/api/projects/${made.id}/runs`, { prompt: text }) : null;
      if (my === routeSeq) location.hash = `#/p/${made.id}` + (r ? `/r/${r.id}` : "");
    } catch (e) { say(e.message, true); draw(); go.disabled = false; }
  }
  q.addEventListener("input", draw);
  q.addEventListener("keydown", (e) => {   // same as in a project: Enter sends on a computer
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && (e.ctrlKey || e.metaKey || matchMedia("(pointer: fine)").matches)) {
      e.preventDefault(); if (q.value.trim() || files.length) start(); } });
  name.addEventListener("keydown", (e) => { if (e.key === "Enter") start(); });
  const box = el("div", { class: "startbox" }, chips, q, msg,
    el("div", { class: "row" }, el("button", { class: "ghost", text: "Add files", onclick: () => picker.click() }), hwBtn, name, go), hwBox, picker);
  const onDrag = (e) => {
    if (!e.dataTransfer || ![...e.dataTransfer.types].includes("Files")) return;
    e.preventDefault(); box.classList.toggle("over", e.type === "dragover");
    if (e.type === "drop") add(e.dataTransfer.files);
  };
  for (const t of ["dragover", "dragleave", "drop"]) {
    document.addEventListener(t, onDrag); cleanup.push(() => document.removeEventListener(t, onDrag));
  }

  // --- right now: what runs and what is queued (questions for you are in the bar at the top of every page)
  const now = el("section", { class: "now" }), recent = el("section", { class: "recent" });
  function drawNow(h) {
    const busy = (h && h.busy) || [], asks = new Set(((h && h.approvals) || []).map((a) => a.run_id));
    const running = new Set(busy.map((b) => b.project_id));
    const queued = projects.filter((p) => p.last_status === "queued" && !running.has(p.id));
    const card = (cls, href, dot, title, side, ...rest) => el("a", { class: "nowcard " + cls, href },
      el("span", { class: "row nowrap" }, statusDot(dot), el("b", { class: "grow cut", text: title }), el("span", { class: "dim small", text: side })), ...rest);
    const cards = [
      ...busy.map((b) => {
        const p = projects.find((x) => x.id === b.project_id);
        return card("", `#/p/${b.project_id}/r/${b.run_id}`, asks.has(b.run_id) ? "approval" : "running", b.project || `run ${b.run_id}`,
          b.started ? dur(Math.max(0, Date.now() / 1000 - b.started)) : "",
          p && p.last_run_id === b.run_id && el("p", { class: "clamp", text: p.last_prompt }),
          el("p", { class: "dim small cut", text: asks.has(b.run_id) ? "Waiting for your OK" : capital(b.phase || "working") + (b.phase === "running tool" && b.detail ? ": " + b.detail.split(" ")[0] : "") }));
      }),
      ...queued.map((p) => card("", `#/p/${p.id}`, "queued", p.name, "Waiting its turn"))];
    now.classList.toggle("idle", !cards.length);
    const used = h && h.mem_total ? 1 - h.mem_available / h.mem_total : null;
    now.replaceChildren(el("h2", { text: "Right now" }),
      ...(cards.length ? cards : [el("p", { class: "dim", text: "Nothing is running." })]),
      used == null ? "" : el("div", { class: "mem" },
        el("div", { class: "ctxbar" + (used > .9 ? " hot" : "") }, el("div", { style: `width:${Math.round(used * 100)}%` })),
        el("span", { class: "dim small", text: `Server memory: ${gb(h.mem_available)} of ${gb(h.mem_total)} free` })));
  }
  function drawRecent() {
    recent.hidden = !found.length;
    recent.replaceChildren(el("h2", { text: "Latest findings" }), ...found.map((f) =>
      el("a", { class: "foundrow", href: `#/p/${f.project_id}/findings`, onclick: () => { jumpToFinding = f.id; } },
        el("span", { class: "clamp", text: f.title }),
        el("span", { class: "dim small cut", text: `${f.project} · ${ago(f.created)}` }))));
  }

  const list = projectList(projects.filter((p) => p.kind !== "app"), (host && host.busy) || []);
  let key = null, alive = true;
  const keyOf = (h) => JSON.stringify([(h.busy || []).map((b) => b.run_id), (h.approvals || []).map((a) => a.id)]);
  if (host) key = keyOf(host);
  onHost = async (h) => {
    drawNow(h);
    const k = keyOf(h);
    if (k === key) return;
    key = k;   // something started or finished: fetch the new questions, answers and findings
    try {
      const [np, nf] = await Promise.all([api("GET", "/api/projects"), api("GET", "/api/findings/recent")]);
      if (!alive) return;
      projects = np; found = nf;
      list.update(np.filter((p) => p.kind !== "app"), h.busy || []); drawNow(h); drawRecent();
    } catch { key = null; }
  };
  cleanup.push(() => { alive = false; onHost = null; });

  drawNow(host); drawRecent();
  view.replaceChildren(el("h1", { class: "hello", text: "What are we taking apart?" }), box,
    el("p", { class: "dim small starthint" }, "Building an app instead? Use ", el("a", { href: "#/creator", text: "Creator" }), "."),
    el("div", { class: "homecols" }, list.card, el("aside", { class: "homeside" }, now, recent)));
  draw();
  if (matchMedia("(pointer: fine)").matches) q.focus({ preventScroll: true });
}

const isBench = (p) => p.name.startsWith("bench ");
const lastAt = (p) => p.last_at || p.created;
const SORTS = {
  new: ["Latest first", (a, b) => lastAt(b) - lastAt(a)],
  old: ["Oldest first", (a, b) => a.id - b.id],
  name: ["Name", (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" })],
};
// What each list was last showing, kept while the browser tab is open.
function listState(key) {
  try { return { show: "mine", sort: "new", find: "", ...JSON.parse(sessionStorage.getItem(key) || "{}") }; }
  catch { return { show: "mine", sort: "new", find: "" }; }
}

function projectList(projects, busy, apps = false) {
  const card = el("section", { class: "projects" });
  const picked = new Set();
  let active = new Set(busy.map((b) => b.project_id)), picking = false;
  const bar = el("div", { class: "row plistbar" });
  const msg = el("div", { class: "small" });
  const list = el("div", { class: "plist" });
  const key = apps ? "list-apps" : "list-projects";
  const st = listState(key);
  if (!SORTS[st.sort]) st.sort = "new";

  // the search also looks in the last question and answer
  const matches = (p) => [p.name, p.last_prompt, p.last_answer].some((t) => (t || "").toLowerCase().includes(st.find.trim().toLowerCase()));
  const inFilter = (p, show) => show === "all" || isBench(p) === (show === "bench");
  const shown = () => projects.filter((p) => inFilter(p, st.show) && matches(p)).sort(SORTS[st.sort][1]);

  // never keep something selected that is no longer on screen: Delete acts on what you can see
  function prune() {
    const ids = new Set(shown().filter((p) => !active.has(p.id)).map((p) => p.id));
    [...picked].forEach((id) => ids.has(id) || picked.delete(id));
  }
  function changed() {
    try { sessionStorage.setItem(key, JSON.stringify(st)); } catch {}
    prune(); draw();
  }

  const find = el("input", { type: "search", placeholder: apps ? "Search apps" : "Search projects", class: "grow",
    value: st.find, "aria-label": "Search", oninput: () => { st.find = find.value; changed(); } });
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
    if (!picked.size) picking = false;
    draw();
    msg.textContent = `Deleted ${gone.size}.` + (failed.length ? ` Not deleted: ${failed.join("; ")}` : "");
  }

  // the last question and the start of its answer say more than file counts
  function about(p) {
    if (!p.last_prompt) return [el("p", { class: "dim", text: p.n_files ? `${p.n_files} file${p.n_files > 1 ? "s" : ""} added, nothing asked yet` : "Empty: nothing added or asked yet" })];
    const out = active.has(p.id) ? "Working on it…" : p.last_status === "queued" ? "Waiting its turn" : p.last_status === "cancelled" ? "Cancelled"
      : p.last_status === "failed" ? "Failed: " + (p.last_error || "no reason given") : gist(p.last_answer);
    return [el("p", { class: "dim cut", text: p.last_prompt }),
      out && el("p", { class: "clamp" + (p.last_status === "failed" ? " err" : ""), text: out })];
  }
  function facts(p) {
    const n = (c, w) => c ? `${c} ${w}${c > 1 ? "s" : ""}` : null;
    return (apps ? [PLATFORM_NAMES[p.platform] || p.platform, p.n_versions ? "v" + p.n_versions : "not built yet"]
      : [n(p.n_findings, "finding"), n(p.n_files, "file")]).concat(p.last_prompt ? shortModel(p.model) : null).filter(Boolean).join(" · ");
  }

  function draw() {
    const rows = shown();
    const free = rows.filter((p) => !active.has(p.id));
    bar.replaceChildren(
      el("h2", { class: "grow", text: apps ? "Apps" : "Projects" }),
      picking
        ? el("span", { class: "row" },
            picked.size ? el("button", { class: "danger", text: `Delete ${picked.size}`, onclick: () => remove([...picked]) })
              : el("span", { class: "small dim", text: "Tick what to delete" }),
            picked.size < free.length && el("button", { class: "ghost", text: "All",
              onclick: () => { free.forEach((p) => picked.add(p.id)); draw(); } }),
            el("button", { class: "ghost", text: "Cancel", onclick: () => { picked.clear(); picking = false; draw(); } }))
        : free.length ? el("button", { class: "ghost", text: "Select", onclick: () => { picking = true; msg.textContent = ""; draw(); } }) : "");
    filters.replaceChildren(...[["mine", "Mine"], ["bench", "Benchmarks"], ["all", "All"]].map(([k, label]) =>
      el("button", { class: st.show === k ? "on" : "", "aria-pressed": String(st.show === k),
        text: `${label} ${projects.filter((p) => inFilter(p, k)).length}`,
        onclick: () => { st.show = k; changed(); } })));
    list.replaceChildren(...(rows.length ? rows.map((p) => {
      const busyNow = active.has(p.id);
      const cb = picking && el("input", { type: "checkbox", checked: picked.has(p.id), disabled: busyNow,
        "aria-label": `Select ${p.name}`, onchange: () => {
          if (cb.checked) picked.add(p.id); else picked.delete(p.id); draw(); } });
      return el("div", { class: "prow" + (picked.has(p.id) ? " picked" : "") },
        cb && el("label", { class: "pick", title: busyNow ? "running now" : "select" }, cb),
        el("a", { class: "grow", href: `#/p/${p.id}` }, el("span", { class: "tile" }, icon(iconFor(p))),
          el("div", { class: "grow about" },
            el("div", { class: "row nowrap" }, el("strong", { class: "cut", text: p.name }), statusDot(busyNow ? "running" : p.last_status),
              el("span", { class: "dim small when", text: ago(lastAt(p)) })),
            ...about(p), el("div", { class: "dim small facts", text: facts(p) }))),
        !picking && el("button", { class: "icon", title: busyNow ? "running now: cancel the run first" : "Delete this project",
          "aria-label": `Delete ${p.name}`, disabled: busyNow, text: "🗑", onclick: () => remove([p.id]) }));
    }) : [el("p", { class: "dim", text: st.find.trim() ? "Nothing matches that search."
      : st.show === "bench" ? "No benchmark runs." : apps ? "No apps yet." : "No projects yet. Drop a file above to start." })]));
  }
  card.append(bar, el("div", { class: "row plisttools" }, filters, find, sort), msg, list);
  draw();
  return { card, update(np, nb) { projects = np; active = new Set(nb.map((b) => b.project_id)); prune(); draw(); } };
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

  const name = el("input", { type: "text", placeholder: "App name (blank: it names itself)", class: "grow" });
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
      const p = await api("POST", "/api/projects", { name: name.value.trim() || nameFromText(desc.value) || "untitled app", kind: "app",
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
    projectList(projects.filter((p) => p.kind === "app"), busy, true).card);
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
    pick: (id) => pick(id, true),
    show: (id) => { const t = by.get(id); if (t) t.btn.hidden = false; } };
}

// ------------------------------------------------------------------ names and icons
// A project left unnamed takes its name from its first file, or else from the first question.
const unnamed = (name) => /^untitled( app)?$/i.test(name.trim());
const capital = (t) => t.charAt(0).toUpperCase() + t.slice(1);
function nameFromFile(file) {
  return capital(file.replace(/(\.[a-z0-9]{1,5}){1,2}$/i, "").replace(/[_\-.]+/g, " ").trim()).slice(0, 60);
}
function nameFromText(text) {
  const line = (text.split("\n").find((l) => l.trim()) || "").trim();
  let out = "";
  for (const w of line.split(/\s+/).slice(0, 7)) {
    if (out && (out + " " + w).length > 48) break;
    out = (out + " " + w).trim().slice(0, 48);
  }
  const small = /[\s.,:;?!"'“”]+$|\s(a|an|the|its|it|and|or|of|to|in|on|for|with|is|are|this|that|my|your|if|by|from|at|as|i)$/i;
  if (out.length < line.length) while (small.test(out)) out = out.replace(small, "");   // cut short: don't end on "the"
  return capital(out.replace(/[\s.,:;?!"'“”]+$/, "").replace(/^["'“”]+/, ""));
}

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const s = document.createElementNS(ns, "svg"), u = document.createElementNS(ns, "use");
  s.setAttribute("class", "icon"); s.setAttribute("aria-hidden", "true"); u.setAttribute("href", "#i-" + name);
  s.append(u);
  return s;
}
function iconFor(p) {
  if (p.kind === "app") return p.platform === "android" ? "phone" : "term";
  if (/iphone|android|phone|\bapk\b/i.test(p.name)) return "phone";
  if (/\b(drive|disk|usb|ssd|sd card)\b/i.test(p.name)) return "disk";
  if (/uart|serial|capture|logic|pcap|wi-?fi|radio/i.test(p.name)) return "wave";
  return "chip";
}
const STATUS = { running: ["live", "Working"], queued: ["live", "Waiting its turn"], approval: ["warn", "Needs your OK"],
  done: ["ok", "Done"], failed: ["bad", "Failed"], cancelled: ["", "Cancelled"] };
const statusDot = (st) => el("span", { class: "sdot " + (STATUS[st] || [""])[0], title: (STATUS[st] || ["", "Nothing run yet"])[1] });

// ------------------------------------------------------------------ jump to a project (Ctrl+K)
async function openJump() {
  const dlg = $("#jump");
  if (dlg.open) return;
  const find = el("input", { type: "search", placeholder: "Jump to a project", "aria-label": "Jump to a project" });
  const list = el("div", { class: "jumplist" });
  let all = [], sel = 0;
  function hits() {
    const t = find.value.trim().toLowerCase();
    return all.filter((p) => p.name.toLowerCase().includes(t)).sort((a, b) => isBench(a) - isBench(b) || b.id - a.id).slice(0, 40);
  }
  function draw() {
    const h = hits();
    sel = Math.max(0, Math.min(sel, h.length - 1));
    list.replaceChildren(...(h.length ? h.map((p, i) => el("a", { class: "it" + (i === sel ? " on" : ""), href: `#/p/${p.id}`,
      onclick: () => dlg.close() }, icon(iconFor(p)), el("span", { class: "grow cut", text: p.name }), statusDot(p.last_status)))
      : [el("p", { class: "dim", text: all.length ? "No match." : "Loading…" })]));
    const on = list.querySelector(".on"); if (on) on.scrollIntoView({ block: "nearest" });
  }
  find.addEventListener("input", () => { sel = 0; draw(); });
  find.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); sel += e.key === "ArrowDown" ? 1 : -1; draw(); }
    if (e.key === "Enter") { const on = list.querySelector(".on"); if (on) on.click(); }
  });
  dlg.replaceChildren(find, list);
  draw(); dlg.showModal(); find.focus();
  try { all = await api("GET", "/api/projects"); draw(); }
  catch (e) { list.replaceChildren(el("p", { class: "err", text: e.message })); }
}
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") { e.preventDefault(); openJump(); }
});
$("#jump").addEventListener("click", (e) => { if (e.target === $("#jump")) $("#jump").close(); });
$("#jumpbtn").addEventListener("click", openJump);

function projectTitle(p, onRename) {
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
      try { p.name = (await api("PATCH", `/api/projects/${p.id}`, { name })).name; show(); onRename(); }
      catch (e) { msg.textContent = e.message; }
    };
    const suggest = () => {
      const oldest = p.runs[p.runs.length - 1];
      const name = p.files.length ? nameFromFile(p.files[0].name) : oldest ? nameFromText(oldest.prompt) : "";
      if (name) { inp.value = name; msg.textContent = ""; inp.focus(); } else msg.textContent = "Add a file or ask something first.";
    };
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); if (e.key === "Escape") show(); });
    box.replaceChildren(inp, el("button", { text: "Save", onclick: save }),
      el("button", { class: "ghost", text: "Name it for me", onclick: suggest,
        title: "Suggests a name from the first file or question" }),
      el("button", { class: "ghost", text: "Cancel", onclick: show }), msg);
    inp.focus(); inp.select();
  }
  show();
  return { box, show };
}

// The project list beside an open project (wide screens only; elsewhere: Ctrl+K or the search button).
function projectRail(pid) {
  const box = el("aside", { class: "rail", "aria-label": "Projects" });
  const list = el("div");
  const find = el("input", { type: "search", placeholder: "Filter projects", "aria-label": "Filter projects", oninput: draw });
  let all = [], busy = new Set(), waiting = new Set(), key = null;
  function draw() {
    const t = find.value.trim().toLowerCase();
    list.replaceChildren(...all.filter((p) => (p.id === pid || !isBench(p)) && p.name.toLowerCase().includes(t)).map((p) =>
      el("a", { class: "it" + (p.id === pid ? " on" : ""), href: `#/p/${p.id}`, title: p.name }, icon(iconFor(p)),
        el("span", { class: "grow cut", text: p.name }),
        statusDot(waiting.has(p.id) ? "approval" : busy.has(p.id) ? "running" : p.last_status))));
  }
  async function load() { try { all = await api("GET", "/api/projects"); draw(); } catch {} }
  onHost = (h) => {
    busy = new Set((h.busy || []).map((b) => b.project_id));
    waiting = new Set((h.approvals || []).map((a) => a.project_id));
    const k = [...busy].join() + "|" + [...waiting].join();
    if (k !== key) { key = k; load(); }
  };
  cleanup.push(() => { onHost = null; });
  box.append(el("a", { class: "newproj", href: "#/", text: "+ New project" }), find, list);
  load();
  return { box, load };
}

const wideScreen = matchMedia("(min-width: 821px)");

/* The MCP servers this project may use, in the project's settings. Hidden while there are none. */
function projectMcp(pid) {
  const box = el("div", { class: "setmcp" });
  function draw(m) {
    box.replaceChildren(...(m.servers.length ? [el("div", { class: "dim small", text: "MCP servers this project may use (what the AI sends to them leaves RE Bench):" })] : []),
      ...m.servers.map((s) => {
        const cb = el("input", { type: "checkbox", checked: m.allowed.includes(s.id), onchange: async () => {
          const ids = new Set(m.allowed); if (cb.checked) ids.add(s.id); else ids.delete(s.id);
          try { draw(await api("PUT", `/api/projects/${pid}/mcp`, { servers: [...ids] })); } catch (e) { cb.checked = !cb.checked; alert(e.message); } } });
        const why = !s.enabled ? "turned off on the Tools page" : s.error ? "not working" : s.on ? `${s.on} tool${s.on === 1 ? "" : "s"}` : "no tools ticked yet (Tools page)";
        return el("label", { class: "row small" }, cb, el("span", { class: "grow" }, s.name + " ", el("span", { class: "dim", text: why })));
      }));
  }
  api("GET", `/api/projects/${pid}/mcp`).then(draw, () => {});
  return box;
}

async function renderProject(pid, runId, tab) {
  const my = routeSeq;
  view.replaceChildren(el("p", { class: "dim pad", text: "Loading…" }));
  let p, mdl;
  try { [p, mdl] = await Promise.all([api("GET", `/api/projects/${pid}`), models()]); }
  catch (e) { if (my === routeSeq) view.replaceChildren(el("p", { class: "err pad", text: e.message })); return; }
  if (my !== routeSeq) return;   // the user already went somewhere else
  let alive = true;
  cleanup.push(() => { alive = false; });
  const isApp = p.kind === "app";
  const rail = projectRail(pid);

  // --- settings
  const setLabel = el("summary", { class: "ghostbtn", text: "Settings" });
  const modelSel = el("select", { "aria-label": "Model", onchange: async () => {
    await api("PATCH", `/api/projects/${pid}`, { model: modelSel.value }); } },
    mdl.models.map((m) => el("option", { value: m.name, selected: m.name === p.model,
      text: `${m.name} (${gb(m.size)}${m.loaded ? ", loaded" : ""})` })));
  if (!p.model && mdl.models.length) modelSel.dispatchEvent(new Event("change"));
  const ctxSel = el("select", { "aria-label": "Context size", onchange: async () => {
    await api("PATCH", `/api/projects/${pid}`, { num_ctx: +ctxSel.value }); } },
    mdl.ctx_choices.map((c) => el("option", { value: c, selected: c === p.num_ctx, text: kctx(c) + " context" })));
  const lockPill = el("span", { class: "pill", hidden: !p.sandbox_locked, title: "Tools see only this project's files (Settings)" }, "Locked", el("span", { class: "pcword", text: " down" }));
  const settings = el("details", { class: "settings" }, setLabel, el("div", { class: "setpanel" },
    el("div", { class: "row" }, modelSel, ctxSel,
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
      el("span", { class: "grow", text: "Web lookup (search and read datasheets, manuals, docs; read-only)" })),
    el("label", { class: "row small", style: "margin-top:8px",
      title: "Off: the tools can read every project's files. On: they can open only this project's files, and every " +
        "tool call starts clean. Takes effect from the next tool call." },
      el("input", { type: "checkbox", checked: !!p.sandbox_locked, onchange: async (e) => {
        try { lockPill.hidden = !(await api("PUT", `/api/projects/${pid}/lockdown`, { enabled: e.target.checked })).enabled; }
        catch (err) { e.target.checked = !e.target.checked; alert(err.message); } } }),
      el("span", { class: "grow" }, "Lock down the sandbox ", el("span", { class: "dim",
        text: "(for files you don't trust: tools see only this project; some are slower)" }))), projectMcp(pid),
    el("p", { class: "dim small", text: "Context is a ceiling: it costs nothing until a run fills it. 128K is the tested default; 256K only helps very long sessions." })));
  const title = projectTitle(p, () => rail.load());
  async function autoName(name) {
    if (!name || !unnamed(p.name)) return;
    try { p.name = (await api("PATCH", `/api/projects/${pid}`, { name })).name; title.show(); rail.load(); } catch {}
  }
  const head = el("div", { class: "chead" }, el("span", { class: "tile" }, icon(iconFor(p))), title.box, lockPill,
    isApp ? el("span", { class: "pill", text: PLATFORM_NAMES[p.platform] || p.platform })
      : el("a", { class: "ghostbtn", href: `/api/projects/${pid}/report.md`, text: "Export report" }),
    settings);

  // --- files
  const fileList = el("div");
  const outCard = el("div", { class: "panel", hidden: true });
  const size = (n) => (n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB");
  async function drawFiles() {
    let t;
    try { t = await api("GET", `/api/projects/${pid}/tree`); }
    catch (e) { fileList.replaceChildren(el("p", { class: "err", text: e.message })); return; }
    const uploads = t.filter((f) => f.upload_id);
    const outs = t.filter((f) => !f.upload_id && f.path.startsWith("out/"));
    const made = t.filter((f) => !f.upload_id && !f.path.startsWith("out/"));
    tabs.count("files", isApp ? outs.length : uploads.length + outs.length);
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
      f.upload_id && el("button", { class: "danger", text: "×", title: "Remove", "aria-label": `Remove ${f.path}`, onclick: async () => {
        if (!confirm(`Remove ${f.path}?`)) return;
        await api("DELETE", `/api/projects/${pid}/files/${f.upload_id}`); refresh(); } }));
    outCard.hidden = !outs.length;
    outCard.replaceChildren(el("div", { class: "row" },
        el("h2", { class: "grow", text: `${isApp ? "App files" : "Built by the AI"} (${outs.length})` }),
        isApp && el("a", { class: "btn small", href: `/api/projects/${pid}/app.zip`, text: "Download .zip" })),
      ...outs.slice(0, 200).map(outRow));
    fileList.replaceChildren(...(uploads.length ? uploads.map(row)
        : [el("p", { class: "dim", text: isApp ? "Optional: sample inputs or a spec for the AI to use."
          : "No files yet. Add a binary, firmware image, capture or APK." })]),
      made.length ? el("details", { style: "margin-top:8px" },
        el("summary", { class: "dim small", text: `${made.length} extracted / generated file(s)` }),
        made.slice(0, 500).map(row)) : "");
  }
  const upMsg = el("div", { class: "small", role: "status" });
  async function upload(files) {
    for (const f of files) {
      upMsg.className = "small dim"; upMsg.textContent = `Uploading ${f.name}…`;
      const fd = new FormData(); fd.append("file", f);
      try { await api("POST", `/api/projects/${pid}/files`, fd, true); }
      catch (e) { upMsg.className = "small err"; upMsg.textContent = `Upload of ${f.name} failed: ${e.message}`; refresh(); return; }
      p.files.push({ name: f.name });
      await autoName(nameFromFile(f.name));
    }
    upMsg.textContent = files.length === 1 ? `Added ${files[0].name}.` : `Added ${files.length} files.`;
    refresh();
  }
  const upInput = el("input", { type: "file", multiple: true, hidden: true, onchange: async () => {
    await upload([...upInput.files]); upInput.value = ""; } });
  const addBtn = (cls, text) => el("button", { class: cls, text, onclick: () => upInput.click() });
  const filesCard = el("div", { class: "panel" }, el("h2", { text: isApp ? "Uploads" : "Files" }), fileList,
    el("div", { style: "margin-top:12px" }, addBtn("ghost", "Add files")));

  // --- findings
  const findCard = el("div", { class: "panel" });
  let findIds = new Set();
  function drawFindings(fs) {
    findIds = new Set(fs.map((f) => f.id));
    tabs.count("findings", fs.length);
    findCard.replaceChildren(...(fs.length ? fs.map((f) => el("div", { class: "finding", id: "finding-" + f.id },
        el("strong", { text: `#${f.id} ${f.title}` }),
        el("div", { class: "detail" }, md(f.detail)),
        el("div", { class: "evid" }, el("span", { class: "dim small", text: "evidence: " }),
          f.evidence.map((sid) => el("a", { href: "javascript:void 0", text: `step ${sid}`,
            onclick: () => showStep(sid) }))),
        el("div", { class: "row small" },
          el("span", { class: "sdot " + ({ high: "ok", medium: "warn" }[f.confidence] || "") }),
          el("span", { class: "grow dim", text: f.confidence + " confidence" }),
          blocks.has(f.run_id) && el("button", { class: "link", text: "Show the answer", onclick: () => {
            if (!wideScreen.matches) tabs.pick("chat"); goTo(f.run_id); } }),
          el("button", { class: "danger", text: "×", title: "Delete finding", "aria-label": `Delete finding ${f.id}`, onclick: async () => {
            if (!confirm("Delete this finding?")) return;
            await api("DELETE", `/api/findings/${f.id}`); refresh(); } }))))
      : [el("p", { class: "dim", text: "No findings yet. They show up here as the AI records them, always with tool evidence." })]));
  }
  // "#112" in an answer becomes a link to that finding
  function linkFindings(node) {
    const walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    const texts = [];
    while (walk.nextNode()) if (/#\d+/.test(walk.currentNode.data) && !walk.currentNode.parentElement.closest("pre, code, a")) texts.push(walk.currentNode);
    for (const t of texts) {
      const parts = t.data.split(/(#\d+)/).map((x) => {
        const id = /^#\d+$/.test(x) ? +x.slice(1) : 0;
        return findIds.has(id) ? el("button", { class: "link", text: x, title: "Show this finding", onclick: () => showFinding(id) }) : x;
      });
      if (parts.some((x) => x instanceof Node)) t.replaceWith(...parts);
    }
    return node;
  }
  function showFinding(id) {
    tabs.pick("findings");
    const f = document.getElementById("finding-" + id);
    if (!f) return;
    f.scrollIntoView({ block: "nearest" });
    f.classList.remove("hit"); void f.offsetWidth; f.classList.add("hit");
  }

  // --- app versions + preview
  const verCard = el("div", { class: "panel" });
  const prevCard = el("div", { class: "panel" });
  let shownVersion = null;
  function drawVersions(vs) {
    tabs.count("versions", vs.length);
    verCard.replaceChildren(...(vs.length ? vs.map((v, i) => el("div", { class: "file" },
        el("strong", { text: `v${v.n}` }),
        el("span", { class: "grow small" }, v.summary, el("br"),
          el("span", { class: "dim", text: `${v.files} files · ${ago(v.created)}` })),
        i === 0 ? el("span", { class: "pill done", text: "current" })
          : el("button", { class: "ghost", text: "Restore", title: "Make this version the current one (the current state is saved first)",
            onclick: async () => {
              if (!confirm(`Restore v${v.n}? The current files are saved as a version first, so nothing is lost.`)) return;
              try { await api("POST", `/api/projects/${pid}/versions/${v.n}/restore`); refresh(); }
              catch (e) { alert(e.message); } } })))
      : [el("p", { class: "dim", text: "Nothing built yet. Each finished request saves the app as a version." })]));
  }
  function drawPreview(vs) {
    const now = vs.length ? vs[0].n : 0;
    if (now === shownVersion) return;   // keep a preview the user is using
    shownVersion = now;
    if (p.platform !== "web") {
      prevCard.replaceChildren(el("h2", { text: "Use it" }),
        el("p", { class: "dim small", text: vs.length
          ? "Download the .zip and see its README.md for how to run it."
          : "After the first build you can download the app here. Its files are under Files." }),
        vs.length ? el("a", { class: "btn", href: `/api/projects/${pid}/app.zip`, text: "Download .zip" }) : "");
      return;
    }
    const src = `/api/projects/${pid}/app/index.html?v=${now}`;
    prevCard.replaceChildren(
      el("div", { class: "row" }, el("h2", { class: "grow", text: "Preview" }),
        vs.length ? el("a", { class: "btn small", href: src, target: "_blank", rel: "noopener noreferrer", text: "Open in new tab" }) : ""),
      vs.length ? el("iframe", { class: "apppreview", src, sandbox: "allow-scripts allow-modals allow-downloads allow-forms",
          referrerpolicy: "no-referrer", title: "App preview (sandboxed, offline)" })
        : el("p", { class: "dim small", text: "The preview appears after the first build." }));
  }

  // --- the conversation: every run in order, the newest at the bottom
  const blocks = new Map();
  const turns = el("div", { class: "inner" });
  const empty = el("div", { class: "inner emptychat" },
    el("h2", { text: isApp ? "Describe the app to start" : "Add a file, then ask about it" }),
    el("p", { class: "dim", text: isApp ? "Say what it should do in the box below. You can add sample files too."
      : "Drop a firmware image, binary, capture or APK anywhere on this page, or just ask a question below." }),
    addBtn("", "Add files"));
  const log = el("div", { class: "log" }, empty, turns);
  let follow = false;   // keep the newest step in view while a run works, until the user scrolls up
  log.addEventListener("scroll", () => { follow = log.scrollHeight - log.scrollTop - log.clientHeight < 60; });
  log.addEventListener("click", (e) => { if (e.target.closest("summary")) follow = false; });
  const grow = new ResizeObserver(() => {
    if (follow && [...blocks.values()].some((b) => b.active())) log.scrollTop = log.scrollHeight; });
  grow.observe(turns);
  cleanup.push(() => grow.disconnect());
  const toEnd = () => { log.scrollTop = log.scrollHeight; follow = true; };
  function goTo(rid) { const b = blocks.get(rid); if (b) { follow = false; b.box.scrollIntoView({ block: "start" }); } }

  function sync(runs) {
    for (const r of [...runs].reverse()) {
      if (blocks.has(r.id)) { blocks.get(r.id).update(r); continue; }
      const b = runBlock(r, { link: linkFindings, onFinding: () => { if (alive) refresh(); }, onEnd: () => {
        if (!alive) return;
        if (follow) { follow = false; b.box.scrollIntoView({ block: "start" }); }
        refresh();
        setTimeout(() => { if (alive) refresh(); }, 5000);   // a clean-room rebuild queues its second run just after
      } });
      blocks.set(r.id, b); turns.append(b.box);
    }
    empty.hidden = blocks.size > 0;
    // one live connection at a time: browsers allow only a few per site
    const open = [...blocks.values()].filter((b) => b.active());
    if (open.length && !open.some((b) => b.streaming())) (open.find((b) => b.running()) || open[0]).start();
  }

  // --- ask
  const q = el("textarea", { rows: 1, "aria-label": isApp ? "Describe a change" : "Ask", placeholder: isApp
    ? (p.runs.length ? "Describe a change, e.g. “Add a --json option”" : "Describe what the app should do")
    : (p.runs.length ? "Ask a follow-up" : "Ask, e.g. “What does this do, and how does it check the password?”") });
  const fit = () => { q.style.height = "auto"; q.style.height = Math.min(q.scrollHeight, 220) + "px"; };
  const askMsg = el("div", { class: "err small" });
  const askBtn = el("button", { text: isApp ? "Build it" : "Ask", onclick: async () => {
    const text = q.value.trim();
    if (!text || askBtn.disabled) return;
    askBtn.disabled = true; askMsg.textContent = "";
    try {
      const r = await api("POST", `/api/projects/${pid}/runs`, { prompt: text });
      q.value = ""; fit(); runId = r.id;
      await autoName(nameFromText(text));
      setHash();
      await refresh();
      toEnd();
    } catch (e) { askMsg.textContent = e.message; }
    askBtn.disabled = false;
  } });
  q.addEventListener("input", fit);
  q.addEventListener("keydown", (e) => {   // Enter sends on a computer; on a phone it makes a new line
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && (e.ctrlKey || e.metaKey || matchMedia("(pointer: fine)").matches)) {
      e.preventDefault(); askBtn.click(); } });
  const compose = el("div", { class: "compose" }, el("div", { class: "inner" }, upMsg, askMsg,
    el("div", { class: "askbox" }, el("button", { class: "ghost addfile", text: "+", title: "Add files", "aria-label": "Add files",
      onclick: () => upInput.click() }), q, askBtn), upInput));

  async function refresh() {
    const np = await api("GET", `/api/projects/${pid}`);
    if (!alive) return;
    p.runs = np.runs; p.files = np.files;
    if (!isApp) findIds = new Set(np.findings.map((f) => f.id));
    drawFiles(); sync(np.runs);
    if (isApp) { drawVersions(np.versions || []); drawPreview(np.versions || []); }
    else drawFindings(np.findings);
  }

  // --- side panel. On phones the conversation is the first tab.
  const hwCard = el("div", { class: "panel", hidden: true });
  // The Hardware tab appears once a bridge is set up (Android apps only: a phone to install the APK on).
  const hwTab = { id: "hardware", label: "Hardware", nodes: [hwCard], hidden: true };
  const chatTab = { id: "chat", label: "Chat", nodes: [] };
  const defs = isApp
    ? [chatTab, { id: "app", label: "App", nodes: [prevCard] },
       { id: "files", label: "Files", nodes: [outCard, filesCard] },
       { id: "versions", label: "Versions", nodes: [verCard] },
       ...(p.platform === "android" ? [hwTab] : [])]
    : [chatTab, { id: "findings", label: "Findings", nodes: [findCard] },
       { id: "files", label: "Files", nodes: [outCard, filesCard] },
       hwTab];
  const sideFirst = !isApp && !p.runs.length ? "files" : defs[1].id;
  const known = defs.some((d) => d.id === tab) && !(tab === "chat" && wideScreen.matches);
  const work = el("div", { class: "work" + (isApp && p.platform === "web" ? " webapp" : "") });
  let curTab = null;
  const setHash = () => history.replaceState(null, "", `#/p/${pid}${runId ? "/r/" + runId : ""}${curTab ? "/" + curTab : ""}`);
  const start = known ? tab : wideScreen.matches ? sideFirst : "chat";
  const tabs = tabStrip(defs, start, (id) => { work.dataset.tab = curTab = id; setHash(); fold(false); });
  work.dataset.tab = start;
  // On a computer the side panel folds into a slim strip of its tabs; picking a tab (or a finding link) opens it.
  const folded = () => { try { return localStorage.getItem("side-folded") === "1"; } catch { return false; } };
  const foldBtn = el("button", { class: "foldbtn", onclick: () => fold(!work.classList.contains("folded")) });
  function fold(on, save = true) {
    work.classList.toggle("folded", on);
    foldBtn.textContent = on ? "«" : "»";
    foldBtn.title = on ? "Open the side panel" : "Hide the side panel";
    foldBtn.setAttribute("aria-label", foldBtn.title); foldBtn.setAttribute("aria-expanded", String(!on));
    if (save && wideScreen.matches) { try { localStorage.setItem("side-folded", on ? "1" : "0"); } catch {} }
  }
  fold(folded(), false);
  const onWidth = () => {
    if (wideScreen.matches && work.dataset.tab === "chat") { const f = folded(); tabs.pick(sideFirst); fold(f); }
  };
  wideScreen.addEventListener("change", onWidth);
  cleanup.push(() => wideScreen.removeEventListener("change", onWidth));

  work.append(rail.box, el("section", { class: "chat" }, head, log, compose),
    el("aside", { class: "side" }, el("div", { class: "sidehead" }, tabs.strip, foldBtn), el("div", { class: "panels" }, tabs.panels)));
  for (const t of ["dragover", "dragleave", "drop"]) work.addEventListener(t, (e) => {
    if (!e.dataTransfer || ![...e.dataTransfer.types].includes("Files")) return;
    e.preventDefault(); work.classList.toggle("over", t === "dragover");
    if (t === "drop" && e.dataTransfer.files.length) upload([...e.dataTransfer.files]);
  });
  view.replaceChildren(work);
  if (!isApp) findIds = new Set(p.findings.map((f) => f.id));
  drawFiles(); sync(p.runs);
  if (isApp) { drawVersions(p.versions || []); drawPreview(p.versions || []); }
  else drawFindings(p.findings);
  if (!isApp || p.platform === "android") drawHardwareCard(hwCard, pid, (n) => { tabs.show("hardware"); tabs.count("hardware", n); });

  const target = blocks.get(runId) || [...blocks.values()].pop();
  if (target) { if (target.active()) toEnd(); else goTo(target.id); }
  if (jumpToFinding && findIds.has(jumpToFinding)) showFinding(jumpToFinding);
  jumpToFinding = 0;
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

// One question and its answer. The steps load when opened (or right away while the run works).
// r: a run as listed by the project (with answer and n_steps). hooks: link(node), onFinding(), onEnd()
function runBlock(r, hooks) {
  const isActive = () => r.status === "queued" || r.status === "running";
  const box = el("section", { class: "turn", id: "run-" + r.id });

  // --- steps
  const summary = el("summary");
  const usage = el("div", { class: "usage grow" });
  const timeline = el("div", { class: "timeline nothink" });
  const thinkToggle = el("label", { class: "dim small toggle" },
    el("input", { type: "checkbox", onchange: (e) => timeline.classList.toggle("nothink", !e.target.checked) }), " show thinking");
  const steps = el("details", { class: "steps", ontoggle: () => { if (steps.open) load().catch(() => {}); } }, summary,
    el("div", { class: "row" }, usage, thinkToggle), timeline);
  const used = new Map();
  let nSteps = 0, lastId = 0, pending = null, loading = null;

  function drawUsage() {
    usage.replaceChildren(...[...used.entries()].sort((a, b) => b[1].n - a[1].n).map(([t, u]) =>
      el("span", { class: "chip" + (u.err ? " haserr" : ""), title: u.err ? u.err + " error(s)" : "",
        text: `${t} ×${u.n}${u.err ? " (" + u.err + " ✖)" : ""}` })));
  }
  function add(s) {
    if (s.id <= lastId) return; // EventSource reconnects can resend steps
    lastId = s.id;
    if (s.kind === "tool_call" || s.kind === "tool_error") {
      const u = used.get(s.tool) || { n: 0, err: 0 };
      if (s.kind === "tool_call") u.n++; else u.err++;
      used.set(s.tool, u); drawUsage();
    }
    if (s.kind === "answer") return;   // shown below the steps
    if (s.kind === "tool_call") { pending = stepEl(s); timeline.append(pending); return; }
    if (s.kind === "tool_result" || s.kind === "tool_error") {
      nSteps++; drawSummary();
      if (pending) { pending.remove(); pending = null; }
    }
    timeline.append(stepEl(s));
  }
  function load() {
    if (!loading) {
      timeline.replaceChildren(el("p", { class: "dim small", text: "Loading…" }));
      loading = api("GET", `/api/runs/${r.id}`).then((run) => { timeline.replaceChildren(); run.steps.forEach(add); },
        (e) => { loading = null; timeline.replaceChildren(el("p", { class: "err small", text: e.message })); throw e; });
    }
    return loading;
  }
  function drawSummary() {
    const n = Math.max(nSteps, r.n_steps || 0);
    summary.textContent = [`${n} step${n === 1 ? "" : "s"}`,
      r.started && r.finished ? dur(r.finished - r.started) : "", shortModel(r.model),
      r.ctx_used ? `used ${kctx(r.ctx_used)} of ${kctx(r.num_ctx)}` : ""].filter(Boolean).join(" · ");
    summary.title = `Run ${r.id}, ${r.model}`;
  }

  // --- what it is doing right now (built once, then only its texts change, so Cancel stays clickable)
  const ui = { phase: el("b", { class: "grow" }), time: el("span", { class: "dim small" }), detail: el("div", { class: "dim small mono" }),
    bar: el("div"), ctx: el("div", { class: "dim small" }), stream: el("div", { class: "stream" }), msg: el("div", { class: "err small" }) };
  const barBox = el("div", { class: "ctxbar" }, ui.bar);
  const cancel = el("button", { class: "ghost", text: "Cancel", onclick: async () => {
    cancel.disabled = true; ui.msg.textContent = "";
    try {
      await api("POST", `/api/runs/${r.id}/cancel`);
      cancel.textContent = "Stopping…";
      if (!streaming) update(await api("GET", `/api/runs/${r.id}`));   // it was still waiting its turn
    } catch (e) { cancel.disabled = false; ui.msg.textContent = e.message; } } });
  const live = el("div", { class: "live", hidden: true },
    el("div", { class: "row" }, el("span", { class: "sdot live" }), ui.phase, ui.time, cancel),
    ui.detail, barBox, ui.ctx, ui.stream, ui.msg);
  let state = null;
  function drawLive() {
    live.hidden = !isActive();
    if (live.hidden) return;
    const lv = state || {}, usedCtx = lv.ctx_used || r.ctx_used || 0, total = lv.num_ctx || r.num_ctx;
    const pct = total ? Math.min(100, (100 * usedCtx) / total) : 0;
    ui.phase.textContent = capital(lv.phase || (r.status === "queued" ? "waiting its turn" : "working"));
    ui.time.textContent = [r.started ? dur(Date.now() / 1000 - r.started) : "", lv.tps ? lv.tps + " tok/s" : ""].filter(Boolean).join(" · ");
    const since = lv.updated ? Math.round(Date.now() / 1000 - lv.updated) : 0;
    ui.detail.textContent = lv.phase === "reading context"
      ? `reading ${kctx(usedCtx)}+ of context before replying${since > 5 ? ` (${since}s)` : ""}…` : lv.detail || "";
    ui.bar.style.width = pct + "%"; barBox.classList.toggle("hot", pct > 80);
    ui.ctx.textContent = `context ${kctx(usedCtx)} / ${kctx(total)}`;
    const text = lv.phase === "thinking" ? lv.thinking : lv.phase === "writing" ? lv.text : "";
    ui.stream.hidden = !text; ui.stream.textContent = (text || "").slice(-1500);
    ui.stream.scrollTop = ui.stream.scrollHeight;
  }

  // --- answer
  const answer = el("div", { class: "answer" });
  let shown = null;
  function draw() {
    drawSummary(); drawLive();
    const key = isActive() ? "" : r.status + "|" + (r.answer || "") + "|" + (r.error || "");
    if (key === shown) return;
    shown = key;
    answer.replaceChildren(...(isActive() ? [] : [
      r.answer ? hooks.link(md(r.answer)) : null,
      r.status === "failed" ? el("p", { class: "err", text: "✖ This run failed" + (r.error ? ": " + r.error : ".") }) : null,
      r.status === "cancelled" ? el("p", { class: "dim", text: "Cancelled." }) : null].filter(Boolean)));
  }
  function update(nr) { Object.assign(r, nr); delete r.steps; draw(); }

  // --- live updates
  let streaming = false;
  async function start() {
    if (streaming) return;
    streaming = true; steps.open = true;
    let es = null, stopped = false;
    const tick = setInterval(drawLive, 1000);
    cleanup.push(() => { stopped = true; clearInterval(tick); if (es) es.close(); });
    try { await load(); } catch {}
    if (stopped) return;
    if (jumpToApproval) showApproval();
    es = new EventSource(`/api/runs/${r.id}/events?after=${lastId}`);
    es.addEventListener("step", (e) => { 
      const s = JSON.parse(e.data);
      add(s);
      if (s.kind === "tool_result" && s.tool === "record_finding") hooks.onFinding();
      if (jumpToApproval) showApproval();
    });
    es.addEventListener("state", (e) => {
      const d = JSON.parse(e.data);
      state = d.live;
      if (d.run.status === "queued" || d.run.status === "running") { Object.assign(r, d.run); draw(); }
    });
    es.addEventListener("end", async () => {
      es.close(); clearInterval(tick);
      try { Object.assign(r, await api("GET", `/api/runs/${r.id}`)); delete r.steps; } catch {}
      streaming = false;
      if (r.answer) steps.open = false;
      draw(); hooks.onEnd();
    });
  }

  box.append(el("div", { class: "question", text: r.prompt }), steps, live, answer);
  draw();
  return { id: r.id, box, update, start, active: isActive, running: () => r.status === "running", streaming: () => streaming };
}

// ------------------------------------------------------------------ hardware
function approvalEl(s) {
  const m = s.meta || {};
  const box = el("div", { class: "approval" + (m.risk === "write" ? " write" : "") });
  const mcp = m.risk === "mcp";
  const head = m.auto
    ? el("div", {}, "⚡ ", el("b", { text: "Hardware change made without asking" }))
    : el("div", {}, "✋ ", el("b", { text: mcp ? "The AI asks to use an MCP tool" : "The model asks to use hardware" }),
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
          title: mcp ? "Also allow further calls of this tool during this run, whatever it sends" : "Also allow further text sent to this serial port during this run",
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

// Devices to tick, grouped by computer. "allowed" (id -> device) is changed in place.
function deviceGroups(hw, allowed, onChange) {
  const devs = new Map((hw.devices || []).map((d) => [d.id, d]));
  for (const [id, d] of allowed) if (!devs.has(id)) devs.set(id, { ...d, missing: true });
  const row = (d) => {
    const cb = el("input", { type: "checkbox", checked: allowed.has(d.id), onchange: () => {
      if (cb.checked) allowed.set(d.id, { id: d.id, label: d.label, kind: d.kind }); else allowed.delete(d.id);
      onChange(); } });
    const path = d.id.slice(d.id.indexOf("/") + 1);
    const state = [d.missing && "not connected", d.protected && (d.kind === "block" ? "in use: health only" : "protected")].filter(Boolean).join(", ");
    return el("label", { class: "hwdev" }, cb, el("span", { class: "grow" }, d.label || path,
      d.label && el("span", { class: "mono dim", text: path.endsWith(d.label) ? path.split(":")[0] : path }),
      state && el("span", { class: "small " + (d.missing ? "err" : "dim"), title: d.why_protected || "", text: state })));
  };
  const machine = (d) => d.id.split("/")[0];
  const info = new Map(hw.bridges.map((b) => [b.name, b]));
  return [...new Set([...info.keys(), ...[...devs.values()].map(machine)])].map((m) => {
    const b = info.get(m), test = !!(b && b.health && b.health.test_mode);
    const mine = [...devs.values()].filter((d) => machine(d) === m);
    mine.sort((x, y) => allowed.has(y.id) - allowed.has(x.id) || !!x.protected - !!y.protected);
    const limited = (d) => d.protected && !allowed.has(d.id), own = mine.filter(limited);
    const rows = mine.length ? mine.filter((d) => !limited(d)).map(row) : [el("p", { class: "dim small", text: "No devices found." })];
    if (own.length) rows.push(el("details", {}, el("summary", { class: "dim small", text: `Built into this computer, limited use (${own.length})` }), own.map(row)));
    if (test && !mine.some((d) => allowed.has(d.id))) return { test, node: el("details", { class: "hwgroup" },
      el("summary", { class: "dim small", text: `${m}: pretend devices for testing (${mine.length})` }), rows) };
    return { test, node: el("div", { class: "hwgroup" }, el("h3", {}, el("span", { class: "sdot " + (b && !b.error ? "ok" : "bad") }),
      m + (test ? " (pretend devices for testing)" : ""), !b || b.error ? el("span", { class: "small err", text: "offline" }) : ""), rows) };
  }).sort((x, y) => x.test - y.test).map((g) => g.node);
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
  const swRow = el("label", { class: "row nowrap check", style: "margin:8px 0" }, sw, swLabel);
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
  card.replaceChildren(title,
    el("p", { class: "dim small", text: "Tick the devices this project's runs may use. Reading is automatic; " +
      "anything that changes or disturbs a device asks you first." }),
    ...deviceGroups(hw, allowed, save),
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
  const addName = el("input", { placeholder: "e.g. thinkpad" });
  const addUrl = el("input", { type: "url", placeholder: "http://100.x.y.z:8765" });
  const addTok = el("input", { type: "password", placeholder: "from the installer", autocomplete: "off" });
  const fields = (name, url, tok) => el("div", { class: "hwfields" },
    [["Name", name], ["Address", url], ["Token", tok]].map(([t, inp]) => el("label", {}, el("span", { class: "dim small", text: t }), inp)));

  function bridgeRow(b) {
    const name = el("input", { value: b.name });
    const url = el("input", { type: "url", value: b.url });
    const tok = el("input", { type: "password", placeholder: "(saved; type to replace)", autocomplete: "off" });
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
    const edit = el("div", { hidden: true, class: "hwedit" }, fields(name, url, tok),
      el("div", { class: "row" }, el("button", { text: "Save", onclick: save }), el("button", { class: "danger", text: "Remove", onclick: remove }), msg),
      b.error ? "" : el("p", { class: "dim small", text: `${h.host} · bridge ${h.version} · Tools: ` + Object.entries(h.tools)
        .map(([k, v]) => (v ? "✓ " : "✗ ") + k).join("  ") }));
    return el("div", { class: "hwbridge" },
      el("div", { class: "row nowrap" }, el("span", { class: "sdot " + (b.error ? "bad" : "ok") }),
        el("div", { class: "grow" }, el("b", { text: b.name }), h && h.test_mode ? el("span", { class: "dim", text: " (pretend devices for testing)" }) : "",
          b.error ? el("div", { class: "err small", text: b.error })
            : el("div", { class: "dim small", text: `Connected · ${b.devices.length} device${b.devices.length === 1 ? "" : "s"} · ${gb(h.free_bytes)} free for images` +
                (h.allow_writes ? "" : " · read-only") })),
        el("button", { class: "ghost small", text: "Edit", "aria-expanded": "false", onclick: (e) => {
          edit.hidden = !edit.hidden; e.target.setAttribute("aria-expanded", String(!edit.hidden)); } })), edit);
  }

  function draw() {
    const testing = (b) => !!(b.health && b.health.test_mode);
    bridgeBox.replaceChildren(...(hw.bridges.length ? [...hw.bridges].sort((a, b) => testing(a) - testing(b)).map(bridgeRow)
      : [el("p", { class: "dim", text: "No bridges yet. Add one below." })]));
    const byBridge = hw.bridges.filter((b) => !b.error).sort((a, b) => testing(a) - testing(b));
    devBox.replaceChildren(...(byBridge.length ? byBridge.flatMap((b) => [
      el("h3", { class: "small", text: `${b.name} (${b.health.host})` }),
      ...(b.devices.length ? b.devices : [{ id: "", label: "nothing plugged in", ops: [] }]).map((d) => el("div", { class: "hwdev stack" },
        el("span", { text: d.label || d.id }), d.id && el("span", { class: "mono dim", text: d.id }),
        d.ops.length ? el("span", { class: "dim small", text: "Can do: " + d.ops.join(", ") }) : "",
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
      el("details", { open: !hw.configured, style: "margin-top:12px" }, el("summary", { text: "Add a bridge" }), fields(addName, addUrl, addTok),
        el("div", { class: "row" }, el("button", { text: "Add", onclick: add }), addMsg))),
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
      el("label", { class: "row check", style: "margin:8px 0" }, onoff,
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
      toggle("approval", "The AI needs my OK to use hardware or an MCP tool (30 minutes to answer)"),
      toggle("done", "A run is done"),
      toggle("failed", "A run failed"),
      toggle("hide_names", "Hide project names (messages say \"A project\")")),
    el("div", { class: "card" }, el("h2", { text: "Address in the messages" }),
      el("p", { class: "dim small", text: "Tapping a message opens this address. Away from home it works while " +
        "Tailscale is on, because the server shares the home network." }),
      el("div", { class: "row" }, link, saveLink)));
  draw();
}

// ------------------------------------------------------------------ tools
const ADD_KINDS = {
  pip: { label: "Python package", ph: "e.g. numpy", hint: "A package from pypi.org. The AI can import it in the scripts it writes, and if it comes with its own command, that becomes a tool too." },
  apt: { label: "Linux program", ph: "e.g. ssdeep", hint: "An Ubuntu package. Its programs become a tool the AI can run." },
  file: { label: "Upload a file", ph: "", hint: "A Linux program, a script, or a .zip/.tar of one. It becomes a tool the AI can run. Only add files you trust." },
};
const ADD_WHEN = { any: "Any project", native: "Programs (native)", managed: "Apps (Android, Java, .NET, Python)", firmware: "Firmware",
  captures: "Network and signal captures", forensics: "Disks and forensics", hardware: "Connected hardware" };

/* "Added by you" on the Tools page: the form and the list. Installing goes on if you leave the page. */
function addedTools() {
  const box = el("div", { class: "addtools" }), list = el("div"), msg = el("div", { class: "small", role: "status" });
  let rows = [], kind = "pip", timer = null, checks = {};
  const pkg = el("input", { autocapitalize: "none", autocomplete: "off", spellcheck: "false" });
  const file = el("input", { type: "file" });
  const about = el("input", { maxlength: 400, placeholder: "e.g. Compares files by similarity, to spot near-copies" });
  const whenSel = (v) => { const s = el("select", {}, Object.entries(ADD_WHEN).map(([k, t]) => el("option", { value: k, text: t }))); s.value = v; return s; };
  const when = whenSel("any");
  const hint = el("p", { class: "dim small" });
  const seg = el("div", { class: "seg", role: "group", "aria-label": "Kind of tool" }, Object.entries(ADD_KINDS).map(([k, v]) =>
    el("button", { type: "button", "data-k": k, text: v.label, onclick: () => { kind = k; pick(); } })));
  const label = (t, inp) => el("label", {}, el("span", { class: "dim small", text: t }), inp);
  const pkgL = label("Name", pkg), fileL = label("File", file);
  const go = el("button", { type: "submit", text: "Add tool" });
  const form = el("form", { class: "addform", hidden: true, onsubmit: (e) => { e.preventDefault(); add(); } }, seg, hint,
    el("div", { class: "addfields" }, pkgL, fileL, label("What is it for? (tells the AI when to use it)", about), label("Offer it for", when)),
    el("div", { class: "row" }, go, el("button", { type: "button", class: "ghost", text: "Close", onclick: () => show(false) })));
  const opener = el("button", { text: "+ Add a tool", onclick: () => show(true) });
  function show(on) { form.hidden = !on; opener.hidden = on; if (on) { pick(); if (kind !== "file") pkg.focus(); } else msg.textContent = ""; }
  function pick() {
    for (const b of seg.children) { b.classList.toggle("on", b.dataset.k === kind); b.setAttribute("aria-pressed", String(b.dataset.k === kind)); }
    pkgL.hidden = kind === "file"; fileL.hidden = kind !== "file";
    pkg.placeholder = ADD_KINDS[kind].ph; hint.textContent = ADD_KINDS[kind].hint;
  }
  const fail = (e) => { msg.className = "small err"; msg.textContent = e.message; };
  async function add() {
    if (kind === "file" ? !file.files.length : !pkg.value.trim()) return fail({ message: kind === "file" ? "Choose a file first." : "Type the package's name first." });
    go.disabled = true; msg.className = "small dim"; msg.textContent = kind === "file" ? "Uploading…" : "";
    try {
      if (kind === "file") {
        const fd = new FormData(); fd.append("file", file.files[0]); fd.append("about", about.value); fd.append("when", when.value);
        rows = await api("POST", "/api/addons/file", fd, true);
      } else rows = await api("POST", "/api/addons", { kind, package: pkg.value, about: about.value, when: when.value });
      pkg.value = about.value = file.value = ""; msg.textContent = ""; draw();
    } catch (e) { fail(e); }
    go.disabled = false;
  }
  async function change(r, body) {
    try { rows = await api("PATCH", `/api/addons/${r.id}`, body); msg.textContent = ""; draw(); } catch (e) { fail(e); draw(); }
  }
  async function remove(r) {
    if (!confirm(`Remove ${r.package}? The AI can no longer use it. You can add it again later.`)) return;
    try { rows = await api("DELETE", `/api/addons/${r.id}`); msg.textContent = ""; draw(); } catch (e) { fail(e); }
  }
  function row(r) {
    const busy = r.status === "installing", bad = r.status === "failed", c = r.enabled && checks["addon-" + r.id], broken = c && !c.ok;
    const how = [r.tool && `tool: ${r.tool}`, r.modules.length && `import ${r.modules[0]}`].filter(Boolean).join(" · ");
    const state = busy ? r.detail + "…" : bad ? "Couldn't be added" : r.enabled ? how : "Off · " + how;
    const head = [el("span", { class: "sdot " + (busy ? "busy" : bad || broken ? "bad" : r.enabled ? "ok" : "") }),
      el("div", { class: "grow" }, el("b", { text: r.package }), r.version ? el("span", { class: "dim small", text: " " + r.version }) : "",
        el("div", { class: "dim small", text: state }))];
    if (busy) return el("div", { class: "addrow row nowrap" }, head);
    if (bad) return el("div", { class: "addrow" }, el("div", { class: "row nowrap" }, head,
      el("button", { class: "ghost small", text: "Dismiss", onclick: async () => { try { rows = await api("DELETE", `/api/addons/${r.id}`); draw(); } catch (e) { fail(e); } } })),
      el("div", { class: "err small", text: r.detail }));
    const ab = el("input", { value: r.about, maxlength: 400 }), wh = whenSel(r.use_when);
    const edit = el("div", { hidden: true, class: "hwedit" },
      el("div", { class: "addfields" }, label("What is it for?", ab), label("Offer it for", wh)),
      el("p", { class: "dim small", text: `Test: ${r.detail}` + (r.programs.length > 1 ? ` · programs: ${r.programs.slice(0, 12).join(", ")}${r.programs.length > 12 ? "…" : ""}` : "") + ` · ${r.size > 1e9 ? (r.size / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(r.size / 1e6)) + " MB"}` }),
      el("div", { class: "row" }, el("button", { text: "Save", onclick: () => change(r, { about: ab.value, when: wh.value }) }),
        el("button", { class: "ghost", text: r.enabled ? "Turn off" : "Turn on", onclick: () => change(r, { enabled: !r.enabled }) }),
        el("button", { class: "danger", text: "Remove", onclick: () => remove(r) })));
    return el("div", { class: "addrow" }, el("div", { class: "row nowrap" }, head,
      el("button", { class: "ghost small", text: "Edit", "aria-expanded": "false", onclick: (e) => {
        edit.hidden = !edit.hidden; e.target.setAttribute("aria-expanded", String(!edit.hidden)); } })),
      broken ? el("div", { class: "err small", text: "Not working: " + c.detail }) : "",
      el("div", { class: "dim small addabout", text: r.about }), edit);
  }
  function draw() {
    list.replaceChildren(...(rows.length ? rows.map(row) : [el("p", { class: "dim small", text: "Nothing added yet." })]));
    clearTimeout(timer);
    if (rows.some((r) => r.status === "installing")) timer = setTimeout(async () => {
      if (!box.isConnected) return;
      const editing = list.querySelector(".hwedit:not([hidden])");
      try { rows = await api("GET", "/api/addons"); } catch { /* try again below */ }
      if (editing) { timer = setTimeout(draw, 3000); return; }
      draw();
    }, 1500);
  }
  api("GET", "/api/addons").then((r) => { rows = r; draw(); }, fail);
  box.setChecks = (res) => { checks = res; if (rows.length) draw(); };
  box.append(el("div", { class: "row" }, el("h2", { class: "grow", text: "Added by you" }), opener), form, msg, list);
  return box;
}

/* "MCP servers" on the Tools page. Everything a server says about itself or its tools is untrusted text. */
function mcpServers() {
  const box = el("div", { class: "addtools" }), list = el("div"), msg = el("div", { class: "small", role: "status" });
  let rows = [], mode = "one", openId = null;
  const say = (t, bad) => { msg.className = "small " + (bad ? "err" : "dim"); msg.textContent = t || ""; };
  const label = (t, inp) => el("label", {}, el("span", { class: "dim small", text: t }), inp);
  const input = (o) => el("input", { autocapitalize: "none", autocomplete: "off", spellcheck: "false", ...o });
  const name = input({ placeholder: "e.g. github" }), url = input({ type: "url", placeholder: "https://example.com/mcp" });
  const token = input({ type: "password", placeholder: "if it needs one", autocomplete: "new-password" });
  const cfg = el("textarea", { rows: 7, spellcheck: "false", "aria-label": "MCP config", class: "mono small",
    placeholder: '{\n  "mcpServers": {\n    "name": { "url": "https://example.com/mcp" }\n  }\n}' });
  const one = el("div", { class: "addfields mcpfields" }, label("Name", name), label("Address", url), label("Token", token));
  const seg = el("div", { class: "seg", role: "group", "aria-label": "How to add it" }, [["one", "Address"], ["json", "Paste config"]].map(([k, t]) =>
    el("button", { type: "button", "data-k": k, text: t, onclick: () => { mode = k; pick(); } })));
  const go = el("button", { type: "submit", text: "Connect" });
  const form = el("form", { class: "addform", hidden: true, onsubmit: (e) => { e.preventDefault(); add(); } }, seg, one, cfg,
    el("p", { class: "dim small", text: "Works with servers that have a web address, on the internet, your network or Tailscale. Servers started by a command (npx, uvx) aren't supported yet. Tokens stay on your server." }),
    el("div", { class: "row" }, go, el("button", { type: "button", class: "ghost", text: "Close", onclick: () => show(false) })));
  const opener = el("button", { text: "+ Add a server", onclick: () => show(true) });
  function show(on) { form.hidden = !on; opener.hidden = on; say(""); if (on) { pick(); (mode === "one" ? name : cfg).focus(); } }
  function pick() {
    for (const b of seg.children) { b.classList.toggle("on", b.dataset.k === mode); b.setAttribute("aria-pressed", String(b.dataset.k === mode)); }
    one.hidden = mode !== "one"; cfg.hidden = mode === "one";
  }
  async function add() {
    go.disabled = true; say("Connecting…");
    const had = new Set(rows.map((r) => r.id));
    try {
      if (mode === "one") rows = await api("POST", "/api/mcp", { name: name.value, url: url.value, token: token.value || null });
      else {
        const r = await api("POST", "/api/mcp/import", { config: cfg.value });
        rows = r.servers;
        if (r.skipped.length) { openId = (rows.find((x) => !had.has(x.id)) || {}).id ?? null; draw(); say("Not added: " + r.skipped.join(" · "), true); go.disabled = false; return; }
      }
      name.value = url.value = token.value = cfg.value = "";
      openId = (rows.find((x) => !had.has(x.id)) || {}).id ?? null;
      show(false); draw();
    } catch (e) { say(e.message, true); }
    go.disabled = false;
  }
  async function act(method, path, body, busy) {
    say(busy);
    try { rows = await api(method, "/api/mcp/" + path, body); say(""); } catch (e) { say(e.message, true); }
    draw();
  }
  function toolRow(r, t) {
    const set = (k) => (e) => act("PATCH", String(r.id), { tools: { [t.name]: { [k]: e.target.checked } } });
    return el("div", { class: "mcptool" },
      el("label", { class: "row nowrap" }, el("input", { type: "checkbox", checked: t.on, onchange: set("on") }),
        el("span", { class: "grow" }, el("b", { class: "mono", text: t.name }), t.title && t.title !== t.name ? el("span", { class: "dim small", text: " " + t.title }) : "",
          t.changed ? el("span", { class: "err small", text: " changed by the server: check it and tick it again" }) : "",
          el("span", { class: "dim small about", text: t.about || "No description." }))),
      el("label", { class: "small ask" + (t.on ? "" : " off") }, el("input", { type: "checkbox", checked: t.ask, disabled: !t.on, onchange: (e) => {
        if (!e.target.checked && !t.read_only && !confirm(`Let the AI use ${t.name} WITHOUT asking you?\n\nThe server doesn't mark it as read-only, so it may change or send things.`)) { e.target.checked = true; return; }
        set("ask")(e); } }), " Ask me first"));
  }
  function row(r) {
    const on = r.tools.filter((t) => t.on).length;
    const state = r.error ? "Not working" : !r.enabled ? "Off" : !r.tools.length ? "Connected, but it has no tools"
      : `${on} of ${r.tools.length} tools ticked · ` + (r.projects ? `on in ${r.projects} project${r.projects === 1 ? "" : "s"}` : "not on in any project yet");
    const nm = input({ value: r.name }), ad = input({ type: "url", placeholder: r.address }), tk = input({ type: "password", autocomplete: "new-password", placeholder: r.has_token ? "(saved; type to replace)" : "none" });
    const find = input({ type: "search", placeholder: "Find a tool", "aria-label": "Find a tool" });
    const tools = el("div", { class: "mcptools" }, r.tools.map((t) => toolRow(r, t)));
    find.oninput = () => { const q = find.value.toLowerCase(); [...tools.children].forEach((n, i) => { const t = r.tools[i]; n.hidden = !(t.name + " " + t.about).toLowerCase().includes(q); }); };
    const edit = el("div", { class: "hwedit", hidden: openId !== r.id },
      r.tools.length ? el("p", { class: "dim small", text: "Tick only what you need: the AI picks worse from a long list. Tools the server doesn't mark as read-only ask you first." }) : "",
      on > 15 ? el("p", { class: "err small", text: `${on} tools are ticked. More than about 15 can confuse a local model.` }) : "",
      r.tools.length > 8 ? find : "", tools,
      el("details", {}, el("summary", { class: "small", text: "Address and token" }),
        el("div", { class: "addfields mcpfields" }, label("Name", nm), label("New address", ad), label("Token", tk)),
        el("button", { text: "Save", onclick: () => act("PATCH", String(r.id), { name: nm.value, url: ad.value || null, token: tk.value || null }, "Saving…") })),
      el("div", { class: "row" },
        el("button", { class: "ghost", text: "Check again", onclick: () => act("POST", r.id + "/refresh", undefined, "Connecting…") }),
        el("button", { class: "ghost", text: r.enabled ? "Turn off" : "Turn on", onclick: () => act("PATCH", String(r.id), { enabled: !r.enabled }) }),
        el("button", { class: "danger", text: "Remove", onclick: () => { if (confirm(`Remove ${r.name}? Its saved token is deleted, and projects can no longer use it.`)) act("DELETE", String(r.id)); } })));
    return el("div", { class: "addrow" }, el("div", { class: "row nowrap" },
      el("span", { class: "sdot " + (r.error ? "bad" : r.enabled ? "ok" : "") }),
      el("div", { class: "grow" }, el("b", { text: r.name }), r.title && r.title.toLowerCase() !== r.name ? el("span", { class: "dim small", text: " " + r.title }) : "",
        el("div", { class: "dim small", text: state })),
      el("button", { class: "ghost small", text: openId === r.id ? "Close" : "Tools", "aria-label": (openId === r.id ? "Close " : "Tools and settings of ") + r.name,
        "aria-expanded": String(openId === r.id), onclick: () => { openId = openId === r.id ? null : r.id; draw(); } })),
      r.error ? el("div", { class: "err small", text: r.error }) : "", el("div", { class: "dim small addabout mono", text: r.address }), edit);
  }
  function draw() {
    const old = list.querySelector(".mcptools"), top = old ? old.scrollTop : 0, q = (list.querySelector(".hwedit:not([hidden]) input[type=search]") || {}).value;
    list.replaceChildren(...(rows.length ? rows.map(row) : [el("p", { class: "dim small", text: "None yet. A server gives the AI tools from another program or service." })]));
    const edit = list.querySelector(".hwedit:not([hidden])");
    if (edit && q) { const f = edit.querySelector("input[type=search]"); if (f) { f.value = q; f.oninput(); } }
    if (edit && top) edit.querySelector(".mcptools").scrollTop = top;
  }
  api("GET", "/api/mcp").then((r) => { rows = r; draw(); }, (e) => say(e.message, true));
  box.append(el("div", { class: "row" }, el("h2", { class: "grow", text: "MCP servers" }), opener),
    el("p", { class: "dim small", text: "Off in every project until you turn a server on there (project settings). What the AI sends to a server leaves RE Bench." }), form, msg, list);
  return box;
}

async function renderTools() {
  view.replaceChildren(el("p", { class: "dim", text: "Loading…" }));
  let t;
  try { t = await api("GET", "/api/tools"); }
  catch (e) { view.replaceChildren(el("p", { class: "err", text: e.message })); return; }
  const status = el("div", { class: "dim small" });
  const btn = el("button", { text: "Run check", onclick: () => check() });
  const list = el("div", { class: "tools" }), added = addedTools();
  function draw() {
    const res = t.results || {};
    added.setChecks(res);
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
        Object.entries(x.engine_help || {}).map(([name, purpose]) =>
          el("div", { class: "small" }, el("strong", { class: "engine", text: name }), purpose)),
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
    el("h1", { style: "font-size:20px;margin:10px 0", text: "Tools" }),
    el("p", { class: "dim small", text: "Each run starts with the tools that fit its files and question, and the AI can load the others. The built-in and added ones work offline in the sandbox, except the few marked app." }),
    added, mcpServers(), el("h2", { class: "builtin", text: "Built in" }),
    el("div", { class: "row" }, status, el("span", { class: "grow" }), btn), list));
  draw();
  if (!t.checked) check();
}

route();
