"""Checks vm/rebench_vm.py against the throwaway machine from make_guest.sh. Never point it at a machine you care about.

  python3 check_vm.py /vm/sock [part ...]      parts: basics run files screen net power desktop
"""
import json
import os
import struct
import sys
import time

import httpx

SOCKET, ONLY = sys.argv[1], sys.argv[2:]
N = "rebench-selftest"
C = httpx.Client(transport=httpx.HTTPTransport(uds=SOCKET), base_url="http://vm", timeout=200)
good = bad = 0


def ok(what, cond, more=""):
    global good, bad
    good, bad = good + bool(cond), bad + (not cond)
    print(("  ok   " if cond else "  FAIL ") + what + (f"   -> {str(more)[:600]}" if not cond else ""), flush=True)


def call(method, op, status=200, **kw):
    r = C.request(method, f"/vm/{N}/{op}" if not op.startswith("/") else op, **kw)
    if r.status_code != status:
        ok(f"{method} {op} answers {status}", False, f"{r.status_code} {r.text[:300]}")
    return r


def post(op, status=200, **body):
    return call("POST", op, status, json=body).json()


def run(command, **kw):
    r = post("run", command=command, **kw)
    while not (x := call("GET", "run", params={"id": r["id"]}).json())["done"]:
        time.sleep(0.05)
    return x


def state():
    return call("GET", "state").json()


def up(net=None):
    post("start", **({"net": net} if net else {}))
    t = time.time()
    while state()["agent"] != "connected" and time.time() - t < 60:
        time.sleep(0.3)
    return round(time.time() - t, 1)


def basics():
    h = call("GET", "/health").json()
    ok("only the machines it was given", [v["name"] for v in h["vms"]] == [N], h)
    ok("another machine of the server is out of reach", "not one of the machines" in call("GET", "/vm/ubuntu-sandbox/state", 404).json()["error"])
    for path in ("/vm/../health", "/vm/rebench-selftest/undefine", "/vm/rebench-selftest/xml", "/", "/vm"):
        ok(f"nothing at {path}", C.post(path, json={}).status_code in (404, 400))
    ok("a body that is no JSON", C.post(f"/vm/{N}/start", content=b"{nope").status_code == 400)
    s = state()
    ok("its state", s["state"] == "on" and s["agent"] == "connected" and s["cpus"] == 2 and s["memory_mb"] == 1024, s)
    ok("what runs in it", "Ubuntu" in s.get("os", ""), s)


def commands():
    x = run("echo out; echo err >&2; pwd; id -u; exit 7")
    ok("output, errors and exit code", x["out"] == "out\n/srv/rebench\n0\n" and x["err"] == "err\n" and x["code"] == 7, x)
    ok("quotes and special characters arrive as they are", run("printf '%s|' \"a b\" 'c\"d' $((2+3)) 'ü€'; echo \"$HOME\"")["out"] == 'a b|c"d|5|ü€|/root\n')
    x = run("sleep 30; echo late", timeout=1)
    ok("a command that takes too long is ended", x["code"] == 124 and "late" not in x["out"], x)
    t = time.time()
    x = run("(sleep 300; echo x) & echo started")
    ok("a program left in the background doesn't hold things up", x["out"] == "started\n" and time.time() - t < 3, x)
    ok("... and is still running", run("pgrep -c -x sleep")["out"].strip() == "1")
    post("end")
    time.sleep(0.5)
    ok("ending everything ends it", run("pgrep -c -x sleep")["out"].strip() == "0")
    x = run("head -c 3000000 /dev/zero | tr '\\0' x; echo END")
    ok("very long output: the end is kept", x["out"].endswith("xEND\n") and len(x["out"]) == 400_000 and x["left_out"][0] > 2_500_000, (len(x["out"]), x["left_out"]))
    ok("binary output doesn't break it", run("head -c 2000 /dev/urandom")["code"] == 0)
    ok("a folder of its own", run("pwd; ls", folder="/srv/rebench/p7")["out"] == "/srv/rebench/p7\n")
    ok("a bad folder is refused", C.post(f"/vm/{N}/run", json={"command": "id", "folder": "/srv/../etc"}).status_code == 400)
    ok("an empty command is refused", C.post(f"/vm/{N}/run", json={"command": " "}).status_code == 400)
    ids = [post("run", command=f"sleep 0.{i}; echo {i}")["id"] for i in range(1, 6)]
    out, t = {}, time.time()
    while len(out) < 5 and time.time() - t < 10:
        for i in ids:
            if i not in out and (x := call("GET", "run", params={"id": i}).json())["done"]:
                out[i] = x["out"].strip()
    ok("several at once", [out.get(i) for i in ids] == list("12345"), out)
    ok("an unknown job is an error", C.get(f"/vm/{N}/run", params={"id": "99999-abcdefabcdef"}).status_code == 409)


