"""Checks for "Plan it", the talk before a job: what the model is told and may call, questions and answers, the prompt that comes out of it, and its
steps as jobs. With a pretend model server, so it needs no network:
docker run --rm --network none --tmpfs /data:mode=1777 --tmpfs /jobs:mode=1777 --tmpfs /tmp:mode=1777 -v <repo>/app:/app:ro \\
  -v <repo>/bench:/b:ro -w /app rebench:latest python3 /b/test_talk.py"""
import asyncio
import json
import sys
import time

sys.path.insert(0, "/app")

import httpx  # noqa: E402

import agent  # noqa: E402
import creator  # noqa: E402
import db  # noqa: E402
import hardware  # noqa: E402
import main  # noqa: E402
import memory  # noqa: E402
import notify  # noqa: E402
import pages  # noqa: E402
import sandbox  # noqa: E402
import talk  # noqa: E402
import vm  # noqa: E402

failed = 0


def check(name, cond, extra=""):
    global failed
    print(("PASS " if cond else "FAIL ") + name + (f"  <{str(extra)[:900]}>" if not cond else ""), flush=True)
    failed += not cond


# ---------------------------------------------------------------- the pretend model server
M = "qwen4:35b"
sent, script = [], []       # what was asked of the model, and what it answers next
memory.set_enabled(False)   # no notes after a job: they are another call


def server(req):
    path = req.url.path
    if path == "/api/chat":
        sent.append(json.loads(req.content))
        a = script.pop(0)
        a = a(sent[-1]) if callable(a) else a
        if "error" in a:
            return httpx.Response(200, text=json.dumps({"error": a["error"]}) + "\n")
        L = [{"message": {"thinking": a.get("think", "Let me see. ")}}] + ([{"message": {"content": a["text"]}}] if a.get("text") else [])
        L += [{"message": {"tool_calls": [{"function": {"name": n, "arguments": x}} for n, x in a["calls"]]}}] if a.get("calls") else []
        return httpx.Response(200, text="".join(json.dumps(x) + "\n" for x in L + [{"done": True, "message": {}, "prompt_eval_count": 100, "eval_count": 20, "prompt_eval_duration": 1e9, "eval_duration": 1e9}]))
    return httpx.Response(200, json={"/api/ps": {"models": [{"name": M, "size": 10, "size_vram": 5}]}, "/api/tags": {"models": [{"name": M, "size": 10}]}}.get(path, {}))


def fresh_client():
    agent.client = httpx.AsyncClient(base_url="http://m", transport=httpx.MockTransport(server))


def project(kind="app", platform="desktop", **more):
    cols = {"name": "Factory", "created": time.time(), "model": M, "num_ctx": 131072, "kind": kind, "platform": platform if kind == "app" else None, **more}
    pid = db.ex(f"INSERT INTO projects({','.join(cols)}) VALUES({','.join('?' * len(cols))})", *cols.values())
    db.project_dir(pid).mkdir(parents=True, exist_ok=True)
    return pid


async def _work():
    """What the worker does: everything that waits, one after the other."""
    n = 0
    while not agent.QUEUE.empty():
        await agent.run_agent(agent.QUEUE.get_nowait())
        n += 1
    return n


def work():
    async def go():
        fresh_client()
        return await _work()
    return asyncio.run(go())


def say(pid, text="", answers=None, *replies):
    """The user says something and the model answers with replies. -> the state afterwards"""
    script[:] = replies
    asyncio.run(talk.say(pid, text, answers))
    work()
    return talk.state(pid)


ask = lambda *qs: ("ask_user", {"questions": [{"question": q, "answers": a} for q, a in qs]})
plan = lambda *steps, kind="build", platform="desktop", agreed=("It fits on the screen.",), goal="A factory to watch.": ("write_plan", {"kind": kind, "platform": platform, "goal": goal, "agreed": list(agreed), "steps": [{"title": t, "done_when": d} for t, d in steps]})
TWO = plan(("Build the line", "It runs."), ("Add breakdowns", "You can repair them."))

