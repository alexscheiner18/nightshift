#!/usr/bin/env python3
"""RE Bench hardware bridge.

Runs on the machine the hardware is plugged into (a spare laptop or a Pi), never inside RE Bench.
It exposes a fixed list of operations over HTTP with a bearer token; there is no shell. Results are files
(disk images, flash dumps, captures, logs) that RE Bench downloads into the project.

Safety rules enforced here, whatever the caller asks:
- Disks are imaged through a temporary READ-ONLY permission on that one device (granted by the root helper),
  so the source drive cannot be written. Disks with anything mounted (or holding swap/LVM/RAID) are refused.
- Operations that change or may disturb a device ("write" and "caution") need approved=true in the request.
  RE Bench only sends that after you click Approve; the config can also turn all of them off (allow_writes).
- Before writing a flash chip or programming a microcontroller, the current contents are read and saved first
  (flash: read twice and compared). Flash images must match the chip size.
- Every request is appended to an audit log (audit.jsonl) that RE Bench cannot modify.

Dependencies: python3 (stdlib) + pyserial for serial ports. Tools: ddrescue, smartmontools, flashrom,
sigrok-cli, openocd, i2c-tools, acl, dmidecode, acpica-tools, lm-sensors (each op needs only its own tool).
"""
import base64
import glob
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

VERSION = "1.1"
CFG_PATH = Path(os.environ.get("REBENCH_BRIDGE_CONFIG", "/etc/rebench-bridge/config.json"))
CFG = json.loads(CFG_PATH.read_text())
TOKEN = CFG["token"]
DATA = Path(CFG.get("data_dir", "/var/lib/rebench-bridge"))
JOBS_DIR = DATA / "jobs"
AUDIT = DATA / "audit.jsonl"
TEST = bool(CFG.get("test_mode"))
ALLOW_WRITES = bool(CFG.get("allow_writes", True))
HELPER = CFG.get("helper", "/usr/local/lib/rebench-bridge/helper")
MAX_BODY = 96 << 20
BAUDS = [115200, 9600, 57600, 38400, 19200, 230400, 460800, 921600, 1500000, 74880, 4800, 2400, 1200, 250000,
         500000, 1000000, 2000000, 3000000]

# op -> (risk, device kind). risk: read = no effect on the device; caution = may disturb it (halts a CPU,
# probes a bus); write = changes it.
OPS = {
    "smart": ("read", "block"), "image": ("read", "block"), "host_info": ("read", None),
    "serial_capture": ("read", "serial"), "serial_autobaud": ("read", "serial"),
    "logic_capture": ("read", "logic"), "i2c_dump": ("read", "i2c"), "spi_flash_read": ("read", "spi"),
    "i2c_scan": ("caution", "i2c"), "swd_dump": ("caution", "swd"), "swd_regs": ("caution", "swd"),
    "serial_send": ("write", "serial"), "spi_flash_write": ("write", "spi"), "swd_program": ("write", "swd"),
    "android_info": ("read", "android"), "android_screenshot": ("read", "android"), "apk_install": ("write", "android"),
}

# USB IDs of common adapters -> (kind, how the tool addresses them)
USB_SPI = {"1a86:5512": "ch341a_spi", "0403:6010": "ft2232_spi:type=2232H", "0403:6014": "ft2232_spi:type=232H",
           "0483:dada": "stlinkv3_spi", "1209:7777": "serprog"}
USB_SWD = {"0483:3748": "stlink", "0483:374b": "stlink", "0483:374e": "stlink", "0483:374f": "stlink",
           "0483:3753": "stlink", "0483:3754": "stlink", "1366:0101": "jlink", "1366:0105": "jlink",
           "1366:1015": "jlink", "1366:1020": "jlink", "2e8a:000c": "cmsis-dap", "0d28:0204": "cmsis-dap",
           "c251:f001": "cmsis-dap", "0403:6010": "ftdi/olimex-arm-usb-ocd-h"}

JOBS: dict[str, dict] = {}
BUSY: dict[str, str] = {}   # device id -> job id (one job per device at a time)
LOCK = threading.Lock()


class BridgeError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def sh(cmd, timeout=60, check=False, **kw) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, **kw)
    except FileNotFoundError:
        raise BridgeError(f"{cmd[0]} is not installed on the bridge machine")
    except subprocess.TimeoutExpired:
        raise BridgeError(f"{cmd[0]} did not finish within {timeout}s")
    if check and p.returncode != 0:
        raise BridgeError(f"{cmd[0]} failed: {(p.stderr or p.stdout).strip()[-600:]}")
    return p.returncode, p.stdout, p.stderr


def helper(*args, timeout=120) -> str:
    cmd = [HELPER, *args] if os.geteuid() == 0 else ["sudo", "-n", HELPER, *args]
    rc, o, e = sh(cmd, timeout=timeout)
    if rc != 0:
        raise BridgeError((e or o).strip()[-600:] or f"helper {args[0]} failed")
    return o


