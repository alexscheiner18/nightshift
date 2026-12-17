"""Hardware tools: RE Bench's side of the hardware bridge (bridge/rebench_bridge.py runs on the machine the
hardware is plugged into). The model gets four tools; everything that could change or disturb a device waits
for the user's click in the UI, and every operation is written to an audit log.

The model never talks to the bridge itself: these functions run in the app container, check that the device
is one the user ticked for this project, ask for approval where needed, and download results into the
project under hardware/."""
import base64
import hashlib
import json
import shutil
import time
from pathlib import Path

import httpx

import db

# op -> (risk, device kind, what it does). risk: read | caution (may disturb the device) | write (changes it)
OPS = {
    "smart": ("read", "block", "drive health (SMART / NVMe log)"),
    "image": ("read", "block", "image a whole drive with ddrescue (read-only access; bad areas retried)"),
    "host_info": ("read", "host", "inventory of the bridge machine: dmidecode, ACPI tables, PCI, USB, sensors"),
    "serial_autobaud": ("read", "serial", "listen at common baud rates and report which gives readable text"),
    "serial_capture": ("read", "serial", "record what a serial port sends (baud, seconds)"),
    "logic_capture": ("read", "logic", "logic analyzer capture to .sr (samplerate, samples or seconds, channels, trigger)"),
    "i2c_dump": ("read", "i2c", "read 256 registers of one I2C device (address)"),
    "spi_flash_read": ("read", "spi", "read a SPI flash chip (read twice and compared; chip= if ambiguous)"),
    "i2c_scan": ("caution", "i2c", "probe which I2C addresses answer (can upset some chips)"),
    "swd_regs": ("caution", "swd", "halt the CPU over SWD/JTAG, read registers, resume (target=<openocd target>)"),
    "swd_dump": ("caution", "swd", "halt the CPU and dump memory (target, address, length)"),
    "serial_send": ("write", "serial", "send text to a serial console and record the reply (data, baud, seconds)"),
    "spi_flash_write": ("write", "spi", "write an image to the flash chip (backup is read first; verified after)"),
    "swd_program": ("write", "swd", "program a microcontroller (target, address, file; backup first, verified)"),
}
WAIT_READ = 15 * 60       # a tool call waits this long for a job, then hands back a job id
APPROVAL_TIMEOUT = 30 * 60
MAX_WRITE_FILE = 64 << 20
PARAM_KEYS = ("baud", "seconds", "seconds_each", "samplerate", "samples", "channels", "trigger", "address",
              "length", "chip", "target", "retries", "data", "speed_khz")


class HwError(Exception):
    pass


# ---------------------------------------------------------------- settings + bridge client

def get_setting(key: str, default: str = "") -> str:
    r = db.one("SELECT value FROM settings WHERE key=?", key)
    return r["value"] if r else default


def set_setting(key: str, value: str):
    db.ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
          key, value)


def configured() -> bool:
    return bool(get_setting("bridge_url") and get_setting("bridge_token"))


def _client(timeout=30) -> httpx.Client:
    url = get_setting("bridge_url").rstrip("/")
    if not url:
        raise HwError("no hardware bridge is set up (the user adds one on RE Bench's Hardware page)")
    return httpx.Client(base_url=url, timeout=httpx.Timeout(timeout, connect=5),
                        headers={"Authorization": "Bearer " + get_setting("bridge_token")})


def bridge(method: str, path: str, body: dict | None = None, timeout=30) -> dict:
    try:
        with _client(timeout) as c:
            r = c.request(method, path, json=body)
    except httpx.HTTPError as e:
        raise HwError(f"the hardware bridge at {get_setting('bridge_url')} is not reachable ({type(e).__name__}); "
                      "is the bridge machine on and rebench-bridge running?")
    try:
        d = r.json()
    except ValueError:
        raise HwError(f"bridge answered HTTP {r.status_code} without JSON")
    if r.status_code != 200:
        raise HwError(d.get("error") or f"bridge error HTTP {r.status_code}")
    return d


def bridge_devices() -> list[dict]:
    return bridge("GET", "/devices")["devices"]


# ---------------------------------------------------------------- per-project device permissions

def allowed(pid: int) -> list[dict]:
    return db.q("SELECT device AS id, label, kind FROM hw_allowed WHERE project_id=? ORDER BY kind, device", pid)


