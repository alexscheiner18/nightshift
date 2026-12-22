"""Tools the user adds from the Tools page, without code or a rebuild.

Three kinds:
- pip:  a Python package. Wheels only, so nothing from the package runs while it is installed.
- apt:  an Ubuntu program. apt checks Ubuntu's signatures; the packages are only unpacked (no install scripts).
- file: a program the user uploads (an executable, a script, or a .zip/.tar archive of one).

Everything is kept in /data/addons/<id>, which the sandbox sees read-only. This container (which has network)
only downloads and unpacks; the programs themselves run only in the sandbox (tools_impl.t_addon), offline."""
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import db
import registry
import sandbox

ROOT = db.DATA / "addons"
CAP = 3 << 30            # largest single tool, unpacked
MAX_PROGRAMS = 60
WHEN = {"any": "added", "native": "native", "firmware": "firmware", "captures": "captures", "forensics": "forensics",
        "hardware": "hardware", "managed": "managed"}
_PIP = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}(\[[A-Za-z0-9,._-]{1,60}\])?(==[A-Za-z0-9.!+*-]{1,40})?$")
_APT = re.compile(r"^[a-z0-9][a-z0-9+.-]{1,80}$")
_BINS = ("usr/bin", "usr/sbin", "usr/games", "bin", "sbin", "usr/local/bin")
_NOT_TOOLS = {"scapy", "ipython", "jupyter"}   # their command is an interactive prompt: useful as imports only
_install_lock = threading.Lock()

db.ex("""CREATE TABLE IF NOT EXISTS addons(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, package TEXT NOT NULL, tool TEXT, about TEXT NOT NULL DEFAULT '',
  use_when TEXT NOT NULL DEFAULT 'any', status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', version TEXT,
  size INTEGER, spec TEXT NOT NULL DEFAULT '{}', enabled INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL)""")


class AddonError(Exception):
    pass


# ---------------------------------------------------------------- what the model sees

def rows() -> list[dict]:
    out = db.q("SELECT * FROM addons ORDER BY id")
    for r in out:
        r["spec"] = json.loads(r["spec"] or "{}")
    return out


def ready() -> list[dict]:
    return [r for r in rows() if r["status"] == "ready" and r["enabled"]]


def by_tool(name: str) -> dict | None:
    return next((r for r in rows() if r["tool"] == name and r["status"] == "ready"), None)


def site_dirs() -> list[str]:
    return [str(ROOT / str(r["id"])) for r in ready() if r["kind"] == "pip"]


def _schema(r: dict) -> dict:
    progs = list(r["spec"].get("programs", {}))
    props = {"args": {"type": "string", "description": "Command-line arguments, e.g. '--help' or '-v firmware.bin'. "
                      "File paths are relative to the project, as shown by list_files. Not a shell: no pipes or "
                      "redirects. To keep an output file, write it to {out}/name."},
             "timeout": {"type": "integer", "description": "seconds, up to 900 (default 120)"}}
    if len(progs) > 1:
        props["program"] = {"type": "string", "enum": progs, "description": f"which command (default {progs[0]})"}
    return {"type": "function", "function": {
        "name": r["tool"], "description": f"{r['about'].rstrip('. ')}. Runs the command-line program {progs[0]} "
        "offline (installed by the user). If unsure of its options, call it with args '--help' first.",
        "parameters": {"type": "object", "properties": props, "required": ["args"]}}}


def schemas(base: list[dict]) -> list[dict]:
    """The built-in tools plus the added ones; the python tool also names the added packages."""
    have = ready()
    out = list(base)
    libs = [f"{r['package']} (import {', '.join(r['spec']['modules'][:3])}): {r['about'][:120]}"
            for r in have if r["spec"].get("modules")]
    if libs:
        for i, s in enumerate(out):
            if s["function"]["name"] == "python":
                f = dict(s["function"])
                f["description"] += " The user also installed: " + "; ".join(libs) + "."
                out[i] = {**s, "function": f}
    return out + [_schema(r) for r in have if r["tool"]]