def files():
    data = os.urandom(20_300_000)
    t = time.time()
    call("PUT", "file", params={"path": "/srv/rebench/a b.bin"}, content=data)
    a = time.time() - t
    r = call("GET", "file", params={"path": "/srv/rebench/a b.bin"})
    ok(f"20 MB in and out, unchanged ({a:.1f} s in, {time.time() - t - a:.1f} s out)", r.content == data)
    call("PUT", "file", params={"path": "/srv/rebench/hi.sh", "run": "1"}, content=b"#!/bin/sh\necho hi $1\n")
    ok("a program can be started after copying", run("./hi.sh you")["out"] == "hi you\n")
    call("PUT", "file", params={"path": "/srv/rebench/empty"}, content=b"")
    ok("an empty file", call("GET", "file", params={"path": "/srv/rebench/empty"}).content == b"")
    for path, status in (("/srv/rebench/none", 409), ("relative", 400), ("/srv/rebench", 409)):
        r = C.get(f"/vm/{N}/file", params={"path": path})
        ok(f"no file at {path}: {r.json()['error'][:70]}", r.status_code == status, r.text)
    r = C.put(f"/vm/{N}/file", params={"path": "/no/such/folder/x"}, content=b"x" * 3_000_000)
    ok(f"a folder that isn't there: {r.json()['error'][:70]}", r.status_code == 409, r.text)
    ok("the connection still works afterwards", state()["state"] == "on")


def desk_ready():
    """The desktop needs a few seconds longer than the guest agent."""
    t = time.time()
    while run("id", desktop=True)["code"] == 98 and time.time() - t < 30:
        time.sleep(0.5)
    time.sleep(1)


