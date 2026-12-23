"""Checks for the connection to virtual machines, RE Bench's side: asking, saving, what the user decides afterwards, the
four tools, the pages' calls, and everything that can go wrong. The machine is a pretend one made here (its "disk" is a folder, its commands run
for real); vm/test/ checks the real helper. Needs no network, model or live data:
docker run --rm --network none --tmpfs /data:uid=10001 --tmpfs /jobs:uid=10001 --tmpfs /tmp:exec -v <repo>/app:/app:ro \\
  -v <repo>/bench:/b:ro -w /app rebench:latest python3 /b/test_vm.py"""
import asyncio
import http.server
import io
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import tarfile
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path[:0] = ["/app", "/venv/lib/python3.14/site-packages"]
os.environ.update(VM_SOCKET="/tmp/vm.sock", VM_KEEP_READY="600", VM_BOOT="4", APPROVAL_TIMEOUT="20")

from PIL import Image, ImageDraw  # noqa: E402

import agent  # noqa: E402
import creator  # noqa: E402
import db  # noqa: E402
import hardware  # noqa: E402
import notify  # noqa: E402
import pages  # noqa: E402
import registry  # noqa: E402
import story  # noqa: E402
import tools  # noqa: E402
import vm  # noqa: E402

vm.HOVER, vm.PATIENCE = 0.02, 0.05          # nothing lights up slowly in the pretend machine
failed = 0
only = set(sys.argv[1:])
REAL_MEMORY = agent.meminfo


def check(name, cond, extra=""):
    global failed
    print(("PASS " if cond else "FAIL ") + name + (f"  <{str(extra)[:900]}>" if not cond else ""), flush=True)
    failed += not cond


# ---------------------------------------------------------------- the pretend machine

class Box:
    """A machine: its disk is a folder, its saved states are copies of it."""

    def __init__(self, name, memory=1024):
        self.name, self.memory = name, memory
        self.disk, self.old = Path(f"/tmp/box/{name}/disk"), Path(f"/tmp/box/{name}/saved")
        self.fresh()

    def fresh(self, on=False):
        shutil.rmtree(self.disk.parent, ignore_errors=True)
        (self.disk / "etc").mkdir(parents=True)
        (self.disk / "etc/hostname").write_text("box\n")
        self.old.mkdir()
        self.on, self.since, self.net, self.saved, self.jobs = on, 0, "open", [], {}
        self.starting = False               # is its desktop still starting?
        self.log, self.fail, self.has_agent, self.boot, self.desktop, self.size, self.skipped = [], {}, True, 0.3, True, (1280, 800), ""
        self.ending, self.dark, self.locked = 0, False, False
        self.shown, self.dull, self.late, self.cursor, self.clicked, self.mouse, self.lights, self.bar = [], lambda k, v: False, 0, None, False, (0, 0), False, False       # see picture()

    def state(self):
        up = self.on and self.has_agent and time.time() - self.since > self.boot
        return {"name": self.name, "state": "on" if self.on else "off", "cpus": 2, "memory_mb": self.memory, "agent": "connected" if up else "not connected",
                "net": self.net, "screen": True, "saved": [{k: v for k, v in s.items() if k != "disk"} for s in reversed(self.saved)], **({"os": "Ubuntu 26.04"} if up else {})}

    def turn(self, on):
        if on and not self.on:
            self.since = time.time()
        self.on = on

    def goes_down(self, again, after=0.8):
        """Like a real one: whoever asked for it is answered, and a moment later it is gone."""
        self.ending = time.time()

        def now():
            self.jobs.clear()
            self.on = self.ending = 0
            self.turn(again)
            self.since += 0.7               # it takes a little longer than being turned on
        threading.Timer(after, now).start()

    def path(self, p):
        return self.disk / p.lstrip("/")

    def does(self, k, v):
        """One action in it. Each one shows, unless it's dull there; late: so many seconds later."""
        if k == "wait":
            return time.sleep(v)
        self.clicked = k != "move"
        if k in vm.story.PLACES:
            self.mouse = tuple(v[2:] if k == "drag" else v[:2])
        if k != "move" and not self.dull(k, v):
            self.shown.append(time.time() + self.late)

    def picture(self):
        """Its screen: a square that changes with each action that shows, a text cursor that blinks, a light under the mouse, a scroll bar that fades."""
        img = Image.new("RGB", self.size, (0, 0, 0) if self.dark else (200, 0, 0) if self.locked else (30, 60, 90))
        d, n = ImageDraw.Draw(img), sum(t <= time.time() for t in self.shown)
        if self.lights:
            d.rectangle([self.mouse[0] - 30, self.mouse[1] - 12, self.mouse[0] + 30, self.mouse[1] + 12], fill=(60, 90, 120))
        if self.bar and not self.clicked:
            d.rectangle([985, 530, 989, 647], fill="gray")
        if n:
            d.rectangle([200, 600, 260, 660], fill=(n * 37 % 256, 200, 0))
        if self.cursor and (self.clicked if self.cursor[2] == "after a click" else int(time.time() / 0.2) % 2):
            d.rectangle([self.cursor[0] - 1, self.cursor[1] - 9, self.cursor[0], self.cursor[1] + 9], fill="white")
        f = io.BytesIO()
        img.save(f, "PNG")
        return f.getvalue()


BOXES = {"box": Box("box"), "other": Box("other")}
box, other = BOXES["box"], BOXES["other"]


class No(Exception):
    pass


class Helper(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def answer(self, body, status=200, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def go(self):
        u = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        parts = [urllib.parse.unquote(p) for p in u.path.strip("/").split("/")]
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            if parts == ["health"]:
                return self.answer({"version": 1, "vms": [{"name": n, "state": "on" if b.on else "off"} for n, b in BOXES.items()]})
            b = BOXES.get(parts[1])
            if not b:
                raise No(f"there is no machine called {parts[1]}", 404)
            op = parts[2]
            if op not in ("state", "screen") and not (op == "run" and self.command == "GET"):
                b.log.append(op + (":" + str(json.loads(data).get("net") or json.loads(data).get("name") or "") if self.command == "POST" and op in ("start", "net", "back", "forget", "save") else ""))
            if op in b.fail:
                n, text, status = b.fail[op]
                if n:
                    b.fail[op] = (n - 1, text, status)
                    raise No(text, status)
            if op == "file":
                p = b.path(q["path"])
                if self.command == "PUT":
                    if not b.on:
                        raise No("the machine is off", 409)
                    p.write_bytes(data)
                    p.chmod(0o755 if q.get("run") == "1" else 0o644)
                    return self.answer({"ok": True})
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.close_connection = True
                all_ = p.read_bytes()
                for i in range(0, len(all_), 100_000):
                    if "broken" in b.fail and i:
                        return None
                    part = all_[i:i + 100_000]
                    self.wfile.write(b"%x\r\n%b\r\n" % (len(part), part))
                return self.wfile.write(b"0\r\n\r\n")
            if op == "screen":
                if not b.on:
                    raise No("the machine is off", 409)
                return self.answer(b.picture(), kind="image/png")
            if op == "state":
                return self.answer(b.state())
            if op == "run" and self.command == "GET":
                job = b.jobs.get(q["id"])
                if not b.on or not job:
                    raise No("the guest agent in the machine does not answer", 424)
                if job.poll() is None:
                    return self.answer({"done": False})
                out, err = job.done if hasattr(job, "done") else (Path(job.o).read_text(), Path(job.e).read_text())
                return self.answer({"done": True, "code": job.returncode, "signal": None, "out": out, "err": err, "left_out": [0, 0]})
            body = json.loads(data or b"{}")
            if op == "run":
                if not b.on or b.state()["agent"] != "connected":
                    raise No("the guest agent in the machine does not answer", 424)
                return self.answer({"id": self.start(b, body)})
            if op == "act":
                b.log.append(json.dumps(body["actions"]))
                b.told = body.get("size")
                b.dark = b.dark == "for good" and b.dark
                for a in body["actions"]:
                    b.does(*next(iter(a.items())))
                return self.answer({"did": len(body["actions"]), "skipped": b.skipped})
            if op == "end":
                for j in b.jobs.values():
                    j.poll() is None and j.kill()
                return self.answer({"ok": True})
            if op == "start":
                b.turn(True)
                b.net = body.get("net") or b.net
            elif op == "stop":
                if not (b.fail.get("won't stop") and not body.get("force")):
                    b.on, b.net = False, "open"
            elif op == "net":
                if not b.on:
                    raise No("Requested operation is not valid: domain is not running", 409)
                b.net = body["net"]
            elif op == "save":
                name = f"{len(b.saved)}-{time.time()}"
                shutil.copytree(b.disk, b.old / name, symlinks=True)
                b.saved.append({"name": body["name"], "title": body["title"], "at": time.time(), "was": "on" if b.on else "off", "ours": body["name"].startswith("rebench-"),
                                "current": True, "disk": b.old / name})
            elif op in ("back", "forget"):
                s = next((s for s in b.saved if s["name"] == body["name"]), None)
                if not s and op == "forget":        # like the real one: gone is gone
                    return self.answer(b.state())
                if not s:
                    raise No("that saved state is gone", 404)
                if op == "forget":
                    b.saved.remove(s)
                else:
                    shutil.rmtree(b.disk)
                    shutil.copytree(s["disk"], b.disk, symlinks=True)
                    b.on, b.net = s["was"] == "on", "open"
            return self.answer(b.state())
        except No as e:
            self.answer({"error": e.args[0]}, e.args[1])

    def start(self, b, body):
        n = str(len(b.jobs))
        here = b.path(body["folder"])
        here.mkdir(parents=True, exist_ok=True)
        b.path("/var/tmp").mkdir(parents=True, exist_ok=True)
        cmd = body["command"]
        if "loginctl unlock-session" in cmd:
            cmd, b.locked = "echo unlocked" if b.locked else "true" if b.desktop else "echo nobody", False
        elif "is-system-running" in cmd:
            cmd = "echo stopping; false" if b.ending else "echo running"
        elif word := next((w for w in ("systemctl reboot", "poweroff") if w in cmd), None):
            b.goes_down("reboot" in word)
            cmd = cmd.replace(word, "true")
        if body.get("desktop") and not b.desktop:
            cmd = f"echo 'nobody is logged in to the desktop of the machine{', but it has only just started' * b.starting}' >&2; exit 98"
        for d in ("/srv/rebench", "/var/tmp", "/home/"):
            cmd = cmd.replace(d, f"{b.disk}{d}")
        o, e = f"/tmp/box/{b.name}/o{n}", f"/tmp/box/{b.name}/e{n}"
        j = subprocess.Popen(["timeout", str(body["timeout"]), "bash", "-c", cmd], cwd=here, stdin=subprocess.DEVNULL, stdout=open(o, "w"), stderr=open(e, "w"), start_new_session=True)
        j.o, j.e = o, e
        b.jobs[n] = j
        b.log.append(f"$ {body['command']}")
        return n

    do_GET = do_POST = do_PUT = go

    def log_message(self, *_):
        pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


def helper(on=True):
    if on and not hasattr(helper, "server"):
        Path(vm.SOCKET).unlink(missing_ok=True)
        helper.server = Server(vm.SOCKET, Helper)
        threading.Thread(target=helper.server.serve_forever, daemon=True).start()
    if not on and hasattr(helper, "server"):
        helper.server.shutdown()
        helper.server.server_close()
        Path(vm.SOCKET).unlink(missing_ok=True)
        del helper.server


# ---------------------------------------------------------------- made-up projects, runs and answers

def project(kind="re", vm_name="box", after="back", **more):
    cols = {"name": "Test project", "created": time.time(), "model": "m", "num_ctx": 32768, "kind": kind, "platform": "cli" if kind == "app" else None, **more}
    pid = db.ex(f"INSERT INTO projects({','.join(cols)}) VALUES({','.join('?' * len(cols))})", *cols.values())
    db.project_dir(pid).mkdir(parents=True, exist_ok=True)
    if vm_name:
        vm.save_settings(pid, vm_name, after=after)
    return pid


def run(pid):
    return db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,status,created) VALUES(?,?,?,?,?,?)", pid, "Do it", "m", 32768, "running", time.time())


def over(rid, status="done"):
    db.ex("UPDATE runs SET status=?, finished=? WHERE id=?", status, time.time(), rid)


def use(pid, rid, name, **args):
    """A tool call the way a run makes it. -> (went well, text)"""
    try:
        args = registry.validate(name, args, tools.schemas(rid))
        args.pop("__ignored__", None)
        return True, tools.execute(pid, rid, name, args)
    except (tools.ToolError, ValueError) as e:
        return False, str(e)


class Answer:
    """The user: answers the questions of a run as they come."""

    def __init__(self, *answers, then=None):
        self.answers, self.asked, self.then, self.stop = list(answers), [], then, False

    def __enter__(self):
        def loop():
            while not self.stop:
                for a in db.q("SELECT * FROM approvals WHERE status='pending'"):
                    self.asked.append(story.ask(a))
                    if self.then:
                        self.then()
                    if self.answers:
                        hardware.decide(a["id"], self.answers.pop(0))
                time.sleep(0.05)
        self.t = threading.Thread(target=loop, daemon=True)
        self.t.start()
        return self

    def __exit__(self, *_):
        self.stop = True
        self.t.join()


def fresh(on=False):
    """Everything as at the start: no machine in use, both off."""
    db.ex("DELETE FROM vm_use")
    db.ex("DELETE FROM approvals")
    db.ex("UPDATE runs SET status='done' WHERE status='running'")
    box.fresh(on), other.fresh()
    vm._zoom.clear()


def sent(all_=False):
    """What was done with its mouse and keyboard since the last time, without the moves that only bring the mouse to where the next click is."""
    calls = [json.loads(x) for x in box.log if x.startswith("[")]
    box.log = [x for x in box.log if not x.startswith("[")]
    if all_:
        return calls
    then = [next(iter(c[0].items())) for c in calls[1:]] + [("", [])]
    return [a for c, (k, v) in zip(calls, then) for a in (c[:-1] if k in vm.CLICKS and c[-1].get("move") == v[:2] else c)]


def last_use():
    return db.one("SELECT * FROM vm_use ORDER BY id DESC LIMIT 1")


# ---------------------------------------------------------------- the checks

def test_settings():
    fresh()
    pid, app = project(vm_name=None), project("app", vm_name=None)
    r1 = run(pid)
    names = lambda r: {s["function"]["name"] for s in tools.schemas(r)}
    check("off unless switched on: no tools, nothing said about it", not names(r1) & set(vm.TOOLS) and vm.prompt(pid) == "" and vm.settings(pid)["vm"] is None)
    ok, t = use(pid, r1, "vm_run", command="id")
    check("... and a call is refused", not ok and "no virtual machine is switched on" in tools_error(pid, r1), t)
    check("an unknown program gets no network, an own app the internet", vm.settings(pid)["net"] == "off" and vm.settings(app)["net"] == "internet")
    s = vm.save_settings(pid, "box")
    check("switched on: it stays as it is after a run, unless the user says otherwise", s == {"vm": "box", "net": "off", "after": "keep", "ask": True, "clean": False}, s)
    check("the run has its tools now, and is told about them", set(vm.TOOLS) & names(r1) == {"vm_run", "vm_copy", "vm_screen"} and "'box'" in vm.prompt(pid) and "no network" in vm.prompt(pid)
          and "the user goes in, looks at what you did" in vm.prompt(pid) and "leave the passwords in it alone" in vm.prompt(pid) and "vm_reset" not in vm.prompt(pid), vm.prompt(pid))
    check("another project still has none", not names(run(app)) & set(vm.TOOLS))
    for bad in ({"vm": "nope"}, {"vm": "box", "net": "wifi"}, {"vm": "box", "after": "later"}):
        try:
            vm.save_settings(pid, **bad)
            check(f"refused: {bad}", False)
        except vm.VmError as e:
            check(f"refused: {bad}", vm.settings(pid) == s, e)
    s = vm.save_settings(pid, "box", net="open", after="back", ask=False)
    check("choices are kept", s == {"vm": "box", "net": "open", "after": "back", "ask": False, "clean": False} and "never scan" in vm.prompt(pid) and "it is put back as it was" in vm.prompt(pid), s)
    check("the model can only put it back where that happens by itself anyway", set(vm.TOOLS) <= names(r1) and "vm_reset" in vm.prompt(pid))
    check("switched off again", vm.save_settings(pid, None)["vm"] is None and not names(r1) & set(vm.TOOLS))
    re_ = project("app", rebuild=1, vm_name="box")
    (db.project_dir(re_) / "old.exe").write_bytes(b"MZ")
    db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,?,?)", re_, "old.exe", 2, "", time.time())
    s = vm.save_settings(re_, "box")
    check("a clean-room rebuild is one", s["clean"] and s["after"] == "back", s)
    helper(False)
    check("the helper is gone: no tools, no crash", not vm.schemas(re_) and vm.status() == {"set_up": False, "vms": [], "error": None})
    helper()