def audit(**kw):
    kw["time"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with LOCK, open(AUDIT, "a") as f:
        f.write(json.dumps(kw) + "\n")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def num(v, lo, hi, name, default=None):
    if v is None or v == "":
        if default is None:
            raise BridgeError(f"{name} is required")
        return default
    try:
        n = int(str(v), 0)
    except ValueError:
        raise BridgeError(f"{name} must be a number")
    if not lo <= n <= hi:
        raise BridgeError(f"{name} must be between {lo} and {hi}")
    return n


def lsusb_ids() -> list[str]:
    ids = []
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            ids.append(Path(d, "idVendor").read_text().strip() + ":" + Path(d, "idProduct").read_text().strip())
        except OSError:
            pass
    return ids


# ---------------------------------------------------------------- devices

def _block_devices() -> list[dict]:
    rc, o, _ = sh(["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,MOUNTPOINTS,FSTYPE,LABEL"])
    byid = {}
    for p in sorted(glob.glob("/dev/disk/by-id/*")):
        n = os.path.basename(p)
        if n.startswith(("wwn-", "nvme-eui.", "dm-", "lvm-", "md-")):
            continue
        byid.setdefault(os.path.realpath(p), n)
    out = []

    def mounts(d):
        m = [x for x in (d.get("mountpoints") or []) if x]
        for c in d.get("children") or []:
            m += mounts(c)
        return m

    for d in json.loads(o or '{"blockdevices":[]}')["blockdevices"]:
        if d["type"] != "disk" or d["name"].startswith(("loop", "zram", "ram", "sr", "mmcblk0boot")):
            continue
        name = byid.get(d["path"])
        m = mounts(d)
        parts = [{"name": c["name"], "fstype": c.get("fstype"), "label": c.get("label"), "size": c.get("size")}
                 for c in d.get("children") or []]
        out.append({
            "id": f"block:{name or d['name']}", "kind": "block",
            "label": f"{(d.get('model') or 'disk').strip()} {round(int(d['size']) / 1e9, 1)} GB "
                     f"({d.get('tran') or '?'}{', removable' if d.get('rm') else ''})",
            "size": int(d["size"]), "serial": d.get("serial"), "partitions": parts,
            "protected": bool(m) or not name,
            "why_protected": ("in use: " + ", ".join(m[:4]) + " (unmount it first)") if m else
                             ("no stable /dev/disk/by-id name" if not name else ""),
            "ops": ["smart", "image"]})
    for f in CFG.get("test_block_files", []) if TEST else []:
        out.append({"id": f"block:file:{os.path.basename(f)}", "kind": "block", "label": f"TEST image file {f}",
                    "size": os.path.getsize(f), "protected": False, "ops": ["image"], "path": f})
    return out


def devices() -> list[dict]:
    out = _block_devices()
    for p in sorted(glob.glob("/dev/serial/by-id/*")) + (CFG.get("test_serial", []) if TEST else []):
        out.append({"id": f"serial:{os.path.basename(p)}", "kind": "serial", "label": os.path.basename(p),
                    "ops": ["serial_autobaud", "serial_capture", "serial_send"], "path": p})
    try:
        is_pi = "raspberry pi" in Path("/proc/device-tree/model").read_text(errors="replace").lower()
    except OSError:
        is_pi = False
    for p in sorted(glob.glob("/dev/i2c-*")):
        n = p.rsplit("-", 1)[1]
        sysd = Path(f"/sys/bus/i2c/devices/i2c-{n}")
        try:
            nm = (sysd / "name").read_text().strip()
        except OSError:
            nm = ""
        real = os.path.realpath(sysd)
        # Only buses that lead to external hardware: a USB I2C adapter (CH341, FT232H, MCP2221, CP2112...) or
        # a Raspberry Pi's header pins. A PC's own buses (SMBus with RAM/battery/EC, display DDC/AUX) are
        # listed but locked: probing them can upset the machine the bridge runs on.
        external = "/usb" in real or (is_pi and "/pci" not in real)
        out.append({"id": f"i2c:{n}", "kind": "i2c", "label": f"I2C bus {n} {nm}".strip(),
                    "ops": ["i2c_scan", "i2c_dump"], "protected": not external,
                    "why_protected": "" if external else "this machine's own internal bus (memory, battery, "
                                                         "display); use a USB I2C adapter for boards"})
    ids = lsusb_ids()
    seen = set()
    for vid, prog in USB_SPI.items():
        if vid in ids and prog not in seen:
            seen.add(prog)
            out.append({"id": f"spi:{prog}", "kind": "spi", "label": f"SPI flash programmer ({prog})",
                        "ops": ["spi_flash_read", "spi_flash_write"]})
    for p in sorted(glob.glob("/dev/spidev*")):
        prog = f"linux_spi:dev={p},spispeed=2000"
        out.append({"id": f"spi:{prog}", "kind": "spi", "label": f"SPI flash on {p} (board SPI pins)",
                    "ops": ["spi_flash_read", "spi_flash_write"]})
    if TEST and CFG.get("test_flash"):
        t = CFG["test_flash"]
        out.append({"id": "spi:dummy", "kind": "spi", "label": f"TEST emulated {t['chip']} flash",
                    "ops": ["spi_flash_read", "spi_flash_write"]})
    seen = set()
    for vid, itf in USB_SWD.items():
        if vid in ids and itf not in seen and not (vid == "0403:6010" and "spi:ft2232_spi:type=2232H" in
                                                    {d["id"] for d in out}):
            seen.add(itf)
            out.append({"id": f"swd:{itf}", "kind": "swd", "label": f"debug probe ({itf}); give target=<openocd "
                        "target name, e.g. stm32f1x>", "ops": ["swd_regs", "swd_dump", "swd_program"]})
    if shutil.which("sigrok-cli"):
        try:
            rc, o, _ = sh(["sigrok-cli", "--scan"], timeout=20)
            for line in o.splitlines():
                m = re.match(r"(\S+?)(?::conn=(\S+))?\s+-\s+(.*)", line.strip())
                if m and m.group(1) != "demo":
                    drv = m.group(1) + (f":conn={m.group(2)}" if m.group(2) else "")
                    out.append({"id": f"logic:{drv}", "kind": "logic", "label": m.group(3)[:80],
                                "ops": ["logic_capture"]})
        except BridgeError:
            pass
        if TEST:
            out.append({"id": "logic:demo", "kind": "logic", "label": "TEST sigrok demo device",
                        "ops": ["logic_capture"]})
    out += _android_devices()
    out.append({"id": "host", "kind": "host", "label": f"this machine ({socket.gethostname()})", "ops": ["host_info"]})
    return out


def _android_devices() -> list[dict]:
    """Android phones over USB debugging (adb). Only phones that authorised this machine are usable."""
    if not shutil.which("adb"):
        return []
    try:
        rc, o, _ = sh(["adb", "devices", "-l"], timeout=20)
    except BridgeError:
        return []
    out = []
    for line in o.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2 or not re.fullmatch(r"[A-Za-z0-9._:-]+", parts[0]):
            continue
        serial, state = parts[0], parts[1]
        model = next((p.split(":", 1)[1] for p in parts if p.startswith("model:")), "Android device")
        if state == "device":
            out.append({"id": f"android:{serial}", "kind": "android", "label": f"{model} (USB debugging)",
                        "serial": serial, "ops": ["android_info", "android_screenshot", "apk_install"]})
        else:
            out.append({"id": f"android:{serial}", "kind": "android", "serial": serial, "ops": [],
                        "label": f"{model}: {state} (unlock the phone and allow USB debugging for this computer)"})
    return out


def find_device(dev_id: str) -> dict:
    for d in devices():
        if d["id"] == dev_id:
            return d
    raise BridgeError(f"device '{dev_id}' is not connected to the bridge (unplugged? call devices again)")


# ---------------------------------------------------------------- jobs

class Job:
    def __init__(self, op, dev, params, data):
        self.id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.op, self.dev, self.params, self.data = op, dev, params, data
        self.dir = JOBS_DIR / self.id
        self.dir.mkdir(parents=True)
        self.state = {"id": self.id, "op": op, "device": dev["id"], "params": params, "status": "running",
                      "progress": None, "message": "", "files": [], "started": time.time(), "finished": None}
        self.proc = None
        self.cancelled = False

    def log(self, msg):
        self.state["message"] = msg[-2000:]

    def popen(self, cmd, **kw):
        if self.cancelled:
            raise BridgeError("cancelled")
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     errors="replace", start_new_session=True, **kw)
        return self.proc

    def run(self, cmd, timeout=600, **kw) -> str:
        p = self.popen(cmd, **kw)
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            raise BridgeError(f"{cmd[0]} did not finish within {timeout}s")
        if self.cancelled:
            raise BridgeError("cancelled")
        if p.returncode != 0:
            raise BridgeError(f"{os.path.basename(cmd[0])} failed (exit {p.returncode}): {out.strip()[-800:]}")
        return out

    def file(self, name) -> Path:
        return self.dir / name

    def done_files(self):
        self.state["files"] = [{"name": f.name, "size": f.stat().st_size, "sha256": sha256_file(f)}
                               for f in sorted(self.dir.iterdir()) if f.is_file() and f.name != "upload.bin"]


