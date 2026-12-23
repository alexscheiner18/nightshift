// RE Bench UI. Plain JS, no build step.
// core: helpers, the top bar, moving between pages. home, projects, project, lab (Hardware, Memory), setup: the pages.
// All server and tool text is inserted with textContent only: analyzed files are untrusted.
"use strict";

const $ = (s, box = document) => box.querySelector(s);
const view = $("#view");
const phone = matchMedia("(max-width:760px)");
const mouse = matchMedia("(pointer: fine)");

// ------------------------------------------------------------------ building the page
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false || k === "value") continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  add(e, ...kids);
  if (attrs && attrs.value != null) e.value = attrs.value;
  return e;
}
function add(e, ...kids) {
  for (const k of kids.flat(9)) if (k != null && k !== false && k !== "") e.append(k instanceof Node ? k : String(k));
  return e;
}
const fill = (e, ...kids) => { e.replaceChildren(); return add(e, ...kids); };

function ic(name, cls = "") {
  const ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg"), u = document.createElementNS(ns, "use");
  s.setAttribute("class", ("ic " + cls).trim()); s.setAttribute("aria-hidden", "true"); u.setAttribute("href", "#i-" + name);
  s.append(u);
  return s;
}
const btn = (text, onclick, { cls = "", icon, ...more } = {}) =>
  el("button", { type: "button", class: "btn " + cls, onclick, ...more }, icon && ic(icon, "s"), el("span", { text }));
const iconb = (icon, label, onclick, cls = "") =>
  el("button", { type: "button", class: "iconb " + cls, "aria-label": label, title: label, onclick }, ic(icon));
const link = (text, onclick, more = {}) => el("button", { type: "button", class: "link", text, onclick, ...more });
const dot = (kind = "") => el("i", { class: "dot " + kind });
const words = (...parts) => parts.filter(Boolean).join(", ");
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
const capital = (t) => t.charAt(0).toUpperCase() + t.slice(1);

/* An on/off switch. change(wanted) saves it; if that fails it flips back and says why. */
function sw(on, label, change) {
  const show = (v) => b.setAttribute("aria-checked", String(!!v));
  const b = el("button", { type: "button", class: "sw", role: "switch", "aria-label": label, onclick: async () => {
    const want = b.getAttribute("aria-checked") !== "true";
    show(want); b.disabled = true;
    try { if (await change(want) === false) show(!want); }
    catch (e) { show(!want); toast(e.message); }
    b.disabled = false;
  } });
  show(on);
  b.show = show;
  return b;
}
const setrow = (title, small, control, attrs = {}) =>
  el(control && control.getAttribute("role") === "switch" ? "label" : "div", { ...attrs, class: "setrow " + (attrs.class || "") },
    el("span", { class: "grow" }, el("b", { text: title }), small && el("small", {}, small)), control);
const box = (on) => el("span", { class: "box" + (on ? " on" : "") }, ic("check"));
const field = (label, input, note) => el("label", { class: "field" }, el("span", { text: label }), input, note && el("small", { text: note }));