def tools_error(pid, rid):
    try:
        tools.execute(pid, rid, "vm_run", {"command": "id"})
    except tools.ToolError as e:
        return str(e)
    return ""


def test_use():
    fresh()
    pid = project()
    r1 = run(pid)
    with Answer("approve") as user:
        ok, t = use(pid, r1, "vm_run", command="echo hello; echo oops >&2; echo new > made.txt; exit 3")
    check("the command ran, with everything it said", ok and "exit code: 3" in t and "--- stdout ---\nhello" in t and "--- stderr ---\noops" in t, t)
    check("the model is told about the machine first", t.startswith("(box is ready: 2 CPUs, 1 GB of memory, without a network. Its state was saved and comes back after this run.)"), t)
    check("asked once, in plain words", len(user.asked) == 1 and user.asked[0]["say"] == "It wants to use your virtual machine box. First it would:" and "echo hello" in user.asked[0]["args"]
          and user.asked[0]["facts"] == ["Its state is saved first. It is turned on, and put back as it was afterwards.", "It has no network while the run uses it.", "Your OK covers this whole run and what you ask right after it."]
          and user.asked[0]["yes"] == "Allow", user.asked)
    check("saved before it was turned on, then started without a network", [x for x in box.log if x[0] != "$"][:3] == [f"save:rebench-{last_use()['id']}", "start:off", "run"], box.log)
    check("the saved state says what it is from", box.saved[0]["title"] == "Before a run in “Test project”" and box.saved[0]["was"] == "off", box.saved)
    ok, t = use(pid, r1, "vm_run", command="cat made.txt")
    check("the next command: no question, no note, same machine", ok and t.startswith("exit code: 0") and "new" in t and len(db.q("SELECT id FROM approvals")) == 1, t)
    check("in use, for every page to see", [(u["vm"], u["state"], u["project"]) for u in vm.in_use()] == [("box", "on", "Test project")], vm.in_use())
    over(r1)
    vm._finished()
    u = last_use()
    check("after the run it stays on for the next question", u["state"] == "ready" and 590 < u["until"] - time.time() <= 600 and box.on, u)
    r2 = run(pid)
    vm.run_starts(r2, pid)
    u = last_use()
    check("the next question of the same project keeps it", u["state"] == "on" and u["run_id"] == r2 and u["until"] is None, u)
    ok, t = use(pid, r2, "vm_run", command="cat made.txt")
    check("... with everything still there, without asking again", ok and "new" in t and len(db.q("SELECT id FROM approvals")) == 1, t)
    over(r2)
    vm._finished()
    db.ex("UPDATE vm_use SET until=? WHERE id=?", time.time() - 1, u["id"])
    vm._end_ready("until<?", time.time())
    u = last_use()
    check("when nobody asks more it is put back: off, and the new file is gone", u["state"] == "done" and u["note"] == "put back as it was" and not box.on and not box.path("/srv/rebench/made.txt").exists() and box.saved == [], (u, box.saved))
    log = pages.hardware_log()[0]
    check("the log says so in plain words", log["say"] == "Worked in box" and log["how"] == "it was put back" and "3 actions; put back as it was" in log["exact"] and len([x for x in pages.hardware_log() if x["project_id"] == pid]) == 1, log)
    pid2 = project()
    vm.save_settings(pid2, "box", ask=False)
    r3 = run(pid2)
    ok, t = use(pid2, r3, "vm_run", command="echo no question")
    check("'ask first' switched off: no question while the machine is off", ok and not db.q("SELECT id FROM approvals WHERE run_id=?", r3), t)
    over(r3)
    r4, pid3 = run(pid), pid
    vm.run_starts(r4, pid3)
    check("a run of another project ends it first", last_use()["state"] == "done" and not box.on, last_use())


def test_answers():
    fresh()
    pid = project()
    r1 = run(pid)
    with Answer("deny") as user:
        ok, t = use(pid, r1, "vm_run", command="id")
        ok2, t2 = use(pid, r1, "vm_screen")
    check("a no is a no: nothing is done to the machine", not ok and "didn't allow" in t and box.log == [] and last_use() is None, (t, box.log))
    check("... and it isn't asked again in that run", not ok2 and "didn't allow" in t2 and len(user.asked) == 1, t2)
    log = pages.hardware_log()[0]
    check("the log has the no", log["say"] == "Asked to use box" and log["how"] == "you said no", log)
    steps = [s["content"] for s in db.q("SELECT content FROM steps WHERE run_id=? AND kind='status'", r1)]
    check("the run's own notes read well", steps == ["The use of box was denied."], steps)
    r2 = run(pid)
    with Answer() as user:
        t0 = time.time()
        threading.Timer(1, agent.CANCEL.add, [r2]).start()
        ok, t = use(pid, r2, "vm_run", command="id")
    agent.CANCEL.discard(r2)
    check("stopped while the question waits", not ok and time.time() - t0 < 4 and box.log == [], (t, time.time() - t0))
    # the third answer: yes, and it may use the internet
    fresh()
    r5 = run(pid)
    with Answer("approve", then=lambda: vm.save_settings(pid, "box", net="internet")) as user:
        ok, t = use(pid, r5, "vm_run", command="id")
    steps = [s["content"] for s in db.q("SELECT content FROM steps WHERE run_id=? AND kind='status'", r5)]
    check("allowed with internet: that is what it gets, at once", ok and user.asked[0]["can_net"] and len(user.asked) == 1 and box.net == "internet" and "with internet, but cut off from the home network" in t
          and steps == ["You approved the use of box.", "You changed its network: with internet, but cut off from your home network."], (t, steps, box.net))
    vm.save_settings(pid, "box", net="off")
    with Answer("approve", then=lambda: vm.save_settings(pid, None)):
        over(r5), vm._finished(), vm._end_ready("1")
        ok, t = use(pid, run(pid), "vm_run", command="id")
    check("switched off for the project while the question waits: it isn't used", not ok and "no virtual machine is switched on" in t and not box.on, t)
    vm.save_settings(pid, "box", after="back")
    # somebody turns the machine on while the question waits: that changes what the answer means
    fresh()
    r3 = run(pid)
    with Answer("approve", "approve", then=lambda: box.turn(True)) as user:
        ok, t = use(pid, r3, "vm_run", command="id")
    check("turned on meanwhile: asked again, with the warning", ok and len(user.asked) == 2 and "box is on right now" in user.asked[1]["facts"][0] and "Finish your own work" in user.asked[1]["facts"][0], user.asked)
    check("it was saved while running", box.saved and box.saved[0]["was"] == "on" and "It was on already" in t, (box.saved, t))
    # the lock is free while the question waits, so the buttons on the page work
    fresh()
    r4 = run(pid)
    got = []
    with Answer("approve", then=lambda: got.append(vm.by_hand("other", "start", {})["vms"][1]["state"])):
        ok, t = use(pid, r4, "vm_run", command="id")
    check("other machines can be used while a question waits", ok and got == ["on"], got)


def box_loses_states():
    box.saved.clear()


def box_goes_off():
    box.on, box.net = False, "open"


def test_on_already():
    fresh(on=True)
    pid = project()
    vm.save_settings(pid, "box", ask=False)
    box.path("/home/me").mkdir(parents=True)
    box.path("/home/me/letter.txt").write_text("dear")
    r1 = run(pid)
    with Answer("approve") as user:
        ok, t = use(pid, r1, "vm_run", command="echo x > /home/me/letter.txt; echo done")
    check("on already: asked even though asking is off", ok and len(user.asked) == 1, t)
    check("its network is cut for the run", box.net == "off" and "It was on already" in t, box.net)
    over(r1)
    vm._finished()
    vm.let_go(pid)
    wait(lambda: last_use()["state"] == "done")
    check("put back: still on, its network and files as they were", box.on and box.net == "open" and box.path("/home/me/letter.txt").read_text() == "dear" and box.saved == [], (box.state(), box.log))
    # it was on, and something happened to it meanwhile
    for after, what, meanwhile, want in (("back", "its saved state was deleted: its network comes back all the same", box_loses_states, (True, "open")), ("keep", "it turned itself off: nothing is stuck", box_goes_off, (False, "open"))):
        fresh(on=True)
        vm.save_settings(pid, "box", after=after)
        rid = run(pid)
        with Answer("approve"):
            ok, t = use(pid, rid, "vm_run", command="id")
        cut = box.net
        meanwhile()
        over(rid), vm._finished(), vm._end_ready("1")
        check(what, ok and cut == "off" and (box.on, box.net) == want and last_use()["state"] == "done", (t, box.state(), last_use()))
    vm.save_settings(pid, "box", after="back")
    # on, but nothing can be run in it: found out before anything is saved
    fresh(on=True)
    box.has_agent = False
    vm.save_settings(pid, "box", ask=True)
    r2 = run(pid)
    with Answer("approve"):
        t0 = time.time()
        ok, t = use(pid, r2, "vm_run", command="id")
    check("on without the guest agent: says how to install it, touches nothing", not ok and "apt install -y qemu-guest-agent" in t and box.log == [] and box.on and last_use()["state"] == "done", (t, box.log))
    # "leave it running for me", in a machine that was on already
    fresh(on=True)
    vm.save_settings(pid, "box", after="keep", ask=True)
    r3 = run(pid)
    with Answer("approve"):
        ok, t = use(pid, r3, "vm_run", command="nohup sleep 60 > /dev/null 2>&1 & echo started")
    over(r3), vm._finished()
    db.ex("UPDATE vm_use SET until=? WHERE state='ready'", time.time() - 1)
    vm._waited()
    check("on before and left as it is: what the model left running goes on after the two hours", ok and "started" in t and last_use()["state"] == "done" and box.on and box.net == "open" and "end" not in box.log, (t, box.log, last_use()))