def start_job(op, dev_id, params, approved, data):
    if op not in OPS:
        raise BridgeError(f"unknown operation '{op}'. Operations: {', '.join(OPS)}")
    risk, kind = OPS[op]
    if risk != "read":
        if not ALLOW_WRITES:
            raise BridgeError("this bridge is configured read-only (allow_writes=false)")
        if not approved:
            raise BridgeError(f"{op} is a {risk} operation and needs the user's approval")
    dev = find_device(dev_id)
    if kind and dev["kind"] != kind:
        raise BridgeError(f"{op} works on {kind} devices; {dev_id} is {dev['kind']}")
    if op not in dev["ops"]:
        raise BridgeError(f"{op} is not available for {dev_id} (available: {', '.join(dev['ops'])})")
    if dev.get("protected") and op != "smart":
        raise BridgeError(f"{dev_id} is protected: {dev.get('why_protected')}")
    with LOCK:
        if dev_id in BUSY and JOBS[BUSY[dev_id]].state["status"] == "running":
            raise BridgeError(f"{dev_id} is busy with job {BUSY[dev_id]}")
        job = Job(op, dev, params, data)
        JOBS[job.id] = job
        BUSY[dev_id] = job.id
    audit(event="start", job=job.id, op=op, device=dev_id, risk=risk, params=params,
          upload_sha256=hashlib.sha256(data).hexdigest() if data else None)
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return job.state


