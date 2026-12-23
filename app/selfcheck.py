"""RE Bench keeps an eye on itself and on the server it runs on: its own memory, the limits for Ollama, the server's
memory and its disk.

It only reads numbers: from its own container, and from two folders of the server that docker-compose.yml passes in
read-only. What stays wrong for a while becomes a row in `troubles` until it is right again. Home, the bar at the top and
the Setup page show it, and notify.py sends one message about it."""
import asyncio
import math
import re
import shutil
import time
from pathlib import Path

import db

OWN = Path("/sys/fs/cgroup")                    # this container's own numbers
LIMITS = Path("/host/limits/ollama.service")    # what the kernel allows Ollama
SETTINGS = Path("/host/settings/50-rebench.conf")   # what its settings file on the server says
PROC, DATA = Path("/proc"), Path("/data")

EVERY = 20              # seconds between two looks
HOLD = 40               # this long something has to be wrong, or right again, before it counts
OWN_FULL = (.80, .70)   # share of its limit: trouble from the first number on, over again below the second
MEM_LEFT = (3e9, 5e9)   # bytes the server has left for programs
# Share of the last 5 minutes in which programs had to wait for memory. In the week before this was written it never passed 4 %.
# How full the swap is says little: it was over 90 % for 18 hours of that week, with idle programs, and nothing suffered.
WAITING = (10, 5)
DISK_LEFT = (20e9, 25e9)

db.ex("CREATE TABLE IF NOT EXISTS troubles(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, text TEXT NOT NULL, "
      "help TEXT NOT NULL, began REAL NOT NULL, ended REAL)")


def _number(p: Path) -> float:
    s = p.read_text().strip()
    return math.inf if s in ("max", "infinity") else float(s)


def _fields(p: Path) -> dict:
    """Lines like "name 123" or "name: 123 kB"."""
    return {a: int(b) for a, b in re.findall(r"(?m)^(\w+):?\s+(\d+)", p.read_text())}


def _gb(n: float) -> str:
    return f"{n / 1e9:.0f} GB" if n >= 9.5e9 else f"{n / 1e9:.1f} GB"


def _limit(n: float) -> str:
    """The way settings files count: 30G is 30 x 1024 x 1024 x 1024 bytes."""
    return "no limit" if n == math.inf else f"{n / 2 ** 30:.4g} GB"


# ---------------------------------------------------------------- the checks
# What people read says RAM: "memory" is the page with the notes from past jobs.
# Each gets whether it is in trouble already, and says: ok, bad or none (can't be told here), what it found, and what helps.

def own_memory(trouble: bool) -> tuple[str, str, str]:
    limit = _number(OWN / "memory.max")
    if limit == math.inf:
        return "none", "It has no limit here.", ""
    st = _fields(OWN / "memory.stat")
    # copies of files and the like don't count: the kernel drops them by itself when space gets short
    used = _number(OWN / "memory.current") - sum(st.get(k, 0) for k in ("active_file", "inactive_file", "slab_reclaimable"))
    text = f"It uses {used / 2 ** 20:,.0f} of the {limit / 2 ** 20:,.0f} MB it may use."
    if used > OWN_FULL[trouble] * limit:
        return "bad", text + " If it needs more, it’s restarted, and a running job stops.", "Restart it while nothing is running. On the server: `docker restart rebench`"
    return "ok", text, ""


def _wanted() -> dict:
    """The limits in the settings file, in bytes."""
    out = {}
    for name, value, unit in re.findall(r"(?m)^Memory(High|Max)=(infinity|\d+(?:\.\d+)?)([KMGT]?)\s*$", SETTINGS.read_text()):
        out[name.lower()] = math.inf if value == "infinity" else float(value) * 1024 ** " KMGT".index(unit or " ")
    return out