def wait(cond, seconds=8):
    t = time.time()
    while not cond() and time.time() - t < seconds:
        time.sleep(0.05)
    return cond()


def test_keep():
    fresh()
    pid = project()
    vm.save_settings(pid, "box", net="internet", after="keep", ask=False)
    for i in range(5):
        rid = run(pid)
        ok, t = use(pid, rid, "vm_run", command=f"echo {i} >> log.txt")
        check(f"run {i + 1}", ok and "with internet, but cut off from the home network" in t and "comes back" not in t, t) if not i else None
        over(rid)
        vm._finished()
        vm._end_ready("1")
    check("changes stay, the machine is off", box.path("/srv/rebench/log.txt").read_text().split() == list("01234") and not box.on and last_use()["note"] == "what changed is still in it, and it was turned off", last_use())
    check("the newest three states from before are kept, and the very first as long as it isn't decided", [s["name"] for s in box.saved] == [f"rebench-{last_use()['id'] - k}" for k in (4, 2, 1, 0)], box.saved)
    check("... the user is asked about those that can still be undone", [x["id"] for x in vm.left("box")] == [last_use()["id"] - k for k in (0, 1, 2, 4)], vm.left("box"))
    box.saved.insert(0, {"name": "mine", "title": "by hand", "at": 1, "was": "off", "ours": False, "current": False, "disk": box.disk})
    box.saved.insert(0, {"name": "rebench-m123", "title": "Saved by you", "at": 1, "was": "off", "ours": True, "current": False, "disk": box.disk})
    rid = run(pid)
    use(pid, rid, "vm_run", command="true")
    over(rid), vm._finished()
    box.fail["won't stop"] = True
    vm._end_ready("1")
    check("what the user saved is never cleared away", {"mine", "rebench-m123"} <= {s["name"] for s in box.saved} and len(box.saved) == 6, box.saved)
    vm.by_hand("box", "keep", {})
    rid = run(pid)
    use(pid, rid, "vm_run", command="true")
    over(rid), vm._finished(), vm._end_ready("1")
    check("once the user said it may stay, the first one goes the way of the others", len(box.saved) == 5 and len(vm.left("box")) == 1, (box.saved, vm.left("box")))
    check("a machine that doesn't shut down is turned off", not box.on and box.log.count("stop") >= 2, box.log[-6:])
    # the choice can still be changed while it is kept on
    fresh()
    rid = run(pid)
    use(pid, rid, "vm_run", command="echo x > new.txt")
    over(rid), vm._finished()
    vm.save_settings(pid, "box", after="back")
    vm._end_ready("1")
    check("'put it back' chosen afterwards counts", last_use()["note"] == "put back as it was" and not box.path("/srv/rebench/new.txt").exists(), last_use())


def _set_state(st):
    db.ex("UPDATE vm_use SET state=? WHERE id=?", st, last_use()["id"])


def end_of(rid, late=False):
    """The run is over; late: and nobody came for as long as the machine waits."""
    over(rid), vm._finished()
    if late:
        db.ex("UPDATE vm_use SET until=? WHERE state='ready' AND until IS NOT NULL", time.time() - 1)
        vm._waited()


def test_yours():
    """What happens by default: the machine stays as the run left it, the user goes in, looks, and decides."""
    has = lambda *files: [f for f in ("a", "b", "c", "mine") if box.path(f"/srv/rebench/{f}").exists()] == list(files)
    page = lambda pid: {r["id"]: r["vm"] for r in main.get_project(pid)["runs"]}
    import main
    fresh()
    pid = project(after="keep", name="Router")
    r1 = run(pid)
    with Answer("approve") as user:
        ok, t = use(pid, r1, "vm_run", command="echo 1 > a")
    check("the question says that nothing is undone, and that the user can", ok and user.asked[0]["facts"] == ["Its state is saved first. Afterwards nothing is undone: you can go in, look at what it did, and put it back if you want.",
          "It has no network while the run uses it.", "Your OK covers this whole run, and what you ask next while it’s still on."], user.asked)
    check("the model isn't told that it goes back", "Its state was saved.)" in t, t)
    try:
        tools.execute(pid, r1, "vm_reset", {})
        t = "it did"
    except tools.ToolError as e:
        t = str(e)
    check("the model can't put it back", "only the user puts this machine back" in t and has("a"), t)
    for op in ("undo", "keep", "stop", "back"):
        try:
            vm.by_hand("box", op, {"use": last_use()["id"], "name": box.saved[0]["name"]})
            check(f"{op} while the run works in it", False)
        except vm.VmError as e:
            check(f"{op} while the run works in it: not now", "stop the run first" in str(e) and has("a") and box.on, e)
    end_of(r1)
    u = last_use()
    check("the run is done: it stays on for two hours, as it is", u["state"] == "ready" and 7190 < u["until"] - time.time() <= 7200 and box.on and box.net == "off" and has("a"), u)
    v = page(pid)[r1]
    check("the run's page can offer to go in, to put it back or to keep it", v["vm"] == "box" and v["state"] == "ready" and v["saved"] and not v["undone"] and not v["kept"] and v["cockpit"] == "9090", v)
    check("... and the Hardware page too", [(x["project"], x["run_id"]) for x in vm.status()["vms"][0]["left"]] == [("Router", r1)], vm.status()["vms"][0])
    # the next task
    r2 = run(pid)
    vm.run_starts(r2, pid)
    ok, t = use(pid, r2, "vm_run", command="cat a; echo 2 > b")
    check("the next task goes on right there, without a question", ok and "1" in t and not db.q("SELECT id FROM approvals WHERE run_id=?", r2), t)
    check("... and the page shows it under the newest answer", page(pid)[r1] is None and page(pid)[r2]["state"] == "on", page(pid))
    end_of(r2, late=True)
    u = last_use()
    check("two hours later it is turned off, nothing is undone", u["state"] == "done" and not box.on and has("a", "b") and len(box.saved) == 1 and u["undone"] is None and u["note"] == "what changed is still in it, and it was turned off", (u, box.saved))
    check("the model knows that its work is still there", "in earlier runs is still in it" in vm.prompt(pid))
    # the user goes in, much later
    vm.by_hand("box", "look", {})
    u = last_use()
    check("'Go in and look' turns it on, with no more network than the run had", box.on and box.net == "off" and box.log[-1] == "start:off" and u["state"] == "ready" and u["looked"] and u["until"] is None, (u, box.log[-2:]))
    vm._waited()
    check("it isn't turned off while the user is in it", box.on and last_use()["state"] == "ready")
    box.path("/srv/rebench/mine").write_text("by hand")
    r3 = run(pid)
    vm.run_starts(r3, pid)
    ok, t = use(pid, r3, "vm_run", command="cat mine")
    check("a task given meanwhile: goes on in it, no question", ok and "by hand" in t and not db.q("SELECT id FROM approvals WHERE run_id=?", r3), t)
    end_of(r3, late=True)
    check("... and afterwards it still stays on", box.on and last_use()["state"] == "ready" and last_use()["until"] is None, last_use())
    check("a model that needs the memory doesn't take it from the user", vm.give_memory_back() == 0 and box.on and "box is on and holds 1 GB" in vm.memory_held(), vm.memory_held())
    # another project wants it too
    other_ = project(after="keep", name="Installer")
    vm.save_settings(other_, "box", ask=False)
    r4 = run(other_)
    vm.run_starts(r4, other_)
    check("a run of another project doesn't touch it", box.on and last_use()["state"] == "ready")
    with Answer("deny") as user:
        ok, t = use(other_, r4, "vm_run", command="echo 3 > c")
    check("it wants to use it: always asked, and told what is in it", not ok and user.asked[0]["facts"][:2] == ["box is on right now and stays on. Its state is saved first. Afterwards nothing is undone: you can look at what it did, and put it back if you want.",
          "What was done in it for “Router” is still there."], user.asked)
    check("... a no leaves everything as it is", box.on and last_use()["state"] == "ready" and last_use()["run_id"] == r3 and len(box.saved) == 1, last_use())
    over(r4)
    r5 = run(other_)
    with Answer("approve"):
        ok, t = use(other_, r5, "vm_run", command="echo 3 > c")
    first, second = db.q("SELECT * FROM vm_use ORDER BY id")
    check("... a yes: saved as it is, while it is on", ok and box.saved[1]["was"] == "on" and first["state"] == "done" and first["undone"] is None and second["was_on"] and has("a", "b", "c", "mine"), (first, second, box.saved))
    end_of(r5, late=True)
    check("it was on before, so it stays on, with its normal network", box.on and box.net == "open" and last_use()["state"] == "done", (box.state(), last_use()))
    check("both can be undone, the newest first", [x["project"] for x in vm.left("box")] == ["Installer", "Router"])
    # the user decides
    vm.by_hand("box", "undo", {"use": second["id"]})
    check("the second is undone: the first one's work and the user's own are still there", has("a", "b", "mine") and box.on and [x["project"] for x in vm.left("box")] == ["Router"], (box.state(), vm.left("box")))
    check("... the pages say so", page(other_)[r5]["undone"] and not page(pid)[r3]["undone"] and pages.hardware_log()[0]["how"] == "it was put back", (page(other_), pages.hardware_log()[0]))
    check("... and its model is told", "is gone, it was put back since" in vm.prompt(other_) and "is still in it" in vm.prompt(pid))
    vm.by_hand("box", "undo", {"use": first["id"]})
    check("the first is undone: the machine is as it was before RE Bench used it", has() and not box.on and vm.left("box") == [], (box.state(), vm.left("box")))
    vm.by_hand("box", "back", {"name": f"rebench-{second['id']}"})
    check("changed your mind: the states are still there, and what comes back counts again", has("a", "b", "mine") and [x["project"] for x in vm.left("box")] == ["Router"], (box.saved, vm.left("box")))
    vm.by_hand("box", "keep", {})
    check("'Keep it like this': no more question, everything stays, its states too", has("a", "b", "mine") and vm.left("box") == [] and len(box.saved) == 2 and page(pid)[r3]["kept"], (box.state(), box.saved))

    # decided right after the run, while it is still on
    fresh()
    rid = run(pid)
    with Answer("approve"):
        use(pid, rid, "vm_run", command="echo 1 > a")
    end_of(rid)
    vm.by_hand("box", "keep", {})
    check("kept right after the run: turned off, like before it", has("a") and not box.on and last_use()["state"] == "done" and last_use()["kept"] and pages.hardware_log()[0]["how"] == "you kept what it did", (last_use(), pages.hardware_log()[0]))
    rid = run(pid)
    with Answer("approve") as user:
        use(pid, rid, "vm_run", command="echo 2 > b")
    check("the next run asks and saves again, and has nothing to say about kept things", len(user.asked) == 1 and len(box.saved) == 2 and len(user.asked[0]["facts"]) == 3, user.asked)
    end_of(rid)
    vm.by_hand("box", "look", {})
    vm.by_hand("box", "keep", {})
    check("kept while the user is in it: it stays on and gets its network back", box.on and box.net == "open" and last_use()["state"] == "done", (box.state(), last_use()))
    rid = run(pid)
    with Answer("approve"):
        use(pid, rid, "vm_run", command="echo 3 > c")
    end_of(rid)
    vm.by_hand("box", "undo", {"use": last_use()["id"]})
    check("put back right after the run", has("a", "b") and box.on and last_use()["state"] == "done" and last_use()["undone"] and vm.in_use() == [], last_use())

    # kept on for the user to look, and another project asks for it
    fresh()
    rid = run(pid)
    with Answer("approve"):
        use(pid, rid, "vm_run", command="echo 1 > a")
    end_of(rid)
    r4 = run(other_)
    vm.run_starts(r4, other_)
    with Answer("approve") as user:
        ok, t = use(other_, r4, "vm_run", command="cat a")
    check("it waits for the user's look: asked first, then turned off and saved", ok and "1" in t and user.asked[0]["facts"][:3] == ["It is still on from an earlier run, for you to look at. It is turned off first, so programs that are open in it end.",
          "Its state is saved first. Afterwards nothing is undone: you can go in, look at what it did, and put it back if you want.", "What was done in it for “Router” is still there."]
          and [x.split(":")[0] for x in box.log if x[0] != "$" and x != "run"][-3:] == ["stop", "save", "start"], (user.asked, box.log))
    end_of(r4)
    # somebody turns it off, or on, by hand
    box.turn(False)
    vm._waited()
    check("turned off from inside: RE Bench notices", last_use()["state"] == "done" and vm.in_use() == [], last_use())
    vm.by_hand("box", "start", {})
    check("turned on by hand before anything is decided: still without the network", box.on and box.net == "off", box.state())
    vm.by_hand("box", "net", {})
    check("... until the user gives it back", box.net == "open")
    vm.by_hand("box", "stop", {})
    rid = run(pid)
    with Answer("approve"):
        use(pid, rid, "vm_run", command="echo 2 > b")
    end_of(rid)
    vm.by_hand("box", "save", {"title": "After b"})
    mine = box.saved[-1]["name"]
    check("saved by hand right after a run: from there on it is the user's", last_use()["state"] == "done" and box.on and mine.startswith("rebench-m"), last_use())
    vm.by_hand("box", "stop", {})
    check("... turned off by hand too", not box.on and has("a", "b"))
    time.sleep(0.01)
    rid = run(pid)
    with Answer("approve"):
        use(pid, rid, "vm_run", command="echo 3 > c")
    end_of(rid)
    b, c = db.q("SELECT id FROM vm_use ORDER BY id DESC LIMIT 2")[::-1]
    vm.by_hand("box", "back", {"name": mine})
    check("back to a state saved by hand: only what came after it is undone", has("a", "b") and b["id"] in [x["id"] for x in vm.left("box")] and c["id"] not in [x["id"] for x in vm.left("box")], vm.left("box"))
    vm.by_hand("box", "undo", {"use": b["id"]})
    check("... back further", has("a") and b["id"] not in [x["id"] for x in vm.left("box")])
    vm.by_hand("box", "back", {"name": mine})
    check("... and forward again: its work is in the machine, so it counts again", has("a", "b") and b["id"] in [x["id"] for x in vm.left("box")] and c["id"] not in [x["id"] for x in vm.left("box")], vm.left("box"))
    box.saved = [s for s in box.saved if s["name"] != f"rebench-{b['id']}"]
    try:
        vm.by_hand("box", "undo", {"use": b["id"]})
        t = ""
    except vm.VmError as e:
        t = str(e)
    check("its saved state was deleted elsewhere: said once, then no longer offered", "gone" in t and has("a", "b") and b["id"] not in [x["id"] for x in vm.left("box")], (t, vm.left("box")))

    # a project that puts it back by itself, and the user wants to see it first
    fresh()
    back = project()
    vm.save_settings(back, "box", ask=False)
    rid = run(back)
    use(back, rid, "vm_run", command="echo 1 > a")
    end_of(rid)
    check("nothing is asked about what is put back by itself", vm.left("box") == [])
    vm.by_hand("box", "look", {})
    end_of(rid, late=True)
    vm.run_starts(run(pid), pid)
    check("the user went in: it isn't put back under their hands", box.on and has("a") and [x["id"] for x in vm.left("box")] == [last_use()["id"]], last_use())
    vm.by_hand("box", "undo", {"use": last_use()["id"]})
    check("... until they say so", not box.on and has() and last_use()["undone"], last_use())
    # it can't be turned off
    fresh()
    rid = run(pid)
    with Answer("approve"):
        use(pid, rid, "vm_run", command="echo 1 > a")
    box.fail["stop"] = (1, "the server is busy", 409)
    end_of(rid, late=True)
    check("something goes wrong at the end: said, not hidden", last_use()["state"] == "stuck" and last_use()["note"] == "the server is busy" and vm.in_use()[0]["state"] == "stuck", last_use())
    vm.by_hand("box", "release", {})
    check("... the button tries again, and nothing was lost", last_use()["state"] == "done" and not box.on and has("a") and len(vm.left("box")) == 1, last_use())
    # it never came to anything
    fresh()
    box.fail["start"] = (1, "broken", 409)
    with Answer("approve"):
        ok, t = use(pid, run(pid), "vm_run", command="id")
    check("it never started: no question afterwards, no state left behind", not ok and vm.left("box") == [] and box.saved == [] and last_use()["state"] == "done", (t, box.saved, last_use()))

    # a clean-room rebuild
    fresh()
    re_ = project("app", after="keep", rebuild=1, name="New app")
    vm.save_settings(re_, "box", ask=False)
    (db.project_dir(re_) / "old.exe").write_bytes(b"MZ")
    (db.project_dir(re_) / "out").mkdir()
    (db.project_dir(re_) / "out/new.py").write_text("1")
    db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,?,?)", re_, "old.exe", 2, "", time.time())
    r1 = run(re_)
    creator.STAGE[re_] = "spec"
    ok, t = use(re_, r1, "vm_copy", to_vm=["old.exe"])
    check("clean room, first step: used without a question", ok and box.path("/srv/rebench/old.exe").exists(), t)
    end_of(r1)
    r2 = run(re_)
    vm.run_starts(r2, re_)
    creator.STAGE[re_] = "build"
    check("... the machine still waits for the user to look", box.on and last_use()["state"] == "ready" and last_use()["run_id"] == r1)
    with Answer("deny") as user:
        ok, t = use(re_, r2, "vm_copy", to_vm=["new.py"])
    check("second step: it has to be put back, so it asks", not ok and user.asked[0]["facts"][0] == "box is put back first to how it was before the first step, so nothing of the original is left in it. What was done in it since then is lost."
          and "still there" not in " ".join(user.asked[0]["facts"]) and box.path("/srv/rebench/old.exe").exists(), (user.asked, t))
    over(r2)
    r3 = run(re_)
    with Answer("approve"):
        ok, t = use(re_, r3, "vm_copy", to_vm=["new.py"])
    check("... with a yes the original is gone and the new app is in it", ok and not box.path("/srv/rebench/old.exe").exists() and box.path("/srv/rebench/new.py").exists() and last_use()["run_id"] == r3, t)
    end_of(r3)
    vm.by_hand("box", "keep", {})
    box.saved.clear()
    with Answer("approve", "approve") as user:
        ok, t = use(re_, run(re_), "vm_run", command="id")
        ok2, t2 = use(re_, db.one("SELECT max(id) AS id FROM runs")["id"], "vm_run", command="id")
    check("what can't be undone any more keeps the next step out", not ok and not ok2 and "clean room" in t2, (t, t2))


