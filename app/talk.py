""""Plan it": talking about a job before it starts. The user and the model work out together what it should be, and the talk ends in a plan: the
prompt for building an app or for taking something apart. The user can read it, change it and start it, step by step.

While they talk nothing is built or changed: the model gets no tool that writes or runs anything, only a few that look, and only into this
project. An answer is a short run of its own in the same queue as the jobs, because the server has one model for one thing at a time. When it
is given, that run is deleted again: what stays is the words (table talk) and the plan (table plans)."""
import asyncio
import json
import threading
import time

import agent
import creator
import db
import hardware
import memory
import registry
import story
import tools
import vm
import web

ROUNDS = 6              # an answer may look into files or the web a few times before it is given
MAX_QUESTIONS, MAX_STEPS = 3, 5
LOOK = ("list_files", "file_info", "read_file", "search", "strings", "pdf_text")          # only when there is something to look at
WEB = ("web_search", "web_read")
SHOWN = 5000            # characters of what a look found that go to the model
KINDS = {"build": "app", "take_apart": "re"}
_lock = threading.RLock()


class TalkError(Exception):
    pass


# ---------------------------------------------------------------- what the model is told and can call

def _text(d: str) -> dict:
    return {"type": "string", "description": d}


SAY_IT = _text("what you tell the user along with it, at most 60 words: what is hard, risky or impossible about it, what you decided yourself and why")
ASK = {"type": "function", "function": {"name": "ask_user", "description": f"Ask the user up to {MAX_QUESTIONS} questions. They tap an answer or write their own.",
    "parameters": {"type": "object", "required": ["say", "questions"], "properties": {"say": SAY_IT, "questions": {"type": "array", "maxItems": MAX_QUESTIONS, "items": {
        "type": "object", "required": ["question", "answers"], "properties": {"question": _text("one short question"),
            "answers": {"type": "array", "maxItems": 4, "description": "2 to 4 short answers to tap, each complete as it is. Empty for something only the user can type, such as a name or a model number",
                        "items": _text("at most 5 words")}}}}}}}}
PLAN = {"type": "function", "function": {"name": "write_plan", "description": "Write the prompt for the job, as a plan the user can read, change and start.",
    "parameters": {"type": "object", "required": ["say", "kind", "goal", "agreed", "steps"], "properties": {"say": SAY_IT,
        "kind": {"type": "string", "enum": list(KINDS)}, "platform": {"type": "string", "enum": ["web", "cli", "server", "desktop"], "description": "only for build"},
        "goal": _text("what the user gets, in one sentence"),
        "agreed": {"type": "array", "items": _text("one decision or limit the job has to know, as a full sentence")},
        "steps": {"type": "array", "minItems": 1, "maxItems": MAX_STEPS, "items": {"type": "object", "required": ["title", "done_when"], "properties": {
            "title": _text("what is done in this step, a few words"), "done_when": _text("how anybody can check that this step is finished, one sentence")}}}}}}}

ROLE = """You are the planning partner in RE Bench, a workbench on the user's own server where a local model (you) does jobs. Right now you only \
talk: together you work out what a job should be, and you write its prompt. You start nothing and change nothing. The user starts the job when they like it.

There are two kinds of jobs:
- build: write an app and test it. Platforms: web (runs in a browser), cli (command line), server (a service with web pages on the user's server), desktop (a Linux program with a window).
- take_apart: study files the user has (programs, firmware, apps, documents, disk images, recordings) and answer a question about them, with proof.

What a job is like: it works alone in a sandbox without a network, for up to {build} rounds (build) or {apart} rounds (take_apart). It writes files, runs and \
tests programs, and sees windows and web pages only as still pictures. Every step of your plan is a job of its own, and the user can look at the result in between.

What you should know about the project comes with the user's messages, after [system].

How you talk:
- In the language the user writes in. Short, at most about 90 words, in everyday words, no headings and no lists.
- Say honestly what is hard, risky or impossible, and what you would do instead. Don't praise, and don't agree with everything.
- Ask only what changes the result, with ask_user: at most 3 questions at once. Never ask what you can see in the files or look up. Decide small things yourself and say so.
- As soon as you know enough, usually after one round of questions, call write_plan. If the user changes something later, call it again with the whole plan.
- One step is enough for most jobs. Make more only for a big job, at most 5, and only where the user gets something worth looking at in between. Preparing, testing, packaging or starting it is never a step of its own."""


