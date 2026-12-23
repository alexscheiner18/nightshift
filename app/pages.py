"""What the pages show, put together from the database: plain words (story.py) plus the numbers around them.
Read-only, apart from marking finished runs as seen."""
import json
import re
import time
from functools import lru_cache

import agent
import db
import hardware
import story
import talk
import vm

APPROVAL_SECONDS = 30 * 60
STEP_CAP = 300_000        # characters of one step's output sent to the page; "Download" gives the rest
MINE = "p.trashed IS NULL AND p.name NOT LIKE 'bench %'"
DONE = "('tool_result','tool_error')"
PICTURE = re.compile(r"\[image: ([^\]\n]+\.png)\]")

headline = lru_cache(maxsize=2000)(story.headline)     # answers never change once written
_proofs: dict[tuple, dict | None] = {}                 # findings neither


def _json(text, other):
    try:
        return json.loads(text) if text else other
    except ValueError:
        return other


# ---------------------------------------------------------------- runs

def words(r: dict) -> dict:
    """For a run row with status, error and answer: the one-line answer, the rest of it, and why it stopped."""
    h = headline(r["answer"]) if r.get("answer") else None
    return {"head": h["head"] if h else None, "rest": h["rest"] if h else r.get("answer"),
            "cites": h["cites"] if h else [], "stopped": story.stopped(r["status"], r.get("error"))}


QUIET = 5       # seconds without a word from the model while it works: a file or a command it writes only arrives once it is complete


def _quiet(live: dict) -> bool:
    return live.get("phase") in ("thinking", "writing") and bool(live.get("heard")) and time.time() - live["heard"] > QUIET


def progress(live: dict | None) -> dict:
    """How far a run is: its round and how many it gets, and while the model thinks or writes, since when and about how many words.
    One answer can take ten minutes, and without this it looks as if nothing happened."""
    lv = live or {}
    works, quiet = lv.get("phase") in ("reading context", "thinking", "writing"), _quiet(lv)
    return {"round": lv.get("round"), "rounds": lv.get("rounds"), "since": (lv["heard"] if quiet else lv.get("since")) if works else None,
            "words": round(lv.get("chars", 0) / 600) * 100 if works and not quiet else 0}


def doing(run_id: int, live: dict | None) -> str:
    """What a run is doing right now, e.g. "Decompiling main"."""
    if (live or {}).get("talk"):
        return talk.doing("writing call" if _quiet(live) else live.get("phase"))
    c = db.one("SELECT tool, args FROM steps WHERE run_id=? AND kind='tool_call' ORDER BY id DESC LIMIT 1", run_id)
    phase = (live or {}).get("phase")
    if phase == "waiting for your approval" and not db.one("SELECT id FROM approvals WHERE run_id=? AND status='pending'", run_id):
        phase = "running tool"      # answered a moment ago
    if _quiet(live or {}):
        phase = "writing call"
    return story.now(phase, {"tool": c["tool"], "args": _json(c["args"], {})} if c else None, bool(c))


def asks(run_id: int | None = None) -> list[dict]:
    """The questions that wait for the user, in plain words."""
    rows = db.q("SELECT a.*, p.name AS project FROM approvals a JOIN runs r ON r.id=a.run_id "
                "JOIN projects p ON p.id=a.project_id WHERE a.status='pending' AND r.status='running' "
                + ("AND a.run_id=? " if run_id else "") + "ORDER BY a.id", *([run_id] if run_id else []))
    return [{**story.ask(a), "until": a["created"] + APPROVAL_SECONDS} for a in rows]


def usual(kind: str) -> list[int] | None:
    """How long the user's own finished runs took, the middle half, in seconds."""
    return story.usual([r["s"] for r in db.q(
        "SELECT r.finished - r.started AS s FROM runs r JOIN projects p ON p.id=r.project_id WHERE r.status='done' "
        "AND r.started IS NOT NULL AND p.kind=? AND p.name NOT LIKE 'bench %' ORDER BY r.id DESC LIMIT 60", kind)])


