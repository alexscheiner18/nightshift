"""Checks for the app builder: its file tools, bringing in your own code, libraries, the page tester, the last turn.
Needs no network, model or live data (npm and the Go module proxy are pretend ones made here):
docker run --rm --network none --tmpfs /data:uid=10001 --tmpfs /jobs:uid=10001 --tmpfs /tmp:exec -v <repo>/app:/app:ro \\
  -v <repo>/bench:/b:ro -w /app rebench:latest python3 /b/test_creator.py"""
import asyncio
import base64
import hashlib
import http.server
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from pathlib import Path

sys.path[:0] = ["/app", "/venv/lib/python3.14/site-packages"]
os.environ.update(GO_PROXY="file:///tmp/goproxy", NPM_REGISTRY="http://127.0.0.1:4873", MAX_TURNS="6", APP_TURNS="8")

import agent  # noqa: E402
import creator  # noqa: E402
import db  # noqa: E402
import registry  # noqa: E402
import tools  # noqa: E402
import tools_impl  # noqa: E402

failed = 0
only = set(sys.argv[1:])


def check(name, cond, extra=""):
    global failed
    print(("PASS " if cond else "FAIL ") + name + (f"  <{str(extra)[:700]}>" if not cond else ""), flush=True)
    failed += not cond


def project(kind="app", platform="cli", **more):
    cols = {"name": "Test app", "created": time.time(), "model": "m", "num_ctx": 32768, "kind": kind, "platform": platform, "web_enabled": 1, **more}
    pid = db.ex(f"INSERT INTO projects({','.join(cols)}) VALUES({','.join('?' * len(cols))})", *cols.values())
    db.project_dir(pid).mkdir(parents=True, exist_ok=True)
    return pid


def use(pid, name, **args):
    """A tool call the way a run makes it. -> (went well, text)"""
    try:
        args = registry.validate(name, args, tools.SCHEMAS)
        args.pop("__ignored__", None)
        return True, tools.execute(pid, 1, name, args)
    except (tools.ToolError, ValueError) as e:
        return False, str(e)


def sandboxed(pid, name, **args):
    """The same for a tool of the sealed-off container, run right here."""
    job = Path(tempfile.mkdtemp(dir="/jobs"))
    out, work = job / "out", job / "work"
    out.mkdir(), work.mkdir()
    args = {**args, "_platform": creator.platform(pid), "_uploads": [f["name"] for f in creator.added(pid)]}
    try:
        r = True, tools_impl.IMPL[name](pid, args, out, work)
    except tools_impl.ToolError as e:
        r = False, str(e)
    shutil.copytree(out, db.project_dir(pid), dirs_exist_ok=True)
    shutil.rmtree(job, ignore_errors=True)
    return *r, not job.exists()


def upload(pid, name, data: bytes):
    (db.project_dir(pid) / name).write_bytes(data)
    db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,?,?)", pid, name, len(data), "", time.time())


def files(pid):
    return sorted(p.relative_to(creator.app_dir(pid)).as_posix() for p in creator.app_dir(pid).rglob("*") if p.is_file())


