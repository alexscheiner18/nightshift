// Home: the start box, what runs right now, what finished, and where you left off.
"use strict";

/* What is typed and picked in the start box. It stays while you look at other pages.
   made: the project of a start that broke off halfway, so trying again goes on with the same one. */
const draft = { mode: "apart", text: "", name: "", files: [], devs: new Map(), web: true, lock: false, model: "", vm: "", platform: "web", rebuild: false, source: false, made: null };
const clearDraft = () => Object.assign(draft, { text: "", name: "", files: [], devs: new Map(), web: true, lock: false, model: "", vm: "", rebuild: false, source: false, made: null });

const FILE_IDEAS = [["What is this file?", "What is this file, and what does it do?"],
  ["Find passwords and keys", "Find every password, key, token and address in this, and say where each one is used."],
  ["Unpack it", "Unpack this and tell me what is inside and what looks interesting."]];
const DEVICE_IDEAS = { block: ["Find deleted files on the drive", "Copy the drive in full and get back any deleted files."],
  serial: ["Listen to the serial console", "Find the console’s speed, record what it prints, and tell me what this device is."],
  logic: ["Record with the logic analyzer", "Record these signals and work out which protocol they use."],
  spi: ["Read the flash chip", "Read the flash chip and tell me what is on it."],
  swd: ["Read the microcontroller", "Read this microcontroller’s registers and memory, and tell me what it is and what it runs."],
  android: ["Look at the phone", "Tell me what phone this is, what it runs, and show me its screen."] };
const APP_HINTS = { web: "Describe the app. What does it do, and what should it look like?",
  cli: "Describe the tool. What goes in, what comes out, and which options does it have?",
  server: "Describe it. What do its pages show, what does it do by itself, and what should it keep?",
  desktop: "Describe the window. What is in it, and what does each part do?",
  android: "Describe the app. What is on the screen, and what should it remember?" };

