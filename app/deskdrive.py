"""Drive a Linux desktop app on a virtual screen (runs in the sandbox under Xvfb and its own D-Bus session,
with the system Python, which has GTK and AT-SPI bindings).

usage: python3 deskdrive.py spec.json      prints one JSON line
spec: {"cmd": "...", "cwd": "...", "env": {...}, "actions": [...], "wait": 1.0, "shot": "/path.png",
       "start_timeout": 20}
actions (in order):
  {"wait": 1.5}                       sleep
  {"click": "Count"}                  press the widget whose name matches (or "push button#2": 2nd of a role)
  {"fill": "text#1", "text": "hi"}    replace the text of an entry / text view
  {"type": "hello"}  {"key": "Return"}  keyboard input to the focused widget (xdotool)
  {"click_xy": [x, y]}                click screen coordinates
The widget tree (role, name, text) comes from the accessibility bus, which GTK 4 apps always publish."""
import json
import os
import subprocess
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi  # noqa: E402

spec = json.load(open(sys.argv[1]))
res = {"ok": False, "actions": [], "tree": "", "log": ""}


def xdo(*args):
    r = subprocess.run(["xdotool", *args], capture_output=True, text=True, timeout=20)
    return r.returncode == 0


def text_of(o):
    try:
        if o.get_text_iface() is not None:
            n = Atspi.Text.get_character_count(o)
            return Atspi.Text.get_text(o, 0, min(n, 2000))
    except Exception:
        pass
    return ""


def walk(o, depth=0, acc=None, limit=400):
    acc = [] if acc is None else acc
    if o is None or len(acc) >= limit:
        return acc
    try:
        role, name = o.get_role_name(), o.get_name() or ""
        showing = o.get_state_set().contains(Atspi.StateType.SHOWING)
    except Exception:
        return acc
    if depth > 0 and not showing:
        return acc
    acc.append((depth, role, name, text_of(o), o))
    try:
        n = o.get_child_count()
    except Exception:
        n = 0
    for i in range(min(n, 200)):
        try:
            walk(o.get_child_at_index(i), depth + 1, acc, limit)
        except Exception:
            pass
    return acc


def apps():
    d = Atspi.get_desktop(0)
    out = []
    for i in range(d.get_child_count()):
        a = d.get_child_at_index(i)
        if a is not None and (a.get_name() or "") not in ("at-spi-registryd", "", "xdotool"):
            out.append(a)
    return out


def nodes():
    acc = []
    for a in apps():
        for i in range(a.get_child_count()):
            walk(a.get_child_at_index(i), 0, acc)
    return acc


def windows():
    return [n for n in nodes() if n[0] == 0 and n[1] in ("frame", "window", "dialog", "alert", "file chooser")]


def find(target):
    ns = nodes()
    if "#" in target:
        role, _, idx = target.rpartition("#")
        if idx.isdigit():
            hits = [n for n in ns if n[1] == role.strip().lower()]
            k = int(idx) - 1
            return hits[k][4] if 0 <= k < len(hits) else None
    t = target.strip().lower()
    for test in (lambda n: n[2].strip().lower() == t, lambda n: t in n[2].lower(),
                 lambda n: t and t in n[3].lower()):
        hits = [n for n in ns if test(n)]
        acting = [n for n in hits if n[4].get_action_iface() is not None]
        if acting or hits:
            return (acting or hits)[0][4]
    return None


def center(o):
    try:
        e = Atspi.Component.get_extents(o, Atspi.CoordType.SCREEN)
        if e.width > 0 and e.height > 0:
            return e.x + e.width // 2, e.y + e.height // 2
    except Exception:
        pass
    return None


def press(o):
    try:
        if o.get_action_iface() is not None and Atspi.Action.get_n_actions(o) > 0:
            names = [Atspi.Action.get_action_name(o, i) for i in range(Atspi.Action.get_n_actions(o))]
            i = next((k for k, nm in enumerate(names) if nm in ("click", "press", "activate", "toggle")), 0)
            if Atspi.Action.do_action(o, i):
                return f"pressed ({names[i]})"
    except Exception:
        pass
    c = center(o)
    if c and xdo("mousemove", str(c[0]), str(c[1]), "click", "1"):
        return f"clicked at {c}"
    return None


def fill(o, text):
    try:
        if o.get_editable_text_iface() is not None and Atspi.EditableText.set_text_contents(o, text):
            return "set text"
    except Exception:
        pass
    focused = False
    try:
        focused = Atspi.Component.grab_focus(o)
    except Exception:
        pass
    if not focused:
        c = center(o)
        focused = bool(c and xdo("mousemove", str(c[0]), str(c[1]), "click", "1"))
    if focused:
        xdo("key", "ctrl+a")
        xdo("type", "--delay", "15", text)
        return "focused and typed"
    return None