def test_trouble():
    pid = project()
    vm.save_settings(pid, "box", ask=False)
    fresh()
    box.fail["save"] = (1, "internal snapshot for disk vda unsupported for storage type raw", 409)
    rid = run(pid)
    ok, t = use(pid, rid, "vm_run", command="id")
    check("its state can't be saved: it isn't used", not ok and "unsupported" in t and not box.on and last_use()["state"] == "done" and "start:off" not in box.log, (t, box.log, last_use()))
    fresh()
    box.fail["start"] = (1, "'internet only' needs a machine on a private (NAT) network, and this one is on another kind", 409)
    ok, t = use(pid, run(pid), "vm_run", command="id")
    check("it can't be started: put back", not ok and "NAT" in t and last_use()["state"] == "done" and box.saved == [], (t, last_use()))
    fresh()
    box.has_agent = False
    ok, t = use(pid, run(pid), "vm_run", command="id")
    check("it starts, but the guest agent never answers: says what to do, off again", not ok and "sudo apt install -y qemu-guest-agent" in t and not box.on and last_use()["state"] == "done", (t, box.state()))
    fresh()
    box.boot = 60
    rid = run(pid)
    threading.Timer(1, agent.CANCEL.add, [rid]).start()
    t0 = time.time()
    ok, t = use(pid, rid, "vm_run", command="id")
    agent.CANCEL.discard(rid)
    check("stopped while it starts: off again at once", not ok and "stopped" in t and time.time() - t0 < 3.5 and not box.on and last_use()["state"] == "done", (t, time.time() - t0))
    fresh()
    rid = run(pid)
    ok, t = use(pid, rid, "vm_run", command="echo a > a.txt")
    threading.Timer(1, agent.CANCEL.add, [rid]).start()
    t0 = time.time()
    ok, t = use(pid, rid, "vm_run", command="sleep 30; echo late")
    agent.CANCEL.discard(rid)
    check("stopped during a command: the command is ended", not ok and "stopped" in t and time.time() - t0 < 4 and "end" in box.log, (t, time.time() - t0))
    box.fail["back"] = (1, "the disk is full", 409)
    over(rid, "cancelled"), vm._finished(), vm._end_ready("1")
    u = last_use()
    check("it can't be put back: that is said, not hidden", u["state"] == "stuck" and u["note"] == "the disk is full" and vm.in_use()[0]["state"] == "stuck", u)
    box.fail["back"] = (1, "the disk is full", 409)
    ok, t = use(pid, run(pid), "vm_run", command="id")
    check("... and no run uses it in that state", not ok and "something went wrong after its last use (the disk is full)" in t, t)
    out = vm.by_hand("box", "release", {})
    check("the button tries again", out["vms"][0]["use"] is None and last_use()["state"] == "done" and not box.on and not box.path("/srv/rebench/a.txt").exists(), out)
    fresh()
    rid = run(pid)
    use(pid, rid, "vm_run", command="echo a > a.txt")
    box.fail["back"] = (9, "the disk is full", 409)
    over(rid), vm._finished(), vm._end_ready("1")
    vm.by_hand("box", "release", {"leave": True})
    check("or it is left as it is", last_use()["state"] == "done" and last_use()["note"] == "left as it was" and box.on, last_use())
    fresh()
    rid = run(pid)
    use(pid, rid, "vm_run", command="echo a > a.txt")
    box.saved.clear()
    over(rid), vm._finished(), vm._end_ready("1")
    check("someone deleted the saved state: turned off, and said", last_use()["state"] == "done" and "is gone" in last_use()["note"] and not box.on, last_use())
    fresh()
    rid = run(pid)
    use(pid, rid, "vm_run", command="true")
    gone = BOXES.pop("box")
    over(rid), vm._finished(), vm._end_ready("1")
    check("the machine itself is gone: stuck, not 'done'", last_use()["state"] == "stuck", last_use())
    BOXES.update({"box": gone}), BOXES.update({"other": BOXES.pop("other")})
    # RE Bench is restarted in the middle
    async def restarted(until):
        t = asyncio.create_task(vm.watch())
        for _ in range(60):
            await asyncio.sleep(0.1)
            if last_use()["state"] == until:
                break
        t.cancel()
    for st in ("getting", "ending", "stuck", "on", "ready"):
        fresh()
        rid = run(pid)
        use(pid, rid, "vm_run", command="echo a > a.txt")
        over(rid, "failed")
        db.ex("UPDATE vm_use SET state=?, until=?", st, time.time() + 500 if st == "ready" else None)
        asyncio.run(restarted("ready" if st in ("on", "ready") else "done"))
        u = last_use()
        if st in ("on", "ready"):
            check(f"restarted while '{st}': waits its time, as after any run", u["state"] == "ready" and box.on and u["until"] - time.time() > 400, (u, box.state()))
        else:
            check(f"restarted while '{st}': put back", u["state"] == "done" and not box.on and box.saved == [], (u, box.state()))
    fresh()
    rid = run(pid)
    use(pid, rid, "vm_run", command="true")
    helper(False)
    over(rid)
    _set_state("ending")

    async def no_helper():
        t = asyncio.create_task(vm.watch())
        await asyncio.sleep(0.5)
        a = last_use()["state"]
        helper()
        await asyncio.sleep(4)
        t.cancel()
        return a, last_use()["state"]
    r = asyncio.run(no_helper())
    check("the helper starts later than RE Bench: waits for it", r == ("ready", "done"), r)
    # memory
    fresh()
    agent.meminfo = lambda: {"MemAvailable": 2_000_000_000}
    ok, t = use(pid, run(pid), "vm_run", command="id")
    check("not enough free memory: it isn't turned on", not ok and "not enough free memory" in t and "1 GB, and 2 GB is free" in t and box.log == [], t)
    agent.meminfo = REAL_MEMORY
    rid = run(pid)
    use(pid, rid, "vm_run", command="true")
    check("a model that needs the memory gets it", vm.give_memory_back() == 1 and not box.on and last_use()["state"] == "done" and vm.give_memory_back() == 0, last_use())


