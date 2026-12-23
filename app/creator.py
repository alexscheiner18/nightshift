"""Creator: projects where the model BUILDS an app instead of analysing one.

An app project (projects.kind = 'app') keeps its source in the project's out/ folder (the model writes it
with write_file/edit_file). Each request is a normal run with a builder prompt and builder tools:
- app_test (sandbox, no network): copy the app to a scratch folder, install its Python dependencies
  offline from the project's wheel cache, run a command (tests, a build, the program itself);
  anything it puts in dist/ is saved to out/dist/.
- deps_fetch (this container): download libraries, never running any of their code here: Python packages from
  PyPI (pre-built wheels only), Go modules from the Go module proxy, browser libraries from npm. The sandbox
  uses them later without network.
- read_file: read source text with line numbers.
After every run the app folder is saved as a version (only if something changed); a version can be
restored, and the app can be downloaded as a zip.

Platforms: command-line tools (Python or Go), web apps (static HTML/CSS/JS), apps for a server (a small web
server with a Dockerfile), Linux desktop apps (Python + GTK 4, driven on a virtual screen with app_gui) and
Android apps (Java, built to an APK without Gradle).

Starting from the user's own code (projects.source): what they bring (an archive or files) goes straight into
out/ and becomes a version; the runs then change that code.

Rebuilding an existing app (clean room): when the user uploads an app to an app project, the first run is a
SPEC run. It studies the original with the analysis tools (running it, decompiling) and writes only SPEC.md,
a description of what the app does, never its code. A BUILD run is then queued automatically; it writes
new code from SPEC.md alone, and the analysis tools are not available to it."""
import base64
import difflib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import httpx

import db

PLATFORMS = {
    "cli": "Command line",
    "web": "Web",
    "server": "Server",
    "desktop": "Linux desktop",
    "android": "Android",
}
SPEC = "SPEC.md"
STAGE: dict[int, str] = {}     # project id -> stage of its current run ("spec" | "build"); one run at a time
VERSIONS = db.DATA / "app_versions"
WHEEL_CAP = 400 << 20          # total size of a project's downloaded packages, per kind
GO_PROXY = os.environ.get("GO_PROXY", "https://proxy.golang.org")          # the real ones; tests put pretend ones here
NPM = os.environ.get("NPM_REGISTRY", "https://registry.npmjs.org").rstrip("/")
SNAP_SKIP = {"dist"}           # build output is not part of a version

db.ex("""CREATE TABLE IF NOT EXISTS app_versions(
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, n INTEGER NOT NULL, run_id INTEGER,
  summary TEXT NOT NULL, files INTEGER NOT NULL, digest TEXT NOT NULL, created REAL NOT NULL)""")
for _sql in ("ALTER TABLE projects ADD COLUMN kind TEXT NOT NULL DEFAULT 're'",
             "ALTER TABLE projects ADD COLUMN platform TEXT",
             "ALTER TABLE projects ADD COLUMN rebuild INTEGER NOT NULL DEFAULT 0",
             "ALTER TABLE projects ADD COLUMN source INTEGER NOT NULL DEFAULT 0"):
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


def added(pid: int) -> list[dict]:
    """Files the user added to work with (sample data, a logo). Not the original of a rebuild: that is off limits."""
    return [] if has_original(pid) else db.q("SELECT id, name, size FROM files WHERE project_id=? ORDER BY id", pid)


def begin(pid: int) -> str:
    """Called when a run starts: fix its stage for the whole run."""
    st = "spec" if has_original(pid) and not (app_dir(pid) / SPEC).is_file() else "build"
    STAGE[pid] = st
    if st == "build":       # whatever changed outside a run is a version of its own, so it can always be restored
        snapshot(pid, None, "Changes since the last version" if versions(pid) else "The code you brought")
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


def goes_on(pid: int) -> bool:
    """Does the build run follow the run that is ending? It does after a spec run that wrote its spec."""
    return STAGE.get(pid) == "spec" and (app_dir(pid) / SPEC).is_file()


def after_run(pid: int, run_id: int, status: str, request: str) -> int | None:
    """After a successful spec run, queue the build run. -> new run id."""
    on = goes_on(pid)
    STAGE.pop(pid, None)
    if status != "done" or not on:
        return None
    for s in db.q("SELECT content FROM steps WHERE run_id=? AND kind='said' ORDER BY id", run_id):
        request += f"\nWhile the spec was written, the user added: {s['content']}"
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


