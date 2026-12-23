"""RE Bench's connection to virtual machines on this server (libvirt, the same machines Cockpit shows).

It runs in a container of its own, the only one that can reach libvirt. Whoever can use that connection freely owns
the server, so RE Bench never gets it: it can only ask this program for one of a few operations, and only for the
machines named in VM_NAMES. This container has no network; RE Bench reaches it through a socket in a folder that only
the two of them have.
  see its state and screen, turn it on and off, save its state and go back, run a command in it, copy files in and
  out, type and click, and choose its network (none, internet without the home network, or as it is set up).

Commands and files go through the QEMU guest agent, a small program inside the machine (package qemu-guest-agent),
so they need no network and no password. Everything that comes out of a machine is untrusted.

Settings (environment, written by setup.sh): VM_NAMES, the machines RE Bench may use (comma separated); VM_SERVER_IPS,
this server's own addresses, which a machine with "internet only" must not reach either; LIBVIRT_URI; VM_SOCKET."""
import base64
import http.server
import json
import os
import re
import signal
import socketserver
import struct
import sys
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
import zlib

import libvirt
import libvirt_qemu

VERSION = 1
NAMES = [x.strip() for x in os.environ.get("VM_NAMES", "").split(",") if x.strip()]
SERVER_IPS = re.findall(r"\d+\.\d+\.\d+\.\d+", os.environ.get("VM_SERVER_IPS", ""))
URI = os.environ.get("LIBVIRT_URI", "qemu:///system")
SOCKET = os.environ.get("VM_SOCKET", "/vm/sock")
CHUNK = 1 << 20                # of a file on its way out, and the most a request may say
IN_CHUNK = 60 * 1024          # of a file on its way in: libvirt gets stuck on a message of more than 200 KB
MAX_FILE = 1 << 30
OUT_CAP = 400_000             # of each output stream of a command; the end is kept
GUARD = "rebench-internet-only"
AGENT = "org.qemu.guest_agent.0"
STATES = {libvirt.VIR_DOMAIN_RUNNING: "on", libvirt.VIR_DOMAIN_BLOCKED: "on", libvirt.VIR_DOMAIN_PAUSED: "paused",
          libvirt.VIR_DOMAIN_SHUTDOWN: "stopping", libvirt.VIR_DOMAIN_SHUTOFF: "off",
          libvirt.VIR_DOMAIN_CRASHED: "crashed", libvirt.VIR_DOMAIN_PMSUSPENDED: "asleep"}
LIVE = libvirt.VIR_DOMAIN_AFFECT_LIVE

libvirt.registerErrorHandler(lambda *_: None, None)      # errors reach the caller, no need to print them too


class Refused(Exception):
    """Something the caller should read: (message, HTTP status)."""

    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- libvirt

_conn, _conn_lock = None, threading.Lock()
_locks: dict[str, threading.RLock] = {}
_info: dict[str, tuple] = {}          # machine -> (its run id, when, what the guest said about itself)


def conn():
    global _conn
    with _conn_lock:
        if _conn is None or not _conn.isAlive():
            try:
                _conn = libvirt.open(URI)
            except libvirt.libvirtError as e:
                raise Refused(f"the server's virtual machine service does not answer: {e}", 503)
        return _conn


def machine(name: str):
    if name not in NAMES:
        raise Refused(f"'{name}' is not one of the machines RE Bench may use", 404)
    try:
        return conn().lookupByName(name)
    except libvirt.libvirtError:
        raise Refused(f"there is no virtual machine called '{name}' on this server", 404)


def lock(name: str):
    return _locks.setdefault(name, threading.RLock())


def xml(dom, flags=0):
    return ET.fromstring(dom.XMLDesc(flags))


def state(dom) -> str:
    return STATES.get(dom.state()[0], "unknown")


def agent_state(tree) -> str:
    t = next((t for t in tree.findall("devices/channel/target") if t.get("name") == AGENT), None)
    return "no channel" if t is None else "connected" if t.get("state") == "connected" else "not connected"