def sync():
    registry.set_added({r["tool"]: WHEN.get(r["use_when"], "added") for r in ready() if r["tool"]})


def call(pid: int, r: dict, args: dict) -> str:
    try:
        t = max(1, min(900, int(args.get("timeout") or 120)))
    except (TypeError, ValueError):
        t = 120
    return sandbox.call(pid, "addon", {**args, "timeout": t, "_addon": _job(r)}, t * 2 + 30)


def _job(r: dict) -> dict:
    return {"id": r["id"], "kind": r["kind"], "spec": r["spec"]}


def check(r: dict) -> dict:
    return json.loads(sandbox.call(0, "addon_check", {"_addon": _job(r)}, 900))


# ---------------------------------------------------------------- adding and removing

def validate(kind: str, package: str, when: str) -> str:
    package = (package or "").strip()
    if when not in WHEN:
        raise AddonError("unknown choice for when to use it")
    if kind == "pip":
        if not _PIP.match(package):
            raise AddonError("Give the package's name as on pypi.org, like numpy or numpy==2.3.1 (no links or options).")
    elif kind == "apt":
        package = package.lower()
        if not _APT.match(package) or package.endswith("-"):
            raise AddonError("Give the Ubuntu package's name, like ssdeep (no links or options).")
    elif kind != "file":
        raise AddonError("unknown kind of tool")
    if any(r["kind"] == kind and r["package"].lower() == package.lower() and r["status"] != "failed" for r in rows()):
        raise AddonError(f"{package} is already added.")
    return package


def add(kind: str, package: str, about: str, when: str, base_names: set, upload: Path | None = None) -> int:
    package = validate(kind, package, when)
    for r in rows():     # trying again replaces the failed attempt
        if r["kind"] == kind and r["package"].lower() == package.lower() and r["status"] == "failed":
            remove(r["id"])
    aid = db.ex("INSERT INTO addons(kind,package,about,use_when,status,detail,created) VALUES(?,?,?,?,?,?,?)",
                kind, package, " ".join((about or "").split())[:400], when, "installing", "Waiting to start", time.time())
    threading.Thread(target=_install, args=(aid, kind, package, base_names, upload), daemon=True).start()
    return aid


def remove(aid: int):
    db.ex("DELETE FROM addons WHERE id=?", aid)
    sync()
    shutil.rmtree(ROOT / str(aid), ignore_errors=True)


def startup():
    db.ex("UPDATE addons SET status='failed', detail='The server restarted while this was being added. Try again.' "
          "WHERE status='installing'")
    if ROOT.is_dir():    # folders of attempts that never finished
        keep = {str(r["id"]) for r in rows() if r["status"] == "ready"}
        for d in ROOT.iterdir():
            if d.name not in keep:
                shutil.rmtree(d, ignore_errors=True)
    sync()


def _say(aid: int, text: str):
    db.ex("UPDATE addons SET detail=? WHERE id=?", text, aid)