def test_files():
    pid = project()
    out = creator.app_dir(pid)
    ok, t = use(pid, "write_file", path="pkg/__init__.py", content="")
    check("an empty file can be written", ok and (out / "pkg/__init__.py").is_file(), t)
    code = "def a():\n    x = 1   \n    return x\n\n\ndef b():\n    x = 1\n    return x\n"
    use(pid, "write_file", path="m.py", content=code)
    ok, t = use(pid, "edit_file", path="m.py", old="return x", new="return y")
    check("text that is there twice: says on which lines", not ok and "lines 3, 8" in t and "all=true" in t, t)
    ok, t = use(pid, "edit_file", path="m.py", old="return x", new="return y", all=True)
    check("all=true replaces every one", ok and "2 places" in t and (out / "m.py").read_text().count("return y") == 2, t)
    ok, t = use(pid, "edit_file", path="m.py", old="def a():\n    x = 1\n    return y", new="def a():\n    return 1")
    check("spaces at the end of a line don't matter", ok and (out / "m.py").read_text().startswith("def a():\n    return 1\n"), t)
    ok, t = use(pid, "edit_file", path="m.py", old="    5  def b():\n    6      x = 1", new="    5  def b():\n    6      x = 2")
    check("text copied with line numbers works", ok and "x = 2" in (out / "m.py").read_text(), t)
    ok, t = use(pid, "edit_file", path="m.py", old="def b(q):\n    x = 2", new="z")
    check("nothing matched: shows the closest lines", not ok and "def b():" in t and "closest" in t, t)
    ok, t = use(pid, "edit_file", path="m.py", old="    x = 2\n", new="")
    check("an empty new takes text out", ok and "x = 2" not in (out / "m.py").read_text(), t)
    ok, t = use(pid, "edit_file", path="m.py", old="", new="z")
    check("an empty old is refused", not ok, t)
    check("rename", use(pid, "manage_file", action="rename", path="m.py", to="lib/core.py")[0] and "lib/core.py" in files(pid) and "m.py" not in files(pid))
    use(pid, "write_file", path="n.py", content="1")
    ok, t = use(pid, "manage_file", action="rename", path="n.py", to="lib/core.py")
    check("rename never writes over a file", not ok and "already" in t, t)
    check("rename into a folder that is there", use(pid, "manage_file", action="rename", path="n.py", to="lib")[0] and "lib/n.py" in files(pid), files(pid))
    ok, t = use(pid, "manage_file", action="delete", path="lib")
    check("delete a folder", ok and "2 files" in t and files(pid) == ["pkg/__init__.py"], t)
    upload(pid, "logo.png", b"\x89PNG")
    check("copy a file the user added into the app", use(pid, "manage_file", action="copy", path="logo.png", to="img/logo.png")[0] and "img/logo.png" in files(pid))
    for bad in ("../../other", "/etc/passwd", "logo.png", "../logo.png", ".", ""):
        ok, t = use(pid, "manage_file", action="delete", path=bad)
        check(f"deleting '{bad}' is refused", not ok and (db.project_dir(pid) / "logo.png").is_file() and out.is_dir(), t)
    ok, t = use(pid, "manage_file", action="copy", path="logo.png", to="../../x.png")
    check("copying out of the app folder is refused", not ok, t)
    text = creator.prompt(pid, "x", "", "")
    check("the model is told about files the user added", "logo.png (4 bytes)" in text and "../uploads/" in text)
    r = project(rebuild=1)
    upload(r, "old.py", b"secret = 1\n")
    creator.app_dir(r).joinpath("SPEC.md").write_text("spec")
    creator.begin(r)
    check("clean room: the original stays closed while building", not use(r, "read_file", path="old.py")[0] and use(r, "read_file", path="SPEC.md")[0])
    check("clean room: it can't be copied in either", not use(r, "manage_file", action="copy", path="old.py", to="new.py")[0] and "old.py" not in creator.prompt(r, "x", "", ""))
    creator.STAGE.clear()