function startBox(setTitle) {
  const seq = routeSeq;
  const seg = (mode, text) => el("button", { type: "button", class: "segb", text, onclick: () => {
    draft.mode = mode; hwPop.set(false); optPop.set(false); say("");
    history.replaceState(null, "", mode === "apart" ? "#/" : "#/" + mode); here.hash = lastList = location.hash;
    draw();
  } });
  const apart = seg("apart", "Take apart"), build = seg("build", "Build an app"), plan = seg("plan", "Plan it");
  const q = el("textarea", { class: "q", rows: 2, value: draft.text, oninput: () => { draft.text = q.value; if (!working) say(""); draw(); }, onkeydown: (e) => {
    if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;        // Enter starts on a computer; on a phone it makes a new line
    if (e.ctrlKey || e.metaKey || mouse.matches) { e.preventDefault(); if (!go.disabled) start(); }
  } });
  const name = el("input", { maxlength: 100, autocomplete: "off", enterkeyhint: "done", "aria-label": "Name (optional)", value: draft.name,
    oninput: () => { draft.name = name.value; draw(); }, onkeydown: (e) => {
      if (e.key !== "Enter" || e.isComposing) return;
      if (!mouse.matches) name.blur(); else if (!go.disabled) start();      // "Done" on a phone's keyboard only closes the keyboard
    } });
  const picks = el("div", { class: "starters picks" }), ideas = el("div", { class: "starters" }), from = el("div", { class: "starters", hidden: true }), msg = el("p", { class: "startmsg", role: "status", hidden: true });
  const file = el("input", { type: "file", multiple: true, hidden: true, onchange: () => { addFiles(file.files); file.value = ""; } });
  const opt = (icon, label) => { const w = el("span", { class: "val" }); const b = el("button", { type: "button", class: "opt", "aria-label": label, "aria-expanded": "false" }, ic(icon), w); b.word = w; return b; };
  const fileB = opt("clip", "Add files"), hwB = opt("plug", "Choose hardware"), optB = opt("sliders", "Options: web, lockdown, model");
  optB.classList.add("tell"); fileB.removeAttribute("aria-expanded"); fileB.addEventListener("click", () => file.click());
  const go = el("button", { type: "button", class: "btn main", onclick: start });
  const note = el("p", { class: "fine tnote", text: "It asks back, tells you what’s hard, and writes the prompt with you, for building an app or taking something apart. Nothing starts until you say so." });
  const hwBox = el("div", { class: "pop hw", role: "dialog", "aria-label": "Choose hardware", hidden: true });
  const optBox = el("div", { class: "pop hw op", role: "dialog", "aria-label": "Options for this one", hidden: true });
  const hwPop = popover(hwB, hwBox, () => drawHw()), optPop = popover(optB, optBox, drawOptions);
  const node = el("section", { class: "g-start card start", "aria-label": "Start something new" },
    el("div", { class: "seg", role: "group", "aria-label": "What to do" }, apart, build, plan), q, msg, picks, ideas, from,
    el("div", { class: "namer" }, ic("pen"), name),
    el("div", { class: "opts" }, fileB, hwB, optB, el("span", { class: "grow" }), go, hwBox, optBox), note, file);
  let devices = [], mdl = null, working = false;

  function say(text, bad) { msg.hidden = !text; msg.textContent = text; msg.className = "startmsg" + (bad ? " bad" : ""); }
  function addFiles(list) { draft.files.push(...list); say(""); draw(); if (mouse.matches) q.focus({ preventScroll: true }); }

  async function drawHw(again) {
    fill(hwBox, el("p", { class: "soft none", text: "Looking for what’s plugged in…" }));
    let hw;
    try { hw = await hardware(again); } catch (e) { return fill(hwBox, el("p", { class: "bad none", text: e.message })); }
    fill(hwBox, hw.configured ? [devicePicker(hw, draft.devs, draw), el("div", { class: "popfoot" }, el("p", { class: "fine grow", text: "It asks you before it changes anything." }), btn("Look again", () => drawHw(true), { cls: "small quiet" }))]
      : el("p", { class: "soft none" }, "No computer with hardware is connected yet. ", el("a", { class: "link", href: "#/hardware", text: "Set one up" })));
  }
  function drawOptions() {
    const model = el("select", { class: "sel", "aria-label": "Model", onchange: () => { draft.model = model.value; draw(); } }), vms = el("div");
    fill(optBox, setrow("Use the web", "Looks things up. Your files are never uploaded.", sw(draft.web, "Use the web", (v) => { draft.web = v; draw(); })),
      setrow("Lock down the sandbox", "For files you don’t trust. Some tools run slower.", sw(draft.lock, "Lock down the sandbox", (v) => { draft.lock = v; draw(); })), vms,
      el("div", { class: "setrow stack" }, el("b", { text: "Model" }), model));
    models().then((m) => { mdl = m; fill(model, m.models.map((x) => el("option", { value: x.name, text: `${pretty(x.name)} (${x.name}, ${gb(x.size)})` }))); model.value = draft.model || theModel(); },
      (e) => fill(model, el("option", { text: e.message })));
    machines().then((m) => fill(vms, m.vms.filter((v) => !v.error).map((v) => setrow(`Use ${v.name}`, "A complete computer to try things in. It asks you first.", sw(draft.vm === v.name, `Use ${v.name}`, (on) => { draft.vm = on ? v.name : ""; draw(); drawOptions(); })))), () => {});
  }
  const theModel = () => { const m = mdl && (mdl.models.find((x) => x.name === mdl.default_model) || mdl.models.find((x) => x.loaded) || mdl.models[0]); return m ? m.name : null; };

  const pick = (text, drop, icon) => el("button", { type: "button", class: "pill on", onclick: drop, "aria-label": `Leave out ${text}` }, ic(icon, "s"), el("span", { class: "cut", text }), ic("x", "s"));
  const idea = (text, use, icon) => el("button", { type: "button", class: "pill", onclick: () => { use(); q.value = draft.text; draw(); if (mouse.matches) q.focus(); } }, icon && ic(icon, "s"), el("span", { text }));
  function drawIdeas() {
    from.hidden = draft.mode !== "build";
    if (draft.mode === "build") {
      const noAndroid = mdl && mdl.android === false;
      fill(ideas, Object.entries(PLATFORMS).map(([k, t]) => el("button", { type: "button", class: "pill" + (draft.platform === k ? " on" : ""), "aria-pressed": String(draft.platform === k),
        disabled: k === "android" && noAndroid, title: k === "android" && noAndroid ? "Needs Google’s Android tools, which are not installed on your server." : null,
        text: k === "android" && noAndroid ? "Android, not set up" : t, onclick: () => { draft.platform = k; draw(); } })));
      return fill(from, [["source", "Start from my code", "You have the code and want something changed or added."], ["rebuild", "Rebuild one I have", "You only have the program. It studies what it does, then writes your own version."]].map(([k, t, why]) =>
          el("button", { type: "button", class: "pill" + (draft[k] ? " on" : ""), "aria-pressed": String(draft[k]), title: why, text: t, onclick: () => { const on = !draft[k]; draft.source = draft.rebuild = false; draft[k] = on; say(""); draw(); if (on && !draft.files.length) file.click(); } })));
    }
    ideas.hidden = draft.mode === "plan" || !!draft.text.trim() || draft.devs.size > 0;
    if (ideas.hidden) return;
    const kinds = new Set();
    const mine = draft.files.length ? [] : devices.filter((d) => DEVICE_IDEAS[d.kind] && !kinds.has(d.kind) && kinds.add(d.kind)).slice(0, 2);
    fill(ideas, mine.map((d) => idea(DEVICE_IDEAS[d.kind][0], () => { draft.text = DEVICE_IDEAS[d.kind][1]; draft.devs.set(d.id, { id: d.id, label: d.label, kind: d.kind }); }, "plug")),
      FILE_IDEAS.slice(0, 3 - mine.length).map(([t, full]) => idea(t, () => { draft.text = full; })));
  }

  /* The name it gets when none is typed: the file's, or the first words. An app's own code: the archive's. */
  function ownName() {
    const f = draft.files[0], b = draft.mode === "build", code = b && draft.source && draft.files.length === 1 && /\.(zip|tar|tgz|7z|(tar\.)?(gz|xz|bz2|zst))$/i.test(f.name);
    return f && (!b || code) ? nameFromFile(f.name.replace(/-(main|master)(?=\.[a-z.]+$)/i, "")) : nameFromText(draft.text.trim());
  }
  function draw() {
    const b = draft.mode === "build", pl = draft.mode === "plan", text = draft.text.trim(), nf = draft.files.length, nd = b ? 0 : draft.devs.size;
    for (const [x, on] of [[apart, !b && !pl], [build, b], [plan, pl]]) { x.classList.toggle("on", on); x.setAttribute("aria-pressed", String(on)); }
    setTitle(b ? "What are we building?" : pl ? "What are we planning?" : "What are we taking apart?");
    note.hidden = !pl;
    q.placeholder = pl ? "What do you have in mind? A few words are enough." : b ? (draft.rebuild ? "Add the app you have, then say what your own version should do. It studies the original first."
      : draft.source ? "Add your code (one zip, or the files), then say what should change." : APP_HINTS[draft.platform]) : `${mouse.matches ? "Drop a file here" : "Add a file"}, or say what you want to know`;
    q.setAttribute("aria-label", b ? "Describe the app" : pl ? "What you have in mind" : "Your question");
    q.style.height = "auto"; const most = phone.matches ? 220 : 300; q.style.overflowY = q.scrollHeight > most ? "auto" : "hidden"; q.style.height = Math.min(q.scrollHeight + 2, most) + "px";      // + 2: its frame
    const own = ownName();
    name.placeholder = `Name (or it names itself${own ? ": " + own : ""})`;
    picks.hidden = !nf && !nd && !draft.vm;
    fill(picks, draft.files.map((f) => pick(f.name, () => { draft.files = draft.files.filter((x) => x !== f); draw(); }, "file")),
      b ? [] : [...draft.devs.values()].map((d) => pick(deviceName(d), () => { draft.devs.delete(d.id); draw(); if (!hwBox.hidden) drawHw(); }, "plug")),
      draft.vm && pick(draft.vm, () => { draft.vm = ""; draw(); }, "screen"));
    ideas.hidden = false; drawIdeas();
    fileB.word.textContent = nf ? plural(nf, "file") : "Add files"; fileB.classList.toggle("on", nf > 0);
    hwB.hidden = b; hwB.word.textContent = nd ? plural(nd, "device") : "Hardware"; hwB.classList.toggle("on", nd > 0);
    const other = draft.model && mdl && draft.model !== theModel(), set = draft.lock || !draft.web || other;
    fill(optB.word, draft.lock ? ["Locked", el("span", { class: "pc", text: " down" })] : other ? pretty(draft.model) : !draft.web ? "Web off" : "Options"); optB.classList.toggle("on", !!set);
    optB.replaceChild(ic(draft.lock ? "lock" : "sliders"), optB.firstChild);
    go.textContent = b ? "Build it" : pl ? "Plan it" : text || !(nf || nd || draft.name.trim()) ? "Start" : "Create project";
    fileB.classList.toggle("word", !nf && !nd && !set && go.textContent !== "Create project");      // on a phone: while there is room for it
    go.disabled = working; go.classList.toggle("notyet", !ready()); go.setAttribute("aria-disabled", String(!ready()));
  }
  /* Is there enough to start with? If not, the button stays grey, but it still says what is missing. */
  const ready = () => !!draft.text.trim() || (draft.mode === "apart" && !!(draft.files.length || draft.devs.size || draft.name.trim()));

  async function start() {
    const b = draft.mode === "build", pl = draft.mode === "plan", text = draft.text.trim();       // pl: work the prompt out together first. What kind of job it is comes out of that
    if (!ready()) {
      say(pl ? "Write in the box above what you have in mind. A few words are enough." : b ? "Write in the box above what you want to build." : "Write in the box above what you want to know, or add a file.", true);
      return q.focus();
    }
    if (b && (draft.rebuild || draft.source) && !draft.files.length) return say(draft.source ? "Add your code first: one zip, or the files." : "Add the app you want your own version of first.", true);
    working = true; draw(); say(draft.files.length ? "" : "Starting…");
    [hwPop, optPop].forEach((p) => p.set(false));
    try {
      mdl = await models();
      const kind = b ? "app" : "re";
      if (!draft.made || draft.made.kind !== kind || !!draft.made.undecided !== pl) {
        draft.made = await api("POST", "/api/projects", { kind, undecided: pl, platform: b ? draft.platform : null, rebuild: b && draft.rebuild, source: b && draft.source,
          name: draft.name.trim() || ownName() || "untitled",
          model: draft.model || theModel(), num_ctx: mdl.default_ctx || 131072 });
      }
      const at = `/api/projects/${draft.made.id}`;
      if (!draft.web) await api("PUT", at + "/web", { enabled: false });
      if (draft.lock) await api("PUT", at + "/lockdown", { enabled: true });
      if (!b && draft.devs.size) await api("PUT", at + "/hardware", { devices: [...draft.devs.values()] });
      if (draft.vm) await api("PUT", at + "/vm", { vm: draft.vm });
      while (draft.files.length) {
        const f = draft.files[0], more = draft.files.length > 1 ? `, ${draft.files.length - 1} more to go` : "";
        say(`Uploading ${f.name}${more}…`);
        await sendFile(at + (b && draft.source ? `/source?more=${draft.files.length > 1}` : "/files"), f, (x) => say(`Uploading ${f.name}, ${Math.round(100 * x)}%${more}`));
        draft.files.shift(); draw();
      }
      const r = !text ? null : pl ? await api("POST", at + "/talk", { text }) : await api("POST", at + "/runs", { prompt: text }), to = `#/p/${draft.made.id}` + (!r ? "" : pl ? "/talk" : `/r/${r.id}`);
      const title = draft.made.name;
      clearDraft(); poll();
      if (!left(seq)) location.hash = to; else toast(`${title} is ready.`, { label: "Open", run: () => { location.hash = to; } });
    } catch (e) { say(e.message, true); if (left(seq)) toast(e.message); }
    working = false; draw();
  }

  const onDrag = (e) => {
    if (!e.dataTransfer || ![...e.dataTransfer.types].includes("Files")) return;
    e.preventDefault(); node.classList.toggle("over", e.type === "dragover");
    if (e.type === "drop") addFiles(e.dataTransfer.files);
  };
  for (const t of ["dragover", "dragleave", "drop"]) { document.addEventListener(t, onDrag); cleanup.push(() => document.removeEventListener(t, onDrag)); }
  models().then((m) => { mdl = m; if (!left(seq)) draw(); }, () => {});
  hardware().then((hw) => { devices = hw.bridges.filter((x) => !x.error && !(x.health && x.health.test_mode)).flatMap((x) => x.devices).filter((d) => !d.protected); if (!left(seq)) drawIdeas(); }, () => {});
  draw();
  return { node, draw, focus: () => mouse.matches && q.focus({ preventScroll: true }) };
}