def _run_job(job: Job):
    try:
        globals()["op_" + job.op](job, job.dev, job.params)
        job.done_files()
        job.state["status"] = "done"
    except BridgeError as e:
        job.state["status"] = "cancelled" if job.cancelled else "failed"
        job.log(str(e))
    except Exception as e:  # bug: report, never crash the bridge
        job.state["status"] = "failed"
        job.log(f"{type(e).__name__}: {e}")
    finally:
        job.state["finished"] = time.time()
        try:
            if not job.state["files"]:
                job.done_files()
        except OSError:
            pass
        (job.dir / "state.json").write_text(json.dumps(job.state))
        audit(event="end", job=job.id, op=job.op, device=job.dev["id"], status=job.state["status"],
              message=job.state["message"][-300:], files=job.state["files"])
        with LOCK:
            BUSY.pop(job.dev["id"], None)


# ---------------------------------------------------------------- operations: disks

def _devpath(dev) -> str:
    if dev.get("path"):
        return dev["path"]
    return "/dev/disk/by-id/" + dev["id"].split(":", 1)[1]


def op_smart(job, dev, p):
    o = helper("smart", _devpath(dev), timeout=120)
    job.file("smart.json").write_text(o)
    try:
        d = json.loads(o)
        st = d.get("smart_status", {}).get("passed")
        job.log(f"SMART overall: {'PASSED' if st else 'FAILED' if st is False else 'unknown'}")
    except ValueError:
        job.log("smartctl output saved")


def _map_progress(mapfile: Path, size: int) -> tuple[float, int, int]:
    rescued = bad = 0
    try:
        for line in mapfile.read_text().splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0].startswith("0x") and parts[2] in "?*/-+":
                ln = int(parts[1], 16)
                if parts[2] == "+":
                    rescued += ln
                elif parts[2] == "-":
                    bad += ln
    except (OSError, ValueError):
        pass
    return (rescued / size if size else 0.0), rescued, bad


def op_image(job, dev, p):
    """ddrescue: fast pass first (skips bad areas), then retries (thorough). Source is read-only."""
    src = _devpath(dev)
    size = dev["size"]
    free = shutil.disk_usage(DATA).free
    if size > free - (1 << 30):
        raise BridgeError(f"not enough space on the bridge: image needs {size / 1e9:.1f} GB, "
                          f"{free / 1e9:.1f} GB free in {DATA}")
    test_file = src.startswith("/") and not src.startswith("/dev/")
    if not test_file:
        helper("grant", src)
    img, mp = job.file("disk.img"), job.file("disk.map")
    retries = num(p.get("retries"), 0, 10, "retries", 1)
    try:
        passes = [["ddrescue", "-n", src, str(img), str(mp)]]
        if retries:
            passes.append(["ddrescue", "-d" if not test_file else "-v", f"-r{retries}", src, str(img), str(mp)])
        for i, cmd in enumerate(passes):
            proc = job.popen(cmd)
            while proc.poll() is None:
                frac, ok, bad = _map_progress(mp, size)
                job.state["progress"] = round(frac * 100, 2)
                job.log(f"pass {i + 1}/{len(passes)}: {ok / 1e9:.2f} of {size / 1e9:.2f} GB read, "
                        f"{bad / 1e6:.2f} MB unreadable so far")
                time.sleep(2)
            if job.cancelled:
                raise BridgeError("cancelled (the map file keeps what was read; a new image starts over)")
            if proc.returncode not in (0,):
                raise BridgeError(f"ddrescue failed: {proc.stdout.read()[-800:]}")
    finally:
        if not test_file:
            try:
                helper("revoke", src)
            except BridgeError:
                pass
    frac, ok, bad = _map_progress(mp, size)
    job.state["progress"] = 100.0
    job.log(f"imaged {ok} of {size} bytes ({frac * 100:.3f}%), {bad} bytes unreadable"
            + (" (unreadable areas are zero-filled; disk.map lists them)" if bad else ""))


def op_host_info(job, dev, p):
    for name, fn in (("dmidecode.txt", lambda: helper("dmidecode")),
                     ("acpidump.txt", lambda: helper("acpidump", timeout=120)),
                     ("lspci.txt", lambda: sh(["lspci", "-nnk", "-vv"], timeout=60)[1]),
                     ("lsusb.txt", lambda: sh(["lsusb", "-v"], timeout=60)[1] or sh(["lsusb"])[1]),
                     ("sensors.json", lambda: sh(["sensors", "-j"], timeout=30)[1]),
                     ("lsblk.json", lambda: sh(["lsblk", "-J", "-O"], timeout=30)[1])):
        try:
            job.file(name).write_text(fn())
        except BridgeError as e:
            job.file(name + ".error").write_text(str(e))
    job.log("host inventory saved (acpidump.txt can be decompiled with extract method acpi)")