def test_calls():
    pid = project("re", None)
    registry.start(9, pid, "x", tools.SCHEMAS)
    for i, (n, a) in enumerate([("strings", {"path": "fw.bin"}), ("strings", {"path": "out/a.bin"}), ("search", {"pattern": "x"})], 1):
        registry.remember(9, n, a, i, True)
    check("the same look again is caught", registry.seen(9, "strings", {"path": "out/a.bin"}) == 2)
    registry.remember(9, "write_file", {"path": "a.bin", "content": ""}, 4, True)
    check("after a file changed, looking again is fine", registry.seen(9, "strings", {"path": "out/a.bin"}) is None and registry.seen(9, "search", {"pattern": "x"}) is None)
    check("what the user added never changes", registry.seen(9, "strings", {"path": "fw.bin"}) == 1)
    registry.finish(9)
    app = project()
    registry.start(10, app, "x", tools.SCHEMAS)
    have = registry.RUN_TOOLS[10]
    check("an app run has its tools", {"manage_file", "app_test", "read_file"} <= have and "browser_test" not in have, have)
    for n in ("strings", "disk"):
        said = registry.load_for(10, n, tools.SCHEMAS)
        check(f"{n} can be loaded in an app run", n in registry.RUN_TOOLS[10], said)
    registry.finish(10)
    db.ex("INSERT INTO hw_allowed(project_id,device,label,kind) VALUES(?,?,?,?)", app, "b/serial/1", "Port", "serial")
    registry.start(11, app, "x", tools.SCHEMAS)
    check("an app project can use the hardware it was given", "hw_write" in registry.RUN_TOOLS[11])
    registry.finish(11)
    long_ = "\n".join(f"line {i}" for i in range(4000))
    t = tools.shown("app_test", long_, 5)
    check("long test results keep their end", len(t) < 12300 and t.endswith("line 3999") and t.startswith("line 0") and "get_output(step_id=5" in t, t[-80:])
    check("a whole page of get_output is shown", tools.shown("get_output", "x" * tools.MODEL_CAP + "\n[... more]", 5).endswith("[... more]"))
    t = tools.shown("strings", long_, 6)
    check("other results are cut as before", t.startswith("line 0") and len(t) < 6200 and "offset=6000" in t)


def zipped(entries: dict, link=None) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for n, c in entries.items():
            z.writestr(n, c)
        if link:
            i = zipfile.ZipInfo(link)
            i.external_attr = 0o120777 << 16
            z.writestr(i, "/etc/passwd")
    return b.getvalue()


def bring(pid, name, data):
    p = db.project_dir(pid) / ".up"
    p.write_bytes(data)
    try:
        return creator.bring_in(pid, name, p)
    except creator.AppError as e:
        return str(e)
    finally:
        p.unlink(missing_ok=True)


def test_own_code():
    pid = project(source=1)
    n = bring(pid, "mine.zip", zipped({"proj/main.py": "print(1)\n", "proj/lib/a.py": "A = 1\n", "proj/node_modules/x/y.js": "1", "proj/.git/config": "x", "__MACOSX/z": "1"}, "proj/link"))
    check("a zip becomes the app, without its outer folder and clutter", n == 2 and files(pid) == ["lib/a.py", "main.py"], (n, files(pid)))
    v = creator.snapshot(pid, None, "The code you brought")
    text = creator.prompt(pid, "x", "", "")
    check("the model knows it is existing code", v == 1 and "ALREADY EXISTED" in text and "main.py" in text)
    for name, data in {"bad.zip": zipped({"../../evil.py": "1", "/abs.py": "1", "C:/x.py": "1", "a/../../b.py": "1"}), "junk.zip": b"PK\x03\x04 nothing", "junk.tar.gz": b"\x1f\x8b no"}.items():
        n = bring(pid, name, data)
        check(f"{name} is refused and the app stays", isinstance(n, str) and files(pid) == ["lib/a.py", "main.py"] and not (db.DATA / "evil.py").exists(), n)
    cap, creator.SRC_CAP = creator.SRC_CAP, 1 << 20
    n = bring(pid, "bomb.zip", zipped({"a.txt": "0" * (3 << 20)}))
    creator.SRC_CAP = cap
    check("a zip that unpacks to too much is refused", "too much" in str(n) and len(files(pid)) == 2, n)
    n = bring(pid, "main.py", b"print(2)\n")
    v = creator.snapshot(pid, None, "Your own changes")
    c = creator.changes(pid, v)
    check("a single file goes next to the rest", n == 1 and v == 2 and [(x["path"], x["what"], x["plus"], x["minus"]) for x in c] == [("main.py", "changed", 1, 1)] and "+print(2)" in c[0]["diff"], c)
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for name, data, mode in (("./run.sh", b"#!/bin/sh\n", 0o755), ("./img.bin", b"\0\1", 0o644)):
            i = tarfile.TarInfo(name)
            i.size, i.mode = len(data), mode
            t.addfile(i, io.BytesIO(data))
    n = bring(pid, "new.tar.gz", b.getvalue())
    v = creator.begin(pid) and creator.versions(pid)[0]
    c = creator.changes(pid, v["n"])
    check("a run starts from a saved version of what was put in", n == 2 and v["n"] == 3 and {(x["path"], x["what"]) for x in c} == {("run.sh", "added"), ("img.bin", "added"), ("main.py", "removed"), ("lib/a.py", "removed")}, (n, v, c))
    check("programs stay programs", (creator.app_dir(pid) / "run.sh").stat().st_mode & 0o111)
    creator.restore(pid, 1)
    check("every version can be restored", files(pid) == ["lib/a.py", "main.py"])
    for i, (asked, said) in enumerate((("Add a menu.\nNo dark mode, please.", "**The app has a menu now.**\n\nMore."), ("Make it blue", ""))):
        rid = db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,status,created) VALUES(?,?,'m',1,'done',0)", pid, asked)
        (creator.app_dir(pid) / "main.py").write_text(f"print({i + 10})\n")
        creator.snapshot(pid, rid, creator.summary(said, asked))
    text = creator.prompt(pid, "x", "", "")
    check("the model knows what was asked for before, not only what it did", 'asked: "Add a menu. No dark mode, please." Result: The app has a menu now.' in text and ": Request: Make it blue" in text
          and "v1: The code you brought" in text, text[text.index("Change history"):][:600])
    check("no temporary folders are left", not [p for p in db.project_dir(pid).iterdir() if p.name.startswith(".")])
    creator.STAGE.clear()