def agent(dom, command: str, timeout=20, **arguments):
    """One command to the guest agent -> its answer."""
    msg = {"execute": command, **({"arguments": arguments} if arguments else {})}
    with lock(dom.name()):
        try:
            return json.loads(libvirt_qemu.qemuAgentCommand(dom, json.dumps(msg), timeout, 0))["return"]
        except libvirt.libvirtError as e:
            code, text = e.get_error_code(), e.get_error_message() or str(e)
            if code == libvirt.VIR_ERR_AGENT_UNRESPONSIVE or "not connected" in text or "not configured" in text or "disappeared" in text:
                raise Refused("the guest agent in the machine does not answer", 424)
            if "disabled" in text or "CommandNotFound" in text:
                raise Refused(f"the guest agent in the machine is set up to refuse {command}", 403)
            raise Refused(re.sub(r"^.*QEMU agent command '[\w-]+': ", "", text))


def guest(dom) -> dict:
    """What the machine says about itself, asked at most every 30 seconds."""
    kept = _info.get(dom.name())
    if kept and kept[0] == dom.ID() and time.time() - kept[1] < 30:
        return kept[2]
    out = {}
    for key, cmd in (("os", "guest-get-osinfo"), ("net", "guest-network-get-interfaces")):
        try:
            r = agent(dom, cmd, 5)
        except Refused:
            continue
        if key == "os":
            out["os"] = str(r.get("pretty-name") or r.get("name") or "")[:80]
        else:
            out["ip"] = next((a["ip-address"] for i in r if i.get("name") != "lo" for a in i.get("ip-addresses", [])
                              if a.get("ip-address-type") == "ipv4"), None)
    _info[dom.name()] = (dom.ID(), time.time(), out)
    return out


def network(tree) -> str:
    nics = tree.findall("devices/interface")
    if not nics:
        return "none"
    if all(n.find("link") is not None and n.find("link").get("state") == "down" for n in nics):
        return "off"
    return "internet" if all(n.find("filterref") is not None and n.find("filterref").get("filter") == GUARD for n in nics) else "open"


def saved(dom) -> list[dict]:
    out = []
    try:
        now = dom.snapshotCurrent().getName() if dom.hasCurrentSnapshot() else None
        for s in dom.listAllSnapshots():
            t = ET.fromstring(s.getXMLDesc())
            out.append({"name": s.getName(), "title": t.findtext("description") or "", "at": int(t.findtext("creationTime") or 0),
                        "was": "off" if t.findtext("state") == "shutoff" else "on", "ours": s.getName().startswith("rebench-"),
                        "current": s.getName() == now})
    except libvirt.libvirtError:
        pass
    return sorted(out, key=lambda x: -x["at"])


def describe(dom, full=True) -> dict:
    tree, st = xml(dom), state(dom)
    ag = agent_state(tree)
    d = {"name": dom.name(), "state": st, "cpus": int(tree.findtext("vcpu") or 1), "memory_mb": dom.maxMemory() >> 10,
         "agent": ag, "net": network(tree), "screen": tree.find("devices/graphics") is not None}
    if full:
        d["saved"] = saved(dom)
        if st == "on" and ag == "connected":
            d.update(guest(dom))
        try:
            disk = next(x for x in tree.findall("devices/disk") if x.get("device", "disk") == "disk")
            d["disk_mb"] = dom.blockInfo(disk.find("target").get("dev"))[1] >> 20
        except (StopIteration, libvirt.libvirtError, AttributeError):
            pass
    return d


# ---------------------------------------------------------------- its network

def _guard(c, gateway: str):
    """The filter that lets a machine reach the internet but nothing at home: not other devices, not the services on
    this server. Only name lookups and its own address come from the server."""
    drop = "".join(f"<rule action='drop' direction='out' priority='300'><ip dstipaddr='{a}' dstipmask='{m}'/></rule>"
                   for a, m in [("10.0.0.0", 8), ("172.16.0.0", 12), ("192.168.0.0", 16), ("100.64.0.0", 10), ("169.254.0.0", 16)] + [(ip, 32) for ip in SERVER_IPS])
    allow = "".join(f"<rule action='accept' direction='out' priority='200'><ip protocol='{p}' dstipaddr='{gateway}' dstportstart='{n}'/></rule>"
                    for p, n in (("udp", 53), ("tcp", 53), ("udp", 67)))
    try:
        old = f"<uuid>{c.nwfilterLookupByName(GUARD).UUIDString()}</uuid>"
    except libvirt.libvirtError:
        old = ""
    c.nwfilterDefineXML(f"<filter name='{GUARD}' chain='root'>{old}<rule action='drop' direction='out' priority='100'><ipv6/></rule>{allow}{drop}</filter>")