def set_allowed(pid: int, devices: list[dict]):
    db.ex("DELETE FROM hw_allowed WHERE project_id=?", pid)
    for d in devices[:64]:
        db.ex("INSERT OR IGNORE INTO hw_allowed(project_id,device,label,kind) VALUES(?,?,?,?)",
              pid, str(d["id"])[:200], str(d.get("label", ""))[:200], str(d.get("kind", ""))[:20])


def auto_approve(pid: int) -> bool:
    r = db.one("SELECT hw_auto_approve FROM projects WHERE id=?", pid)
    return bool(r and r["hw_auto_approve"])


def set_auto_approve(pid: int, on: bool):
    db.ex("UPDATE projects SET hw_auto_approve=? WHERE id=?", 1 if on else 0, pid)


def _check(pid: int, device: str, op: str, want_risk: set) -> tuple[str, str]:
    if op not in OPS:
        raise HwError(f"unknown op '{op}'. Ops: " + ", ".join(f"{k} ({v[0]})" for k, v in OPS.items()))
    risk, kind, _ = OPS[op]
    if risk not in want_risk:
        other = "hw_write" if risk != "read" else "hw_read"
        raise HwError(f"{op} is a {risk} operation: use {other}")
    ok = {d["id"] for d in allowed(pid)}
    if device not in ok:
        raise HwError(f"device '{device}' is not allowed for this project. Allowed: {', '.join(sorted(ok)) or 'none'}"
                      " (the user ticks devices in the project's Hardware card; call hw_devices)")
    return risk, kind


# ---------------------------------------------------------------- approvals

def _live(run_id, **kw):
    import agent  # late import: agent imports tools imports this module
    agent.live(run_id, **kw)


def _cancelled(run_id) -> bool:
    import agent
    return run_id in agent.CANCEL


def ask_approval(run_id: int, pid: int, op: str, device: str, label: str, params: dict, risk: str,
                 reason: str, file_info: str = "") -> None:
    """Block until the user approves (returns) or denies / lets it expire / cancels the run (HwError)."""
    if op == "serial_send":  # one approval may cover the whole run for console work on the same port
        prior = db.one("SELECT id FROM approvals WHERE run_id=? AND op=? AND device=? AND status='approved' "
                       "AND scope='run'", run_id, op, device)
        if prior:
            return
    lines = [f"{'WRITE' if risk == 'write' else 'CAUTION'}: {OPS[op][2]}",
             f"Device: {label or device}  ({device})"]
    shown = {k: v for k, v in params.items() if k != "data"}
    if shown:
        lines.append("Settings: " + ", ".join(f"{k}={v}" for k, v in shown.items()))
    if "data" in params:
        lines.append(f"Text to send: {json.dumps(params['data'])[:300]}")
    if file_info:
        lines.append(file_info)
    lines.append(f"Model's reason: {reason.strip()[:400] or '(none given)'}")
    if op in ("spi_flash_write", "swd_program"):
        lines.append("The bridge reads and saves the current contents first, and verifies after writing.")
    summary = "\n".join(lines)
    if auto_approve(pid):  # the project's on/off switch: run it now, but still show and log it
        aid = db.ex("INSERT INTO approvals(run_id,project_id,op,device,params,risk,summary,status,scope,created,decided) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)", run_id, pid, op, device, json.dumps(params), risk, summary,
                    "approved", "auto", time.time(), time.time())
        db.add_step(run_id, "approval", summary, tool=op, args=params,
                    meta={"approval_id": aid, "risk": risk, "device": device, "auto": True})
        return
    aid = db.ex("INSERT INTO approvals(run_id,project_id,op,device,params,risk,summary,status,scope,created) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)", run_id, pid, op, device, json.dumps(params), risk, summary,
                "pending", "once", time.time())
    db.add_step(run_id, "approval", summary, tool=op, args=params,
                meta={"approval_id": aid, "risk": risk, "device": device, "run_scope_ok": op == "serial_send"})
    _live(run_id, phase="waiting for your approval", detail=f"{op} on {label or device}")
    deadline = time.time() + APPROVAL_TIMEOUT
    while True:
        a = db.one("SELECT status, scope FROM approvals WHERE id=?", aid)
        if a["status"] != "pending":
            break
        if _cancelled(run_id) or time.time() > deadline:
            db.ex("UPDATE approvals SET status='expired', decided=? WHERE id=? AND status='pending'", time.time(), aid)
            a = {"status": "expired"}
            break
        time.sleep(0.5)
    _live(run_id, phase="running tool", detail=f"{op} on {label or device}")
    if a["status"] == "approved":
        db.add_step(run_id, "status", f"You approved {op} on {label or device}"
                    + (" for the rest of this run." if a.get("scope") == "run" else "."))
        return
    db.add_step(run_id, "status", f"{op} on {label or device} was {'denied' if a['status'] == 'denied' else 'not approved in time'}.")
    raise HwError(f"the user {'DENIED' if a['status'] == 'denied' else 'did not approve'} {op} on {device}. Do not "
                  "retry it; continue with read-only work or explain in your answer what you would need.")


