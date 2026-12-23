"""Memory: what RE Bench's model carries from one run to the next.

The model itself never changes. Instead, like a notebook:
- notes: short lessons saved after each run (by the model, or by the user on the Memory page). Project notes are
  facts about one project's target (how to reach a device, quirks); general notes are techniques and pitfalls
  that apply anywhere. Relevant notes are put into the system prompt of every new run.
- search: every finished run (task + answer) and every finding is indexed, so the model can look up how a
  similar problem was solved before (the recall tool), across all projects.
The user can read, edit, delete and switch all of it off on the Memory page."""
import json
import re
import sqlite3
import time

import db

MAX_NOTE = 400
MAX_PROJECT_NOTES = 40
PROMPT_GENERAL = 10   # general notes shown per run (best matches to the task)
PROMPT_CHARS = 3500

db._conn.executescript("""
CREATE TABLE IF NOT EXISTS memories(
  id INTEGER PRIMARY KEY, project_id INTEGER, text TEXT NOT NULL, source_run INTEGER, author TEXT NOT NULL,
  created REAL NOT NULL, updated REAL NOT NULL, uses INTEGER NOT NULL DEFAULT 0, last_used REAL);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(text, tokenize='porter unicode61');
CREATE VIRTUAL TABLE IF NOT EXISTS past_fts USING fts5(kind UNINDEXED, ref UNINDEXED, project_id UNINDEXED,
  title, text, tokenize='porter unicode61');
""")

STOP = set("""the and for with that this from what which when where have has had are was were will would should
could into onto over under than then them they their there these those your you our out not but can its it's also
just only very more most some such each other about after before while using use used find found file files
tell show give please make sure does did done how why who all any one two get got let set see""".split())


def enabled() -> bool:
    r = db.one("SELECT value FROM settings WHERE key='memory_enabled'")
    return (r["value"] if r else "1") == "1"


def set_enabled(on: bool):
    db.ex("INSERT INTO settings(key,value) VALUES('memory_enabled',?) ON CONFLICT(key) DO UPDATE SET "
          "value=excluded.value", "1" if on else "0")


def _terms(text: str, n: int = 30) -> list[str]:
    seen, out = set(), []
    for w in re.findall(r"[A-Za-z0-9_]{3,}", text or ""):
        w = w.lower()
        if w in STOP or w.isdigit() or w in seen:
            continue
        seen.add(w)
        out.append(w)
        if len(out) >= n:
            break
    return out


def _match(text: str) -> str | None:
    t = _terms(text)
    return " OR ".join(f'"{w}"' for w in t) if t else None


# ---------------------------------------------------------------- notes

def notes(project_id: int | None = None, general: bool = False) -> list[dict]:
    if general:
        return db.q("SELECT * FROM memories WHERE project_id IS NULL ORDER BY id")
    return db.q("SELECT * FROM memories WHERE project_id=? ORDER BY id", project_id)


def _norm(t: str) -> set[str]:
    return set(_terms(t, 200))


def _duplicate(project_id, text) -> dict | None:
    a = _norm(text)
    if not a:
        return None
    rows = notes(general=True) if project_id is None else notes(project_id)
    for r in rows:
        b = _norm(r["text"])
        if b and len(a & b) / len(a | b) >= 0.75:
            return r
    return None


def add(text: str, project_id: int | None, author: str, source_run: int | None = None) -> tuple[int, bool]:
    """-> (note id, created?). Near-duplicates of an existing note are not added again."""
    text = " ".join(str(text).split())[:MAX_NOTE]
    if len(text) < 8:
        raise ValueError("note is too short")
    dup = _duplicate(project_id, text)
    if dup:
        return dup["id"], False
    now = time.time()
    nid = db.ex("INSERT INTO memories(project_id,text,source_run,author,created,updated) VALUES(?,?,?,?,?,?)",
                project_id, text, source_run, author, now, now)
    db.ex("INSERT INTO memory_fts(rowid,text) VALUES(?,?)", nid, text)
    if project_id is not None:  # keep the newest notes per project
        old = db.q("SELECT id FROM memories WHERE project_id=? ORDER BY id DESC LIMIT -1 OFFSET ?",
                   project_id, MAX_PROJECT_NOTES)
        for o in old:
            delete(o["id"])
    return nid, True