def set_network(dom, mode: str):
    """off: the cable is out. internet: without the home network. open: as the machine is set up. Until it is turned off."""
    if mode not in ("off", "internet", "open"):
        raise Refused("network is off, internet or open", 400)
    nics, asset = xml(dom).findall("devices/interface"), {n.find("mac").get("address"): n for n in xml(dom, libvirt.VIR_DOMAIN_XML_INACTIVE).findall("devices/interface")}
    if not nics and mode == "internet":
        raise Refused("this machine has no network card, so there is no internet in it")
    for nic in nics:
        for tag in ("link", "filterref"):
            for x in nic.findall(tag):
                nic.remove(x)
        if mode == "off":
            ET.SubElement(nic, "link", state="down")
        elif mode == "internet":
            src = nic.find("source")
            net = ET.fromstring(conn().networkLookupByName(src.get("network")).XMLDesc()) if src is not None and src.get("network") else None
            gw = net.find("ip").get("address") if net is not None and net.find("forward") is not None and net.find("forward").get("mode") == "nat" and net.find("ip") is not None else None
            if not gw:
                raise Refused("'internet only' needs a machine on a private (NAT) network, and this one is on another kind")
            _guard(conn(), gw)
            ET.SubElement(nic, "filterref", filter=GUARD)
            ET.SubElement(nic, "link", state="up")
        else:
            was = asset.get(nic.find("mac").get("address"))
            for tag in ("link", "filterref"):
                nic.extend(was.findall(tag) if was is not None else [])
            if nic.find("link") is None:
                ET.SubElement(nic, "link", state="up")
        dom.updateDeviceFlags(ET.tostring(nic, encoding="unicode"), LIVE)
    if nics and mode != "open" and network(xml(dom)) != mode:
        raise Refused(f"the machine's network could not be set to '{mode}'")


# ---------------------------------------------------------------- on, off, saved states

def start(dom, net=None):
    t0 = time.time()
    while (st := state(dom)) == "stopping" and time.time() - t0 < 20:       # the last moment of being turned off
        time.sleep(0.2)
    if st == "on":
        if net:
            set_network(dom, net)
        return
    if st in ("paused", "asleep"):
        if net:
            set_network(dom, net)
        dom.resume() if st == "paused" else dom.pMWakeup()
        return
    if st not in ("off", "crashed"):
        raise Refused(f"the machine is {st}; try again in a moment")
    dom.createWithFlags(libvirt.VIR_DOMAIN_START_PAUSED if net else 0)
    if net:                              # its network is settled before its first instruction runs
        try:
            set_network(dom, net)
        except (Refused, libvirt.libvirtError):
            dom.destroy()
            raise
        dom.resume()


def stop(dom, force=False, wait=60):
    if state(dom) == "off":
        return
    if force:
        dom.destroy()
        return
    asked = False
    for flag in (libvirt.VIR_DOMAIN_SHUTDOWN_GUEST_AGENT, libvirt.VIR_DOMAIN_SHUTDOWN_ACPI_POWER_BTN):
        try:
            dom.shutdownFlags(flag)
            asked = True
            break
        except libvirt.libvirtError:
            continue
    if not asked:
        raise Refused("the machine does not react to being asked to shut down")
    t0 = time.time()
    while state(dom) != "off" and time.time() - t0 < wait:
        time.sleep(0.5)


def save(dom, name: str, title: str):
    if not re.fullmatch(r"rebench-[a-z0-9-]{1,60}", name):
        raise Refused("bad name", 400)
    for x in dom.listAllSnapshots():
        if x.getName() == name:
            x.delete()
    t = ET.Element("domainsnapshot")
    ET.SubElement(t, "name").text = name
    ET.SubElement(t, "description").text = " ".join(str(title or "").split())[:200]
    dom.snapshotCreateXML(ET.tostring(t, encoding="unicode"), 0)


def back(dom, name: str):
    try:
        s = dom.snapshotLookupByName(name)
    except libvirt.libvirtError:
        raise Refused("that saved state is gone", 404)
    dom.revertToSnapshot(s, 0)
    _info.pop(dom.name(), None)
    for _ in range(10 if state(dom) == "on" else 0):        # its clock stood still in the meantime
        try:
            now = time.time()
            dom.setTime({"seconds": int(now), "nseconds": int(now % 1 * 1e9)})
            break
        except libvirt.libvirtError as e:
            if "hwclock" in str(e):         # a small system without that program: its time is right now all the same
                break
            time.sleep(0.5)