def decide(aid: int, decision: str, scope: str = "once") -> dict:
    a = db.one("SELECT * FROM approvals WHERE id=?", aid)
    if not a:
        raise HwError("no such approval")
    if a["status"] != "pending":
        return a
    st = "approved" if decision == "approve" else "denied"
    sc = "run" if scope == "run" and a["op"] == "serial_send" and st == "approved" else "once"
    db.ex("UPDATE approvals SET status=?, scope=?, decided=? WHERE id=? AND status='pending'", st, sc, time.time(), aid)
    return db.one("SELECT * FROM approvals WHERE id=?", aid)


# ---------------------------------------------------------------- jobs + results

def _audit(pid, run_id, op, device, params, job, status, detail):
    db.ex("INSERT INTO hw_audit(project_id,run_id,op,device,params,job,status,detail,created) VALUES(?,?,?,?,?,?,?,?,?)",
          pid, run_id, op, device, json.dumps({k: v for k, v in params.items()})[:1000], job, status,
          (detail or "")[:1000], time.time())


def _preview(p: Path) -> str:
    n = p.name
    b = p.read_bytes()[:200_000] if p.stat().st_size < 50 << 20 else b""
    if n == "smart.json":
        return _smart_summary(b)
    if n.endswith((".txt", ".json")) or n.startswith(("serial", "transcript")):
        t = b.decode("utf-8", "replace")
        if n.endswith(".bin"):
            t = "".join(c if c.isprintable() or c in "\n\t" else ("" if c == "\r" else ".") for c in t)
        return t[:1500] + ("\n[...]" if len(t) > 1500 else "")
    return ""


def _smart_summary(b: bytes) -> str:
    try:
        d = json.loads(b)
    except ValueError:
        return b.decode("utf-8", "replace")[:1500]
    L = [f"model: {d.get('model_name')}  serial: {d.get('serial_number')}  firmware: {d.get('firmware_version')}",
         f"capacity: {d.get('user_capacity', {}).get('bytes')} bytes  protocol: {d.get('device', {}).get('protocol')}",
         f"SMART overall: {'PASSED' if d.get('smart_status', {}).get('passed') else 'FAILED or unknown'}",
         f"power-on hours: {d.get('power_on_time', {}).get('hours')}  temperature: {d.get('temperature', {}).get('current')} C"]
    watch = {5: "Reallocated_Sector_Ct", 10: "Spin_Retry_Count", 184: "End-to-End_Error", 187: "Reported_Uncorrect",
             188: "Command_Timeout", 196: "Reallocated_Event_Count", 197: "Current_Pending_Sector",
             198: "Offline_Uncorrectable", 199: "UDMA_CRC_Error_Count"}
    for a in d.get("ata_smart_attributes", {}).get("table", []):
        if a.get("id") in watch:
            raw = a.get("raw", {}).get("value")
            flag = "  <-- nonzero" if raw and a["id"] != 188 else ""
            L.append(f"  {a['id']:>3} {a.get('name')}: raw {raw} (normalized {a.get('value')}, threshold "
                     f"{a.get('thresh')}){flag}")
    nv = d.get("nvme_smart_health_information_log")
    if nv:
        L.append(f"  NVMe: percentage_used {nv.get('percentage_used')}%, media_errors {nv.get('media_errors')}, "
                 f"critical_warning {nv.get('critical_warning')}, unsafe_shutdowns {nv.get('unsafe_shutdowns')}, "
                 f"available_spare {nv.get('available_spare')}%")
    errs = d.get("ata_smart_error_log", {}).get("extended", {}).get("count") or \
        d.get("ata_smart_error_log", {}).get("summary", {}).get("count")
    if errs:
        L.append(f"  ATA error log entries: {errs}")
    st = d.get("ata_smart_self_test_log", {}).get("standard", {}).get("table", [])[:3]
    for t in st:
        L.append(f"  self-test: {t.get('type', {}).get('string')} -> {t.get('status', {}).get('string')}")
    return "\n".join(L)


