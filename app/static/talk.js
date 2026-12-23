// "Plan it": talking about a job before it starts, and the prompt that comes out of the talk.
"use strict";

const promptFor = (pl) => (pl.kind === "build" ? `For building an app: ${PLATFORMS[pl.platform]}` : "For taking something apart");

/* The talk of one project. s: what the server said about it.
   on: what the page does. changed(fresh): something came in, fresh: a new prompt. picked(): an answer was tapped. read(), talk(), work(): show the
   prompt, the talk, the job. started(id): a job began. jobs(): were there any yet? head(id): what a job said in one line. */
function talkOf(pid, model, s, on) {
  const at = `/api/projects/${pid}`, list = el("div", { class: "trows" }), busyBox = el("div"), node = el("div", { class: "talk" }, list, busyBox), planNode = el("div", { class: "planbox" });
  const picks = new Map();                  // question -> the answer that was tapped or typed, until it is sent
  let sig = "", psig = "", csig = "", live = null, timer = null, gone = false;
  cleanup.push(() => { gone = true; clearTimeout(timer); });
  const last = () => s.rows[s.rows.length - 1];

  // ---------------------------------------------------------------- what was said
  const who = (...more) => el("div", { class: "who" }, ic("bulb", "s"), el("b", { text: pretty(model) }), ...more);
  const you = (r) => el("div", { class: "said" }, (r.asked || []).map((a) => el("p", {}, el("span", { class: "soft", text: a.question + " " }), el("b", { text: a.answer }))), r.text && el("p", { class: "wraps", text: r.text }));
  function pick(q, a) { if (a) picks.set(q, a); else picks.delete(q); on.picked(); }
  function question(q, open) {
    if (!open) return el("p", { class: "soft", text: q.question });
    if (!q.answers.length) return el("label", { class: "qst" }, el("b", { text: q.question }), el("input", { class: "find", placeholder: "Type it here", autocomplete: "off", value: picks.get(q.question) || "", oninput: (e) => pick(q.question, e.target.value.trim()) }));
    const row = el("div", { class: "answers" }, q.answers.map((a) => el("button", { type: "button", class: "pill", onclick: () => { pick(q.question, picks.get(q.question) === a ? "" : a); show_(); } }, ic("check", "s"), el("span", { text: a }))));
    const show_ = () => [...row.children].forEach((x) => { const is = picks.get(q.question) === x.textContent; x.classList.toggle("on", is); x.setAttribute("aria-pressed", String(is)); });
    show_();
    return el("div", { class: "qst", role: "group", "aria-label": q.question }, el("b", { text: q.question }), row);
  }
  function answered(r) {
    const open = r === last() && !s.busy;
    if (r.state !== "done") return el("div", { class: "says" }, who(), el("p", { class: r.state === "failed" ? "bad" : "soft", text: r.state === "failed" ? `It couldn’t answer. ${capital(r.text)}` : r.text }),
      open && el("div", { class: "under" }, btn("Try again", async (e) => { e.currentTarget.disabled = true; try { set(await api("POST", at + "/talk/again")); } catch (x) { toast(x.message); } }, { cls: "small" })));
    const newest = r.planned && r === s.rows.filter((x) => x.planned).pop(), reply = s.rows[s.rows.indexOf(r) + 1];
    const qs = (r.asked || []).filter((q) => open || !((reply && reply.asked) || []).some((a) => a.question === q.question));     // what you answered stands in your answer
    return el("article", { class: "says" }, who(el("span", { class: "soft", text: took(r.seconds) })), md(r.text || (r.planned ? "I’ve written the prompt." : "")), qs.length > 0 && el("div", { class: "qs" }, qs.map((q) => question(q, open))),
      newest ? el("button", { type: "button", class: "card nextq", onclick: on.read }, ic("file", "cu"), el("span", { class: "grow" }, el("b", { text: "The prompt is ready" }), el("small", { text: "Read it, change it, or start it." })), ic("chev", "s"))
        : r.planned ? el("p", { class: "fine", text: "It wrote the prompt here. There’s a newer one now." }) : null);
  }
  function draw() {
    const now = JSON.stringify([s.rows.map((r) => [r.id, r.state]), !!s.busy]);
    if (now !== sig) {
      sig = now;
      fill(list, s.rows.length || s.busy ? s.rows.map((r) => (r.who === "you" ? you(r) : answered(r)))
        : el("div", { class: "blank" }, el("h2", { class: "headline", text: "What do you have in mind?" }), el("p", { class: "soft", text: "Say it in your own words. It asks back, tells you what’s hard, and writes the prompt with you. Nothing starts until you say so." })));
      toLast();
    }
    drawBusy(); drawPlan();
  }
  /* The last thing you said at the top, with the answer below it. */
  function toLast() {
    const box_ = node.closest(".scroll"), mine = [...list.querySelectorAll(".said")].pop();
    if (box_ && mine) box_.scrollTop = mine.offsetTop - list.offsetTop + (list.offsetTop - box_.offsetTop) - 14;
  }

  // ---------------------------------------------------------------- while it answers
  function drawBusy() {
    const b = s.busy;
    if (!b) { live = null; return fill(busyBox); }
    if (!live) {
      const time = el("span", { class: "soft" }), say = el("p", { class: "soft" }), text = el("p", { class: "draft" });
      const stop = link("Stop", async () => { stop.disabled = true; try { await api("POST", `/api/runs/${s.busy.run_id}/cancel`); } catch {} });
      live = { time, say, text };
      fill(busyBox, el("div", { class: "says" }, el("div", { class: "who" }, el("span", { class: "pad on" }), el("b", { text: pretty(model) }), time, el("span", { class: "grow" }), stop), say, text));
    }
    live.time.textContent = b.since ? clock(Date.now() / 1000 - b.since) : "";
    live.say.textContent = b.behind ? `${b.behind} is being worked on right now. It answers after that.` : (b.say || "Its turn comes in a moment") + "…";
    live.say.hidden = !!b.text; live.text.textContent = b.text;
  }
  function again() {
    clearTimeout(timer);
    if (s.busy && !gone) timer = setTimeout(async () => { try { set(await api("GET", at + "/talk")); } catch { again(); } }, document.visibilityState === "visible" ? 900 : 4000);
  }
  function set(n) {
    if (gone) return;
    const fresh = !!s.busy && !n.busy && n.rows.length > 0 && !!n.rows[n.rows.length - 1].planned;
    s = n; draw(); again();
    const now = JSON.stringify([s.rows.map((r) => [r.id, r.state]), !!s.busy, s.plan]);
    if (now !== csig) { csig = now; on.changed(fresh); }        // not for every word it writes: a button that is drawn anew loses your tap
  }
  async function say(text) {
    set(await api("POST", at + "/talk", { text, answers: [...picks].map(([question_, answer]) => ({ question: question_, answer })) }));
    picks.clear();
  }

  // ---------------------------------------------------------------- the prompt
  const DID = { partly: "Not finished yet", stopped: "Stopped before it was finished", running: "Working on it" };
  function stepRow(x, i, many) {
    return el("li", { class: x.state }, many && el("span", { class: "num" }, x.state === "done" ? ic("check", "s") : i + 1),
      el("div", { class: "grow" }, el("b", { text: x.title }), x.state === "done" ? el("small", { text: x.took ? `Done in ${took(x.took)}` : "Done" })
        : [DID[x.state] && el("small", { class: "did", text: DID[x.state] }), x.done_when && el("small", {}, el("span", { text: "Done when: " }), x.done_when)]));
  }
  async function go(i, b) {
    if (s.busy) return toast("It’s still answering. Wait for it, or stop it first.");
    b.disabled = true;
    try { on.started((await api("POST", at + "/plan/go", { step: i })).id); } catch (e) { toast(e.message); b.disabled = false; }
  }
  /* What can be done with the prompt now. */
  function acts() {
    const pl = s.plan, n = pl.steps.length, i = pl.next;
    if (pl.running != null) return btn("See it work", on.work, { cls: "main" });
    if (i == null) return btn("Plan what’s next", on.talk, { icon: "talk" });
    const begun = !!pl.steps[i].state, text = n > 1 ? (i || begun ? `Go on with step ${i + 1}` : pl.kind === "build" ? "Build step 1" : "Start step 1") : begun ? "Go on with it" : pl.kind === "build" ? "Build it" : "Start";
    return [btn(text, (e) => go(i, e.currentTarget), { cls: "main" }), begun && i < n - 1 && btn(`On to step ${i + 2}`, (e) => go(i + 1, e.currentTarget)), btn("Keep planning", on.talk, { icon: "talk" })];
  }
  function drawPlan() {
    const pl = s.plan, now = JSON.stringify([pl, !!s.busy]);
    if (now === psig) return;
    psig = now;
    if (!pl) return fill(planNode);
    const many = pl.steps.length > 1, open = $("details", planNode) && $("details", planNode).open;
    fill(planNode, el("div", { class: "headrow" }, el("h2", { class: "h2 grow", text: "The prompt" }), pl.next != null && btn("Change it", edit, { cls: "small quiet", icon: "pen" })), el("p", { class: "fine", text: promptFor(pl) + "." }),
      el("p", { class: "goal", text: pl.goal }), el("ol", { class: "psteps" + (many ? "" : " one") }, pl.steps.map((x, i) => stepRow(x, i, many))),
      pl.agreed.length ? [el("h3", { text: "What you agreed" }), el("ul", { class: "agreed" }, pl.agreed.map((a) => el("li", { text: a })))] : null,
      many && pl.next != null || many && pl.running != null ? setrow("Stop after each step", "So you can look, and change the prompt.", sw(pl.stop, "Stop after each step", async (v) => { set(await api("PATCH", at + "/plan", { stop: v })); })) : null,
      pl.prompt && el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), "Word for word, as it gets it"), el("pre", { class: "exact", text: pl.prompt, tabindex: 0 }), btn("Copy", () => copy(pl.prompt), { cls: "small quiet", icon: "copy" })),
      el("div", { class: "vacts" }, acts()));
    if (open && $("details", planNode)) $("details", planNode).open = true;
  }
  /* On the job's page, once a step is over: what comes next. */
  function card() {
    const pl = s.plan;
    if (!pl || pl.running != null) return null;
    const n = pl.steps.length, i = pl.steps.map((x) => !!x.state).lastIndexOf(true), x = pl.steps[i];
    if (i < 0 || (n === 1 && x.state === "done")) return null;
    const done = x.state === "done", head = x.run && on.head(x.run);
    return el("section", { class: "card nextstep", "aria-label": "What comes next" }, el("div", { class: "lhead" }, dot(done ? "" : "wait"), el("span", { text: done && pl.next == null ? `All ${n} steps are done` : (n > 1 ? `Step ${i + 1} of ${n}` : "It") + (done ? " is done" : " isn’t finished yet") }), x.took && el("span", { class: "left", text: took(x.took) })),
      head && el("p", {}, inline(head)), done && pl.next != null && el("p", { class: "soft", text: `Next: ${pl.steps[pl.next].title}.` }), el("div", { class: "vacts" }, acts()));
  }

  function edit() {
    const grow = (x) => { x.style.height = "auto"; x.style.height = x.scrollHeight + 2 + "px"; };
    const pl = s.plan, area = (text, rows, more = {}) => el("textarea", { class: "find area", rows, value: text, oninput: (e) => grow(e.target), ...more }), fixed = on.jobs() || pl.steps.some((x) => x.run);
    const kind = el("select", { class: "sel" }, [["take_apart", "Take something apart"], ...Object.entries(PLATFORMS).filter(([k]) => k !== "android").map(([k, t]) => ["build " + k, "Build an app: " + t])].map(([value, text]) => el("option", { value, text })));
    kind.value = pl.kind === "build" ? "build " + pl.platform : "take_apart";
    const goal = area(pl.goal, 3, { maxlength: 600 }), agreed = area(pl.agreed.join("\n"), Math.min(8, pl.agreed.length + 2)), steps = el("div", { class: "esteps" }), msg = el("p", { class: "fine", role: "status" });
    const count = () => [...steps.children].forEach((x, i, all) => { $("b", x).textContent = all.length > 1 ? `Step ${i + 1 + done.length}` : "The job"; $(".iconb", x).hidden = all.length < 2; });
    const row = (x) => { const r = el("fieldset", {}, el("div", { class: "headrow" }, el("b", { class: "grow" }), iconb("trash", "Leave this step out", () => { r.remove(); count(); })), el("input", { class: "find", "aria-label": "What is done", placeholder: "What is done", maxlength: 120, value: x.title }), area(x.done_when, 2, { "aria-label": "Done when", placeholder: "Done when…", maxlength: 500 })); return r; };
    const done = pl.steps.filter((x) => x.state === "done");
    fill(steps, pl.steps.filter((x) => x.state !== "done" && x.state !== "running").map(row)); count();
    const save = el("button", { class: "btn main", text: "Save" });
    const d = openDialog("dlg wide", "Change the prompt", el("div", { class: "cardhead" }, el("h2", { class: "h2 grow", text: "Change the prompt" }), closeX()), el("form", { class: "pbody eplan", onsubmit: async (e) => {
      e.preventDefault(); save.disabled = true;
      const [k, platform] = kind.value.split(" ");
      try {
        set(await api("PATCH", at + "/plan", { kind: k, platform: platform || null, goal: goal.value, agreed: agreed.value.split("\n"), steps: [...steps.children].map((x) => ({ title: $("input", x).value, done_when: $("textarea", x).value })).filter((x) => x.title.trim()) }));
        d.close(); toast("Changed.");
      } catch (x) { msg.className = "fine bad"; msg.textContent = capital(x.message) + "."; save.disabled = false; }
    } }, !fixed && field("What kind of job is it?", kind), field("What do you want to get?", goal), field("What you agreed", agreed, "One thing per line. It has to keep to all of them."), el("div", { class: "field" }, el("span", { text: "How it’s done" }), steps, pl.steps.length < 6 && btn("Add a step", () => { steps.append(row({ title: "", done_when: "" })); count(); $("input", steps.lastChild).focus(); }, { cls: "small", icon: "plus" })),
      msg, el("div", { class: "acts" }, btn("Cancel", () => d.close()), save)));
    d.querySelectorAll("textarea").forEach(grow);
  }

  draw(); again();
  return { node, planNode, say, card, draw, toLast, picked: () => picks.size > 0, get s() { return s; }, async refresh() { try { set(await api("GET", at + "/talk")); } catch {} } };
}