def changes(pid: int, n: int) -> list[dict]:
    """What version n changed against the one before it, file by file."""
    if not db.one("SELECT 1 x FROM app_versions WHERE project_id=? AND n=?", pid, n):
        raise AppError(f"no version {n}")
    last = db.one("SELECT max(n) n FROM app_versions WHERE project_id=? AND n<?", pid, n)["n"]
    new, old = VERSIONS / str(pid) / f"v{n}", VERSIONS / str(pid) / f"v{last or 0}"
    read = lambda d: {p.relative_to(d).as_posix(): p.read_bytes() for p in _files(d)} if d.is_dir() else {}
    a, b = read(old), read(new)
    out = []
    for f in sorted(a.keys() | b.keys()):
        x, y = a.get(f), b.get(f)
        if x == y:
            continue
        row = {"path": f, "what": "added" if x is None else "removed" if y is None else "changed", "plus": 0, "minus": 0, "diff": ""}
        if b"\0" not in (x or b"")[:4096] + (y or b"")[:4096] and max(len(x or b""), len(y or b"")) < 2 << 20:
            lines = list(difflib.unified_diff(*((t or b"").decode("utf-8", "replace").splitlines() for t in (x, y)), lineterm="", n=2))[2:]
            row.update(plus=sum(d[:1] == "+" for d in lines), minus=sum(d[:1] == "-" for d in lines),
                       diff="\n".join(d[:300] for d in lines[:400]) + ("\n..." if len(lines) > 400 else ""))
        out.append(row)
    return out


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


# ---------------------------------------------------------------- the user's own code

SRC_SKIP = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache", ".idea",
            ".gradle", "__MACOSX", ".DS_Store"}
SRC_CAP, SRC_FILES = 200 << 20, 5000


def _members(archive: Path):
    """The regular files of a zip or tar: (path parts, size, may be run, how to open it). Links are left out."""
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for x in z.infolist():
                mode = x.external_attr >> 16
                if not x.is_dir() and (mode & 0o170000) in (0, 0o100000):
                    yield x.filename.replace("\\", "/"), x.file_size, bool(mode & 0o111), lambda x=x: z.open(x)
    else:
        with tarfile.open(archive) as t:
            for x in t:
                if x.isfile():
                    yield x.name, x.size, bool(x.mode & 0o111), lambda x=x: t.extractfile(x)


def is_archive(name: str) -> bool:
    return bool(re.search(r"(?i)\.(zip|tar|tgz|tbz2|txz|tar\.(gz|bz2|xz|zst))$", name))


