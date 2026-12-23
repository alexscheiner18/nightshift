// Virtual machines of this server: their cards on the Hardware page, and what a project may do with one.
"use strict";

const VM_NET = { off: ["No network", "Nothing that runs in it can reach anything."],
  internet: ["Internet only", "It can look things up and download, but can’t reach your home network."],
  open: ["Its normal network", "It reaches whatever it normally does, the other devices in your home too."] };
const VM_AFTER = { keep: ["Leave it, I decide", "You go in, look at what it did, and put it back or keep it."],
  back: ["Put it back by itself", "Ten minutes after a run, everything it did in it is undone."] };
const VM_LESS = { off: "It has no network, the way the last run had it.", internet: "It can’t reach your home network, the way the last run had it." };
const clockTime = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

/* The machines RE Bench may use. An answer is kept for 10 seconds. */
let vmAsked = null, vmAt = 0;
function machines(again) {
  if (again || !vmAsked || Date.now() - vmAt > 10000) {
    vmAt = Date.now();
    vmAsked = api("GET", "/api/vm").catch((e) => { vmAsked = null; throw e; });
  }
  return vmAsked;
}
const VM_WAKE = { off: "Turn it on", crashed: "Turn it on", paused: "Let it go on", asleep: "Wake it up" };
const vmDo = (name, op, body = {}) => api("POST", `/api/vm/${encodeURIComponent(name)}/${op}`, body);
const vmAbout = (v) => words(v.os, plural(v.cpus, "processor"), `${Math.max(1, Math.round(v.memory_mb / 1024))} GB of memory`);

/* Why a machine is on, and who it is for. */
const vmWho = (u) => (u.project ? `“${u.project}”` : "a deleted project");
const vmBack = (u) => u.after === "back" && !u.looked;      // is it put back by itself? Not once you went in
const vmFree = (u) => !u || (u.state === "ready" && !vmBack(u));      // nothing works in it and nothing waits: it's yours
function vmUse(u) {
  const who = vmWho(u), over = u.state === "ending" || (u.state === "ready" && u.until && u.until * 1000 < Date.now());
  if (u.state === "stuck") return `${vmBack(u) ? "It could not be put back" : "Something went wrong"} after ${who}: ${u.note}.`;
  if (over) return vmBack(u) ? "It is being put back." : u.was_on ? "It is being handed back to you." : "It is being turned off.";
  if (u.state === "ready") return u.looked ? `Still on after ${who}, until you turn it off.` : u.was_on && !vmBack(u) ? `Still on after ${who}, with everything that runs in it. It was on before, so it stays on.` : `Kept on after ${who} until ${clockTime(u.until)}, ${vmBack(u) ? "in case you ask something more. Then it’s put back." : "so you can go in and look."}`;
  return u.state === "getting" ? `Getting ready for ${who}.` : `In use by ${who}.`;
}

/* The way into a machine: its own page in Cockpit. RE Bench hears about it, so it is turned on if it's off, and isn't turned off while you are in it. */
const vmGo = (name, cockpit, go, cls = "") => cockpit
  ? el("a", { class: "btn small " + cls, href: `https://${location.hostname}:${cockpit}/machines#/vm?name=${encodeURIComponent(name)}&connection=system`, target: "_blank", rel: "noopener", text: "Go in and look", onclick: go })
  : btn("Look at its screen", () => { go(); vmView(name); }, { cls: "small " + cls });

/* "Put it back" for one use of a machine, after a question. act: what the page does with the answer. */
const vmPut = (name, u, text, act) => btn(text, async () => {
  if (await sure(`Put ${name} back?`, `It goes back to how it was before ${u.project === undefined ? "this" : vmWho(u) + " used it"}, ${ago(u.created)}. Everything done in it since then is lost, what you did in it yourself too.` + (u.was_on ? " It was on then, so it will be on again." : ""), "Put it back"))
    act("Putting it back", () => vmDo(name, "undo", { use: u.id }));
}, { cls: "small" });
const vmKeep = (name, act) => btn("Keep it like this", () => act("Keeping it", async () => { const m = await vmDo(name, "keep"); toast("Kept. The state from before stays under Hardware for now, in case you change your mind."); return m; }), { cls: "small quiet" });

