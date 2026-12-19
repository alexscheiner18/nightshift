"""Grades a Creator app on hidden tests, inside the rebench image with no network.

usage: python grade_app.py /w /t/spec.json   (app unpacked at /w)
spec: {"commands": [{"cmd": "...", "expect": ["..."]}],
       "web": {"page": "index.html", "fill": {"#in": "..."}, "click": "#decode", "read": "#out", "expect": [...]},
       "desktop": [{"cmd": "python3 main.py", "actions": [...app_gui actions...], "expect": ["..."]}]}
Prints one JSON line: {"pass": bool, "checks": [...]}."""
import json
import os
import subprocess
import sys

app, spec = sys.argv[1], json.load(open(sys.argv[2]))
checks = []
env = {"PATH": "/venv/bin:/usr/lib/go/bin:/usr/bin:/bin", "HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1",
       "GOCACHE": "/tmp/gocache", "GOPATH": "/tmp/go", "GOFLAGS": "-mod=mod", "GOPROXY": "off",
       "GOTOOLCHAIN": "local", "CGO_ENABLED": "0", "LANG": "C.UTF-8", "NO_COLOR": "1", "TERM": "dumb"}
for c in spec.get("commands", []):
    try:
        r = subprocess.run(["sh", "-c", c["cmd"]], cwd=app, env=env, capture_output=True, text=True, timeout=120)
        out = r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        out = "TIMEOUT"
    miss = [e for e in c["expect"] if e not in out]
    checks.append({"cmd": c["cmd"][:120], "ok": not miss, "missing": miss, "out": out[-600:]})

w = spec.get("web")
if w:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page()
            pg.route("**/*", lambda r: r.continue_() if r.request.url.startswith("file:") else r.abort())
            pg.goto("file://" + os.path.join(app, w["page"]), timeout=20000)
            pg.wait_for_timeout(500)
            for sel, val in w.get("fill", {}).items():
                pg.fill(sel, val, timeout=5000)
            if w.get("click"):
                pg.click(w["click"], timeout=5000)
            pg.wait_for_timeout(1000)
            out = pg.inner_text(w["read"], timeout=5000)
            b.close()
    except Exception as e:
        out = f"ERROR {type(e).__name__}: {e}"
    miss = [e for e in w["expect"] if e not in out]
    checks.append({"web": w["page"], "ok": not miss, "missing": miss, "out": out[-600:]})

for i, d in enumerate(spec.get("desktop", [])):   # drive the real window on a virtual screen (same driver as app_gui)
    import time
    n = 90 + i   # a fresh virtual screen per check
    xvfb = subprocess.Popen(["Xvfb", f":{n}", "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        if os.path.exists(f"/tmp/.X11-unix/X{n}"):
            break
        time.sleep(0.1)
    os.makedirs("/tmp/xdg", mode=0o700, exist_ok=True)
    json.dump({"cmd": d["cmd"], "cwd": app, "actions": d.get("actions", []), "wait": 1, "start_timeout": 30},
              open("/tmp/dspec.json", "w"))
    denv = dict(env, PATH="/usr/local/bin:/usr/bin:/bin", DISPLAY=f":{n}", GDK_BACKEND="x11", GSK_RENDERER="cairo",
                XDG_RUNTIME_DIR="/tmp/xdg", LIBGL_ALWAYS_SOFTWARE="1")
    try:
        r = subprocess.run(["dbus-run-session", "--", "/usr/bin/python3", "/app/deskdrive.py", "/tmp/dspec.json"],
                           env=denv, capture_output=True, text=True, timeout=180)
        res = json.loads(r.stdout.strip().splitlines()[-1])
        out = (res.get("error") or "") + "\n" + json.dumps(res.get("actions")) + "\n" + res.get("tree", "")
    except Exception as e:
        out = f"ERROR {type(e).__name__}: {e}"
    finally:
        xvfb.kill()
        xvfb.wait()
    miss = [e for e in d["expect"] if e not in out]
    checks.append({"desktop": d["cmd"], "ok": not miss, "missing": miss, "out": out[-800:]})

print(json.dumps({"pass": bool(checks) and all(c["ok"] for c in checks), "checks": checks}))