def run_story(run_id: int) -> dict | None:
    r = db.one("SELECT r.*, p.kind AS project_kind FROM runs r JOIN projects p ON p.id=r.project_id WHERE r.id=?", run_id)
    if not r:
        return None
    steps = db.steps_after(run_id, 0)
    approvals = {a["id"]: a for a in db.q("SELECT * FROM approvals WHERE run_id=?", run_id)}
    replaced = {int(x) for s in db.q(
        "SELECT s.content FROM steps s JOIN runs r ON r.id=s.run_id WHERE r.project_id=? AND s.tool='record_finding' "
        "AND s.kind='tool_result' AND s.content LIKE '%replaced finding #%'", r["project_id"])
        for x in re.findall(r"replaced finding #(\d+)", s["content"] or "")}
    out = story.build(steps, r["status"], approvals, replaced)
    active = r["status"] in ("queued", "running")
    notes = next((s["meta"]["memory"] for s in reversed(steps) if s["kind"] == "status" and "memory" in (s["meta"] or {})), [])
    out["run"] = {**{k: r[k] for k in ("id", "project_id", "prompt", "title", "model", "num_ctx", "status", "error", "created",
                                       "started", "finished", "ctx_used", "gen_tokens")}, **words(r), "notes": len(notes)}
    out["now"] = doing(run_id, agent.LIVE.get(run_id)) if active else None
    out["last"] = steps[-1]["id"] if steps else 0          # the page asks for new steps after this one
    out["asks"] = asks(run_id) if active else []
    out["usual"] = usual(r["project_kind"]) if active else None
    return out


# ---------------------------------------------------------------- one project

def numbers(pid: int) -> dict[int, dict]:
    """Step id -> its number within its run, counted like the story does (saving a finding is not a step)."""
    count, out = {}, {}
    for s in db.q(f"SELECT s.id, s.run_id FROM steps s JOIN runs r ON r.id=s.run_id WHERE r.project_id=? "
                  f"AND s.kind IN {DONE} AND s.tool IS NOT 'record_finding' ORDER BY s.id", pid):
        n = count[s["run_id"]] = count.get(s["run_id"], 0) + 1
        out[s["id"]] = {"n": n, "run_id": s["run_id"]}
    return out


def proof(f: dict) -> dict | None:
    """The step that shows a finding best and its telling line, e.g. {"step": 2817, "line": "...", "say": "Ran ..."}."""
    key = (f["id"], f["created"])        # the id alone can come back after a delete
    if key not in _proofs:
        ids = [i for i in f["evidence"] if isinstance(i, int)][:20]
        rows = {s["id"]: s for s in db.q(
            f"SELECT id, kind, tool, args, coalesce(full, content, '') AS text FROM steps WHERE kind IN {DONE} "
            f"AND id IN ({','.join('?' * len(ids))})", *ids)} if ids else {}
        best = story.proof(f, {i: s["text"] for i, s in rows.items()})
        if not best and rows:
            s = rows[min(rows)]
            best = {"step": s["id"], "line": story.line(s["tool"], s["text"], s["kind"] == "tool_result"), "at": None}
        if best:
            s = rows[best["step"]]
            best["say"] = story.say(s["tool"], _json(s["args"], {}), s["kind"] == "tool_result")
        _proofs[key] = best
    return _proofs[key]