// ------------------------------------------------------------------ what runs right now
/* How long it has been going, next to how long yours usually take. */
function scale(usual) {
  if (!usual) return { node: null, set() {} };
  const run = el("span", { class: "run" }), pad = el("span", { class: "pad on" }), range = el("span", { class: "usual" }), cap = el("span", { class: "cap" });
  const node = el("div", { class: "scale", role: "img" }, el("span", { class: "rail" }), range, run, pad, cap);
  const m = usual.map((s) => Math.max(1, Math.round(s / 60)));
  const text = m[0] === m[1] ? `Yours usually take about ${m[0]} min` : `Yours usually take ${m[0]} to ${m[1]} min`;
  cap.textContent = text;
  return { node, set(secs) {
    const span = Math.max(usual[1] * 1.3, secs), at = (x) => (100 * Math.min(1, x / span)).toFixed(1) + "%";
    range.style.left = at(usual[0]); range.style.width = `calc(${at(usual[1] - usual[0])} + 12px)`;
    run.style.width = pad.style.left = at(secs);
    if (usual[0] / span > .4) { cap.style.right = "0"; cap.style.left = "auto"; } else { cap.style.left = at(usual[0]); cap.style.right = "auto"; }
    node.setAttribute("aria-label", `${Math.floor(secs / 60)} minutes so far, ${text}`);
  } };
}