# ---------------------------------------------------------------- questions and answers
pid = project()
asyncio.run(talk.say(pid, "A miniature factory"))
s = talk.state(pid)
check("while it answers: what the user said is there, and it says that it's thinking", [r["text"] for r in s["rows"]] == ["A miniature factory"] and s["busy"] and s["plan"] is None and s["can"], s)
try:
    asyncio.run(talk.say(pid, "And another thing"))
    ok = False
except talk.TalkError as e:
    ok = "still writing" in str(e)
check("one thing at a time", ok)
run = db.one("SELECT * FROM runs WHERE project_id=?", pid)
home = pages.home()
check("Home knows that this is a talk, not a job", [(x["project"], x["talk"]) for x in home["queue"]] == [("Factory", 1)], home["queue"])
check("the project doesn't list it as a job", main.get_project(pid)["runs"] == [] and pages.projects()[0]["last_run_id"] is None and pages.projects()[0]["talked"])
script[:] = [{"text": "Doable. Two things:", "calls": [ask(("What if storage is full?", ["Sell products", "Stop"]), ("What is it called?", []))]}]
work()
s = talk.state(pid)
r = s["rows"][-1]
check("its answer, with questions to tap and one to type", r["who"] == "model" and r["text"] == "Doable. Two things:" and r["asked"] == [{"question": "What if storage is full?", "answers": ["Sell products", "Stop"]}, {"question": "What is it called?", "answers": []}] and s["busy"] is None and r["seconds"] is not None, s)
check("nothing is left of the run", not db.one("SELECT id FROM runs WHERE project_id=?", pid) and not db.one("SELECT id FROM steps WHERE run_id=?", run["id"]) and not agent.LIVE)
m = sent[-1]["messages"]
check("it is told what it should know, once", [x["role"] for x in m] == ["system", "user"] and m[1]["content"].startswith("A miniature factory\n\n[system] What you should know:\n- The user picked: build, platform desktop.") and "The job has no virtual machine." in m[1]["content"]
      and "Files from the user: none." in m[1]["content"] and "120 rounds" in m[0]["content"], m[1]["content"])
names = [t["function"]["name"] for t in sent[-1]["tools"]]
check("it can ask, plan and look things up, but not write or run anything", names == ["ask_user", "write_plan", "web_search", "web_read"], names)

s = say(pid, "Make it pretty", [{"question": "What if storage is full?", "answer": "Sell products"}, {"question": "What is it called?", "answer": ""}], {"text": "Then this is the prompt.", "calls": [TWO]})
m2 = sent[-1]["messages"]
check("the second time it only has to read what's new: everything before is word for word the same", m2[:len(m)] == m and [x["role"] for x in m2[len(m):]] == ["assistant", "tool", "user"], [x["role"] for x in m2])
check("... with its own thought and call, as it was trained", m2[2].get("thinking") and m2[2]["tool_calls"][0]["function"]["name"] == "ask_user" and m2[3]["content"] == "The user sees it now.", m2[2])
check("picked answers come with their question, unanswered ones not at all", m2[4]["content"] == "What if storage is full? Sell products\nMake it pretty", m2[4]["content"])
you = s["rows"][-2]
check("the page can show what was picked", you["asked"] == [{"question": "What if storage is full?", "answer": "Sell products"}] and you["text"] == "Make it pretty", you)