def tgz(entries: dict) -> bytes:
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for n, c in entries.items():
            i = tarfile.TarInfo(n)
            i.size = len(c)
            t.addfile(i, io.BytesIO(c.encode()))
    return b.getvalue()


def test_js():
    pkgs = {"tinychart": tgz({"package/package.json": "{}", "package/LICENSE": "MIT", "package/dist/tinychart.umd.js": "(function(g,f){typeof exports==='object'?f(exports):f(g.TinyChart={})})(this,function(e){e.draw=()=>42})",
                              "package/dist/tinychart.esm.js": "const d=()=>42;export{d as draw};", "package/lib/node.js": "const f=require('fs');module.exports=f", "package/dist/tinychart.css": ".c{}",
                              "package/../../../evil.js": "1", "package/src/a.ts": "x"}), "@tiny/lib": tgz({"package/index.js": "window.T=1"}), "broken": tgz({"package/index.js": "1"})}

    class Npm(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            import urllib.parse
            path = urllib.parse.unquote(self.path)[1:]
            name = next((n for n in pkgs if path.startswith(n + "/")), None)
            if not name:
                return self.send_error(404)
            data = pkgs[name] if path.endswith(".tgz") else json.dumps({"name": name, "version": "1.2.3", "license": "MIT", "jsdelivr": "./dist/tinychart.umd.js", "main": "lib/node.js", "dist": {
                "tarball": f"http://127.0.0.1:4873/{name}/-/x.tgz", "integrity": "sha512-" + base64.b64encode(hashlib.sha512(pkgs[name] if name != "broken" else b"x").digest()).decode()}}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 4873), Npm)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    pid = project(platform="web")
    ok, t = use(pid, "deps_fetch", packages=["tinychart@1.2.3", "@tiny/lib"])
    lines = t.splitlines()
    check("a web library is fetched", ok and "tinychart 1.2.3 (licence: MIT)" in t and "@tiny/lib 1.2.3" in t, t)
    check("the file for a page comes first", len(lines) > 1 and "tinychart.umd.js" in lines[1] and "plain script" in lines[1] and "(1 KB, ES module)" in t and "for Node.js" in t, t)
    check("nothing lands outside its folder", not list(db.DATA.rglob("evil.js")) and not list(db.DATA.rglob("*.ts")))
    check("it can be copied into the app", use(pid, "manage_file", action="copy", path="deps/js/tinychart@1.2.3/dist/tinychart.umd.js", to="vendor/tinychart.js")[0])
    check("the model sees what is there", "deps/js/tinychart@1.2.3" in creator.prompt(pid, "x", "", "") and "deps/js/@tiny/lib@1.2.3" in creator.prompt(pid, "x", "", ""))
    ok, t = use(pid, "deps_fetch", packages=["broken"], kind="js")
    check("a wrong checksum is refused", not ok and "checksum" in t and not (db.project_dir(pid) / "deps/js/broken@1.2.3").exists(), t)
    for bad in ("nosuch", "../x", "https://evil/x", "a b"):
        ok, t = use(pid, "deps_fetch", packages=[bad], kind="js")
        check(f"'{bad}' is refused", not ok, t)
    srv.shutdown()
    use(pid, "write_file", path="index.html", content="<!doctype html><meta name=viewport content='width=device-width'><title>t</title><script src='vendor/tinychart.js'></script><p id=o></p><script>o.textContent=TinyChart.draw()</script>")
    ok, t, _ = sandboxed(pid, "browser_test", path="out/index.html", script="return document.querySelector('#o').textContent")
    check("a page can use it", ok and '"42"' in t and "errors: none" in t, t)