def collect(pid: int, st: dict) -> str:
    """Download a finished job's files into hardware/<op>-<job>/ and describe them."""
    dest = db.project_dir(pid) / "hardware" / f"{st['op']}-{st['id']}"
    dest.mkdir(parents=True, exist_ok=True)
    total = sum(f["size"] for f in st["files"])
    free = shutil.disk_usage(db.DATA).free
    if total > free - (5 << 30):
        return (f"job {st['id']} finished but its files ({total / 1e9:.1f} GB) do not fit on the RE Bench server "
                f"({free / 1e9:.1f} GB free); they stay on the bridge machine in /var/lib/rebench-bridge/jobs/{st['id']}")
    out, prev = [], []
    with _client(timeout=600) as c:
        for f in st["files"]:
            p = dest / Path(f["name"]).name
            if not (p.exists() and p.stat().st_size == f["size"]):
                h = hashlib.sha256()
                with c.stream("GET", f"/jobs/{st['id']}/files/{f['name']}") as r, open(p, "wb") as fh:
                    if r.status_code != 200:
                        raise HwError(f"could not download {f['name']} (HTTP {r.status_code})")
                    for chunk in r.iter_bytes(1 << 20):
                        fh.write(chunk)
                        h.update(chunk)
                if h.hexdigest() != f["sha256"]:
                    p.unlink(missing_ok=True)
                    raise HwError(f"{f['name']} arrived corrupted (sha256 mismatch); call hw_job again")
            rel = p.relative_to(db.project_dir(pid)).as_posix()
            out.append(f"{rel}  ({f['size']} bytes, sha256 {f['sha256'][:16]}...)")
            pv = _preview(p)
            if pv:
                prev.append(f"--- {rel} ---\n{pv}")
    tips = {"image": "Analyse it with the disk tool (layout, ls, recover...).",
            "spi_flash_read": "Analyse it like firmware: binwalk_scan, entropy, extract, strings.",
            "logic_capture": "Decode it with the sigrok tool.",
            "swd_dump": "Decompile it with processor + base_address = the dump address.",
            "host_info": "acpidump.txt can be decompiled with extract (method acpi)."}
    return ("saved to the project:\n" + "\n".join(out) + ("\n" + tips[st["op"]] if st["op"] in tips else "")
            + ("\n\n" + "\n\n".join(prev) if prev else ""))


def _wait(pid, run_id, st, wait_s) -> str:
    end = time.time() + wait_s
    while st["status"] == "running" and time.time() < end:
        if _cancelled(run_id):
            try:
                bridge("POST", f"/jobs/{st['id']}/cancel")
            except HwError:
                pass
            raise HwError("run cancelled; the bridge job was stopped")
        _live(run_id, phase="running tool",
              detail=f"{st['op']} on {st['device']}: {st.get('message') or 'working'}"
                     + (f" ({st['progress']}%)" if st.get("progress") is not None else ""))
        time.sleep(2)
        st = bridge("GET", f"/jobs/{st['id']}")
    if st["status"] == "running":
        return (f"job {st['id']} is still running ({st.get('progress') or '?'}%: {st.get('message')}). Call "
                f"hw_job(job='{st['id']}') later to collect the result, or cancel=true to stop it.")
    _audit(pid, run_id, st["op"], st["device"], st.get("params") or {}, st["id"], st["status"], st.get("message"))
    if st["status"] != "done":
        raise HwError(f"{st['op']} {st['status']}: {st.get('message')}")
    return f"{st['op']} on {st['device']}: {st.get('message')}\n" + collect(pid, st)


def _params(args: dict) -> dict:
    return {k: args[k] for k in PARAM_KEYS if args.get(k) not in (None, "")}


# ---------------------------------------------------------------- the model's tools