def update(nid: int, text: str, source_run: int | None = None):
    text = " ".join(str(text).split())[:MAX_NOTE]
    if len(text) < 8:
        raise ValueError("note is too short")
    db.ex("UPDATE memories SET text=?, updated=?, source_run=coalesce(?,source_run) WHERE id=?",
          text, time.time(), source_run, nid)
    db.ex("DELETE FROM memory_fts WHERE rowid=?", nid)
    db.ex("INSERT INTO memory_fts(rowid,text) VALUES(?,?)", nid, text)


def delete(nid: int):
    db.ex("DELETE FROM memories WHERE id=?", nid)
    db.ex("DELETE FROM memory_fts WHERE rowid=?", nid)


def delete_project(pid: int):
    for r in db.q("SELECT id FROM memories WHERE project_id=?", pid):
        delete(r["id"])
    db.ex("DELETE FROM past_fts WHERE project_id=?", pid)


def hide_project(pid: int):
    """For a project in the trash: nothing of it can be found any more, but its notes are kept."""
    db.ex("DELETE FROM memory_fts WHERE rowid IN (SELECT id FROM memories WHERE project_id=?)", pid)
    db.ex("DELETE FROM past_fts WHERE project_id=?", pid)


def show_project(pid: int):
    """Undo hide_project."""
    hide_project(pid)
    for r in db.q("SELECT id, text FROM memories WHERE project_id=?", pid):
        db.ex("INSERT INTO memory_fts(rowid,text) VALUES(?,?)", r["id"], r["text"])
    for r in db.q("SELECT id FROM runs WHERE project_id=? AND status IN ('done','failed') ORDER BY id", pid):
        index_run(r["id"])


def for_run(pid: int, task: str) -> tuple[list[dict], list[dict]]:
    """Notes to show a new run: all of the project's, plus the general notes that best match the task."""
    proj = notes(pid)
    gen_all = notes(general=True)
    if len(gen_all) <= PROMPT_GENERAL:
        gen = gen_all
    else:
        q = _match(task)
        ids = [r["rowid"] for r in db.q(
            "SELECT m.rowid FROM memory_fts m JOIN memories x ON x.id=m.rowid WHERE memory_fts MATCH ? "
            "AND x.project_id IS NULL ORDER BY bm25(memory_fts) LIMIT ?", q, PROMPT_GENERAL)] if q else []
        gen = [r for r in gen_all if r["id"] in ids]
    now = time.time()
    for r in proj + gen:
        db.ex("UPDATE memories SET uses=uses+1, last_used=? WHERE id=?", now, r["id"])
    return proj, gen


def prompt_block(pid: int, task: str) -> str:
    if not enabled():
        return ""
    proj, gen = for_run(pid, task)
    L = ["Your notes from earlier runs (your own memory; the user can edit them). They can be WRONG: an earlier "
         "run may have misread something. Use them as starting points, verify any note your conclusion depends on "
         "with your tools, and if one turns out wrong, say so in your answer (it will then be corrected)."]
    if proj:
        L.append("About this project:")
        L += [f"- (note {r['id']}) {r['text']}" for r in proj]
    if gen:
        L.append("General lessons:")
        L += [f"- (note {r['id']}) {r['text']}" for r in gen]
    if not (proj or gen):
        L.append("- (none yet)")
    L.append("To look up how something similar was solved before (any project), call recall. To keep a fact "
             "for future runs (how to reach a device, a pitfall you hit), call remember.")
    out = "\n".join(L)
    return out[:PROMPT_CHARS] + ("\n[more notes not shown]" if len(out) > PROMPT_CHARS else "")


# ---------------------------------------------------------------- search over past work

def index_run(run_id: int):
    r = db.one("SELECT r.id, r.project_id, r.prompt, r.answer, r.status, p.name FROM runs r "
               "JOIN projects p ON p.id=r.project_id WHERE r.id=?", run_id)
    if not r:
        return
    db.ex("DELETE FROM past_fts WHERE kind='run' AND ref=?", run_id)
    db.ex("INSERT INTO past_fts(kind,ref,project_id,title,text) VALUES('run',?,?,?,?)", run_id, r["project_id"],
          f"{r['name']}: {r['prompt'][:200]}", f"TASK: {r['prompt']}\nRESULT ({r['status']}): {r['answer'] or ''}")
    for f in db.q("SELECT id, title, detail FROM findings WHERE run_id=?", run_id):
        db.ex("DELETE FROM past_fts WHERE kind='finding' AND ref=?", f["id"])
        db.ex("INSERT INTO past_fts(kind,ref,project_id,title,text) VALUES('finding',?,?,?,?)",
              f["id"], r["project_id"], f["title"], f["detail"])


