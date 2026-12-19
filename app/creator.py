"""Creator: projects where the model BUILDS an app instead of analysing one.

An app project (projects.kind = 'app') keeps its source in the project's out/ folder (the model writes it
with write_file/edit_file). Each request is a normal run with a builder prompt and builder tools:
- app_test (sandbox, no network): copy the app to a scratch folder, install its Python dependencies
  offline from the project's wheel cache, run a command (tests, a build, the program itself);
  anything it puts in dist/ is saved to out/dist/.
- deps_fetch (this container): download Python packages from PyPI as pre-built wheels only, so no
  package code runs while downloading; the sandbox installs them later without network.
- read_file: read source text with line numbers.
After every run the app folder is saved as a version (only if something changed); a version can be
restored, and the app can be downloaded as a zip.

Platforms: command-line tools (Python or Go), web apps (static HTML/CSS/JS), Linux desktop apps (Python +
GTK 4, driven on a virtual screen with app_gui) and Android apps (Java, built to an APK without Gradle).

Rebuilding an existing app (clean room): when the user uploads an app to an app project, the first run is a
SPEC run. It studies the original with the analysis tools (running it, decompiling) and writes only SPEC.md,
a description of what the app does, never its code. A BUILD run is then queued automatically; it writes
new code from SPEC.md alone, and the analysis tools are not available to it."""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import db

PLATFORMS = {
    "cli": "Command line",
    "web": "Web",
    "desktop": "Linux desktop",
    "android": "Android",
}
SPEC = "SPEC.md"
STAGE: dict[int, str] = {}     # project id -> stage of its current run ("spec" | "build"); one run at a time
VERSIONS = db.DATA / "app_versions"
WHEEL_CAP = 400 << 20          # total size of a project's downloaded packages
SNAP_SKIP = {"dist"}           # build output is not part of a version

db.ex("""CREATE TABLE IF NOT EXISTS app_versions(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, n INTEGER NOT NULL, run_id INTEGER,
  summary TEXT NOT NULL, files INTEGER NOT NULL, digest TEXT NOT NULL, created REAL NOT NULL)""")
for _sql in ("ALTER TABLE projects ADD COLUMN kind TEXT NOT NULL DEFAULT 're'",
             "ALTER TABLE projects ADD COLUMN platform TEXT",
             "ALTER TABLE projects ADD COLUMN rebuild INTEGER NOT NULL DEFAULT 0"):
    try:
        db.ex(_sql)
    except Exception:
        pass


class AppError(Exception):
    pass


def is_app(pid: int) -> bool:
    r = db.one("SELECT kind FROM projects WHERE id=?", pid)
    return bool(r and r["kind"] == "app")


def platform(pid: int) -> str:
    r = db.one("SELECT platform FROM projects WHERE id=?", pid)
    return (r or {}).get("platform") or "cli"


def has_original(pid: int) -> bool:
    """A rebuild project (the user chose 'rebuild an existing app') whose uploads are the original app."""
    r = db.one("SELECT rebuild FROM projects WHERE id=?", pid)
    return bool(r and r["rebuild"] and db.one("SELECT 1 x FROM files WHERE project_id=? LIMIT 1", pid))


def begin(pid: int) -> str:
    """Called when a run starts: fix its stage for the whole run."""
    st = "spec" if has_original(pid) and not (app_dir(pid) / SPEC).is_file() else "build"
    STAGE[pid] = st
    return st


def stage(pid: int) -> str:
    return STAGE.get(pid) or ("spec" if has_original(pid) and not (app_dir(pid) / SPEC).is_file() else "build")


def check_write(pid: int, rel: str):
    """In a spec run the only file that may be written is SPEC.md (no code from the original)."""
    if is_app(pid) and stage(pid) == "spec" and rel.strip("/").replace("out/", "", 1) != SPEC:
        raise AppError(f"this is the clean-room SPEC step: write only {SPEC} (a description of behaviour, no code). "
                       "The build step that follows writes the code.")


def check_tool(pid: int, name: str, analysis_tools: set):
    """In a build run of a rebuilt app, the original app is off limits (clean room)."""
    if is_app(pid) and has_original(pid) and stage(pid) == "build" and name in analysis_tools:
        raise AppError(f"clean room: {name} is not available while building. Work only from {SPEC}; if it is "
                       "missing something, say so in your answer (the user can run a new spec step).")


