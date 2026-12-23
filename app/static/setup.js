// Setup: alerts, how the server is doing, the tools it works with, tools you added, and servers that bring more.
"use strict";

// What each built-in tool does, in one line. A tool that is missing here still shows up, with the server's words.
const TOOLS = [
  ["Files and text", "open, search and compare", { list_files: "Lists every file in the project", file_info: "Says what a file is and how it’s protected", read_file: "Opens a text file", pdf_text: "Turns a PDF into text",
    strings: "Pulls readable text out of any file", hexdump: "Shows the raw bytes", search: "Finds text or bytes across all files", metadata: "Reads photo, PDF and Office details", diff: "Compares two files" }],
  ["Programs", "take code apart", { r2: "Looks around inside a program", decompile: "Turns machine code into readable C", decompile_managed: "The same for Android, Java, .NET and Python", read_symbol: "Reads one named value out of a program",
    gdb: "Runs a program step by step", xrefs: "Shows what uses what", annotate: "Saves the names it has worked out", capa: "Lists what a program can do", floss: "Recovers hidden text", goresym: "Gets the names back in Go programs", demangle: "Makes C++ and Rust names readable" }],
  ["Firmware and disks", "unpack and recover", { binwalk_scan: "Finds files hidden inside firmware", extract: "Unpacks archives, firmware and apps", entropy: "Shows which parts are packed or encrypted", find_crypto: "Spots known encryption tables",
    disk: "Searches disk images, deleted files too", svd: "Names a chip’s registers", yara: "Checks files against rules" }],
  ["Signals and network", "read recordings", { pcap: "Reads network captures", sigrok: "Decodes logic analyzer recordings" }],
  ["Hardware", "use what’s plugged in", { hw_devices: "Lists what’s plugged in", hw_read: "Reads from a device", hw_write: "Changes a device, after your OK", hw_job: "Follows long copies" }],
  ["Virtual machine", "try things in a complete computer", { vm_run: "Runs commands in it, after your OK", vm_copy: "Copies files in and out", vm_screen: "Looks at its screen, clicks and types", vm_reset: "Puts it back to its start, only in projects where it’s put back by itself" }],
  ["Building and running", "write code and test it", { python: "Runs Python scripts it writes", run: "Runs a program, sealed off", write_file: "Makes a file for you", edit_file: "Changes part of a file", manage_file: "Deletes, renames and copies files", deps_fetch: "Gets libraries for an app",
    app_test: "Runs an app’s tests", app_gui: "Tries a desktop app on a screen", browser_test: "Tries a web page, at phone size too" }],
  ["Web", "look things up", { web_search: "Searches the web", web_read: "Reads a page or PDF" }],
  ["Notes and memory", "keep track of the work", { record_finding: "Adds a finding to your report", recall: "Searches earlier work", remember: "Keeps a note for next time", get_output: "Reads more of a long result", tool_catalog: "Lists the tools it could load", load_tools: "Loads more tools" }],
];
const ADD_KINDS = { pip: ["Python package", "for example numpy", "A package from pypi.org. It can use it in the scripts it writes. If the package has its own command, that becomes a tool too."],
  apt: ["Linux program", "for example ssdeep", "A package from Ubuntu. Its programs become a tool."],
  file: ["Your own file", "", "A Linux program, a script, or a .zip or .tar with one inside. Only add files you trust."] };
const ADD_WHEN = { any: "Any project", native: "Programs", managed: "Apps (Android, Java, .NET, Python)", firmware: "Firmware", captures: "Network and signal recordings", forensics: "Disks", hardware: "Connected hardware" };
const cardHead = (icon, title, ...right) => el("div", { class: "cardhead" }, ic(icon, "cu"), el("h2", { class: "h2 grow", text: title }), ...right);
const working = async (button, msg, job) => {      // runs job() with the button off; a problem shows up in msg
  button.disabled = true; msg.className = "fine"; msg.textContent = "Working…";
  try { msg.textContent = (await job()) || ""; } catch (e) { msg.className = "fine bad"; msg.textContent = e.message; }
  button.disabled = false;
};