def test_go():
    root = Path("/tmp/goproxy/example.com/hello/@v")
    root.mkdir(parents=True, exist_ok=True)
    mod = "module example.com/hello\n\ngo 1.22\n"
    (root / "v1.0.0.mod").write_text(mod)
    (root / "v1.0.0.info").write_text('{"Version":"v1.0.0","Time":"2024-01-01T00:00:00Z"}')
    (root / "list").write_text("v1.0.0\n")
    with zipfile.ZipFile(root / "v1.0.0.zip", "w") as z:
        z.writestr("example.com/hello@v1.0.0/go.mod", mod)
        z.writestr("example.com/hello@v1.0.0/hello.go", 'package hello\n\nfunc Say() string { return "hello from a module" }\n')
    pid = project()
    ok, t = use(pid, "deps_fetch", packages=["example.com/hello@v1.0.0"])
    check("a Go module is fetched and go.mod made", ok and "example.com/hello v1.0.0" in t and {"go.mod", "go.sum"} <= set(files(pid)), t)
    use(pid, "write_file", path="main.go", content='package main\n\nimport (\n\t"fmt"\n\n\t"example.com/hello"\n)\n\nfunc main() { fmt.Println(hello.Say()) }\n')
    ok, t, clean = sandboxed(pid, "app_test", command="go build -o dist/x . && dist/x")
    check("it builds offline", ok and "hello from a module" in t and "out/dist/x" in t, t)
    check("the scratch folder is gone again", clean)
    shutil.copy(creator.app_dir(pid) / "go.sum", "/tmp/go.sum")
    (creator.app_dir(pid) / "go.sum").unlink()
    ok, t, _ = sandboxed(pid, "app_test", command="go vet ./...")
    check("a missing go.sum is completed and kept", ok and "out/go.sum" in t and "go.sum" in files(pid), t)
    ok, t = use(pid, "deps_fetch", packages=["example.com/nothere@v9.9.9"], kind="go")
    check("a module that isn't there: a clear error, go.mod unchanged", not ok and "could not get" in t and "nothere" not in (creator.app_dir(pid) / "go.mod").read_text(), t)
    for bad in ("-x", "file:///etc", "a b", "nodots/x"):
        check(f"'{bad}' is refused", not use(pid, "deps_fetch", packages=[bad], kind="go")[0])
    t0 = time.time()
    ok, t, _ = sandboxed(pid, "app_test", command="GOOS=windows GOARCH=amd64 go build -o dist/x.exe . && wine64 dist/x.exe", timeout=400)
    print(f"     (Windows build and try: {time.time() - t0:.0f} s)")
    check("a Windows program can be built and tried", ok and "hello from a module" in t and "x.exe" in t, t)
    ok, t, _ = sandboxed(pid, "app_test", command="cmd() { wine64 dist/x.exe; }; mkdir -p dist; GOOS=windows go build -o dist/x.exe . && cmd")
    time.sleep(1)
    left = [s for p in Path("/proc").glob("[0-9]*/stat") if "wine" in (s := p.read_text()) and ") Z " not in s]
    check("the second time works too, and nothing is left running", ok and "hello from a module" in t and not left, (t, left))
    print(f"     (again: {time.time() - t0:.0f} s for both)")
    t0 = time.time()
    ok, t, _ = sandboxed(pid, "app_test", command="GOARCH=arm64 go build -o dist/x-arm64 . && qemu-aarch64 dist/x-arm64", timeout=400)
    print(f"     (ARM build and try: {time.time() - t0:.0f} s)")
    check("an ARM program can be built and tried", ok and "hello from a module" in t, t)