def _install(aid: int, kind: str, package: str, base_names: set, upload: Path | None):
    dest = ROOT / str(aid)
    try:
        with _install_lock:
            dest.mkdir(parents=True, exist_ok=True)
            got = {"pip": _pip, "apt": _apt, "file": _file}[kind](aid, package, dest, upload)
            size = _size(dest)
            if size > CAP:
                raise AddonError(f"It needs {size / 1e9:.1f} GB (the limit is {CAP / 1e9:.1f} GB).")
            spec = {"programs": got["programs"], "modules": got.get("modules", []), "data": got.get("data", False)}
            if not spec["programs"] and not spec["modules"]:
                raise AddonError("It installed, but has no program to run and nothing to import.")
            stem = re.sub(r"(\.(zip|tar|gz|tgz|xz|bz2|sh|py|bin|elf|appimage))+$", "", package, flags=re.I) if kind == "file" else package
            tool = _tool_name(stem, spec["programs"], base_names, aid) if spec["programs"] else None
            row = db.one("SELECT * FROM addons WHERE id=?", aid)
            if not row:
                raise AddonError("removed")
            about = row["about"] or got.get("about") or f"{package}, added by the user"
            _say(aid, "Testing it in the sandbox")
            res = check({"id": aid, "kind": kind, "spec": spec})
            if not res["ok"]:
                raise AddonError("It installed, but doesn't start in the sandbox: " + res["detail"])
            db.ex("UPDATE addons SET status='ready', tool=?, about=?, detail=?, version=?, size=?, spec=? WHERE id=?",
                  tool, " ".join(about.split())[:400], res["detail"], got.get("version"), size, json.dumps(spec), aid)
            sync()
            if not db.one("SELECT id FROM addons WHERE id=?", aid):   # removed meanwhile
                shutil.rmtree(dest, ignore_errors=True)
    except Exception as e:
        shutil.rmtree(dest, ignore_errors=True)
        text = str(e) if isinstance(e, (AddonError, sandbox.SandboxError)) else f"{type(e).__name__}: {e}"
        db.ex("UPDATE addons SET status='failed', detail=? WHERE id=?", text[:1500], aid)
    finally:
        if upload:
            upload.unlink(missing_ok=True)


def _size(d: Path) -> int:
    return sum(os.lstat(os.path.join(b, f)).st_size for b, _, fs in os.walk(d) for f in fs)


def _tool_name(package: str, programs: dict, base_names: set, aid: int) -> str:
    n = re.sub(r"[^a-z0-9]+", "_", re.split(r"[\[=]", package)[0].lower()).strip("_")[:40] or f"tool{aid}"
    n = n if n[0].isalpha() else "t_" + n
    taken = base_names | {r["tool"] for r in rows() if r["tool"] and r["id"] != aid}
    if n in taken:
        n = f"{n}_added"
    return n if n not in taken else f"{n}_{aid}"


def _cmd(cmd: list[str], timeout: int, env: dict | None = None) -> subprocess.CompletedProcess:
    e = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/tmp", "LC_ALL": "C.UTF-8", **(env or {})}
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, env=e,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise AddonError(f"The download took longer than {timeout // 60} minutes.")


# ---------------------------------------------------------------- Python packages

def _pip(aid, package, dest, _):
    _say(aid, "Downloading from PyPI")
    r = _cmd([sys.executable, "-m", "pip", "install", "--isolated", "--no-input", "--progress-bar", "off", "--no-cache-dir",
              "--disable-pip-version-check", "--no-compile", "--only-binary=:all:", "--index-url", "https://pypi.org/simple",
              "--target", str(dest), "--", package], 900, {"PIP_CONFIG_FILE": os.devnull})
    if r.returncode != 0:
        err = r.stderr or r.stdout
        if "ResolutionImpossible" in err or ("No matching distribution" in err and "from versions: none" not in err):
            raise AddonError(f"{package}, or something it needs, has no ready-made build for this server's Python, "
                             "so it can't be added here.")
        if "No matching distribution" in err:
            raise AddonError(f"PyPI has no ready-made build of {package}. Either the name is misspelled (check pypi.org) or "
                             "it only comes as source code, which can't be added here.")
        raise AddonError("pip could not get it: " + err.strip()[-400:])
    norm = lambda s: re.sub(r"[-_.]+", "-", s).lower()
    want = norm(re.split(r"[\[=]", package)[0])
    info = next((d for d in dest.glob("*.dist-info") if norm(d.name.rsplit("-", 1)[0].removesuffix(".dist")) .startswith(want)
                 and norm(_meta(d, "Name")) == want), None)
    if not info:
        raise AddonError("the package was downloaded but its details are missing")
    files = [ln.rsplit(",", 2)[0] for ln in (info / "RECORD").read_text(errors="replace").splitlines() if ln]
    mods, scripts = [], []
    for f in files:
        top, _, rest = f.partition("/")
        if f.startswith(("../", "/", "bin/")):
            if "bin/" in f and not f.endswith("/"):
                scripts.append(f.rsplit("/", 1)[1])
            continue
        m = top if rest == "__init__.py" else re.split(r"\.", top)[0] if not rest and top.endswith((".py", ".so")) else None
        if m and m.isidentifier() and not m.startswith("_") and m not in mods:
            mods.append(m)
    ep = info / "entry_points.txt"
    if ep.is_file():
        sect = ""
        for ln in ep.read_text(errors="replace").splitlines():
            sect = ln.strip() if ln.startswith("[") else sect
            if sect == "[console_scripts]" and "=" in ln:
                scripts.append(ln.split("=")[0].strip())
    mods.sort(key=lambda m: norm(m) != want)
    # only a command named like the package becomes its own tool (numpy's f2py would just be clutter)
    prog = next((s for s in scripts if norm(s) == want and (dest / "bin" / s).is_file()), None)
    if want in _NOT_TOOLS:
        prog = None
    return {"modules": mods[:5], "programs": {prog: f"bin/{prog}"} if prog else {},
            "version": _meta(info, "Version"), "about": _meta(info, "Summary")}