# ---------------------------------------------------------------- the prompt that comes out of it
p = s["plan"]
check("the plan: goal, what was agreed, steps", p["goal"] == "A factory to watch." and p["agreed"] == ["It fits on the screen."] and [x["title"] for x in p["steps"]] == ["Build the line", "Add breakdowns"] and p["next"] == 0 and p["stop"] is True and s["rows"][-1]["planned"], p)
want = """A factory to watch.

What we agreed:
- It fits on the screen.

This is step 1 of 2: Build the line

Done when: It runs.
If that isn't so when you stop, begin your answer with "Not finished:" and say what is missing.

All the steps, so you know where it leads. Do only this one now; each of the others is a job of its own:
1. Build the line (this one)
2. Add breakdowns

In the user's own words, from the talk before this (where they differ, the above counts):
"A miniature factory"
"Make it pretty\""""
check("the prompt, word for word", p["prompt"] == want, p["prompt"])
s = talk.change(pid, {"agreed": ["It fits on 1280 x 800.", " ", "Selling brings money."], "steps": [{"title": "Build the line", "done_when": "It runs."}]})
check("the user changes it", s["plan"]["agreed"] == ["It fits on 1280 x 800.", "Selling brings money."] and "- Selling brings money." in s["plan"]["prompt"] and "step 1 of" not in s["plan"]["prompt"] and "\nBuild the line\n" in s["plan"]["prompt"], s["plan"])
s = say(pid, "Add sound", None, {"text": "Added.", "calls": [plan(("Build the line", "It runs."), agreed=("It has sound.",))]})
c = sent[-1]["messages"][-1]["content"]
check("the model learns what the user changed", c.startswith("Add sound\n\n[system] What changed:\n- The user changed the plan themself. It says now: {") and "1280 x 800" in c and "The user picked" not in c, c)
s = say(pid, "Fine", None, {"text": "Good."})
check("... and only once", sent[-1]["messages"][-1]["content"] == "Fine" and s["plan"]["agreed"] == ["It has sound."], sent[-1]["messages"][-1])
for bad, why in (({"goal": " "}, "a goal"), ({"steps": []}, "at least one step")):
    try:
        talk.change(pid, bad)
        ok = False
    except talk.TalkError as e:
        ok = why in str(e)
    check(f"a plan without {why} is refused", ok)

# ---------------------------------------------------------------- when the model slips
pid2 = project()
s = say(pid2, "Something", None, {"text": "A few choices shape it:"}, {"calls": [ask(("Which?", ["This", "That"]))]})
check("it announces questions but asks none: it's told so and asks", s["rows"][-1]["asked"] and s["rows"][-1]["text"] == "A few choices shape it:" and "ask_user was not called" in sent[-1]["messages"][-1]["content"], s["rows"][-1])
s = say(pid2, "This", None, {"text": "Here.", "calls": [("write_plan", {"kind": "build", "goal": "", "agreed": [], "steps": []})]}, {"calls": [plan(("Do it", "It works."))]})
check("a plan that isn't one: it reads why and writes it again", "ERROR: a plan needs a goal" in sent[-1]["messages"][-1]["content"] and s["plan"]["steps"][0]["title"] == "Do it", (sent[-1]["messages"][-1], s["plan"]))
s = say(pid2, "Hm", None, {"calls": [("ask_user", '{"questions": [{"question": "Red?", "answers": ["Yes", "Yes", "No", "A", "B"]}, {"question": "", "answers": []}, 7]}')]}, {"text": "Sorry."})
s = say(pid2, "Hm", None, {"calls": [("ask_user", {"say": "Hard, because it moves.", "questions": [{"question": "Fast?", "answers": ["Yes", "No"]}]})]})
check("what it says inside the call is what the page shows", s["rows"][-1]["text"] == "Hard, because it moves." and s["rows"][-1]["asked"][0]["question"] == "Fast?", s["rows"][-1])
check("broken questions don't break the talk", s["rows"][-1]["state"] == "done", s["rows"][-1])
s = say(pid2, "Hm", None, {"calls": [ask(("Red?", ["Yes", "Yes", "No", "A", "B", "C"]), ("B?", ["1"]), ("C?", ["1"]), ("D?", ["1"]))]})
check("at most 3 questions, with 4 different answers", [q["question"] for q in s["rows"][-1]["asked"]] == ["Red?", "B?", "C?"] and s["rows"][-1]["asked"][0]["answers"] == ["Yes", "No", "A", "B"], s["rows"][-1])
s = say(pid2, "Again", None, {"error": "bad call"}, {"text": "Now it works."})
check("a reply that can't be read is asked for again", s["rows"][-1]["text"] == "Now it works.", s["rows"][-1])
s = say(pid2, "Again", None, *[{"error": "bad call"}] * 3)
check("three of them: it says so and nothing is lost", s["rows"][-1]["state"] == "failed" and s["rows"][-2]["text"] == "Again" and s["busy"] is None and not db.one("SELECT id FROM runs WHERE project_id=?", pid2), s["rows"][-2:])
script[:] = [{"text": "Here I am."}]
asyncio.run(talk.again(pid2)), work()
s = talk.state(pid2)
check("try again answers the same words", [r["text"] for r in s["rows"][-2:]] == ["Again", "Here I am."], s["rows"][-3:])

