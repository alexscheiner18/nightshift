"""HTTP API + static UI."""
import asyncio
import hashlib
import json
import os
import re
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import addons
import agent
import creator
import hardware
import mcp_client
import memory
import notify
import pages
import selfcheck
import story
import talk
import vm
import web
import sandbox
import tools
import db

STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 1024 * 1024 * 1024  # 1 GiB
CTX_CHOICES = [16384, 32768, 65536, 131072, 262144]
# Defaults for new projects. 128K: as reliable as 256K on the hard benchmark, gives up sooner when lost.
DEFAULT_MODEL = os.environ.get("DEFAULT_MODEL", "qwen4:35b-a3b-q4_K_M")
DEFAULT_CTX = int(os.environ.get("DEFAULT_CTX", "131072"))
TRASH_DAYS = 14          # a deleted project can be brought back for this long


@asynccontextmanager
async def lifespan(app):
    # Runs that were in flight when the server stopped did not finish: say so.
    db.ex("UPDATE runs SET status='failed', error='server restarted during run', finished=? "
          "WHERE status IN ('queued','running')", time.time())
    await asyncio.to_thread(talk.startup)
    await asyncio.to_thread(addons.startup)
    await asyncio.to_thread(memory.backfill)  # index earlier runs for recall, once
    tasks = [asyncio.create_task(f()) for f in (agent.worker, notify.watch, empty_trash, vm.watch, selfcheck.watch)]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(lifespan=lifespan)


def project_or_404(pid: int) -> dict:
    p = db.one("SELECT * FROM projects WHERE id=?", pid)
    if not p or p["trashed"]:
        raise HTTPException(404, "this project is in the trash" if p else "project not found")
    return p

# ---------------------------------------------------------------- system

@app.get("/api/host")
async def host():
    st = await agent.host_status()
    for b in st["busy"]:
        b["say"], b["far"] = pages.doing(b["run_id"], b), pages.progress(b)   # in plain words, e.g. "Decompiling main", and how far it is
    # hardware questions waiting for the user, shown on every page (they expire after 30 minutes)
    st["approvals"] = db.q("SELECT a.id, a.run_id, a.project_id, a.op, a.device, a.risk, a.created, p.name AS project "
                           "FROM approvals a JOIN runs r ON r.id=a.run_id JOIN projects p ON p.id=a.project_id "
                           "WHERE a.status='pending' AND r.status='running' ORDER BY a.id")
    st["vm"] = vm.in_use()
    st["troubles"] = selfcheck.troubles()    # what is wrong with RE Bench itself or its server, shown on every page
    return st


@app.get("/api/server")
def server_checks():
    """What RE Bench found when it last looked after itself and its server."""
    return selfcheck.state()


@app.get("/api/home")
def home():
    """Everything on Home but the start box: what runs, what waits, what finished, what to go on with."""
    return pages.home()


_health: dict = {"results": None, "checked": None, "error": None}
_health_lock = asyncio.Lock()


# The program(s) behind each tool, shown on the Tools page.
# Tools page only. Keep help text out of the model's tool schemas.
ENGINE_HELP = {
    "extract": {
        "unblob": "Unpacks nested firmware and archives. Try it when binwalk misses files.",
        "vmlinux-to-elf": "Converts a Linux kernel image to ELF and recovers names from embedded kernel symbols.",
    },
    "python": {
        "NumPy": "Works with arrays of samples and numeric data.",
        "SciPy": "Filters signals and finds peaks in recorded samples.",
        "Pillow": "Reads, converts and saves images.",
        "Scapy": "Parses packets from saved network captures.",
        "cantools": "Decodes CAN bus messages using a vehicle's database file.",
        "ARM64 GCC/G++": "Compiles C and C++ programs for ARM64 Linux.",
        "Volatility 3": "Examines processes and system information in memory dumps. Supply matching symbols offline.",
        "cve-bin-tool": "Checks software versions against a vulnerability database you supply offline.",
    },
    "run": {
        "QEMU user mode": "Runs a single program built for another CPU.",
        "QEMU full-system": "Boots a compatible Linux kernel on a virtual ARM, ARM64, MIPS or x86-64 board and shows the serial log.",
    },
}

ENGINES = {
    "list_files": "RE Bench", "get_output": "RE Bench", "record_finding": "RE Bench",
    "recall": "RE Bench memory (SQLite FTS5)", "remember": "RE Bench memory",
    "write_file": "RE Bench", "edit_file": "RE Bench",
    "file_info": "file, rabin2, Detect It Easy, pefile, UPX", "strings": "Python", "hexdump": "Python", "search": "Python",
    "entropy": "Python", "find_crypto": "Python (signature tables)", "r2": "radare2",
    "decompile": "Ghidra", "decompile_managed": "jadx (Java/Android), ILSpy (.NET), pycdc (Python), jsbeautifier, wabt (WebAssembly)",
    "read_symbol": "radare2", "diff": "radiff2, difflib", "yara": "YARA", "binwalk_scan": "binwalk",
    "extract": "7-Zip, unsquashfs, ubi_reader, jefferson, apktool, UPX, dtc (+ device-tree summary), dumpimage, "
               "binwalk, pyinstxtractor-ng, pefile, UEFIExtract, iasl",
    "pcap": "tshark (Wireshark), capinfos", "sigrok": "sigrok-cli",
    "python": "Python + capstone, unicorn, pycryptodome, pyelftools, LIEF, z3",
    "run": "native, scripts, Wine, dotnet, Java, strace",
    "gdb": "gdb-multiarch (+ QEMU gdb stub for ARM/MIPS/RISC-V)",
    "xrefs": "Ghidra", "annotate": "Ghidra (saved project)", "svd": "CMSIS-SVD (38 bundled chip maps)",
    "disk": "The Sleuth Kit, foremost, PhotoRec, libewf", "metadata": "ExifTool", "tool_catalog": "RE Bench", "load_tools": "RE Bench",
    "browser_test": "Chromium (Playwright)", "capa": "Mandiant capa", "floss": "Mandiant FLOSS",
    "goresym": "Mandiant GoReSym", "demangle": "c++filt",
    "hw_devices": "RE Bench hardware bridge", "hw_read": "bridge: ddrescue, smartctl, pyserial, sigrok-cli, flashrom, i2c-tools",
    "hw_write": "bridge: pyserial, flashrom, OpenOCD, i2c-tools (your approval)", "hw_job": "RE Bench hardware bridge",
    **{n: "your virtual machine, through libvirt and its guest agent" for n in vm.TOOLS},
    "web_search": "SearXNG (self-hosted)", "web_read": "httpx + HTML-to-text; PDFs via pdftotext in the sandbox",
    "pdf_text": "pdftotext (Poppler)", "read_file": "RE Bench",
    "app_test": "sh + Python 3.14/pytest, Go, Node.js (offline)", "deps_fetch": "pip (PyPI), Go module proxy, npm registry; nothing is run",
}