def test_limits():
    """How long a command may take, and what it is told when its time was up."""
    fresh()
    pid = project()
    vm.save_settings(pid, "box", ask=False)
    rid = run(pid)
    ok, t = use(pid, rid, "vm_run", command="echo OK; timeout 1 sleep 5; echo EXIT=$?")
    check("its own timeout was up: said in words, 124 alone was read as a success once", ok and re.search(r"(?m)^exit code: 0 \(.* s\)\. The 124 comes from timeout: it stopped a program that was still running after 1 s\.$", t), t)
    ok, t = use(pid, rid, "vm_run", command="timeout 1 sleep 5")
    check("... also when that is all there was", ok and t.startswith("exit code: 124 (") and "still running after 1 s" in t, t)
    ok, t = use(pid, rid, "vm_run", command="timeout 1 sleep 5; echo $?")
    check("... and when only the number is printed", ok and "it stopped a program that was still running after 1 s" in t, t)
    ok, t = use(pid, rid, "vm_run", command="timeout 9 echo status 124")
    check("... not when it was done in time", ok and "timeout" not in t, t)
    for command, want in [
        ("cd /srv/rebench && timeout 280 python3 -u test_logic.py; echo \"EXIT=$?\"", (["test_logic.py"], False, 280)),
        ("cat > test_a.py <<'EOF'\nimport os\nos.system('pip install x; sleep 5')\nEOF\npython3 -m py_compile test_a.py && python3 test_a.py 2>&1 | tail -5", (["test_a.py"], False, 0)),
        ("timeout 90 python3 -u - <<'EOF'\nprint('timeout 300 ./test')\nEOF\necho EXIT=$?", ([""], False, 90)),
        ("python3 -m pytest -q", (["pytest"], False, 0)), ("bash -c 'python3 test_a.py'", ([""], False, 0)), ("python3 -m http.server", ([], False, 0)),
        ("for i in 1 2; do LANG=C timeout -k 5 2m ./check.sh; done", (["check.sh"], False, 120)),
        ("pip install x && python3 test_a.py", (["test_a.py"], True, 0)), ("python3 -m pip install x", ([], True, 0)), ("sudo -n apt-get install -y gcc", ([], True, 0)),
        ("nohup python3 test_a.py >log 2>&1 & sleep 90; tail log", (["test_a.py"], True, 0)), ("./install.sh", (["install.sh"], True, 0)),
        ("ls -la; cat /etc/os-release | head -3; /usr/bin/fc-list", ([], False, 0)), ("", ([], False, 0)), ("python3 'my test.py", ([""], False, 0)),
    ]:
        check(f"what it runs: {command[:50]!r}", vm._scripts(command) == want, vm._scripts(command))
    tool = lambda r: {s["function"]["name"]: s["function"]["description"] for s in tools.schemas(r)}
    other = tool(run(project(vm_name=None)))
    check("the tools that could be either say where they work, only next to a machine", all(tool(rid)[n].startswith("Works in the sandbox, not in the virtual machine") for n in ("python", "run", "app_test"))
          and not any("virtual machine" in d for d in other.values()) and "vm_run" not in other, other["python"][:200])
    was, vm.PATIENCE = vm.PATIENCE, 1
    vm.HUNG.clear()
    test = "cat > test_x.sh <<'E'\necho begun; sleep 30\nE\nbash test_x.sh"
    t0, (ok, t) = time.time(), use(pid, rid, "vm_run", command=test, timeout=20)
    check("a test that hangs is stopped much sooner, and why", ok and "stopped after 1 s" in t and "It got 1 s instead of 20" in t and "nohup" in t and "begun" in t and time.time() - t0 < 8, t)
    ok, t = use(pid, rid, "vm_run", command="sleep 2; " + test.replace("sleep 30", "true"), timeout=20)
    check("... not when something in it takes its time", ok and "exit code: 0" in t, t)
    slow = "bash - <<'E'\nsleep 2; echo came through\nE"
    ok, t = use(pid, rid, "vm_run", command=slow, timeout=20)
    check("another script gets the time it asks for", ok and "came through" in t, t)
    use(pid, rid, "vm_run", command=slow, timeout=1)
    ok, t = use(pid, rid, "vm_run", command=slow, timeout=20)
    check("... until two have hung", ok and "It got 1 s instead of 20" in t, t)
    vm.run_starts(rid, pid)
    ok, t = use(pid, rid, "vm_run", command=slow, timeout=20)
    check("... and in the next run again", ok and "came through" in t, t)
    vm.PATIENCE = was


def test_commands():
    fresh()
    pid = project()
    vm.save_settings(pid, "box", ask=False)
    rid = run(pid)
    ok, t = use(pid, rid, "vm_run", command="true")
    check("no output is said", ok and t.endswith("(no output)") and "exit code: 0" in t, t)
    ok, t = use(pid, rid, "vm_run", command="echo begun; sleep 9", timeout=1)
    check("too long: says how to go on", ok and "stopped after 1 s" in t and "Give a longer timeout" in t and "nohup" in t and "begun" in t, t)
    ok, t = use(pid, rid, "vm_run", command="for i in $(seq 4000); do echo line $i; done")
    check("a long output: beginning and end are shown", "line 4000" in tools.shown("vm_run", t, 7) and "line 1\n" in tools.shown("vm_run", t, 7) and len(tools.shown("vm_run", t, 7)) < 9300, len(t))
    threading.Timer(0.7, box.turn, [False]).start()
    ok, t = use(pid, rid, "vm_run", command="sleep 3")
    check("it turned itself off meanwhile: said", ok and "turned itself off" in t, t)
    ok, t = use(pid, rid, "vm_run", command="true")
    threading.Timer(0.5, box.jobs.clear).start(), threading.Timer(0.5, setattr, [box, "has_agent", False]).start(), threading.Timer(2, box.turn, [False]).start()
    ok, t = use(pid, rid, "vm_run", command="sleep 3")
    check("... also when that takes a while", ok and "turned itself off" in t, t)
    box.has_agent = True
    ok, t = use(pid, rid, "vm_run", command="echo back")
    check("... and the next command turns it on again", ok and "(box had been turned off; it is on again" in t and "back" in t and box.net == "off", t)

    def restart():
        box.turn(False), box.turn(True)
        box.jobs.clear()
        box.since, box.boot = time.time(), 1.5
    threading.Timer(0.7, restart).start()
    ok, t = use(pid, rid, "vm_run", command="sleep 3")
    check("it restarted meanwhile: waits until it is up, and says so", ok and "restarted" in t, t)
    box.boot = 0.3
    # a restart or poweroff answers at once and happens a moment later: the call lasts until it has
    use(pid, rid, "vm_run", command="echo 7 > kept; sleep 60 & echo $! > pid")
    ok, t = use(pid, rid, "vm_run", command="echo done with it; systemctl reboot")
    check("it restarts the machine: what it printed, and that it is up again", ok and "exit code: 0" in t and "done with it" in t and t.endswith("It is up again; programs started before are gone.") and box.on and not box.ending, t)
    t0, (ok, t) = time.time(), use(pid, rid, "vm_run", command="cat kept")
    check("... and the next command goes on, on the same disk", ok and t.endswith("--- stdout ---\n7") and "turned off" not in t and time.time() - t0 < 2, t)
    ok, t = use(pid, rid, "vm_run", command="poweroff")
    check("it turns the machine off: said, without 'no output'", ok and "turned itself off" in t and "The next command turns it on again" in t and "(no output)" not in t and not box.on, t)
    check("... in the story too", story.line("vm_run", t, True).startswith("The machine turned itself off"), story.line("vm_run", t, True))
    ok, t = use(pid, rid, "vm_run", command="cat kept")
    check("... which it does", ok and "(box had been turned off; it is on again" in t and t.endswith("7") and box.on, t)
    t0, (ok, t) = time.time(), use(pid, rid, "vm_run", command="echo shutdown -r +60; exit 3")
    check("nothing is waited for when it isn't going down", ok and "exit code: 3" in t and "restarted" not in t and time.time() - t0 < 2, t)
    # a program restarts it on its own, and the next command comes in that moment
    box.goes_down(True, 0.4)
    box.fail["run"] = (1, "the guest agent in the machine does not answer", 424)
    n = len([x for x in box.log if x == "$ cat kept"])
    ok, t = use(pid, rid, "vm_run", command="cat kept")
    check("a command that came while it was going down runs once it is up again, once", ok and t.startswith("(box had just restarted. Programs that ran in it are gone.)\n") and t.endswith("7") and len([x for x in box.log if x == "$ cat kept"]) == n + 1, (t, box.log[-6:]))
    box.goes_down(False, 0.4)
    box.fail["run"] = (1, "the guest agent in the machine does not answer", 424)
    ok, t = use(pid, rid, "vm_run", command="cat kept")
    check("... the same when it was turning itself off", ok and "(box had been turned off; it is on again" in t and t.endswith("7") and box.on, t)
    box.has_agent = False                   # no agent any more, still on
    box.goes_down(False, 0.6)
    threading.Timer(0.9, setattr, [box, "has_agent", True]).start()
    ok, t = use(pid, rid, "vm_run", command="cat kept")
    check("... and when its agent had gone first", ok and "(box had been turned off; it is on again" in t and t.endswith("7") and box.on, t)
    box.goes_down(False, 0.5)
    box.has_agent = False
    threading.Timer(0.8, setattr, [box, "has_agent", True]).start()
    ok, t = use(pid, rid, "vm_copy", from_vm=["/srv/rebench/kept"])
    check("... copying waits too", ok and "copied /srv/rebench/kept" in t, t)
    box.fail["run"] = (1, "the guest agent in the machine is set up to refuse guest-exec", 403)
    t0, (ok, t) = time.time(), use(pid, rid, "vm_run", command="cat kept")
    check("a refusal is told as it is", not ok and "set up to refuse guest-exec" in t and time.time() - t0 < 2, t)
    box.fail.clear()
    box.desktop = False
    t0, (ok, t) = time.time(), use(pid, rid, "vm_run", command="gedit &", desktop=True)
    check("nobody logged in to the desktop: says at once what to do about it", not ok and "automatic login" in t and "AutomaticLogin=<user>" in t and time.time() - t0 < 2, t)
    box.starting = True
    threading.Timer(2.5, setattr, [box, "desktop", True]).start()
    ok, t = use(pid, rid, "vm_run", command="echo window", desktop=True)
    check("the desktop is still starting: waits for it", ok and "window" in t, t)
    ok, t = use(pid, rid, "vm_run", command="echo mine >&2; exit 98", desktop=True)
    check("... a program that ends with the same code is no such thing", ok and "exit code: 98" in t and "mine" in t, t)
    threading.Timer(1.2, setattr, [box, "desktop", False]).start(), threading.Timer(3.2, setattr, [box, "starting", False]).start()
    time.sleep(1.4)
    t0, (ok, t) = time.time(), use(pid, rid, "vm_run", command="gedit &", desktop=True)
    check("... and nobody came after all", not ok and "automatic login" in t and 1 < time.time() - t0 < 8, t)
    box.desktop = True
    ok, t = use(pid, rid, "vm_reset")
    check("reset: a clean machine again, on", ok and "back to how it was" in t and box.on and not box.path("/srv/rebench/x").exists() and box.net == "off" and len(box.saved) == 1, (t, box.state()))
    use(pid, rid, "vm_run", command="echo 1 > x")
    use(pid, rid, "vm_reset")
    check("... as often as it likes", not box.path("/srv/rebench/x").exists() and len(box.saved) == 1)
    say = lambda tool, **a: (story.say(tool, a, True), story.now("running tool", {"tool": tool, "args": a}, True))
    check("the story in plain words", say("vm_run", command="apt install nano") == ("Ran apt install nano in the virtual machine", "Running apt install nano in the virtual machine")
          and say("vm_copy", to_vm=["out/dist/a.deb"])[0] == "Copied a.deb into the virtual machine" and say("vm_copy", from_vm=["/a/b", "c"])[0] == "Copied 2 files out of the virtual machine"
          and say("vm_screen")[0] == "Looked at the virtual machine’s screen"
          and say("vm_reset") == ("Put the virtual machine back to its start", "Putting the virtual machine back to its start"), [say("vm_run", command="apt install nano"), say("vm_copy", to_vm=["out/dist/a.deb"]), say("vm_screen"), say("vm_reset")])
    for actions, want in (([{"click": [1, 2]}, {"wait": 1}], "Clicked in the virtual machine"), ([{"click": [1, 2]}, {"double_click": [3, 4]}, {"key": "Return"}], "Clicked 2 times in the virtual machine"),
                          ([{"click": [1, 2]}, {"type": "North 3"}, {"key": "Return"}], "Typed “North 3” in the virtual machine"), ([{"key": "ctrl+s"}, {"key": "Return"}], "Pressed ctrl+s, Enter in the virtual machine"),
                          ([{"hotkey": ["ctrl", "s"]}], "Pressed ctrl+s in the virtual machine"), ([{"click": [1, 2], "hold": "ctrl"}, {"triple_click": [1, 2]}], "Clicked 2 times in the virtual machine"),
                          ([{"scroll": [1, 2, 5]}], "Scrolled in the virtual machine"), ([{"drag": [1, 2, 3, 4]}, {"wait": 1}], "Dragged something in the virtual machine"), ([{"hover": [1, 2]}], "Moved the mouse in the virtual machine"),
                          ([{"action": "left_click_drag", "start_coordinate": [1, 2], "coordinate": [3, 4]}, {"scroll": [1, 2, 3]}], "Dragged something in the virtual machine"), ([{"middle_click": [1, 2]}], "Clicked in the virtual machine"), ([{"wait": 5}], "Looked at the virtual machine’s screen"), ([1, None, "x", {}], "Looked at the virtual machine’s screen"),
                          ([{"action": "type", "text": "ls"}], "Typed “ls” in the virtual machine"), ([{"click": [1, 2], "wait": 1}], "Clicked in the virtual machine"), ('{"key": "ctrl+s"}', "Pressed ctrl+s in the virtual machine"),
                          ([{"click": [1, 2], "type": "North 3", "key": "Return"}], "Typed “North 3” in the virtual machine"), ([{"action": "left_click", "coordinate": [1, 2]}], "Clicked in the virtual machine"),
                          ([{"type": "click", "x": 1, "y": 2}], "Clicked in the virtual machine"), ([{"type": "ctrl+a"}, {"type": "Return"}], "Pressed ctrl+a, Enter in the virtual machine"), ([{"x": 1, "y": 2}], "Clicked in the virtual machine"), ({"type": " "}, "Looked at the virtual machine’s screen")):
        check(f"in words: {actions}", say("vm_screen", actions=actions)[0] == want, say("vm_screen", actions=actions))
    note = "(box is ready: 2 CPUs, 1 GB of memory, without a network. Its state was saved and comes back after this run.)\n"
    lines = [story.line("vm_run", note + "exit code: 0 (0.2 s)\n--- stdout ---\nLinux box 7.0", True), story.line("vm_run", "exit code: 2 (0.1 s)\n--- stderr ---\nls: cannot access 'x'", True),
             story.line("vm_run", "exit code: 1 (0.1 s)\n(no output)", True), story.line("vm_run", "exit code: 0 (0.1 s)\n(no output)", True),
             story.line("vm_copy", note + "copied out/a.deb to /srv/rebench/a.deb (12 bytes)", True), story.line("vm_screen", "did 2 actions\nthe screen of box, 1280 x 800 pixels\n[image: screens/a.png]", True),
             story.line("vm_screen", "did 1 action\nNOT typed, a US keyboard doesn't have these: é\nthe screen of box, 1280 x 800 pixels\n[image: screens/a.png]", True)]
    check("... and its results in one line", lines == ["Linux box 7.0", "ls: cannot access 'x'", "exit code: 1 (0.1 s)", "No output", "Copied out/a.deb to /srv/rebench/a.deb (12 bytes)", "Picture of its screen", "Couldn’t type é"], lines)