# ---------------------------------------------------------------- looking into files, but nothing else
pid3 = project("re")
db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,?,?)", pid3, "router.bin", 15700000, "x", time.time())
looked = []
sandbox.call = lambda p, name, args, t=200: looked.append((p, name, args)) or "SquashFS " * 2000
s = say(pid3, "Does it have a backdoor?", None, {"calls": [("strings", {"path": "router.bin"}), ("write_file", {"path": "a.py", "content": "x"})]}, {"text": "It's a router.", "calls": [plan(("Look for hidden accounts", "Each is proven."), kind="take_apart", platform="", goal="Hidden accounts in the router")]})
names = [t["function"]["name"] for t in sent[0 - 1]["tools"]]
check("with files it can look into them", set(names) == {"ask_user", "write_plan", *talk.LOOK, *talk.WEB}, names)
last = sent[-1]["messages"]
check("what it sees is cut to a size, and writing is refused", looked and looked[0][1] == "strings" and "[cut here, 18,000 characters in all]" in last[-2]["content"] and len(last[-2]["content"]) < 5100 and last[-1]["content"].startswith("ERROR"), (len(last[-2]["content"]), last[-1]))
check("no platform for taking apart", s["plan"]["kind"] == "take_apart" and s["plan"]["platform"] is None, s["plan"])
db.ex("UPDATE projects SET web_enabled=0 WHERE id=?", pid3)
s = say(pid3, "Go on", None, {"text": "Yes."})
names = [t["function"]["name"] for t in sent[-1]["tools"]]
check("web off: it can't search either, and is told", "web_search" not in names and "Looking things up on the web is off" in sent[-1]["messages"][-1]["content"], (names, sent[-1]["messages"][-1]))
hardware.set_setting("vm_screen:box", "1280 x 800")
db.ex("INSERT INTO vm_projects(project_id,vm,net,after,ask) VALUES(?,?,?,?,1)", pid3, "box", "internet", "keep")
check("it knows the machine and how large its screen is", any("virtual machine box, a complete computer with internet" in x and "its screen is 1280 x 800" in x for x in talk._facts(pid3)), talk._facts(pid3))
png = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + (1024).to_bytes(4) + (768).to_bytes(4)


class Http:
    __enter__ = lambda s: s
    __exit__ = lambda s, *a: None
    get = lambda s, p: httpx.Response(200, content=png)


real, vm._http = vm._http, lambda t: Http()
vm.picture("box")
vm._http = real
check("... from its last picture", hardware.get_setting("vm_screen:box") == "1024 x 768")

# ---------------------------------------------------------------- its steps as jobs
jobs = []
pid4 = project()
say(pid4, "A factory", None, {"text": "Here.", "calls": [TWO]})


async def job(rid, answer, status="done"):
    """A job that is over, without its work."""
    db.ex("UPDATE runs SET status=?, started=?, finished=?, answer=? WHERE id=?", status, time.time() - 60, time.time(), answer, rid)
    on = talk.over(rid)
    if on:
        await talk.goes_on(on)
    return on

rid = asyncio.run(talk.go(pid4))
r = db.one("SELECT * FROM runs WHERE id=?", rid)
s = talk.state(pid4)
check("a step is a job with the prompt the page showed", r["prompt"].startswith("A factory to watch.") and "This is step 1 of 2" in r["prompt"] and r["title"] == "Step 1 of 2: Build the line" and r["step"] == 0 and r["status"] == "queued", r)
check("while it runs nothing else can start", s["plan"]["running"] == 0 and s["plan"]["next"] is None and s["plan"]["prompt"] is None, s["plan"])
try:
    asyncio.run(talk.go(pid4))
    ok = False
except talk.TalkError:
    ok = True