async function decide(a, decision, scope = "once") {
  const r = await api("POST", `/api/approvals/${a.id}`, { decision, scope });
  toast(r.status === "approved" ? (r.scope === "run" || r.risk === "vm" ? "Allowed for this whole run." : "Allowed once.")
    : r.status === "denied" ? "Not allowed. It carries on without it." : "Too late, the time to answer was up.");
  poll();
}
/* The question a run waits on. big: on the project's own page, with everything there is to know. */
function askCard(a, big) {
  const left = el("span", { class: "left" }), tick = () => { left.textContent = minutesLeft(a.until); };
  const go = (decision, scope, first) => async (e) => {
    const all = node.querySelectorAll("button");
    all.forEach((b) => { b.disabled = true; });
    try { if (first) await first(); await decide(a, decision, scope); if (first) toast("Allowed, with internet from now on. The project’s Hardware tab can change that."); } catch (err) { toast(err.message); all.forEach((b) => { b.disabled = false; }); }
  };
  const what = a.keys.length ? el("div", { class: "cmd mono" }, a.keys.map((k) => (k.key ? el("span", { class: "key", text: k.key }) : el("span", { text: k.text }))))
    : a.args ? el("pre", { class: "cmd mono", text: a.args, tabindex: 0 }) : null;
  const node = el("section", { class: "card ask-ok " + (big ? "nowbox" : "live wait"), "aria-label": "Needs your OK" },
    el("div", { class: "lhead" }, ic("gap"), el("span", { text: "Needs your OK" }), left),
    !big && el("a", { class: "lname", href: `#/p/${a.project_id}/r/${a.run_id}`, text: a.project }),
    el("p", { class: big ? "say" : "", text: a.say }), what, a.facts.map((f) => el("p", { class: "fine", text: f })),
    a.reason && el("p", { class: "fine", text: `Its reason: “${a.reason}”` }),
    el("div", { class: "acts" }, btn("Don’t allow", go("deny")), btn(a.yes || "Allow once", go("approve"), { cls: "ok" })),
    a.can_run && el("p", { class: "fine more" }, link(a.risk === "mcp" ? "Allow this tool for the whole run" : "Allow this port for the whole run", go("approve", "run"))),
    a.can_net && el("p", { class: "fine more" }, link("Allow it, with internet to download what it needs", go("approve", "once", () => api("PUT", `/api/projects/${a.project_id}/vm`, { net: "internet" })))),
    el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), "Exact details"), el("pre", { class: "exact", text: a.exact })),
    big && el("p", { class: "fine", text: "If you don’t answer, it carries on without it." }));
  tick();
  return { node, tick };
}