def t_hw_devices(pid, run_id, **_):
    al = allowed(pid)
    if not al:
        return "No hardware is enabled for this project (the user ticks devices in the project's Hardware card)."
    try:
        live = {d["id"]: d for d in bridge_devices()}
        h = bridge("GET", "/health")
    except HwError as e:
        return f"{e}\nDevices the user enabled: " + ", ".join(d["id"] for d in al)
    L = [f"Bridge: {h['host']}{' (TEST MODE: emulated devices)' if h.get('test_mode') else ''}"
         f"{'' if h.get('allow_writes') else ' (read-only)'}", "Devices you may use:"]
    for d in al:
        x = live.get(d["id"])
        if not x:
            L.append(f"- {d['id']}: NOT CONNECTED right now ({d['label']})")
            continue
        L.append(f"- {d['id']}: {x['label']}" + (f"  [protected: {x.get('why_protected')}]" if x.get("protected") else ""))
        for op in x["ops"]:
            r = OPS.get(op, ("?", "", ""))
            L.append(f"    {op} ({'hw_read' if r[0] == 'read' else 'hw_write, asks the user'}): {r[2]}")
    L.append("Results are saved under hardware/ in the project; analyse them with the normal tools.")
    return "\n".join(L)


def t_hw_read(pid, run_id, device, op, **args):
    try:
        _check(pid, device, op, {"read"})
        params = _params(args)
        st = bridge("POST", "/jobs", {"op": op, "device": device, "params": params})
        _audit(pid, run_id, op, device, params, st["id"], "started", "")
        return _wait(pid, run_id, st, WAIT_READ)
    except HwError as e:
        raise _tool_error(e)


def t_hw_write(pid, run_id, device, op, reason="", file="", **args):
    try:
        risk, _ = _check(pid, device, op, {"caution", "write"})
        params = _params(args)
        data, finfo = None, ""
        if op in ("spi_flash_write", "swd_program"):
            if not file:
                raise HwError(f"{op} needs file=<project path of the image to write>")
            base = db.project_dir(pid).resolve()
            p = (base / file).resolve()
            if base not in p.parents or not p.is_file():
                raise HwError(f"no such project file: {file}")
            if p.stat().st_size > MAX_WRITE_FILE:
                raise HwError("image larger than 64 MB")
            data = p.read_bytes()
            finfo = f"File to write: {file} ({len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()[:16]}...)"
        label = next((d["label"] for d in allowed(pid) if d["id"] == device), device)
        ask_approval(run_id, pid, op, device, label, params, risk, reason, finfo)
        body = {"op": op, "device": device, "params": params, "approved": True}
        if data is not None:
            body["data_b64"] = base64.b64encode(data).decode()
        st = bridge("POST", "/jobs", body, timeout=120)
        _audit(pid, run_id, op, device, params, st["id"], "started (approved)", reason[:300])
        return _wait(pid, run_id, st, WAIT_READ)
    except HwError as e:
        raise _tool_error(e)


def t_hw_job(pid, run_id, job, cancel=False, **_):
    try:
        if cancel:
            bridge("POST", f"/jobs/{job}/cancel")
            return f"asked the bridge to stop job {job}"
        st = bridge("GET", f"/jobs/{job}")
        if st["device"] not in {d["id"] for d in allowed(pid)}:
            raise HwError("that job belongs to a device this project may not use")
        return _wait(pid, run_id, st, WAIT_READ)
    except HwError as e:
        raise _tool_error(e)


def _tool_error(e):
    import tools
    return tools.ToolError(str(e))


SCHEMA_PARAMS = {
    "baud": {"type": "integer"}, "seconds": {"type": "integer"}, "seconds_each": {"type": "integer"},
    "samplerate": {"type": "string", "description": "e.g. 1m, 24m"}, "samples": {"type": "integer"},
    "channels": {"type": "string", "description": "e.g. D0,D1"},
    "trigger": {"type": "string", "description": "e.g. D0=f"},
    "address": {"type": "string", "description": "hex, e.g. 0x50 (I2C) or 0x08000000 (memory)"},
    "length": {"type": "string", "description": "bytes, hex or decimal"},
    "chip": {"type": "string", "description": "flashrom chip name, only if the read asks for it"},
    "target": {"type": "string", "description": "OpenOCD target, e.g. stm32f1x, nrf52, rp2040"},
    "retries": {"type": "integer", "description": "image: retry passes over bad areas (default 1)"},
}
