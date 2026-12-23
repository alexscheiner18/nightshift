// The list of all projects: search, sort, rename, delete (with a way back).
"use strict";

const lastAt = (p) => p.last_at || p.created;
const SORTS = {
  new: ["Newest first", (a, b) => lastAt(b) - lastAt(a)],
  old: ["Oldest first", (a, b) => a.id - b.id],
  name: ["By name", (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" })],
  finds: ["Most findings", (a, b) => b.n_findings - a.n_findings || lastAt(b) - lastAt(a)],
};
const SHOWS = { mine: ["Mine", (p) => !isBench(p)], app: ["Apps", (p) => p.kind === "app" && !isBench(p)], bench: ["Benchmarks", isBench], all: ["All", () => true] };
const isEmpty = (p) => !p.last_run_id && !p.n_files && !p.n_findings && !p.talked;

/* One line that says where a project stands. b: its running run, a: its open question for you. */
function projectLine(p, b, a) {
  const app = p.kind === "app" ? words(PLATFORM_OF(p), p.n_versions && `version ${p.n_versions}`) + ". " : "";
  if (a) return "Needs your OK.";
  if (b) return b.say + ".";
  if (p.last_status === "queued") return "Waiting its turn.";
  if (p.last_stopped) return app + p.last_stopped.text + (p.n_findings ? ` ${plural(p.n_findings, "finding was", "findings were")} kept.` : "");
  if (p.last_head) return [app, ...inline(p.last_head)];
  if (p.talked && !p.last_run_id) return app + (p.planned ? "Planned. The prompt is ready to start." : "You’re still planning it.");
  return app + (p.n_files ? `${plural(p.n_files, "file")} added, nothing asked yet.` : "Empty. Nothing was asked.");
}

/* To the trash, with Undo. -> the ids that could not be deleted. */
async function trashProjects(list, changed) {
  const gone = [], stuck = [];
  for (const p of list) {
    try { await api("POST", `/api/projects/${p.id}/trash`); gone.push(p); } catch (e) { stuck.push([p, e]); }
  }
  if (gone.length) {
    toast(gone.length === 1 ? `${gone[0].name} deleted.` : `${gone.length} projects deleted.`, { label: "Undo", run: async () => {
      try { for (const p of gone) await api("POST", `/api/projects/${p.id}/restore`); } catch (e) { toast(e.message); }
      changed();
    } });
  } else if (stuck.length) toast(/active/.test(stuck[0][1].message) ? "It’s working right now. Stop it first." : stuck[0][1].message);
  changed();
  return gone.length;
}
/* Names a project could take: its first file, its first question. */
const nameIdeas = (p, prompts = []) => [...(p.files || []).slice(0, 2).map((f) => nameFromFile(f.name)), ...prompts.slice(0, 2).map(nameFromText)];

async function renderProjects() {
  const seq = routeSeq;
  let [all, gone] = await Promise.all([api("GET", "/api/projects"), api("GET", "/api/trash").catch(() => [])]);
  if (left(seq)) return;
  const st = { show: "mine", sort: "new", find: "", empty: false };
  try { Object.assign(st, JSON.parse(sessionStorage.getItem("projects") || "{}")); } catch {}
  if (!SORTS[st.sort]) st.sort = "new";
  if (!SHOWS[st.show]) st.show = "mine";
  let picking = false, picked = new Set(), alive = true;
  cleanup.push(() => { alive = false; });

  const find = el("input", { class: "find", type: "search", placeholder: "Search names and answers", "aria-label": "Search projects", value: st.find, oninput: () => { st.find = find.value; changed(); } });
  const pills = el("div", { class: "chips" });
  const sort = el("select", { class: "sel", "aria-label": "Sort by", onchange: () => { st.sort = sort.value; changed(); } }, Object.entries(SORTS).map(([k, [t]]) => el("option", { value: k, text: t })));
  sort.value = st.sort;
  const select = btn("Select", () => { picking = !picking; picked.clear(); draw(); }, { cls: "small quiet" });
  const note = el("div"), list = el("div", { class: "card plist" }), trash = el("div");

  const running = () => new Map(((bench && bench.busy) || []).map((b) => [b.project_id, b]));
  const asking = () => new Map(((bench && bench.approvals) || []).map((a) => [a.project_id, a]));
  function shown() {
    const t = st.find.trim().toLowerCase();
    return all.filter((p) => SHOWS[st.show][1](p) && (t || st.empty || picking || !isEmpty(p))
      && (!t || [p.name, p.last_prompt, p.last_answer, p.last_head].some((x) => (x || "").toLowerCase().includes(t)))).sort(SORTS[st.sort][1]);
  }
  function changed() {
    try { sessionStorage.setItem("projects", JSON.stringify(st)); } catch {}
    const ids = new Set(shown().map((p) => p.id));      // Delete acts on what you can see, never on something hidden
    [...picked].forEach((id) => ids.has(id) || picked.delete(id));
    draw();
  }
  async function reload() {
    try { [all, gone] = await Promise.all([api("GET", "/api/projects"), api("GET", "/api/trash")]); } catch {}
    if (alive) changed();
  }
  const drop = async (ps) => { await trashProjects(ps, reload); picking = false; picked.clear(); draw(); };

  function row(p, busy, ask) {
    const b = busy.get(p.id), a = ask.get(p.id), queued = p.last_status === "queued" && !b;
    const kind = a ? "wait" : b || queued ? "work" : p.last_status === "failed" ? "bad" : p.unseen ? "work" : "none";
    const when = () => el("span", { class: "when" }, dot(kind), el("span", { text: b || a ? "Now" : queued ? "In line" : ago(lastAt(p)) }));
    const tick = picking && el("button", { type: "button", role: "checkbox", class: "tick", "aria-checked": String(picked.has(p.id)), "aria-label": `Select ${p.name}`, disabled: !!b || queued,
      onclick: () => { if (!picked.delete(p.id)) picked.add(p.id); draw(); } }, box(picked.has(p.id)));
    const rename = async () => {
      let full = p;
      try { full = await api("GET", `/api/projects/${p.id}`); } catch {}
      renameDialog(p, nameIdeas(full, (full.runs || []).map((r) => r.prompt).reverse()), () => reload());
    };
    const menu = () => {      // a phone has room for one button per row
      const pick = (icon, text, act) => el("button", { type: "button", class: "prow", onclick: () => { d.close(); act(); } }, ic(icon), el("b", { text }));
      const d = openDialog("sheet", p.name, el("div", { class: "grab" }, el("span", { class: "cut", text: p.name }), closeX()),
        el("div", { class: "sheetl" }, pick("pen", "Rename", rename), pick("trash", "Delete", () => drop([p]))));
    };
    return el("div", { class: "item" }, tick,
      el("a", { class: "open", href: `#/p/${p.id}` }, ic(iconFor(p), "pi"), el("span", { class: "grow" }, el("span", { class: "nmr" }, el("span", { class: "nm", text: p.name }), when()), el("span", { class: "hd" }, projectLine(p, b, a))), when()),
      !picking && [iconb("pen", `Rename ${p.name}`, rename, "pc"), iconb("trash", `Delete ${p.name}`, () => drop([p]), "pc"), iconb("dots", `Rename or delete ${p.name}`, menu, "ph")]);
  }

  function draw() {
    const busy = running(), ask = asking(), rows = shown(), empty = all.filter((p) => isEmpty(p) && SHOWS[st.show][1](p));
    fill(pills, Object.entries(SHOWS).map(([k, [t]]) => el("button", { type: "button", class: "pill" + (st.show === k ? " on" : ""), "aria-pressed": String(st.show === k), text: t, onclick: () => { st.show = k; changed(); } })));
    select.lastChild.textContent = picking ? "Done" : "Select";
    if (picking) {
      const free = rows.filter((p) => !busy.has(p.id) && p.last_status !== "queued");
      fill(note, el("div", { class: "tidy on" }, el("span", { class: "grow", text: picked.size ? `${picked.size} selected` : "Tick the ones to delete." }),
        picked.size < free.length && btn("Select all", () => { free.forEach((p) => picked.add(p.id)); draw(); }, { cls: "small quiet" }),
        btn("Delete", () => drop(all.filter((p) => picked.has(p.id))), { cls: "small danger", disabled: !picked.size })));
    } else if (empty.length > 1 && !st.find.trim()) {
      fill(note, el("div", { class: "tidy" }, el("span", { class: "grow", text: st.empty ? `${empty.length} empty projects are in the list.` : `${empty.length} empty projects are tucked away.` }),
        btn(st.empty ? "Hide them" : "Show them", () => { st.empty = !st.empty; changed(); }, { cls: "small quiet" }), btn("Delete all", () => drop(empty), { cls: "small quiet" })));
    } else { fill(note); if (empty.length === 1 && !st.find.trim() && !st.empty) rows.push(...empty.filter((p) => !rows.includes(p))); }
    fill(list, rows.length ? rows.map((p) => row(p, busy, ask)) : el("p", { class: "soft nothing", text: st.find.trim() ? "Nothing matches. Try fewer letters, or pick All."
      : st.show === "bench" ? "No benchmark runs." : st.show === "app" ? "No apps yet. Pick “Build an app” on Home to make one." : "No projects yet. Start one on Home." }));
    fill(trash, gone.length ? el("details", { class: "card fold trash" }, el("summary", {}, ic("trash"), el("span", { class: "grow" }, "Recently deleted ", el("span", { class: "soft", text: String(gone.length) })), ic("chev", "s chev")),
      el("div", { class: "in" }, gone.map((p) => el("div", { class: "frow" }, el("span", { class: "grow" }, el("b", { text: p.name }), el("small", { text: `Gone for good in ${plural(p.days_left, "day")}` })),
        btn("Put back", async () => { try { await api("POST", `/api/projects/${p.id}/restore`); toast(`${p.name} is back.`); } catch (e) { toast(e.message); } reload(); }, { cls: "small" }),
        iconb("trash", `Delete ${p.name} for good`, async () => {
          if (!await sure("Delete it for good?", `${p.name}, with its files, answers, findings and notes. This can’t be undone.`, "Delete for good")) return;
          try { await api("DELETE", `/api/projects/${p.id}`); } catch (e) { toast(e.message); }
          reload();
        }))))) : null);
  }

  let key = null;
  onBench = (h) => {
    const k = JSON.stringify([h.busy.map((b) => [b.run_id, b.say]), h.approvals.map((a) => a.id)]), ids = h.busy.map((b) => b.run_id).join();
    if (k === key) return;
    const other = key === null || JSON.parse(key)[0].map((x) => x[0]).join() !== ids;
    key = k;
    if (other) reload(); else draw();
  };
  draw();
  show(el("div", { class: "page mid" }, el("h1", { class: "ptitle", text: "Projects" }),
    el("div", { class: "tools" }, find, pills, el("span", { class: "grow" }), select, sort), note, list, trash));
}