def _facts(pid: int) -> list[str]:
    """What the model has to know about this project to talk about it. It gets all of it with the first message, and after that only what changed."""
    p = db.one("SELECT * FROM projects WHERE id=?", pid)
    open_ = p["undecided"] and not db.one("SELECT id FROM runs WHERE project_id=? AND talk IS NULL LIMIT 1", pid)
    L = ["The user hasn't picked a kind of job. It follows from what they want: decide it yourself, with the platform if it is build, and ask only if it really isn't clear." if open_ else
         f"The user picked: {'build, platform ' + str(p['platform']) if p['kind'] == 'app' else 'take_apart'}. If the other kind or another platform fits better, say so and write the plan for that."]
    s = vm.settings(pid)
    net = "with internet when something is built, without a network when something is taken apart" if open_ and db.one("SELECT 1 AS x FROM vm_projects WHERE project_id=? AND net='auto'", pid) else vm.NETS[s["net"]]
    if s["vm"]:
        screen = hardware.get_setting(f"vm_screen:{s['vm']}")
        L.append(f"The job may use the user's virtual machine {s['vm']}, a complete computer {net}{f', its screen is {screen}' if screen else ''}. It can install things, click and type there. "
                 "What it does there stays, and a program it leaves running goes on after the job.")
    else:
        L.append("The job has no virtual machine.")
    dev = db.q("SELECT label FROM hw_allowed WHERE project_id=?", pid)
    if dev:
        L.append("Real hardware the job may use: " + ", ".join(str(d["label"]) for d in dev) + ".")
    L.append(f"Looking things up on the web is {'on' if web.enabled(pid) else 'off'}, for you and for the job.")
    files = db.q("SELECT name, size FROM files WHERE project_id=? ORDER BY id LIMIT 30", pid)
    L.append("Files from the user: " + ("; ".join(f"{f['name']} ({f['size']:,} bytes)" for f in files) + ". Look into them before you ask about them." if files else "none."))
    if p["kind"] == "app" and (v := creator.versions(pid)):
        L.append(f"The app exists already, in version {v[0]['n']}. Look at it before you suggest changes.")
    before = agent.earlier(pid, "", 2).strip()
    if before:
        L.append(before)
    if memory.enabled():
        L += [f"Your note from earlier work: {n['text']}" for n in memory.notes(pid)]
    plan = get_plan(pid)
    if plan:
        L += [f"Step \"{x['title']}\" of the plan is {WORDS[x['state']]}." for x in plan["steps"] if x["state"] in WORDS]
        last = db.one("SELECT plan FROM talk WHERE project_id=? AND plan IS NOT NULL ORDER BY id DESC LIMIT 1", pid)
        if _for_model(plan) != (_left(json.loads(last["plan"]), plan) if last else None):
            L.append("The user changed the plan themself. It says now: " + json.dumps(_for_model(plan), ensure_ascii=False))
    return L


WORDS = {"done": "done, so write_plan leaves it out", "partly": "not finished yet", "stopped": "not finished, it was stopped", "running": "being worked on right now"}


def _left(said: dict, plan: dict) -> dict:
    """What the model wrote, without the steps that are done since."""
    done = {x["title"] for x in plan["steps"] if x["state"] == "done"}
    return {**said, "steps": [x for x in said["steps"] if x["title"] not in done]}