def after_run(pid: int, run_id: int, status: str, request: str) -> int | None:
    """After a successful spec run, queue the build run. -> new run id."""
    st = STAGE.pop(pid, None)
    if st != "spec" or status != "done" or not (app_dir(pid) / SPEC).is_file():
        return None
    p = db.one("SELECT model, num_ctx, num_gpu FROM projects WHERE id=?", pid)
    prompt = (f"Build the app described in {SPEC} (clean room: work only from the spec, not from the original app). "
              f"Stop as soon as tests for everything in the spec pass. The user's request was:\n{request}")
    return db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,num_gpu,status,created) VALUES(?,?,?,?,?,?,?)",
                 pid, prompt, p["model"], p["num_ctx"], p.get("num_gpu"), "queued", time.time())


def app_dir(pid: int) -> Path:
    d = db.project_dir(pid) / "out"
    d.mkdir(parents=True, exist_ok=True)
    return d


def wheels_dir(pid: int) -> Path:
    return db.project_dir(pid) / "deps" / "wheels"


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()
                  and not (set(p.relative_to(root).parts[:1]) & SNAP_SKIP))


def _digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in _files(root):
        h.update(p.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


# ---------------------------------------------------------------- versions

def summary(answer: str | None, request: str) -> str:
    """One line for the version list: the first real sentence of the answer, else the request."""
    for line in (answer or "").splitlines():
        t = re.sub(r"[*_`#>|]+", "", line).strip(" -:")
        if len(t.split()) >= 4:
            return t[:200]
    return "Request: " + " ".join(request.split())[:180]


def versions(pid: int) -> list[dict]:
    return db.q("SELECT n, run_id, summary, files, created FROM app_versions WHERE project_id=? ORDER BY n DESC", pid)


def snapshot(pid: int, run_id: int | None, summary: str) -> int | None:
    """Save the app folder as the next version if it changed. -> version number, or None if unchanged."""
    src = app_dir(pid)
    files = _files(src)
    if not files:
        return None
    dig = _digest(src)
    last = db.one("SELECT n, digest FROM app_versions WHERE project_id=? ORDER BY n DESC LIMIT 1", pid)
    if last and last["digest"] == dig:
        return None
    n = (last["n"] if last else 0) + 1
    dest = VERSIONS / str(pid) / f"v{n}"
    shutil.rmtree(dest, ignore_errors=True)
    for p in files:
        t = dest / p.relative_to(src)
        t.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, t)
    db.ex("INSERT INTO app_versions(project_id,n,run_id,summary,files,digest,created) VALUES(?,?,?,?,?,?,?)",
          pid, n, run_id, " ".join(str(summary or "").split())[:300] or "(no summary)", len(files), dig, time.time())
    return n


def restore(pid: int, n: int) -> int | None:
    src = VERSIONS / str(pid) / f"v{n}"
    if not db.one("SELECT 1 AS x FROM app_versions WHERE project_id=? AND n=?", pid, n) or not src.is_dir():
        raise AppError(f"no version {n}")
    snapshot(pid, None, "before restoring v%d" % n)
    dst = app_dir(pid)
    for p in _files(dst):
        p.unlink()
    for d in sorted((x for x in dst.rglob("*") if x.is_dir()), reverse=True):
        if d.name not in SNAP_SKIP and not any(d.iterdir()):
            d.rmdir()
    shutil.copytree(src, dst, dirs_exist_ok=True)
    return snapshot(pid, None, f"restored v{n}")


def delete_project(pid: int):
    db.ex("DELETE FROM app_versions WHERE project_id=?", pid)
    shutil.rmtree(VERSIONS / str(pid), ignore_errors=True)


def zip_bytes(pid: int, name: str) -> bytes:
    root = app_dir(pid)
    buf = io.BytesIO()
    top = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or f"app-{pid}"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                z.write(p, f"{top}/{p.relative_to(root).as_posix()}")
    return buf.getvalue()


# ---------------------------------------------------------------- the model's local tools