for _tool, _engines in ENGINE_HELP.items():
    ENGINES[_tool] += ", " + ", ".join(_engines)

_BASE = {s["function"]["name"] for s in tools.SCHEMAS}


def _tool_list() -> list[dict]:
    out = []
    for s in tools.schemas() + (vm.SCHEMAS if vm.set_up() else []):
        if s["function"]["name"] not in _BASE and s not in vm.SCHEMAS:
            continue    # added by the user: listed separately
        f = s["function"]
        desc = f["description"]
        m = re.search(r"(?<!e\.g)(?<!i\.e)\.(\s|$)", desc)
        short = desc[:m.start() + 1] if m else desc
        if len(short) > 160:
            short = short[:157].rsplit(" ", 1)[0] + "…"
        out.append({"name": f["name"], "summary": short, "description": desc,
                    "where": "app" if f["name"] in tools.LOCAL else "sandbox",
                    "engine": ENGINES.get(f["name"], ""),
                    "engine_help": ENGINE_HELP.get(f["name"], {}),
                    "params": sorted(f["parameters"].get("properties", {}))})
    return out


def _vm_health() -> dict:
    """The virtual machine tools as they are right now: asking is quick, and the helper can come and go between checks."""
    if not vm.set_up():
        return {}
    v = vm.status()
    r = {"seconds": 0, "ok": any("error" not in x for x in v["vms"]),
         "detail": v["error"] or "; ".join(f"{x['name']}: {x.get('error') or x['state']}" for x in v["vms"]) or "no machine is connected"}
    return {name: {"tool": name, **r} for name in vm.TOOLS}


@app.get("/api/tools")
async def tool_list():
    h = dict(_health)
    if h["results"] is not None:
        h["results"] = {**h["results"], **await asyncio.to_thread(_vm_health)}
    return {"tools": _tool_list(), "sandbox_alive": sandbox.alive(), **h}


@app.post("/api/tools/check")
async def tool_check():
    """Runs the sandbox self-test (version flags and tiny real runs for every tool's programs).
    Waits for any tool call already running in the sandbox, so it can take a while mid-run."""
    async with _health_lock:
        try:
            raw = await asyncio.to_thread(sandbox.call, 0, "selftest", {}, 600)
            res = {r["tool"]: r for r in json.loads(raw)}
            for name in tools.LOCAL:
                res[name] = {"tool": name, "ok": True, "detail": "built into the app", "seconds": 0}
            hw = {"ok": True, "detail": "no hardware bridge set up (Hardware page)"}
            if hardware.configured():
                parts, ok = [], False
                for b in await asyncio.to_thread(hardware.status_all):
                    if b.get("error"):
                        parts.append(f"{b['name']}: offline")
                        continue
                    h, ok = b["health"], True
                    missing = [k for k, v in h["tools"].items() if not v]
                    parts.append(f"{b['name']} ({h['host']} {h['version']}"
                                 + (", TEST MODE" if h.get("test_mode") else "")
                                 + (f"; missing {', '.join(missing)}" if missing else "") + ")")
                # ok while at least one bridge answers: a workstation being switched off is normal
                hw = {"ok": ok, "detail": "bridges: " + "; ".join(parts)}
            for name in ("hw_devices", "hw_read", "hw_write", "hw_job"):
                res[name] = {"tool": name, "seconds": 0, **hw}
            for r in addons.ready():
                try:
                    c = await asyncio.to_thread(addons.check, r)
                except Exception as e:
                    c = {"ok": False, "detail": str(e)}
                res[f"addon-{r['id']}"] = {"tool": r["tool"] or r["package"], "seconds": 0, **c}
            wh = await asyncio.to_thread(web.health)
            for name in ("web_search", "web_read"):
                res[name] = {"tool": name, "seconds": 0, **wh}
            _health.update(results=res, checked=time.time(), error=None)
        except Exception as e:
            _health.update(checked=time.time(), error=str(e))
    return await tool_list()


# ---------------------------------------------------------------- tools the user adds

class NewAddon(BaseModel):
    kind: str
    package: str
    about: str = ""
    when: str = "any"


class PatchAddon(BaseModel):
    about: str | None = None
    when: str | None = None
    enabled: bool | None = None


@app.get("/api/addons")
def addon_list():
    out = addons.rows()
    for r in out:
        spec = r.pop("spec")
        r["programs"], r["modules"] = list(spec.get("programs", {})), spec.get("modules", [])
    return out


@app.post("/api/addons")
def addon_add(body: NewAddon):
    if body.kind == "file":
        raise HTTPException(400, "upload the file instead")
    try:
        addons.add(body.kind, body.package, body.about, body.when, _BASE)
    except addons.AddonError as e:
        raise HTTPException(400, str(e))
    return addon_list()


@app.post("/api/addons/file")
async def addon_upload(file: UploadFile, about: str = Form(""), when: str = Form("any")):
    name = safe_name(file.filename or "")
    try:
        addons.validate("file", name, when)
        addons.ROOT.mkdir(parents=True, exist_ok=True)
        tmp, n = addons.ROOT.parent / f"addon-upload-{time.time_ns()}", 0
        try:
            with open(tmp, "wb") as f:
                while chunk := await file.read(1 << 20):
                    n += len(chunk)
                    if n > MAX_UPLOAD:
                        raise HTTPException(413, "file is larger than 1 GiB")
                    f.write(chunk)
            addons.add("file", name, about, when, _BASE, tmp)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    except addons.AddonError as e:
        raise HTTPException(400, str(e))
    return addon_list()