function liveCard(d) {
  const r = d.live[0];
  if (!r) {
    const m = bench && bench.loaded[0];
    return { node: el("div", { class: "card live idle" }, el("div", { class: "lhead" }, dot(), el("span", { text: "The bench is free" })),
      el("p", { class: "soft", text: "What you start shows up here while it works." }),
      el("p", { class: "fine", text: m ? `${pretty(m.name)} is loaded and ready.` : "The model loads when you start, so the first answer takes a little longer." })), tick() {} };
  }
  if (r.ask) return askCard(r.ask);
  const time = el("span", { class: "left" }), s = scale(r.usual), far = el("p", { class: "fine far" });
  let last = r;
  const node = el("div", { class: "card live" }, el("div", { class: "lhead" }, el("span", { class: "pad on" }), el("span", { text: r.talk ? "Planning" : "Working" }), time),
    el("a", { class: "lname", href: whereIs(r), text: r.project }), el("p", { class: "soft", text: r.say }), far, s.node,
    r.latest ? [el("p", { class: "fine lab", text: r.latest.unsure ? "Latest finding, not certain yet" : "Latest finding" }), el("p", { class: "latest", text: r.latest.title })]
      : r.kind !== "app" && !r.talk && el("p", { class: "fine lab", text: r.n_steps ? "Nothing found yet." : "Just started." }),
    d.queue.length ? el("div", { class: "next" }, ic("clock", "s"), el("span", {}, "Next in line: ", el("a", { class: "link", href: `#/p/${d.queue[0].project_id}`, text: d.queue[0].project }), d.queue.length > 1 && ` and ${d.queue.length - 1} more`)) : null);
  const tick = () => { const secs = Date.now() / 1000 - (r.started || d.now); time.textContent = clock(secs); s.set(secs); far.textContent = r.talk ? "" : farText(last.far, last.n_steps); };
  tick();
  return { node, tick, set(x) { last = x; } };
}