check("... also not by a second tap", ok)
main.cancel(rid)
s = talk.state(pid4)
check("taken out before its turn: the step is as if it never started", s["plan"]["steps"][0]["state"] == "" and s["plan"]["next"] == 0, s["plan"]["steps"])
rid = asyncio.run(talk.go(pid4))
on = asyncio.run(job(rid, "**Not finished:** the arms are missing."))
s = talk.state(pid4)
check("not finished: the step can be done again, and nothing goes on by itself", s["plan"]["steps"][0]["state"] == "partly" and s["plan"]["next"] == 0 and on is None and "Go on from there, don't start over" in s["plan"]["prompt"], s["plan"])
s = talk.change(pid4, {"agreed": ["It is loud."]})
check("... also after the user changed something else", s["plan"]["steps"][0]["state"] == "partly" and "Go on from there" in s["plan"]["prompt"], s["plan"]["steps"])
rid = asyncio.run(talk.go(pid4))
asyncio.run(job(rid, "The line runs."))
s = talk.state(pid4)
check("done: the next one is up, and waits for the user", s["plan"]["steps"][0]["state"] == "done" and 55 < s["plan"]["steps"][0]["took"] < 65 and s["plan"]["next"] == 1 and "1. Build the line (done)\n2. Add breakdowns (this one)" in s["plan"]["prompt"], s["plan"])
texts = [x[2] for x in notify._due() if x[0] == "run"] if notify._set("since", "0") is None else []
check("the alert on the phone says which step, not what it is about", any("**Factory**, step 1 of 2 is done" in t for t in texts) and not any("Build the line" in t for t in texts), texts)
s = say(pid4, "Add a siren", None, {"text": "Added.", "calls": [plan(("Build the line", "again"), ("Add breakdowns and a siren", "You hear it."))]})
c = sent[-1]["messages"][-1]["content"]
check("the model knows what is done, and what the user changed", 'Step "Build the line" of the plan is done' in c and "It is loud." in c and "The line runs." in c, c)
check("a new plan keeps the finished step and doesn't do it twice", [(x["title"], x["state"]) for x in s["plan"]["steps"]] == [("Build the line", "done"), ("Add breakdowns and a siren", "")], s["plan"]["steps"])
talk.change(pid4, {"stop": False, "steps": [{"title": "Breakdowns", "done_when": "x"}, {"title": "Siren", "done_when": "y"}]})
rid = asyncio.run(talk.go(pid4))
on = asyncio.run(job(rid, "Breakdowns work."))
s = talk.state(pid4)
check("without stops the next step starts by itself", on == pid4 and s["plan"]["running"] == 2 and db.one("SELECT title FROM runs WHERE id=?", s["plan"]["steps"][2]["run"])["title"] == "Step 3 of 3: Siren", s["plan"])
asyncio.run(job(s["plan"]["steps"][2]["run"], "", "failed"))
s = talk.state(pid4)
check("a step that failed can be tried again", s["plan"]["steps"][2]["state"] == "stopped" and s["plan"]["next"] == 2)
asyncio.run(job(asyncio.run(talk.go(pid4)), "Siren works."))
s = talk.state(pid4)
check("all done: nothing left to start", s["plan"]["next"] is None and s["plan"]["running"] is None and all(x["state"] == "done" for x in s["plan"]["steps"]), s["plan"])
pid5 = project()
say(pid5, "A factory", None, {"text": "Here.", "calls": [TWO]})
asyncio.run(job(asyncio.run(talk.go(pid5)), "Not finished: x"))
rid = asyncio.run(talk.go(pid5, 1))
check("the user is happy with an unfinished step: on with the next", db.one("SELECT step FROM runs WHERE id=?", rid)["step"] == 1 and talk.state(pid5)["plan"]["steps"][0]["state"] == "done", talk.state(pid5)["plan"])

# a real job, from the queue: the talk is over, the job begins
while not agent.QUEUE.empty():
    agent.QUEUE.get_nowait()