def t_read_file(pid, run_id, path, offset=1, limit=400, **_):
    base = db.project_dir(pid).resolve()
    rel = str(path or "").strip().lstrip("/")
    p = (base / rel).resolve()
    if not p.is_file() and is_app(pid):
        p = (base / "out" / rel).resolve()
    if base not in p.parents or not p.is_file():
        raise AppError(f"no such file '{path}' (call list_files)")
    data = p.read_bytes()
    if b"\0" in data[:4096]:
        raise AppError("binary file: use hexdump or strings")
    lines = data.decode("utf-8", "replace").splitlines()
    try:
        start = max(1, int(offset or 1))
        n = max(1, min(1000, int(limit or 400)))
    except (TypeError, ValueError):
        start, n = 1, 400
    chunk = lines[start - 1:start - 1 + n]
    out = "\n".join(f"{i:5}  {l}" for i, l in enumerate(chunk, start))
    rest = len(lines) - (start - 1 + len(chunk))
    return (f"{p.relative_to(base).as_posix()} ({len(lines)} lines)\n{out}"
            + (f"\n[{rest} more lines: read_file offset={start + len(chunk)}]" if rest > 0 else ""))


_SPEC = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}(\[[A-Za-z0-9,._-]{1,80}\])?"
                   r"((==|>=|<=|~=|!=|<|>)[A-Za-z0-9.*+!_-]{1,40}(,(==|>=|<=|~=|!=|<|>)[A-Za-z0-9.*+!_-]{1,40}){0,3})?$")


def t_deps_fetch(pid, run_id, packages, **_):
    """Download Python packages (and their dependencies) from PyPI as wheels into the project cache."""
    if isinstance(packages, str):
        packages = re.split(r"[\s,]+", packages)
    specs = [str(s).strip() for s in (packages or []) if str(s).strip()]
    if not specs or len(specs) > 20:
        raise AppError("give 1 to 20 package specs, e.g. ['rich==13.9.4', 'click']")
    bad = [s for s in specs if not _SPEC.match(s)]
    if bad:
        raise AppError(f"not a plain PyPI package spec: {bad} (no URLs, paths or options)")
    dest = wheels_dir(pid)
    dest.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in dest.iterdir()}
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp", "PIP_CONFIG_FILE": os.devnull,
           "PIP_NO_CACHE_DIR": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    cmd = [sys.executable, "-m", "pip", "download", "--isolated", "--no-input", "--progress-bar", "off",
           "--only-binary=:all:", "--index-url", "https://pypi.org/simple", "--dest", str(dest), "--", *specs]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=420, env=env)
    except subprocess.TimeoutExpired:
        raise AppError("download took longer than 7 minutes; try fewer packages")
    new = sorted(p.name for p in dest.iterdir() if p.name not in before)
    total = sum(p.stat().st_size for p in dest.iterdir())
    if total > WHEEL_CAP:
        for n in new:
            (dest / n).unlink(missing_ok=True)
        raise AppError(f"packages would use {total >> 20} MB (limit {WHEEL_CAP >> 20} MB); nothing kept")
    if r.returncode != 0:
        err = (r.stderr or r.stdout)[-1500:]
        hint = (" (no pre-built wheel exists for it: pick another package or a pure-Python one)"
                if "No matching distribution" in err or "only-binary" in err else "")
        raise AppError(f"pip could not get {specs}{hint}:\n{err}")
    have = sorted(p.name for p in dest.glob("*.whl"))
    pins = sorted({_pin(w) for w in have})
    (dest.parent / "requirements.lock").write_text("\n".join(pins) + "\n")
    return ("downloaded from PyPI (wheels only): " + (", ".join(new) if new else "nothing new (already cached)")
            + f"\nAvailable offline to app_test now ({len(have)} wheels, {total >> 20} MB). Pinned versions:\n"
            + "\n".join(pins) + "\nList what your app imports in requirements.txt (pinned, e.g. "
            "'rich==13.9.4'); app_test installs it from this cache.")


def _pin(wheel: str) -> str:
    parts = wheel[:-4].split("-")
    return f"{parts[0].replace('_', '-').lower()}=={parts[1]}" if len(parts) >= 2 else wheel


# ---------------------------------------------------------------- the builder prompt