@app.patch("/api/addons/{aid}")
def addon_change(aid: int, body: PatchAddon):
    if not db.one("SELECT id FROM addons WHERE id=?", aid):
        raise HTTPException(404, "no such tool")
    if body.when is not None:
        if body.when not in addons.WHEN:
            raise HTTPException(400, "unknown choice for when to use it")
        db.ex("UPDATE addons SET use_when=? WHERE id=?", body.when, aid)
    if body.about is not None and body.about.strip():
        db.ex("UPDATE addons SET about=? WHERE id=?", " ".join(body.about.split())[:400], aid)
    if body.enabled is not None:
        db.ex("UPDATE addons SET enabled=? WHERE id=?", int(body.enabled), aid)
    addons.sync()
    return addon_list()


@app.delete("/api/addons/{aid}")
def addon_delete(aid: int):
    r = db.one("SELECT status FROM addons WHERE id=?", aid)
    if not r:
        raise HTTPException(404, "no such tool")
    if r["status"] == "installing":
        raise HTTPException(409, "it is still being added; wait until that is done")
    if db.one("SELECT id FROM runs WHERE status='running' LIMIT 1"):
        raise HTTPException(409, "a run is active and may be using it; try again when it is done")
    addons.remove(aid)
    return addon_list()


@app.get("/api/models")
async def models():
    try:
        ms = await agent.list_models()
        default = DEFAULT_MODEL if any(m["name"] == DEFAULT_MODEL for m in ms) else None
        return {"models": ms, "ctx_choices": CTX_CHOICES, "default_model": default, "default_ctx": DEFAULT_CTX,
                "android": Path("/opt/android-sdk/platforms").is_dir()}     # whether Android apps can be built here
    except Exception as e:
        raise HTTPException(502, f"Ollama unreachable: {e}")

# ---------------------------------------------------------------- projects

class NewProject(BaseModel):
    name: str
    model: str | None = None
    num_ctx: int = DEFAULT_CTX
    kind: str = "re"            # re | app (Creator)
    platform: str | None = None  # app projects: one of creator.PLATFORMS
    rebuild: bool = False        # app projects: rebuild an uploaded app (clean room: spec step, then build)
    source: bool = False         # app projects: the user brings the app's code, which the model then changes
    undecided: bool = False      # "Plan it": whether to build or to take apart comes out of the plan (talk.py)


class PatchProject(BaseModel):
    name: str | None = None
    model: str | None = None
    num_ctx: int | None = None
    num_gpu: int | None = None  # GPU layers; -1 = let Ollama decide


@app.get("/api/projects")
def projects():
    return pages.projects()


@app.get("/api/trash")
def trash_list():
    now = time.time()
    return [{"id": p["id"], "name": p["name"], "kind": p["kind"], "platform": p["platform"], "trashed": p["trashed"],
             "days_left": max(0, round(TRASH_DAYS - (now - p["trashed"]) / 86400))}
            for p in sorted(pages.projects(trash=True), key=lambda p: -p["trashed"])]


@app.post("/api/projects")
def create_project(body: NewProject):
    if body.num_ctx not in CTX_CHOICES:
        raise HTTPException(400, "bad context size")
    if body.kind not in ("re", "app"):
        raise HTTPException(400, "kind must be re or app")
    if body.kind == "app" and body.platform not in creator.PLATFORMS:
        raise HTTPException(400, f"platform must be one of {', '.join(creator.PLATFORMS)}")
    if body.rebuild and body.source:
        raise HTTPException(400, "either rebuild an app or start from its code, not both")
    is_app = body.kind == "app"
    pid = db.ex("INSERT INTO projects(name,created,model,num_ctx,kind,platform,rebuild,source,undecided) VALUES(?,?,?,?,?,?,?,?,?)",
                body.name.strip()[:100] or "untitled", time.time(), body.model or DEFAULT_MODEL, body.num_ctx,
                body.kind, body.platform if is_app else None, int(is_app and body.rebuild), int(is_app and body.source), int(body.undecided and not is_app))
    return db.one("SELECT * FROM projects WHERE id=?", pid)


@app.get("/api/projects/{pid}")
def get_project(pid: int):
    p = project_or_404(pid)
    p["files"] = db.q("SELECT * FROM files WHERE project_id=? ORDER BY id", pid)
    p["runs"] = db.q("SELECT id,prompt,title,step,model,num_ctx,status,error,answer,created,started,finished,ctx_used,gen_tokens,"
                     "(SELECT count(*) FROM steps s WHERE s.run_id=runs.id AND s.kind IN ('tool_result','tool_error')) "
                     "AS n_steps FROM runs WHERE project_id=? AND talk IS NULL ORDER BY id DESC", pid)
    p["findings"] = findings(pid)
    if p.get("kind") == "app":
        p["versions"] = creator.versions(pid)
    return pages.project(p)


@app.post("/api/projects/{pid}/seen")
def project_seen(pid: int):
    """The user is looking at this project: its finished runs are no longer news."""
    project_or_404(pid)
    pages.seen(pid)
    return {"ok": True}


@app.patch("/api/projects/{pid}")
def patch_project(pid: int, body: PatchProject):
    project_or_404(pid)
    if body.num_ctx is not None:
        if body.num_ctx not in CTX_CHOICES:
            raise HTTPException(400, "bad context size")
        db.ex("UPDATE projects SET num_ctx=? WHERE id=?", body.num_ctx, pid)
    if body.model is not None:
        db.ex("UPDATE projects SET model=? WHERE id=?", body.model, pid)
    if body.num_gpu is not None:
        db.ex("UPDATE projects SET num_gpu=? WHERE id=?",
              None if body.num_gpu < 0 else min(body.num_gpu, 999), pid)
    if body.name and body.name.strip():
        db.ex("UPDATE projects SET name=? WHERE id=?", body.name.strip()[:100], pid)
    return get_project(pid)


def not_busy(pid: int):
    if not db.one("SELECT id FROM projects WHERE id=?", pid):
        raise HTTPException(404, "project not found")
    if db.one("SELECT id FROM runs WHERE project_id=? AND status IN ('queued','running')", pid):
        raise HTTPException(409, "a run is active in this project; cancel it first")


@app.post("/api/projects/{pid}/trash")
def trash_project(pid: int):
    """Hides a project everywhere, memory search included. It can be brought back for TRASH_DAYS."""
    not_busy(pid)
    db.ex("UPDATE projects SET trashed=? WHERE id=? AND trashed IS NULL", time.time(), pid)
    memory.hide_project(pid)
    vm.let_go(pid)
    return {"ok": True}