# ---------------------------------------------------------------- operations: serial

def _serial(dev, baud):
    try:
        import serial
    except ImportError:
        raise BridgeError("pyserial is not installed on the bridge (apt install python3-serial)")
    try:
        return serial.Serial(dev["path"], baudrate=baud, timeout=0.2)
    except (serial.SerialException, OSError) as e:
        raise BridgeError(f"cannot open {dev['path']}: {e}")


def _read_for(s, seconds, job) -> bytes:
    buf = bytearray()
    end = time.time() + seconds
    while time.time() < end and not job.cancelled and len(buf) < (16 << 20):
        buf += s.read(4096)
    return bytes(buf)


def _baud(p):
    b = num(p.get("baud"), 50, 4000000, "baud", 115200)
    return b


def op_serial_capture(job, dev, p):
    secs = num(p.get("seconds"), 1, 3600, "seconds", 15)
    with _serial(dev, _baud(p)) as s:
        data = _read_for(s, secs, job)
    job.file("serial.bin").write_bytes(data)
    job.log(f"captured {len(data)} bytes in {secs}s at {_baud(p)} baud"
            + ("" if data else " (nothing: wrong pins/baud, no common ground, or the device was quiet; "
               "power-cycle the device during the capture to catch its boot log)"))


def _score(data: bytes) -> float:
    if len(data) < 16:
        return 0.0
    good = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13))
    return good / len(data)


def op_serial_autobaud(job, dev, p):
    each = num(p.get("seconds_each"), 1, 30, "seconds_each", 3)
    rows, best = [], (0.0, None, b"")
    for i, baud in enumerate(BAUDS[:12]):
        if job.cancelled:
            raise BridgeError("cancelled")
        job.state["progress"] = round(i / 12 * 100)
        with _serial(dev, baud) as s:
            data = _read_for(s, each, job)
        sc = _score(data)
        rows.append(f"{baud:>8}  {len(data):>7} bytes  {sc * 100:5.1f}% printable")
        if sc > best[0] or (sc == best[0] and len(data) > len(best[2])):
            best = (sc, baud, data)
    job.file("autobaud.txt").write_text("\n".join(rows) + "\n")
    if best[1] and best[0] > 0.85:
        job.file(f"serial_{best[1]}.bin").write_bytes(best[2])
        job.log(f"best baud {best[1]} ({best[0] * 100:.0f}% printable). The device must be sending during the "
                "test (power-cycle it to get a boot log)")
    else:
        job.log("no baud rate gave readable text; check TX/RX/GND wiring and voltage (3.3 V vs 1.8 V), and that "
                "the device is sending during the test (power-cycle it)")


def _unescape(t: str) -> bytes:
    return t.encode("utf-8").decode("unicode_escape").encode("latin-1")


def op_serial_send(job, dev, p):
    text = p.get("data") or ""
    if not text:
        raise BridgeError("data is required (text to send; \\r, \\n, \\x03 escapes allowed)")
    secs = num(p.get("seconds"), 1, 600, "seconds", 5)
    raw = _unescape(text)
    with _serial(dev, _baud(p)) as s:
        pre = s.read(65536)
        s.write(raw)
        s.flush()
        data = _read_for(s, secs, job)
    job.file("transcript.bin").write_bytes(b"--- sent ---\n" + raw + b"\n--- received ---\n" + data)
    job.log(f"sent {len(raw)} bytes, received {len(data)} bytes in {secs}s"
            + (f" ({len(pre)} bytes were already waiting and are not included)" if pre else ""))


# ---------------------------------------------------------------- operations: logic analyzer

def op_logic_capture(job, dev, p):
    drv = dev["id"].split(":", 1)[1]
    rate = str(p.get("samplerate") or "1m")
    if not re.fullmatch(r"\d+(\.\d+)?\s*[kKmM]?(hz|Hz)?", rate):
        raise BridgeError("samplerate like 1m, 24m, 500k")
    cmd = ["sigrok-cli", "-d", drv, "--config", f"samplerate={rate}", "-o", str(job.file("capture.sr"))]
    if p.get("seconds"):
        cmd += ["--time", f"{num(p.get('seconds'), 1, 120, 'seconds') * 1000}"]
    else:
        cmd += ["--samples", str(num(p.get("samples"), 1000, 200_000_000, "samples", 1_000_000))]
    ch = str(p.get("channels") or "")
    if ch:
        if not re.fullmatch(r"[\w,\-]+", ch):
            raise BridgeError("channels like D0,D1 or 0-3")
        cmd += ["--channels", ch]
    trig = str(p.get("trigger") or "")
    if trig:
        if not re.fullmatch(r"[\w]+=[01rfec](,[\w]+=[01rfec])*", trig):
            raise BridgeError("trigger like D0=f (f falling, r rising, 0, 1, e either edge)")
        cmd += ["--triggers", trig, "--wait-trigger"]
    out = job.run(cmd, timeout=300)
    job.log(f"saved capture.sr ({job.file('capture.sr').stat().st_size} bytes). Decode it in RE Bench with "
            "the sigrok tool. " + out.strip()[-300:])