def test_copy():
    fresh()
    pid = project()
    vm.save_settings(pid, "box", ask=False)
    d = db.project_dir(pid)
    (d / "prog").write_bytes(b"\x7fELF" + os.urandom(300_000))
    (d / "notes.txt").write_text("hi")
    (d / "src/deep").mkdir(parents=True)
    (d / "src/go.sh").write_text("#!/bin/sh\necho went\n")
    (d / "src/deep/a b.txt").write_text("spaces")
    (d / "src/out").symlink_to("/etc/passwd")
    rid = run(pid)
    ok, t = use(pid, rid, "vm_copy", to_vm=["prog", "/notes.txt", "src/"])
    check("files and a folder go in", ok and "copied prog to /srv/rebench/prog (300004 bytes)" in t and "copied src to /srv/rebench/src/ (2 files)" in t, t)
    ok, t = use(pid, rid, "vm_run", command="ls -l prog notes.txt; ./src/go.sh; cat 'src/deep/a b.txt'; ls src; ls -A")
    check("programs may run, links are left out, nothing else is left behind", "-rwxr-xr-x" in t.splitlines()[-9:][0] + t and "went" in t and "spaces" in t and "out" not in t.split("spaces")[1] and ".rebench" not in t, t)
    check("... in the project neither", not list(d.glob(".vm-*")) and not (d / "vm").exists(), list(d.iterdir()))
    use(pid, rid, "vm_run", command="mkdir -p '/home/me/my results/sub' empty; head -c 250000 /dev/urandom > '/home/me/my results/big.bin'; echo 5 > '/home/me/my results/sub/n'; ln -s /etc '/home/me/my results/etc'; echo {} > .conf")
    ok, t = use(pid, rid, "vm_copy", from_vm=["/home/me/my results/", "/home/me/my results/big.bin", "empty", ".conf"])
    big = box.path("/home/me/my results/big.bin").read_bytes()
    check("a folder and files come out", ok and (d / "vm/my_results/big.bin").read_bytes() == big and (d / "vm/my_results/sub/n").read_text() == "5\n" and (d / "vm/big.bin").read_bytes() == big and (d / "vm/empty").is_dir()
          and (d / "vm/conf").read_text() == "{}\n" and not (d / "vm/my_results/etc").exists() and "(2 files)" in t, t)
    ok, t = use(pid, rid, "vm_copy", from_vm="/home/me/my results/big.bin")
    check("one path instead of a list, twice the same: replaced", ok and (d / "vm/big.bin").read_bytes() == big, t)
    ok, t = use(pid, rid, "vm_copy", to_vm=["notes.txt"], from_vm=["/none"])
    check("what isn't there: said, with what did work", not ok and "copied notes.txt" in t and "/none: no such file or folder" in t, t)
    n = len(box.log)
    for bad in ("../x", "/etc/passwd", "nope", "src/out", ""):
        ok, t = use(pid, rid, "vm_copy", to_vm=[bad])
        check(f"nothing from outside the project: {bad!r}", not ok and len(box.log) == n, t)
    ok, t = use(pid, rid, "vm_copy")
    check("nothing to copy: said", not ok and "say what to copy" in t, t)
    box.fail["broken"] = True
    ok, t = use(pid, rid, "vm_copy", from_vm=["/home/me/my results/big.bin"])
    check("a copy that breaks off is noticed, the earlier one stays", not ok and "broke off" in t and (d / "vm/big.bin").read_bytes() == big, t)
    del box.fail["broken"]
    # an archive made to escape
    evil = Path("/tmp/evil.tar")
    with tarfile.open(evil, "w") as t:
        for name in ("../../up.txt", "/abs.txt", "x/ok.txt"):
            m = tarfile.TarInfo(name)
            m.size = 1
            t.addfile(m, io.BytesIO(b"!"))
        for name, kind in (("x/link", tarfile.SYMTYPE), ("x/hard", tarfile.LNKTYPE), ("x/dev", tarfile.CHRTYPE)):
            m = tarfile.TarInfo(name)
            m.type, m.linkname = kind, "/etc/passwd"
            t.addfile(m)
    to = Path("/tmp/evil/deep/er")
    to.mkdir(parents=True)
    check("nothing gets out of the folder it is unpacked in", vm._unpack(evil, to) == 1 and [p.name for p in Path("/tmp/evil").rglob("*") if p.is_file()] == ["ok.txt"], list(Path("/tmp/evil").rglob("*")))
    # an app project: paths are those of the app
    app = project("app")
    vm.save_settings(app, "box", ask=False)
    (db.project_dir(app) / "out/dist").mkdir(parents=True)
    (db.project_dir(app) / "out/dist/tool.deb").write_bytes(b"deb")
    (db.project_dir(app) / "out/main.py").write_text("print(1)")
    over(rid)
    r2 = run(app)
    vm.run_starts(r2, app)
    ok, t = use(app, r2, "vm_copy", to_vm=["dist/tool.deb", "."])
    check("an app: its package by its own path, or the whole app", ok and "copied out/dist/tool.deb to /srv/rebench/tool.deb" in t and "copied out to /srv/rebench/out/ (2 files)" in t, t)
    # clean room
    re_ = project("app", rebuild=1)
    vm.save_settings(re_, "box", ask=False)
    (db.project_dir(re_) / "old.exe").write_bytes(b"MZ")
    (db.project_dir(re_) / "out").mkdir()
    (db.project_dir(re_) / "out/new.py").write_text("1")
    db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,?,?)", re_, "old.exe", 2, "", time.time())
    over(r2)
    r3 = run(re_)
    vm.run_starts(r3, re_)
    creator.STAGE[re_] = "spec"
    ok, t = use(re_, r3, "vm_copy", to_vm=["old.exe"])
    check("clean room, first step: the original may be tried in it", ok, t)
    over(r3)
    r4 = run(re_)
    vm.run_starts(r4, re_)
    check("second step: the machine was put back first, without the original", last_use()["state"] == "done" and not box.path("/srv/rebench/old.exe").exists(), last_use())
    creator.STAGE[re_] = "build"
    ok, t = use(re_, r4, "vm_copy", to_vm=["old.exe"])
    ok2, t2 = use(re_, r4, "vm_copy", to_vm=["new.py"])
    check("... and the original stays out now, the new app may go in", not ok and "clean room" in t and ok2, (t, t2))


def test_screen():
    fresh()
    pid = project()
    vm.save_settings(pid, "box", ask=False)
    rid = run(pid)
    ok, t = use(pid, rid, "vm_screen")
    pics = agent.images_in(pid, t)
    check("the screen as a picture the model sees", ok and "the screen of box, 1280 x 800 pixels\n[image: screens/vm-" in t and len(pics) == 1, t)
    ok, t = use(pid, rid, "vm_screen", actions=[{"click": [640, 400]}, {"type": "héllo"}, {"key": "Return"}], wait=0)
    did = sent()
    check("clicks and keys, and where it clicked is marked", ok and "did 3 actions" in t and "red ring" in t and did == [{"click": [640, 400]}, {"type": "héllo"}, {"key": "Return"}], (t, did))
    img = Image.open(next(iter(sorted((db.project_dir(pid) / "screens").glob("*"), key=lambda p: -p.stat().st_mtime_ns))))
    check("... in the picture", img.getpixel((640 + 12, 400)) == (255, 0, 0) and img.getpixel((640, 400)) == (30, 60, 90), img.getpixel((652, 400)))
    box.skipped = "é"
    ok, t = use(pid, rid, "vm_screen", actions=[{"type": "é"}], wait=0)
    check("what couldn't be typed is said", "NOT typed" in t and "é" in t and "red ring" not in t, t)
    box.size, box.skipped = (2560, 1440), ""
    use(pid, rid, "vm_screen")
    sent()
    ok, t = use(pid, rid, "vm_screen", actions=[{"action": "click", "x": 100, "y": 50}, {"action": "left_click", "coordinate": [10, 20]}, {"scroll": [800, 450, 3]}, {"scroll": [1, 1]}, {"action": "type", "text": "a"},
                                                 {"type": "click", "x": 5, "y": 5}, {"action": "wait"}, {"double_click": {"x": 1, "y": 2}}], wait=0)
    did = sent()
    check("the helper is told how large the screen is, so it needs no picture of its own to find out", box.told == [2560, 1440], box.told)
    check("a large screen is shown smaller, and clicks still land", "1600 x 900" in t and did == [{"click": [160, 80]}, {"click": [16, 32]}, {"scroll": [1280, 720, 3]}, {"scroll": [2, 2, 5]}, {"type": "a"}, {"click": [8, 8]}, {"wait": 1.0}, {"double": [2, 3]}], (t, did))
    ok, t = use(pid, rid, "vm_screen", actions=[{"drag": [100, 100, 200, 300]}, {"drag": [[1, 2], [3, 4]]}, {"drag": {"to": [30, 40], "from": [10, 20]}}, {"action": "left_click_drag", "coordinate": [30, 40], "start_coordinate": [10, 20]},
                                                 {"action": "drag", "x1": 10, "y1": 20, "x2": 30, "y2": 40}, {"middle_click": [5, 5]}, {"hover": [10, 10]}, {"action": "mouse_move", "coordinate": [100, 50]}, {"drag": [100, 100, 800, 450]}], wait=0)
    did = sent()
    check("dragging in every way a model may write it, hovering, the middle button", ok and did == [{"drag": [160, 160, 320, 480]}, {"drag": [2, 3, 5, 6]}, *[{"drag": [16, 32, 48, 64]}] * 3, {"middle": [8, 8]}, {"move": [16, 16]}, {"move": [160, 80]}, {"drag": [160, 160, 1280, 720]}], (t, did))
    img = Image.open(next(iter(sorted((db.project_dir(pid) / "screens").glob("*"), key=lambda p: -p.stat().st_mtime_ns))))
    check("... the ring is where the drag ended", any(img.getpixel((800 + d, 450))[0] > 150 for d in range(5, 12)), (img.size, [img.getpixel((800 + d, 450)) for d in range(5, 12)]))
    ok, t = use(pid, rid, "vm_screen", actions=[{"triple_click": [5, 5]}, {"click": [5, 5], "hold": "ctrl"}, {"drag": [5, 5, 10, 10], "hold": ["Shift", "alt"]}, {"action": "click", "x": 5, "y": 5, "modifiers": "ctrl+shift"},
                                                 {"scroll": [5, 5, -3], "hold": "ctrl"}, {"hotkey": ["ctrl", "s"]}, {"action": "press_key", "key": "F5"}, {"click": [5, 5], "hold": None}, {"key": "ctrl+a"}], wait=0)
    did = sent()
    check("three clicks, and a key held meanwhile", ok and did == [{"triple": [8, 8]}, {"click": [8, 8], "hold": "ctrl"}, {"drag": [8, 8, 16, 16], "hold": "shift+alt"}, {"click": [8, 8], "hold": "ctrl+shift"},
                                                                    {"scroll": [8, 8, -3], "hold": "ctrl"}, {"key": "ctrl+s"}, {"key": "F5"}, {"click": [8, 8]}, {"key": "ctrl+a"}], (t, did))
    ok, t = use(pid, rid, "vm_screen", actions=[{"click": [5, 5], "wait": 0.1}, {"wait": 0.1, "double_click": [5, 5]}, {"click": [5, 5], "type": "north", "key": "Return", "hold": "shift"}, {"type": "key", "key": "Tab"},
                                                 {"type": "move", "wait": 0}, {"action": "click", "x": 5, "y": 5, "wait": 0.1}, {"type": "text", "text": "wait"}, '{"key": "ctrl+s", "wait": 0.1}'], wait=0)
    did = sent()
    check("several things in one action are done one after the other", ok and did == [{"click": [8, 8]}, {"wait": 0.1}, {"wait": 0.1}, {"double": [8, 8]}, {"click": [8, 8], "hold": "shift"}, {"type": "north"}, {"key": "Return"},
          {"key": "Tab"}, {"type": "move"}, {"wait": 1.0}, {"click": [8, 8]}, {"wait": 0.1}, {"type": "wait"}, {"key": "ctrl+s"}, {"wait": 0.1}], (t, did))
    for text in ('{"key": "ctrl+s"}', '[{"key": "ctrl+s"}]', '[{"key": "ctrl+s"}', '[{"key": "ctrl+s"', '{"key": "ctrl+s"'):       # the last three as the model wrote them: not closed
        ok, t = use(pid, rid, "vm_screen", actions=text, wait=0)
        did = sent()
        check("actions given as text are understood", ok and did == [{"key": "ctrl+s"}], (t, did))
    ok, t = use(pid, rid, "vm_screen", actions=[{"coordinates": [650, 163], "type": "triple_click"}, {"type": "ctrl+a"}, {"type": "delete"}, {"type": "test.txt"}, {"type": "Return"}], wait=0)
    did = sent()
    check("a model that names the action in \"type\" means the keys: they are pressed, and it is told", ok and did == [{"triple": [1040, 261]}, {"key": "ctrl+a"}, {"key": "delete"}, {"type": "test.txt"}, {"key": "Return"}]
          and '(pressed as keys: ctrl+a, delete, Return. To type that as text: {"action": "type", "text": "ctrl+a"})' in t, (t, did))
    ok, t = use(pid, rid, "vm_screen", actions=[{"action": "type", "text": "Return"}, {"text": "delete"}, {"type": "Return to sender"}, {"type": "ctrl"}, {"click": [5, 5], "type": "Enter", "key": "Return"}, {"key": "Tab"}], wait=0)
    did = sent()
    check("... but only where it can't be text", ok and did == [{"type": "Return"}, {"type": "delete"}, {"type": "Return to sender"}, {"type": "ctrl"}, {"click": [8, 8]}, {"type": "Enter"}, {"key": "Return"}, {"key": "Tab"}] and "pressed as keys" not in t, (t, did))
    n = len(box.log)
    for bad in ([{"click": "Save"}], [{"click": [1, 2], "hold": "a"}], [{"type": "x", "hold": "ctrl"}], [{"click": [1, 2], "jump": 1}], [{}], [{"type": "x", "key": "Tab", "hold": "ctrl"}], [{"drag": [1, 2]}], [{"drag": [1, 2, 3, "x"]}], [{"jump": 1}], ["x"], [{"click": [1, "b"]}], [{"wait": "long"}], [{"key": "a"}] * 41):
        ok, t = use(pid, rid, "vm_screen", actions=bad)
        check(f"told what is wrong: {json.dumps(bad)[:40]}", not ok and ("Actions look like" in t or "at most 40" in t) and len(box.log) == n, t)
    # left alone it went dark and locked itself: the model gets it lit and open
    box.size = (1280, 800)
    lit = lambda: (lambda im: im.getpixel((5, 5)))(Image.open(next(iter(sorted((db.project_dir(pid) / "screens").glob("*"), key=lambda p: -p.stat().st_mtime_ns)))))
    acts = lambda: sent(True)
    box.locked, box.log = True, []
    ok, t = use(pid, rid, "vm_screen")
    check("a locked screen is unlocked first", ok and lit() == (30, 60, 90) and not box.locked and (did := acts()) == [], (t, lit(), did))
    box.dark, box.log = True, []
    ok, t = use(pid, rid, "vm_screen", actions=[{"click": [10, 10]}], wait=0)
    did = acts()
    check("a dark one is woken up, before the click", ok and lit() == (30, 60, 90) and did == [[{"key": "shift"}], [{"move": [10, 10]}], [{"click": [10, 10]}]], (t, lit(), did))
    box.dark, box.log = "for good", []
    t0, (ok, t) = time.time(), use(pid, rid, "vm_screen")
    did = acts()
    check("... one that stays dark is shown as it is", ok and lit() == (0, 0, 0) and did == [[{"key": "shift"}]] and time.time() - t0 < 6, (t, lit(), did))
    box.dark = False
    # a login screen: it is told so, and not to guess
    box.desktop = False
    ok, t = use(pid, rid, "vm_screen")
    check("nobody is logged in: it is told, and how to change that", ok and "Nobody is logged in there. Don't guess a password" in t and "AutomaticLogin=<user>" in t and "[image: " in t, t)
    threading.Timer(0.6, setattr, [box, "desktop", True]).start()
    ok, t = use(pid, rid, "vm_screen", actions=[{"click": [10, 10]}, {"type": "the password you gave me\n"}], wait=1.5)
    check("... not any more once it logged in", ok and "Nobody is logged in" not in t, t)
    box.desktop, box.starting = False, True
    threading.Timer(2.5, setattr, [box, "desktop", True]).start()
    t0, (ok, t) = time.time(), use(pid, rid, "vm_screen")
    check("... nor while the desktop is still starting: it waits", ok and "Nobody is logged in" not in t and time.time() - t0 > 2, t)
    box.starting = False
    box.fail["run"] = (1, "the guest agent in the machine is set up to refuse guest-exec", 403)
    ok, t = use(pid, rid, "vm_screen")
    check("... the screen can be seen without the agent's help", ok and lit() == (30, 60, 90), t)
    box.fail.clear()
    box.size = (1600, 1200)
    noise = Image.frombytes("RGB", (1600, 1200), os.urandom(1600 * 1200 * 3))
    real, vm.picture = vm.picture, lambda name: (lambda f: (noise.save(f, "PNG"), f.getvalue())[1])(io.BytesIO())
    ok, t = use(pid, rid, "vm_screen")
    vm.picture = real
    check("a very busy picture is still small enough for the model", len(agent.images_in(pid, t)) == 1, t)