// ------------------------------------------------------------------ alerts
function alertsCard(s) {
  const card = el("section", { class: "card block" }), flip = (key, title, small) => setrow(title, small, sw(s[key], title, async (v) => { s = await api("PUT", "/api/alerts", { [key]: v }); }));
  function draw() {
    const on = s.configured, test = btn("Send a test", async () => {
      test.disabled = true;
      try { s = await api("POST", "/api/alerts/test"); toast("Sent. Look at Discord on your phone and PC."); } catch (e) { toast(e.message); s = await api("GET", "/api/alerts").catch(() => s); }
      draw();
    }, { cls: "small" });
    fill(card, cardHead("bell", "Alerts", el("span", { class: "tag" }, dot(s.problem ? "bad" : on ? "" : "none"), s.problem ? "Not working" : on ? "Discord connected" : "Off")),
      s.problem && el("p", { class: "bad inset", text: s.problem }),
      on ? [flip("approval", "It needs your OK", "You have 30 minutes to answer, so keep this one on."), flip("done", "A run finishes"), flip("failed", "A run fails"), flip("server", "The server has a problem", "Its memory or disk is nearly full, or Ollama’s limits changed."), flip("hide_names", "Hide project names", "Messages just say “A project”.")]
        : el("p", { class: "soft inset", text: "Get a Discord message on your phone and PC when a run finishes or needs you, or when the server has a problem. It only says which project and what happened, never your questions, answers or files." }),
      el("div", { class: "setrow wrap" }, on ? [test, btn("Change the link", linkDialog, { cls: "small quiet" })] : btn("Connect Discord", linkDialog, { cls: "small main" }), el("span", { class: "grow" }), on && s.last_sent && el("span", { class: "soft small", text: "Last one " + ago(s.last_sent) })));
  }
  function linkDialog() {
    const hook = textIn({ type: "password", autocomplete: "new-password", placeholder: s.configured ? "Saved. Paste a new one to replace it." : "https://discord.com/api/webhooks/…" }), addr = textIn({ value: s.link || location.origin, placeholder: location.origin });
    const msg = el("p", { class: "fine", role: "status" }), go = el("button", { class: "btn main", text: s.configured ? "Save" : "Connect and test" });
    const d = openDialog("ask-box", "Discord", el("form", { onsubmit: (e) => { e.preventDefault(); working(go, msg, async () => {
      if (!s.configured && !hook.value.trim()) throw new Error("Paste the link from Discord first.");
      s = await api("PUT", "/api/alerts", { webhook: hook.value || null, link: addr.value });
      if (hook.value) s = await api("POST", "/api/alerts/test");
      toast(hook.value ? "Connected, and a test is on its way." : "Saved."); draw(); d.close();
    }); } }, el("h2", { class: "h2", text: "Discord" }),
      el("ol", { class: "how" }, el("li", { text: "In Discord, make a server just for you, with a channel for these messages." }), el("li", { text: "Open the channel’s settings, then Integrations, Webhooks, New Webhook." }), el("li", { text: "Press Copy Webhook URL, and paste it here." })),
      field("Link from Discord", hook, "Treat it like a password: whoever has it can post in that channel. It stays on your server and is never shown again."),
      field("Address of RE Bench", addr, "Tapping a message opens this. Away from home it works while Tailscale is on."), msg,
      el("div", { class: "acts" }, s.configured && btn("Disconnect", async () => {
        if (!await sure("Stop sending alerts?", "The saved link is deleted. You can connect again later.", "Disconnect")) return;
        working(go, msg, async () => { s = await api("DELETE", "/api/alerts"); draw(); d.close(); });
      }, { cls: "danger first" }), btn("Cancel", () => d.close()), go)));
  }
  draw();
  return card;
}

// ------------------------------------------------------------------ the server: what RE Bench finds when it looks after itself
function serverCard(s) {
  const list = el("div"), tag = el("span", { class: "tag" });
  function draw() {
    const bad = s.checks.filter((c) => c.state === "bad").length;
    fill(tag, dot(bad ? "bad" : ""), bad ? plural(bad, "problem") : "All fine");
    fill(list, s.checks.map((c) => el("div", { class: "setrow checkrow" }, dot(c.state === "bad" ? "bad" : c.state === "ok" ? "" : "none"),
      el("span", { class: "grow" }, el("b", { text: c.name }), el("small", { class: c.state === "bad" ? "bad" : "", text: c.text }), c.help && el("small", {}, "What helps: ", inline(c.help))))));
  }
  const timer = setInterval(async () => { try { s = await api("GET", "/api/server"); draw(); } catch {} }, 20000);
  cleanup.push(() => clearInterval(timer));
  draw();
  return el("section", { class: "card block" }, cardHead("chip", "The server", tag), list);
}