def project(p: dict) -> dict:
    """Adds the plain words to a project with its runs and findings. Nothing it already had goes away."""
    num = numbers(p["id"])
    for f in p["findings"]:
        pr = proof(f)
        f["unsure"] = f["confidence"] != "high"
        f["proof"] = {**pr, **num.get(pr["step"], {})} if pr else None
        f["also"] = [{"step": i, **num[i]} for i in f["evidence"] if i in num and not (pr and i == pr["step"])]
    machine = vm.of_runs(p["id"])
    for r in p["runs"]:
        r.update(words(r))
        r["vm"] = machine.get(r["id"])
        if r["answer"] and not r["head"]:      # no line of the answer sums it up: its first finding does
            r["head"] = next((f["title"] for f in p["findings"] if f["run_id"] == r["id"]), None)
    text = " ".join([r["answer"] or "" for r in p["runs"]] + [f["detail"] for f in p["findings"]])
    ids = {int(x) for x in re.findall(r"\d{1,12}", text)} | {a["step"] for f in p["findings"] for a in f["also"]}
    p["refs"] = {i: num[i] for i in ids if i in num}
    if p["kind"] == "app" and p["platform"] != "web":         # a web app is shown itself
        p["looks"] = looks(p["id"])
    p["made"] = any(x.is_file() for x in (db.project_dir(p["id"]) / "out").rglob("*"))      # is there something to download?
    p["talked"] = db.one("SELECT max(created) AS t FROM talk WHERE project_id=?", p["id"])["t"]
    p["unseen"] = bool(db.one("SELECT 1 AS x FROM runs WHERE project_id=? AND seen=0 AND status IN ('done','failed') LIMIT 1", p["id"]))
    return p


def looks(pid: int) -> list[str]:
    """The pictures of the last test that saw the app's page or window."""
    s = db.one("SELECT s.content FROM steps s JOIN runs r ON r.id=s.run_id WHERE r.project_id=? AND s.kind='tool_result' AND s.tool IN ('browser_test','app_gui') "
               "AND s.content LIKE '%[image: %' ORDER BY s.id DESC LIMIT 1", pid)
    return [x for x in dict.fromkeys(PICTURE.findall(s["content"])) if (db.project_dir(pid) / x).is_file()][:4] if s else []


def step(sid: int) -> dict | None:
    """One step in full: what it ran, what came back, the lines that prove a finding, and the thinking before it."""
    s = db.one(f"SELECT s.*, r.project_id FROM steps s JOIN runs r ON r.id=s.run_id WHERE s.id=? AND s.kind IN {DONE}", sid)
    if not s:
        return None
    args, meta, ok = _json(s["args"], {}), _json(s["meta"], {}), s["kind"] == "tool_result"
    text = s["full"] if s["full"] is not None else s["content"] or ""
    marks = []
    for f in db.q("SELECT id, title, detail, evidence FROM findings WHERE project_id=? ORDER BY id", s["project_id"]):
        if sid in _json(f["evidence"], []):
            best = story.best_line(f, text)
            marks.append({"finding": f["id"], "title": f["title"], "line": best[1] if best else None})
    before = {}
    for b in db.q("SELECT id, kind, content FROM steps WHERE run_id=? AND id<? AND kind IN ('thinking','assistant') "
                  "ORDER BY id DESC LIMIT 2", s["run_id"], sid):       # its turn: thinking first, then text
        if b["kind"] in before or ("thinking" in before):
            break
        before[b["kind"]] = b["content"]
    return {"id": sid, "run_id": s["run_id"], "project_id": s["project_id"], "tool": s["tool"], "args": args, "ok": ok,
            "ms": meta.get("ms"), "say": story.say(s["tool"], args, ok), "text": text[:STEP_CAP], "size": len(text),
            "more": len(text) > STEP_CAP, "marks": marks, "thinking": before.get("thinking"), "wrote": before.get("assistant"),
            "images": list(dict.fromkeys(PICTURE.findall(text)))}


# ---------------------------------------------------------------- Home and the project list