/* Under a finished run: the machine it worked in. Nothing was undone, so you go in, look and decide. */
function vmAfter(u, refresh) {
  const line = (text) => el("p", { class: "fine vline" }, ic("screen", "s"), el("span", {}, text));
  if (u.undone) return line(`${u.vm} was put back as it was.`);
  if (u.state === "stuck") return line([vmUse({ ...u, project: "this run" }) + " ", el("a", { class: "link", href: "#/hardware", text: "Have a look" })]);
  if (!vmBack(u) && (u.kept || !u.saved)) return line(`What it did in ${u.vm} ${u.kept ? "was kept" : "is still there"}.`);
  const say = el("p", { class: "soft" }), on = u.state === "ready";
  const act = async (text, f) => {
    box.querySelectorAll("button").forEach((b) => { b.disabled = true; }); say.textContent = text + "…";
    try { await f(); } catch (e) { toast(e.message); }
    vmAsked = null; refresh();
  };
  const stays = u.looked || u.was_on;
  fill(say, vmBack(u) ? `It’s put back as it was at ${clockTime(u.until)}, unless you go in.`
    : [on && (stays ? "It’s still on, with everything that runs in it. " : `It’s turned off at ${clockTime(u.until)}, and programs in it end then. `),
      "Go in and see for yourself, or just ask for the next thing below. Putting it back is up to you. ",
      on && !stays && link("Leave it on", () => act("Leaving it on", () => vmDo(u.vm, "look")))]);
  const box = el("section", { class: "card vleft" }, ic("screen", "big"), el("div", { class: "grow" }, el("h3", { class: "h2", text: `What it did in ${u.vm} is still there` }), say,
    el("div", { class: "vacts" }, vmGo(u.vm, u.cockpit, () => act(on ? "Opening it" : "Turning it on", () => vmDo(u.vm, "look")), "main"), vmPut(u.vm, u, vmBack(u) ? "Put it back now" : "Put it back as it was", act), vmKeep(u.vm, act))));
  return box;
}

/* Its screen, large, and always the newest picture. */
function vmView(name) {
  const at = () => `/api/vm/${encodeURIComponent(name)}/screen?${Date.now()}`, img = el("img", { src: at(), alt: `The screen of ${name}` });
  const d = openDialog("vmview", name, el("div", { class: "headrow" }, el("h2", { class: "h2 grow", text: name }), closeX()), img, el("p", { class: "fine", text: "Only a look. To click and type in it yourself, open it in Cockpit." }));
  const timer = setInterval(() => { if (img.complete) img.src = at(); }, 1500);
  d.onDone = () => clearInterval(timer);
}

/* A small live picture of its screen. The next one takes its place only once it has arrived, so nothing jumps. */
function vmShot(name) {
  let due = false;
  const box = el("button", { type: "button", class: "vpic", hidden: true, "aria-label": `Look at the screen of ${name}`, onclick: () => vmView(name) });
  const next = () => {
    if (due) return;
    due = true;
    const img = el("img", { alt: `The screen of ${name}`, onload: () => { due = false; box.hidden = false; fill(box, img); }, onerror: () => { due = false; box.hidden = true; } });
    img.src = `/api/vm/${encodeURIComponent(name)}/screen?${Date.now()}`;
  };
  return { box, next };
}