// ------------------------------------------------------------------ the page
const PLATFORM_OF = (p) => PLATFORMS[p.platform] || "App";
function doneRow(r) {
  const what = r.kind === "app" ? (r.n_versions ? `version ${r.n_versions}` : PLATFORM_OF(r)) : r.n_findings ? plural(r.n_findings, "finding") + (r.stopped ? " kept" : "") : "";
  return el("a", { class: "drow", href: `#/p/${r.project_id}/r/${r.run_id}` }, dot(r.stopped ? "bad" : r.unseen ? "work" : "none"),
    el("span", { class: "grow" }, el("span", { class: "dhead" }, r.stopped ? r.stopped.text : inline(r.head || "It finished.")),
      el("span", { class: "dmeta", text: words(r.project, what, ago(r.finished)) })), ic("chev", "s"));
}
function recentRow(p) {
  const sub = p.last_stopped && p.last_status === "failed" ? (p.last_stopped.again ? "Stopped early. Carry on?" : "Stopped with a problem")
    : p.kind === "app" ? words(PLATFORM_OF(p), p.n_versions && `version ${p.n_versions}`)
    : p.n_findings ? plural(p.n_findings, "finding") : p.last_run_id ? ago(p.last_at) : "Nothing asked yet";
  const talked = !p.last_run_id && p.talked && (p.planned ? "The prompt is ready to start" : "You’re still planning it");
  return el("a", { class: "rrow", href: `#/p/${p.id}` }, ic(iconFor(p)), el("span", { class: "grow" }, el("b", { class: "cut", text: p.name }), el("small", { text: talked || sub })));
}