def tree_text():
    lines = []
    for depth, role, name, text, _ in nodes():
        if role in ("filler", "panel") and not name and not text:
            continue
        s = "  " * depth + f"[{role}]" + (f' "{name}"' if name else "")
        if text and text != name:
            s += " text=" + json.dumps(text[:300])
        lines.append(s)
    return "\n".join(lines[:300])


logf = open("/tmp/deskdrive-app.log", "w+")
env = dict(os.environ, **spec.get("env", {}))
p = subprocess.Popen(["sh", "-c", spec["cmd"]], cwd=spec.get("cwd"), env=env, stdin=subprocess.DEVNULL,
                     stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
t0 = time.time()
win = []
while time.time() - t0 < spec.get("start_timeout", 20):
    if p.poll() is not None:
        break
    try:
        win = windows()
    except Exception:
        win = []
    if win:
        break
    time.sleep(0.3)
res["startup_s"] = round(time.time() - t0, 1)
if not win:
    res["error"] = ("the app exited before showing a window (exit code %s)" % p.returncode if p.poll() is not None
                    else "no window appeared within %ss" % spec.get("start_timeout", 20))
else:
    time.sleep(0.5)
    res["windows"] = [w[2] for w in win]
    for a in spec.get("actions", []):
        r = None
        try:
            if "wait" in a:
                time.sleep(min(float(a["wait"]), 30))
                r = "waited"
            elif "click" in a:
                o = find(str(a["click"]))
                r = press(o) if o is not None else None
                r = r or f"NOT FOUND: no widget matches {a['click']!r} (see the tree for names and roles)"
            elif "fill" in a:
                o = find(str(a["fill"]))
                r = fill(o, str(a.get("text", ""))) if o is not None else None
                r = r or f"NOT FOUND: no widget matches {a['fill']!r}"
            elif "type" in a:
                r = "typed" if xdo("type", "--delay", "15", str(a["type"])) else "xdotool type failed"
            elif "key" in a:
                r = "key sent" if xdo("key", str(a["key"])) else "xdotool key failed"
            elif "click_xy" in a:
                x, y = a["click_xy"]
                r = "clicked" if xdo("mousemove", str(int(x)), str(int(y)), "click", "1") else "click failed"
            else:
                r = "unknown action (use wait, click, fill, type, key, click_xy)"
        except Exception as e:
            r = f"ERROR {type(e).__name__}: {e}"
        res["actions"].append({"action": a, "result": r})
        time.sleep(0.4)
        if p.poll() is not None:
            res["actions"].append({"result": f"the app exited (code {p.returncode}) after this action"})
            break
    time.sleep(min(float(spec.get("wait", 1.0)), 30))
    try:
        res["tree"] = tree_text()
    except Exception as e:
        res["tree"] = f"(could not read the widget tree: {e})"
    if spec.get("shot"):
        area = []   # crop to the app's windows (there is no desktop around them, only black)
        try:
            ids = subprocess.run(["xdotool", "search", "--onlyvisible", "--pid", str(p.pid)], capture_output=True,
                                 text=True, timeout=10).stdout.split() or subprocess.run(
                ["xdotool", "search", "--onlyvisible", "--name", "."], capture_output=True, text=True,
                timeout=10).stdout.split()
            boxes = []
            for wid in ids[:10]:
                g = dict(l.split("=", 1) for l in subprocess.run(
                    ["xdotool", "getwindowgeometry", "--shell", wid], capture_output=True, text=True,
                    timeout=10).stdout.split())
                x, y, w, h = (int(g[k]) for k in ("X", "Y", "WIDTH", "HEIGHT"))
                if w > 20 and h > 20:
                    boxes.append((x, y, x + w, y + h))
            if boxes:
                x0, y0 = max(0, min(b[0] for b in boxes)), max(0, min(b[1] for b in boxes))
                x1, y1 = min(1280, max(b[2] for b in boxes)), min(800, max(b[3] for b in boxes))
                if x1 - x0 > 20 and y1 - y0 > 20:
                    area = ["-a", f"{x0},{y0},{x1 - x0},{y1 - y0}"]
        except Exception:
            area = []
        subprocess.run(["scrot", "-o", *area, spec["shot"]], capture_output=True, timeout=20)
        res["shot_ok"] = os.path.exists(spec["shot"])
    res["ok"] = True
res["running"] = p.poll() is None
res["exit_code"] = p.returncode
try:
    os.killpg(p.pid, 15)
    time.sleep(0.5)
    os.killpg(p.pid, 9)
except ProcessLookupError:
    pass
logf.seek(0)
res["log"] = logf.read()[-6000:]
print(json.dumps(res))