PLATFORM_RULES = {
    "cli": """Platform: COMMAND-LINE TOOL for Linux.
- Default to Python 3.14 (standard library first; argparse for options). Use Go (standard library only) when the \
user asks for it or a single static binary matters; then write go.mod yourself (module name, go 1.22) and build \
with app_test command 'go build -o dist/<name> .'.
- Third-party Python packages: deps_fetch them first, then list them pinned in requirements.txt.
- Always include tests (pytest in tests/, or 'go test') that run the real program on real inputs, and a \
README.md with install and usage examples.
- Entry point: main.py (or a package with __main__.py) for Python; main.go for Go.""",
    "web": """Platform: WEB APP that runs entirely in the browser (static files, no server).
- index.html at the top of the app folder; CSS and JS in separate files next to it (style.css, app.js) or \
inline. Plain modern JavaScript: no frameworks, no build step, no CDN links or other network access \
(the app must work offline), no external fonts.
- Make it work on a phone and a desktop. Keep data in localStorage if it should survive a reload.
- Include a self-test: a tests.html (or a ?selftest URL flag) that exercises the logic and prints PASS/FAIL, \
and test the real page with browser_test (path 'out/index.html'; use script to click things and read results).
- README.md: what it does and how to use it.""",
    "desktop": """Platform: LINUX DESKTOP APP (a window with widgets) in Python 3 + GTK 4 (PyGObject).
- Use the SYSTEM Python: 'import gi; gi.require_version("Gtk", "4.0"); from gi.repository import Gtk, GLib'. Structure: a Gtk.Application with an application_id like 'io.rebench.<name>', a Gtk.ApplicationWindow with a clear title, and logic in a separate module (no GTK imports) so it can be unit-tested. Entry point main.py.
- Give every button a visible label and set a tooltip or accessible label on inputs (widget.update_property([Gtk.AccessibleProperty.LABEL], ["Input"])) so they can be found and tested.
- Test the logic with pytest (tests/), then test the REAL WINDOW with app_gui: start it ('python3 main.py'), fill inputs, click buttons, and check the results in the widget tree; look at the screenshot to check the layout. Third-party packages: deps_fetch (pure-Python wheels only; GTK itself is provided).
- Packaging: also build a .deb into dist/ with app_test: a folder dist/pkg with DEBIAN/control (Package, Version, Architecture: all, Depends: python3, python3-gi, gir1.2-gtk-4.0, Maintainer, Description), the app in /opt/<name>/, a launcher /usr/bin/<name> (sh script: exec python3 /opt/<name>/main.py "$@") and a /usr/share/applications/<name>.desktop file; then 'dpkg-deb --root-owner-group --build dist/pkg dist/<name>.deb' and remove dist/pkg. README.md: install with 'sudo apt install ./<name>.deb', or run 'python3 main.py'.""",
    "android": """Platform: ANDROID APP in Java (no Kotlin, no Gradle, no AndroidX or other libraries: only the Android framework, API level 26 to 36).
- Layout of the app folder: AndroidManifest.xml (package attribute set, e.g. io.rebench.<name>; one launcher activity with android:exported="true"), res/ (layout/*.xml, values/strings.xml, optional drawable/), src/<package path>/*.java. Put the logic in plain Java classes that do not import android.* so it can be tested on the desktop JVM.
- Build with app_test command 'apkbuild' (compiles resources with aapt2, Java with javac, dex with d8, signs with the project's debug key; result dist/app.apk, plus a report of the package name and permissions). Read compile errors carefully, fix, rebuild.
- Tests: plain Java test classes in tests/ with a main method that checks the logic and prints PASS/FAIL and exits non-zero on failure; run with 'javac -d /tmp/t src/<path>/Logic.java tests/LogicTest.java && java -cp /tmp/t LogicTest'.
- Ask only for the permissions the app needs. If the project has an Android phone on the hardware bridge, you may install and launch the APK with hw_write op apk_install (file 'out/dist/app.apk', package=<package name>); the user approves it on their side. It returns a screenshot and any crash log.
- README.md: what it does, how to install (adb install dist/app.apk, or copy the APK to the phone).""",
}