// ------------------------------------------------------------------ tools
function toolsCard(t, sub) {
  let added = [], timer = null;
  const checkB = btn("Check all", () => check(), { cls: "small quiet" }), mineIn = el("div"), mineN = el("span", { class: "soft" });
  const result = (key) => (t.results || {})[key];
  const plain = Object.assign({}, ...TOOLS.map((g) => g[2])), groups = [...TOOLS.map(([name, what, list]) => [name, what, t.tools.filter((x) => list[x.name])]), ["More", "", t.tools.filter((x) => !plain[x.name])]].filter((g) => g[2].length);
  const fold = (title, what, n, inside) => el("details", { class: "fold line" }, el("summary", {}, el("span", { class: "grow" }, title, " ", what && el("span", { class: "soft", text: what })), n, ic("chev", "s chev")), inside);
  const bodies = groups.map(() => [el("span", { class: "soft" }), el("div", { class: "in tgrid" })]);
  const mine = fold("Added by you", "", mineN, el("div", { class: "in" }, mineIn));

  function toolDialog(x) {
    const r = result(x.name);
    openDialog("ask-box", x.name, el("div", { class: "dhead2" }, el("h2", { class: "h2 grow mono", text: x.name }), closeX()), el("p", { text: (plain[x.name] || x.summary).replace(/\.?$/, ".") }),
      r && el("p", { class: r.ok ? "soft" : "bad", text: (r.ok ? "Works. " : "Problem: ") + (r.detail || "").replace(/^Picked up \w*JAVA\w*: .*$/, "") }),
      x.engine && el("p", { class: "soft", text: `Uses ${x.engine}.` }), Object.entries(x.engine_help || {}).map(([name, what]) => el("p", { class: "fine" }, el("b", { text: name + ". " }), what)),
      el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), "What the model is told"), el("p", { class: "soft", text: x.description }), x.params.length ? el("p", { class: "fine" }, "It can set: ", el("span", { class: "mono", text: x.params.join(", ") })) : null));
  }
  function draw() {
    const res = Object.values(t.results || {}), bad = res.filter((r) => !r.ok).length;
    fill(sub, !t.sandbox_alive ? el("span", { class: "bad", text: "The sandbox is down, so tools can’t run." }) : t.error ? el("span", { class: "bad", text: "The check failed: " + t.error })
      : t.checked ? [bad ? el("span", { class: "bad", text: `${plural(bad, "tool")} ${bad === 1 ? "has" : "have"} a problem.` }) : "Every tool works.", ` Checked ${ago(t.checked)}.`] : "The tools haven’t been checked since the last restart.");
    groups.forEach(([, , list], i) => {
      const wrong = list.filter((x) => result(x.name) && !result(x.name).ok).length;
      fill(bodies[i][0], wrong ? el("span", { class: "bad", text: `${plural(wrong, "problem")}` }) : list.length);
      fill(bodies[i][1], list.map((x) => { const r = result(x.name); return el("button", { type: "button", class: "tool" + (r && !r.ok ? " bad" : ""), onclick: () => toolDialog(x) }, el("span", { class: "mono", text: x.name }), el("span", { class: "soft", text: r && !r.ok ? "Not working right now" : plain[x.name] || x.summary })); }));
    });
    drawAdded();
  }
  async function check() {
    checkB.disabled = true; checkB.lastChild.textContent = "Checking…"; fill(sub, "Trying out every tool. This waits for a run that is using one.");
    try { t = await api("POST", "/api/tools/check"); } catch (e) { t.error = e.message; }
    checkB.disabled = false; checkB.lastChild.textContent = "Check all";
    if (sub.isConnected) draw();
  }

  // ---- tools you added
  function drawAdded() {
    mineN.textContent = added.length || "none yet";
    fill(mineIn, added.length ? added.map((r) => {
      const busy = r.status === "installing", bad = r.status === "failed", c = r.enabled && result("addon-" + r.id), broken = c && !c.ok;
      const state = busy ? r.detail + "…" : bad ? "Couldn’t be added. " + r.detail : broken ? "Not working: " + c.detail : (r.enabled ? "" : "Off. ") + (r.about || "Ready to use.");
      return el("div", { class: "frow" }, dot(busy ? "work" : bad || broken ? "bad" : r.enabled ? "" : "none"), el("span", { class: "grow" }, el("b", { text: r.package + (r.version ? " " + r.version : "") }), el("small", { class: bad || broken ? "bad" : "", text: state })),
        bad ? btn("Dismiss", () => change("DELETE", r.id), { cls: "small quiet" }) : !busy && btn("Change", () => addedDialog(r), { cls: "small quiet" }));
    }) : el("p", { class: "soft", text: "Nothing yet. Add a Python package, a Linux program or a file of your own, and it can use it from the next run on." }));
    clearTimeout(timer);
    if (added.some((r) => r.status === "installing")) timer = setTimeout(async () => { if (mine.isConnected) { try { added = await api("GET", "/api/addons"); } catch {} drawAdded(); } }, 1500);
  }
  async function change(method, id, body) { try { added = await api(method, `/api/addons/${id}`, body); drawAdded(); return true; } catch (e) { toast(e.message); return false; } }
  const whenSel = (v) => { const s = el("select", { class: "sel" }, Object.entries(ADD_WHEN).map(([k, x]) => el("option", { value: k, text: x }))); s.value = v; return s; };
  function addedDialog(r) {
    const about = el("textarea", { class: "find area", rows: 2, maxlength: 400, value: r.about }), when = whenSel(r.use_when);
    const how = words(r.tool && `as the tool ${r.tool}`, r.modules.length && `in scripts with import ${r.modules[0]}`), more = r.programs.length > 1 ? ` It has ${r.programs.length} programs: ${r.programs.slice(0, 12).join(", ")}${r.programs.length > 12 ? "…" : ""}.` : "";
    const d = openDialog("ask-box", r.package, el("form", { onsubmit: async (e) => { e.preventDefault(); if (await change("PATCH", r.id, { about: about.value, when: when.value })) { d.close(); toast("Saved."); } } },
      el("h2", { class: "h2", text: r.package }), el("p", { class: "soft", text: `${how ? `It uses this ${how}.` : ""}${more} It takes up ${size(r.size)}.` }), r.detail && el("p", { class: "fine", text: "First test: " + r.detail }),
      field("What is it for?", about, "This tells the model when to use it."), field("Offer it for", when),
      el("div", { class: "acts" }, btn("Remove", async () => { if (await sure(`Remove ${r.package}?`, "It can’t be used any more. You can add it again later.", "Remove") && await change("DELETE", r.id)) d.close(); }, { cls: "danger first" }),
        btn(r.enabled ? "Turn off" : "Turn on", async () => { if (await change("PATCH", r.id, { enabled: !r.enabled })) d.close(); }), el("button", { class: "btn main", text: "Save" }))));
  }
  function addDialog() {
    let kind = "pip";
    const pkg = textIn({}), file = el("input", { type: "file", class: "filein" }), about = textIn({ maxlength: 400, autocapitalize: "sentences", placeholder: "for example: compares files, to spot near-copies" }), when = whenSel("any");
    const hint = el("p", { class: "soft" }), msg = el("p", { class: "fine", role: "status" }), go = el("button", { class: "btn main", text: "Add it" }), pkgF = field("Name", pkg), fileF = field("File", file);
    const seg = el("div", { class: "seg", role: "group", "aria-label": "Kind of tool" }, Object.entries(ADD_KINDS).map(([k, v]) => el("button", { type: "button", class: "segb", "data-k": k, text: v[0], onclick: () => { kind = k; pick(); } })));
    const pick = () => { for (const b of seg.children) { b.classList.toggle("on", b.dataset.k === kind); b.setAttribute("aria-pressed", String(b.dataset.k === kind)); } pkgF.hidden = kind === "file"; fileF.hidden = kind !== "file"; pkg.placeholder = ADD_KINDS[kind][1]; hint.textContent = ADD_KINDS[kind][2]; msg.textContent = ""; };
    const d = openDialog("ask-box", "Add a tool", el("form", { onsubmit: (e) => { e.preventDefault(); working(go, msg, async () => {
      if (kind === "file" ? !file.files.length : !pkg.value.trim()) throw new Error(kind === "file" ? "Choose a file first." : "Type the name first.");
      if (kind === "file") added = await sendFile("/api/addons/file", file.files[0], (x) => { msg.textContent = `Uploading, ${Math.round(100 * x)}%`; }, { about: about.value, when: when.value });
      else added = await api("POST", "/api/addons", { kind, package: pkg.value, about: about.value, when: when.value });
      mine.open = true; drawAdded(); d.close(); toast("Adding it. You can leave this page.");
    }); } }, el("h2", { class: "h2", text: "Add a tool" }), seg, hint, pkgF, fileF, field("What is it for?", about, "This tells the model when to use it."), field("Offer it for", when), msg,
      el("div", { class: "acts" }, btn("Cancel", () => d.close()), go)));
    pick(); pkg.focus();
  }

  api("GET", "/api/addons").then((r) => { added = r; drawAdded(); }, () => {});
  draw();
  if (!t.checked) (bench ? Promise.resolve(bench) : api("GET", "/api/host")).then((h) => { if (!h.busy.length) check(); }, () => {});     // never while a run works
  return el("section", { class: "card block" }, cardHead("sliders", "Tools", checkB, btn("Add a tool", addDialog, { cls: "small", icon: "plus" })), mine, groups.map(([name, what], i) => fold(name, what, bodies[i][0], bodies[i][1])));
}

