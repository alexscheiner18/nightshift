// Hardware: what is plugged in where, and what it did. Memory: the notes it keeps from run to run.
"use strict";

const CAN = { serial: ["term", "Reads and types on a device’s console. It asks you before typing."],
  block: ["disk", "Can be copied in full. Copying never writes to it."],
  logic: ["signal", "Records the signals on a board, to work out what they say."],
  spi: ["chip", "Reads flash chips. It asks you before writing, and saves what was there first."],
  swd: ["chip", "Reads and programs microcontrollers. It asks you first, and saves what was there."],
  i2c: ["chip", "Reads the small chips on a board. It asks you before searching for them."],
  android: ["phone", "Shows what the phone is and what’s on its screen. It asks you before installing an app."] };
const isTest = (b) => !!(b.health && b.health.test_mode);
const textIn = (more) => el("input", { class: "find", autocapitalize: "none", autocomplete: "off", spellcheck: "false", ...more });
const foldCard = (icon, title, note, ...inside) => el("details", { class: "card fold" }, el("summary", {}, icon && ic(icon),
  el("span", { class: "grow" }, title, " ", note && el("span", { class: "soft", text: note })), ic("chev", "s chev")), el("div", { class: "in" }, ...inside));

/* One computer: rename it, change its address or token, or take it out. */
function computerDialog(b, changed) {
  const name = textIn({ value: b.name, maxlength: 24 }), url = textIn({ type: "url", value: b.url }), token = textIn({ type: "password", autocomplete: "new-password", placeholder: "Saved. Type a new one to replace it." });
  const msg = el("p", { class: "fine bad", role: "status" }), h = b.health, missing = h ? Object.entries(h.tools).filter(([, ok]) => !ok).map(([t]) => t) : [];
  const save = el("button", { class: "btn main", text: "Save" });
  const d = openDialog("ask-box", "This computer", el("form", { onsubmit: async (e) => {
    e.preventDefault(); save.disabled = true; msg.textContent = "";
    try { changed(await api("PUT", `/api/hardware/bridges/${encodeURIComponent(b.name)}`, { url: url.value, token: token.value || null, name: name.value })); d.close(); }
    catch (err) { msg.textContent = err.message; }
    save.disabled = false;
  } }, el("h2", { class: "h2", text: capital(b.name) }),
    b.error ? el("p", { class: "bad", text: b.error }) : el("p", { class: "soft", text: `Connected. It has ${gb(h.free_bytes)} free for copies of drives.` + (h.allow_writes ? "" : " It only allows reading.") }),
    missing.length > 0 && el("p", { class: "soft", text: `Not installed there: ${missing.join(", ")}.` }),
    field("Name", name), field("Address", url), field("Token", token), msg,
    el("div", { class: "acts" }, btn("Remove", async () => {
      if (!await sure(`Remove ${capital(b.name)}?`, "Projects keep their ticks, but its devices show as not connected. You can add it again later.", "Remove")) return;
      try { changed(await api("DELETE", `/api/hardware/bridges/${encodeURIComponent(b.name)}`)); d.close(); } catch (err) { msg.textContent = err.message; }
    }, { cls: "danger first" }), btn("Cancel", () => d.close()), save)));
}