def _for_model(plan: dict) -> dict:
    return {"kind": plan["kind"], "platform": plan["platform"], "goal": plan["goal"], "agreed": plan["agreed"],
            "steps": [{"title": x["title"], "done_when": x["done_when"]} for x in plan["steps"] if x["state"] != "done"]}


def _history(pid: int, upto: int) -> list[dict]:
    """The talk so far, word for word as the model saw it: then the model server only has to read what is new."""
    out, known = [], []
    for r in db.q("SELECT * FROM talk WHERE project_id=? AND id<? AND state='done' ORDER BY id", pid, upto):
        if r["who"] == "model":
            out += json.loads(r["raw"])
            continue
        facts = json.loads(r["facts"] or "[]")
        new = [x for x in facts if x not in known]
        picked = [f"{a['question']} {a['answer']}" for a in json.loads(r["asked"] or "[]")]
        out.append({"role": "user", "content": "\n".join(picked + ([r["text"]] if r["text"] else []))
                    + (f"\n\n[system] {'What changed' if known else 'What you should know'}:\n" + "\n".join(f"- {x}" for x in new) if new else "")})
        known = facts
    return out


# ---------------------------------------------------------------- the plan

def get_plan(pid: int) -> dict | None:
    r = db.one("SELECT plan FROM plans WHERE project_id=?", pid)
    return json.loads(r["plan"]) if r else None


def _save(pid: int, plan: dict):
    db.ex("INSERT INTO plans(project_id,plan,changed) VALUES(?,?,?) ON CONFLICT(project_id) DO UPDATE SET plan=excluded.plan, changed=excluded.changed",
          pid, json.dumps(plan, ensure_ascii=False), time.time())


def _line(v, most: int) -> str:
    return " ".join(str(v or "").split())[:most]


def _checked(raw: dict, was: dict | None, pid: int) -> dict:
    """A plan from the model or from the page, made fit to keep. The steps that were started already stay as they are, in front."""
    p = db.one("SELECT kind, platform FROM projects WHERE id=?", pid)
    kind = raw.get("kind") if raw.get("kind") in KINDS else next(k for k, v in KINDS.items() if v == p["kind"])
    platform = None
    if kind == "build":
        platform = next((x for x in (raw.get("platform"), (was or {}).get("platform"), p["platform"]) if x in creator.PLATFORMS), "web")
    before = (was or {}).get("steps", [])
    begun = [x for x in before if x["state"] in ("done", "running")]
    names, tried = {x["title"].lower() for x in begun}, {x["title"].lower(): x for x in before if x["state"] in ("partly", "stopped")}
    steps = []
    for x in raw.get("steps") or []:
        title, done = _line(x.get("title"), 120), _line(x.get("done_when"), 500)
        if title and title.lower() not in names:
            names.add(title.lower())
            old = tried.get(title.lower(), {})
            steps.append({"title": title, "done_when": done, "state": old.get("state", ""), "run": old.get("run")})
    goal = _line(raw.get("goal"), 600)
    if not goal or not (steps or begun):
        raise TalkError("a plan needs a goal and at least one step")
    return {"kind": kind, "platform": platform, "goal": goal, "agreed": [t for t in (_line(a, 400) for a in raw.get("agreed") or []) if t][:14],
            "steps": begun + steps[:MAX_STEPS + 1], "stop": bool(raw.get("stop", (was or {}).get("stop", True)))}


def change(pid: int, raw: dict) -> dict:
    """The user changed the plan themself."""
    with _lock:
        was = get_plan(pid)
        if not was:
            raise TalkError("there is no plan yet")
        _save(pid, _checked({"kind": was["kind"], "platform": was["platform"], "goal": was["goal"], "agreed": was["agreed"], "steps": _for_model(was)["steps"], **raw}, was, pid))
    return state(pid)


def _next(plan: dict) -> int | None:
    """The step that comes next: the first one that isn't done. None while one is at work, or when all are done."""
    if any(x["state"] == "running" for x in plan["steps"]):
        return None
    return next((i for i, x in enumerate(plan["steps"]) if x["state"] != "done"), None)