def test_pages():
    pid = project(platform="web")
    upload(pid, "data.csv", b"a,b\n1,2\n")
    ok, t, _ = sandboxed(pid, "app_test", command="cat ../uploads/data.csv") if use(pid, "write_file", path="index.html", content="""<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><title>Fine</title></head>
<body><button id="b" style="padding:14px 20px" onclick="localStorage.n=+(localStorage.n||0)+1;out.textContent='count '+localStorage.n">Add</button><p id="out">nothing yet</p></body></html>""")[0] else (0, "", 0)
    check("tests can use the files the user added", ok and "1,2" in t, t)
    ok, t, _ = sandboxed(pid, "browser_test", path="index.html", size="both", script="b.click(); return out.textContent")
    pics = sorted((db.project_dir(pid) / "screens").glob("*.png"))
    check("both sizes, both pictures", ok and "== desktop (1280 px wide)" in t and "== phone (390 px wide)" in t and t.count('script result: "count') == 2 and t.count("fits the screen") == 2 and len(pics) == 2 and t.count("[image: screens/") == 2, t)
    check("the picture has the page in it", bool(pics) and pics[0].read_bytes()[:4] == b"\x89PNG" and pics[0].stat().st_size > 3000)
    import pages
    rid = db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,status,created) VALUES(?,'x','m',1,'done',0)", pid)
    for text in (t, "== desktop (1280 px wide)\nno picture this time"):
        db.ex("INSERT INTO steps(run_id,kind,tool,content,created) VALUES(?,'tool_result','browser_test',?,0)", rid, text)
    seen = pages.looks(pid)
    pics[0].unlink()
    check("the pictures of the last test, for the app's own page", [x.split("-")[-1] for x in seen] == ["desktop.png", "phone.png"] and len(pages.looks(pid)) == 1 and pages.looks(project(platform="server")) == [], seen)
    use(pid, "write_file", path="bad.html", content="""<!doctype html><title>Bad</title><script>alert('hi')</script><table class="wide"><tr><td style="min-width:1700px">x</td></tr></table><button id="tiny" style="width:12px;height:12px;padding:0"></button>
<script>const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['a;b\\n1;2']));a.download='export.csv';document.body.append(a);a.click();fetch('https://example.org/x').catch(()=>{});nothere()</script>""")
    ok, t, _ = sandboxed(pid, "browser_test", path="out/bad.html", size="both")
    check("says what is wrong with a page", ok and "nothere is not defined" in t and "wider than the screen" in t and "table.wide" in t and "blocked network requests" in t and "alert: hi" in t and "export.csv (7 bytes)" in t, t)
    check("and what is wrong on a phone", "no <meta name=viewport" in t, t[-600:])
    use(pid, "write_file", path="phone.html", content="<!doctype html><meta name=viewport content='width=device-width'><title>P</title><button id='tiny' style='width:12px;height:12px;padding:0'></button>")
    ok, t, _ = sandboxed(pid, "browser_test", path="phone.html", size="phone")
    check("too small to tap", ok and "too small to tap: button#tiny (12x12 px)" in t, t)
    ok, t, _ = sandboxed(pid, "browser_test", path="style.css")
    check("something that is no page: a clear error", not ok, t)