def forget(dom, name: str):
    if not name.startswith("rebench-"):
        raise Refused("RE Bench only deletes states it saved itself")
    try:
        dom.snapshotLookupByName(name).delete()
    except libvirt.libvirtError as e:
        if e.get_error_code() != libvirt.VIR_ERR_NO_DOMAIN_SNAPSHOT:
            raise


# ---------------------------------------------------------------- commands

# Runs one command, keeps its output in files (so a program left running in the background does not hold things up),
# ends it when its time is over, and prints the sizes and the ends of both outputs. As root, or in the session of
# the person who is logged in to the desktop. The shell gets this script and the command as its input and the command goes into a file, so neither
# is in the list of processes: "pkill -f test.py" would end the very shell that runs it, and "pgrep -f test.py" always find something.
RUN = r"""{ shift; id=$1; w=$2; t=$3; cap=$4; how=$5
umask 022; mkdir -p "$w" /run/rebench && cd "$w" || exit 97
d=/run/rebench/$id; mkdir "$d" || exit 97
cat >"$d/c" <<'REBENCH-@ID@'
@COMMAND@
REBENCH-@ID@
export HOME=/root LANG=C.UTF-8 TERM=dumb NO_COLOR=1 PAGER=cat SYSTEMD_PAGER=cat DEBIAN_FRONTEND=noninteractive
export PYTHONUNBUFFERED=1      # what a program printed is there also when it had to be stopped
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin
sh=$(command -v bash || echo sh); in=
[ -d /run/systemd/system ] && command -v systemd-run >/dev/null && in="systemd-run --scope --quiet --collect --unit=rebench-$id"
# newer versions would fill in ${…} themselves, before the shell sees it
[ -n "$in" ] && systemd-run --help 2>/dev/null | grep -q -e --expand-environment && in="$in --expand-environment=no"
if [ "$how" = desktop ]; then
  u=$(for s in $(loginctl list-sessions --no-legend 2>/dev/null | awk '{print $1}'); do
    eval "$(loginctl show-session "$s" -p Name -p Type -p Class -p State | sed 's/=\(.*\)/="\1"/')"
    case "$Type:$Class:$State" in wayland:user:active|x11:user:active) echo "$Name"; break;; esac; done)
  n=$(id -u "${u:-nobody}"); set -- /run/user/$n/wayland-* /tmp/.X11-unix/X*      # is there a screen to open a window on yet?
  if [ -z "$u" ] || ! { [ -e "$1" ] || [ -e "${2:-}" ] || [ -e "${3:-}" ]; }; then
    rm -rf "$d"; new=                                # is somebody about to be, because it has only just started?
    at=$(systemctl show display-manager -p ActiveEnterTimestampMonotonic --value 2>/dev/null); up=$(cut -d. -f1 /proc/uptime)
    [ $((up - ${at:-0} / 1000000)) -lt 60 ] && new=", but it has only just started"
    [ "$(systemctl show display-manager -p LoadState --value 2>/dev/null)" = loaded ] || new=      # it has no desktop
    case $(systemctl show display-manager -p Id --value 2>/dev/null) in gdm*)
      grep -qsiE '^\s*(Automatic|Timed)LoginEnable\s*=\s*(true|1|yes)' /etc/gdm3/custom.conf /etc/gdm3/daemon.conf /etc/gdm/custom.conf || new=;; esac
    echo "nobody is logged in to the desktop of the machine$new" >&2; exit 98; fi
  export XDG_RUNTIME_DIR=/run/user/$n DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$n/bus
  chmod 755 "$d"
  # a desktop that has just started has not told its programs yet which screen is theirs: then it is the one that is there
  $in runuser -u "$u" -- bash -c 'set -a; eval "$(systemctl --user show-environment)"
    for s in "$XDG_RUNTIME_DIR"/wayland-*; do [ -n "$WAYLAND_DISPLAY" ] || [ ! -S "$s" ] || WAYLAND_DISPLAY=${s##*/}; done
    for s in /tmp/.X11-unix/X*; do [ -n "$DISPLAY" ] || [ ! -S "$s" ] || DISPLAY=:${s##*X}; done
    set +a; exec timeout -k 5 "$1" bash "$2"' x "$t" "$d/c" >"$d/o" 2>"$d/e" </dev/null; rc=$?
else
  $in timeout -k 5 "$t" "$sh" "$d/c" >"$d/o" 2>"$d/e" </dev/null; rc=$?
fi
echo "$(wc -c <"$d/o") $(wc -c <"$d/e")"; tail -c "$cap" "$d/o"; tail -c "$cap" "$d/e" >&2; rm -rf "$d"; exit $rc; }
"""