def prompt(pid: int, plan: dict, i: int) -> str:
    """What the job is told: the finished prompt, exactly as the page shows it."""
    steps, me = plan["steps"], plan["steps"][i]
    L = [plan["goal"]]
    if plan["agreed"]:
        L += ["", "What we agreed:"] + [f"- {a}" for a in plan["agreed"]]
    if len(steps) == 1:
        L += ["", me["title"]] if me["title"].lower() not in plan["goal"].lower() else []
    else:
        L += ["", f"This is step {i + 1} of {len(steps)}: {me['title']}"]
    if me["done_when"]:
        L += ["", f"Done when: {me['done_when']}", 'If that isn\'t so when you stop, begin your answer with "Not finished:" and say what is missing.']
    if me["state"] in ("partly", "stopped"):
        L += ["", "This was begun before and isn't finished. Go on from there, don't start over."]
    if len(steps) > 1:
        L += ["", "All the steps, so you know where it leads. Do only this one now; each of the others is a job of its own:"]
        L += [f"{n}. {x['title']}" + (" (done)" if x["state"] == "done" else " (this one)" if n == i + 1 else "") for n, x in enumerate(steps, 1)]
    words = [r["text"].strip() for r in db.q("SELECT text FROM talk WHERE project_id=? AND who='you' ORDER BY id", pid) if r["text"].strip()]
    if words:
        L += ["", "In the user's own words, from the talk before this (where they differ, the above counts):"] + [f'"{story.cut(w, 700)}"' for w in words[:8]]
    return "\n".join(L)


async def go(pid: int, i: int | None = None) -> int:
    """Starts the job for the next step. With i, a later one: what comes before it counts as done, the user is happy with it. -> its run"""
    with _lock:
        plan = get_plan(pid)
        if not plan:
            raise TalkError("there is no plan yet")
        n = _next(plan)
        if n is not None and i is not None and i > n and all(x["state"] in ("done", "partly", "stopped") for x in plan["steps"][:i]) and i < len(plan["steps"]):
            for x in plan["steps"][:i]:
                x["state"] = "done"
            n = i
        if n is None or (i is not None and i != n):
            raise TalkError("this step can't be started now")
        if waiting(pid):
            raise TalkError("it is still writing its answer")
        p = db.one("SELECT * FROM projects WHERE id=?", pid)
        kind = KINDS[plan["kind"]]
        if (p["kind"], p["platform"]) != (kind, plan["platform"]):
            if db.one("SELECT id FROM runs WHERE project_id=? AND talk IS NULL", pid) or creator.versions(pid):
                raise TalkError(f"this project is for {'taking something apart' if p['kind'] == 're' else 'a ' + str(p['platform']) + ' app'}. Start a new one for this plan")
            db.ex("UPDATE projects SET kind=?, platform=? WHERE id=?", kind, plan["platform"], pid)
        db.ex("UPDATE projects SET undecided=0 WHERE id=?", pid)
        title = plan["steps"][n]["title"] if len(plan["steps"]) == 1 else f"Step {n + 1} of {len(plan['steps'])}: {plan['steps'][n]['title']}"
        rid = db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,num_gpu,status,created,step,title) VALUES(?,?,?,?,?,?,?,?,?)",
                    pid, prompt(pid, plan, n), p["model"], p["num_ctx"], p.get("num_gpu"), "queued", time.time(), n, title)
        plan["steps"][n].update(state="running", run=rid)
        _save(pid, plan)
    await agent.QUEUE.put(rid)
    return rid