def test_servers():
    pid = project(platform="server")
    use(pid, "write_file", path="server.py", content="""import http.server, os, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/die': os._exit(3)
        body = b'<!doctype html><meta name=viewport content="width=device-width"><title>Srv</title><p id=p>...</p><script type=module>p.textContent = await (await fetch("/api")).text()</script>' if self.path == '/' else b'from the server'
        self.send_response(200); self.send_header('Content-Type', 'text/html' if self.path == '/' else 'text/plain'); self.end_headers(); self.wfile.write(body)
http.server.ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', 8000))), H).serve_forever()
""")
    ok, t, _ = sandboxed(pid, "browser_test", path="http://127.0.0.1:8123/", start="python3 server.py", script="return p.textContent")
    check("an app with its own server", ok and '"from the server"' in t and "GET /api" in t and "still running" in t, t)
    ok, t, _ = sandboxed(pid, "browser_test", path="/", start="python3 server.py", script="await fetch('/die').catch(()=>{}); return 1")
    check("says when the server stopped by itself", ok and "STOPPED BY ITSELF, exit code 3" in t, t)
    ok, t, _ = sandboxed(pid, "browser_test", path="http://127.0.0.1:8000/", start="python3 -c 'print(1/0)'")
    check("a server that doesn't start: shows why", not ok and "ZeroDivisionError" in t and "exit code 1" in t, t)
    ok, t, _ = sandboxed(pid, "browser_test", path="out/server.py", start="python3 server.py", script="return p.textContent")
    ok2, t2, _ = sandboxed(pid, "browser_test", path="api", start="python3 server.py")
    check("the program's file instead of an address: its front page", ok and "(opened http://127.0.0.1:8000/)" in t and '"from the server"' in t and ok2 and "(opened http://127.0.0.1:8000/api)" in t2, (t, t2))
    ok, t, _ = sandboxed(pid, "browser_test", path="http://example.org/", start="python3 server.py")
    check("only the app itself can be opened", not ok, t)
    left = [p for p in Path("/proc").glob("[0-9]*/cmdline") if b"server.py" in p.read_bytes()]
    check("no server is left running", not left, left)
    registry.start(12, pid, "x", tools.SCHEMAS)
    check("a server app gets the page tester", "browser_test" in registry.RUN_TOOLS[12] and "SERVER APP" in creator.prompt(pid, "x", "", ""))
    registry.finish(12)