def run(dom, command: str, folder: str, timeout: int, desktop: bool) -> dict:
    if not command.strip() or len(command) > 60_000 or "\0" in command:
        raise Refused("the command is empty or too long; put a long script into a file and copy it in", 400)
    if not re.fullmatch(r"/[A-Za-z0-9._/-]{1,200}", folder) or ".." in folder:
        raise Refused("bad folder", 400)
    jid = uuid.uuid4().hex[:12]
    script = RUN.replace("@ID@", jid).replace("@COMMAND@", command, 1)
    r = agent(dom, "guest-exec", path="/bin/sh", arg=["-s", "rebench", jid, folder, str(max(1, min(3600, timeout))), str(OUT_CAP), "desktop" if desktop else "root"],
              **{"input-data": base64.b64encode(script.encode()).decode(), "capture-output": True})
    return {"id": f"{r['pid']}-{jid}"}


def result(dom, job: str) -> dict:
    m = re.fullmatch(r"(\d{1,9})-[0-9a-f]{12}", job)
    if not m:
        raise Refused("bad job", 400)
    r = agent(dom, "guest-exec-status", pid=int(m[1]))
    if not r.get("exited"):
        return {"done": False}
    out, err = (base64.b64decode(r.get(k) or "") for k in ("out-data", "err-data"))
    head, _, body = out.partition(b"\n")
    sizes = [int(x) for x in head.split()] if re.fullmatch(rb"\s*\d+\s+\d+\s*", head) else None
    text = lambda b: b.decode("utf-8", "replace")
    return {"done": True, "code": r.get("exitcode"), "signal": r.get("signal"), "out": text(body if sizes else out), "err": text(err),
            "left_out": [max(0, sizes[0] - OUT_CAP), max(0, sizes[1] - OUT_CAP)] if sizes else [0, 0]}


def end_all(dom):
    """Ends every command RE Bench started, with everything those started."""
    agent(dom, "guest-exec", path="/bin/sh", arg=["-c", "systemctl stop 'rebench-*.scope' 2>/dev/null || pkill -f 'sh -s rebench'"])


# ---------------------------------------------------------------- files

def _guest_path(path: str) -> str:
    if not path.startswith("/") or "\0" in path or len(path) > 1000:
        raise Refused("a path in the machine starts with /", 400)
    return path


def put_file(dom, path: str, body, size: int, run_it: bool):
    if size > MAX_FILE:
        raise Refused("the file is larger than 1 GB", 413)
    h = agent(dom, "guest-file-open", path=_guest_path(path), mode="wb")
    try:
        left = size
        while left:
            part = body.read(min(IN_CHUNK, left))
            if not part:
                raise Refused("the upload broke off", 400)
            left -= len(part)
            while part:
                n = agent(dom, "guest-file-write", handle=h, **{"buf-b64": base64.b64encode(part).decode()})["count"]
                if not n:
                    raise Refused("the machine's disk is full")
                part = part[n:]
    finally:
        agent(dom, "guest-file-close", handle=h)
    if run_it:
        agent(dom, "guest-exec", path="/bin/chmod", arg=["755", path])


def read_file(dom, path: str):
    """The file's content, piece by piece. The first piece is read right away, so a wrong path is an error, not an empty file."""
    h = agent(dom, "guest-file-open", path=_guest_path(path), mode="rb")

    def pieces():
        total, end = 0, False
        try:
            while not end:
                r = agent(dom, "guest-file-read", handle=h, count=CHUNK)
                part, end = base64.b64decode(r.get("buf-b64") or ""), r.get("eof") or not r.get("count")
                total += len(part)
                if total > MAX_FILE:
                    raise Refused("the file is larger than 1 GB", 413)
                yield part
        finally:
            agent(dom, "guest-file-close", handle=h)
    it = pieces()
    return next(it), it