def over(run_id: int) -> int | None:
    """A job is over: its step is done, or isn't finished yet. -> the project, when its next step can start by itself"""
    r = db.one("SELECT project_id, status, started, answer, step FROM runs WHERE id=?", run_id)
    if not r or r["step"] is None:
        return None
    pid = r["project_id"]
    with _lock:
        plan = get_plan(pid)
        me = plan and next((x for x in plan["steps"] if x["run"] == run_id), None)
        if not me:
            return None
        short = (r["answer"] or "").lstrip("*#_> \n").lower().startswith("not finished")
        me["state"] = "" if not r["started"] else "stopped" if r["status"] != "done" else "partly" if short else "done"
        _save(pid, plan)
        return pid if me["state"] == "done" and not plan["stop"] and _next(plan) is not None else None


async def goes_on(pid: int):
    """The user doesn't want to look between the steps: the next one."""
    if not waiting(pid):        # unless they have said something meanwhile
        try:
            await go(pid)
        except TalkError:
            pass                # they were faster


# ---------------------------------------------------------------- talking

def waiting(pid: int) -> dict | None:
    """The run that is giving an answer in this project, or waits to."""
    return db.one("SELECT id, status, talk, created FROM runs WHERE project_id=? AND talk IS NOT NULL AND status IN ('queued','running') ORDER BY id DESC LIMIT 1", pid)


async def _answer_to(pid: int) -> int:
    p = db.one("SELECT model, num_ctx, num_gpu FROM projects WHERE id=?", pid)
    if not p["model"]:
        raise TalkError("pick a model for this project first")
    row = db.ex("INSERT INTO talk(project_id,who,text,state,created) VALUES(?,?,?,?,?)", pid, "model", "", "waiting", time.time())
    rid = db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,num_gpu,status,created,talk) VALUES(?,?,?,?,?,?,?,?)", pid, "Talking", p["model"], p["num_ctx"], p.get("num_gpu"), "queued", time.time(), row)
    await agent.QUEUE.put(rid)
    return rid


async def say(pid: int, text: str, answers: list[dict] | None = None):
    """The user says something, or picked answers to the questions."""
    if creator.has_original(pid):
        raise TalkError("a clean-room rebuild can't be planned here: whoever plans it would have seen the original")
    text = text.strip()[:8000]
    picked = [{"question": _line(a.get("question"), 300), "answer": _line(a.get("answer"), 300)} for a in answers or [] if _line(a.get("answer"), 300)][:MAX_QUESTIONS]
    if not text and not picked:
        raise TalkError("write something first")
    with _lock:
        if waiting(pid):
            raise TalkError("it is still writing its answer")
        db.ex("DELETE FROM talk WHERE project_id=? AND who='model' AND state<>'done'", pid)         # an answer that failed is not part of the talk
        db.ex("INSERT INTO talk(project_id,who,text,asked,facts,created) VALUES(?,?,?,?,?,?)", pid, "you", text, json.dumps(picked, ensure_ascii=False) if picked else None,
              json.dumps(_facts(pid), ensure_ascii=False), time.time())
        await _answer_to(pid)


async def again(pid: int):
    """The last answer failed or was stopped: another try."""
    with _lock:
        if waiting(pid):
            raise TalkError("it is still writing its answer")
        db.ex("DELETE FROM talk WHERE project_id=? AND who='model' AND state<>'done'", pid)
        last = db.one("SELECT who FROM talk WHERE project_id=? ORDER BY id DESC LIMIT 1", pid)
        if not last or last["who"] != "you":
            raise TalkError("there is nothing to answer")
        await _answer_to(pid)


def _look(pid: int, rid: int, schemas: list, name: str, args) -> str:
    """One look into the project or the web, for the answer that is being written."""
    try:
        if isinstance(args, str):
            args = json.loads(args)
        args = registry.validate(name, args or {}, schemas)
        args.pop("__ignored__", None)
        out = tools.execute(pid, rid, name, args)
        return out if len(out) <= SHOWN else out[:SHOWN] + f"\n[cut here, {len(out):,} characters in all]"
    except Exception as e:      # the model reads what went wrong and goes on
        return f"ERROR: {e}"