// ------------------------------------------------------------------ MCP servers. Everything a server says about itself or its tools is untrusted text.
function serversCard() {
  const list = el("div");
  let rows = [];
  const act = async (method, path, body) => { rows = await api(method, "/api/mcp" + path, body); draw(); };
  function draw() {
    fill(list, rows.length ? rows.map((r) => { const on = r.tools.filter((x) => x.on).length; return el("div", { class: "setrow" }, el("span", { class: "grow" }, el("b", { text: r.name }), el("small", { class: r.error ? "bad" : "", text: r.error || (!r.enabled ? "Turned off."
      : !r.tools.length ? "Connected, but it has no tools." : !on ? "Connected. Open it and tick the tools you want." : `${plural(on, "tool")} on. ` + (r.projects ? `Used in ${plural(r.projects, "project")}.` : "Off in every project until you turn it on there, under Settings.")) })),
      el("span", { class: "tag pc" }, dot(r.error ? "bad" : r.enabled ? "" : "none"), r.error ? "Not working" : r.enabled ? "Connected" : "Off"), btn("Open", () => serverDialog(r.id), { cls: "small quiet" })); })
      : el("p", { class: "soft inset", text: "None yet. A server gives it tools from another program or service, for example your notes." }));
  }
  function serverDialog(id) {
    const body = el("div", { class: "pbody" }), msg = el("p", { class: "fine", role: "status" }), find = textIn({ type: "search", placeholder: "Find a tool", "aria-label": "Find a tool", oninput: () => drawTools() }), tools = el("div", { class: "mtools" });
    const get = () => rows.find((r) => r.id === id), title = el("h2", { class: "h2 grow" });
    const d = openDialog("dlg wide", "Server", el("div", { class: "cardhead" }, title, closeX()), body);
    const go = (method, path, sent) => async (e) => { await working(e.currentTarget || e, msg, () => act(method, `/${id}${path}`, sent)); if (get()) redraw(); else d.close(); };
    const set = async (tool, what) => { try { await act("PATCH", `/${id}`, { tools: { [tool]: what } }); } catch (e) { toast(e.message); } drawTools(); drawNote(); };
    const note = el("p", { class: "fine" });
    const drawNote = () => { const on = get().tools.filter((x) => x.on).length; note.className = "fine" + (on > 15 ? " bad" : ""); note.textContent = on > 15 ? `${on} tools are on. More than about 15 can confuse a local model.` : "Turn on only what you need: a long list makes it pick worse."; };
    function drawTools() {
      const q = find.value.toLowerCase(), top = tools.scrollTop;
      fill(tools, get().tools.filter((x) => (x.name + " " + x.about).toLowerCase().includes(q)).map((x) => el("div", { class: "mtool" },
        el("button", { type: "button", class: "prow", role: "checkbox", "aria-checked": String(x.on), onclick: () => set(x.name, { on: !x.on }) }, box(x.on), el("span", { class: "grow" }, el("b", { class: "mono", text: x.name }), x.title && x.title !== x.name && el("span", { class: "soft", text: " " + x.title }),
          x.changed && el("small", { class: "bad", text: "The server changed this tool. Check it, then turn it on again." }), el("small", { text: x.about || "No description." }))),
        x.on && el("label", { class: "askfirst" }, el("input", { type: "checkbox", checked: x.ask, onchange: async (e) => {
          if (!e.target.checked && !x.read_only && !await sure(`Let it use ${x.name} without asking?`, "The server doesn’t say that this tool only reads, so it may change or send things.", "Don’t ask me")) { e.target.checked = true; return; }
          set(x.name, { ask: e.target.checked });
        } }), " Ask me first"))));
      tools.scrollTop = top;
    }
    function redraw() {
      const r = get(), name = textIn({ value: r.name }), url = textIn({ type: "url", placeholder: r.address }), token = textIn({ type: "password", autocomplete: "new-password", placeholder: r.has_token ? "Saved. Type a new one to replace it." : "None" });
      title.textContent = r.name; find.hidden = r.tools.length < 9;
      fill(body, r.error && el("p", { class: "bad", text: r.error }), r.tools.length ? [note, find, tools] : el("p", { class: "soft", text: "It has no tools." }),
        el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), "Name, address and token"), el("p", { class: "fine mono wraps", text: r.address }),
          el("form", { class: "fields", onsubmit: (e) => { e.preventDefault(); go("PATCH", "", { name: name.value, url: url.value || null, token: token.value || null })(e.target.querySelector(".btn")); } }, field("Name", name), field("New address", url), field("Token", token), el("button", { class: "btn small", text: "Save" }))),
        msg, el("div", { class: "under" }, btn("Check again", go("POST", "/refresh"), { cls: "small" }), btn(r.enabled ? "Turn off" : "Turn on", go("PATCH", "", { enabled: !r.enabled }), { cls: "small" }),
          btn("Remove", async (e) => { const b = e.currentTarget; if (await sure(`Remove ${r.name}?`, "Its saved token is deleted, and projects can no longer use it.", "Remove")) go("DELETE", "")(b); }, { cls: "small danger" })));
      if (r.tools.length) { drawNote(); drawTools(); }
    }
    redraw();
  }
  function addDialog() {
    let mode = "one";
    const name = textIn({ placeholder: "for example notes" }), url = textIn({ type: "url", placeholder: "https://example.com/mcp" }), token = textIn({ type: "password", autocomplete: "new-password", placeholder: "only if it needs one" });
    const cfg = el("textarea", { class: "find area mono", rows: 7, spellcheck: "false", "aria-label": "Config", placeholder: '{\n  "mcpServers": {\n    "name": { "url": "https://example.com/mcp" }\n  }\n}' }), one = el("div", {}, field("Name", name), field("Address", url), field("Token", token));
    const msg = el("p", { class: "fine", role: "status" }), go = el("button", { class: "btn main", text: "Connect" });
    const seg = el("div", { class: "seg", role: "group", "aria-label": "How to add it" }, [["one", "Address"], ["json", "Paste a config"]].map(([k, text]) => el("button", { type: "button", class: "segb", "data-k": k, text, onclick: () => { mode = k; pick(); } })));
    const pick = () => { for (const b of seg.children) { b.classList.toggle("on", b.dataset.k === mode); b.setAttribute("aria-pressed", String(b.dataset.k === mode)); } one.hidden = mode !== "one"; cfg.hidden = mode === "one"; };
    const d = openDialog("ask-box", "Connect a server", el("form", { onsubmit: (e) => { e.preventDefault(); working(go, msg, async () => {
      const had = new Set(rows.map((r) => r.id));
      if (mode === "one") await act("POST", "", { name: name.value, url: url.value, token: token.value || null });
      else {
        const r = await api("POST", "/api/mcp/import", { config: cfg.value });
        rows = r.servers; draw();
        if (r.skipped.length) throw new Error("Not added: " + r.skipped.join(". "));
      }
      const fresh = rows.find((r) => !had.has(r.id));
      d.close(); toast("Connected.");
      if (fresh) serverDialog(fresh.id);
    }); } }, el("h2", { class: "h2", text: "Connect a server" }), seg, one, cfg, el("p", { class: "fine", text: "It needs a web address, on the internet, your network or Tailscale. Servers that are started with a command don’t work yet. Tokens stay on your server." }), msg,
      el("div", { class: "acts" }, btn("Cancel", () => d.close()), go)));
    pick(); name.focus();
  }
  api("GET", "/api/mcp").then((r) => { rows = r; draw(); }, (e) => fill(list, el("p", { class: "bad inset", text: e.message })));
  return el("section", { class: "card block" }, cardHead("plug", "Connected servers (MCP)", btn("Connect one", addDialog, { cls: "small", icon: "plus" })), list);
}

async function renderSetup() {
  const seq = routeSeq, [alerts, tools, server] = await Promise.all([api("GET", "/api/alerts"), api("GET", "/api/tools"), api("GET", "/api/server")]);
  if (left(seq)) return;
  const sub = el("p", { class: "soft psub" }), top = [alertsCard(alerts), serverCard(server)];
  if (server.checks.some((c) => c.state === "bad")) top.reverse();      // a problem comes first
  show(el("div", { class: "page mid" }, el("h1", { class: "ptitle", text: "Setup" }), sub, top, toolsCard(tools, sub), serversCard()));
}

poll(); route();