# ---------------------------------------------------------------- operations: I2C

def _bus(dev) -> str:
    return dev["id"].split(":", 1)[1]


def op_i2c_scan(job, dev, p):
    out = job.run(["i2cdetect", "-y", "-r", _bus(dev)], timeout=60)
    job.file("i2c_scan.txt").write_text(out)
    found = re.findall(r"\b([0-7][0-9a-f])\b", "\n".join(l.split(":", 1)[1] for l in out.splitlines()[1:] if ":" in l))
    job.log(f"devices answering: {', '.join('0x' + x for x in found) or 'none'}")


def op_i2c_dump(job, dev, p):
    addr = num(p.get("address"), 0x03, 0x77, "address")
    out = job.run(["i2cdump", "-y", _bus(dev), hex(addr), "b"], timeout=60)
    job.file(f"i2c_{addr:02x}.txt").write_text(out)
    job.log(f"dumped 256 registers of 0x{addr:02x} (byte reads)")


# ---------------------------------------------------------------- operations: SPI flash

def _prog(dev) -> list[str]:
    prog = dev["id"].split(":", 1)[1]
    if prog == "dummy":
        t = CFG["test_flash"]
        prog = f"dummy:emulate={t['chip']},image={t['image']}"
    return ["flashrom", "-p", prog]


def _chip_args(p) -> list[str]:
    c = str(p.get("chip") or "")
    if c and not re.fullmatch(r"[\w .()/,-]+", c):
        raise BridgeError("chip must be a flashrom chip name")
    return ["-c", c] if c else []


def _flash_read_twice(job, dev, p, name) -> Path:
    base = _prog(dev) + _chip_args(p)
    probe = job.run(base, timeout=120) if not p.get("chip") else ""
    if "Multiple flash chip definitions match" in probe:
        names = re.findall(r'"([^"]+)"', probe.split("Multiple flash chip definitions match")[1])
        raise BridgeError(f"flashrom matched several chip types; repeat with chip=<one of {names[:6]}>")
    reads = []
    for i in range(3):
        f = job.file(f"read{i + 1}.bin")
        job.log(f"reading flash ({i + 1})")
        job.run(base + ["-r", str(f)], timeout=1800)
        reads.append(f)
        if i >= 1 and sha256_file(reads[-1]) == sha256_file(reads[-2]):
            break
    else:
        raise BridgeError("three reads of the flash gave different data: the clip or wiring is unreliable "
                          "(re-seat the clip, power the board off, shorter wires); files read1-3.bin kept")
    final = job.file(name)
    reads[-1].rename(final)
    for f in reads[:-1]:
        f.unlink(missing_ok=True)
    m = re.search(r'Found \S+ flash chip "([^"]+)" \((\d+) kB', probe)
    job.state["chip"] = m.group(1) if m else p.get("chip")
    return final


def op_spi_flash_read(job, dev, p):
    f = _flash_read_twice(job, dev, p, "flash.bin")
    job.log(f"read {f.stat().st_size} bytes{' from ' + job.state['chip'] if job.state.get('chip') else ''}, "
            "two identical reads (sha256 " + sha256_file(f)[:16] + "...)")


def op_spi_flash_write(job, dev, p):
    if not job.data:
        raise BridgeError("no image sent to write")
    backup = _flash_read_twice(job, dev, p, "backup_before_write.bin")
    if len(job.data) != backup.stat().st_size:
        raise BridgeError(f"image is {len(job.data)} bytes but the chip holds {backup.stat().st_size}; nothing "
                          "was written (backup_before_write.bin saved)")
    new = job.file("upload.bin")
    new.write_bytes(job.data)
    job.log("writing (flashrom erases only changed blocks and verifies afterwards)")
    out = job.run(_prog(dev) + _chip_args(p) + ["-w", str(new)], timeout=3600)
    job.file("write_log.txt").write_text(out)
    if "VERIFIED" not in out:
        raise BridgeError("flashrom did not report VERIFIED; restore backup_before_write.bin. " + out[-600:])
    job.log("written and VERIFIED. The original contents are in backup_before_write.bin")


# ---------------------------------------------------------------- operations: SWD / JTAG (OpenOCD)

def _ocd_scripts() -> Path:
    for d in ("/usr/share/openocd/scripts", "/usr/local/share/openocd/scripts"):
        if Path(d).is_dir():
            return Path(d)
    raise BridgeError("openocd is not installed on the bridge")