async def reply(run: dict):
    """Gives one answer. Called by agent.run_agent in place of a job."""
    rid, pid, row, model, num_ctx = run["id"], run["project_id"], run["talk"], run["model"], run["num_ctx"]
    t0, words, asked, plan, how, raw = time.time(), [], None, None, "done", []
    db.ex("UPDATE runs SET status='running', started=? WHERE id=?", t0, rid)
    agent.NUM_GPU[rid] = run.get("num_gpu")
    agent.live(rid, phase="starting", detail="", num_ctx=num_ctx, ctx_used=0, started=t0, talk=True)
    try:
        agent.PACE[rid] = await agent.pace(model)
        await agent.ensure_loaded(rid, model, num_ctx)
        there = bool(db.one("SELECT id FROM files WHERE project_id=? LIMIT 1", pid) or creator.versions(pid))
        may = (LOOK if there else ()) + (("recall",) if memory.enabled() else ()) + (WEB if web.enabled(pid) else ())
        look = [s for s in tools.schemas(rid) if s["function"]["name"] in may]
        messages = [{"role": "system", "content": ROLE.format(build=agent.APP_TURNS, apart=agent.MAX_TURNS)}] + _history(pid, row)
        first, glitches = len(messages), 0
        for n in range(ROUNDS + 2):
            agent.check_cancel(rid)
            try:
                res = await agent.chat_turn(rid, model, num_ctx, messages, True, [ASK, PLAN] + (look if n < ROUNDS else []))
            except agent.ModelGlitch:
                glitches += 1
                if glitches > 2:
                    raise
                continue
            messages.append(agent.own_turn(res))
            if res["content"].strip():
                words.append(res["content"].strip())
            for c in res["tool_calls"]:
                agent.check_cancel(rid)
                f = c.get("function") or {}
                name, args = f.get("name", "?"), f.get("arguments") or {}
                out = "The user sees it now."
                try:
                    if name in ("ask_user", "write_plan") and isinstance(args, str):
                        args = json.loads(args)
                    if name == "ask_user":
                        asked = _questions(args)
                    elif name == "write_plan":
                        plan = args
                        try:
                            _checked(plan, get_plan(pid), pid)
                        except Exception:
                            plan = None
                            raise
                    else:
                        agent.live(rid, phase="running tool", detail=name)
                        out = await asyncio.to_thread(_look, pid, rid, look, name, args)
                except (TalkError, ValueError, TypeError, AttributeError) as e:         # the call was not in order: the model reads why and tries again
                    out = f"ERROR: {e}"
                    said = ""
                else:
                    said = str(args.get("say") or "").strip() if name in ("ask_user", "write_plan") else ""
                if said and said not in words:
                    words.append(said)
                messages.append({"role": "tool", "tool_name": name, "content": out})
            if asked or plan:
                break
            if not res["tool_calls"]:
                if words and not words[-1].endswith(":"):
                    break
                messages.append({"role": "user", "content": "[system] The user can't see any questions yet: ask_user was not called." if words else "[system] Your answer was empty."})
        if not (words or asked or plan):
            raise agent.RunError("it gave no answer")
        if plan:
            with _lock:
                kept = _checked(plan, get_plan(pid), pid)
                _save(pid, kept)
            plan = _for_model(kept)
        raw = messages[first:]
    except agent.Cancelled:
        how, words, asked, plan = "stopped", ["You stopped it."], None, None
    except Exception as e:
        how, words, asked, plan = "failed", [str(e) or type(e).__name__], None, None
    finally:
        db.ex("UPDATE talk SET text=?, asked=?, plan=?, raw=?, state=?, seconds=?, created=? WHERE id=?", "\n\n".join(words), json.dumps(asked, ensure_ascii=False) if asked else None,
              json.dumps(plan, ensure_ascii=False) if plan else None, json.dumps(raw, ensure_ascii=False), how, time.time() - t0, time.time(), row)
        drop(rid)