def test_clicks():
    """A model doesn't notice by itself that a click did nothing: it is told. From a real run: Save was greyed out, and it went on clicking."""
    fresh()
    pid = project()
    vm.save_settings(pid, "box", ask=False)
    rid = run(pid)
    vm.HOVER, vm.PATIENCE = 0.05, 0.6
    save, grey = [1020, 658], lambda k, v: v == [1020, 658]
    line = lambda t: next((x for x in t.split("\n") if "NOTHING" in x), "")

    def do(*actions, **more):
        t0 = time.time()
        ok, t = use(pid, rid, "vm_screen", **({"actions": list(actions)} if actions else {}), **{"wait": 0, **more})
        do.took, do.sent, do.text = time.time() - t0, sent(True), t
        do.pics = [Image.open(db.project_dir(pid) / x) for x in re.findall(r"\[image: ([^\]]+)", t)]
        return line(t) if ok else f"refused: {t}"
    ring = lambda at, img=None: (img or do.pics[0]).convert("RGB").getpixel((at[0] + 13, at[1])) == (255, 0, 0)
    use(pid, rid, "vm_screen")
    x = do({"click": save})
    check("a click that does something: nothing is said, and it isn't waited for", x == "" and do.sent == [[{"move": save}], [{"click": save}]] and do.took < 0.6, (x, do.sent, do.took))
    box.dull = grey
    x = do({"pos": save, "type": "click"}, {"wait": 0.2})
    check("a click on something greyed out: it is told, and what may be the reason", x.startswith("The click at [1020, 658] changed NOTHING on the screen. If you only clicked there to type next, go on. Otherwise don't try it again: it is greyed out, ") and "Is it Save? " in x and "Press Escape once" in x
          and do.sent == [[{"move": save}], [{"click": save}, {"wait": 0.2}]], (x, do.sent))
    check("... after it had time to show something", 0.6 <= do.took < 1.8, do.took)
    check("... and it gets what is there larger, without a ring over it", len(do.pics) == 2 and do.pics[0].size == (1280, 800) and do.pics[1].size == (1050, 360) and not ring(save)
          and "red ring" not in do.text and "count pixels only in the first picture" in do.text, (do.text, [x.size for x in do.pics]))
    do({"click": save}, {"click": [700, 300]})
    check("... with the ring where it clicked after that", len(do.pics) == 2 and ring([700, 300]) and "red ring" in do.text, do.text)
    do({"click": [700, 300]})
    check("... and only the usual picture when something changed", len(do.pics) == 1 and ring([700, 300]), do.text)
    x = do({"type": "test.txt"}, {"click": save})
    check("... also when something else was done just before it", x.startswith("The click at [1020, 658] changed NOTHING on the screen. ") and do.sent == [[{"type": "test.txt"}, {"move": save}], [{"click": save}]], (x, do.sent))
    box.cursor = (658, 657, "blinks")
    x = [do({"click": save}) for _ in range(3)]
    check("a text cursor that blinks elsewhere isn't taken for a change", all(y.startswith("The click at [1020, 658] changed NOTHING on the screen") for y in x), x)
    box.cursor = (658, 657, "after a click")
    x = do({"click": save})
    check("... and it is told where it is", x.startswith("The click at [1020, 658] changed NOTHING on the screen, except for the text cursor at [658, 657] (typing goes there). If you only"), x)
    box.cursor = (400, 300, "after a click")
    x = do({"click": [400, 300]})
    check("... one that appears where it clicked is one", x == "", x)
    box.cursor, box.dull, box.lights = None, grey, True
    do({"move": [500, 200]})
    x = do({"click": save})
    check("what lights up under the mouse isn't taken for a change", x.startswith("The click at [1020, 658] changed NOTHING"), x)
    box.bar = True
    x = do({"click": save})
    check("... nor a scroll bar that fades again", x.startswith("The click at [1020, 658] changed NOTHING on the screen. "), x)
    box.bar = False
    box.lights, box.late, box.dull = False, 0.3, lambda k, v: False
    x = do({"click": save})
    img = Image.open(max((db.project_dir(pid) / "screens").glob("*"), key=lambda p: p.stat().st_mtime_ns))
    check("something slow: it waits for that, and shows it", x == "" and img.getpixel((230, 630))[1] == 200 and 0.3 < do.took < 2.2, (x, do.took))
    box.late, box.dull = 0, lambda k, v: v[:2] in ([1, 2], [3, 4])
    x = do({"click": [1, 2]}, {"click": [9, 9]}, {"type": "a"})
    check("only the one of several clicks that did nothing is named", x.startswith("The click at [1, 2] changed NOTHING on the screen. "), x)
    x = do({"right_click": [1, 2]}, {"wait": 0.1}, {"click": [9, 9]}, {"scroll": [3, 4, 5]}, {"drag": [1, 2, 30, 40]}, {"triple_click": [3, 4]})
    check("... or several, each as what it was", x.startswith("The right click at [1, 2] and the scroll at [3, 4] and the drag from [1, 2] to [30, 40] and the triple click at [3, 4] changed NOTHING on the screen. "), x)
    x = do({"scroll": [3, 4, 5]})
    check("scrolling at the end: another hint", x == "The scroll at [3, 4] changed NOTHING on the screen. It may be at the end already, or what you want to scroll isn't under the mouse there.", x)
    x = do({"double_click": [1, 2]}, {"wait": 0.1}, {"click": [1, 2]})
    check("a click after a wait is one of its own", x.startswith("The double click at [1, 2] and the click at [1, 2] changed NOTHING"), x)
    box.dull = lambda k, v: True
    x = do({"click": [5, 6]}, {"key": "ctrl+a"}, {"type": "x"})
    check("typing that went nowhere is named with the click before it", x.startswith("The click at [5, 6] and the keys after it changed NOTHING on the screen. Don't try it again: "), x)
    x = do({"drag": [5, 6, 50, 60]})
    check("a drag isn't for typing", x.startswith("The drag from [5, 6] to [50, 60] changed NOTHING on the screen. Don't try it again: "), x)
    x = do({"key": "ctrl+s"}, {"wait": 0.1})
    check("keys alone: told too", x == "That changed NOTHING on the screen. The window or text field it was meant for may not have the focus." and do.sent == [[{"key": "ctrl+s"}, {"wait": 0.1}]], (x, do.sent))
    x = [(do(*a), do.took < 0.6, do.sent) for a in ([{"wait": 0.1}], [{"move": [5, 6]}, {"wait": 0.1}], [{"type": ""}])]
    check("only waiting, moving the mouse or typing nothing: nothing is said, and it doesn't take longer",
          x == [("", True, [[{"wait": 0.1}]]), ("", True, [[{"move": [5, 6]}, {"wait": 0.1}]]), ("", True, [[{"type": ""}]])], x)
    x = do()
    check("only looking: nothing is said, nothing is touched", x == "" and do.sent == [] and do.took < 0.6, (x, do.sent, do.took))
    x = do({"click": [5, 6]}, {"click": [5, 6]})
    check("two clicks at the same place stay together, so they are a double click", do.sent == [[{"move": [5, 6]}], [{"click": [5, 6]}, {"click": [5, 6]}]] and x.startswith("The click at [5, 6] changed"), (x, do.sent))
    box.size = (2560, 1440)
    do()
    box.cursor = (800, 640, "after a click")
    x = do({"click": [100, 50]})
    check("a large screen: the places are those in its picture", do.sent[1] == [{"click": [160, 80]}] and x.startswith("The click at [100, 50] changed NOTHING on the screen, except for the text cursor at [500, 400] (typing goes there). "), (x, do.sent))
    box.size, box.cursor, box.dull = (1280, 800), None, lambda k, v: k == "click" and (setattr(box, "size", (1024, 768)) or True)
    do()
    x = do({"click": [5, 6]})
    check("a click that changes the size of the screen did something", x == "" and box.size == (1024, 768), x)
    box.size, box.dull = (2560, 1600), lambda k, v: True
    x = [do({"click": at}) and [y.size for y in do.pics] for at in ([0, 0], [1279, 799], [600, 400])]
    check("also at the edges and on a large screen, what is there is shown larger", x == [[(1600, 1000), (1050, 360)]] * 3, x)
    box.size, box.dull = (1280, 800), lambda k, v: True
    do()
    agent.CANCEL.add(rid)
    x = do({"click": [5, 6]}, {"click": [7, 8]})
    check("stopped by the user: it clicks no more", x == "refused: the run was stopped" and do.sent == [], (x, do.sent))
    agent.CANCEL.discard(rid)
    check("the user sees it too", [story.line("vm_screen", f"did 2 actions\n{y}\nthe screen of box, 1280 x 800 pixels (the red ring is where the mouse was used last)\n[image: screens/a.png]", True) for y in (
        "The click at [1020, 658] changed NOTHING on the screen, except for the text cursor at [658, 657] (typing goes there). If you only clicked there to type next, go on.",
        "The right click at [1, 2] and the drag from [1, 2] to [30, 40] and the keys after it changed NOTHING on the screen. Don't try it again: it is greyed out", "That changed NOTHING on the screen. The window")] ==
        ["The click changed nothing on the screen, except for the text cursor (typing goes there)", "The right click and the drag and the keys after it changed nothing on the screen", "That changed nothing on the screen"])
    vm.HOVER, vm.PATIENCE = 0.02, 0.05