def screen():
    desk_ready()
    t = time.time()
    r = call("GET", "screen")
    w, h = struct.unpack(">II", r.content[16:24])
    ok(f"a picture of {w} x {h} in {time.time() - t:.2f} s", r.content[:8] == b"\x89PNG\r\n\x1a\n" and w >= 640)
    run("rm -f /tmp/typed*")
    chars = "".join(map(chr, range(32, 127)))
    post("act", actions=[{"click": [22, 16]}])
    t = time.time()
    while not run("pgrep -u tester bash")["out"].strip() and time.time() - t < 20:
        time.sleep(0.5)
    r = post("act", actions=[{"wait": 1.5}, {"type": "cat > /tmp/typed\n" + chars + "\nüa€\n"}, {"key": "ctrl+d"}, {"wait": 0.5}])
    ok("letters a US keyboard doesn't have are named", r["skipped"] == "ü€", r)
    t = time.time()
    while (got := run("cat /tmp/typed")["out"]).count("\n") < 2 and time.time() - t < 10:
        time.sleep(0.5)
    ok("every character arrives", got == chars + "\na\n", got)
    post("act", actions=[{"type": "clear; seq 300\n"}, {"wait": 1.5}])
    a = call("GET", "screen").content
    post("act", actions=[{"scroll": [w // 3, h // 3, -5]}, {"wait": 0.7}])
    b = call("GET", "screen").content
    ok("the mouse wheel scrolls", a != b)
    ok("a click outside the screen is refused", C.post(f"/vm/{N}/act", json={"actions": [{"click": [w + 5, 5]}]}).status_code == 400)
    ok("an unknown key is refused", C.post(f"/vm/{N}/act", json={"actions": [{"key": "Hyper"}]}).status_code == 400)
    ok("an unknown action is refused", C.post(f"/vm/{N}/act", json={"actions": [{"shell": "id"}]}).status_code == 400)


def reach(where, port):
    return run(f"timeout 3 bash -c '</dev/tcp/{where}/{port}' 2>&1 && echo yes || echo no")["out"].strip().splitlines()[-1]


def net():
    post("net", net="open")
    time.sleep(3)
    # 1.1.1.1 stands for the internet, 192.168.122.1 for this server, 192.168.0.x/10.x for things at home
    home = run("ip route show default")["out"].split()[2]
    ok("open: reaches the internet and the server", (reach("1.1.1.1", 443), reach(home, 22)) == ("yes", "yes"), (reach("1.1.1.1", 443), reach(home, 22)))
    s = post("net", net="internet")
    ok("internet only: says so", s["net"] == "internet", s)
    ok("internet only: the internet works", reach("1.1.1.1", 443) == "yes")
    ok("internet only: names are looked up", "yes" in run("getent hosts one.one.one.one >/dev/null && echo yes || echo no")["out"])
    ok("internet only: nothing on this server", all(reach(home, p) == "no" for p in (22, 8095, 9090, 11434)))
    lan = [a for a in os.environ.get("HOME_ADDRESSES", "").split(",") if a]
    open_ = [a for a in lan if reach(*a.split(":")) == "yes"]
    ok(f"internet only: nothing at home ({len(lan)} addresses tried)", not open_, open_)
    s = post("net", net="off")
    ok("off: nothing at all", s["net"] == "off" and reach("1.1.1.1", 443) == "no", s)
    s = post("net", net="open")
    time.sleep(3)
    ok("open again", s["net"] == "open" and reach("1.1.1.1", 443) == "yes" and reach(home, 22) == "yes", s)
    if lan:
        print("       (from an open network, for comparison: " + ", ".join(f"{reach(*a.split(':'))}" for a in lan) + ")")
    ok("a made-up setting is refused", C.post(f"/vm/{N}/net", json={"net": "all"}).status_code == 400)


def power():
    for s in state()["saved"]:
        post("forget", name=s["name"])
    run("echo before > /srv/rebench/mark; sync")
    t = time.time()
    s = post("save", name="rebench-one", title="Before the <test> & more")
    ok(f"saved while running in {time.time() - t:.1f} s", s["saved"][0]["title"] == "Before the <test> & more" and s["saved"][0]["was"] == "on" and s["saved"][0]["current"], s["saved"])
    run("echo after > /srv/rebench/mark; sync")
    time.sleep(5)
    t = time.time()
    s = post("back", name="rebench-one")
    ok(f"back to it in {time.time() - t:.1f} s: the machine runs", s["state"] == "on", s)
    ok("... and is as it was", run("cat /srv/rebench/mark")["out"] == "before\n")
    late = time.time() - float(run("date +%s.%N")["out"])
    ok(f"... with the right time again ({late:.1f} s off)", abs(late) < 2)
    t = time.time()
    s = post("stop")
    ok(f"shut down in {time.time() - t:.1f} s", s["state"] == "off", s)
    s = post("save", name="rebench-two", title="Off")
    ok("saved while off", s["saved"][0]["name"] == "rebench-two" and s["saved"][0]["was"] == "off", s["saved"])
    r = C.post(f"/vm/{N}/run", json={"command": "id"})
    ok(f"a command while it is off: {r.json()['error'][:60]}", r.status_code == 409, r.text)
    took = up("off")
    s = state()
    ok(f"starts without a network ({took} s until it answers)", s["net"] == "off" and run("ip -br link show enp1s0")["out"].count("NO-CARRIER") == 1, (s["net"], run("ip -br link show enp1s0")))
    s = post("stop", force=True)
    ok("pulling the plug", s["state"] == "off", s)
    s = post("back", name="rebench-two")
    ok("back to a state that was off", s["state"] == "off", s)
    for n in ("rebench-one", "rebench-two"):
        s = post("forget", name=n)
    ok("saved states deleted", s["saved"] == [], s)
    ok("a state that isn't there", C.post(f"/vm/{N}/back", json={"name": "rebench-one"}).status_code == 404)
    ok("only its own states are deleted", C.post(f"/vm/{N}/forget", json={"name": "mine"}).status_code == 409)
    print(f"       up again in {up('internet')} s")
    ok("starts with internet only", state()["net"] == "internet")
    run("(sleep 1; echo mem > /sys/power/state) >/dev/null 2>&1 &")
    t = time.time()
    while state()["state"] == "on" and time.time() - t < 20:
        time.sleep(0.3)
    ok("it can fall asleep", state()["state"] == "asleep", state())
    s = post("start", net="off")
    t = time.time()
    while state()["state"] != "on" and time.time() - t < 20:
        time.sleep(0.3)
    ok("woken up with the network it was asked for", s["net"] == "off" and state()["state"] == "on" and state()["net"] == "off", (s, state()))
    post("stop", force=True)            # this small system's agent doesn't outlive a sleep
    up("internet")


def desktop():
    desk_ready()
    x = run("id -un; echo $WAYLAND_DISPLAY $XDG_SESSION_TYPE", desktop=True)
    ok("a command as the person who is logged in", x["out"] == "tester\nwayland-1 wayland\n", x)
    before = C.get(f"/vm/{N}/screen").content
    x = run("weston-flower >/dev/null 2>&1 & sleep 1.5; pgrep -c weston-flower", desktop=True)
    ok("a window opens on its desktop", x["out"].strip() == "1" and C.get(f"/vm/{N}/screen").content != before, x)


ALL = {"basics": basics, "run": commands, "files": files, "screen": screen, "net": net, "power": power, "desktop": desktop}
print(f"ready after {up()} s")
for name in ONLY or ALL:
    print(name)
    try:
        ALL[name]()
    except Exception as e:  # noqa: BLE001 - the other parts should still run
        ok(name, False, f"{type(e).__name__}: {e}")
print(f"{good} passed, {bad} failed")
sys.exit(bool(bad))