def home() -> dict:
    now, waiting = time.time(), {}
    for a in asks():
        waiting.setdefault(a["run_id"], a)
    live, queue = [], []
    for r in db.q("SELECT r.id AS run_id, r.project_id, r.status, r.prompt, r.started, r.talk IS NOT NULL AS talk, p.name AS project, p.kind, p.platform "
                  "FROM runs r JOIN projects p ON p.id=r.project_id WHERE r.status IN ('queued','running') ORDER BY r.id"):
        if r["status"] == "queued":
            queue.append({k: r[k] for k in ("run_id", "project_id", "project", "kind", "talk")})
            continue
        lv = agent.LIVE.get(r["run_id"])
        last = db.one("SELECT id, title, confidence FROM findings WHERE run_id=? ORDER BY id DESC LIMIT 1", r["run_id"])
        n = db.one(f"SELECT count(*) AS n FROM steps WHERE run_id=? AND kind IN {DONE} AND tool IS NOT 'record_finding'", r["run_id"])["n"]
        live.append({**r, "say": doing(r["run_id"], lv), "phase": (lv or {}).get("phase"), "far": progress(lv), "n_steps": n,
                     "latest": last and {"id": last["id"], "title": last["title"], "unsure": last["confidence"] != "high"},
                     "ask": waiting.get(r["run_id"]), "usual": None if r["talk"] else usual(r["kind"])})
    busy = {x["project_id"] for x in live + queue}

    done, seen_projects = [], set()
    for r in db.q("SELECT r.id AS run_id, r.project_id, r.status, r.error, r.answer, r.started, r.finished, r.seen, p.name AS project, "
                  "p.kind, p.platform, (SELECT count(*) FROM findings f WHERE f.run_id=r.id) AS n_findings, "
                  "(SELECT title FROM findings f WHERE f.run_id=r.id ORDER BY id LIMIT 1) AS first_finding, "
                  "(SELECT max(n) FROM app_versions v WHERE v.project_id=p.id) AS n_versions "
                  f"FROM runs r JOIN projects p ON p.id=r.project_id WHERE r.status IN ('done','failed') AND r.finished IS NOT NULL AND {MINE} "
                  "ORDER BY r.finished DESC LIMIT 60"):
        if r["project_id"] in busy or r["project_id"] in seen_projects:
            continue                       # one row per project: its newest result
        seen_projects.add(r["project_id"])
        done.append(r)
    fresh = [r for r in done if not r["seen"]]
    done = fresh[:8] if fresh else done[:3]
    for r in done:
        w = words(r)
        r.update(head=w["head"] or (r["first_finding"] if r["answer"] else None), stopped=w["stopped"], unseen=not r.pop("seen"))
        r.pop("answer"), r.pop("first_finding")

    hide = busy | {r["project_id"] for r in done}
    recent = [p for p in projects() if p["id"] not in hide and not p["name"].startswith("bench ") and (p["last_run_id"] or p["n_files"] or p["talked"])]
    recent = sorted(recent, key=lambda p: -(p["last_at"] or p["created"]))[:5]
    return {"now": now, "live": live, "queue": queue, "done": done, "fresh": bool(fresh), "recent": recent}


def projects(trash: bool = False) -> list[dict]:
    rows = db.q(f"""SELECT p.*,
        (SELECT count(*) FROM files f WHERE f.project_id=p.id) AS n_files,
        (SELECT count(*) FROM findings x WHERE x.project_id=p.id) AS n_findings,
        (SELECT count(*) FROM runs r WHERE r.project_id=p.id AND r.seen=0 AND r.status IN ('done','failed')) AS unseen,
        (SELECT title FROM findings x WHERE x.run_id=l.id ORDER BY id LIMIT 1) AS first_finding,
        l.status AS last_status,
        (SELECT max(n) FROM app_versions v WHERE v.project_id=p.id) AS n_versions,
        l.id AS last_run_id, substr(l.prompt,1,300) AS last_prompt, l.answer AS last_answer,
        substr(l.error,1,200) AS last_error, coalesce(l.finished, l.started, l.created) AS last_at,
        (SELECT max(created) FROM talk t WHERE t.project_id=p.id) AS talked, EXISTS(SELECT 1 FROM plans n WHERE n.project_id=p.id) AS planned
        FROM projects p LEFT JOIN runs l ON l.id=(SELECT max(id) FROM runs r WHERE r.project_id=p.id AND r.talk IS NULL)
        WHERE p.trashed IS {'NOT NULL' if trash else 'NULL'} ORDER BY p.id DESC""")
    for p in rows:
        w = words({"status": p["last_status"] or "", "error": p["last_error"], "answer": p["last_answer"]})
        p["last_head"] = w["head"] or (p["first_finding"] if p["last_answer"] else None)
        p["last_stopped"] = w["stopped"]
        p["last_answer"] = (p["last_answer"] or "")[:600] or None
        p["unseen"] = bool(p["unseen"])
        p["last_at"] = max((t for t in (p["last_at"], p["talked"]) if t), default=None)
        p.pop("first_finding")
    return rows