def backfill():
    if db.one("SELECT count(*) AS n FROM past_fts")["n"]:
        return
    for r in db.q("SELECT r.id FROM runs r JOIN projects p ON p.id=r.project_id "
                  "WHERE r.status IN ('done','failed') AND p.trashed IS NULL"):
        index_run(r["id"])


def _bench_twins(pid: int) -> set[int]:
    """Benchmark isolation: a bench project ('bench <case> · <model>') must not find earlier runs of the SAME
    case, or the benchmark measures looking up the answer instead of solving. Real projects are not affected."""
    p = db.one("SELECT name FROM projects WHERE id=?", pid)
    if not p or not p["name"].startswith("bench "):
        return set()
    case = p["name"].split(" · ")[0]
    return {r["id"] for r in db.q("SELECT id FROM projects WHERE name LIKE ? AND id<>?", case + " · %", pid)}


def search(query: str, exclude_run: int | None = None, limit: int = 6,
           exclude_projects: set[int] | None = None) -> list[dict]:
    q = _match(query)
    if not q:
        return []
    skip = exclude_projects or set()
    out = []
    for r in db.q("SELECT kind, ref, project_id, title, snippet(past_fts, 4, '>>', '<<', ' ... ', 40) AS snip "
                  "FROM past_fts WHERE past_fts MATCH ? ORDER BY bm25(past_fts, 0, 0, 0, 2.0, 1.0) LIMIT ?",
                  q, limit + 2 + 4 * len(skip)):
        if (r["kind"] == "run" and r["ref"] == exclude_run) or int(r["project_id"] or 0) in skip:
            continue
        out.append(r)
    out = out[:limit + 2]
    for r in db.q("SELECT m.rowid AS id, x.project_id, snippet(memory_fts, 0, '>>', '<<', ' ... ', 40) AS snip "
                  "FROM memory_fts m JOIN memories x ON x.id=m.rowid WHERE memory_fts MATCH ? "
                  "ORDER BY bm25(memory_fts) LIMIT 4", q):
        if int(r["project_id"] or 0) in skip:
            continue
        out.append({"kind": "note", "ref": r["id"], "project_id": r["project_id"], "title": "", "snip": r["snip"]})
    return out[:limit + 4]


# ---------------------------------------------------------------- the model's tools

def t_recall(pid, run_id, query, **_):
    if not enabled():
        return "Memory is switched off by the user."
    hits = search(query, exclude_run=run_id, exclude_projects=_bench_twins(pid))
    if not hits:
        return f"nothing in earlier runs, findings or notes matches '{query}'. Try other words (chip, tool, error text)."
    names = {p["id"]: p["name"] for p in db.q("SELECT id, name FROM projects")}
    L = []
    for h in hits:
        where = f"project '{names.get(h['project_id'], '?')}'" if h["project_id"] else "general"
        if h["kind"] == "run":
            L.append(f"- run {h['ref']} ({where}): {h['snip']}")
        elif h["kind"] == "finding":
            L.append(f"- finding #{h['ref']} ({where}) {h['title']}: {h['snip']}")
        else:
            L.append(f"- note {h['ref']} ({where}): {h['snip']}")
    return ("Earlier work matching your query (>>matched<< words). These are past results, possibly from other "
            "targets and possibly wrong: use them as LEADS, never as proof.\n" + "\n".join(L) + "\n"
            "If one of these seems to answer THIS task, re-derive it here with your tools (the same method is "
            "fine). If you cannot reproduce it after 3 attempts, stop trying: in your answer give your own result "
            "(or none), and say that an earlier run reported the other value but you could not re-verify it, and "
            "why. Do not record an unverified earlier result as a finding.")


def t_remember(pid, run_id, text, scope="project", **_):
    if not enabled():
        return "Memory is switched off by the user; nothing saved."
    try:
        nid, new = add(text, pid if scope != "general" else None, "model", run_id)
    except ValueError as e:
        import tools
        raise tools.ToolError(str(e))
    return f"saved as note {nid}" if new else f"already known (note {nid}); not saved twice"


# ---------------------------------------------------------------- after a run: the model writes its lessons