def _meta(info: Path, key: str) -> str:
    try:
        for ln in (info / "METADATA").read_text(errors="replace").splitlines():
            if not ln:
                break
            if ln.startswith(key + ":"):
                return ln.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""


# ---------------------------------------------------------------- Ubuntu programs

def _apt(aid, package, dest, _):
    tmp = Path("/tmp") / f"addon-apt-{aid}"
    try:
        for d in ("lists/partial", "arch/partial"):
            (tmp / d).mkdir(parents=True, exist_ok=True)
        opt = ["-o", f"Dir::State::lists={tmp}/lists", "-o", f"Dir::Cache={tmp}", "-o", f"Dir::Cache::archives={tmp}/arch",
               "-o", "Debug::NoLocking=1", "-o", "APT::Sandbox::User="]
        _say(aid, "Looking it up in Ubuntu's package list")
        r = _cmd(["apt-get", *opt, "update"], 300)
        names = set(_cmd(["apt-cache", *opt, "pkgnames"], 60).stdout.split())
        if len(names) < 1000:
            raise AddonError("Ubuntu's package list could not be downloaded: " + r.stderr.strip()[-300:])
        if package not in names:
            like = sorted((n for n in names if package in n), key=len)[:6] or difflib.get_close_matches(package, names, 4, 0.8)
            raise AddonError(f"Ubuntu has no package called {package}." + (f" Similar names: {', '.join(like)}." if like else ""))
        show = _cmd(["apt-cache", *opt, "show", "--no-all-versions", package], 60).stdout
        field = lambda k: next((ln.split(":", 1)[1].strip() for ln in show.splitlines() if ln.startswith(k)), "")
        _say(aid, "Downloading from Ubuntu")
        r = _cmd(["apt-get", *opt, "install", "-y", "--no-install-recommends", "--download-only", "--", package], 1200)
        if r.returncode != 0:
            raise AddonError("apt could not get it: " + (r.stderr or r.stdout).strip()[-400:])
        debs = sorted((tmp / "arch").glob("*.deb"))
        total = sum(d.stat().st_size for d in debs)
        if total > CAP:
            raise AddonError(f"The download is {total / 1e9:.1f} GB (the limit is {CAP / 1e9:.1f} GB).")
        _say(aid, "Unpacking")
        own, others = {}, {}
        for d in debs:
            r = _cmd(["dpkg-deb", "-x", str(d), str(dest)], 600)
            if r.returncode != 0:
                raise AddonError("unpacking failed: " + r.stderr.strip()[-300:])
            mine = d.name.split("_")[0] == package
            for ln in _cmd(["dpkg-deb", "-c", str(d)], 120).stdout.splitlines():
                p = ln.split(None, 5)[-1].split(" -> ")[0].removeprefix("./")
                if not p.endswith("/") and p.rpartition("/")[0] in _BINS:
                    (own if mine else others)[p.rpartition("/")[2]] = p
        if not debs:    # already part of the image: just make its programs callable
            for p in _cmd(["dpkg", "-L", package], 30).stdout.split():
                if p.lstrip("/").rpartition("/")[0] in _BINS and os.path.isfile(p):
                    own[p.rpartition("/")[2]] = p
        progs = own or others
        first = sorted(progs, key=lambda n: (n != package, not package.startswith(n), n.count("-"), n))
        if package.startswith("gcc-"):    # gcc-aarch64-linux-gnu -> aarch64-linux-gnu-gcc, plus the assembler, objdump...
            progs = {**others, **own}
            first = sorted(progs, key=lambda n: (n != package[4:] + "-gcc", n not in own, bool(re.search(r"-\d+$", n)), n))
        if not first:
            raise AddonError(f"{package} has no program to run (it may be a library). Try the package that has the command.")
        data = any((dest / x).is_dir() for x in ("etc", "opt", "var")) or any(
            c.name not in ("doc", "man", "locale", "lintian", "bash-completion", "info") for s in ("usr/share", "usr/lib")
            if (dest / s).is_dir() for c in (dest / s).iterdir() if c.is_dir())
        return {"programs": {n: progs[n] for n in first[:MAX_PROGRAMS]}, "version": field("Version:"),
                "about": field("Description"), "data": data}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- uploaded files

