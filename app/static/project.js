// One project: the question, its answer and how it got there, with findings, files and hardware at the side.
// App projects show their versions instead, with the preview at the side.
"use strict";

const NUMS = String.raw`\d+(?:\s*(?:,|and|&|–|-|to)\s*(?:and\s+)?(?:steps?\s+)?\d+)*`;
const CITES = new RegExp(String.raw`[\[(]\s*(?:see\s+)?(?:evidence:?\s*)?steps?\s+${NUMS}\s*[\])]|\bsteps?\s+${NUMS}\b|\[${NUMS}\]|#\d+\b`, "gi");
const ASK_NEXT = [["Double-check it another way", "Double-check this another way, without relying on how you did it the first time."],
  ["Explain it simpler", "Explain this answer again in simpler words, for someone who is new to this."],
  ["What should I look at next?", "What is worth looking at next in this, and why?"]];
const CARRY_ON = ["Carry on where it stopped", "Carry on where the last run stopped. Its findings are saved, so don’t repeat that work."];
const NEXT_APP = [["Add tests for the edge cases", "Add tests for the edge cases you haven’t covered yet, and fix what they turn up."],
  ["Make it nicer to use", "Look at the app the way a first-time user would, and make it clearer and nicer to use."]];
const sideShut = (v) => { try { if (v === undefined) return localStorage.getItem("side-shut") === "1"; localStorage.setItem("side-shut", v ? "1" : "0"); } catch {} return !!v; };