# ---------------------------------------------------------------- screen, keys, mouse

def png(w: int, h: int, rgb: bytes) -> bytes:
    part = lambda k, d: struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d))
    rows = b"".join(b"\0" + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + part(b"IDAT", zlib.compress(rows, 6)) + part(b"IEND", b"")


def screen(dom) -> bytes:
    if state(dom) != "on":
        raise Refused("the machine is off")
    st = conn().newStream()
    dom.screenshot(st, 0)
    data = b""
    while part := st.recv(1 << 18):
        data += part
        if len(data) > 200 << 20:
            st.abort()
            raise Refused("the picture is too big")
    st.finish()
    m = re.match(rb"P6\s+(?:#.*\n)?(\d+)\s+(\d+)\s+255\s", data)
    if m:
        w, h = int(m[1]), int(m[2])
        return png(w, h, data[m.end():m.end() + w * h * 3])
    if not data.startswith(b"\x89PNG"):
        raise Refused("the machine has no picture to show")
    return data


# Linux key codes of a US keyboard, row by row, and the characters that need shift
CODES = {c: first + i for first, row in ((2, "1234567890-="), (16, "qwertyuiop[]"), (30, "asdfghjkl;'`"), (43, "\\zxcvbnm,./")) for i, c in enumerate(row)}
CODES.update({" ": 57, "\n": 28, "\t": 15})
SHIFTED = dict(zip('!@#$%^&*()_+{}:"~|<>?', "1234567890-=[];'`\\,./"))
KEYS = {"enter": 28, "return": 28, "tab": 15, "escape": 1, "esc": 1, "backspace": 14, "delete": 111, "space": 57, "up": 103, "down": 108, "left": 105,
        "right": 106, "home": 102, "end": 107, "pageup": 104, "pagedown": 109, "insert": 110, "ctrl": 29, "control": 29, "alt": 56, "shift": 42,
        "super": 125, "meta": 125, "win": 125, "menu": 127, **{f"f{i}": 58 + i for i in range(1, 11)}, "f11": 87, "f12": 88, "print": 99, "printscreen": 99,
        "prtsc": 99, "pause": 119, "capslock": 58, "numlock": 69, "scrolllock": 70, "kpenter": 96, "altgr": 100, "del": 111, "ins": 110, "pgup": 104, "pgdn": 109,
        "cmd": 125, "arrowup": 103, "arrowdown": 108, "arrowleft": 105, "arrowright": 106}
SPELLED = {"plus": "+", "minus": "-", "equal": "=", "comma": ",", "period": ".", "slash": "/", "backslash": "\\"}


def codes_of(c: str) -> list[int] | None:
    """The keys to press for one character, or None if a US keyboard doesn't have it."""
    if c.lower() in CODES:
        return ([42] if c != c.lower() else []) + [CODES[c.lower()]]
    return [42, CODES[SHIFTED[c]]] if c in SHIFTED else None


def press(dom, codes: list[int]):
    dom.sendKey(libvirt.VIR_KEYCODE_SET_LINUX, 12, codes, len(codes), 0)
    time.sleep(0.016)


def chord(dom, name: str):
    parts = [p for p in name.strip().split("+") if p] or ["+"]
    codes = []
    for p in parts:
        p = SPELLED.get(p.lower(), p)
        c = [KEYS[p.lower().replace("_", "")]] if p.lower().replace("_", "") in KEYS else codes_of(p if len(parts) == 1 else p.lower()) if len(p) == 1 else None
        if not c:
            raise Refused(f"unknown key '{p}' (e.g. Return, Tab, Escape, F5, ctrl+s)", 400)
        codes += [x for x in c if x not in codes]
    press(dom, codes)


BUTTONS = {"click": ("left", 1), "double": ("left", 2), "triple": ("left", 3), "right": ("right", 1), "middle": ("middle", 1), "move": ("", 0)}
HOLD = {"ctrl": "ctrl", "control": "ctrl", "shift": "shift", "alt": "alt", "super": "meta_l", "meta": "meta_l", "win": "meta_l"}


def place(size, v) -> tuple[int, int]:
    x, y = int(v[0]), int(v[1])
    if not (0 <= x < size[0] and 0 <= y < size[1]):
        raise Refused(f"{x},{y} is outside the screen ({size[0]} x {size[1]})", 400)
    return x, y


def pointer(dom, size):
    """The mouse: go(x, y) moves it, button(name, down) presses one or lets it go; key(name, down) does the same with a key that is held meanwhile."""
    def send(*events):
        libvirt_qemu.qemuMonitorCommand(dom, json.dumps({"execute": "input-send-event", "arguments": {"events": list(events)}}), 0)
        time.sleep(0.04)
    return (lambda x, y: send(*({"type": "abs", "data": {"axis": a, "value": round(v * 32767 / max(1, n - 1))}} for a, v, n in (("x", x, size[0]), ("y", y, size[1])))),
            lambda name, down: send({"type": "btn", "data": {"down": down, "button": name}}),
            lambda name, down: send({"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": name}}}))