async function renderHardware() {
  const seq = routeSeq, sub = el("div", { class: "soft psub" }), devs = el("div", { class: "devs" }), folds = el("div", { class: "folds" }), log = el("div"), adder = el("div", { class: "adder" });
  const again = btn("Look again", () => look(true), { cls: "small" });
  const vm = vmPart(seq);
  let hw = null, using = new Map();
  show(el("div", { class: "page mid" }, el("div", { class: "headrow" }, el("h1", { class: "ptitle grow", text: "What’s plugged in" }), again), sub, devs, folds, adder, vm.node, log));

  function card(d, b, several) {
    const [icon, can] = CAN[d.kind] || ["chip", ""], run = using.get(d.id), usable = d.ops.length > 0;
    return el("section", { class: "card dev" }, el("div", { class: "headrow" }, ic(icon, "big"), el("span", { class: "grow" }), el("span", { class: "tag" }, dot(run ? "work" : usable ? "" : "wait"), run ? "In use" : usable ? "Free" : "Not ready")),
      el("h2", { text: deviceName(d), title: d.id }), el("p", { class: "soft" }, usable ? can : "Unlock the phone, allow USB debugging for this computer, then look again.", several && ` It’s plugged into ${capital(b.name)}.`),
      run ? el("a", { class: "btn small", href: `#/p/${run.project_id}/r/${run.run_id}` }, el("span", { class: "cut", text: `Open ${run.project}` }))
        : usable && btn("Use in a new project", () => { draft.mode = "apart"; draft.devs.set(d.id, { id: d.id, label: d.label, kind: d.kind }); location.hash = "#/"; }, { cls: "small" }));
  }
  const line = (d) => el("p", { class: "devline" }, el("b", { text: deviceName(d) }), el("small", { text: d.kind === "host" ? "Lists its parts, sensors and firmware tables." : d.why_protected ? capital(d.why_protected) + (d.kind === "block" ? ". Its health can still be checked." : ".") : (CAN[d.kind] || ["", ""])[1] }));

  function draw() {
    const real = hw.bridges.filter((b) => !isTest(b)), test = hw.bridges.filter(isTest), own = (d) => d.protected || d.kind === "host";
    fill(sub, real.length ? real.map((b) => el("p", {}, dot(b.error ? "bad" : ""), ` ${capital(b.name)} ${b.error ? "is switched off or can’t be reached" : "is connected"}. `, link("Change", () => computerDialog(b, changed))))
      : el("p", { text: test.length ? "Only pretend devices for testing are connected." : "Plug adapters, drives or phones into any computer near you. RE Bench reaches them over your own network." }));
    const cards = real.filter((b) => !b.error).flatMap((b) => b.devices.filter((d) => !own(d)).map((d) => card(d, b, real.length > 1)));
    fill(devs, cards);
    fill(folds, !cards.length && real.some((b) => !b.error) ? el("p", { class: "card nothing soft", text: "Nothing is plugged in right now. Plug something in, then look again." }) : null,
      real.filter((b) => !b.error).map((b) => { const mine = b.devices.filter(own); return mine.length ? foldCard(null, `Part of ${capital(b.name)} itself`, `${plural(mine.length, "device")}, usually best left alone`, mine.map(line)) : null; }),
      test.map((b) => foldCard(null, `${capital(b.name)}, pretend devices`, "for testing", b.error ? el("p", { class: "bad", text: b.error }) : el("div", { class: "devs" }, b.devices.filter((d) => !own(d)).map((d) => card(d, b))), el("p", {}, link("Change this one", () => computerDialog(b, changed))))));
    if (!adder.firstChild || !hw.configured) fill(adder, addComputer());
  }
  function changed(now) { hwAsked = Promise.resolve(now); hwAt = Date.now(); hw = now; if (!left(seq)) draw(); }
  async function look(fresh) {
    again.disabled = true;
    if (!hw) fill(sub, "Looking for what’s plugged in…");
    try {
      const busy = (await api("GET", "/api/host")).busy, lists = await Promise.all(busy.map((b) => api("GET", `/api/projects/${b.project_id}/hardware`).catch(() => ({ allowed: [] }))));
      using = new Map(busy.flatMap((b, i) => lists[i].allowed.map((d) => [d.id, b])));
      hw = await hardware(fresh);
      if (!left(seq)) draw();
    } catch (e) { if (!left(seq)) fill(sub, el("span", { class: "bad", text: e.message })); }
    again.disabled = false;
    if (fresh && !left(seq)) { loadLog(); vm.look(); }
  }

  function addComputer() {
    const name = textIn({ placeholder: "for example thinkpad", maxlength: 24 }), url = textIn({ type: "url", placeholder: "http://100.x.y.z:8765" }), token = textIn({ type: "password", autocomplete: "new-password", placeholder: "the long code it showed" });
    const msg = el("p", { class: "fine", role: "status" }), go = el("button", { class: "btn small main", text: "Add it" }), code = (text) => el("code", { text });
    const node = foldCard("plus", hw.configured ? "Add another computer with hardware" : "Add a computer with hardware", "", el("div", { class: "how" },
      el("p", {}, "1. Copy the ", code("bridge"), " folder of the RE Bench repository to that computer."),
      el("p", {}, "2. Run the installer there. On Linux:"), codeBox("cd bridge && sudo sh install.sh"),
      el("p", {}, "On Windows, in PowerShell as administrator:"), codeBox("powershell -ExecutionPolicy Bypass -File bridge\\windows\\setup.ps1"),
      el("p", {}, "3. It shows an address and a token. Fill them in here, with a short name for the computer.")),
      el("form", { class: "fields", onsubmit: async (e) => {
        e.preventDefault();
        const n = name.value.trim().toLowerCase();
        if (!n) { msg.textContent = "Give it a name first."; return; }
        go.disabled = true; msg.className = "fine"; msg.textContent = "Connecting…";
        try {
          const now = await api("PUT", `/api/hardware/bridges/${encodeURIComponent(n)}`, { url: url.value, token: token.value || null }), b = now.bridges.find((x) => x.name === n);
          changed(now);
          if (b && b.error) { msg.className = "fine bad"; msg.textContent = `Saved, but it can’t be reached: ${b.error}`; }
          else { toast(`${capital(n)} is connected.`); fill(adder, addComputer()); }
        } catch (err) { msg.className = "fine bad"; msg.textContent = err.message; }
        go.disabled = false;
      } }, field("Name", name), field("Address", url), field("Token", token), go, msg),
      el("p", { class: "fine" }, "On Windows, run ", code("bridge\\windows\\rebench-usb.ps1"), " each time you plug something in. It hands over the device you pick."));
    if (!hw.configured) node.open = true;
    return node;
  }

  async function loadLog() {
    let a, all = false;
    try { a = await api("GET", "/api/hardware/audit"); } catch { return; }
    if (left(seq)) return;
    const row = (x) => el("details", { class: "log" }, el("summary", {}, el("b", { text: x.say }), el("span", { class: "soft", text: words(x.project, x.how) }), el("span", { class: "t", text: ago(x.at) })),
      el("div", { class: "in" }, el("p", { class: "mono fine", text: x.exact }), el("p", { class: "fine" }, fullTime(x.at) + ". ", x.project && el("a", { class: "link", href: `#/p/${x.project_id}/r/${x.run_id}`, text: "Open that run" }))));
    const list = el("div", { class: "card" }), draw = () => fill(list, a.history.slice(0, all ? 200 : 6).map(row), !all && a.history.length > 6 && el("div", { class: "log" }, link(`Show all ${a.history.length}`, () => { all = true; draw(); })));
    draw();
    const own = a.bridge || [];
    fill(log, a.history.length ? [el("h2", { class: "h2 over", text: "What it has done" }), list] : null,
      own.length ? foldCard(null, "The log on the computer itself", "kept there, so the model can’t change it", el("div", { class: "rawlog mono", tabindex: 0 }, own.map((x) => el("p", { class: x.error ? "bad" : "", text: x.error ? `${x.bridge}: ${x.error}` : [x.bridge, x.time, x.event, x.op, x.device, x.status, x.job, (x.message || "").slice(0, 120)].filter(Boolean).join("  ") })))) : null);
  }
  loadLog(); vm.look();
  onBench = vm.look;       // every few seconds
  await look();
}