pid6 = project("re")
s = say(pid6, "A timer for the kitchen", None, {"text": "That is an app.", "calls": [plan(("Build the timer", "It beeps."), platform="web", goal="A kitchen timer")]})
asyncio.run(talk.go(pid6))
q = db.one("SELECT kind, platform FROM projects WHERE id=?", pid6)
check("the plan is for something else than was picked: the project changes with it", (q["kind"], q["platform"]) == ("app", "web"), q)
script[:] = [{"text": "The timer is built and beeps."}]
work()
r = db.one("SELECT * FROM runs WHERE project_id=?", pid6)
check("the job itself: done, with its answer", r["status"] == "done" and r["answer"] == "The timer is built and beeps." and talk.state(pid6)["plan"]["steps"][0]["state"] == "done", r)
check("... with the tools of a job, not of a talk", "write_file" in [t["function"]["name"] for t in sent[-1]["tools"]] and "ask_user" not in [t["function"]["name"] for t in sent[-1]["tools"]])
v = db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,status,created) VALUES(?,?,?,?,?,?)", pid3, "Old question", M, 131072, "done", time.time())
talk._save(pid3, talk._checked({"kind": "build", "platform": "web", "goal": "g", "agreed": [], "steps": [{"title": "t", "done_when": "d"}]}, None, pid3))
try:
    asyncio.run(talk.go(pid3))
    ok = False
except talk.TalkError as e:
    ok = "Start a new one" in str(e)
check("... but not when it already did something else", ok and db.one("SELECT kind FROM projects WHERE id=?", pid3)["kind"] == "re")

# ---------------------------------------------------------------- "Plan it": what kind of job it is comes out of the talk
while not agent.QUEUE.empty():
    agent.QUEUE.get_nowait()
pid8 = main.create_project(main.NewProject(name="Idea", model=M, undecided=True))["id"]
vm._names = lambda: [{"name": "box", "state": "on"}]


def begin(pid):
    """Starts the job, but doesn't do it."""
    rid = asyncio.run(talk.go(pid))
    while not agent.QUEUE.empty():
        agent.QUEUE.get_nowait()
    return rid

vm.save_settings(pid8, "box")
s = say(pid8, "something for my recipes", None, {"text": "Sure.", "calls": [plan(("Build it", "It works."), platform="web", goal="A recipe book")]})
c = sent[-1]["messages"][1]["content"]
check("nobody picked a kind: it's told to find out", "The user hasn't picked a kind of job" in c and "The user picked" not in c and "with internet when something is built, without a network when something is taken apart" in c, c)
check("until then the machine gets no network", vm.settings(pid8)["net"] == "off" and db.one("SELECT undecided FROM projects WHERE id=?", pid8)["undecided"] == 1, vm.settings(pid8))
begin(pid8)
q = db.one("SELECT kind, platform, undecided FROM projects WHERE id=?", pid8)
check("the plan decides: an app, with internet in its machine", (q["kind"], q["platform"], q["undecided"]) == ("app", "web", 0) and vm.settings(pid8)["net"] == "internet", (q, vm.settings(pid8)))
pid9 = main.create_project(main.NewProject(name="Idea", model=M, undecided=True))["id"]
vm.save_settings(pid9, "box", net="off")
say(pid9, "an app", None, {"text": "Sure.", "calls": [TWO]})
begin(pid9)
check("a network the user chose stays", vm.settings(pid9)["net"] == "off", vm.settings(pid9))
pid10 = main.create_project(main.NewProject(name="Idea", model=M, undecided=True))["id"]
say(pid10, "what is in this file", None, {"text": "Sure.", "calls": [plan(("Look", "All is listed."), kind="take_apart", platform="", goal="What is in it")]})
begin(pid10)
q = db.one("SELECT kind, platform, undecided FROM projects WHERE id=?", pid10)
check("... or something to take apart", (q["kind"], q["platform"], q["undecided"]) == ("re", None, 0), q)
check("an app that was picked as one is never undecided", main.create_project(main.NewProject(name="x", model=M, kind="app", platform="web", undecided=True))["undecided"] == 0)
db.ex("UPDATE runs SET status='done', finished=? WHERE project_id IN (?,?,?)", time.time(), pid8, pid9, pid10)

# ---------------------------------------------------------------- stopping, restarts, and what may not be talked about
asyncio.run(talk.say(pid2, "Wait"))
main.cancel(talk.waiting(pid2)["id"])
s = talk.state(pid2)
check("stopped before its turn", s["rows"][-1]["state"] == "stopped" and s["busy"] is None and work() == 1 and not sent[-1]["messages"][-1]["content"].startswith("Wait"), s["rows"][-1])