const TRACES = ["M640 0l34 34H1000l30 30H1330l40 40V440M664 0l22 22H1012l30 30H1338l46 46V440M688 0l10 10H1024l30 30H1346l52 52V440M1450 26H1390M1450 60h-22l-14 14V440M1450 84h-10l-12 12V440M770 34v26l20 20H900",
  "M620 0l46 46H988l30 30H1322l34 34V440"];
function traces() {     // the copper lines behind the title
  const ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg");
  s.setAttribute("class", "traces"); s.setAttribute("viewBox", "0 0 1440 440"); s.setAttribute("preserveAspectRatio", "xMaxYMin slice"); s.setAttribute("aria-hidden", "true");
  TRACES.forEach((d, i) => { const p = document.createElementNS(ns, "path"); p.setAttribute("d", d); if (i) p.setAttribute("class", "cu"); s.append(p); });
  for (const [x, y, cu] of [[907, 80], [1383, 26], [770, 28, 1]]) {
    const c = document.createElementNS(ns, "circle");
    c.setAttribute("cx", x); c.setAttribute("cy", y); c.setAttribute("r", 6); if (cu) c.setAttribute("class", "cu"); s.append(c);
  }
  return s;
}

async function renderHome(mode) {
  const seq = routeSeq;
  draft.mode = mode || "apart";
  let d = await api("GET", "/api/home");
  if (left(seq)) return;
  const title = el("h1", { class: "ptitle g-title" }), start = startBox((t) => { title.textContent = t; });
  const live = el("section", { class: "g-live", "aria-label": "On the bench now" }), done = el("section", { class: "g-done" }), recent = el("section", { class: "g-recent" });
  const grid = el("div", { class: "hgrid" }, title, start.node, live, done, recent);
  let card = null, keys = {};
  const changed = (what, data) => { const k = JSON.stringify(data); if (keys[what] === k) return false; keys[what] = k; return true; };
  function draw() {
    const r = d.live[0];
    grid.classList.toggle("asks", !!(r && r.ask));
    grid.classList.toggle("free", !r);
    // redrawn only when something other than the clock changed, so a button never moves away under your finger
    if (changed("live", [r && { ...r, phase: 0, far: 0, n_steps: !!r.n_steps }, d.queue, !r && bench && bench.loaded.map((m) => m.name)])) { card = liveCard(d); fill(live, card.node); }
    else if (card.set) card.set(r);
    if (changed("done", d.done)) fill(done, d.done.length ? [el("div", { class: "sect" }, el("h2", { class: "h2", text: d.fresh ? "Finished while you were away" : "Finished lately" })),
      el("div", { class: "card" }, d.done.map(doneRow))] : null);
    if (changed("recent", d.recent)) fill(recent, d.recent.length ? [el("div", { class: "sect" }, el("h2", { class: "h2", text: "Pick up where you left off" }), el("a", { class: "link", href: "#/projects", text: "All projects" })),
      el("div", { class: "card" }, d.recent.map(recentRow))] : null);
  }
  const refresh = async () => { try { const n = await api("GET", "/api/home"); if (!left(seq)) { d = n; draw(); } } catch {} };
  let key = null;
  onBench = (h) => {
    const k = JSON.stringify([h.busy.map((b) => b.run_id), h.approvals.map((a) => a.id), h.loaded.map((m) => m.name)]);
    if (h.busy.length || k !== key) refresh();
    key = k;
  };
  const timer = setInterval(() => { if (card) card.tick(); }, 1000);
  cleanup.push(() => clearInterval(timer));
  draw();
  show(traces(), el("div", { class: "page home" }, grid));
  start.draw(); start.focus();
}