async function renderProject(pid, runId, tab) {
  const seq = routeSeq, at = `/api/projects/${pid}`;
  let [p, said] = await Promise.all([api("GET", at), api("GET", at + "/talk")]);
  if (left(seq)) return;
  const app = p.kind === "app", stories = new Map(), files = { list: null };
  let alive = true, alerts = null;
  cleanup.push(() => { alive = false; });
  const active = (r) => r.status === "queued" || r.status === "running";
  const runs = () => p.runs.slice().sort((a, b) => a.id - b.id);
  const working = () => runs().find((r) => r.status === "running") || runs().find(active);
  const current = () => p.runs.find((r) => r.id === runId) || working() || runs().pop() || null;
  const getStory = async (rid) => { const s = await api("GET", `/api/runs/${rid}/story`); stories.set(rid, s); return s; };
  /* The talk about this project is on screen, in place of its answers or versions. */
  let talking = tab === "talk" || ((!tab || tab === "plan") && !runId && said.rows.length > 0 && !(p.runs[0] && p.runs[0].created > p.talked));
  const tk = talkOf(pid, p.model, said, { picked: () => ask.mark(), read: () => (phone.matches ? toTab("plan") : openSide("plan")), head: (id) => { const r = p.runs.find((x) => x.id === id); return r && r.head; }, talk: () => { toTab("talk"); ask.focus(); }, work: () => toTab("main"), jobs: () => p.runs.length + (p.versions || []).length > 0,
    started: (id) => { const to = `#/p/${pid}/r/${id}`; if (location.hash === to) route(); else location.hash = to; },
    changed: (fresh) => { if (fresh && !phone.matches) { picked = null; if (sideShut()) sideShut(false); sideTab = "plan"; } drawMain(); drawSide(); } });
  const story = async (rid) => { const s = stories.get(rid); return s && !active(s.run) ? s : getStory(rid); };      // one from while it still worked is out of date

  // ---------------------------------------------------------------- top line
  const title = el("h1", { class: "cut", text: p.name, title: p.name });
  const setName = (n) => { p.name = n; title.textContent = title.title = n; };
  const ideas = () => nameIdeas(p, [...tk.s.rows.filter((r) => r.who === "you" && r.text), ...runs().filter((r) => !r.title)].map((r) => r.text || r.prompt));
  const autoName = async (n) => { if (n && unnamed(p.name)) try { setName((await api("PATCH", at, { name: n })).name); } catch {} };
  const lockTag = el("span", { class: "tag lock", title: "Tools see only this project’s files" }, ic("lock", "s"), el("span", { class: "pc", text: "Sandbox locked" }));
  const sideBtn = btn("", () => openSide(sideTab), { cls: "small pc", icon: "side" });
  const pbar = el("div", { class: "pbar" }, el("a", { class: "iconb", href: lastList, "aria-label": "Back", title: "Back" }, ic("back")), title,
    iconb("pen", "Rename", () => renameDialog(p, ideas(), setName)), el("span", { class: "grow" }), lockTag,
    app ? el("span", { class: "tag pc", text: PLATFORM_OF(p) }) : !(p.undecided && !p.runs.length) && el("a", { class: "btn small quiet pc", href: `${at}/report.md` }, ic("down", "s"), "Export report"),
    btn("Settings", settings, { cls: "small quiet pc" }), app && el("a", { class: "btn small pc zip", href: `${at}/app.zip` }, ic("down", "s"), "Download"), sideBtn,
    iconb("dots", "Project settings", settings, "ph"));
  const drawTop = () => { lockTag.hidden = !p.sandbox_locked; const z = $(".zip", pbar); if (z) z.hidden = !(p.versions || []).length; };

  // ---------------------------------------------------------------- steps and findings mentioned in a text become buttons
  const chip = (id, rid) => { const r = p.refs[id]; return r && el("button", { type: "button", class: "chip" + (picked === id ? " on" : ""), "data-step": id, onclick: () => showStep(id),
    text: (rid && r.run_id < rid ? "earlier step " : "step ") + r.n }); };
  function linked(node, rid) {
    const walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT), texts = [];
    while (walk.nextNode()) if (/\d/.test(walk.currentNode.data) && !walk.currentNode.parentElement.closest("pre, code, a, button")) texts.push(walk.currentNode);
    for (const t of texts) {
      const out = [];
      let from = 0;
      for (const m of t.data.matchAll(CITES)) {
        const ids = [...m[0].matchAll(/\d+/g)].map((x) => +x[0]);
        let made = null;
        if (m[0][0] === "#") {
          const f = p.findings.find((x) => x.id === ids[0]);
          if (f) made = [link("this finding", () => showFinding(f.id), { title: f.title })];
        } else if (ids.every((id) => p.refs[id])) made = [...new Set(ids)].flatMap((id, i) => [i ? " " : "", chip(id, rid)]);
        if (!made) continue;
        out.push(t.data.slice(from, m.index)); from = m.index + m[0].length;
        const dot_ = t.data.slice(from).match(/^[.,;:!?)]+/);      // a comma or full stop stays with its button
        if (dot_) { made.push(el("span", { class: "nb" }, made.pop(), dot_[0])); from += dot_[0].length; }
        out.push(...made);
      }
      if (out.length) t.replaceWith(...out.filter((x) => x !== ""), t.data.slice(from));
    }
    return node;
  }

  // ---------------------------------------------------------------- the answer
  function headline(text) {       // short `values` in it can be copied with one click
    const values = text.match(/`[^`\n]{3,64}`/g) || [], one = values.length && values.length < 3;
    return el("h2", { class: "headline" + (text.length > 140 ? " long" : "") }, text.split(/(`[^`\n]+`[.,;:!?)]*)/).map((x) => {
      const [, v, after] = x.match(/^`([^`\n]{3,64})`(.*)$/) || [];
      return one && v ? el("span", { class: "nb" }, el("button", { type: "button", class: "valb mono", "aria-label": `Copy ${v}`, onclick: () => copy(v) }, el("span", { text: v }), ic("copy", "s")), after) : inline(x);
    }));
  }
  function answer(r) {
    const cites = r.cites.filter((id) => p.refs[id]), stop = r.stopped, kept = p.findings.filter((f) => f.run_id === r.id).length;
    if (stop) return [el("h2", { class: "headline", text: stop.text }), kept ? el("p", { class: "soft", text: `${plural(kept, "finding")} it already had ${kept === 1 ? "is" : "are"} kept.` }) : null,
      r.error && r.status === "failed" ? el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), "What the server said"), el("pre", { class: "exact", text: r.error })) : null];
    const rest = r.rest && r.rest.trim();
    return [r.head ? headline(r.head) : null, cites.length ? el("p", { class: "cites" }, "Shown by ", cites.map((id) => chip(id, r.id))) : null,
      rest ? linked(md(rest), r.id) : null,
      r.answer ? el("div", { class: "under" }, btn("Copy answer", () => copy(r.answer), { cls: "small quiet", icon: "copy" }), btn("Ask it again", () => ask.put(r.prompt), { cls: "small quiet" })) : null];
  }

  // ---------------------------------------------------------------- how it got there
  function storyView(r) {
    const list = el("div"), meta = el("span", { class: "soft" }), foot = el("p", { class: "fine foot" }), head = el("h2", { class: "h2" });
    const swap = link("Full log", () => { full = !full; swap.textContent = full ? "Back to the story" : "Full log"; fill(list); shown.length = 0; draw(); });
    const node = el("section", { class: "story", hidden: true }, el("div", { class: "sect" }, head, meta, swap), list, foot);
    const shown = [];
    let full = false, s = null;

    const label = (f) => [el("b", { class: "fnd" + (f.unsure ? " un" : ""), text: f.unsure ? "Not certain" : "Found" }), el("span", { text: f.title })];
    function part(row, i, all, by) {
      const dead = row.kind === "stuck" || row.kind === "first", found = row.kind === "found", now = row.kind === "now", n = row.steps.length;
      const text = found ? [label(row), row.more.filter((f) => !f.first).map((f) => el("span", { class: "also" }, label(f)))]
        : row.kind === "said" ? [el("span", { class: "own" }, el("b", { text: "You said: " }), row.title), row.read ? null : el("span", { class: "also soft", text: active(r) ? "It reads this before its next step." : "It stopped before it read this." })]
        : row.kind === "first" ? "First thought: " + row.title : now ? s.now || "Working" : row.title + (dead && n > 1 ? ` (${n} tries)` : "");
      const d = el("details", { class: "part" + (i === 0 ? " first" : "") + (i === all.length - 1 ? " last" : "") + (dead ? " dead" : "") + (found ? " found" : "") + (now ? " now" : "") + (n ? "" : " leaf"), open: now && n > 0 },
        el("summary", { class: "psum", onclick: (e) => { if (!n) e.preventDefault(); } }, el("i", { class: "via" }), dead && branch(), el("span", { class: "pt" }, text),
          el("span", { class: "pm" }, el("span", {}, n ? el("span", { class: "pc", text: plural(n, "step") + ", " }) : null, now ? "now" : row.kind === "said" ? "" : took(row.secs)), ic("chev", "s"))),
        el("div", { class: "steps" }, row.steps.map((id) => { const x = by.get(id); return el("button", { type: "button", class: "srow" + (x.ok ? "" : " bad") + (picked === id ? " on" : ""), "data-step": id, onclick: () => showStep(id) },
          el("span", { class: "sn mono", text: x.n }), el("span", { class: "ss", text: x.say }), el("span", { class: "sr mono", text: x.line })); })));
      return d;
    }
    async function draw() {
      if (!s) return;
      const going = active(r), n = s.steps.length;
      node.hidden = r.status === "queued" || (!n && !s.rows.length);
      head.textContent = going ? "So far" : app ? "How it was made" : "How it got there";
      meta.textContent = going ? (n ? plural(n, "step") : "") : words(plural(n, "step") + (r.started && r.finished ? ` in ${took(r.finished - r.started)}` : ""), !app && r.finished && ago(r.finished));
      fill(foot, going ? null : [`${pretty(r.model)}, used ${kctx(r.ctx_used || 0)} of ${kctx(r.num_ctx)}. `, s.run.notes ? el("span", {}, `It kept ${plural(s.run.notes, "note")} for `, el("a", { class: "link", href: "#/memory", text: "next time" }), ".") : null]);
      if (full) { const l = await log(); if (full && l) fill(list, l); return; }
      const by = new Map(s.steps.map((x) => [x.id, x]));
      s.rows.forEach((row, i) => {       // only rows that changed are drawn again, so what you opened stays open
        const sig = JSON.stringify([row, i === s.rows.length - 1, row.kind === "now" && s.now]);
        if (shown[i] === sig) return;
        const old = list.children[i], neu = part(row, i, s.rows, by);
        const was = shown[i] && JSON.parse(shown[i])[0];
        if (old && was && was.kind === row.kind && was.steps.length) neu.open = old.open;      // a row that was still empty opens by itself
        if (old) old.replaceWith(neu); else list.append(neu);
        shown[i] = sig;
      });
      while (list.children.length > s.rows.length) { list.lastChild.remove(); shown.length = s.rows.length; }
    }
    /* Everything the run saved, in order: what the app did, its thinking, every call. */
    async function log() {
      let run;
      try { run = await api("GET", `/api/runs/${r.id}`); } catch (e) { return el("p", { class: "bad", text: e.message }); }
      const by = new Map(s.steps.map((x) => [x.id, x])), time = (t) => el("time", { class: "soft", text: new Date(t * 1000).toLocaleTimeString("en-GB") });
      return el("div", { class: "fulllog" }, run.steps.map((x) => {
        const st = by.get(x.id), m = x.meta || {};
        if (x.kind === "tool_call") return null;
        if (x.kind === "tool_result" || x.kind === "tool_error") return el("button", { type: "button", class: "lrow srow" + (x.kind === "tool_error" ? " bad" : ""), onclick: () => showStep(x.id) }, time(x.created),
          el("span", { class: "grow" }, el("span", { text: st ? `${st.n}. ${st.say}` : x.tool === "record_finding" ? `Finding: ${(x.args || {}).title || ""}` : x.tool }), el("small", { class: "mono", text: `${x.tool}, ${m.ms ?? "?"} ms, ${m.chars ?? 0} characters` })));
        if (x.kind === "thinking") return el("details", { class: "lrow" }, el("summary", {}, time(x.created), el("span", { class: "grow ai", text: `Thinking, ${x.content.length} characters` + (m.gen_tps ? ` at ${Math.round(m.gen_tps)} tokens a second` : "") }), ic("chev", "s")), el("p", { class: "think", text: x.content }));
        return el("div", { class: "lrow" }, time(x.created), el("span", { class: "grow" + (x.kind === "error" ? " bad" : x.kind === "status" ? " soft" : ""), text: x.kind === "answer" ? "Wrote the answer." : x.kind === "said" ? "You said: " + x.content : x.content }));
      }));
    }
    return { node, draw, set(ns) { s = ns; return draw(); }, say(t) { const x = $(".part.now > .psum .pt", list); if (x && x.textContent !== t) x.textContent = t; }, load: async () => { s = await story(r.id); if (alive) draw(); } };
  }
  function branch() {        // the side line of something that led nowhere
    const ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg"), a = document.createElementNS(ns, "path"), c = document.createElementNS(ns, "circle");
    s.setAttribute("class", "branch"); s.setAttribute("viewBox", "0 0 40 34"); s.setAttribute("aria-hidden", "true"); a.setAttribute("d", "M0 4l19 17h3");
    c.setAttribute("cx", 28); c.setAttribute("cy", 21); c.setAttribute("r", 5); s.append(a, c);
    return s;
  }

  // ---------------------------------------------------------------- a run that works or waits: built once, then only its words change
  function nowView(r, sv) {
    const node = el("div"), time = el("span", { class: "left" }), say = el("p", { class: "say" }), sub = el("p", { class: "soft sub" }), scaleBox = el("div");
    const think = el("div", { class: "think", hidden: true, tabindex: 0 }), facts = el("p", { class: "fine", hidden: true }), next = el("div");
    const thinkB = btn("Show its thinking", () => { think.hidden = !think.hidden; thinkB.lastChild.textContent = think.hidden ? "Show its thinking" : "Hide its thinking"; words_(); }, { cls: "small quiet" });
    const stop = btn("Stop", async () => {
      if (r.status === "running" && !await sure("Stop this run?", "What it found so far is kept, and you can ask it to carry on later.", "Stop it")) return;
      stop.disabled = true; if (r.status === "running") stop.lastChild.textContent = "Stopping…";
      try { await api("POST", `/api/runs/${r.id}/cancel`); if (r.status === "queued") refresh(); } catch (e) { toast(e.message); stop.disabled = false; }
    }, { cls: "small quiet" });
    const lead = el("span", { text: "Working" }), pad = el("span", { class: "pad on" });
    const card = el("section", { class: "card nowbox", "aria-label": "Working now" }, el("div", { class: "lhead" }, pad, lead, time), say, sub, scaleBox, el("div", { class: "nowbtns" }, stop, thinkB), think, facts, next);
    const hint = el("p", { class: "fine" });
    let live = {}, far = null, words = "", s = null, sc = null, asked = null;

    function words_() {
      const queued = r.status === "queued", total = Date.now() / 1000 - (r.started || r.created);
      lead.textContent = queued ? "Waiting its turn" : "Working"; pad.classList.toggle("on", !queued); thinkB.hidden = queued;
      if (!stop.disabled) stop.lastChild.textContent = queued ? "Remove" : "Stop";
      time.textContent = queued ? "" : clock(total);
      const b = bench && bench.busy.find((x) => x.run_id !== r.id);
      say.textContent = queued ? (b ? `${b.project} is being worked on right now` : "It starts in a moment") : words || (s && s.now) || "Getting ready";
      const n = s ? s.steps.length : 0;
      sub.textContent = queued ? (live.detail && !/^0 /.test(live.detail) ? live.detail.replace(/(\d+) run\(s\) ahead/, (_, k) => plural(+k, "run") + " ahead of this one") : "")
        : s && s.call ? `${far && far.rounds ? `Round ${far.round} of ${far.rounds}, step` : "Step"} ${n + 1}, ${took(Date.now() / 1000 - s.call.since)} so far` : farText(far, n);
      if (sc) sc.set(total);
      const text = live.phase === "writing" ? live.text : live.thinking || live.text;
      if (!think.hidden) { const end = think.scrollHeight - think.scrollTop - think.clientHeight < 40; think.textContent = (text || "").slice(-3000) || "Nothing to show yet."; if (end) think.scrollTop = think.scrollHeight; }
      facts.hidden = think.hidden;
      const used = live.ctx_used || r.ctx_used;
      facts.textContent = (live.tps ? `${Math.round(live.tps)} tokens a second. ` : "") + (used ? `It has used ${kctx(used)} of the ${kctx(live.num_ctx || r.num_ctx)} it can keep in mind.` : "");
      if (asked) asked.tick();
      if (sv && words) sv.say(words);
    }
    function draw() {
      const a = s && s.asks[0], waiting = runs().filter((x) => x.status === "queued" && x.id !== r.id);
      if (s && s.usual && !sc) { sc = scale(s.usual); fill(scaleBox, sc.node); }
      scaleBox.hidden = r.status === "queued";
      if (a ? !asked || asked.id !== a.id : asked || !node.firstChild) { asked = a ? Object.assign(askCard(a, true), { id: a.id }) : null; fill(node, asked ? asked.node : card, hint); }
      hint.hidden = !!a;
      hint.textContent = alerts && alerts.configured && !alerts.problem ? "You can close this. Discord will ping you when it finishes or needs you." : r.status === "queued" ? "You can close this. It starts by itself." : "You can close this. It keeps working without you.";
      fill(next, waiting.map((x) => el("div", { class: "next" }, ic("clock", "s"), el("span", { class: "grow cut", text: `Then: ${x.title || x.prompt}` }), btn("Remove", async () => { await api("POST", `/api/runs/${x.id}/cancel`).catch((e) => toast(e.message)); refresh(); }, { cls: "small quiet" }))));
      words_();
    }

    // new steps and what it is doing come in over one open connection
    let es = null, timer = null, over = false;
    const clockT = setInterval(words_, 1000);
    const end = () => { over = true; clearInterval(clockT); clearTimeout(timer); if (es) es.close(); };
    cleanup.push(end);
    const finish = () => { end(); stories.delete(r.id); refresh(); setTimeout(() => { if (alive) refresh(); }, 5000); };   // a rebuild queues its second run just after
    const reload = async () => {
      timer = null;
      try { s = await getStory(r.id); } catch { return; }
      if (over) return;
      Object.assign(r, { status: s.run.status, started: s.run.started, ctx_used: s.run.ctx_used });
      if (!active(r)) return finish();
      if (sv) sv.set(s);
      draw();
    };
    (async () => {
      await reload();
      if (over || !alive) return;
      es = new EventSource(`/api/runs/${r.id}/events?after=${s ? s.last : 0}`);
      es.addEventListener("step", (e) => {
        const x = JSON.parse(e.data);
        if (!timer) timer = setTimeout(reload, 250);
        if (x.kind === "tool_result" && x.tool === "record_finding") refresh();
      });
      es.addEventListener("state", (e) => {
        const d = JSON.parse(e.data), began = r.status === "queued" && d.run.status === "running";
        live = d.live || {}; far = d.far; words = d.say || "";
        if (active(d.run)) { Object.assign(r, d.run); if (began && !timer) timer = setTimeout(reload, 250); words_(); }
      });
      es.addEventListener("end", finish);
    })();
    draw();
    return { id: r.id, node, draw, end };
  }

  const machine = (r) => (r.vm && !active(r) ? vmAfter(r.vm, refresh) : null);       // the virtual machine it worked in, to look at

  // ---------------------------------------------------------------- the main column
  const col = el("div", { class: "col" });
  let now = null, view_ = null;     // the live part and the rest of the run on screen
  const youAsked = (r) => (r.title ? el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), el("span", {}, el("b", { text: app ? "You asked for: " : "You asked: " }), r.title)), el("pre", { class: "exact", text: r.prompt, tabindex: 0 }))
    : el("p", { class: "asked" }, el("b", { text: app ? "You asked for: " : "You asked: " }), r.prompt));
  function other(list, text) {      // earlier and newer questions, folded away
    if (!list.length) return null;
    return el("details", { class: "earlier" }, el("summary", {}, ic("chev", "s"), text), el("div", { class: "old" }, list.map((r) => el("a", { href: `#/p/${pid}/r/${r.id}` }, el("span", { class: "asked" }, el("b", { text: "You asked: " }), r.title || r.prompt),
      el("span", { class: "oldh" }, active(r) ? "Working on it" : r.stopped ? r.stopped.text : inline(r.head || "It finished.")), el("span", { class: "fine", text: r.finished ? words(plural(r.n_steps || 0, "step"), ago(r.finished)) : "" })))));
  }
  function empty() {
    const n = p.files.length;
    return el("div", { class: "blank" }, el("h2", { class: "headline", text: app ? "What should it do?" : n ? "What do you want to know?" : "Add a file, or just ask" }),
      el("p", { class: "soft", text: app ? "Describe the app in the box below. You can add sample files too." : n ? `${n === 1 ? p.files[0].name + " is" : plural(n, "file") + " are"} ready. Ask about ${n === 1 ? "it" : "them"} below.` : "Drop a firmware image, program, recording or app anywhere on this page." }),
      el("div", { class: "starters" }, app ? [] : FILE_IDEAS.map(([t, full]) => el("button", { type: "button", class: "pill", text: t, onclick: () => ask.put(full) })), btn("Add files", () => picker.click(), { cls: "small", icon: "clip" })));
  }
  function drawTalk() {
    if (now) { now.end(); now = null; }
    view_ = null; vsig = ""; here.rid = null; drawNeeds();
    ask.hints([], null);
    if (col.firstChild !== tk.node) { fill(col, tk.node); tk.toLast(); }
  }
  function drawMain() {
    drawTop();
    if (talking) return drawTalk();
    if (app) return drawVersions();
    const r = current(), all = runs();
    here.rid = r ? r.id : null; drawNeeds();
    ask.hints(!r || active(r) ? [] : [...(r.stopped && r.stopped.again ? [CARRY_ON] : []), ...(r.answer ? ASK_NEXT : [])], active(r || {}) || working());
    if (!r) { view_ = null; return fill(col, empty()); }
    const key = r.id + "|" + active(r);
    if (view_ && view_.key === key) { view_.update(r); return; }
    if (now) { now.end(); now = null; }
    const i = all.findIndex((x) => x.id === r.id), sv = storyView(r), top = el("div"), body = el("div"), below = el("div"), nextUp = el("div");
    view_ = { key, update(nr) {
      Object.assign(r, nr);
      const list = runs(), k = list.findIndex((x) => x.id === r.id), later = list.slice(k + 1), work = later.find((x) => x.status === "running") || later.find(active);
      const was = $("details", top), open = was && was.open;
      fill(top, other(list.slice(0, k), plural(k, "earlier question")));
      if (open && $("details", top)) $("details", top).open = true;
      fill(below, !active(r) && work ? el("a", { class: "card nextq", href: `#/p/${pid}/r/${work.id}` }, el("span", { class: "pad on" }), el("span", { class: "grow" }, el("b", { text: "It’s on your next question now" }), el("small", { class: "cut", text: work.title || work.prompt })), ic("chev", "s"))
        : !active(r) ? other(later, plural(later.length, "newer question")) : null);
      const k2 = JSON.stringify([!!now, tk.s.plan]);
      if (k2 !== view_.k2) { view_.k2 = k2; fill(nextUp, now ? null : tk.card()); }
      if (now) now.draw();
      else { const sig = JSON.stringify([r.answer, r.error, r.head, r.vm, Object.keys(p.refs).length, p.findings.map((f) => f.id)]); if (sig !== view_.sig) { view_.sig = sig; fill(body, answer(r), machine(r)); } }
    } };
    if (active(r)) { now = nowView(r, sv); body.append(now.node); } else sv.load().catch(() => {});
    fill(col, top, youAsked(r), below, body, nextUp, sv.node);
    view_.update(r);
  }

  // app projects: every request with the version it led to, newest first
  let opened = new Set(), vsig = "";
  const byHand = (s) => (/^restored v\d+$/.test(s) ? `Back to version ${s.slice(10)}` : /^before restoring v\d+$/.test(s) ? "Saved before going back" : capital(s));
  function drawVersions() {
    const vs = p.versions || [], w = working(), byRun = new Map();
    for (const v of vs) if (v.run_id && !byRun.has(v.run_id)) byRun.set(v.run_id, v);
    here.rid = w ? w.id : null; drawNeeds();
    const last = runs().filter((r) => !active(r)).pop();
    ask.hints(w || !last ? [] : last.stopped && last.stopped.again ? [CARRY_ON] : NEXT_APP, w);
    if (!w && now) { now.end(); now = null; vsig = ""; }
    if (w && (!now || now.id !== w.id)) { if (now) now.end(); now = null; vsig = ""; }
    const items = [...p.runs.filter((r) => !active(r)).map((r) => ({ at: r.finished || r.created, r, v: byRun.get(r.id) })), ...vs.filter((v) => !v.run_id).map((v) => ({ at: v.created, v }))].sort((a, b) => b.at - a.at);
    const vmRun = w ? null : p.runs.filter((r) => r.vm && !active(r)).sort((a, b) => b.id - a.id)[0];
    const sig = JSON.stringify([items.map((x) => [x.r && x.r.id, x.v && x.v.n, x.r && x.r.status]), w && w.id, vmRun && vmRun.vm, tk.s.plan]);
    if (now) now.draw();
    if (sig === vsig) return;
    vsig = sig;
    let live = null;
    if (w) {
      const sv = storyView(w);
      if (!now) now = nowView(w, sv);
      live = [youAsked(w), now.node, sv.node];
    }
    const rows = items.map(({ r, v, at: when }, i) => {
      const id = v ? "v" + v.n : "r" + r.id, top = v && v.n === vs[0].n, inner = el("div", { class: "steps" });
      const d = el("details", { class: "part" + (i === 0 ? " first" : "") + (i === items.length - 1 ? " last" : "") + (top ? " found" : "") + (r && r.stopped ? " dead" : ""), ontoggle: () => {
        if (!d.open) { opened.delete(id); return; }
        opened.add(id);
        if (inner.firstChild) return;
        const sv = r && storyView(r);
        fill(inner, r ? [r.stopped ? el("p", { class: "soft", text: r.stopped.text }) : answer(r)] : el("p", { class: "soft", text: /^restored/.test(v.summary) ? "The same files as that version." : /^before /i.test(v.summary) ? "The files as they were just before that." : "Files you put in yourself." }),
          v && changed(v), v && !top ? btn("Go back to this version", async () => {
            try { await api("POST", `${at}/versions/${v.n}/restore`); toast(`Back to version ${v.n}. Nothing newer is lost.`); refresh(); } catch (e) { toast(e.message); }
          }, { cls: "small" }) : null, sv && sv.node);
        if (sv) sv.load().catch(() => {});
      } }, el("summary", { class: "psum" }, el("i", { class: "via" }), r && r.stopped && branch(),
        el("span", { class: "pt" }, v && el("b", { class: "fnd", text: `Version ${v.n}` }), el("span", { class: "clamp", text: r ? (r.stopped ? r.stopped.text : r.title || r.prompt) : byHand(v.summary) })), el("span", { class: "pm" }, ago(when), ic("chev", "s"))), inner);
      if (opened.has(id)) d.open = true;
      return d;
    });
    fill(col, live, !w && tk.card(), vmRun && machine(vmRun), rows.length ? el("section", { class: "versions" }, el("div", { class: "sect" }, el("h2", { class: "h2", text: "Versions" })), rows) : w ? null : empty());
  }

  /* Which files a version changed, and line by line how. */
  function changed(v) {
    const box = el("div"), d = el("details", { class: "det", ontoggle: async () => {
      if (!d.open || box.firstChild) return;
      fill(box, el("p", { class: "soft", text: "Loading…" }));
      try {
        const list = await api("GET", `${at}/versions/${v.n}/changes`), n = (f) => (f.what === "changed" ? [f.plus && `${plural(f.plus, "line")} more`, f.minus && `${plural(f.minus, "line")} less`].filter(Boolean).join(", ") || "changed" : f.what === "added" ? "new" : "deleted");
        fill(box, list.length ? list.slice(0, 200).map((f) => { const head = [el("span", { class: "mono", text: f.path }), el("span", { class: "fine", text: n(f) })];
          return f.diff && f.what !== "added" ? el("details", { class: "det chg" }, el("summary", {}, ic("chev", "s"), head), el("pre", { class: "exact diff" }, f.diff.split("\n").map((x) => el("span", { class: x[0] === "+" ? "plus" : x[0] === "-" ? "minus" : x.startsWith("@@") ? "at" : null, text: (x.startsWith("@@") ? "…" : x) + "\n" })))) : el("p", { class: "chg" }, head); })
          : el("p", { class: "soft", text: "Nothing, the files are the same." }));
      } catch (e) { fill(box, el("p", { class: "bad", text: e.message })); }
    } }, el("summary", {}, ic("chev", "s"), "What changed"), box);
    return d;
  }

  // ---------------------------------------------------------------- the box to ask in
  const picker = el("input", { type: "file", multiple: true, hidden: true, onchange: async () => { await upload([...picker.files]); picker.value = ""; } });
  const codePicker = el("input", { type: "file", multiple: true, hidden: true, onchange: async () => { await upload([...codePicker.files], true); codePicker.value = ""; } });
  const upMsg = el("p", { class: "startmsg", role: "status", hidden: true });
  /* code: the files are (part of) the app itself, not something for it to work with */
  async function upload(list, code) {
    const say = (t, bad) => { upMsg.hidden = !t; upMsg.textContent = t; upMsg.className = "startmsg" + (bad ? " bad" : ""); };
    let saved = "";      // the server may change a name a little, for example its spaces
    if (code && working()) return toast("It’s changing the app right now. Wait for it, or stop it first.");
    let version = null;
    for (const f of list) {
      say(`Uploading ${f.name}…`);
      try { ({ name: saved, version } = await sendFile(code ? `${at}/source?more=${f !== list[list.length - 1]}` : `${at}/files`, f, (x) => say(`Uploading ${f.name}, ${Math.round(100 * x)}%`))); }
      catch (e) { say(`${f.name} was not added. ${e.message}`, true); refresh(); return; }
      if (!alive) return;
      await autoName(nameFromFile(f.name));
    }
    say(""); toast(code ? (version ? `Your code is in, as version ${version}.` : "That’s the same code it already has.") : list.length === 1 ? `Added ${saved}.` : `Added ${list.length} files.`);
    files.list = null; refresh();
  }
  const ask = (() => {
    let tell = true;       // while it works: tell it right away, or ask when it is done
    const q = el("textarea", { class: "askin", rows: 1, "aria-label": app ? "What should change?" : "Ask a follow-up", oninput: () => fit(), onkeydown: (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && (e.ctrlKey || e.metaKey || mouse.matches)) { e.preventDefault(); if (!go.disabled) send(); }
    } });
    /* What the box does: talk, or give it work. */
    const mode = (on, text) => el("button", { type: "button", class: "pill" + (on === talking ? " on" : ""), "aria-pressed": String(on === talking), onclick: () => { toTab(on ? "talk" : "main"); q.focus(); } }, ic(on ? "talk" : "wave", "s"), el("span", { text }));
    const go = el("button", { type: "button", class: "btn main small", onclick: () => send() }), sugs = el("div", { class: "sugs" });
    const fit = () => { q.style.height = "auto"; q.style.overflowY = q.scrollHeight > 200 ? "auto" : "hidden"; q.style.height = q.scrollHeight ? Math.min(q.scrollHeight, 200) + "px" : ""; mark(); };
    const mark = () => { const empty = !q.value.trim() && !(talking && tk.picked()); go.disabled = false; go.classList.toggle("notyet", empty); go.setAttribute("aria-disabled", String(empty)); };
    async function send() {
      const text = q.value.trim();
      if (talking && (text || tk.picked())) {
        if (tk.s.busy) return toast("It’s still answering. Wait for it, or stop it first.");
        go.disabled = true;
        try { await tk.say(text); q.value = ""; autoName(nameFromText(text)); } catch (e) { toast(e.message); }
        return fit();
      }
      if (!text) return q.focus();       // grey while the box is empty, but a tap leads there
      let w = working();
      go.disabled = true;
      try {
        if (w && tell) {
          try {
            await api("POST", `/api/runs/${w.id}/say`, { prompt: text });
            q.value = ""; fit(); toast("It reads that before its next step.");
            if (current() !== w) location.hash = `#/p/${pid}/r/${w.id}`;
            return;
          } catch (e) { if (e.status !== 409) throw e; w = null; }        // it has just finished: then it is the next question
        }
        const r = await api("POST", `${at}/runs`, { prompt: text });
        q.value = ""; fit();
        await autoName(nameFromText(text));
        if (w) { toast("In line. It starts after this one."); refresh(); }
        else if (app) { runId = null; refresh(); toTab("main"); }
        else location.hash = `#/p/${pid}/r/${r.id}`;
        poll();
      } catch (e) { toast(e.message); fit(); }
    }
    return { node: el("div", { class: "ask" }, el("div", { class: "askw" }, upMsg, sugs, el("div", { class: "askb" }, iconb("clip", "Add files", () => picker.click()), q, go), picker, app && codePicker)), fit, mark, focus: () => { if (mouse.matches) q.focus({ preventScroll: true }); },
      put: (t) => { toTab("main"); q.value = t; fit(); q.focus(); q.setSelectionRange(t.length, t.length); },
      hints: (list, busy) => {
        if (talking) {
          const last = tk.s.rows[tk.s.rows.length - 1];
          fill(sugs, p.undecided && !p.runs.length ? null : [mode(true, "Plan it"), mode(false, app ? "Build" : "Ask")], el("span", { class: "fine", text: p.undecided && !p.runs.length ? "Nothing starts until you say so." : "Planning changes nothing." }));
          q.placeholder = last && last.asked && last.who === "model" && !tk.s.busy ? "Or write your own" : last ? "Say something" : "What do you have in mind?";
          q.setAttribute("aria-label", q.placeholder); go.textContent = "Send";
          return mark();
        }
        const when = (text, on) => el("button", { type: "button", class: "pill" + (tell === on ? " on" : ""), "aria-pressed": String(tell === on), text, onclick: () => { tell = on; ask.hints(list, busy); q.focus(); } });
        fill(sugs, busy ? [when("Tell it now", true), when("Ask it after this", false)] : [tk.s.can && mode(true, "Plan it"), ...list.map(([t, full]) => el("button", { type: "button", class: "pill", text: t, onclick: () => ask.put(full) }))]);
        q.placeholder = busy && tell ? "Tell it something" : app ? (p.runs.length || (p.versions || []).length ? "What should change?" : "Describe the app") : p.runs.length ? "Ask a follow-up" : "Ask a question";
        q.setAttribute("aria-label", q.placeholder);
        go.textContent = busy ? (tell ? "Tell it" : "Queue") : app ? "Build" : "Ask"; mark();
      } };
  })();

  // ---------------------------------------------------------------- side panel; on a phone its tabs sit at the top and steps slide up
  const sideTabs = { plan: "Prompt" };
  Object.assign(sideTabs, app ? { prev: p.platform === "web" ? "Preview" : "Use it", files: "Files", hw: "Hardware" } : { finds: "Findings", files: "Files", hw: "Hardware" });
  const wanted = { talk: "talk", plan: tk.s.plan ? "plan" : "talk", findings: "finds", files: "files", hardware: "hw", app: "prev", versions: "main", chat: "main" }[tab];
  const versions_ = (p.versions || []).length;
  let sideTab = sideTabs[wanted] ? wanted : talking && tk.s.plan ? "plan" : app ? (talking && !versions_ ? "files" : "prev") : !p.runs.length && p.files.length ? "files" : "finds", picked = null, hwOn = false, plugged = false, vmLook = null;
  let phoneTab = wanted && (wanted === "main" || wanted === "talk" || sideTabs[wanted]) ? wanted : talking ? "talk" : app && versions_ && !working() && !tk.card() ? "prev" : "main";
  const phead = el("div", { class: "phead" }), pbody = el("div", { class: "pbody" }), ptabs = el("div", { class: "ptabs" });
  const panel = el("aside", { class: "panel", "aria-label": app ? "Preview and files" : "Findings, files and hardware" }, phead, pbody), cols = el("div", { class: "cols" + (app ? " appc" : "") });
  const bodies = Object.fromEntries(Object.keys(sideTabs).map((k) => [k, k === "plan" ? tk.planNode : el("div", { class: k === "prev" ? "prevbox" : "" })])), stepBox = el("div");
  const count = (k) => (k === "finds" ? p.findings.length : 0);

  function drawTabs() {
    const names = Object.entries(sideTabs).filter(([k]) => (k !== "hw" || hwOn) && (k !== "plan" || tk.s.plan)), t = (k, text, on, go) => el("button", { type: "button", class: "ptab" + (on ? " on" : ""), "aria-pressed": String(on), onclick: go }, text, count(k) ? el("span", { class: "n", text: count(k) }) : null);
    fill(phead, names.map(([k, text]) => t(k, text, sideTab === k && !picked, () => openSide(k))), el("span", { class: "grow" }),
      app && p.platform === "web" && sideTab === "prev" && (p.versions || []).length ? el("a", { class: "btn small quiet", href: `${at}/app/index.html?v=${p.versions[0].n}`, target: "_blank", rel: "noopener noreferrer", title: "Open in its own tab", "aria-label": "Open in its own tab" }, ic("ext", "s"), el("span", { class: "wide", text: "Open in its own tab" })) : null,
      !app && btn("Hide", () => { sideShut(true); picked = null; drawSide(); }, { cls: "small quiet" }));
    const w = working(), main = app ? "Versions" : w && current() && current().id === w.id ? "Now" : "Answer", mainTab = t("main", main, phoneTab === "main", () => toTab("main"));
    const talked = tk.s.rows.length > 0 || talking, bare = talked && !p.runs.length && !(p.versions || []).length;       // so far you only talked: nothing to see in some tabs
    const one = (k) => names.some((x) => x[0] === k) && t(k, k === "prev" && p.platform === "web" ? "App" : sideTabs[k], phoneTab === k, () => toTab(k)), rest = (k) => (!bare || phoneTab === k) && one(k);
    fill(ptabs, talked && t("talk", "Plan it", phoneTab === "talk", () => toTab("talk")), one("plan"), app && rest("prev"), (!bare || phoneTab === "main") && mainTab, !app && rest("finds"), one("files"), one("hw"));
    const shut = !app && sideShut();
    cols.classList.toggle("shut", shut); cols.classList.toggle("full", phoneTab !== "main" && phoneTab !== "talk"); cols.classList.toggle("talky", talking);
    sideBtn.hidden = !shut; sideBtn.lastChild.textContent = `Findings ${p.findings.length || ""}`.trim();
  }
  function drawSide() {
    drawTabs();
    const body = picked && !phone.matches ? stepBox : bodies[sideTab];
    if (pbody.firstChild !== body) { fill(pbody, body); pbody.scrollTop = 0; }
    pbody.classList.toggle("bare", body === bodies.prev);
    document.querySelectorAll("[data-step]").forEach((b) => b.classList.toggle("on", +b.dataset.step === picked));
  }
  const setHash = () => { const r = current(), t = { finds: "findings", files: "files", hw: "hardware", prev: "app", talk: "talk", plan: "plan" }[phoneTab]; history.replaceState(null, "", `#/p/${pid}${!app && !talking && runId && r ? "/r/" + r.id : ""}${t ? "/" + t : ""}`); here.hash = location.hash; };
  function toTab(k) {
    const was = talking, mid = k === "main" || k === "talk";
    phoneTab = k; picked = null;
    if (mid) talking = k === "talk"; else sideTab = k;
    if (mid || phone.matches) setHash();
    load(sideTab);
    if (was !== talking) drawMain();
    drawSide();
    if (talking && k === "talk") tk.toLast();
  }
  function openSide(k) { if (sideShut()) sideShut(false); picked = null; sideTab = k; if (phone.matches) phoneTab = k; load(k); drawSide(); }
  function load(k) { if (k === "files" && !files.list) drawFiles(); if (k === "prev") drawPreview(); }

  // ---- findings
  function drawFindings() {
    if (app) return;
    const live = working(), list = live ? p.findings.slice().reverse() : p.findings, r = current();
    fill(bodies.finds, live && el("p", { class: "fine lead", text: "These appear as it works. They stay even if you stop it." }), list.length ? list.map(findingCard)
      : el("div", { class: "blank side" }, el("h3", { class: "h2", text: "No findings yet" }), el("p", { class: "soft", text: "When it has proof of something, it shows up here together with the line that proves it." })));
    function findingCard(f) {
      const pr = f.proof, old = r && f.run_id < r.id;
      const node = el("article", { class: "fcard", id: "finding-" + f.id }, f.unsure && el("span", { class: "unsure", text: f.confidence === "low" ? "Only a guess" : "Not certain yet" }), el("h3", { text: f.title }),
        pr ? el("button", { type: "button", class: "proof", "data-step": pr.step, onclick: () => showStep(pr.step) }, el("span", { class: "mono", text: pr.line }), el("span", { class: "from", text: pr.n ? `step ${pr.n}: ${pr.say}` : pr.say })) : null,
        el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), "Details"), linked(md(f.detail), f.run_id),
          f.also.length ? el("p", { class: "alsoby" }, "Also backed by ", f.also.map((a) => chip(a.step, f.run_id))) : null, old ? el("p", { class: "fine" }, "From ", el("a", { class: "link", href: `#/p/${pid}/r/${f.run_id}`, text: "an earlier question" }), ".") : null,
          el("div", { class: "under" }, btn("Copy", () => copy(`${f.title}\n\n${f.detail}${pr ? "\n\n" + pr.line : ""}`), { cls: "small quiet" }), btn("Delete", () => {
            const was = p.findings; p.findings = was.filter((x) => x !== f); hidden.add(f.id); drawFindings(); drawTabs();
            undoable("Finding deleted.", () => { hidden.delete(f.id); refresh(); }, async () => { await api("DELETE", `/api/findings/${f.id}`); });
          }, { cls: "small quiet" }))));
      return node;
    }
  }
  const hidden = new Set();       // findings on their way out, until Undo is over
  function showFinding(id) {
    const d = $("dialog.sheet"); if (d) d.close();
    openSide("finds");
    const f = document.getElementById("finding-" + id);
    if (!f) return;
    f.scrollIntoView({ block: "nearest" }); f.classList.remove("hit"); void f.offsetWidth; f.classList.add("hit");
  }

  // ---- one step
  const LONG = { code: "The script it ran", content: "What it wrote", old: "The text it replaced", new: "The new text", script: "The script it ran", commands: "The commands it gave" };
  function argsView(a) {
    const text = (v) => (typeof v === "string" ? v : JSON.stringify(v, null, 1)), all = Object.entries(a || {}).map(([k, v]) => [k, text(v)]);
    const long = all.filter(([k, v]) => v.length > 120 || v.includes("\n")), short = all.filter((x) => !long.includes(x));
    return [short.length ? el("dl", { class: "args" }, short.map(([k, v]) => [el("dt", { text: k.replace(/_/g, " ") }), el("dd", { class: "mono", text: v })])) : null,
      long.map(([k, v]) => el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), `${LONG[k] || capital(k.replace(/_/g, " "))} (${plural(v.split("\n").length, "line")})`), el("pre", { class: "exact", text: v, tabindex: 0 })))];
  }
  /* The output, with the lines that prove something marked. */
  function output(s) {
    const pre = el("pre", { class: "out", tabindex: 0, "aria-label": "Output of this step" }), lines = (s.text || "(no output)").split("\n"), hl = [...new Set(s.marks.filter((m) => m.line != null).map((m) => m.line))].sort((a, b) => a - b);
    let from = 0;
    for (const n of hl) {
      if (n >= lines.length) break;
      if (n > from) pre.append(el("span", { class: "ln", text: lines.slice(from, n).join("\n") }));
      pre.append(el("span", { class: "ln hl", text: lines[n] || " " })); from = n + 1;
    }
    if (from < lines.length) pre.append(el("span", { class: "ln", text: lines.slice(from).join("\n") }));
    return pre;
  }
  async function showStep(id) {
    const small = phone.matches;
    picked = id;
    if (!small) { if (sideShut()) sideShut(false); fill(stepBox, el("p", { class: "soft", text: "Loading…" })); }
    drawSide();
    let s, st;
    try { s = await api("GET", `/api/steps/${id}`); st = await story(s.run_id).catch(() => null); } catch (e) { toast(e.message); picked = null; return drawSide(); }
    if (!alive || picked !== id) return;
    const list = st ? st.steps : [], i = list.findIndex((x) => x.id === id), me = list[i], cur = working() || current();
    const go = (x) => (x ? () => showStep(x.id) : null), nav = el("div", { class: "stepnav" }, btn("Previous step", go(list[i - 1]), { cls: "small", disabled: !list[i - 1] }), btn("Next step", go(list[i + 1]), { cls: "small", disabled: !list[i + 1] }));
    const backs = s.marks.map((m) => link(m.title, () => showFinding(m.finding))), pre = output(s);
    const node = [!small && btn(app ? `Back to ${sideTabs[sideTab].toLowerCase()}` : sideTab === "finds" ? "All findings" : `Back to ${sideTabs[sideTab].toLowerCase()}`, () => { picked = null; drawSide(); }, { cls: "small quiet backb", icon: "back" }),
      el("h2", { class: "h2", text: me ? me.say : s.say }), el("p", { class: "soft" }, me ? `Step ${me.n} of ${list.length}. ` : "", "Used ", el("span", { class: "mono", text: s.tool }), s.ms != null ? ` for ${s.ms < 950 ? (s.ms / 1000).toFixed(1) + " s" : took(s.ms / 1000)}.` : ".", !app && cur && s.run_id !== cur.id && p.runs.length > 1 ? " From another question." : ""),
      pre, s.more ? el("p", { class: "fine", text: "This is only the first part of a very long output." }) : null,
      s.images.map((x) => el("img", { class: "shot", loading: "lazy", alt: "Screenshot from this step", src: `${at}/image?path=${encodeURIComponent(x)}` })),
      el("div", { class: "under" }, btn("Copy output", () => copy(s.text), { cls: "small quiet", icon: "copy" }), el("a", { class: "btn small quiet", href: `/api/steps/${id}/full`, download: `step-${me ? me.n : id}.txt` }, ic("down", "s"), "Download it")),
      backs.length ? el("div", { class: "backs" }, el("p", { class: "soft", text: "This backs up:" }), backs) : null, argsView(s.args),
      s.thinking || s.wrote ? el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), "What it was thinking"), s.wrote && el("p", { class: "think", text: s.wrote }), s.thinking && el("p", { class: "think", text: s.thinking })) : null, nav];
    if (small) {
      let d = $("dialog.sheet");
      if (!d) { d = openDialog("sheet", "Step", el("div", { class: "grab" }, el("span"), closeX()), el("div", { class: "pbody" })); d.onDone = () => { picked = null; drawSide(); }; }
      $(".grab span", d).textContent = me ? `Step ${me.n}` : "Step"; fill($(".pbody", d), node); $(".pbody", d).scrollTop = 0;
    } else { fill(stepBox, node); pbody.scrollTop = 0; }
    const mark = $(".hl", pre);
    if (mark) pre.scrollTop = Math.max(0, mark.offsetTop - pre.clientHeight / 3);
  }

  // ---- files
  async function drawFiles() {
    const at_ = bodies.files;
    let t;
    try { t = files.list = await api("GET", `${at}/tree`); } catch (e) { return fill(at_, el("p", { class: "bad", text: e.message })); }
    const raw = (f) => `${at}/raw?path=${encodeURIComponent(f.path)}`, html = (f) => /\.html?$/i.test(f.path);
    const row = (f, name = f.path) => { const n = el("div", { class: "frow" }, ic("file", "soft"), el("span", { class: "grow" }, el("b", { text: name }), el("small", { text: size(f.size) })),
      html(f) && f.path.startsWith("out/") && el("a", { class: "btn small", href: `${at}/view?path=${encodeURIComponent(f.path)}`, target: "_blank", rel: "noopener noreferrer", title: "Opens in a new tab, sealed off and offline", text: "Open" }),
      el("a", { class: "iconb", href: raw(f), "aria-label": `Download ${name}`, title: "Download" }, ic("down")),
      f.upload_id && iconb("trash", `Remove ${name}`, () => { n.hidden = true; undoable(`${name} removed.`, () => { n.hidden = false; }, async () => { await api("DELETE", `${at}/files/${f.upload_id}`); files.list = null; if (alive) refresh(); }); })); return n; };
    const part = (name, list, extra, cut_ = 0) => (list.length || extra ? [el("div", { class: "sect" }, el("h2", { class: "h2", text: name }), extra), list.slice(0, 200).map((f) => row(f, f.path.slice(cut_))), list.length > 200 && el("p", { class: "fine", text: `And ${list.length - 200} more.` })] : null);
    const ups = t.filter((f) => f.upload_id), from = (dir) => t.filter((f) => !f.upload_id && f.path.startsWith(dir + "/")), out = from("out"), dev = from("hardware"), pics = from("screens"), rest = t.filter((f) => !f.upload_id && !/^(out|hardware|vm|screens)\//.test(f.path));
    const more = (list, what) => list.length > 0 && el("details", { class: "det" }, el("summary", {}, ic("chev", "s"), `${plural(list.length, what[0])} ${what[1]}`), list.slice(0, 500).map((f) => row(f)));
    const zip = out.length > 1 || (app && out.length) ? el("a", { class: "btn small quiet", href: `${at}/app.zip` }, ic("down", "s"), "All as .zip") : null, addB = btn("Add files", () => picker.click(), { cls: "small", icon: "plus" });
    const added = [part(app ? "Files you gave it" : "You added", ups, addB), ups.length ? null : el("p", { class: "soft", text: app ? "Sample files or a description can help." : "No files yet." })];
    const mine = app && !p.rebuild && el("p", { class: "fine" }, out.length ? "Changed the code yourself? " : "Have code already? ", link(out.length ? "Put your version in" : "Put your code in", () => codePicker.click()), ". One zip takes the place of the whole app, single files go next to what’s there.");
    fill(at_, app ? [part("The app", out, zip, 4), mine, added] : [added, part("It made", out, zip, 4)], part("Copied from hardware", dev, null, 9), part("Copied from the virtual machine", from("vm"), null, 3),
      more(rest, ["file", app ? "it works with" : "it unpacked"]), more(pics, ["picture", "of what was on a screen"]));
  }

  // ---- hardware
  async function drawHardware() {
    let hw, al, vm, vs;
    try { [hw, al, vm, vs] = await Promise.all([hardware(), api("GET", `${at}/hardware`), machines(), api("GET", `${at}/vm`)]); } catch { return; }
    const own = hw.configured || al.allowed.length > 0, vmOn = vm.vms.length > 0 || !!vs.vm;
    if (!alive || !(own || vmOn)) return;
    hwOn = true; plugged = own;
    const allowed = new Map(al.allowed.map((d) => [d.id, d]));
    const save = async () => { try { await api("PUT", `${at}/hardware`, { devices: [...allowed.values()] }); } catch (e) { toast(e.message); } };
    const box = vmOn && vmBox(vm, vs, at, pid);
    vmLook = box && box.look;
    fill(bodies.hw, own && [el("h2", { class: "h2", text: "Hardware it can use" }), el("p", { class: "fine lead", text: "Reading never needs your OK. Anything that changes a device does." }), devicePicker(hw, allowed, save), autoSwitch(al.auto_approve)],
      box && box.node);
    drawTabs();
  }
  const autoSwitch = (on) => setrow("Change hardware without asking", "Off means it asks before every change.", sw(on, "Change hardware without asking", async (v) => {
    if (v && !await sure("Let it change hardware without asking?", "Writing flash, programming chips, typing on consoles and pausing chips will just happen when the model wants it.\n\nIt still saves a copy before it writes, copies drives read-only, and logs every action.", "Don’t ask me")) return false;
    await api("PUT", `${at}/hardware`, { auto_approve: v });
    drawHardware();
  }));

  // ---- preview of an app
  let shownVersion = null;
  function drawPreview() {
    if (!app) return;
    const v = (p.versions || [])[0], n = v ? v.n : 0;
    if (n === shownVersion) return;      // keep a preview that is in use
    shownVersion = n;
    if (!v) return fill(bodies.prev, el("div", { class: "blank side" }, el("h3", { class: "h2", text: "Nothing built yet" }), el("p", { class: "soft", text: "The first version shows up here when it’s finished." })));
    const ready = (title, text) => fill(bodies.prev, el("div", { class: "blank side" }, el("h3", { class: "h2", text: title }), el("p", { class: "soft", text }), el("a", { class: "btn main", href: `${at}/app.zip` }, ic("down", "s"), "Download it"),
      (p.looks || []).length > 0 && [el("h3", { class: "h2 seen", text: "How it looked in the last test" }), el("div", { class: "looks" }, p.looks.map((x) => { const src = `${at}/image?path=${encodeURIComponent(x)}`;
        return el("a", { href: src, target: "_blank", rel: "noopener", class: /-phone\.png$/.test(x) ? "narrow" : null, "aria-label": "Open this picture on its own" }, el("img", { class: "shot", loading: "lazy", alt: "The app in its last test", src })); }))]));
    const has = async (re, then) => { const t = await api("GET", `${at}/tree`).catch(() => null); if (t && alive && shownVersion === n) then(t.some((f) => re.test(f.path))); };
    if (p.platform === "web") {
      has(/^out\/index\.html$/, (yes) => yes || ready("Nothing to show yet", "This code has no index.html at its top, so it can’t open here as a page. Ask for one, or download the files."));
      return fill(bodies.prev, el("iframe", { class: "frame", src: `${at}/app/index.html?v=${n}`, sandbox: "allow-scripts allow-modals allow-downloads allow-forms", referrerpolicy: "no-referrer", title: "The app, sealed off and offline" }));
    }
    const how = { cli: "It runs in a terminal. README.md in the download says how.", server: "It runs on your server. README.md in the download says how.", desktop: "It’s a program with its own window, for Linux. The download has a .deb package and a README.md.", android: "The download has an .apk file. You can also have it installed on a phone that is plugged in, under Hardware." }[p.platform];
    ready(`Version ${n} is ready`, how);
    if (p.platform === "server") has(/^out\/(docker-)?compose\.ya?ml$/, (yes) => yes && ready(`Version ${n} is ready`, "It runs on your server with Docker. Unpack the download there and start it with “docker compose up -d”. README.md has the details."));
  }

  // ---------------------------------------------------------------- settings of this project
  function settings() {
    const name = el("input", { class: "find", maxlength: 100, value: p.name, autocomplete: "off", "aria-label": "Name" }), save = el("button", { class: "btn small main", text: "Save", hidden: true }), options = () => [...new Set(ideas().filter(Boolean))].filter((n) => n !== name.value);
    name.addEventListener("input", () => { save.hidden = !name.value.trim() || name.value.trim() === p.name; });
    const model = el("select", { class: "sel", "aria-label": "Model" }), ctx = el("select", { class: "sel", "aria-label": "How much it can keep in mind" }), gpu = el("input", { class: "find", type: "number", min: 0, max: 999, placeholder: "automatic", "aria-label": "Model layers on the graphics cards", value: p.num_gpu ?? "" });
    const patch = (body) => api("PATCH", at, body).then((np) => { Object.assign(p, { model: np.model, num_ctx: np.num_ctx, num_gpu: np.num_gpu }); toast("Saved. It counts from the next question."); }, (e) => toast(e.message));
    model.onchange = () => patch({ model: model.value }); ctx.onchange = () => patch({ num_ctx: +ctx.value }); gpu.onchange = () => patch({ num_gpu: gpu.value.trim() === "" ? -1 : +gpu.value });
    models().then((m) => { fill(model, m.models.map((x) => el("option", { value: x.name, text: `${pretty(x.name)} (${x.name}, ${gb(x.size)})` }))); model.value = p.model; fill(ctx, m.ctx_choices.map((c) => el("option", { value: c, text: kctx(c) + (c === m.default_ctx ? ", works best" : "") }))); ctx.value = p.num_ctx; },
      (e) => { fill(model, el("option", { text: e.message })); model.disabled = ctx.disabled = true; });
    const mcp = el("div"), hwRow = el("div");
    const drawMcp = (m) => fill(mcp, m.servers.map((s) => setrow(s.name, !s.enabled ? "Turned off in Setup." : s.error ? "It isn’t working right now." : s.on ? `${plural(s.on, "extra tool")}. What it sends there leaves RE Bench.` : "No tools ticked yet, see Setup.",
      sw(m.allowed.includes(s.id), `Use ${s.name}`, async (v) => { drawMcp(await api("PUT", `${at}/mcp`, { servers: v ? [...m.allowed, s.id] : m.allowed.filter((x) => x !== s.id) })); }))));
    api("GET", `${at}/mcp`).then(drawMcp, () => {});
    if (plugged) api("GET", `${at}/hardware`).then((al) => fill(hwRow, autoSwitch(al.auto_approve)), () => {});
    const d = openDialog("drawer", "Project settings", el("div", { class: "cardhead" }, el("h2", { class: "h2 grow", text: app ? "This app" : "This project" }), closeX()), el("div", { class: "drawbody" },
      el("form", { class: "nameform", onsubmit: async (e) => { e.preventDefault(); const n = name.value.trim(); if (!n) return; try { setName((await api("PATCH", at, { name: n })).name); save.hidden = true; toast("Renamed."); } catch (err) { toast(err.message); } } },
        el("label", {}, el("b", { text: "Name" })), el("div", { class: "nameline" }, name, save), link("Name it for me", () => { const o = options(); if (!o.length) return toast("Add a file or ask something first, then it can pick a name."); name.value = o[0]; name.dispatchEvent(new Event("input")); })),
      setrow("Use the web", "It looks things up. Your files are never uploaded.", sw(p.web_enabled !== 0, "Use the web", async (v) => { await api("PUT", `${at}/web`, { enabled: v }); p.web_enabled = v ? 1 : 0; })),
      setrow("Lock down the sandbox", "For files you don’t trust. Tools see only this project, and some run slower.", sw(p.sandbox_locked, "Lock down the sandbox", async (v) => { p.sandbox_locked = (await api("PUT", `${at}/lockdown`, { enabled: v })).enabled ? 1 : 0; drawTop(); })),
      hwRow, mcp, el("div", { class: "setrow stack" }, el("b", { text: "Model" }), model), el("div", { class: "setrow stack" }, el("b", { text: "How much it can keep in mind" }), el("small", { text: "More only helps very long jobs, and takes more memory." }), ctx),
      el("div", { class: "setrow stack" }, el("b", { text: "Model layers on the graphics cards" }), el("small", { text: "Leave this empty unless you’re tuning speed." }), gpu),
      el("div", { class: "setrow wrap" }, !app && el("a", { class: "btn small", href: `${at}/report.md`, text: "Export report" }), p.made && el("a", { class: "btn small", href: `${at}/app.zip`, text: app ? "Download the app" : "Download what it made" }),
        btn(app ? "Delete app" : "Delete project", async () => { d.close(); if (working()) return toast("It’s working right now. Stop it first."); await trashProjects([p], () => { if (location.hash === "#/projects") route(); else if (location.hash.split("/")[2] === String(pid)) location.hash = "#/projects"; }); }, { cls: "small danger" }))));
  }

  // ---------------------------------------------------------------- keeping it current
  let asking = false, again = false;
  async function refresh() {
    if (asking) { again = true; return; }
    asking = true;
    try {
      const [np] = await Promise.all([api("GET", at), tk.refresh()]);
      if (alive) {
        np.findings = np.findings.filter((f) => !hidden.has(f.id)); np.name = p.name; p = np;
        files.list = null;
        drawMain(); drawFindings(); drawPreview(); if (sideTab === "files") drawFiles();
        drawSide();
        if (p.unseen && document.visibilityState === "visible") seen();
      }
    } catch (e) { if (/trash|not found/i.test(e.message)) location.hash = "#/projects"; }
    asking = false;
    if (again) { again = false; refresh(); }
  }
  const seen = () => api("POST", `${at}/seen`).catch(() => {});
  let vmWas = null, ranWas = null;       // what the machine is doing for this project: when that changes, the page does too
  onBench = (h) => {
    if (vmLook) vmLook();
    const mine = h.busy.some((b) => b.project_id === pid && !b.talk), vm = JSON.stringify((h.vm || []).filter((u) => u.project_id === pid)), other = vmWas !== null && vm !== vmWas;
    const ran = h.busy.map((b) => b.run_id).join(), turn = (!ran || ran !== ranWas) && p.runs.some((r) => r.status === "queued");      // it may have had its turn between two looks
    vmWas = vm; ranWas = ran;
    if (other || turn || mine !== p.runs.some((r) => r.status === "running")) refresh();
  };
  const esc = (e) => { if (e.key === "Escape" && picked && !$("dialog[open]")) { picked = null; drawSide(); } };
  addEventListener("keydown", esc);
  const resized = () => { const d = $("dialog.sheet"); if (d) d.close(); drawSide(); };
  phone.addEventListener("change", resized);
  cleanup.push(() => { removeEventListener("keydown", esc); phone.removeEventListener("change", resized); });
  api("GET", "/api/alerts").then((a) => { alerts = a; if (alive && now) now.draw(); }, () => {});

  const mainc = el("div", { class: "mainc" }, el("div", { class: "scroll" }, col), ask.node);
  add(cols, mainc, panel);
  for (const t of ["dragover", "dragleave", "drop"]) cols.addEventListener(t, (e) => {
    if (!e.dataTransfer || ![...e.dataTransfer.types].includes("Files")) return;
    e.preventDefault(); cols.classList.toggle("over", t === "dragover");
    if (t === "drop" && e.dataTransfer.files.length) upload([...e.dataTransfer.files]);
  });
  drawMain(); drawFindings(); load(sideTab); if (app) drawPreview(); drawSide(); drawHardware();
  show(pbar, ptabs, cols);
  ask.fit();
  if (p.unseen) seen();
}