def test_agent():
    call = lambda n, **a: {"function": {"name": n, "arguments": a}}
    stats = {"ctx_used": 100, "num_ctx": 32768, "gen_tokens": 5}
    seen = []

    def run(kind, turns, ctx=lambda i: 100):
        pid = project(kind, "cli" if kind == "app" else None)
        rid = db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,status,created) VALUES(?,?,?,?,?,?)", pid, "Do it", "m", 32768, "queued", time.time())
        seen.clear()

        async def turn(run_id, model, num_ctx, messages, use_tools):
            i = len(seen)
            seen.append((use_tools, json.loads(json.dumps(messages))))
            agent.live(run_id, ctx_used=ctx(i))
            r = turns(i, use_tools)
            return {"thinking": "", "content": r if isinstance(r, str) else "", "tool_calls": [] if isinstance(r, str) else [r], "stats": {**stats, "ctx_used": ctx(i)}}

        async def nothing(*a, **k):
            return None
        agent.chat_turn, agent.ensure_loaded, agent.has_vision, agent.reflect = turn, nothing, nothing, nothing
        asyncio.run(agent.run_agent(rid))
        return pid, db.one("SELECT * FROM runs WHERE id=?", rid), [s["content"] for s in db.q("SELECT content FROM steps WHERE run_id=? AND kind='status'", rid)]
    n = iter(range(1000))
    pid, r, st = run("app", lambda i, t: call("write_file", path=f"f{next(n)}.txt", content="x") if i < 8 else "All done, it works now.")
    check("still asks for a tool on its last turn: gets one more for the answer", r["status"] == "done" and r["answer"] == "All done, it works now." and len(seen) == 9 and seen[7][0] is False, (r["status"], r["error"], len(seen)))
    check("the tool it asked for then isn't run", len(files(pid)) == 7 and any("No steps are left" in s for s in st), (files(pid), st))
    check("an app run is asked to finish in its own words", any("every file is saved" in m["content"] for m in seen[-1][1]) and not any("record_finding" in m["content"] for m in seen[-1][1]))
    pid, r, st = run("app", lambda i, t: call("write_file", path=f"f{next(n)}.txt", content="x"))
    check("never answers: stops as before, and what it wrote is a version", r["status"] == "failed" and "8-turn limit" in r["error"] and len(creator.versions(pid)) == 1, (r["status"], r["error"]))
    pid, r, st = run("re", lambda i, t: call("list_files") if i < 5 else "Nothing here.")
    check("other projects keep their own limit", r["status"] == "done" and len(seen) == 6 and seen[5][0] is False, (r["status"], len(seen)))
    # the next question: it knows the ones before
    ask = lambda pid, prompt, answer=None, status="done": db.ex("INSERT INTO runs(project_id,prompt,answer,model,num_ctx,status,created) VALUES(?,?,?,?,?,?,?)", pid, prompt, answer, "m", 32768, status, time.time())
    pid = project("re")
    first = agent.system_prompt(pid, "What is it?")
    check("a first question: nothing about earlier ones", "asked before" not in first)
    ask(pid, "What is it?", "A pump.\n\nIt has two valves.")
    ask(pid, "Which one opens first?", status="cancelled")
    ask(pid, "And now?", status="running")
    t = agent.system_prompt(pid, "Explain it simpler")
    check("a follow-up knows what was asked and answered", "The user: What is it?\nYou: A pump. It has two valves.\nThe user: Which one opens first?\nYou: (stopped before an answer)\n\n" in t and "And now?" not in t, t[-1500:])
    check("... the same question once more is a fresh start", "A pump." not in agent.system_prompt(pid, "what is  it?") and "Which one" in agent.system_prompt(pid, "what is  it?"))
    for i in range(5):
        ask(pid, f"Question {i} " + "why " * 400, f"Answer {i} " + "because " * 2000)
    more = len(agent.system_prompt(pid, "Next")) - len(first)
    t = agent.system_prompt(pid, "Next")
    check("... the last three, shortened", "Question 1" not in t and all(f"Question {i}" in t and f"Answer {i}" in t for i in (2, 3, 4)) and 4000 < more < 4700, more)
    pid = project("app", "cli")
    ask(pid, "Make a timer", "It counts down."), ask(pid, "Does it beep?", "No, it only prints.")
    t = agent.system_prompt(pid, "Then make it beep")
    check("an app: the last one, the others are in its versions", "The user: Does it beep?\nYou: No, it only prints." in t and "Make a timer" not in t, t[-900:])
    (db.project_dir(pid) / "old.exe").write_bytes(b"MZ")
    db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,?,?)", pid, "old.exe", 2, "", time.time())
    db.ex("UPDATE projects SET rebuild=1 WHERE id=?", pid)
    check("... a clean-room rebuild: no answer about the original gets through", creator.has_original(pid) and "only prints" not in agent.system_prompt(pid, "Then make it beep"))
    msgs = [{"role": "system", "content": "s" * 9000}, {"role": "user", "content": "q"}]
    for i in range(30):
        msgs += [{"role": "assistant", "content": "", "tool_calls": [call("strings")]}, {"role": "tool", "content": f"[step {i}]\n" + "y" * 5000}]
    k, freed = agent.make_room(msgs, 32768)
    check("older results are shortened, the newest stay", k == 22 and freed > 20000 and all(len(m["content"]) > 5000 for m in msgs[-16:] if m["role"] == "tool") and "get_output(step_id=3)" in msgs[9]["content"] and len(msgs[0]["content"]) == 9000, (k, freed, msgs[9]["content"][-80:]))
    check("nothing worth it: left alone", agent.make_room(msgs, 32768) == (0, 0))


TESTS = {"files": test_files, "calls": test_calls, "own": test_own_code, "js": test_js, "go": test_go, "pages": test_pages, "servers": test_servers, "agent": test_agent}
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