def drag(go, button, start, end):
    go(*start)
    button("left", True)
    try:
        for i in range(1, 13):              # on the way too, or programs don't take it for a drag
            go(*(round(a + (b - a) * i / 12) for a, b in zip(start, end)))
        time.sleep(0.1)
    finally:
        button("left", False)


def act(dom, actions: list, size=None) -> dict:
    """[{"click": [x, y]}, {"double": [x, y]}, {"triple": [x, y]}, {"right": [x, y]}, {"middle": [x, y]}, {"move": [x, y]}, {"drag": [x, y, to x, to y]},
    {"scroll": [x, y, 5]}, {"type": "text"}, {"key": "ctrl+s"}, {"wait": 1.5}]; those with a place may have "hold": "ctrl" (or "ctrl+shift").
    size: that of the screen, [1280, 800], from someone who has just seen it. To find out takes a picture, 0.3 s."""
    if not isinstance(actions, list) or len(actions) > 60:
        raise Refused("at most 60 actions", 400)
    if state(dom) != "on":
        raise Refused("the machine is off")
    if not (isinstance(size, list) and len(size) == 2 and all(type(n) is int and 0 < n < 1 << 15 for n in size)):
        mouse = any(isinstance(a, dict) and {*BUTTONS, "scroll", "drag"} & set(a) for a in actions)
        size = struct.unpack(">II", screen(dom)[16:24]) if mouse else (1, 1)
    skipped, (go, button, key) = set(), pointer(dom, size)

    def by_mouse(k, v):
        if k == "drag":
            return drag(go, button, place(size, v[:2]), place(size, v[2:]))
        name, times = BUTTONS[k] if k != "scroll" else ("wheel-down" if int(v[2]) > 0 else "wheel-up", min(30, abs(int(v[2]))))
        go(*place(size, v))
        for _ in range(times):
            button(name, True)
            button(name, False)
    for a in actions:
        held = [HOLD.get(x.strip().lower()) for x in str(a["hold"]).split("+")] if isinstance(a, dict) and "hold" in a else []
        rest = {k: v for k, v in a.items() if k != "hold"} if isinstance(a, dict) else {}
        k, v = next(iter(rest.items())) if len(rest) == 1 else (None, None)
        if isinstance(v, list) and len(v) == {"scroll": 3, "drag": 4, **dict.fromkeys(BUTTONS, 2)}.get(k) and None not in held:
            try:
                for x in held:
                    key(x, True)
                by_mouse(k, v)
            finally:
                for x in reversed(held):
                    key(x, False)
        elif held:
            raise Refused(f"unknown action {json.dumps(a)[:120]}", 400)
        elif k == "type":
            for ch in str(v)[:4000]:
                codes = codes_of(ch)
                if codes:
                    press(dom, codes)
                else:
                    skipped.add(ch)
        elif k == "key":
            chord(dom, str(v))
        elif k == "wait":
            time.sleep(max(0.0, min(30.0, float(v))))
        else:
            raise Refused(f"unknown action {json.dumps(a)[:120]}", 400)
        time.sleep(0.1)
    return {"did": len(actions), "skipped": "".join(sorted(skipped))}