// ------------------------------------------------------------------ server
async function api(method, path, body, isForm) {
  const opts = { method, headers: {}, keepalive: method === "DELETE" };
  if (body !== undefined) {
    if (isForm) opts.body = body;
    else { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
  }
  let r;
  try { r = await fetch(path, opts); } catch { throw new Error("The server didn’t answer. Is it running?"); }
  if (!r.ok) {
    let msg = r.status + " " + r.statusText;
    try { msg = whatsWrong(await r.json()) || msg; } catch {}
    throw Object.assign(new Error(capital(msg)), { status: r.status });
  }
  return (r.headers.get("content-type") || "").includes("json") ? r.json() : r.text();
}
const whatsWrong = (j) => (typeof j.detail === "string" ? j.detail : Array.isArray(j.detail) ? j.detail.map((d) => d.msg).join(". ") : "");

/* One file, with progress from 0 to 1. */
function sendFile(path, file, onProgress, extra = {}) {
  const fd = new FormData();
  fd.append("file", file);
  for (const [k, v] of Object.entries(extra)) fd.append(k, v);
  return new Promise((ok, no) => {
    const x = new XMLHttpRequest();
    x.open("POST", path);
    x.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
    x.onload = () => {
      let j = null;
      try { j = JSON.parse(x.responseText); } catch {}
      if (x.status < 300) ok(j); else no(new Error(capital((j && whatsWrong(j)) || `${x.status} ${x.statusText}`)));
    };
    x.onerror = () => no(new Error("The connection broke off"));
    x.send(fd);
  });
}

let modelInfo = null;
const models = () => modelInfo || (modelInfo = api("GET", "/api/models").catch((e) => { modelInfo = null; throw e; }));
/* The list of connected hardware. Asking takes a while when a computer is switched off, so an answer is kept for 20 seconds. */
let hwAsked = null, hwAt = 0;
function hardware(again) {
  if (again || !hwAsked || Date.now() - hwAt > 20000) {
    hwAt = Date.now();
    hwAsked = api("GET", "/api/hardware").catch((e) => { hwAsked = null; throw e; });
  }
  return hwAsked;
}

// ------------------------------------------------------------------ words and numbers
const gb = (n) => (n == null ? "?" : n < 10e9 ? (n / 1e9).toFixed(1) : Math.round(n / 1e9)) + " GB";
const size = (n) => (n < 1000 ? n + " bytes" : n < 1e6 ? Math.round(n / 1e3) + " KB" : n < 1e9 ? (n / 1e6).toFixed(n < 1e7 ? 1 : 0) + " MB" : gb(n));
const kctx = (n) => Math.round(n / 1024) + "K";
/* "qwen4-uncensored:35b-q4" -> "Qwen4 uncensored 35B". The exact name is always one click away. */
function pretty(name) {
  const [n, tag = ""] = String(name || "").split(":"), big = (tag.match(/^\d+(\.\d+)?[bm]/i) || [""])[0];
  return capital(n.split("/").pop().replace(/[-_]+/g, " ")) + (big && " " + big.toUpperCase());
}
const oneLine = (t) => t.replace(/ /g, "\u00a0");      // "5 h ago" never breaks over two lines
/* How far a run is. far comes from the server: its round and how many it gets, and on a long thought since when and about how many words. */
function farText(far, steps) {
  if (!far || !far.rounds) return steps ? `${plural(steps, "step")} so far` : "";
  const on = `Round ${far.round} of ${far.rounds}`, secs = far.since ? Date.now() / 1000 - far.since : 0;
  if (secs < 45) return on + (steps ? `, ${plural(steps, "step")} so far` : "");
  return `${on}. At it for ${took(secs)}` + (far.words ? `, about ${far.words.toLocaleString("en-US")} words so far` : " so far");
}
function took(s) {
  if (s < 90) return oneLine(Math.max(1, Math.round(s)) + " s");
  const m = Math.round(s / 60);
  return oneLine(m < 60 ? m + " min" : Math.floor(m / 60) + " h" + (m % 60 ? ` ${m % 60} min` : ""));
}
function clock(s) {
  s = Math.max(0, Math.floor(s));
  const two = (n) => String(n).padStart(2, "0"), h = Math.floor(s / 3600);
  return (h ? h + ":" + two(Math.floor(s / 60) % 60) : Math.floor(s / 60)) + ":" + two(s % 60);
}
function ago(t) {
  const d = new Date(t * 1000), now = new Date(), s = (now - d) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return oneLine(Math.floor(s / 60) + " min ago");
  const days = Math.round((new Date(now).setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 864e5);
  if (days === 0 || s < 6 * 3600) return oneLine(Math.floor(s / 3600) + " h ago");
  if (days === 1) return "yesterday";
  if (days < 7) return d.toLocaleDateString("en", { weekday: "long" });
  return d.toLocaleDateString("en", { day: "numeric", month: "short", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" });
}
const fullTime = (t) => new Date(t * 1000).toLocaleString();
const minutesLeft = (until) => Math.max(1, Math.ceil((until - Date.now() / 1000) / 60)) + "\u00a0min left";

// A project without a name takes it from its first file, or else from the first question.
const unnamed = (name) => /^untitled( app)?$/i.test(name.trim());
const nameFromFile = (file) => capital(file.replace(/(\.tar)?\.(?!\d+$)[a-z0-9]{1,8}$/i, "").replace(/[_\-]+|\.(?!\d)|(?<!\d)\./g, " ").trim()).slice(0, 60);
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
const PLATFORMS = { web: "Web app", cli: "Command line", server: "For my server", desktop: "Linux desktop", android: "Android" };
const isBench = (p) => p.name.startsWith("bench ");
function iconFor(p) {
  if (p.kind === "app") return { web: "window", server: "window", android: "phone", desktop: "window" }[p.platform] || "term";
  const name = p.name || p.project || "";
  if (/iphone|android|phone|\bapk\b/i.test(name)) return "phone";
  if (/\b(drive|disk|usb|ssd|sd card|stick)\b/i.test(name)) return "disk";
  if (/uart|serial|capture|logic|pcap|wi-?fi|radio|signal/i.test(name)) return "signal";
  if (/firmware|board|router|chip|flash|bios|sensor/i.test(name)) return "chip";
  return "file";
}

// ------------------------------------------------------------------ the model's text
// Small markdown reader: headings, lists, tables, code, bold. It builds nodes with textContent only, so nothing in
// the text can become HTML.
function inline(text) {
  const out = [];
  for (const part of String(text).split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/)) {
    if (!part) continue;
    if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) out.push(el("code", { text: part.slice(1, -1) }));
    else if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) out.push(el("strong", {}, inline(part.slice(2, -2))));
    else out.push(part);
  }
  return out;
}
const codeBox = (text) => el("div", { class: "codebox" }, el("pre", { text, tabindex: 0 }), iconb("copy", "Copy this", () => copy(text)));
function md(text) {
  const root = el("div", { class: "prose" }), lines = String(text || "").replace(/\r/g, "").split("\n");
  const item = /^\s*([-*•]|\d+[.)])\s+(.*)/;
  let para = [];
  const flush = () => { if (para.length) root.append(el("p", {}, inline(para.join(" ")))); para = []; };
  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    if (/^\s*```/.test(ln)) {
      flush();
      const code = [];
      for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) code.push(lines[i]);
      root.append(codeBox(code.join("\n")));
      continue;
    }
    const h = ln.match(/^(#{1,6})\s+(.*)/) || ln.match(/^(\*\*)([^*]{2,60}):?\*\*:?\s*$/);
    if (h) { flush(); root.append(el("h3", {}, inline(h[2]))); continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(ln)) { flush(); continue; }
    if (/^\s*\|.*\|\s*$/.test(ln)) {
      flush();
      const rows = [];
      for (; i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i]); i++) rows.push(lines[i]);
      i--;
      const cells = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
      const [head, ...rest] = rows.filter((r) => !/^\s*\|?[\s:|-]+\|?\s*$/.test(r));
      root.append(el("div", { class: "tablewrap", tabindex: 0 }, el("table", {},
        head && el("thead", {}, el("tr", {}, cells(head).map((c) => el("th", {}, c)))),
        el("tbody", {}, rest.map((r) => el("tr", {}, cells(r).map((c) => el("td", {}, c))))))));
      continue;
    }
    const li = ln.match(item);
    if (li) {
      flush();
      const ordered = /\d/.test(li[1]), list = el(ordered ? "ol" : "ul", { start: ordered && parseInt(li[1]) > 1 && parseInt(li[1]) });
      for (; i < lines.length; i++) {
        const m = lines[i].match(item);
        if (!m && !lines[i].trim()) {     // a blank line between items of the same list does not end it
          let j = i + 1;
          while (j < lines.length && !lines[j].trim()) j++;
          const next = j < lines.length && lines[j].match(item);
          if (next && /\d/.test(next[1]) === ordered) { i = j - 1; continue; }
        }
        if (m) list.append(el("li", {}, inline(m[2])));
        else if (/^\s{2,}\S/.test(lines[i]) && list.lastChild) add(list.lastChild, " ", inline(lines[i].trim()));
        else break;
      }
      i--;
      root.append(list);
      continue;
    }
    if (ln.trim()) para.push(ln.trim()); else flush();
  }
  flush();
  return root;
}

async function copy(text) {
  try { await navigator.clipboard.writeText(text); }
  catch {     // browsers only allow the clipboard on https or localhost: use the old way on a plain http address
    const t = el("textarea", { value: text, class: "vh", readonly: true });
    ($("dialog[open]") || document.body).append(t); t.select();
    const ok = document.execCommand("copy"); t.remove();
    if (!ok) return toast("Your browser didn’t allow copying.");
  }
  toast("Copied.");
}

// ------------------------------------------------------------------ short messages, with Undo
let toastNow = null;
/* act: {label, run} puts a button next to the text. gone: runs when the message goes away without that button. */
function toast(text, act, gone) {
  if (toastNow) toastNow.close(true);
  const t = { close: (finish) => {
    if (toastNow !== t) return;
    toastNow = null; clearTimeout(timer); node.remove();
    if (finish && gone) gone();
  } };
  const node = el("div", { class: "toast" }, el("span", { text }),
    act && link(act.label, () => { t.close(false); act.run(); }));
  const timer = setTimeout(() => t.close(true), act ? 8000 : 3200);
  // an open dialog covers the rest of the page, so the message goes inside it
  ($("dialog[open]") || $("#toasts")).append(node);
  toastNow = t;
}
/* Takes something off the page at once, and deletes it for real when nobody pressed Undo. */
const undoable = (text, back, forReal) => toast(text, { label: "Undo", run: back }, () => forReal().catch((e) => { back(); toast(e.message); }));
addEventListener("pagehide", () => { if (toastNow) toastNow.close(true); });

// ------------------------------------------------------------------ dialogs
function openDialog(cls, label, ...kids) {
  const d = el("dialog", { class: cls, "aria-label": label, onclose: () => { const t = $(".toast", d); if (t) $("#toasts").append(t); d.remove(); if (d.onDone) d.onDone(); },
    onpointerdown: (e) => { if (e.target === d) d.close(); } }, el("div", { class: "inner" }, ...kids));
  document.body.append(d);
  d.showModal();
  return d;
}
const closeX = () => iconb("x", "Close", (e) => e.target.closest("dialog").close());

/* A question with two buttons. -> true if the user agrees. */
const sure = (title, text, yes, danger = true) => new Promise((done) => {
  let ok = false;
  const d = openDialog("ask-box", title, el("h2", { class: "h2", text: title }), String(text).split("\n\n").map((t) => el("p", { text: t })),
    el("div", { class: "acts" }, btn("Cancel", () => d.close()), btn(yes, () => { ok = true; d.close(); }, { cls: danger ? "danger" : "main" })));
  d.onDone = () => done(ok);
});

/* The rename window. names: suggestions for "Name it for me", tried one after the other. */
function renameDialog(p, names, saved) {
  let at = 0;
  const inp = el("input", { class: "find", maxlength: 100, value: p.name, autocomplete: "off", enterkeyhint: "done" });
  const msg = el("p", { class: "fine bad", role: "status" });
  const options = [...new Set(names.filter(Boolean))].filter((n) => n !== p.name);
  const d = openDialog("ask-box", "Name this project", el("form", { onsubmit: async (e) => {
    e.preventDefault();
    const name = inp.value.trim();
    if (!name) { msg.textContent = "Type a name first."; return; }
    try { saved((await api("PATCH", `/api/projects/${p.id}`, { name })).name); d.close(); }
    catch (err) { msg.textContent = err.message; }
  } }, field(p.kind === "app" ? "App name" : "Project name", inp), msg,
    el("div", { class: "acts" }, btn("Name it for me", () => {
      if (!options.length) { msg.textContent = "Add a file or ask something first, then it can pick a name."; return; }
      inp.value = options[at++ % options.length]; msg.textContent = ""; inp.focus();
    }, { cls: "quiet first" }), btn("Cancel", () => d.close()), el("button", { class: "btn main", text: "Save" }))));
  inp.focus(); inp.select();
}

/* A small window under a button. Closes on a click elsewhere or Escape. */
const pops = new Set();
function popover(button, pop, onOpen) {
  const set = (open) => {
    pop.hidden = !open; button.setAttribute("aria-expanded", String(open));
    if (open) { [...pops].forEach((p) => p !== me && p.set(false)); pops.add(me); if (onOpen) onOpen(); } else pops.delete(me);
  };
  const me = { set, has: (n) => pop.contains(n) || button.contains(n), button };
  button.addEventListener("click", () => set(pop.hidden));
  return me;
}
addEventListener("pointerdown", (e) => [...pops].forEach((p) => p.has(e.target) || p.set(false)));
addEventListener("keydown", (e) => { if (e.key === "Escape" && pops.size) [...pops].forEach((p) => { p.set(false); p.button.focus(); }); });

// ------------------------------------------------------------------ the top bar: model, memory, questions for you
let bench = null;          // the server's last answer
let watching = new Map();  // run id -> what was running at the last look
let onBench = null;        // the open page hears about every answer
let finished = "";         // shown in the browser tab until the user looks at the page
let here = { page: "home" };
const looking = () => document.visibilityState === "visible" && document.hasFocus();

function drawTitle(busy, asks) {
  document.title = (asks.length ? "✋ Needs your OK · " : finished ? finished + " · " : busy.length ? "⏳ Working · " : "") + "RE Bench";
}

/* The page of something that is at work: a job, or an answer in a talk. */
const whereIs = (b) => `#/p/${b.project_id}/${b.talk ? "talk" : "r/" + b.run_id}`;
async function noteFinished(busy) {
  const now = new Map(busy.map((b) => [b.run_id, b]));
  for (const [id, b] of watching) {
    // a rebuild goes straight on to its second run: not finished yet
    if (now.has(id) || busy.some((x) => x.project_id === b.project_id)) continue;
    let st = "";
    const name = b.project || "run " + id;
    if (b.talk) {
      if (!looking()) finished = "✓ Answered: " + name;
      if (here.pid !== b.project_id) toast(`${name}: it has answered.`, { label: "Open", run: () => { location.hash = whereIs(b); } });
      continue;
    }
    try { st = (await api("GET", `/api/runs/${id}`)).status; } catch {}
    if (st !== "done" && st !== "failed") continue;
    if (!looking()) finished = (st === "done" ? "✓ Done: " : "✖ Stopped: ") + name;
    if (here.pid !== b.project_id && here.page !== "home")
      toast(st === "done" ? `${name} is done.` : `${name} stopped without an answer.`, { label: "Open", run: () => { location.hash = `#/p/${b.project_id}/r/${id}`; } });
  }
  watching = now;
}

function drawStatus() {
  const h = bench, st = $("#status");
  if (!h) return fill(st, dot("bad"), el("b", { text: "Server not reachable" }));
  const run = h.busy[0], names = h.loaded.map((m) => m.name), wait = h.approvals.length;
  const [kind, state] = !h.ollama ? ["bad", ""] : wait ? ["wait", "waiting for you"] : run ? ["work", names.length ? "working" : "loading"]
    : names.length ? ["", "ready"] : ["none", ""];
  fill(st, dot(kind), el("b", { text: !h.ollama ? "Model server is down" : names.length ? names.map(pretty).join(" + ") : run ? pretty(run.detail) || "Loading" : "No model loaded" }),
    state && el("span", { class: "st soft", text: state }),
    h.sandbox ? el("span", { class: "gb", text: `${Math.floor(h.mem_available / 1e9)} GB free` }) : el("span", { class: "gb bad", text: "Sandbox is down" }));
}

/* The strip under the bar: a run that waits for the user comes first (Home shows it itself), then a problem with the server. */
function drawNeeds() {
  const n = $("#needs"), a = here.page !== "home" && bench && bench.approvals.find((x) => x.project_id !== here.pid);
  const t = here.page !== "setup" && bench && (bench.troubles || [])[0];
  n.hidden = !a && !t;
  if (a) {
    n.href = `#/p/${a.project_id}/r/${a.run_id}`;
    fill(n, ic("gap"), el("span", { class: "grow" }, el("b", { text: a.project }), " needs your OK"),
      el("span", { class: "soft", text: minutesLeft(a.created + 1800) }), el("b", { class: "go", text: "Look" }));
  } else if (t) {
    n.href = "#/setup";
    fill(n, ic("gap"), el("span", { class: "grow" }, el("b", { text: t.title })), el("b", { class: "go", text: "Look" }));
  }
  const badge = !!(bench && bench.approvals.length) && here.page !== "home";
  document.querySelectorAll("[data-page=home] .badge").forEach((b) => { b.hidden = !badge; });
}

let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  try { bench = await api("GET", "/api/host"); } catch { bench = null; }
  drawStatus(); drawNeeds();
  if (!$("#hostpop").hidden) drawHostPop();
  if (bench) {
    if (onBench) onBench(bench);
    await noteFinished(bench.busy);
    if (looking()) finished = "";
    drawTitle(bench.busy, bench.approvals);
  }
  polling = false;
}
setInterval(() => { if (document.visibilityState === "visible" || watching.size || !bench) poll(); }, 5000);
setInterval(() => { if (document.visibilityState !== "visible") poll(); }, 30000);
addEventListener("focus", poll);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") poll(); });

let around = "";      // what the details window says about the rest of the bench, fetched when it opens
function drawHostPop() {
  const h = bench, pop = $("#hostpop");
  if (!h) return fill(pop, el("p", { text: "RE Bench’s server doesn’t answer. It may be restarting." }));
  const run = h.busy[0], a = h.approvals[0], used = h.mem_total - h.mem_available, pct = Math.round(100 * used / h.mem_total);
  const model = h.loaded.map((m) => {
    const cards = m.size_vram || 0, ram = Math.max(0, (m.size || 0) - cards);
    return el("p", { class: "fine" }, el("span", { class: "mono", text: m.name }), ` takes up ${words(ram > 5e8 && gb(ram) + " of it", cards > 5e8 && gb(cards) + " on the graphics cards") || gb(m.size)}.`);
  });
  fill(pop, el("div", { class: "pophead" }, dot(a ? "wait" : run ? "work" : h.ollama ? "" : "bad"),
      el("strong", { text: !h.ollama ? "The model server doesn’t answer" : a ? `Waiting for your OK on ${a.project}` : run ? `${run.talk ? "Planning" : "Working on"} ${run.project}` : "Nothing is running" })),
    run && el("p", { class: "soft", text: run.say + "." }),
    run && run.far && run.far.rounds && el("p", { class: "fine", text: farText(run.far) + ". A round can hold several steps. After the last one you can ask it to carry on." }),
    el("div", { class: "bar" + (pct > 90 ? " hot" : ""), role: "img", "aria-label": `${pct}% of RAM in use` }, el("span", { style: `width:${pct}%` })),
    el("p", { class: "fine", text: `${Math.round(used / 1e9)} of ${Math.round(h.mem_total / 1e9)} GB of RAM in use.` }), model,
    !h.loaded.length && !run && el("p", { class: "fine", text: "The model loads when a run starts, and makes room again when it has nothing to do." }),
    run && run.ctx_used ? el("p", { class: "fine", text: `This run has read and written ${kctx(run.ctx_used)} of the ${kctx(run.num_ctx)} it can keep in mind` + (run.tps ? `, at ${Math.round(run.tps)} tokens a second.` : ".") }) : null,
    el("p", { class: "fine" }, h.sandbox ? "The sandbox is up. " : el("b", { class: "bad", text: "The sandbox is down, so tools can’t run. " }), around),
    (h.troubles || []).map((t) => el("p", { class: "fine bad" }, t.title + ". ", el("a", { class: "link", href: "#/setup", text: "What helps" }))),
    (h.vm || []).map((u) => el("p", { class: "fine" + (u.state === "stuck" ? " bad" : "") }, el("a", { class: "link", href: "#/hardware", text: u.vm }), `: ${vmUse(u)}`)),
    run && el("a", { class: "btn small", href: whereIs(run), text: "Open it" }));
}
popover($("#status"), $("#hostpop"), async () => {
  drawHostPop();
  const [hw, al] = await Promise.all([hardware().catch(() => null), api("GET", "/api/alerts").catch(() => null)]);
  const up = hw ? hw.bridges.filter((b) => !b.error && !(b.health && b.health.test_mode)) : [];
  around = (up.length ? up.map((b) => `${capital(b.name)} is connected with ${plural(b.devices.filter((d) => !d.protected).length, "device")}. `).join("") : "")
    + (al ? (al.problem ? "Discord alerts have a problem." : al.configured ? "Discord alerts are on." : "Discord alerts are off.") : "");
  if (!$("#hostpop").hidden) drawHostPop();
});
$("#hostpop").addEventListener("click", (e) => { if (e.target.closest("a")) [...pops].forEach((p) => p.set(false)); });

// ------------------------------------------------------------------ moving between pages
const PAGES = [["home", "Home", "home"], ["projects", "Projects", "stack"], ["hardware", "Hardware", "chip"], ["memory", "Memory", "bulb"], ["setup", "Setup", "sliders"]];
const MOVED = { creator: "build", tools: "setup", alerts: "setup" };     // addresses of the old look
const addressOf = (page) => (page === "home" ? "#/" : "#/" + page);
for (const place of ["#nav", "#tabs"]) add($(place), PAGES.map(([id, label, icon]) =>
  el("a", { class: "navb", href: addressOf(id), "data-page": id }, ic(icon), el("span", { text: label }), id === "home" && el("i", { class: "badge", hidden: true }))));

let cleanup = [], routeSeq = 0, lastList = "#/";
const places = {};      // how far each page was scrolled down
/* Pages call this after waiting for the server: true if the user already went somewhere else. */
const left = (seq) => seq !== routeSeq;

function route() {
  const hash = location.hash || "#/", m = hash.match(/^#\/p\/(\d+)(?:\/r\/(\d+))?(?:\/([a-z]+))?$/);
  let page = m ? "project" : hash.slice(2).split("/")[0] || "home";
  if (MOVED[page]) { history.replaceState(null, "", "#/" + MOVED[page]); page = MOVED[page]; }
  if (here.hash) places[here.hash] = view.scrollTop;
  cleanup.forEach((f) => f()); cleanup = []; onBench = null; routeSeq++;
  document.querySelectorAll("dialog[open]").forEach((d) => d.close());
  [...pops].forEach((p) => p.set(false));
  here = { page: page === "build" || page === "plan" ? "home" : page, pid: m ? +m[1] : null, hash };
  if (!m) lastList = hash;
  document.body.classList.toggle("inside", !!m);
  const tab = m ? "projects" : here.page;
  document.querySelectorAll(".navb").forEach((a) => {
    a.classList.toggle("on", a.dataset.page === tab);
    if (a.dataset.page === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  drawNeeds();
  view.classList.toggle("fixed", !!m);
  view.classList.add("loading");
  const draw = { home: () => renderHome(), build: () => renderHome("build"), plan: () => renderHome("plan"), projects: renderProjects, hardware: renderHardware, memory: renderMemory, setup: renderSetup }[page];
  const seq = routeSeq;
  Promise.resolve(m ? renderProject(+m[1], m[2] ? +m[2] : null, m[3] || null) : draw ? draw() : renderHome())
    .catch((e) => { if (!left(seq)) show(el("div", { class: "page mid" }, el("h1", { class: "ptitle", text: "That didn’t work" }),
      el("p", { class: "soft gapped", text: e.message }), el("p", {}, btn("Try again", route, { cls: "small" }), " ", el("a", { class: "btn small", href: "#/", text: "Go to Home" })))); })
    .finally(() => { if (!left(seq)) view.classList.remove("loading"); });
}
/* Puts a finished page on screen, scrolled to where it was the last time. */
function show(...nodes) {
  view.classList.remove("loading");
  view.replaceChildren(...nodes.flat());
  view.scrollTop = places[here.hash] || 0;
}
addEventListener("hashchange", route);

// ------------------------------------------------------------------ jump to a project or page (Ctrl+K)
function openJump() {
  if ($("dialog[open]")) return;
  const list = el("div", { class: "dlgl" });
  const find = el("input", { class: "askin", placeholder: "Type a project or page", "aria-label": "Type a project or page", autocomplete: "off", spellcheck: "false" });
  let all = [], at = 0;
  const pages = PAGES.map(([id, label, icon]) => ({ name: label, kind: "Page", icon, href: addressOf(id) }));
  function rows() {
    const t = find.value.trim().toLowerCase(), hit = (r) => r.name.toLowerCase().includes(t);
    const starts = (r) => (t && r.name.toLowerCase().startsWith(t) ? 0 : 1);
    return [...all, ...pages].filter(hit).sort((a, b) => starts(a) - starts(b)).slice(0, 30);
  }
  function draw() {
    const r = rows();
    at = Math.max(0, Math.min(at, r.length - 1));
    fill(list, r.map((x, i) => el("a", { class: "prow" + (i === at ? " on" : ""), href: x.href, onclick: () => d.close() }, ic(x.icon, "soft"),
      el("span", { class: "grow cut", text: x.name }), el("span", { class: "soft", text: x.kind }))), !r.length && el("p", { class: "soft none", text: "Nothing with that name." }));
    const on = $(".on", list);
    if (on) on.scrollIntoView({ block: "nearest" });
  }
  find.addEventListener("input", () => { at = 0; draw(); });
  find.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); at += e.key === "ArrowDown" ? 1 : -1; draw(); }
    if (e.key === "Enter") { const on = $(".on", list); if (on) on.click(); }
  });
  const d = openDialog("dlg", "Jump to", el("div", { class: "dlgin" }, ic("find", "soft"), find, closeX()), list);
  draw(); find.focus();
  api("GET", "/api/projects").then((ps) => {
    all = ps.sort((a, b) => isBench(a) - isBench(b) || (b.last_at || b.created) - (a.last_at || a.created))
      .map((p) => ({ name: p.name, kind: isBench(p) ? "Benchmark" : p.kind === "app" ? "App" : "Project", icon: iconFor(p), href: `#/p/${p.id}` }));
    draw();
  }, () => {});
}
$("#jumpbtn").addEventListener("click", openJump);
addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") { e.preventDefault(); openJump(); }
});