def _runnable(p: Path) -> bool:
    if p.is_symlink() or not p.is_file():
        return False
    with open(p, "rb") as f:
        h = f.read(20)
    return (h[:4] == b"\x7fELF" and h[16:18] in (b"\x02\x00", b"\x03\x00") and ".so" not in p.name) \
        or h[:2] == b"#!" or p.suffix in (".py", ".sh")


def _file(aid, package, dest, upload):
    _say(aid, "Unpacking")
    low = package.lower()
    if low.endswith((".zip", ".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")):
        fmt = "zip" if low.endswith(".zip") else "gztar" if low.endswith(("gz",)) else "xztar" if low.endswith("xz") \
            else "bztar" if low.endswith("bz2") else "tar"
        _bomb_check(upload, fmt)
        try:
            shutil.unpack_archive(str(upload), str(dest), fmt, **({} if fmt == "zip" else {"filter": "data"}))
        except Exception as e:
            raise AddonError(f"This archive could not be unpacked: {e}")
    else:
        shutil.copyfile(upload, dest / re.sub(r"[^A-Za-z0-9._-]", "_", package))
    found = [p for p in sorted(dest.rglob("*")) if _runnable(p)]
    if not found:
        raise AddonError("There is no Linux program or script in this file. Windows .exe files don't work here.")
    stem = re.split(r"[-_.]", low)[0]
    found.sort(key=lambda p: (stem not in p.name.lower(), len(p.relative_to(dest).parts), p.name))
    progs = {}
    for p in found[:MAX_PROGRAMS]:
        p.chmod(0o755)
        progs.setdefault(p.name, p.relative_to(dest).as_posix())
    return {"programs": progs, "about": f"{next(iter(progs))}, a program the user uploaded"}


def _bomb_check(p: Path, fmt: str):
    import tarfile
    import zipfile
    try:
        if fmt == "zip":
            with zipfile.ZipFile(p) as z:
                n = sum(i.file_size for i in z.infolist())
        else:
            n = 0
            with tarfile.open(p) as t:
                for m in t:
                    n += m.size
                    if n > CAP:
                        break
    except Exception as e:
        raise AddonError(f"This archive could not be read: {e}")
    if n > CAP:
        raise AddonError(f"It unpacks to more than {CAP / 1e9:.1f} GB.")