def ollama_limits(trouble: bool) -> tuple[str, str, str]:
    try:
        want = _wanted()
    except OSError:
        want = {}
    if len(want) < 2:
        return "none", "There’s no settings file for them on this server.", ""
    try:
        have = {k: _number(LIMITS / f"memory.{k}") for k in ("high", "max")}
    except OSError:
        return "none", "They can’t be read, because Ollama isn’t running.", ""
    # the kernel rounds to whole pages
    if all(have[k] == want[k] or abs(have[k] - want[k]) < 1e6 for k in have):
        return "ok", f"It may use {_limit(have['high'])}, with a hard stop at {_limit(have['max'])}, as its settings file says.", ""
    return ("bad", f"In force: {_limit(have['high'])}, hard stop at {_limit(have['max'])}. Its settings file says {_limit(want['high'])} and {_limit(want['max'])}.",
            "On the server, run `~/rebench/host/setup-host.sh`. It asks for your password, and Ollama keeps running.")


def server_memory(trouble: bool) -> tuple[str, str, str]:
    m = {k: v * 1024 for k, v in _fields(PROC / "meminfo").items()}
    left, total, swap = m["MemAvailable"], m["MemTotal"], m.get("SwapTotal", 0)
    try:
        waiting = float(re.search(r"some .*avg300=([\d.]+)", (PROC / "pressure/memory").read_text())[1])
    except (OSError, TypeError):
        waiting = 0.0
    text = f"{_gb(left)} of {_gb(total)} are free for programs."
    helps = "Turn off a virtual machine or another big program."
    if left < MEM_LEFT[trouble]:
        return "bad", f"Only {text}", helps
    if waiting > WAITING[trouble]:
        return "bad", f"Programs had to wait for RAM for {waiting:.0f}% of the last 5 minutes. {text}", helps
    parked = 100 * (1 - m.get("SwapFree", 0) / swap) if swap else 0
    return "ok", text + (f" Swap is {parked:.0f}% full. That’s fine as long as RAM is free: idle programs are parked there." if parked > 80 else ""), ""


def disk(trouble: bool) -> tuple[str, str, str]:
    u = shutil.disk_usage(DATA)
    text = f"{_gb(u.free)} of {_gb(u.total)} are free."
    if u.free < DISK_LEFT[trouble]:
        return "bad", f"Only {text} When it’s full, runs and other services on the server stop working.", "Remove models you don’t use (22 to 40 GB each), old projects or old backups."
    return "ok", text, ""


CHECKS = [("own", "RE Bench’s RAM", own_memory, "RE Bench’s RAM is nearly full"),
          ("ollama", "Ollama’s RAM limits", ollama_limits, "Ollama’s RAM limits aren’t the ones you set"),
          ("memory", "The server’s RAM", server_memory, "The server is short of RAM"),
          ("disk", "The server’s disk", disk, "The server’s disk is nearly full")]


# ---------------------------------------------------------------- looking

_last: dict = {"checks": [], "at": None}
_turned: dict = {}      # check -> since when it has looked different from what `troubles` says


def troubles() -> list[dict]:
    return db.q("SELECT id, kind, title, text, help, began FROM troubles WHERE ended IS NULL ORDER BY id")


def look() -> dict:
    now, known, out = time.time(), {t["kind"]: t for t in troubles()}, []
    for kind, name, check, title in CHECKS:
        was = known.get(kind)
        try:
            state, text, helps = check(bool(was))
        except Exception as e:          # a number that isn't there on this computer
            state, text, helps = "none", f"This can’t be checked here ({type(e).__name__}).", ""
        bad = state == "bad"
        if bad == bool(was):
            _turned.pop(kind, None)
            if bad and text != was["text"]:
                db.ex("UPDATE troubles SET text=?, help=? WHERE id=?", text, helps, was["id"])
        elif now - _turned.setdefault(kind, now) >= HOLD:
            _turned.pop(kind)
            if bad:
                db.ex("INSERT INTO troubles(kind,title,text,help,began) VALUES(?,?,?,?,?)", kind, title, text, helps, now)
            else:
                db.ex("UPDATE troubles SET ended=? WHERE id=?", now, was["id"])
        out.append({"kind": kind, "name": name, "state": state, "text": text, "help": helps})
    _last.update(checks=out, at=now)
    return dict(_last)


def state() -> dict:
    """What the last look found."""
    return dict(_last) if _last["at"] else look()


async def watch():
    while True:
        try:
            await asyncio.to_thread(look)
        except Exception:
            pass        # looked again in a moment; this must never take the app down
        await asyncio.sleep(EVERY)