// ------------------------------------------------------------------ devices to tick (start box and project)
/* "usb-FTDI_FT232R_USB_UART_A5028-if00-port0" -> "FTDI FT232R USB UART". Same rule as device() in story.py. */
function deviceName(d) {
  const t = d.label || d.id.slice(d.id.indexOf("/") + 1);
  if (d.kind === "serial") {
    const parts = t.replace(/^usb-/, "").replace(/-if\d.*$/, "").split("_");
    if (parts.length > 2 && /^(?=.*\d)[0-9A-Z:.]{4,}$/.test(parts[parts.length - 1])) parts.pop();     // the adapter's own serial number
    return parts.join(" ");
  }
  return d.kind === "swd" ? "Debug probe" : d.kind === "host" ? "The computer itself" : capital(t.split(";")[0]);
}
/* picked: id -> device, changed in place. onChange runs after every tick. */
function devicePicker(hw, picked, onChange) {
  const devs = new Map((hw.devices || []).map((d) => [d.id, d]));
  for (const [id, d] of picked) if (!devs.has(id)) devs.set(id, { ...d, missing: true });
  const machine = (d) => d.id.split("/")[0], info = new Map(hw.bridges.map((b) => [b.name, b]));
  const twins = (d) => [...devs.values()].filter((x) => machine(x) === machine(d) && deviceName(x) === deviceName(d)).length > 1;
  const row = (d) => {
    const tick = box(picked.has(d.id)), state = d.missing ? "not connected" : d.protected ? (d.kind === "block" ? "health checks only" : "best left alone") : "";
    const b = el("button", { type: "button", class: "prow", role: "checkbox", "aria-checked": String(picked.has(d.id)), title: [d.id, d.why_protected].filter(Boolean).join("\n"), onclick: () => {
      const on = !picked.has(d.id);
      if (on) picked.set(d.id, { id: d.id, label: d.label, kind: d.kind }); else picked.delete(d.id);
      tick.classList.toggle("on", on); b.setAttribute("aria-checked", String(on));
      onChange();
    } }, tick, el("span", { class: "grow" }, deviceName(d), twins(d) && el("small", { class: "mono", text: d.id.split(":").pop() })), state && el("span", { class: "soft small" + (d.missing ? " bad" : ""), text: state }));
    return b;
  };
  const all = [...new Set([...info.keys(), ...[...devs.values()].map(machine)])];
  const test = (m) => !!(info.get(m) && info.get(m).health && info.get(m).health.test_mode);
  const named = all.filter((m) => !test(m)).length > 1;
  return all.sort((a, b) => test(a) - test(b)).map((m) => {
    const b = info.get(m), mine = [...devs.values()].filter((d) => machine(d) === m), quiet = (d) => d.protected && !picked.has(d.id);
    const open = mine.filter((d) => !quiet(d)).map(row), own = mine.filter(quiet).map(row);
    const rows = [open.length ? open : el("p", { class: "fine none", text: b && !b.error ? "Nothing is plugged in here." : "This computer is switched off or not reachable." }),
      own.length ? el("details", { class: "more" }, el("summary", {}, ic("chev", "s"), `Built into this computer (${own.length})`), own) : null];
    if (test(m) && !mine.some((d) => picked.has(d.id)))
      return el("details", { class: "more" }, el("summary", {}, ic("chev", "s"), `${capital(m)}, pretend devices for testing`), rows);
    return el("div", { class: "machine" }, (named || test(m) || !b || b.error) && el("p", { class: "fine head" }, dot(b && !b.error ? "" : "bad"), capital(m) + (test(m) ? ", pretend devices for testing" : "")), rows);
  });
}