def bring_in(pid: int, name: str, path: Path) -> int:
    """The user's own code: an archive replaces the app, a single file is put next to what is there. -> files"""
    dst = app_dir(pid)
    if not is_archive(name):
        t = dst / name
        if t.is_dir():
            raise AppError(f"there is a folder named {name} in the app")
        shutil.move(path, t)
        return 1
    tmp = Path(tempfile.mkdtemp(prefix=".src-", dir=dst.parent))
    try:
        n = size = 0
        for rel, _, runs, open_ in _members(path):
            parts = PurePosixPath(rel).parts
            if not parts or rel.startswith("/") or ".." in parts or ":" in parts[0] or set(parts) & SRC_SKIP or not rel.isprintable():
                continue
            t = tmp.joinpath(*parts)
            t.parent.mkdir(parents=True, exist_ok=True)
            n += 1
            with open_() as src, open(t, "wb") as f:
                while part := src.read(1 << 20):       # count what really comes out: a header can lie about the size
                    size += len(part)
                    if size > SRC_CAP or n > SRC_FILES:
                        raise AppError(f"that is too much for one app (at most {SRC_FILES} files and {SRC_CAP >> 20} MB)")
                    f.write(part)
            if runs:
                t.chmod(0o755)
        top = list(tmp.iterdir())
        root = top[0] if len(top) == 1 and top[0].is_dir() else tmp      # one folder around everything: leave it out
        if not n:
            raise AppError(f"there are no usable files in {name}")
        snapshot(pid, None, "Before you put in your own code")
        shutil.rmtree(dst)
        shutil.move(root, dst)
        dst.chmod(0o755)
        return n
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, RuntimeError, NotImplementedError, OSError, zlib.error) as e:
        raise AppError(f"{name} could not be unpacked" + (": it has a password" if "password" in str(e) else f" ({type(e).__name__})"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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
    if is_app(pid) and has_original(pid) and stage(pid) == "build" and p.relative_to(base).parts[0] not in ("out", "deps", "web"):
        raise AppError(f"clean room: the original app's files stay closed while building. Work only from {SPEC}.")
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


def t_deps_fetch(pid, run_id, packages, kind=None, **_):
    if isinstance(packages, str):
        packages = re.split(r"[\s,]+", packages)
    specs = [str(s).strip() for s in (packages or []) if str(s).strip()]
    if not specs or len(specs) > 20:
        raise AppError("give 1 to 20 packages, e.g. ['rich==13.9.4', 'click']")
    if not kind:
        kind = "go" if all(re.match(r"[a-z0-9.-]+\.[a-z]{2,}/", s) for s in specs) else "js" if platform(pid) == "web" else "python"
    return {"python": _fetch_python, "go": _fetch_go, "js": _fetch_js}[kind](pid, specs)


def _tree_size(d: Path) -> int:
    return sum(p.stat().st_size for p in d.rglob("*") if p.is_file()) if d.is_dir() else 0


_GO_SPEC = re.compile(r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9-]+)+(/[A-Za-z0-9][A-Za-z0-9._~-]*)+(@[A-Za-z0-9][A-Za-z0-9.+_-]{0,100})?$")


def _fetch_go(pid: int, specs: list[str]) -> str:
    """Like 'go get' in the app folder, from the module proxy only (no git, nothing is built or run). What it downloads
    is kept laid out like a module proxy, which the offline sandbox reads as one."""
    bad = [s for s in specs if not _GO_SPEC.match(s)]
    if bad:
        raise AppError(f"not a Go module path: {bad} (e.g. 'github.com/spf13/cobra@v1.8.1')")
    app, store = app_dir(pid), db.project_dir(pid) / "deps" / "gomod"
    with tempfile.TemporaryDirectory(prefix="gomod-", ignore_cleanup_errors=True) as t:
        t = Path(t)
        m, quiet = t / "m", t / ".config/go/telemetry"
        m.mkdir()
        quiet.mkdir(parents=True)             # no usage counting: its helper would still write here while we clean up
        (quiet / "mode").write_text("off")
        env = {"PATH": "/usr/lib/go/bin:/usr/bin:/bin", "HOME": str(t), "GOPATH": str(t / "go"), "GOMODCACHE": str(t / "cache"),
               "GOCACHE": str(t / "build"), "GOPROXY": GO_PROXY, "GOVCS": "*:off", "GOTOOLCHAIN": "local",
               "GOFLAGS": "-mod=mod -modcacherw", "CGO_ENABLED": "0"}
        if not GO_PROXY.startswith("https://"):
            env["GOSUMDB"] = "off"

        def go(*args):
            try:
                return subprocess.run(["go", *args], cwd=m, env=env, capture_output=True, text=True, timeout=420)
            except subprocess.TimeoutExpired:
                raise AppError("the download took longer than 7 minutes; try fewer modules")
        made = not (app / "go.mod").is_file()
        if made:
            p = db.one("SELECT name FROM projects WHERE id=?", pid)
            go("mod", "init", re.sub(r"[^a-z0-9]+", "-", (p or {}).get("name", "").lower()).strip("-")[:40] or "app")
        else:
            for n in ("go.mod", "go.sum"):
                if (app / n).is_file():
                    shutil.copyfile(app / n, m / n)
        r = go("get", *specs)
        if r.returncode != 0:
            raise AppError(f"go could not get {specs}:\n{(r.stderr or r.stdout)[-1500:]}")
        go("mod", "download", "all")          # also what other packages of these modules need: later there is no network
        got = t / "cache" / "cache" / "download"
        size = _tree_size(got) + _tree_size(store)
        if size > WHEEL_CAP:
            raise AppError(f"the modules would use {size >> 20} MB (limit {WHEEL_CAP >> 20} MB); nothing kept")
        shutil.copytree(got, store, dirs_exist_ok=True, ignore=shutil.ignore_patterns("sumdb", "*.lock", "*.partial"))
        for v in store.rglob("@v"):           # the versions there are, for imports go has to look up by itself
            (v / "list").write_text("".join(f"{x.stem}\n" for x in sorted(v.glob("*.info"))))
        for n in ("go.mod", "go.sum"):
            if (m / n).is_file():
                shutil.copyfile(m / n, app / n)
        need = [" ".join(x.split()[:2]) for x in re.sub(r"(?s)^.*?\brequire\b", "", (m / "go.mod").read_text(), count=1).splitlines()
                if re.match(r"\s*\S+\.\S+/?\S* v\d", x)]
    return ("downloaded from the Go module proxy. " + ("Made go.mod for the app" if made else "Updated the app's go.mod") +
            " and go.sum; the versions in go.mod now:\n" + "\n".join(f"- {x}" for x in need[:40])
            + "\nImport them and build with app_test, which has them offline.")


_JS_SPEC = re.compile(r"^((?:@[a-z0-9][a-z0-9._-]{0,80}/)?[a-z0-9][a-z0-9._-]{0,100})(?:@([A-Za-z0-9][A-Za-z0-9.+_-]{0,60}))?$")
_JS_KEEP = {".js", ".mjs", ".css", ".wasm", ".woff2", ".woff", ".ttf", ".svg", ".png", ".gif"}


def _fetch_js(pid: int, specs: list[str]) -> str:
    """Browser libraries from the npm registry: checks the package's own checksum, keeps the files a page can use."""
    todo = [(_JS_SPEC.match(s), s) for s in specs]
    bad = [s for m, s in todo if not m]
    if bad:
        raise AppError(f"not an npm package: {bad} (a name with an exact version or tag, e.g. 'chart.js@4.4.4' or 'leaflet')")
    store, out = db.project_dir(pid) / "deps" / "js", []
    with httpx.Client(timeout=httpx.Timeout(60, connect=10), follow_redirects=False, trust_env=False) as c:
        for m, s in todo:
            name, want = m[1], m[2] or "latest"
            try:
                r = c.get(f"{NPM}/{quote(name, safe='@')}/{want}")
                if r.status_code == 404:
                    raise AppError(f"npm has no '{s}' (check the name; the version must be exact, e.g. 4.4.4)")
                r.raise_for_status()
                info = r.json()
                dist, version = info["dist"], str(info["version"])
                if not str(dist["tarball"]).startswith(NPM + "/") or not re.fullmatch(r"[A-Za-z0-9.+_-]{1,80}", version):
                    raise AppError(f"npm gave an unexpected answer for '{s}'")
                data = b""
                with c.stream("GET", dist["tarball"]) as t:
                    t.raise_for_status()
                    for part in t.iter_bytes():
                        data += part
                        if len(data) > 80 << 20:
                            raise AppError(f"'{s}' is bigger than 80 MB")
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
                raise AppError(f"could not get '{s}' from npm: {type(e).__name__}: {str(e)[:200]}")
            sums = [x[7:] for x in str(dist.get("integrity") or "").split() if x.startswith("sha512-")]
            fine = (base64.b64encode(hashlib.sha512(data).digest()).decode() in sums if sums
                    else hashlib.sha1(data).hexdigest() == dist.get("shasum"))
            if not fine:
                raise AppError(f"'{s}' does not match npm's checksum; nothing kept")
            dest = store / f"{name}@{version}"
            shutil.rmtree(dest, ignore_errors=True)
            n, size, left = 0, 0, WHEEL_CAP - _tree_size(store)
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                for x in tar:
                    parts = PurePosixPath(x.name).parts[1:]           # below its top folder, usually "package"
                    if not x.isfile() or not parts or ".." in parts or not (
                            PurePosixPath(x.name).suffix.lower() in _JS_KEEP or re.match(r"(?i)(licen[cs]e|readme|package\.json$)", parts[-1])):
                        continue
                    n, size = n + 1, size + x.size
                    if size > left or n > 20000:
                        shutil.rmtree(dest, ignore_errors=True)
                        raise AppError(f"'{s}' is too big (a project may keep {WHEEL_CAP >> 20} MB of libraries); nothing kept")
                    f = dest.joinpath(*parts)
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(tar.extractfile(x).read())
            out.append(_js_report(dest, f"deps/js/{name}@{version}", name, version, info, n, size))
    return "\n\n".join(out) + ("\n\nCopy the file you need into the app with manage_file (action copy, to 'vendor/<file>', its licence file too) "
                               "and load it with <script src> before your own script. Use a plain script: ES modules do not load "
                               "when the page is opened by double-click.")


def _js_kind(p: Path) -> str:
    t = p.read_text(errors="replace")
    ends = t[:4000] + "\n" + t[-4000:]
    if re.search(r"\bexport\s*(\{|\*|default\b|const\b|function\b|class\b)|^\s*import\s*[\w{*\"']", ends, re.M):
        return "ES module"
    if re.search(r"typeof (exports|define|module|globalThis|window|self)\b", t) or not re.search(r"\brequire\(|\bmodule\.exports\b|\bexports\.", t):
        return "plain script"
    return "for Node.js, not for a page"


def _js_report(dest: Path, at: str, name: str, version: str, info: dict, n: int, size: int) -> str:
    rel = lambda p: p.relative_to(dest).as_posix()
    known = [str(info.get(k)).removeprefix("./") for k in ("jsdelivr", "unpkg", "browser", "main") if isinstance(info.get(k), str)]
    js = sorted((p for p in dest.rglob("*") if p.suffix.lower() in (".js", ".mjs")), key=lambda p: (len(p.relative_to(dest).parts), rel(p)))
    first = [p for k in known for p in js if rel(p) in (k, k + ".js")]
    likely = [p for p in js if re.search(r"(?i)umd|iife|global|browser|standalone|bundle|\.min\.js$", rel(p))]
    show = [(p, _js_kind(p)) for p in list(dict.fromkeys(first + likely + js))[:40]]
    show = sorted(show, key=lambda x: x[1] != "plain script")[:12]
    css = sorted((p for p in dest.rglob("*.css")), key=lambda p: (len(p.relative_to(dest).parts), rel(p)))[:4]
    return (f"{name} {version} (licence: {info.get('license') or 'see its files'}), {n} files, {max(1, size >> 10)} KB, in {at}/\n"
            + "\n".join([f"- {at}/{rel(p)} ({max(1, p.stat().st_size >> 10)} KB, {k})" for p, k in show]
                        + [f"- {at}/{rel(p)} ({max(1, p.stat().st_size >> 10)} KB, styles)" for p in css]))


def _fetch_python(pid: int, specs: list[str]) -> str:
    """Python packages (and their dependencies) from PyPI as wheels."""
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
- Default to Python 3.14 (standard library first; argparse for options). Use Go when the user asks for it or a \
single file that just runs matters; then write go.mod yourself (module name, go 1.22) and build with app_test \
command 'go build -o dist/<name> .'.
- Third-party Python packages: deps_fetch them first, then list them pinned in requirements.txt. Go modules: \
deps_fetch with kind go (it updates go.mod); the standard library is enough for most tools.
- Always include tests (pytest in tests/, or 'go test') that run the real program on real inputs, and a \
README.md with install and usage examples.
- Entry point: main.py (or a package with __main__.py) for Python; main.go for Go.
- For Windows or an ARM device (a phone, a Pi) use Go, so the user gets one file that just runs: \
'GOOS=windows GOARCH=amd64 go build -o dist/<name>.exe .' (try it with 'wine64 dist/<name>.exe'), \
'GOARCH=arm64 go build -o dist/<name>-arm64 .' (try it with 'qemu-aarch64 dist/<name>-arm64'). For C on ARM: \
'aarch64-linux-gnu-gcc -static'.""",
    "web": """Platform: WEB APP that runs entirely in the browser (static files, no server).
- index.html at the top of the app folder; CSS and JS in separate files next to it (style.css, app.js) or \
inline. Plain modern JavaScript: no build step, no CDN links or other network access (the app must work \
offline), no external fonts.
- The user opens index.html by double-click, so no type="module" scripts and no fetch() of the app's own files \
(browsers block both there): load every script with a plain <script src>, put data into a .js file.
- A library only when it saves real work (charts, maps, 3D): deps_fetch with kind js, copy the file into vendor/.
- Make it work on a phone and a desktop. Keep data in localStorage if it should survive a reload.
- Include a self-test: a tests.html (or a ?selftest URL flag) that exercises the logic and prints PASS/FAIL, \
and test the real page with browser_test (path 'out/index.html'; use script to click things and read results). \
Before you finish, look at the pictures of both sizes (size 'both') and fix what looks wrong: cut-off or \
overlapping parts, unreadable text, sideways scrolling.
- README.md: what it does and how to use it.""",
    "server": """Platform: SERVER APP: a small web server with its own pages, for the user's own Linux server (Docker).
- Default to Python 3 with the standard library (http.server.ThreadingHTTPServer, sqlite3) in server.py; take Flask \
with waitress (deps_fetch, pinned in requirements.txt) when there are more than a few pages, or Go (net/http) when the \
user asks. Pages: plain HTML, CSS and JavaScript served by the app itself; nothing from a CDN.
- Settings come from environment variables: PORT (default 8000), DATA_DIR (default ./data; everything that must \
survive an update goes there, in SQLite or files). Listen on 0.0.0.0. Never write passwords or keys into the code.
- Treat every request as hostile: check input, SQL only with parameters, escape text in HTML, no paths from the \
request, limits on sizes, no debug mode. If it changes or deletes things, say in the README that it has no login \
unless the user asked for one.
- Handle SIGTERM (docker stop) and log each request on one line. Give it a /health page that answers 'ok'.
- Tests (tests/, pytest or go test) start the real server on a free port and talk to it. Then test the pages with \
browser_test: start 'python3 server.py', path 'http://127.0.0.1:8000/', and before you finish size 'both'; look at \
the pictures and fix what looks wrong.
- Deliver a small Dockerfile (python:3.14-slim or a two-step Go build, a user that is not root), a compose.yaml (port, \
a volume for DATA_DIR, restart: unless-stopped) and a README.md with 'docker compose up -d'. There is no Docker in \
the sandbox: keep the Dockerfile simple, read it twice, and say in your answer that the image was not built here.""",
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
    asked = {r["id"]: " ".join((r["title"] or r["prompt"]).split())[:240] for r in db.q("SELECT id, prompt, title FROM runs WHERE project_id=? AND talk IS NULL", pid)}
    hist_txt = "\n".join(f"- v{v['n']}: " + (f"asked: \"{asked[v['run_id']]}\" Result: " if v["run_id"] in asked and not v["summary"].startswith("Request: ") else "")
                         + v["summary"] for v in reversed(hist)) or "- (nothing built yet)"
    wheels = sorted(_pin(w.name) for w in wheels_dir(pid).glob("*.whl")) if wheels_dir(pid).is_dir() else []
    own = db.one("SELECT source FROM projects WHERE id=?", pid)
    own_txt = ("\nTHIS APP ALREADY EXISTED: the user brought its code (the first version is what they brought). Read it before "
               "you change anything. Keep its language, structure, style and file names, also where they differ from the "
               "platform notes above, and change only what the request needs. If it needs something the sandbox does not "
               "have, test what can be tested and say what you could not.\n" if own and own["source"] else "")
    deps = db.project_dir(pid) / "deps"
    libs = sorted(x.relative_to(deps / "js").as_posix() for x in (*(deps / "js").glob("[!@]*@*"), *(deps / "js").glob("@*/*@*")))
    ups = added(pid)
    ups_txt = ("Files the user added to work with:\n" + "\n".join(f"- {f['name']} ({f['size']} bytes)" for f in ups[:60])
               + "\nRead text ones with read_file. While app_test and app_gui run they are in ../uploads/, so test with them. "
                 "If the app itself needs one (a logo, default data), bring it in with manage_file (action copy).\n\n") if ups else ""
    return f"""You are a careful software engineer building an app for the user: '{p['name'] if p else 'app'}'.

{PLATFORM_RULES.get(plat, PLATFORM_RULES['cli'])}
{clean}{own_txt}
How you work:
1. Read what exists first (list_files, read_file) and the change history below; change only what the request \
needs and keep everything else working.
2. Plan briefly in your head, then write files with write_file (paths are inside the app folder, e.g. \
'main.py', 'tests/test_main.py', 'index.html'). Use edit_file for small changes to an existing file and \
manage_file to delete or rename one: leave nothing behind that the app no longer uses.
3. TEST for real with app_test (it copies the app to a scratch folder in an offline sandbox and runs your \
command there, e.g. 'python3 -m pytest -q', 'python3 main.py --help', 'go test ./...'; anything written to \
dist/ is kept). Web apps: browser_test on 'out/index.html'. Read failures carefully, fix, and test again.
4. It is NOT done until the tests pass and you have run the program/page the way the user would. Never \
claim something works that you did not run. Bound every loop in self-tests so they always finish.
5. Finish with a short answer about the whole request, not just your last fix: what you built or changed (files), \
how to run or use it, and the test results (counts). Its first sentence is shown as the headline. If something \
could not be done, say exactly what and why.

The sandbox has no network: only libraries fetched with deps_fetch can be used. Secrets, credentials or personal \
data never go into the code.

{web_txt}{ups_txt}App files now (in out/):
{chr(10).join(files) or '- (empty: start from scratch)'}

Change history (versions):
{hist_txt}

Libraries already downloaded for this app: {', '.join(wheels + ['deps/js/' + x for x in libs]) or 'none'}

{memory_block}""".rstrip()
