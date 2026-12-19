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

Phase 1 platforms: command-line tools (Python or Go) and web apps (static HTML/CSS/JS)."""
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
}
VERSIONS = db.DATA / "app_versions"
WHEEL_CAP = 400 << 20          # total size of a project's downloaded packages
SNAP_SKIP = {"dist"}           # build output is not part of a version

db.ex("""CREATE TABLE IF NOT EXISTS app_versions(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, n INTEGER NOT NULL, run_id INTEGER,
  summary TEXT NOT NULL, files INTEGER NOT NULL, digest TEXT NOT NULL, created REAL NOT NULL)""")
for _sql in ("ALTER TABLE projects ADD COLUMN kind TEXT NOT NULL DEFAULT 're'",
             "ALTER TABLE projects ADD COLUMN platform TEXT"):
    try:
        db.ex(_sql)
    except Exception:
        pass


class AppError(Exception):
    pass


def is_app(pid: int) -> bool:
    r = db.one("SELECT kind FROM projects WHERE id=?", pid)
    return bool(r and r["kind"] == "app")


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
}


def prompt(pid: int, task: str, web_txt: str, memory_block: str) -> str:
    p = db.one("SELECT name, platform FROM projects WHERE id=?", pid)
    plat = (p or {}).get("platform") or "cli"
    files = [f"- {x.relative_to(app_dir(pid)).as_posix()} ({x.stat().st_size} bytes)"
             for x in sorted(app_dir(pid).rglob("*")) if x.is_file()][:200]
    hist = versions(pid)[:8]
    hist_txt = "\n".join(f"- v{v['n']}: {v['summary']}" for v in reversed(hist)) or "- (nothing built yet)"
    wheels = sorted(_pin(w.name) for w in wheels_dir(pid).glob("*.whl")) if wheels_dir(pid).is_dir() else []
    return f"""You are a careful software engineer building an app for the user: '{p['name'] if p else 'app'}'.

{PLATFORM_RULES.get(plat, PLATFORM_RULES['cli'])}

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