def _ocd_base(dev, p) -> list[str]:
    itf = dev["id"].split(":", 1)[1]
    tgt = str(p.get("target") or "")
    scripts = _ocd_scripts()
    if not re.fullmatch(r"[\w.-]+", tgt) or not (scripts / "target" / f"{tgt}.cfg").exists():
        names = sorted(x.stem for x in (scripts / "target").glob("*.cfg"))
        hint = [n for n in names if tgt and tgt[:5].lower() in n.lower()][:12] or names[:20]
        raise BridgeError(f"target must be an OpenOCD target config name, e.g. {', '.join(hint)}")
    cmd = ["openocd", "-f", f"interface/{itf}.cfg"]
    if itf in ("stlink", "cmsis-dap", "jlink"):
        cmd += ["-c", "transport select " + ("hla_swd" if itf == "stlink" and not p.get("dapdirect") else "swd")]
    speed = num(p.get("speed_khz"), 5, 24000, "speed_khz", 1000)
    return cmd + ["-f", f"target/{tgt}.cfg", "-c", f"adapter speed {speed}"]


def op_swd_regs(job, dev, p):
    out = job.run(_ocd_base(dev, p) + ["-c", "init", "-c", "halt", "-c", "reg", "-c", "resume", "-c", "shutdown"],
                  timeout=60)
    job.file("registers.txt").write_text(out)
    job.log("halted the CPU, read the registers, resumed it")


def op_swd_dump(job, dev, p):
    addr = num(p.get("address"), 0, 0xFFFFFFFF, "address")
    ln = num(p.get("length"), 4, 64 << 20, "length")
    f = job.file(f"mem_{addr:08x}_{ln:x}.bin")
    out = job.run(_ocd_base(dev, p) + ["-c", "init", "-c", "halt", "-c", f"dump_image {f} {addr:#x} {ln:#x}",
                                         "-c", "resume", "-c", "shutdown"], timeout=1800)
    job.file("openocd.log").write_text(out)
    if not f.exists():
        raise BridgeError("no data dumped (read protection enabled? wrong target?): " + out[-600:])
    job.log(f"dumped {f.stat().st_size} bytes from {addr:#x}"
            + (". Many bytes are 0x00/0xFF only: readout protection may hide the real contents"
               if len(set(f.read_bytes()[:4096])) <= 1 else ""))


def op_swd_program(job, dev, p):
    if not job.data:
        raise BridgeError("no image sent to program")
    addr = num(p.get("address"), 0, 0xFFFFFFFF, "address")
    backup = job.file(f"backup_{addr:08x}.bin")
    out = job.run(_ocd_base(dev, p) + ["-c", "init", "-c", "reset halt",
                                         "-c", f"dump_image {backup} {addr:#x} {len(job.data):#x}", "-c", "shutdown"],
                  timeout=1800)
    if not backup.exists() or backup.stat().st_size != len(job.data):
        raise BridgeError("could not back up the current contents first, so nothing was written: " + out[-600:])
    new = job.file("upload.bin")
    new.write_bytes(job.data)
    out = job.run(_ocd_base(dev, p) + ["-c", f"program {new} {addr:#x} verify reset exit"], timeout=1800)
    job.file("program_log.txt").write_text(out)
    if "Verified OK" not in out and "verified" not in out.lower():
        raise BridgeError("programming was not verified; the backup is " + backup.name + ". " + out[-600:])
    job.log(f"programmed {len(job.data)} bytes at {addr:#x}, verified, reset. Previous contents: {backup.name}")


# ---------------------------------------------------------------- operations: Android (adb)

def _adb(dev) -> list[str]:
    return ["adb", "-s", dev["serial"]]


def _screencap(job, dev, name="screen.png"):
    r = subprocess.run(_adb(dev) + ["exec-out", "screencap", "-p"], capture_output=True, timeout=30)
    if r.returncode == 0 and r.stdout[:8] == b"\x89PNG\r\n\x1a\n":
        job.file(name).write_bytes(r.stdout)
        return True
    return False


def op_android_info(job, dev, p):
    props = job.run(_adb(dev) + ["shell", "getprop"], timeout=30)
    keep = ("ro.product.model", "ro.product.manufacturer", "ro.build.version.release", "ro.build.version.sdk",
            "ro.product.cpu.abi", "ro.build.display.id")
    lines = [l for l in props.splitlines() if any(f"[{k}]" in l for k in keep)]
    job.file("device.txt").write_text("\n".join(lines) + "\n")
    job.log("; ".join(lines))


def op_android_screenshot(job, dev, p):
    if not _screencap(job, dev):
        raise BridgeError("could not take a screenshot (is the phone unlocked?)")
    job.log("saved screen.png")