def test_pages():
    import httpx

    import main
    fresh()
    pid, app = project(vm_name=None, name="Router"), project("app", vm_name=None)
    helper()

    async def all_():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://x") as c:
            async def ask(method, path, status=200, **body):
                r = await c.request(method, path, **({"json": body} if body or method != "GET" else {}))
                check(f"{method} {path}: {status}", r.status_code == status, (r.status_code, r.text[:300]))
                return r
            r = (await ask("GET", "/api/vm")).json()
            check("the machines, off, not seen working yet", r["set_up"] and [v["name"] for v in r["vms"]] == ["box", "other"] and r["vms"][0]["state"] == "off" and r["vms"][0]["use"] is None, r)
            r = (await ask("GET", f"/api/projects/{pid}/vm")).json()
            check("a project without one", r["vm"] is None and r["net"] == "off", r)
            await ask("PUT", f"/api/projects/{pid}/vm", 404, vm="nope")
            await ask("PUT", f"/api/projects/{pid}/vm", 400, vm="box", net="x")
            r = (await ask("PUT", f"/api/projects/{pid}/vm", vm="box", ask=False)).json()
            check("switched on by the page", r["vm"] == "box" and r["ask"] is False, r)
            r = (await ask("PUT", f"/api/projects/{pid}/vm", net="internet")).json()
            check("one choice changed, the rest stays", r == {"vm": "box", "net": "internet", "after": "keep", "ask": False, "clean": False}, r)
            await ask("GET", "/api/projects/99999/vm", 404)
            r = await ask("POST", "/api/vm/box/start")
            check("turned on by hand: with its normal network", r.json()["vms"][0]["state"] == "on" and box.net == "open" and box.log[-1] == "start:open", box.log)
            await asyncio.sleep(0.5)
            r = (await ask("GET", "/api/vm")).json()
            check("its guest agent answers: seen working", r["vms"][0]["worked"] and r["vms"][0]["agent"] == "connected" and not r["vms"][1]["worked"], r)
            r = await ask("GET", "/api/vm/box/screen")
            check("its picture, never kept by the browser", r.headers["content-type"] == "image/png" and r.headers["cache-control"] == "no-store" and r.content[:4] == b"\x89PNG")
            await ask("GET", "/api/vm/other/screen", 409)
            await ask("GET", "/api/vm/nope/screen", 404)
            r = (await ask("POST", "/api/vm/box/save", title="Before I tried things")).json()
            s = r["vms"][0]["saved"][0]
            check("saved by hand", s["title"] == "Before I tried things" and s["name"].startswith("rebench-m") and s["was"] == "on", s)
            r = (await ask("POST", "/api/vm/box/stop")).json()
            check("off: its system is still named", r["vms"][0]["state"] == "off" and r["vms"][0]["os"] == "Ubuntu 26.04" and not r["vms"][1].get("os"), r["vms"])
            await ask("POST", "/api/vm/box/back", name=s["name"])
            check("back to it: on again", box.on)
            await ask("POST", "/api/vm/box/forget", name=s["name"])
            check("deleted", box.saved == [])
            await ask("POST", "/api/vm/box/explode", 404)
            await ask("POST", "/api/vm/nope/start", 404)
            await ask("POST", "/api/vm/box/stop", force=True)
            rid = run(pid)
            await asyncio.to_thread(use, pid, rid, "vm_run", command="true")
            r = await ask("POST", "/api/vm/box/release", 409)
            check("in use by a run: that is said", "stop the run first" in r.text, r.text)
            await ask("POST", "/api/vm/box/stop", 409)
            r = (await ask("GET", "/api/vm")).json()["vms"][0]["use"]
            check("... and by whom", r["project"] == "Router" and r["state"] == "on" and r["run_id"] == rid, r)
            over(rid)
            p = (await ask("GET", f"/api/projects/{pid}")).json()["runs"][0]["vm"]
            check("the run's page knows the machine", p["vm"] == "box" and p["saved"] == 1 and p["undone"] == 0 and p["state"] in ("on", "ready"), p)
            r = (await ask("POST", "/api/vm/box/look")).json()
            check("the user goes in", r["cockpit"] == "9090" and r["vms"][0]["use"]["looked"] == 1 and r["vms"][0]["use"]["until"] is None and r["vms"][0]["left"][0]["project"] == "Router", r["vms"][0])
            await ask("POST", "/api/vm/box/undo", 404)
            await ask("POST", "/api/vm/other/undo", 404, use=p["id"])
            await ask("POST", "/api/vm/box/undo", 422, use="x")
            r = (await ask("POST", "/api/vm/box/undo", use=p["id"])).json()
            check("... and puts it back", r["vms"][0]["use"] is None and r["vms"][0]["state"] == "off" and r["vms"][0]["left"] == [], r["vms"][0])
            check("... the run's page says so", (await ask("GET", f"/api/projects/{pid}")).json()["runs"][0]["vm"]["undone"] == 1)
            r = (await ask("GET", "/api/tools")).json()["tools"]
            check("the Tools page lists them", {t["name"] for t in r} >= set(vm.TOOLS) and next(t for t in r if t["name"] == "vm_run")["where"] == "app", [t["name"] for t in r if t["name"].startswith("vm")])
            check("not checked yet: nothing is claimed about them", (await ask("GET", "/api/tools")).json()["results"] is None)
            main._health["results"] = {"strings": {"tool": "strings", "ok": True, "detail": "", "seconds": 0}}
            r = (await ask("GET", "/api/tools")).json()["results"]
            check("checked: they work, and it says how the machines are", r["vm_run"]["ok"] and "box: off" in r["vm_run"]["detail"] and "strings" in r, r.get("vm_run"))
            helper(False)
            r = (await ask("GET", "/api/tools")).json()
            check("no helper: they are not in the list", "vm_run" not in r["results"] and not any(t["name"].startswith("vm_") for t in r["tools"]), r["results"])
            helper()
            check("it is back: they work without a new check", (await ask("GET", "/api/tools")).json()["results"]["vm_run"]["ok"])
            main._health["results"] = None
            rid = run(pid)
            await asyncio.to_thread(use, pid, rid, "vm_run", command="true")
            over(rid)
            await ask("DELETE", f"/api/projects/{pid}")
            await asyncio.to_thread(wait, lambda: last_use()["state"] == "done")
            check("a project in the trash lets go of its machine", last_use()["state"] == "done" and not box.on, last_use())
            box.fail["save"] = box.fail["start"] = (9, "broken", 409)
            r = await ask("POST", "/api/vm/box/start", 409)
            check("errors come through in words", r.json()["detail"] == "broken", r.text)
    agent.host_status, old = agent.host_status, agent.host_status
    asyncio.run(all_())
    agent.host_status = old


def test_memory():
    """While a machine is on, the app asks the helper every 3 seconds. That must not fill its memory (it once took 1 GB in two hours)."""
    def now():
        return int(re.search(r"VmRSS:\s+(\d+)", Path("/proc/self/status").read_text())[1]) // 1024
    fresh(on=True)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda _: vm._names(), range(60)))      # what is loaded only once
        before = now()
        list(pool.map(lambda _: vm._names(), range(600)))
    check("600 questions to the helper leave the memory as it was", now() - before < 60, f"{before} MB, then {now()} MB")


def test_run():
    """A whole run, with a pretend model."""
    fresh()
    call = lambda n, **a: {"function": {"name": n, "arguments": a}}
    seen = []

    def go(pid, turns):
        rid = db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,status,created) VALUES(?,?,?,?,?,?)", pid, "Try the program", "m", 32768, "queued", time.time())
        seen.clear()

        async def turn(run_id, model, num_ctx, messages, use_tools):
            seen.append(json.loads(json.dumps(messages)))
            r = turns[len(seen) - 1]
            return {"thinking": "", "content": r if isinstance(r, str) else "", "tool_calls": [] if isinstance(r, str) else [r], "stats": {"ctx_used": 100, "num_ctx": 32768, "gen_tokens": 5}}

        async def nothing(*a, **k):
            return None

        async def yes(*a):
            return True
        agent.chat_turn, agent.ensure_loaded, agent.has_vision, agent.reflect = turn, nothing, yes, nothing
        asyncio.run(agent.run_agent(rid))
        return rid
    pid = project()
    (db.project_dir(pid) / "prog.sh").write_text("#!/bin/sh\necho I am a program\n")
    with Answer("approve") as user:
        rid = go(pid, [call("vm_copy", to_vm=["prog.sh"]), call("vm_run", command="./prog.sh"), call("vm_screen"), "It prints a line."])
    r = db.one("SELECT * FROM runs WHERE id=?", rid)
    check("a run that uses the machine", r["status"] == "done" and len(user.asked) == 1 and any("I am a program" in m["content"] for m in seen[-1] if m["role"] == "tool"), (r["status"], r["error"]))
    check("the model saw the screen", any(m.get("images") for m in seen[-1]))
    go(pid, [call("vm_screen"), call("vm_run", command="ls"), call("vm_screen"), call("vm_run", command="id"), "Seen."])
    same = [i for i in range(1, len(seen)) if seen[i][:len(seen[i - 1])] != seen[i - 1]]
    check("earlier pictures stay: what it read once never changes, so it isn't read again", not same and sum(len(m.get("images") or []) for m in seen[-1]) == 2, (same, [m["role"] for m in seen[-1]]))
    check("it knew about the machine from the start", "Virtual machine: 'box'" in seen[0][0]["content"], seen[0][0]["content"][-600:])
    s = pages.run_story(rid)
    says = [x["say"] for x in s["steps"]]
    check("its story reads well", says == ["Copied prog.sh into the virtual machine. You allowed it.", "Ran ./prog.sh in the virtual machine", "Looked at the virtual machine’s screen"], says)
    lines = [x["line"] for x in s["steps"]]
    check("... with results", lines[:2] == ["Copied prog.sh to /srv/rebench/prog.sh (34 bytes)", "I am a program"] or lines[1] == "I am a program", lines)
    rid2 = go(pid, [call("vm_run", command="ls"), "Still there."])
    check("a question right after it: same machine, no new question", any("prog.sh" in m["content"] for m in seen[-1] if m["role"] == "tool") and not db.q("SELECT id FROM approvals WHERE run_id=?", rid2) and last_use()["run_id"] == rid2)
    go(project(vm_name=None), ["Nothing to do."])
    check("then another project: the machine was put back first", last_use()["state"] == "done" and not box.on, last_use())
    due = db.ex("INSERT INTO approvals(run_id,project_id,op,device,params,risk,summary,status,scope,created) VALUES(?,?,?,?,?,?,?,?,?,?)", rid2, pid, "vm", "box", "{}", "vm", "x", "pending", "once", time.time())
    db.ex("UPDATE runs SET status='running' WHERE id=?", rid2)
    texts = [x[2] for x in notify._due() if x[0] == "approval"]
    check("the alert on the phone names it", len(texts) == 1 and "needs your OK to use your virtual machine" in texts[0], texts)
    db.ex("DELETE FROM approvals WHERE id=?", due)


TESTS = {"settings": test_settings, "use": test_use, "answers": test_answers, "on": test_on_already, "keep": test_keep, "yours": test_yours, "trouble": test_trouble,
         "limits": test_limits, "commands": test_commands, "copy": test_copy, "screen": test_screen, "clicks": test_clicks, "pages": test_pages, "memory": test_memory, "run": test_run}
helper()
for name, fn in TESTS.items():
    if only and name not in only:
        continue
    t0 = time.time()
    try:
        fn()
    except Exception as e:
        import traceback
        traceback.print_exc()
        check(f"{name}: no crash", False, f"{type(e).__name__}: {e}")
    print(f"  -- {name}: {time.time() - t0:.1f} s", flush=True)
print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(bool(failed))