/* The part of the Hardware page about virtual machines. */
function vmPart(seq) {
  const node = el("div", { class: "vmpart" }), cards = new Map(), open = new Set(), pics = new Map();
  let m = null;

  function card(v) {
    const u = v.use, on = v.state === "on", tag = el("span", { class: "tag" }), usable = !v.error && v.agent !== "no channel", free = vmFree(u), left_ = free && !v.error ? v.left || [] : [];
    const mark = (kind, text) => fill(tag, dot(kind), text);
    mark(...(v.error ? ["bad", "Can’t be reached"] : u && u.state === "stuck" ? ["bad", "Needs a look"] : u && u.state !== "ready" ? ["work", "In use"]
      : on ? (v.agent !== "connected" && v.worked ? ["work", "Starting"] : ["", "On"]) : v.state === "off" ? ["none", "Off"] : ["wait", capital(v.state)]));
    /* One button's work: everything waits, then the card shows what came of it. */
    const act = (text, f) => async () => {
      me.busy = true; me.node.querySelectorAll("button").forEach((b) => { b.disabled = true; }); mark("work", text);
      try { m = await f(); } catch (e) { toast(e.message); m = await machines(true).catch(() => m); }
      cards.delete(v.name); vmAsked = null;
      if (!left(seq)) draw();
    };
    const off = async () => {
      if (!await sure(`Turn ${v.name} off?`, "It is asked to shut down, like with its own off button.", "Turn it off", false)) return;
      await act("Turning off", async () => {
        const now = await vmDo(v.name, "stop"), it = now.vms.find((x) => x.name === v.name);
        return it && it.state !== "off" && await sure(`${v.name} is still on`, "It didn’t shut down when asked. Pulling the plug works, but what isn’t saved in it is lost.", "Pull the plug") ? vmDo(v.name, "stop", { force: true }) : now;
      })();
    };
    const doing = (text, f) => act(text, f)(), into = () => doing(on ? "On" : "Turning on", () => vmDo(v.name, "look"));
    const back = async (s) => { if (await sure(`Go back to “${s.title || s.name}”?`, `What changed in ${v.name} since then is lost, unless you save its state first. It will be ${s.was === "on" ? "on" : "off"} afterwards, as it was then.`, "Go back")) act("Going back", () => vmDo(v.name, "back", { name: s.name }))(); };
    const drop = async (s) => { if (await sure("Delete this saved state?", `“${s.title || s.name}”. The machine itself stays as it is now.`, "Delete")) act("Deleting", () => vmDo(v.name, "forget", { name: s.name }))(); };
    const states = v.saved || [];
    const fold = el("details", { class: "fold line", open: open.has(v.name), ontoggle: () => { if (fold.open) open.add(v.name); else open.delete(v.name); } },
      el("summary", {}, el("span", { class: "grow" }, "Saved states ", el("span", { class: "soft", text: states.length ? words(String(states.length), `the newest ${ago(Math.max(...states.map((s) => s.at)))}`) : "none yet" })), ic("chev", "s chev")),
      el("div", { class: "in" }, states.map((s) => el("div", { class: "vstate" }, el("span", { class: "grow" }, el("b", { text: s.title || s.name }), el("small", { text: words(ago(s.at), s.was === "on" && "saved while it was on") })),
        free && btn("Go back", () => back(s), { cls: "small" }), free && s.ours && iconb("trash", "Delete this saved state", () => drop(s)))),
        free && btn("Save its state now", () => saveDialog(v, act), { cls: "small" })));
    const what = left_.length > 0 && el("div", { class: "vleft" }, el("b", { text: left_.length === 1 ? `What ${vmWho(left_[0])} did in it is still there` : `What ${left_.length} runs did in it is still there` }),
      left_.length > 1 && left_.map((x) => el("div", { class: "vstate" }, el("span", { class: "grow" }, x.project ? el("a", { class: "link", href: `#/p/${x.project_id}/r/${x.run_id}`, text: x.project }) : el("b", { text: "A deleted project" }), el("small", { text: ago(x.created) })), vmPut(v.name, x, "Back to before this", doing))),
      el("div", { class: "vacts" }, vmGo(v.name, m.cockpit, into, "main"), left_.length === 1 && vmPut(v.name, left_[0], "Put it back as it was", doing), left_.length === 1 && left_[0].project && !(u && u.project) && el("a", { class: "btn small", href: `#/p/${left_[0].project_id}/r/${left_[0].run_id}`, text: "See the steps" }), vmKeep(v.name, doing)));
    const hint = v.error ? null : v.agent === "no channel" ? el("p", { class: "soft", text: "It was made without a connection for the guest agent, so nothing can be run in it. Machines you make in Cockpit have one." })
      : !v.worked && el("div", { class: "how" }, el("p", { text: "One thing to do first, in its own terminal (Cockpit shows its screen). Then restart it, and this note goes away:" }), codeBox("sudo apt install -y qemu-guest-agent"),
        el("p", { text: "To let it open programs with windows, also turn on automatic login there, under Settings, System, Users." }));
    if (!on || !v.screen) pics.delete(v.name);
    else if (!pics.has(v.name)) pics.set(v.name, vmShot(v.name));
    const pic = pics.get(v.name);      // a card that is drawn again takes its picture along
    if (pic) pic.box.disabled = false;
    const me = { node: el("section", { class: "card vm" },
      el("div", { class: "headrow" }, ic("screen", "big"), el("h2", { class: "grow wraps", text: v.name }), tag),
      el("div", { class: "vbody" }, el("div", { class: "grow" }, el("p", { class: v.error ? "bad" : "soft", text: (v.error ? capital(v.error) : vmAbout(v)) + "." }),
        u && el("p", { class: u.state === "stuck" ? "bad" : "" }, vmUse(u) + " ", u.project && el("a", { class: "link", href: `#/p/${u.project_id}/r/${u.run_id}`, text: "See the steps" })), hint, what,
        free && on && VM_LESS[v.net] && el("p", { class: "soft vnet" }, VM_LESS[v.net] + " ", link("Give it its normal network", act("Connecting", () => vmDo(v.name, "net")))),
        el("div", { class: "vacts" }, u && !free ? [u.state === "stuck" ? btn("Try again", act("Trying again", () => vmDo(v.name, "release")), { cls: "small" }) : on && vmGo(v.name, m.cockpit, into),
            u.state === "ready" && btn("Put it back now", act("Putting it back", () => vmDo(v.name, "release")), { cls: "small" }),
            u.state === "stuck" && btn("Leave it as it is", act("Leaving it", () => vmDo(v.name, "release", { leave: true })), { cls: "small quiet" })]
          : [on && !what && vmGo(v.name, m.cockpit, into), v.error ? null : on ? btn("Turn it off", off, { cls: "small" })
            : !what && VM_WAKE[v.state] && btn(VM_WAKE[v.state], act("Turning on", () => vmDo(v.name, "start")), { cls: "small" }),
            usable && btn("Use in a new project", () => { draft.vm = v.name; location.hash = "#/"; }, { cls: "small" })])),
        pic && pic.box),
      v.error ? null : fold) };
    return me;
  }

  function draw() {
    if (!m.set_up) return fill(node, foldCard("screen", "Connect a virtual machine", "one that runs on this server", el("div", { class: "how" },
      el("p", { text: "It can then run programs in a complete computer of their own, look at its screen, click and type. It saves the machine’s state first. Afterwards you go in, look at what it did, and put it back if you want." }),
      el("p", { text: "On the server, in RE Bench’s folder, run this. It lists your machines and asks which ones RE Bench may use:" }), codeBox("vm/setup.sh"))));
    if (m.error) return fill(node, el("h2", { class: "h2 over", text: "Virtual machines" }), el("p", { class: "card nothing bad", text: capital(m.error) + "." }));
    let same = node.querySelectorAll(".vm").length === m.vms.length;
    for (const v of m.vms) {        // only what changed is drawn again, so a button never moves away under your finger
      const key = JSON.stringify([{ ...v, disk_mb: 0 }, v.use && vmUse(v.use)]), old = cards.get(v.name);
      if (old && (old.busy || old.key === key)) continue;
      cards.set(v.name, Object.assign(card(v), { key })); same = false;
    }
    if (!same) fill(node, el("h2", { class: "h2 over", text: m.vms.length === 1 ? "Virtual machine" : "Virtual machines" }), el("div", { class: "vms" }, m.vms.map((v) => cards.get(v.name).node)));
    pics.forEach((p) => p.next());
  }
  async function look() {
    if ([...cards.values()].some((c) => c.busy)) return;
    try { const now = await machines(true); if (!left(seq) && ![...cards.values()].some((c) => c.busy)) { m = now; draw(); } } catch {}
  }
  return { node, look };
}