SPEC_PROMPT = """You are the ANALYST in a clean-room rebuild. The user uploaded an existing app and wants their own app that does the same job. Your only output is the file {spec}: a precise description of the app's BEHAVIOUR that another engineer will build from without ever seeing the original.

How you work:
1. Examine the original with the analysis tools: file_info, strings, run it with inputs (run/app tools), decompile where behaviour is unclear (decompile, decompile_managed). Observe, then confirm by running.
2. Write {spec} with write_file (path '{spec}'). Describe: purpose; every feature; inputs and outputs (command-line options, screens and their controls, file formats with field layouts, network protocol messages); exact output formats where compatibility matters (show a short example); error cases and messages; edge cases you tested; anything you could not determine (say so).
3. Do NOT copy code: no source, pseudo-code or decompiled listings, no copied functions, artwork, icons or long texts. Describe algorithms in words or as math (e.g. "CRC-32/IEEE over the payload"). Short UI labels and format constants are fine. Never include keys, passwords or personal data found in the original.
4. Finish with a short answer summarising the spec. Do not write any other file: the build step follows."""


def prompt(pid: int, task: str, web_txt: str, memory_block: str) -> str:
    p = db.one("SELECT name, platform FROM projects WHERE id=?", pid)
    plat = (p or {}).get("platform") or "cli"
    originals = db.q("SELECT name, size FROM files WHERE project_id=? ORDER BY id", pid)
    if stage(pid) == "spec":
        return (SPEC_PROMPT.format(spec=SPEC) + f"\n\nTarget platform of the new app: {PLATFORMS.get(plat, plat)}."
                f"\nThe original app (uploaded files):\n"
                + "\n".join(f"- {f['name']} ({f['size']} bytes)" for f in originals)
                + f"\n\n{web_txt}{memory_block}").rstrip()
    clean = (f"\nCLEAN ROOM: this app is a rebuild of an existing app. Build ONLY from {SPEC} (read it first with "
             f"read_file). The original app's files are not yours to inspect and the analysis tools are off.\n"
             f"KNOW WHEN TO STOP: the goal is the behaviour {SPEC} describes, including its examples. Write tests "
             f"for every feature and example in {SPEC}; once they pass and you have run the app the way the user "
             f"would, STOP and give your answer. Do not hunt for edge cases the spec does not mention (exotic "
             f"Unicode, locale quirks, large fuzz runs, differences between language runtimes): list any you "
             f"suspect under 'Possible differences' in your answer instead.\n"
             if has_original(pid) else "")
    files = [f"- {x.relative_to(app_dir(pid)).as_posix()} ({x.stat().st_size} bytes)"
             for x in sorted(app_dir(pid).rglob("*")) if x.is_file()][:200]
    hist = versions(pid)[:8]
    hist_txt = "\n".join(f"- v{v['n']}: {v['summary']}" for v in reversed(hist)) or "- (nothing built yet)"
    wheels = sorted(_pin(w.name) for w in wheels_dir(pid).glob("*.whl")) if wheels_dir(pid).is_dir() else []
    return f"""You are a careful software engineer building an app for the user: '{p['name'] if p else 'app'}'.

{PLATFORM_RULES.get(plat, PLATFORM_RULES['cli'])}
{clean}
How you work:
1. Read what exists first (list_files, read_file) and the change history below; change only what the request \
needs and keep everything else working.
2. Plan briefly in your head, then write files with write_file (paths are inside the app folder, e.g. \
'main.py', 'tests/test_main.py', 'index.html'). Use edit_file for small changes to an existing file.
3. TEST for real with app_test (it copies the app to a scratch folder in an offline sandbox and runs your \
command there, e.g. 'python3 -m pytest -q', 'python3 main.py --help', 'go test ./...'; anything written to \
dist/ is kept). Web apps: browser_test on 'out/index.html'. Read failures carefully, fix, and test again.
4. It is NOT done until the tests pass and you have run the program/page the way the user would. Never \
claim something works that you did not run. Bound every loop in self-tests so they always finish.
5. Finish with a short answer: what you built or changed (files), how to run or use it, and the test \
results (counts). If something could not be done, say exactly what and why.

The sandbox has no network: only packages fetched with deps_fetch (PyPI wheels) can be installed. Secrets, \
credentials or personal data never go into the code.

{web_txt}App files now (in out/):
{chr(10).join(files) or '- (empty: start from scratch)'}

Change history (versions):
{hist_txt}

Python packages already downloaded for this app: {', '.join(wheels) or 'none'}

{memory_block}""".rstrip()