# ---------------------------------------------------------------- the service

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

    def answer(self, body, status=200, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_all(self):
        t0, what = time.time(), ""
        try:
            u = urllib.parse.urlsplit(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            parts = [urllib.parse.unquote(p) for p in u.path.strip("/").split("/")]
            size = int(self.headers.get("Content-Length") or 0)
            if self.command == "PUT" and len(parts) == 3 and parts[2] == "file":
                what = f"{parts[1]} file in {q.get('path')} ({size} bytes)"
                put_file(machine(parts[1]), q.get("path", ""), self.rfile, size, q.get("run") == "1")
                return self.answer({"ok": True})
            if size > CHUNK:
                self.close_connection = True
                raise Refused("too much", 413)
            body = json.loads(self.rfile.read(size) or b"{}") if size else {}
            if self.command == "GET" and parts == ["health"]:
                return self.answer(self.health())
            if len(parts) not in (2, 3) or parts[0] != "vm":
                raise Refused("no such thing", 404)
            dom, op = machine(parts[1]), parts[2] if len(parts) == 3 else "state"
            if self.command == "GET":
                if op == "state":
                    return self.answer(describe(dom))
                if op == "screen":
                    return self.answer(screen(dom), kind="image/png")
                if op == "run":
                    return self.answer(result(dom, q.get("id", "")))
                if op == "file":
                    what = f"{parts[1]} file out {q.get('path')}"
                    return self.stream(*read_file(dom, q.get("path", "")))
            if self.command != "POST":
                raise Refused("no such thing", 404)
            what = f"{parts[1]} {op}" + (f" {json.dumps(body.get('command'))[:300]}" if op == "run" else f" {json.dumps(body)[:200]}" if body else "")
            self.answer(self.change(dom, op, body))
        except Refused as e:
            self.answer({"error": str(e)}, e.status)
            what = f"{what or self.path.split('?')[0]}: refused: {e}"
        except libvirt.libvirtError as e:
            self.answer({"error": e.get_error_message() or str(e)}, 409)
            what = f"{what}: {e}"
        except (ValueError, TypeError, KeyError) as e:
            self.answer({"error": f"bad request: {type(e).__name__}"}, 400)
        except (BrokenPipeError, ConnectionError, TimeoutError):
            self.close_connection = True
        if what:
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {what} ({time.time() - t0:.1f} s)", flush=True)

    do_GET = do_POST = do_PUT = handle_all

    def stream(self, first: bytes, rest):
        """In chunks, so the other side notices when it breaks off in the middle: then the closing one is missing."""
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.close_connection = True
        try:
            while first is not None:
                if first:
                    self.wfile.write(b"%x\r\n%b\r\n" % (len(first), first))
                first = next(rest, None)
            self.wfile.write(b"0\r\n\r\n")
        except (Refused, libvirt.libvirtError) as e:
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} file out broke off: {e}", flush=True)

    def change(self, dom, op: str, body: dict) -> dict:
        if op == "run":
            return run(dom, str(body.get("command") or ""), str(body.get("folder") or "/srv/rebench"), int(body.get("timeout") or 120), bool(body.get("desktop")))
        if op == "act":
            return act(dom, body.get("actions"), body.get("size"))
        if op == "end":
            end_all(dom)
            return {"ok": True}
        with lock(dom.name()):
            if op == "start":
                start(dom, body.get("net"))
            elif op == "stop":
                stop(dom, bool(body.get("force")))
            elif op == "net":
                set_network(dom, body.get("net"))
            elif op == "save":
                save(dom, str(body.get("name")), body.get("title"))
            elif op == "back":
                back(dom, str(body.get("name")))
            elif op == "forget":
                forget(dom, str(body.get("name")))
            else:
                raise Refused("no such thing", 404)
        return describe(dom)

    def health(self) -> dict:
        out = []
        for n in NAMES:
            try:
                out.append(describe(machine(n), full=False))
            except Refused as e:
                out.append({"name": n, "error": str(e)})
            except libvirt.libvirtError as e:
                out.append({"name": n, "error": e.get_error_message()})
        return {"version": VERSION, "vms": out}

    def log_message(self, *_):
        pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


if __name__ == "__main__":
    if not NAMES:
        sys.exit("VM_NAMES is empty: run vm/setup.sh")
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    os.umask(0o117)                      # only this program and the group of RE Bench's app can open it
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        with Server(SOCKET, Handler) as server:
            print(f"ready, for: {', '.join(NAMES)}", flush=True)
            server.serve_forever()
    finally:
        os.unlink(SOCKET)                # so RE Bench knows there is no helper any more