def cancels(_):
    agent.CANCEL.add(talk.waiting(pid2)["id"])
    return {"text": "too late", "calls": [TWO]}

before = talk.get_plan(pid2)
s = say(pid2, "Wait", None, cancels)
check("stopped while it answers: nothing of it is kept", s["rows"][-1]["state"] == "stopped" and s["rows"][-1]["text"] == "You stopped it." and talk.get_plan(pid2) == before and not agent.CANCEL, s["rows"][-1])
asyncio.run(talk.say(pid2, "Hello?"))
cut_off = talk.waiting(pid2)["id"]
db.add_step(cut_off, "status", "Loading the model")
rid = asyncio.run(talk.go(pid5)) if talk.state(pid5)["plan"]["next"] is not None else talk.state(pid5)["plan"]["steps"][1]["run"]
db.ex("UPDATE runs SET status='failed' WHERE status IN ('queued','running')")
talk.startup()
s = talk.state(pid2)
check("after a restart: the answer can be asked for again", s["rows"][-1]["state"] == "failed" and "restarted" in s["rows"][-1]["text"] and s["busy"] is None and not db.one("SELECT id FROM runs WHERE talk IS NOT NULL"), s["rows"][-1])
check("... and nothing of it is left for the next job with that number", not db.one("SELECT id FROM steps WHERE run_id=?", cut_off))
check("... and the step that was cut off too", talk.state(pid5)["plan"]["steps"][1]["state"] == "stopped" and talk.state(pid5)["plan"]["next"] == 1, talk.state(pid5)["plan"]["steps"])
pid7 = project(rebuild=1)
db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,?,?)", pid7, "old.exe", 10, "x", time.time())
try:
    asyncio.run(talk.say(pid7, "Hi"))
    ok = False
except talk.TalkError as e:
    ok = "clean-room" in str(e)
check("a clean-room rebuild isn't talked about", ok and talk.state(pid7)["can"] is False)


# ---------------------------------------------------------------- over the web, and gone with its project
async def ask_pages():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://x") as c:
        a = await c.post(f"/api/projects/{pid2}/talk", json={"text": "Over the web"})
        b = await c.post(f"/api/projects/{pid2}/talk", json={"text": "Twice"})
        await c.post(f"/api/runs/{a.json()['busy']['run_id']}/cancel")
        d = await c.patch(f"/api/projects/{pid2}/plan", json={"goal": "Something else", "stop": False})
        e = await c.post(f"/api/projects/{pid2}/plan/go", json={})
        f = await c.post(f"/api/projects/{pid2}/talk", json={"text": "  "})
        g = await c.get(f"/api/projects/{pid2}")
        return a, b, d, e, f, g

a, b, d, e, f, g = asyncio.run(ask_pages())
check("say, stop, change and start over the web", a.status_code == 200 and a.json()["busy"]["run_id"] and b.status_code == 409 and d.json()["plan"]["goal"] == "Something else" and d.json()["plan"]["stop"] is False and e.status_code == 200 and f.status_code == 409, (a.text[:200], b.text, d.text[:200], e.text, f.text))
check("the project's page: the job with its short name", g.json()["runs"][0]["title"] == "Do it" and g.json()["talked"], g.json()["runs"][:1])
db.ex("UPDATE runs SET status='done', finished=? WHERE project_id=?", time.time(), pid2)
check("the next job hears what was asked before, by its short name", "The user: Do it. Something else" in agent.earlier(pid2, "x"), agent.earlier(pid2, "x"))
memory.set_enabled(True)
check("with notes on, it can look into earlier work", say(pid2, "Hm", None, {"text": "Yes."}) and "recall" in [t["function"]["name"] for t in sent[-1]["tools"]])
memory.set_enabled(False)
main.delete_project(pid2)
check("deleted with its project", not db.one("SELECT id FROM talk WHERE project_id=?", pid2) and not talk.get_plan(pid2))

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(bool(failed))