@app.post("/api/projects/{pid}/restore")
def untrash_project(pid: int):
    not_busy(pid)
    db.ex("UPDATE projects SET trashed=NULL WHERE id=?", pid)
    memory.show_project(pid)
    return {"ok": True}


async def empty_trash():
    while True:
        for p in db.q("SELECT id FROM projects WHERE trashed<?", time.time() - TRASH_DAYS * 86400):
            try:
                await asyncio.to_thread(delete_project, p["id"])
            except Exception:
                pass    # tried again next time
        await asyncio.sleep(6 * 3600)


@app.delete("/api/projects/{pid}")
def delete_project(pid: int):
    """Deletes a project for good, from the trash or not."""
    not_busy(pid)
    # SQLite can hand out the ids of deleted runs again: forget that they were announced, or the next run is not
    db.ex("DELETE FROM notify_log WHERE kind='run' AND ref IN (SELECT id FROM runs WHERE project_id=?)", pid)
    memory.delete_project(pid)
    creator.delete_project(pid)
    vm.forget_project(pid)
    talk.forget(pid)
    for t in ("findings", "files", "hw_allowed", "mcp_projects"):
        db.ex(f"DELETE FROM {t} WHERE project_id=?", pid)
    db.ex("DELETE FROM steps WHERE run_id IN (SELECT id FROM runs WHERE project_id=?)", pid)
    db.ex("DELETE FROM runs WHERE project_id=?", pid)
    db.ex("DELETE FROM projects WHERE id=?", pid)
    shutil.rmtree(db.project_dir(pid), ignore_errors=True)
    sandbox.forget(pid)
    return {"ok": True}

# ---------------------------------------------------------------- files

def safe_name(name: str) -> str:
    name = Path(name or "upload.bin").name
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".")
    return name[:120] or "upload.bin"


async def _receive(file: UploadFile, to: Path) -> tuple[int, str]:
    """Writes an upload to a file. -> size, sha256"""
    h, size = hashlib.sha256(), 0
    with open(to, "wb") as out:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > MAX_UPLOAD:
                out.close()
                to.unlink(missing_ok=True)
                raise HTTPException(413, "file larger than 1 GiB")
            h.update(chunk)
            out.write(chunk)
    return size, h.hexdigest()


@app.post("/api/projects/{pid}/files")
async def upload(pid: int, file: UploadFile):
    project_or_404(pid)
    d = db.project_dir(pid)
    name = safe_name(file.filename)
    stem, suf, i = Path(name).stem, Path(name).suffix, 1
    while (d / name).exists():
        name, i = f"{stem}-{i}{suf}", i + 1
    size, sha = await _receive(file, d / name)
    fid = db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,?,?)",
                pid, name, size, sha, time.time())
    return db.one("SELECT * FROM files WHERE id=?", fid)


@app.get("/api/projects/{pid}/tree")
def tree(pid: int):
    project_or_404(pid)
    base = db.project_dir(pid)
    uploads = {f["name"]: f["id"] for f in db.q("SELECT id,name FROM files WHERE project_id=?", pid)}
    out = []
    for p in sorted(base.rglob("*")):
        if p.is_file():
            rel = p.relative_to(base).as_posix()
            out.append({"path": rel, "size": p.stat().st_size, "upload_id": uploads.get(rel)})
            if len(out) >= 2000:
                break
    return out


@app.get("/api/projects/{pid}/raw")
def raw(pid: int, path: str):
    project_or_404(pid)
    base = db.project_dir(pid).resolve()
    p = (base / path.lstrip("/")).resolve()
    if base not in p.parents or not p.is_file():
        raise HTTPException(404, "file not found")
    # Always a download, never rendered: these files are untrusted / model-generated.
    return FileResponse(p, media_type="application/octet-stream", filename=p.name,
                        headers={"X-Content-Type-Options": "nosniff"})