REFLECT = """You just finished (or stopped) a reverse-engineering task. Write down what is worth remembering for \
FUTURE runs, like an expert's notebook. Two kinds of note:
- "project": facts about THIS project's target that a later run on the same project would otherwise have to \
rediscover: how to connect to or talk to the device, addresses, file layout, credentials the user gave in the \
task, what works, quirks and failure modes.
- "general": a reusable technique or a mistake to avoid on ANY target, only if this run showed it (a tool error \
you got past and how, an approach that wasted many steps, a formula you got wrong).
Rules: only things this run actually showed; one or two concrete sentences each; never the final answer of a \
puzzle-like task as a general note; skip anything the existing notes already say. A general note that states a \
FACT (an encoding, a formula, a table value, how a chip or format works) is only allowed if this run PROVED it \
with a tool (ran the program, checked the reference data, got the expected output). Your own reasoning or an \
unverified answer is not proof: being wrong in a note is worse than having no note. Tool-usage lessons (an error \
and how you got past it) are fine. If an existing note is wrong \
according to this run, put its id in "fixes" and the corrected text. At most 4 notes; an empty list is fine.
Reply with JSON only: {"notes": [{"scope": "project" or "general", "text": "...", "fixes": null or note id}]}"""


def reflection_input(run_id: int) -> str | None:
    run = db.one("SELECT * FROM runs WHERE id=?", run_id)
    steps = db.q("SELECT kind, tool, args, content FROM steps WHERE run_id=? ORDER BY id", run_id)
    calls = [s for s in steps if s["kind"] == "tool_call"]
    if len(calls) < 2:
        return None  # too short to learn anything
    traj = []
    for s in steps:
        if s["kind"] == "tool_call":
            traj.append(f"> {s['tool']} {(s['args'] or '')[:160]}")
        elif s["kind"] == "said":
            traj.append(f"  THE USER SAID: {(s['content'] or '')[:400]}")
        elif s["kind"] == "tool_error":
            traj.append(f"  ERROR: {(s['content'] or '')[:220]}")
        elif s["kind"] == "tool_result":
            traj.append(f"  ok: {(s['content'] or '').strip()[:120]}")
        elif s["kind"] == "status" and "approv" in (s["content"] or "").lower():
            traj.append(f"  ({(s['content'] or '')[:120]})")
    t = "\n".join(traj)
    if len(t) > 9000:
        t = t[:2500] + "\n[...]\n" + t[-6000:]
    finds = db.q("SELECT title FROM findings WHERE run_id=?", run_id)
    proj, gen = notes(run["project_id"]), notes(general=True)
    existing = "\n".join(f"- (note {r['id']}, {'project' if r['project_id'] else 'general'}) {r['text']}"
                         for r in proj + gen[-40:]) or "- (none)"
    return (f"TASK:\n{run['prompt'][:2500]}\n\nOUTCOME: {run['status']}{' - ' + run['error'] if run['error'] else ''}\n"
            f"\nYOUR STEPS (tool, arguments, result):\n{t}\n\nFINDINGS RECORDED:\n"
            + ("\n".join(f"- {f['title']}" for f in finds) or "- (none)")
            + f"\n\nFINAL ANSWER:\n{(run['answer'] or '(none)')[:3000]}\n\nEXISTING NOTES:\n{existing}")


def apply_reflection(run_id: int, raw: str) -> list[str]:
    run = db.one("SELECT project_id FROM runs WHERE id=?", run_id)
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not run or not m:
        return []
    try:
        items = json.loads(m.group(0)).get("notes") or []
    except (ValueError, AttributeError):
        return []
    saved = []
    for it in items[:4]:
        if not isinstance(it, dict) or not str(it.get("text", "")).strip():
            continue
        pid = run["project_id"] if it.get("scope") != "general" else None
        fx = it.get("fixes")
        try:
            if isinstance(fx, int) or (isinstance(fx, str) and fx.isdigit()):
                old = db.one("SELECT id FROM memories WHERE id=? AND (project_id=? OR project_id IS NULL)",
                             int(fx), run["project_id"])
                if old:
                    update(old["id"], it["text"], run_id)
                    saved.append(f"corrected note {old['id']}: {it['text']}")
                    continue
            nid, new = add(it["text"], pid, "model", run_id)
            if new:
                saved.append(f"{'project' if pid else 'general'} note {nid}: {it['text']}")
        except ValueError:
            continue
    return saved