def drop(rid: int):
    """The run of an answer is over: only the words stay."""
    db.ex("DELETE FROM steps WHERE run_id=?", rid)
    db.ex("DELETE FROM runs WHERE id=?", rid)
    agent.CANCEL.discard(rid)
    for d in (agent.LIVE, agent.NUM_GPU, agent.PACE):
        d.pop(rid, None)


def stop(rid: int, row: int):
    """The user stops an answer that still waits its turn."""
    db.ex("UPDATE talk SET state='stopped', text='You stopped it.' WHERE id=?", row)
    drop(rid)


def _questions(args: dict) -> list[dict] | None:
    out = []
    for q in (args.get("questions") or [])[:MAX_QUESTIONS]:
        text, picks = _line(q.get("question"), 300), []
        for a in q.get("answers") or []:
            a = _line(a, 80)
            if a and a not in picks:
                picks.append(a)
        if text:
            out.append({"question": text, "answers": picks[:4]})
    return out or None


# ---------------------------------------------------------------- for the pages

def view(pid: int) -> dict | None:
    """The plan as the pages show it: with the step that comes next and the prompt its job gets, word for word."""
    plan = get_plan(pid)
    if not plan:
        return None
    n = _next(plan)
    for x in plan["steps"]:
        r = x["run"] and db.one("SELECT status, started, finished FROM runs WHERE id=?", x["run"])
        x["took"] = r["finished"] - r["started"] if r and r["started"] and r["finished"] else None
    return {**plan, "next": n, "prompt": prompt(pid, plan, n) if n is not None else None, "running": next((i for i, x in enumerate(plan["steps"]) if x["state"] == "running"), None)}


def state(pid: int) -> dict:
    import pages
    rows = db.q("SELECT id, who, text, asked, plan IS NOT NULL AS planned, state, created, seconds FROM talk WHERE project_id=? AND state<>'waiting' ORDER BY id", pid)
    for r in rows:
        r["asked"] = json.loads(r["asked"]) if r["asked"] else None
    w = waiting(pid)
    busy = None
    if w:
        lv = agent.LIVE.get(w["id"])
        ahead = w["status"] == "queued" and db.one("SELECT p.name FROM runs r JOIN projects p ON p.id=r.project_id WHERE r.status='running' ORDER BY r.id LIMIT 1")
        busy = {"run_id": w["id"], "say": pages.doing(w["id"], lv) if lv else "", "text": (lv or {}).get("text", ""), "since": (lv or {}).get("started"), "behind": ahead["name"] if ahead else None}
    return {"rows": rows, "busy": busy, "plan": view(pid), "can": not creator.has_original(pid)}


SAY = {"starting": "Getting ready", "loading model": "Loading the model", "reading context": "Reading what you wrote", "thinking": "Thinking about it", "writing": "Writing its answer",
       "writing call": "Writing its answer", "running tool": "Looking something up"}


def doing(phase: str | None) -> str:
    return SAY.get(phase or "", "Thinking about it")


def startup():
    """RE Bench was restarted while it was answering: the answer can be asked for again."""
    db.ex("UPDATE talk SET state='failed', text='RE Bench was restarted while it was answering.' WHERE state='waiting'")
    for r in db.q("SELECT id FROM runs WHERE talk IS NOT NULL"):
        drop(r["id"])       # with its steps: the next job may get the same number
    for r in db.q("SELECT project_id, plan FROM plans"):        # a job that was cut off: its step can be started again
        plan = json.loads(r["plan"])
        cut = [x for x in plan["steps"] if x["state"] == "running" and not db.one("SELECT id FROM runs WHERE id=? AND status='done'", x["run"])]
        if cut:
            for x in cut:
                x["state"] = "stopped"
            _save(r["project_id"], plan)


def forget(pid: int):
    db.ex("DELETE FROM talk WHERE project_id=?", pid)
    db.ex("DELETE FROM plans WHERE project_id=?", pid)