# ---------------------------------------------------------------- what the hardware did

ANSWERS = {"denied": "you said no", "expired": "nobody answered in time", "pending": "waiting for your OK"}


def hardware_log() -> list[dict]:
    """One row per job on a device, and per question that led to none, newest first: what it was, whether you allowed
    it, and the exact words of the log."""
    names = "p.name AS project FROM {} a LEFT JOIN projects p ON p.id=a.project_id AND p.trashed IS NULL ORDER BY a.id DESC LIMIT {}"
    questions = db.q("SELECT a.*, " + names.format("approvals", 200))
    jobs, used, out = {}, set(), []
    since = {f"vm/{u['id']}": "it was put back" if u["undone"] else "you kept what it did"
             for u in db.q("SELECT id, undone FROM vm_use WHERE undone IS NOT NULL OR kept=1")}
    for a in db.q("SELECT a.*, " + names.format("hw_audit", 500)):
        jobs.setdefault(a["job"] or a["id"], []).append(a)         # how it ended, then how it began
    for rows in jobs.values():
        end, first = rows[0], rows[-1]
        if end["op"] == "vm":
            out.append({**_log_row(end), "say": f"Worked in {story.cut(end['device'], 60)}", "how": since.get(end["job"], ""), "exact": f"virtual machine {end['device']}, {end['job']}: {end['detail']}"})
            continue
        read = hardware.OPS.get(first["op"], ("read",))[0] == "read"
        ask = None if read else next((x for x in questions if x["status"] == "approved" and x["created"] <= first["created"] and
                                      (x["run_id"], x["op"], x["device"]) == (first["run_id"], first["op"], first["device"])), None)
        used.add(ask and ask["id"])
        out.append({**_log_row(end), "say": story.say("hw_read" if read else "hw_write", {**_json(first["params"], {}), "op": first["op"]},
                                                      end["status"] not in ("failed", "cancelled")),
                    "how": "" if not ask else {"auto": "without asking", "run": "you allowed it for that run"}.get(ask["scope"], "you allowed it"),
                    "exact": f"{end['op']} on {end['device']}, job {end['job']}: {end['status']}" + (f". {end['detail']}" if end["detail"] else "")})
    for a in questions:
        ok = a["status"] == "approved"
        if a["risk"] == "mcp":
            what = f"{'Used' if ok else 'Asked to use'} {story.cut(a['op'], 60)} on {story.cut(a['device'], 40)}"
        elif a["id"] in used or (ok and (a["scope"] == "run" or a["risk"] == "vm")):
            continue
        elif a["risk"] == "vm":
            what = f"Asked to use {story.cut(a['device'], 60)}"
        else:
            verb, rest = story.phrase("hw_write", {**_json(a["params"], {}), "op": a["op"]})
            what = f"Asked to {verb}{rest}"
        out.append({**_log_row(a), "say": what, "how": ANSWERS.get(a["status"], "you allowed it" if a["risk"] == "mcp" else "allowed, but it didn’t start"),
                    "exact": f"{a['op']} on {a['device']} ({a['risk']}), question {a['id']}: {a['status']}"})
    return sorted(out, key=lambda x: -x["at"])[:200]


def _log_row(a: dict) -> dict:
    return {"at": a.get("decided") or a["created"], "run_id": a["run_id"], "project_id": a["project_id"], "project": a["project"]}


def seen(pid: int):
    db.ex("UPDATE runs SET seen=1 WHERE project_id=? AND seen=0 AND status NOT IN ('queued','running')", pid)