function saveDialog(v, act) {
  const name = el("input", { class: "find", maxlength: 100, autocomplete: "off", placeholder: "for example Fresh, with everything installed" });
  const d = openDialog("ask-box", "Save its state", el("form", { onsubmit: (e) => { e.preventDefault(); d.close(); act("Saving", () => vmDo(v.name, "save", { title: name.value.trim() || "Saved by you" }))(); } },
    el("h2", { class: "h2", text: `Save ${v.name} as it is now` }), el("p", { text: v.state === "on" ? "It stands still for a moment while its memory is saved too." : "You can go back to it at any time." }), field("What to call it", name),
    el("div", { class: "acts" }, btn("Cancel", () => d.close()), el("button", { class: "btn main", text: "Save" }))));
  name.focus();
}

/* What one project may do with a virtual machine. m: the machines, s: the project's settings, at: its address. */
function vmBox(m, s, at, pid) {
  const node = el("div", { class: "vmbox" }), use = el("p", { class: "fine use" }), known = m.vms.map((v) => v.name), names = s.vm && !known.includes(s.vm) ? [s.vm, ...known] : known;
  const put = async (change) => { s = await api("PUT", at + "/vm", change); draw(); };
  const choice = (title, key, all) => {
    const pick = el("select", { class: "sel", "aria-label": title, onchange: async () => { try { await put({ [key]: pick.value }); } catch (e) { toast(e.message); draw(); } } }, Object.entries(all).map(([k, [t]]) => el("option", { value: k, text: t })));
    pick.value = s[key];
    return el("div", { class: "setrow stack" }, el("b", { text: title }), pick, el("small", { text: all[s[key]][1] }));
  };
  const look = () => {      // who has it changes while the page is open
    const u = bench && (bench.vm || []).find((x) => x.project_id === pid && x.vm === s.vm);
    use.hidden = !u || u.state === "on"; use.textContent = use.hidden ? "" : vmUse(u);
  };
  function draw() {
    fill(node, el("h2", { class: "h2", text: "Virtual machine" }), el("p", { class: "fine lead", text: "A complete computer of its own, to run and try things in. Its state is saved first, so you can go back." }),
      names.map((n) => setrow(`Use ${n}`, !known.includes(n) ? "RE Bench can’t use it at the moment." : names.length > 1 && vmAbout(m.vms.find((v) => v.name === n)), sw(s.vm === n, `Use ${n}`, (v) => put({ vm: v ? n : null })))),
      use,
      s.vm && [choice("Its network", "net", VM_NET), choice("After a run", "after", VM_AFTER),
        s.clean && s.after === "keep" && el("p", { class: "fine lead", text: "In a rebuild it has to be put back before the next step uses it, so nothing of the original is left in it. You’re asked first." }), setrow("Ask me first", "Once per run. When the machine is already on, it always asks.", sw(s.ask, "Ask me first", (v) => put({ ask: v })))]);
    look();
  }
  draw();
  return { node, look };
}