def op_apk_install(job, dev, p):
    if not job.data or job.data[:2] != b"PK":
        raise BridgeError("no APK sent (an APK is a zip file)")
    apk = job.file("app.apk")
    apk.write_bytes(job.data)
    out = job.run(_adb(dev) + ["install", "-r", "-t", str(apk)], timeout=300)
    msg = [f"installed: {out.strip()[-200:]}"]
    pkg = str(p.get("package") or "")
    if pkg:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", pkg):
            raise BridgeError("package must be a Java package name like io.rebench.app")
        job.run(_adb(dev) + ["logcat", "-c"], timeout=30)
        job.run(_adb(dev) + ["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"], timeout=60)
        time.sleep(num(p.get("seconds"), 1, 30, "seconds", 4))
        _, o, _ = sh(_adb(dev) + ["shell", "pidof", pkg], timeout=20)
        msg.append(f"launched {pkg}: " + ("running" if o.strip() else "NOT running (crashed or exited)"))
        _, log, _ = sh(_adb(dev) + ["logcat", "-d", "-v", "brief", "AndroidRuntime:E", "ActivityManager:W", "*:S"],
                       timeout=30)
        job.file("logcat.txt").write_text(log)
        if "FATAL EXCEPTION" in log:
            msg.append("CRASH: see logcat.txt")
        if _screencap(job, dev):
            msg.append("screenshot: screen.png")
    job.log(". ".join(msg))


# ---------------------------------------------------------------- HTTP

class H(BaseHTTPRequestHandler):
    server_version = "rebench-bridge/" + VERSION

    def log_message(self, fmt, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _auth(self) -> bool:
        got = self.headers.get("Authorization", "")
        if hmac.compare_digest(got.encode(), f"Bearer {TOKEN}".encode()):
            return True
        self._send(401, {"error": "bad or missing token"})
        return False

    def _job(self, jid) -> Job:
        j = JOBS.get(jid)
        if not j:
            raise BridgeError("no such job")
        return j

    def do_GET(self):
        if not self._auth():
            return
        u = urlparse(self.path)
        parts = [x for x in u.path.split("/") if x]
        try:
            if parts == ["health"]:
                tools = {t: bool(shutil.which(t)) for t in ("ddrescue", "smartctl", "flashrom", "sigrok-cli",
                                                            "openocd", "i2cdetect", "setfacl", "dmidecode")}
                try:
                    import serial  # noqa: F401
                    tools["pyserial"] = True
                except ImportError:
                    tools["pyserial"] = False
                return self._send(200, {"version": VERSION, "host": socket.gethostname(), "test_mode": TEST,
                                        "allow_writes": ALLOW_WRITES, "tools": tools,
                                        "free_bytes": shutil.disk_usage(DATA).free})
            if parts == ["devices"]:
                return self._send(200, {"devices": devices()})
            if len(parts) == 2 and parts[0] == "jobs":
                return self._send(200, self._job(parts[1]).state)
            if len(parts) == 4 and parts[0] == "jobs" and parts[2] == "files":
                j = self._job(parts[1])
                name = parts[3]
                f = j.dir / name
                if "/" in name or name.startswith(".") or not f.is_file() or name == "upload.bin":
                    raise BridgeError("no such file")
                start = int(parse_qs(u.query).get("offset", ["0"])[0])
                size = f.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(max(size - start, 0)))
                self.end_headers()
                with open(f, "rb") as fh:
                    fh.seek(start)
                    shutil.copyfileobj(fh, self.wfile, 1 << 20)
                return
            if parts == ["audit"]:
                n = int(parse_qs(u.query).get("n", ["100"])[0])
                lines = AUDIT.read_text().splitlines()[-n:] if AUDIT.exists() else []
                return self._send(200, {"entries": [json.loads(x) for x in lines]})
            self._send(404, {"error": "not found"})
        except BridgeError as e:
            self._send(400, {"error": str(e)})

    def do_POST(self):
        if not self._auth():
            return
        parts = [x for x in urlparse(self.path).path.split("/") if x]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise BridgeError("request too large")
            body = json.loads(self.rfile.read(n) or b"{}")
            if parts == ["jobs"]:
                data = base64.b64decode(body["data_b64"]) if body.get("data_b64") else None
                st = start_job(str(body.get("op", "")), str(body.get("device", "")), body.get("params") or {},
                               bool(body.get("approved")), data)
                return self._send(200, st)
            if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "cancel":
                j = self._job(parts[1])
                j.cancelled = True
                if j.proc and j.proc.poll() is None:
                    os.killpg(j.proc.pid, signal.SIGINT)
                    threading.Timer(10, lambda: j.proc.poll() is None and os.killpg(j.proc.pid, signal.SIGKILL)).start()
                audit(event="cancel", job=j.id)
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})
        except BridgeError as e:
            self._send(400, {"error": str(e)})
        except (ValueError, KeyError) as e:
            self._send(400, {"error": f"bad request: {e}"})


def main():
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    for d in JOBS_DIR.iterdir():  # finished jobs from before a restart stay downloadable
        try:
            st = json.loads((d / "state.json").read_text())
        except (OSError, ValueError):
            continue
        j = Job.__new__(Job)
        j.id, j.dir, j.state, j.proc, j.cancelled = st["id"], d, st, None, False
        JOBS[j.id] = j
    host, _, port = CFG.get("listen", "127.0.0.1:8765").rpartition(":")
    srv = ThreadingHTTPServer((host, int(port)), H)
    print(f"rebench-bridge {VERSION} listening on {host}:{port} (test_mode={TEST}, allow_writes={ALLOW_WRITES})",
          flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