@app.get("/api/projects/{pid}/image")
def image(pid: int, path: str):
    """Screenshots (desktop app runs, phones) shown inline in the run view: PNG files only."""
    project_or_404(pid)
    base = db.project_dir(pid).resolve()
    p = (base / path.lstrip("/")).resolve()
    if base not in p.parents or not p.is_file() or p.suffix.lower() != ".png":
        raise HTTPException(404, "image not found")
    with open(p, "rb") as f:
        if f.read(8) != b"\x89PNG\r\n\x1a\n":
            raise HTTPException(415, "not a PNG")
    return FileResponse(p, media_type="image/png", headers={
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"})


@app.get("/api/projects/{pid}/view")
def view(pid: int, path: str):
    """Opens a model-built HTML tool from out/ in the browser. The CSP sandbox gives the page an opaque
    origin (it cannot reach this app or its data) and blocks all network access, so it runs offline."""
    project_or_404(pid)
    base = (db.project_dir(pid) / "out").resolve()
    p = (base / path.lstrip("/").removeprefix("out/")).resolve()
    if base not in p.parents or not p.is_file() or p.suffix.lower() not in (".html", ".htm"):
        raise HTTPException(404, "not an HTML file in out/")
    csp = ("sandbox allow-scripts allow-modals allow-downloads; default-src 'none'; "
           "script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
           "media-src data: blob:; worker-src blob:; connect-src 'none'; form-action 'none'")
    return FileResponse(p, media_type="text/html", headers={
        "Content-Security-Policy": csp, "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


@app.delete("/api/projects/{pid}/files/{fid}")
def delete_file(pid: int, fid: int):
    f = db.one("SELECT * FROM files WHERE id=? AND project_id=?", fid, pid)
    if not f:
        raise HTTPException(404, "file not found")
    (db.project_dir(pid) / f["name"]).unlink(missing_ok=True)
    db.ex("DELETE FROM files WHERE id=?", fid)
    return {"ok": True}

# ---------------------------------------------------------------- Creator (app projects)

def app_or_404(pid: int) -> dict:
    p = project_or_404(pid)
    if p.get("kind") != "app":
        raise HTTPException(404, "not an app project")
    return p


def _app_at_rest(pid: int):
    app_or_404(pid)
    if db.one("SELECT id FROM runs WHERE project_id=? AND talk IS NULL AND status IN ('queued','running')", pid):
        raise HTTPException(409, "a run is changing this app right now; wait for it or cancel it")


@app.post("/api/projects/{pid}/source")
async def own_code(pid: int, file: UploadFile, more: bool = False):
    """The user's own code for the app: an archive replaces what is there, a single file is put next to it.
    more: other files follow, so the version is made with the last one."""
    _app_at_rest(pid)
    tmp = db.project_dir(pid) / f".up-{time.time_ns()}"
    try:
        await _receive(file, tmp)
        n = await asyncio.to_thread(creator.bring_in, pid, safe_name(file.filename), tmp)
    except creator.AppError as e:
        raise HTTPException(400, str(e))
    finally:
        tmp.unlink(missing_ok=True)
    v = None if more else creator.snapshot(pid, None, "Your own changes" if creator.versions(pid) else "The code you brought")
    return {"files": n, "version": v}


@app.get("/api/projects/{pid}/versions/{n}/changes")
def version_changes(pid: int, n: int):
    app_or_404(pid)
    try:
        return creator.changes(pid, n)
    except creator.AppError as e:
        raise HTTPException(404, str(e))


@app.post("/api/projects/{pid}/versions/{n}/restore")
def restore_version(pid: int, n: int):
    _app_at_rest(pid)
    try:
        creator.restore(pid, n)
    except creator.AppError as e:
        raise HTTPException(404, str(e))
    return {"versions": creator.versions(pid)}


@app.get("/api/projects/{pid}/app.zip")
def app_zip(pid: int):
    """Everything a project made (its out/ folder) in one file."""
    p = project_or_404(pid)
    sizes = [x.stat().st_size for x in creator.app_dir(pid).rglob("*") if x.is_file()]
    if not sizes:
        raise HTTPException(404, "there is nothing to download yet")
    if sum(sizes) > MAX_UPLOAD:
        raise HTTPException(413, "too much for one download; get the files one by one")
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", p["name"]).strip("-") or f"app-{pid}"
    return Response(creator.zip_bytes(pid, name), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}.zip"',
                             "X-Content-Type-Options": "nosniff"})


_PREVIEW_TYPES = {".html": "text/html", ".htm": "text/html", ".js": "text/javascript", ".mjs": "text/javascript",
                  ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png",
                  ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
                  ".ico": "image/x-icon", ".txt": "text/plain", ".wasm": "application/wasm",
                  ".woff2": "font/woff2", ".woff": "font/woff", ".mp3": "audio/mpeg", ".wav": "audio/wav"}


# A page without an origin of its own may not use localStorage; an app that keeps something there would stop at once.
# So in the preview it gets one that lasts as long as the page is open.
_STORE = (b"<script>for(const n of['localStorage','sessionStorage'])try{window[n].length}catch(e){const m=new Map;"
          b"Object.defineProperty(window,n,{configurable:true,value:{getItem:k=>m.has(k=String(k))?m.get(k):null,"
          b"setItem(k,v){m.set(String(k),String(v))},removeItem(k){m.delete(String(k))},clear(){m.clear()},"
          b"key:i=>[...m.keys()][i]??null,get length(){return m.size}}})}</script>")


@app.get("/api/projects/{pid}/app/{path:path}")
def app_preview(pid: int, path: str):
    """Serves a Creator web app so its own files (app.js, style.css...) load. The CSP sandbox gives the page an
    opaque origin (it cannot use this app's API or cookies) and it gets no network beyond its own files."""
    app_or_404(pid)
    base = creator.app_dir(pid).resolve()
    p = (base / (path or "index.html")).resolve()
    if p.is_dir():
        p = p / "index.html"
    if (base not in p.parents and p != base) or not p.is_file():
        raise HTTPException(404, "no such file in the app")
    csp = ("sandbox allow-scripts allow-modals allow-downloads allow-forms; default-src 'none'; "
           f"script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
           "img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data:; worker-src blob: 'self'; "
           "connect-src 'none'; form-action 'none'; frame-ancestors 'self'")
    kind = _PREVIEW_TYPES.get(p.suffix.lower(), "application/octet-stream")
    headers = {"Content-Security-Policy": csp, "X-Content-Type-Options": "nosniff",
               "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
    if kind == "text/html" and p.stat().st_size < 8 << 20:
        page = p.read_bytes()
        m = next((m for x in (rb"<head\b[^>]*>", rb"<html\b[^>]*>", rb"<!doctype[^>]*>") if (m := re.search(x, page, re.I))), None)
        at = m.end() if m else 0
        return Response(page[:at] + _STORE + page[at:], media_type=kind, headers=headers)
    return FileResponse(p, media_type=kind, headers=headers)

# ---------------------------------------------------------------- runs

class NewRun(BaseModel):
    prompt: str


@app.post("/api/projects/{pid}/runs")
async def create_run(pid: int, body: NewRun):
    p = project_or_404(pid)
    if not body.prompt.strip():
        raise HTTPException(400, "empty question")
    if not p["model"]:
        raise HTTPException(400, "pick a model for this project first")
    rid = db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,num_gpu,status,created) VALUES(?,?,?,?,?,?,?)",
                pid, body.prompt.strip(), p["model"], p["num_ctx"], p.get("num_gpu"), "queued", time.time())
    await agent.QUEUE.put(rid)
    return {"id": rid}


@app.post("/api/runs/{rid}/say")
def say_to_run(rid: int, body: NewRun):
    """Something for a run that is at work: the model reads it before its next step."""
    if not body.prompt.strip():
        raise HTTPException(400, "empty message")
    with agent.SAY:
        r = db.one("SELECT status FROM runs WHERE id=?", rid)
        if not r:
            raise HTTPException(404)
        if r["status"] not in ("queued", "running"):
            raise HTTPException(409, "it has just finished")
        return {"id": db.add_step(rid, "said", body.prompt.strip())}


@app.post("/api/runs/{rid}/cancel")
def cancel(rid: int):
    r = db.one("SELECT status, talk FROM runs WHERE id=?", rid)
    if not r:
        raise HTTPException(404)
    if r["status"] == "queued" and r["talk"]:
        talk.stop(rid, r["talk"])
    elif r["status"] in ("queued", "running"):
        agent.CANCEL.add(rid)
        if r["status"] == "queued":
            db.ex("UPDATE runs SET status='cancelled', finished=? WHERE id=?", time.time(), rid)
            talk.over(rid)
    return {"ok": True}


# ---------------------------------------------------------------- "Plan it": talking about a job before it starts

class Answer(BaseModel):
    question: str
    answer: str


class Said(BaseModel):
    text: str = ""
    answers: list[Answer] = []


class PlanStep(BaseModel):
    title: str
    done_when: str = ""


class PlanChange(BaseModel):
    kind: str | None = None
    platform: str | None = None
    goal: str | None = None
    agreed: list[str] | None = None
    steps: list[PlanStep] | None = None
    stop: bool | None = None


class GoOn(BaseModel):
    step: int | None = None


@app.get("/api/projects/{pid}/talk")
def talk_get(pid: int):
    project_or_404(pid)
    return talk.state(pid)


@app.post("/api/projects/{pid}/talk")
async def talk_say(pid: int, body: Said):
    project_or_404(pid)
    try:
        await talk.say(pid, body.text, [a.model_dump() for a in body.answers])
    except talk.TalkError as e:
        raise HTTPException(409, str(e))
    return talk.state(pid)


@app.post("/api/projects/{pid}/talk/again")
async def talk_again(pid: int):
    project_or_404(pid)
    try:
        await talk.again(pid)
    except talk.TalkError as e:
        raise HTTPException(409, str(e))
    return talk.state(pid)


@app.patch("/api/projects/{pid}/plan")
def plan_change(pid: int, body: PlanChange):
    project_or_404(pid)
    try:
        return talk.change(pid, body.model_dump(exclude_none=True))
    except talk.TalkError as e:
        raise HTTPException(409, str(e))


@app.post("/api/projects/{pid}/plan/go")
async def plan_go(pid: int, body: GoOn):
    """Starts the job for the plan's next step, with the prompt the page shows."""
    project_or_404(pid)
    try:
        return {"id": await talk.go(pid, body.step)}
    except talk.TalkError as e:
        raise HTTPException(409, str(e))


@app.get("/api/runs/{rid}")
def get_run(rid: int):
    r = db.one("SELECT * FROM runs WHERE id=?", rid)
    if not r:
        raise HTTPException(404)
    r["steps"] = db.steps_after(rid, 0)
    return r


@app.get("/api/runs/{rid}/story")
def run_story(rid: int):
    """The run told in plain words: steps with names, grouped by what they led to."""
    s = pages.run_story(rid)
    if not s:
        raise HTTPException(404)
    return s


@app.get("/api/steps/{sid}")
def step_one(sid: int):
    s = pages.step(sid)
    if not s:
        raise HTTPException(404)
    return s


@app.get("/api/steps/{sid}/full")
def step_full(sid: int):
    s = db.one("SELECT full, content FROM steps WHERE id=?", sid)
    if not s:
        raise HTTPException(404)
    return PlainTextResponse(s["full"] if s["full"] is not None else s["content"] or "")


@app.get("/api/runs/{rid}/events")
async def events(rid: int, after: int = 0):
    """Server-sent events: new steps + live state, until the run ends."""
    if not db.one("SELECT id FROM runs WHERE id=?", rid):
        raise HTTPException(404)

    async def gen():
        last, last_live = after, None
        while True:
            for s in db.steps_after(rid, last):
                last = s["id"]
                yield f"event: step\ndata: {json.dumps(s)}\n\n"
            run = db.one("SELECT id,status,error,ctx_used,num_ctx,gen_tokens,started,finished "
                          "FROM runs WHERE id=?", rid)
            lv = agent.LIVE.get(rid)
            if run["status"] == "queued":
                ahead = db.one("SELECT count(*) AS n FROM runs WHERE status IN ('queued','running') "
                               "AND id<?", rid)["n"]
                lv = {"phase": "queued", "detail": f"{ahead} run(s) ahead"}
            say = pages.doing(rid, lv) if run["status"] == "running" else ""
            payload = json.dumps({"run": run, "live": lv, "say": say, "far": pages.progress(lv)})
            if payload != last_live:
                last_live = payload
                yield f"event: state\ndata: {payload}\n\n"
            if run["status"] not in ("queued", "running"):
                yield "event: end\ndata: {}\n\n"
                return
            await asyncio.sleep(0.4)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

# ---------------------------------------------------------------- hardware bridge

class BridgeSettings(BaseModel):
    url: str
    token: str | None = None   # None/empty keeps the saved token
    name: str | None = None    # set to rename


@app.get("/api/hardware")
def hw_status():
    st = hardware.status_all()
    return {"configured": bool(st), "bridges": st, "ops": hardware.OPS,
            "devices": [d for b in st for d in b.get("devices", [])]}


@app.put("/api/hardware/bridges/{name}")
def hw_save(name: str, body: BridgeSettings):
    url = body.url.strip().rstrip("/")
    new = (body.name or name).strip().lower()
    if not re.fullmatch(hardware.NAME_RE, new):
        raise HTTPException(400, "name: lowercase letters, digits and -, like thinkpad or alienware")
    if not re.fullmatch(r"https?://[\w.\-\[\]:]+(:\d+)?", url):
        raise HTTPException(400, "address like http://100.64.1.2:8765")
    try:
        hardware.save_bridge(name, url, (body.token or "").strip() or None, new)
    except hardware.HwError as e:
        raise HTTPException(400, str(e))
    return hw_status()


@app.delete("/api/hardware/bridges/{name}")
def hw_delete(name: str):
    hardware.delete_bridge(name)
    return hw_status()


@app.get("/api/hardware/audit")
def hw_audit_log():
    local = db.q("SELECT a.*, p.name AS project FROM hw_audit a LEFT JOIN projects p ON p.id=a.project_id "
                 "ORDER BY a.id DESC LIMIT 200")
    appr = db.q("SELECT id,run_id,project_id,op,device,risk,status,scope,created,decided FROM approvals "
                "ORDER BY id DESC LIMIT 100")
    remote = []
    for b in hardware.bridges():
        try:
            remote += [{**x, "bridge": b["name"]}
                       for x in hardware.bridge(b["name"], "GET", "/audit?n=200", timeout=8)["entries"]]
        except hardware.HwError as e:
            remote.append({"error": str(e), "bridge": b["name"]})
    remote.sort(key=lambda x: x.get("time", ""), reverse=True)
    return {"history": pages.hardware_log(), "local": local, "approvals": appr, "bridge": remote if hardware.bridges() else None}


class WebSwitch(BaseModel):
    enabled: bool


@app.get("/api/projects/{pid}/web")
def web_get(pid: int):
    project_or_404(pid)
    return {"enabled": web.enabled(pid)}


@app.put("/api/projects/{pid}/web")
def web_set(pid: int, body: WebSwitch):
    project_or_404(pid)
    web.set_enabled(pid, body.enabled)
    return web_get(pid)


@app.get("/api/projects/{pid}/lockdown")
def lockdown_get(pid: int):
    project_or_404(pid)
    return {"enabled": sandbox.locked(pid)}


@app.put("/api/projects/{pid}/lockdown")
def lockdown_set(pid: int, body: WebSwitch):
    project_or_404(pid)
    sandbox.set_locked(pid, body.enabled)
    if not body.enabled and not db.one("SELECT id FROM runs WHERE project_id=? AND status IN ('queued','running')", pid):
        sandbox.forget(pid)
    return lockdown_get(pid)


# ---------------------------------------------------------------- MCP servers

class NewMcp(BaseModel):
    name: str = ""
    url: str = ""
    token: str | None = None


class PatchMcp(BaseModel):
    name: str | None = None
    url: str | None = None
    token: str | None = None
    enabled: bool | None = None
    tools: dict[str, dict[str, bool]] | None = None


class McpConfig(BaseModel):
    config: str


class McpProject(BaseModel):
    servers: list[int]


def _mcp(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except mcp_client.McpError as e:
        raise HTTPException(400, str(e))
    return mcp_client.public()


@app.get("/api/mcp")
def mcp_list():
    return mcp_client.public()


@app.post("/api/mcp")
def mcp_add(body: NewMcp):
    return _mcp(mcp_client.add, body.name, body.url, body.token)


@app.post("/api/mcp/import")
def mcp_import(body: McpConfig):
    try:
        found = mcp_client.parse_config(body.config)
    except mcp_client.McpError as e:
        raise HTTPException(400, str(e))
    skipped = []
    for s in found:
        try:
            if "error" in s:
                raise mcp_client.McpError(s["error"])
            mcp_client.add(s["name"], s["url"], None, s["headers"], s["transport"])
        except mcp_client.McpError as e:
            skipped.append(f"{s['name'][:40]}: {e}")
    return {"servers": mcp_client.public(), "added": len(found) - len(skipped), "skipped": skipped}


@app.patch("/api/mcp/{sid}")
def mcp_change(sid: int, body: PatchMcp):
    return _mcp(mcp_client.update, sid, body.name, body.url, body.token, body.enabled, body.tools)


@app.post("/api/mcp/{sid}/refresh")
def mcp_refresh(sid: int):
    return _mcp(mcp_client.refresh, sid)


@app.delete("/api/mcp/{sid}")
def mcp_delete(sid: int):
    return _mcp(mcp_client.delete, sid)


@app.get("/api/projects/{pid}/mcp")
def mcp_project(pid: int):
    project_or_404(pid)
    return {"allowed": mcp_client.allowed(pid), "servers": [{"id": r["id"], "name": r["name"], "enabled": bool(r["enabled"]),
            "error": r["error"], "on": sum(t["on"] for t in r["tools"])} for r in mcp_client.rows()]}


@app.put("/api/projects/{pid}/mcp")
def mcp_project_set(pid: int, body: McpProject):
    project_or_404(pid)
    mcp_client.set_allowed(pid, body.servers)
    return mcp_project(pid)


class AllowedDevices(BaseModel):
    devices: list[dict] | None = None
    auto_approve: bool | None = None


@app.get("/api/projects/{pid}/hardware")
def hw_project(pid: int):
    project_or_404(pid)
    return {"allowed": hardware.allowed(pid), "auto_approve": hardware.auto_approve(pid)}


@app.put("/api/projects/{pid}/hardware")
def hw_project_set(pid: int, body: AllowedDevices):
    project_or_404(pid)
    if body.devices is not None:
        hardware.set_allowed(pid, body.devices)
    if body.auto_approve is not None:
        hardware.set_auto_approve(pid, body.auto_approve)
    return hw_project(pid)


# ---------------------------------------------------------------- virtual machines

class VmProject(BaseModel):
    vm: str | None = None        # None: this project may not use one
    net: str | None = None       # off | internet | open
    after: str | None = None     # keep | back
    ask: bool | None = None


class VmButton(BaseModel):
    use: int | None = None       # undo: back to how it was before this use
    name: str | None = None      # of a saved state
    title: str | None = None
    force: bool = False
    leave: bool = False


def _vm(fn, *a):
    try:
        return fn(*a)
    except vm.VmError as e:
        raise HTTPException(e.status, str(e))


@app.get("/api/vm")
def vm_status():
    return vm.status()


@app.get("/api/vm/{name}/screen")
def vm_screen(name: str):
    return Response(_vm(vm.picture, name), media_type="image/png", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.post("/api/vm/{name}/{op}")
def vm_button(name: str, op: str, body: VmButton):
    return _vm(vm.by_hand, name, op, body.model_dump())


@app.get("/api/projects/{pid}/vm")
def vm_project(pid: int):
    project_or_404(pid)
    return vm.settings(pid)


@app.put("/api/projects/{pid}/vm")
def vm_project_set(pid: int, body: VmProject):
    project_or_404(pid)
    name = body.vm if "vm" in body.model_fields_set else vm.settings(pid)["vm"]
    return _vm(vm.save_settings, pid, name, body.net, body.after, body.ask)


class Decision(BaseModel):
    decision: str      # approve | deny
    scope: str = "once"


@app.get("/api/approvals/{aid}")
def approval(aid: int):
    a = db.one("SELECT * FROM approvals WHERE id=?", aid)
    if not a:
        raise HTTPException(404)
    return {**a, "plain": story.ask(a)}


@app.post("/api/approvals/{aid}")
def approval_decide(aid: int, body: Decision):
    if body.decision not in ("approve", "deny"):
        raise HTTPException(400, "decision must be approve or deny")
    try:
        return hardware.decide(aid, body.decision, body.scope)
    except hardware.HwError as e:
        raise HTTPException(404, str(e))

# ---------------------------------------------------------------- memory (notes the model keeps)

class NoteIn(BaseModel):
    text: str
    project_id: int | None = None


class MemorySettings(BaseModel):
    enabled: bool


@app.get("/api/memory")
def memory_list():
    names = {p["id"]: p["name"] for p in db.q("SELECT id, name FROM projects WHERE trashed IS NULL")}
    runs = {r["id"]: r["project_id"] for r in db.q("SELECT id, project_id FROM runs")}
    proj = {}
    for n in db.q("SELECT * FROM memories WHERE project_id IS NOT NULL ORDER BY project_id DESC, id"):
        if n["project_id"] in names:
            proj.setdefault(n["project_id"], []).append(n)
    general = memory.notes(general=True)
    for n in general:                     # where it learned this
        n["from_project"] = runs.get(n["source_run"])
        n["from"] = names.get(n["from_project"])
    return {"enabled": memory.enabled(), "general": general,
            "projects": [{"id": k, "name": names.get(k, f"project {k}"), "notes": v} for k, v in proj.items()],
            "indexed": db.one("SELECT count(*) AS n FROM past_fts")["n"]}


@app.put("/api/memory/settings")
def memory_settings(body: MemorySettings):
    memory.set_enabled(body.enabled)
    return memory_list()


@app.post("/api/memory")
def memory_add(body: NoteIn):
    if body.project_id is not None:
        project_or_404(body.project_id)
    try:
        nid, new = memory.add(body.text, body.project_id, "user")
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not new:
        raise HTTPException(409, f"a very similar note already exists (note {nid})")
    return memory_list()


@app.put("/api/memory/{nid}")
def memory_edit(nid: int, body: NoteIn):
    if not db.one("SELECT id FROM memories WHERE id=?", nid):
        raise HTTPException(404)
    try:
        memory.update(nid, body.text)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return memory_list()


@app.delete("/api/memory/{nid}")
def memory_delete(nid: int):
    memory.delete(nid)
    return memory_list()


@app.get("/api/memory/search")
def memory_search(q: str):
    return {"hits": memory.search(q, limit=12)}

# ---------------------------------------------------------------- alerts (Discord)

class AlertSettings(BaseModel):
    webhook: str | None = None   # None/empty keeps the saved link; never sent back
    link: str | None = None
    done: bool | None = None
    failed: bool | None = None
    approval: bool | None = None
    server: bool | None = None
    hide_names: bool | None = None


@app.get("/api/alerts")
def alerts_get():
    return notify.state()


@app.put("/api/alerts")
def alerts_set(body: AlertSettings):
    try:
        notify.save(**body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))
    return notify.state()


@app.delete("/api/alerts")
def alerts_forget():
    notify.forget()
    return notify.state()


@app.post("/api/alerts/test")
async def alerts_test():
    try:
        await notify.test()
    except notify.NotifyError as e:
        raise HTTPException(502, str(e))
    return notify.state()

# ---------------------------------------------------------------- findings + report

def findings(pid: int) -> list[dict]:
    rows = db.q("SELECT * FROM findings WHERE project_id=? ORDER BY id", pid)
    for f in rows:
        f["evidence"] = json.loads(f["evidence"])
    return rows


@app.get("/api/findings/recent")
def recent_findings():
    return db.q("SELECT f.id, f.project_id, f.title, f.confidence, f.created, p.name AS project FROM findings f "
                "JOIN projects p ON p.id=f.project_id WHERE p.trashed IS NULL AND p.name NOT LIKE 'bench %' ORDER BY f.id DESC LIMIT 6")


@app.delete("/api/findings/{fid}")
def delete_finding(fid: int):
    db.ex("DELETE FROM findings WHERE id=?", fid)
    return {"ok": True}


@app.get("/api/projects/{pid}/report.md")
def report(pid: int):
    p = project_or_404(pid)
    files = db.q("SELECT * FROM files WHERE project_id=? ORDER BY id", pid)
    out = [f"# {p['name']}", "", "## Files", ""]
    out += [f"- `{f['name']}` — {f['size']} bytes, sha256 `{f['sha256']}`" for f in files]
    out += ["", "## Findings", ""]
    for f in findings(pid):
        out += [f"### #{f['id']} {f['title']}  ({f['confidence']} confidence)", "", f["detail"], "",
                "Evidence:", ""]
        for sid in f["evidence"]:
            s = db.one("SELECT tool, args, coalesce(full, content) AS full FROM steps WHERE id=?", sid)
            if s:
                args = json.loads(s["args"]) if s["args"] else {}
                body = (s["full"] or "")[:1500]
                out += [f"- step {sid}: `{s['tool']}` {json.dumps(args)}", "", "```", body, "```", ""]
    out += ["## Questions asked", ""]
    for r in db.q("SELECT * FROM runs WHERE project_id=? AND talk IS NULL ORDER BY id", pid):
        out += [f"### Run {r['id']} — {r['status']} ({r['model']}, {r['num_ctx'] // 1024}K)", "",
                f"**Q:** {r['prompt']}", ""]
        for s in db.q("SELECT content FROM steps WHERE run_id=? AND kind='said' ORDER BY id", r["id"]):
            out += [f"**Said while it worked:** {s['content']}", ""]
        if r["answer"]:
            out += [r["answer"], ""]
        if r["error"]:
            out += [f"_Error: {r['error']}_", ""]
    md = "\n".join(out)
    fname = re.sub(r"[^A-Za-z0-9_-]", "_", p["name"]) + "-report.md"
    return PlainTextResponse(md, media_type="text/markdown",
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})

# ---------------------------------------------------------------- UI

app.mount("/static", StaticFiles(directory=STATIC), name="static")


# The page links its scripts and style with a content hash, and the page itself is never cached, so a browser
# always picks up a new version after a deploy (no Ctrl+F5 needed).
def _versioned(m: re.Match) -> str:
    return f'/static/{m[1]}?v={hashlib.sha256((STATIC / m[1]).read_bytes()).hexdigest()[:10]}"'


_INDEX = re.sub(r'/static/([\w.-]+\.(?:js|css))"', _versioned, (STATIC / "index.html").read_text(encoding="utf-8"))


@app.get("/")
def index():
    return HTMLResponse(_INDEX, headers={"Cache-Control": "no-cache"})