// ------------------------------------------------------------------ memory
async function renderMemory() {
  const seq = routeSeq;
  let m = await api("GET", "/api/memory");
  if (left(seq)) return;
  let shown = "all", text = "";
  const away = new Set(), set = (n) => { m = n; draw(); };
  const learn = sw(m.enabled, "Learn from every run", async (v) => { set(await api("PUT", "/api/memory/settings", { enabled: v })); });
  const find = textIn({ type: "search", placeholder: "Search the notes", "aria-label": "Search the notes", oninput: () => { text = find.value.trim().toLowerCase(); draw(); } });
  const pills = el("div", { class: "chips" }), list = el("div", { class: "notes" }), foot = el("p", { class: "fine" });

  const all = () => [...m.general.map((n) => ({ ...n, every: true })), ...m.projects.flatMap((p) => p.notes.map((n) => ({ ...n, from: p.name, from_project: p.id })))]
    .filter((n) => !away.has(n.id)).sort((a, b) => b.updated - a.updated);
  function noteDialog(n) {
    const box = el("textarea", { class: "find area", rows: 5, value: n ? n.text : "", placeholder: "Something it should always know, for example how your workshop is set up" });
    const where = el("select", { class: "sel" }, el("option", { value: "", text: "Every project" })), msg = el("p", { class: "fine bad", role: "status" });
    if (!n) api("GET", "/api/projects").then((ps) => add(where, ps.filter((p) => !isBench(p)).map((p) => el("option", { value: p.id, text: "Only " + p.name }))), () => {});
    const d = openDialog("ask-box", n ? "Change this note" : "Add a note", el("form", { onsubmit: async (e) => {
      e.preventDefault();
      if (!box.value.trim()) { msg.textContent = "Type the note first."; return; }
      try { set(n ? await api("PUT", `/api/memory/${n.id}`, { text: box.value }) : await api("POST", "/api/memory", { text: box.value, project_id: where.value ? +where.value : null })); d.close(); toast("Saved."); }
      catch (err) { msg.textContent = err.message; }
    } }, el("h2", { class: "h2", text: n ? "Change this note" : "Add a note" }), el("label", {}, el("span", { class: "vh", text: "Note" }), box), !n && field("Use it for", where), msg,
      el("div", { class: "acts" }, btn("Cancel", () => d.close()), el("button", { class: "btn main", text: "Save" }))));
    box.focus();
  }
  function draw() {
    learn.show(m.enabled);
    const notes = all(), kinds = { all: ["All", () => true], every: ["For every project", (n) => n.every], one: ["For one project", (n) => !n.every] };
    fill(pills, Object.entries(kinds).map(([k, [t, f]]) => el("button", { type: "button", class: "pill" + (shown === k ? " on" : ""), "aria-pressed": String(shown === k), onclick: () => { shown = k; draw(); } }, t, " ", el("span", { class: "n", text: notes.filter(f).length }))));
    find.hidden = notes.length < 12 && !text;
    const rows = notes.filter((n) => kinds[shown][1](n) && (!text || (n.text + " " + (n.from || "")).toLowerCase().includes(text)));
    list.classList.toggle("off", !m.enabled);
    fill(list, rows.length ? rows.map((n) => el("article", { class: "card note" }, el("p", { text: n.text }), el("div", { class: "foot" },
      el("span", { class: "grow" }, n.every ? (n.author === "user" ? "You wrote this" : n.from ? ["Learned from ", el("a", { class: "link", href: `#/p/${n.from_project}`, text: n.from })] : "Learned in an earlier run") : ["Only ", el("a", { class: "link", href: `#/p/${n.from_project}`, text: n.from })],
        ", ", n.uses ? (n.uses === 1 ? "used once" : `used ${n.uses} times`) : "not used yet"),
      iconb("pen", "Change this note", () => noteDialog(n)), iconb("trash", "Delete this note", () => {
        away.add(n.id); draw();
        undoable("Note deleted.", () => { away.delete(n.id); if (!left(seq)) draw(); }, async () => { const now = await api("DELETE", `/api/memory/${n.id}`); if (!left(seq)) set(now); });
      })))) : el("p", { class: "soft nothing", text: text ? "Nothing matches." : "No notes yet. It writes them down as it learns." }));
    foot.textContent = m.indexed ? `Next to these notes, it can search the ${m.indexed} answers, findings and questions from earlier runs.` : "";
  }
  draw();
  show(el("div", { class: "page mid" }, el("div", { class: "headrow" }, el("h1", { class: "ptitle grow", text: "What it has learned" }), btn("Add a note", () => noteDialog(), { cls: "small", icon: "plus" })),
    el("div", { class: "card alone" }, setrow("Learn from every run", "It reads the notes that fit before it starts, and adds to them when it finishes. A wrong note would mislead it, so fix or delete those.", learn)),
    el("div", { class: "tools" }, pills, el("span", { class: "grow" }), find), list, foot));
}
