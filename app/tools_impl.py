"""RE tool implementations. These run ONLY inside the rebench-sandbox container
(no network, read-only root fs, project files mounted read-only).

Each tool gets: pid, args, out (a job-private dir that mirrors the project dir; files
written there are copied into the project by the app afterwards), work (scratch)."""
import hashlib
import json
import math
import os
import re
import resource
import shlex
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
from pathlib import Path

import r2pipe

DATA = Path("/data/projects")
GHIDRA_CACHE = Path("/jobs/ghidra/cache")
GHIDRA_HOME = Path("/opt/ghidra")
GHIDRA_SCRIPTS = "/opt/rebench/ghidra_scripts"


class ToolError(Exception):
    pass

# ---------------------------------------------------------------- helpers

def proj(pid: int) -> Path:
    return DATA / str(pid)


def resolve(pid: int, rel: str, must_exist=True) -> Path:
    base = proj(pid).resolve()
    p = (base / str(rel or "").lstrip("/")).resolve()
    if p != base and base not in p.parents:
        raise ToolError(f"path '{rel}' is outside the project")
    if must_exist and not p.exists():
        raise ToolError(f"no such file '{rel}' (call list_files)")
    return p


def rel(pid: int, p: Path) -> str:
    return p.resolve().relative_to(proj(pid).resolve()).as_posix()


def run(cmd: list[str], timeout=120, cwd=None, stdin: bytes | None = None, env=None,
        allow_fail=False, limit_mem=None) -> tuple[int, str, str]:
    def pre():
        os.setsid()
        if limit_mem:
            resource.setrlimit(resource.RLIMIT_AS, (limit_mem, limit_mem))
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=cwd, input=stdin,
                           env=env, preexec_fn=pre)
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace")
        raise ToolError(f"timed out after {timeout}s: {shlex.join(cmd)}\n{out[-4000:]}")
    except FileNotFoundError:
        raise ToolError(f"tool not installed: {cmd[0]}")
    out = r.stdout.decode("utf-8", "replace")
    err = r.stderr.decode("utf-8", "replace")
    if r.returncode != 0 and not allow_fail and not out.strip():
        raise ToolError((err.strip() or f"exit code {r.returncode}")[-4000:])
    return r.returncode, out, err


def sh(cmd, **kw) -> str:
    return run(cmd, **kw)[1]


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def filetype(p: Path) -> str:
    return sh(["file", "-b", str(p)], timeout=15).strip()


def iter_files(pid: int, path: str | None):
    if path:
        p = resolve(pid, path)
        yield from ([p] if p.is_file() else [x for x in sorted(p.rglob("*")) if x.is_file()])
    else:
        yield from (x for x in sorted(proj(pid).rglob("*")) if x.is_file())


def clamp(v, lo, hi, default):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))

# ---------------------------------------------------------------- identify / view

def _die(p: Path, work) -> list[str]:
    """Detect It Easy verdicts as short lines: 'compiler: GCC (...)', 'packer: UPX (...)'."""
    rc, o, _ = run(["diec", "-j", str(p)], timeout=90, cwd=str(work), allow_fail=True,
                   env={"PATH": "/usr/bin:/bin", "HOME": str(work), "QT_QPA_PLATFORM": "offscreen"})
    try:
        d = json.loads(o[o.index("{"):])
    except (ValueError, json.JSONDecodeError):
        return []
    out = []
    for det in d.get("detects", []):
        part = f" [{det.get('parentfilepart')} @ {det.get('offset')}]" if det.get("parentfilepart") not in (None, "Header") else ""
        for v in det.get("values", []):
            if v.get("type") == "Unknown":
                continue
            out.append(f"{det.get('filetype', '?')}: {v.get('string')}{part}")
    return out


def _hints(ft: str, die: list[str], info: str, p: Path) -> list[str]:
    t = (ft + "\n" + "\n".join(die) + "\n" + info).lower()
    try:
        with open(p, "rb") as fh:
            head = fh.read(1 << 20)
    except OSError:
        head = b""
    h = []
    if "upx" in t:
        h.append("packed with UPX: extract unpacks it, then analyse the unpacked file")
    if "packer" in t or "protector" in t or "cryptor" in t:
        h.append("a packer/protector was detected: static analysis sees the stub only; try extract, run with trace, or gdb to dump it after unpacking")
    if "pyinstaller" in t or b"MEIPASS" in head or b"PyInstaller" in head or b"pyi-runtime" in head:
        h.append("PyInstaller bundle: extract unpacks the .pyc files, decompile_managed turns them back into Python")
    if "compiler: go" in t or "lang     go" in t or b"Go build ID" in head or b"\xff Go buildinf:" in head:
        h.append("Go binary: goresym first (real function names even if stripped), then decompile those addresses")
    if "rust" in t or b"rustc" in head or b"/rustc/" in head:
        h.append("Rust binary: function names are mangled (_ZN..17h.. or _R..); demangle them, capa for behaviour")
    if ".net" in t or "mono/.net" in t:
        h.append(".NET assembly: decompile_managed (C# source); run executes it")
    if "android" in t or "apk" in t or "dalvik" in t or p.suffix.lower() in (".apk", ".dex", ".jar", ".class"):
        h.append("Java/Android: decompile_managed (Java source)")
    if "electron" in t or p.suffix.lower() == ".asar" or b"electron.asar" in head:
        h.append("Electron app: the JavaScript lives in app.asar; extract it")
    if "webassembly" in t or head[:4] == b"\0asm":
        h.append("WebAssembly module: decompile_managed decompiles it")
    if ("elf" in t or "pe32" in t or "mach-o" in t) and not h:
        h.append("native executable: decompile (list functions, then main), capa for what it does, xrefs to trace who uses what")
    if ("data" == ft.strip().lower() or "unknown" in t or "firmware" in t or "u-boot" in t or "squashfs" in t) and not h:
        h.append("raw blob/firmware: binwalk_scan and entropy, then extract")
    if "pcap" in t or "capture file" in t:
        h.append("network capture: pcap")
    return h


def t_file_info(pid, a, out, work):
    p = resolve(pid, a["path"])
    ft = filetype(p)
    lines = [f"path: {a['path']}", f"size: {p.stat().st_size} bytes", f"sha256: {sha256(p)}",
             f"type: {ft}"]
    rc, info, _ = run(["rabin2", "-I", str(p)], timeout=30, allow_fail=True)
    if rc == 0 and "arch" in info:
        lines.append("--- binary info (rabin2 -I) ---\n" + info.strip())
        libs = sh(["rabin2", "-l", str(p)], timeout=30, allow_fail=True).strip()
        if libs:
            lines.append("--- linked libraries ---\n" + libs)
    else:
        info = ""
    die = _die(p, work)
    if die:
        lines.append("--- Detect It Easy (compiler, packer, protector, format) ---\n" + "\n".join(die))
    rc, upx, _ = run(["upx", "-t", str(p)], timeout=30, allow_fail=True)
    if rc == 0:
        lines.append("--- packer --- UPX packed (use extract to unpack)")
        die.append("upx")
    hints = _hints(ft, die, info, p)
    if hints:
        lines.append("--- suggested next steps ---\n" + "\n".join("- " + x for x in hints))
    return "\n".join(lines)


def t_strings(pid, a, out, work):
    p = resolve(pid, a["path"])
    enc = {"ascii": "s", "utf16le": "l", "utf16be": "b"}.get(a.get("encoding") or "ascii", "s")
    n = clamp(a.get("min_len"), 3, 64, 6)
    lines = sh(["strings", "-a", "-t", "x", "-e", enc, "-n", str(n), str(p)]).splitlines()
    if a.get("grep"):
        try:
            rx = re.compile(a["grep"], re.I)
        except re.error as e:
            raise ToolError(f"bad regex: {e}")
        lines = [l for l in lines if rx.search(l)]
    off, lim = clamp(a.get("offset"), 0, 10**9, 0), clamp(a.get("limit"), 1, 500, 150)
    page = lines[off:off + lim]
    return f"{len(lines)} matching strings (showing {off}..{off + len(page)}; hex offset, string)\n" + "\n".join(page)


def hexrows(data: bytes, base: int) -> str:
    rows = []
    for i in range(0, len(data), 16):
        c = data[i:i + 16]
        rows.append(f"{base + i:08x}  {' '.join(f'{b:02x}' for b in c):<47}  "
                    + "".join(chr(b) if 32 <= b < 127 else "." for b in c))
    return "\n".join(rows)


def t_hexdump(pid, a, out, work):
    p = resolve(pid, a["path"])
    off, ln = clamp(a.get("offset"), 0, 1 << 40, 0), clamp(a.get("length"), 1, 4096, 256)
    with open(p, "rb") as f:
        f.seek(off)
        data = f.read(ln)
    return hexrows(data, off) or "(no bytes at that offset)"


def t_search(pid, a, out, work):
    mode, pat = a.get("mode", "text"), a.get("pattern") or ""
    if not pat:
        raise ToolError("pattern is required")
    try:
        if mode == "hex":
            needles = [bytes.fromhex(re.sub(r"[\s:]", "", pat))]
        elif mode == "regex":
            rx = re.compile(pat.encode(), re.S)
        else:
            needles = [pat.encode(), pat.encode("utf-16-le")]
    except (ValueError, re.error) as e:
        raise ToolError(f"bad pattern: {e}")
    hits, limit = [], clamp(a.get("limit"), 1, 500, 100)
    for f in iter_files(pid, a.get("path")):
        if f.stat().st_size > 512 * 1024 * 1024:
            continue
        data = f.read_bytes()
        found = ([(m.start(), m.end()) for m in rx.finditer(data)] if mode == "regex" else
                 [(m.start(), m.start() + len(n)) for n in needles for m in re.finditer(re.escape(n), data)])
        for s, e in sorted(found)[:limit]:
            ctx = data[max(0, s - 8): e + 8]
            asc = "".join(chr(b) if 32 <= b < 127 else "." for b in ctx)
            hits.append(f"{rel(pid, f)} @ 0x{s:x}: {ctx.hex(' ')}  |{asc}|")
        if len(hits) >= limit:
            break
    return f"{len(hits)} hit(s)\n" + "\n".join(hits[:limit]) if hits else "no matches"


def t_entropy(pid, a, out, work):
    p = resolve(pid, a["path"])
    size = p.stat().st_size
    bs = clamp(a.get("block_size"), 256, 1 << 20, max(1024, min(65536, size // 256 or 1024)))
    blocks = []
    with open(p, "rb") as f:
        off = 0
        while chunk := f.read(bs):
            counts = [0] * 256
            for b in chunk:
                counts[b] += 1
            e = -sum(c / len(chunk) * math.log2(c / len(chunk)) for c in counts if c)
            blocks.append((off, e))
            off += len(chunk)

    def cls(e):
        return "empty/padding" if e < 1 else "code/data" if e < 6.0 else "dense data" if e < 7.2 else \
            "COMPRESSED or ENCRYPTED"
    regions, start = [], 0
    for i in range(1, len(blocks) + 1):
        if i == len(blocks) or cls(blocks[i][1]) != cls(blocks[start][1]):
            es = [e for _, e in blocks[start:i]]
            end = blocks[i][0] if i < len(blocks) else size
            regions.append(f"0x{blocks[start][0]:08x}-0x{end:08x}  {cls(es[0]):<24} "
                           f"entropy avg {sum(es) / len(es):.2f} max {max(es):.2f}")
            start = i
    overall = sum(e for _, e in blocks) / max(1, len(blocks))
    return (f"file size {size}, block {bs} bytes, mean entropy {overall:.2f}/8\n"
            "Regions (8.0 = random; >7.2 usually compressed or encrypted):\n" + "\n".join(regions[:300]))


def _w(vals, size=4):
    le = b"".join(v.to_bytes(size, "little") for v in vals)
    be = b"".join(v.to_bytes(size, "big") for v in vals)
    return [le, be] if le != be else [le]


CRYPTO = [
    ("AES S-box", [bytes.fromhex("637c777bf26b6fc53001672bfed7ab76")]),
    ("AES inverse S-box", [bytes.fromhex("52096ad53036a538bf40a39e81f3d7fb")]),
    ("AES T-table (Te0)", _w([0xc66363a5, 0xf87c7c84, 0xee777799])),
    ("SHA-256 round constants", _w([0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5])),
    ("SHA-256 initial hash", _w([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a])),
    ("SHA-512 round constants", _w([0x428a2f98d728ae22, 0x7137449123ef65cd], 8)),
    ("MD5/SHA-1 initial state", _w([0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476])),
    ("SHA-1 5th init word", _w([0xc3d2e1f0])),
    ("MD5 T table", _w([0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee])),
    ("CRC-32 table", _w([0x00000000, 0x77073096, 0xee0e612c, 0x990951ba])),
    ("CRC-32 reversed polynomial 0xEDB88320", _w([0xedb88320])),
    ("TEA/XTEA delta 0x9E3779B9", _w([0x9e3779b9])),
    ("Blowfish P-array", _w([0x243f6a88, 0x85a308d3, 0x13198a2e])),
    ("ChaCha/Salsa constant", [b"expand 32-byte k", b"expand 16-byte k"]),
    ("DES initial permutation table", [bytes([58, 50, 42, 34, 26, 18, 10, 2, 60, 52, 44, 36])]),
    ("Base64 alphabet", [b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"]),
    ("PEM block", [b"-----BEGIN "]),
    ("DER certificate/key (SEQUENCE)", [bytes.fromhex("3082")]),
]


def t_find_crypto(pid, a, out, work):
    lines = []
    for f in iter_files(pid, a.get("path")):
        if f.stat().st_size > 512 * 1024 * 1024:
            continue
        data = f.read_bytes()
        for name, pats in CRYPTO:
            offs = sorted({m.start() for p in pats for m in re.finditer(re.escape(p), data)})
            if not offs:
                continue
            if name.startswith("DER") and len(offs) > 20:
                continue  # 0x3082 is common noise in large files
            shown = ", ".join(f"0x{o:x}" for o in offs[:8]) + (f" (+{len(offs) - 8} more)" if len(offs) > 8 else "")
            lines.append(f"{rel(pid, f)}: {name} at {shown}")
    return "\n".join(lines) or "no known crypto constants found (custom or table-free crypto is still possible)"

# ---------------------------------------------------------------- radare2

# Everything that only reads, or only changes r2's own in-memory analysis (af*, aa*, ax*), is fine:
# cfg.sandbox=true already blocks files, network and shell inside r2.
R2_ALLOWED = re.compile(
    r"^(i[a-zA-Z]*|a[afxc][a-zA-Z]*|aa[a-zA-Z]*|ao[a-z]?|ag[a-z]*|p[a-zA-Z]*|/[a-zA-Z]*|f[a-z]*|"
    r"\?v|\?|s[a-z]*|C[a-z]*|e\s+(asm|anal|bin)\.[\w.]+\s*=\s*\S+)(\s|$)")
R2_FORBIDDEN = set("!`|><$#")
R2_BLOCKED = re.compile(r"^pf\s*\.")  # persistent format definitions


class R2Pool:
    """One long-lived radare2 per (file, arch options), so 'aaa' runs only once."""

    def __init__(self):
        self.sessions = {}
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=1)

    def _open(self, path: Path, arch, bits, base):
        key = (str(path), arch, bits, base)
        if key not in self.sessions:
            flags = ["-2", "-e", "scr.color=0", "-e", "scr.interactive=false", "-e", "bin.cache=true"]
            if arch:
                flags += ["-a", arch]
            if bits:
                flags += ["-b", str(bits)]
            if base:
                flags += ["-m", str(base)]
            r = r2pipe.open(str(path), flags=flags)
            r.cmd("e cfg.sandbox=true")  # after open; can't be turned off again
            r.cmd("aaa" if path.stat().st_size < 8_000_000 else "aa")
            self.sessions[key] = r
        return self.sessions[key]

    def cmd(self, path: Path, command: str, arch=None, bits=None, base=None, timeout=180) -> str:
        parts = [c.strip() for c in command.split(";") if c.strip()]
        if not parts:
            raise ToolError("empty command")
        for c in parts:
            if R2_FORBIDDEN & set(c):
                raise ToolError(f"character not allowed in '{c}': no shell pipes or redirects. To limit output "
                                "use a count (pd 40 @ addr, px 128 @ addr); to filter use r2's own grep "
                                "with ~ (afl~main, iz~http).")
            head = c.split("@")[0].split("~")[0].strip()
            if R2_BLOCKED.match(head) or not R2_ALLOWED.match(head):
                raise ToolError(f"command '{c}' is not allowed. Allowed: i* (info), a* (analysis, e.g. "
                                "'af @ addr' to define a function), p* (print/disassemble), / (search), "
                                "ax*/axt/axf (xrefs), f* (flags), s, ?v. Writes and shell are blocked.")

        def work():
            with self.lock:
                r = self._open(path, arch, bits, base)
                if len(parts) == 1:
                    return r.cmd(parts[0])
                return "\n".join(f"[{c}]\n{r.cmd(c)}" for c in parts)

        fut = self.pool.submit(work)
        try:
            return fut.result(timeout=timeout)
        except FutTimeout:
            r = self.sessions.pop((str(path), arch, bits, base), None)
            if r is not None:
                try:
                    r.process.kill()
                except Exception:
                    pass
            raise ToolError(f"radare2 timed out after {timeout}s; session reset")


    def raw(self, path: Path, fn, arch=None, bits=None, base=None, timeout=180):
        """Run fn(r2) against the cached session (internal use, no command allowlist)."""
        def work():
            with self.lock:
                return fn(self._open(path, arch, bits, base))
        fut = self.pool.submit(work)
        try:
            return fut.result(timeout=timeout)
        except FutTimeout:
            raise ToolError(f"radare2 timed out after {timeout}s")


R2 = R2Pool()


def _parse_addr(s) -> int | None:
    try:
        return int(str(s), 16) if str(s).lower().startswith("0x") else int(str(s))
    except (TypeError, ValueError):
        return None


def t_read_symbol(pid, a, out, work):
    """Bytes of a global variable/array by symbol name or address, sized from the symbol table."""
    p = resolve(pid, a["path"])
    want = str(a.get("name") or "").strip()
    if not want:
        raise ToolError("name is required (a symbol like 'secret' or an address like 0x2040)")
    maxlen = clamp(a.get("max_bytes"), 1, 4096, 256)
    g = re.fullmatch(r"&?(?:DAT|PTR_DAT|PTR|BYTE|WORD|DWORD|QWORD|UNK|s)_([0-9a-fA-F]{4,16})", want)
    if g:  # a Ghidra auto-name is just an address
        want = "0x" + g.group(1)

    def work(r):
        syms = r.cmdj("isj") or []
        addr = _parse_addr(want)
        note = ""
        if addr is not None:
            secs = [(s["vaddr"], s["vaddr"] + s.get("vsize", s.get("size", 0))) for s in (r.cmdj("iSj") or [])
                    if s.get("vaddr")]
            inside = lambda x: any(lo <= x < hi for lo, hi in secs)
            if secs and not inside(addr) and addr >= 0x100000 and inside(addr - 0x100000):
                note = f"(0x{addr:x} is a Ghidra address; this PIE is loaded at 0 here, so read 0x{addr - 0x100000:x})\n"
                addr -= 0x100000
        match = None
        if addr is not None:
            for s in syms:
                if s.get("size") and s["vaddr"] <= addr < s["vaddr"] + s["size"]:
                    match = s
                    break
        else:
            wl = want.lower()
            exact = [s for s in syms if wl in (s.get("name", "").lower(), s.get("realname", "").lower(),
                                               s.get("name", "").lower().split(".")[-1])]
            part = [s for s in syms if wl in s.get("name", "").lower()]
            cands = exact or part
            if len(cands) > 1 and not exact:
                return "several symbols match; be specific:\n" + "\n".join(
                    f"  {s.get('name')} @ 0x{s['vaddr']:x} size {s.get('size')} {s.get('type')}" for s in cands[:30])
            match = cands[0] if cands else None
            if match is None:
                fl = r.cmdj("fj") or []
                hits = [f for f in fl if wl in f.get("name", "").lower()]
                if hits:
                    match = {"name": hits[0]["name"], "vaddr": hits[0]["offset"], "size": hits[0].get("size") or 32,
                             "type": "flag"}
        if match is None and addr is None:
            raise ToolError(f"no symbol named '{want}' (try r2 'is' to list symbols)")
        if match is None:
            size = int(a["max_bytes"]) if a.get("max_bytes") else 32
            start, label = addr, f"0x{addr:x} (no symbol covers it; showing {min(size, maxlen)} bytes, set max_bytes for more)"
        else:
            start = addr if addr is not None else match["vaddr"]
            size = (match["vaddr"] + (match.get("size") or 32)) - start
            label = (f"{match.get('name')} @ 0x{match['vaddr']:x}, size {match.get('size')} "
                     f"({match.get('type')}, {match.get('bind', '')})")
        n = max(1, min(size, maxlen))
        hx = (r.cmd(f"p8 {n} @ {start}") or "").strip()
        data = bytes.fromhex(hx) if hx else b""
        lines = [label, f"bytes at 0x{start:x} ({len(data)} of {size}):", hexrows(data, start)]
        if data and all(32 <= b < 127 or b in (9, 10, 13) for b in data.rstrip(b"\0")) and data.rstrip(b"\0"):
            lines.append(f"as text: {data.rstrip(bytes([0])).decode('ascii', 'replace')!r}")
        if size > n:
            lines.append(f"[{size - n} more bytes; raise max_bytes]")
        return note + "\n".join(lines)

    return R2.raw(p, work, a.get("arch"), a.get("bits"), a.get("base_address"))


def t_r2(pid, a, out, work):
    return R2.cmd(resolve(pid, a["path"]), str(a.get("command", "")), a.get("arch"),
                  a.get("bits"), a.get("base_address")) or "(no output)"

# ---------------------------------------------------------------- Ghidra decompiler

DATA_LINE = re.compile(r"^//   (\S+) @ 0x([0-9a-fA-F]+) \((\d+) bytes; [^)]*\): ([0-9a-f ]+?)  \|.*$")


def _fix_data_sizes(p: Path, section: str, header: str, a: dict) -> str:
    """Ghidra often doesn't know a global's size. The binary's symbol table usually does:
    trim each referenced-data line to the exact object, and drop references that just point
    inside an object already listed (e.g. secret+1 from an indexed loop)."""
    if "---- global data referenced" not in section:
        return section
    try:
        syms, info = R2.raw(p, lambda r: (r.cmdj("isj") or [], r.cmdj("ij") or {}),
                            a.get("arch"), a.get("bits"), a.get("base_address"), timeout=60)
        gbase = int(re.search(r"base: ([0-9a-fA-F]+)", header).group(1), 16)
        delta = gbase - int(info.get("bin", {}).get("baddr", 0))
    except Exception:
        return section
    sized = [s for s in syms if s.get("size") and s.get("type") in ("OBJ", "OBJECT", "NOTYPE", None)]
    shown_ranges, out = [], []
    for line in section.splitlines():
        m = DATA_LINE.match(line)
        if not m:
            out.append(line)
            continue
        name, gaddr, hexs = m.group(1), int(m.group(2), 16), m.group(4).split()
        raddr = gaddr - delta
        if any(lo <= gaddr < hi for lo, hi in shown_ranges):
            continue  # element of an object already shown
        sym = next((s for s in sized if s["vaddr"] <= raddr < s["vaddr"] + s["size"]), None)
        if sym is None:
            out.append(line)
            continue
        if sym["vaddr"] != raddr:
            out.append(f"{line}  [inside {sym.get('name')}+{raddr - sym['vaddr']}]")
            continue
        size = sym["size"]
        shown_ranges.append((gaddr, gaddr + size))
        b = bytes(int(h, 16) for h in hexs[:size])
        asc = "".join(chr(x) if 32 <= x < 127 else "." for x in b)
        more = "" if size <= len(hexs) else f"  (first {len(hexs)} of {size} shown; use read_symbol for all)"
        out.append(f"//   {name} @ 0x{gaddr:x} ({size} bytes, exact size from symbol table): "
                   f"{' '.join(hexs[:size])}  |{asc}|{more}")
    return "\n".join(out)


def _decompile_at(p: Path, key: str, gproj: Path, addr: str, work) -> str:
    """Decompile the function at/containing an address, creating it if analysis missed it."""
    cached = GHIDRA_CACHE / f"{key}.{addr.lower()}.c"
    if not cached.exists():
        if not (gproj / "p.gpr").exists():
            raise ToolError("the Ghidra project for this file is gone; call decompile without function "
                            "once to re-analyse, then retry")
        tmp = Path(str(cached) + ".tmp")
        cmd = [str(GHIDRA_HOME / "support" / "analyzeHeadless"), str(gproj), "p", "-process", p.name,
               "-noanalysis", "-readOnly", "-scriptPath", GHIDRA_SCRIPTS,
               "-postScript", "DecompileDump.java", str(tmp), addr]
        rc, o, e = run(cmd, timeout=600, allow_fail=True, cwd=str(work))
        if not tmp.exists() or tmp.stat().st_size == 0:
            tail = "\n".join((o + e).splitlines()[-20:])
            raise ToolError(f"Ghidra failed decompiling 0x{addr} (exit {rc}):\n{tail}")
        tmp.rename(cached)
    body = cached.read_text(errors="replace").split("\n", 1)[1]
    if "// ==== NOFUNCTION" in body:
        raise ToolError(body.strip().removeprefix("// ==== NOFUNCTION ").removesuffix(" ===="))
    return body


def t_decompile(pid, a, out, work):
    p = resolve(pid, a["path"])
    proc, base = a.get("processor"), a.get("base_address")
    pre = ""
    with open(p, "rb") as fh:
        magic = fh.read(4)
    if (proc or base) and (magic == b"\x7fELF" or magic[:2] == b"MZ" or
                           magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")):
        # Executable formats carry their own architecture and load address; forcing a processor
        # would load them as a raw blob (BinaryLoader) and lose all structure.
        pre = "(processor/base_address ignored: this is an ELF/PE/Mach-O file, so Ghidra detects them itself)\n"
        proc = base = None
    script = (Path(GHIDRA_SCRIPTS) / "DecompileDump.java").read_bytes()
    key = hashlib.sha256(f"{sha256(p)}|{proc}|{base}|".encode() + script).hexdigest()[:24]
    GHIDRA_CACHE.mkdir(parents=True, exist_ok=True)
    dump = GHIDRA_CACHE / f"{key}.c"
    note = pre
    gproj = Path("/jobs/ghidra/projects") / key  # kept, so decompiling an address later skips analysis
    if not dump.exists():
        shutil.rmtree(gproj, ignore_errors=True)
        gproj.mkdir(parents=True)
        cmd = [str(GHIDRA_HOME / "support" / "analyzeHeadless"), str(gproj), "p", "-import", str(p),
               "-scriptPath", GHIDRA_SCRIPTS, "-postScript", "DecompileDump.java", str(dump) + ".tmp",
               "-max-cpu", "3", "-analysisTimeoutPerFile", "1800"]
        if proc:
            cmd += ["-processor", proc]
            cmd += ["-loader", "BinaryLoader"] + (["-loader-baseAddr", str(base)] if base else [])
        rc, o, e = run(cmd, timeout=2400, allow_fail=True, cwd=str(work))
        tmp = Path(str(dump) + ".tmp")
        if not tmp.exists() or tmp.stat().st_size == 0:
            tail = "\n".join((o + e).splitlines()[-25:])
            raise ToolError(f"Ghidra failed (exit {rc}). Last log lines:\n{tail}")
        tmp.rename(dump)
        note = pre + "(Ghidra analysis complete; later calls on this file are instant)\n"
    text = dump.read_text(errors="replace")
    sections = re.split(r"(?m)^(?=// ==== FUNCTION )", text)
    header, funcs = sections[0], sections[1:]
    want = (a.get("function") or "").strip()
    if not want:
        idx = [s.splitlines()[0].replace("// ==== FUNCTION ", "").replace(" ====", "")
               for s in funcs if " thunk" not in s.splitlines()[0]]
        named = [i for i in idx if not i.startswith("FUN_")]
        anon = sorted((i for i in idx if i.startswith("FUN_")),
                      key=lambda i: -int(re.search(r"size=(\d+)", i).group(1)))
        tip = ""
        if any(i.startswith("main ") for i in named):
            tip = "main was identified (for a stripped binary: via the entry point). "
        return (note + header.strip() + f"\n{len(idx)} functions (name @ address size): named ones first, "
                f"then unnamed FUN_ ones largest first. {tip}Call decompile again with "
                "function=<name or address>.\n" + "\n".join(named + anon))
    w = want.lower().removeprefix("0x").lstrip("0")
    hits = []
    for s in funcs:
        h = s.splitlines()[0]
        m = re.match(r"// ==== FUNCTION (\S+) @ 0x(\S+)", h)
        if not m:
            continue
        name, addr = m.group(1).lower(), m.group(2).lower().lstrip("0")
        if want.lower() == name or (w and w == addr):
            hits = [s]
            break
        if want.lower() in name:
            hits.append(s)
    if not hits and re.fullmatch(r"(0x)?[0-9a-fA-F]{3,16}|(fcn|sub|fun)[._][0-9a-fA-F]+", want, re.I):
        addr = re.sub(r"^(0x|fcn[._]|sub[._]|fun[._])", "", want, flags=re.I).lstrip("0") or "0"
        hits = [_decompile_at(p, key, gproj, addr, work)]
        header = text.split("\n", 1)[0]
    if not hits:
        raise ToolError(f"no function named like '{want}'. Pass an address (e.g. 0x101080) to decompile "
                        "code that has no function yet, or call decompile without function to list them.")
    more = len(hits) - 5
    hits = [_fix_data_sizes(p, s, header, a) for s in hits[:5]]
    return note + "\n".join(hits) + (f"\n[{more} more matches not shown]" if more > 0 else "")

def _gkey(p: Path, a: dict) -> tuple[str, Path]:
    proc, base = a.get("processor"), a.get("base_address")
    with open(p, "rb") as fh:
        magic = fh.read(4)
    if magic == b"\x7fELF" or magic[:2] == b"MZ" or magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
        proc = base = None
    script = (Path(GHIDRA_SCRIPTS) / "DecompileDump.java").read_bytes()
    key = hashlib.sha256(f"{sha256(p)}|{proc}|{base}|".encode() + script).hexdigest()[:24]
    return key, Path("/jobs/ghidra/projects") / key


def t_xrefs(pid, a, out, work):
    p = resolve(pid, a["path"])
    target = str(a.get("target") or "").strip()
    if not target:
        raise ToolError("give target: a function name, address (0x...), global name, or str:<text of a string>")
    mode = (a.get("mode") or "refs").strip()
    if mode not in ("refs", "callees", "callers"):
        raise ToolError("mode must be refs, callees or callers")
    depth = clamp(a.get("depth"), 1, 5, 2)
    key, gproj = _gkey(p, a)
    note = ""
    if not (gproj / "p.gpr").exists() or not (GHIDRA_CACHE / f"{key}.c").exists():
        t_decompile(pid, {k: a[k] for k in ("path", "processor", "base_address") if a.get(k)}, out, work)
        note = "(ran Ghidra analysis first; later calls are fast)\n"
    ck = hashlib.sha256(f"{mode}|{target}|{depth}".encode() + (Path(GHIDRA_SCRIPTS) / "Xrefs.java").read_bytes()).hexdigest()[:16]
    cached = GHIDRA_CACHE / f"{key}.xrefs.{ck}.txt"
    if not cached.exists():
        tmp = Path(str(cached) + ".tmp")
        cmd = [str(GHIDRA_HOME / "support" / "analyzeHeadless"), str(gproj), "p", "-process", p.name,
               "-noanalysis", "-readOnly", "-scriptPath", GHIDRA_SCRIPTS,
               "-postScript", "Xrefs.java", str(tmp), mode, target, str(depth)]
        rc, o, e = run(cmd, timeout=600, allow_fail=True, cwd=str(work))
        if not tmp.exists() or tmp.stat().st_size == 0:
            tail = "\n".join((o + e).splitlines()[-20:])
            raise ToolError(f"Ghidra xrefs failed (exit {rc}):\n{tail}")
        tmp.rename(cached)
    text = cached.read_text(errors="replace")
    if text.startswith("NOTFOUND "):
        raise ToolError(text[9:].strip() + ". Call decompile without function to list function names.")
    return note + _page(text, a, 16000)


# ---------------------------------------------------------------- firmware / archives

def t_binwalk_scan(pid, a, out, work):
    return sh(["binwalk", str(resolve(pid, a["path"]))], timeout=300)


def t_extract(pid, a, out, work):
    p = resolve(pid, a["path"])
    ft = filetype(p)
    dest = out / "extracted" / p.name
    dest.mkdir(parents=True, exist_ok=True)
    method = a.get("method") or "auto"
    log = []

    if method == "auto":
        low = ft.lower()
        if p.suffix.lower() == ".apk" or "android package" in low:
            method = "apktool"
        elif "upx" in sh(["upx", "-t", str(p)], timeout=30, allow_fail=True).lower() and \
                run(["upx", "-t", str(p)], timeout=30, allow_fail=True)[0] == 0:
            method = "upx"
        elif "squashfs" in low:
            method = "unsquashfs"
        elif "device tree blob" in low or p.suffix.lower() == ".dts":
            method = "dtc"
        elif "ubi image" in low:
            method = "ubi"
        elif "jffs2" in low:
            method = "jffs2"
        elif "u-boot legacy uimage" in low:
            method = "uimage"
        elif any(k in low for k in ("zip", "7-zip", "rar", "gzip", "bzip2", "xz ", "xz compressed",
                                     "zstandard", "tar archive", "cpio", "iso 9660", "cab", "lzma",
                                     "microsoft cabinet", "posix tar")):
            method = "7z"
        elif "lz4" in low:
            method = "lz4"
        else:
            method = "binwalk"
    log.append(f"type: {ft}\nmethod: {method}")

    if method == "apktool":
        rc, o, e = run(["apktool", "d", "-f", "-o", str(dest / "apktool"), str(p)], timeout=600, allow_fail=True)
        log.append((o + e)[-2000:])
        run(["7z", "x", "-y", f"-o{dest / 'raw'}", str(p)], timeout=600, allow_fail=True)
    elif method == "upx":
        rc, o, e = run(["upx", "-d", "-o", str(dest / p.name), str(p)], timeout=300, allow_fail=True)
        log.append((o + e)[-1500:])
    elif method == "unsquashfs":
        rc, o, e = run(["unsquashfs", "-n", "-no-xattrs", "-ignore-errors", "-d", str(dest / "root"), str(p)],
                       timeout=600, allow_fail=True)
        log.append((o + e)[-1500:])
    elif method == "dtc":
        src = p
        if p.read_bytes()[:4] != b"\xd0\x0d\xfe\xed":  # a .dts source: compile it first
            src = dest / (p.stem + ".dtb")
            rc, o, e = run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", str(src), str(p)], timeout=60, allow_fail=True)
            log.append((o + e)[-1500:])
        else:
            rc, o, e = run(["dtc", "-q", "-I", "dtb", "-O", "dts", "-o", str(dest / (p.stem + ".dts")), str(p)],
                           timeout=60, allow_fail=True)
            log.append((o + e)[-1500:])
        if src.exists():
            summ = _fdt_summary(src.read_bytes())
            (dest / (p.stem + ".summary.txt")).write_text(summ + "\n")
            log.append("--- hardware summary (also saved as .summary.txt; compare two boards with diff mode text) ---\n"
                       + summ[:12000] + ("\n[...see the .summary.txt file]" if len(summ) > 12000 else ""))
    elif method == "ubi":
        rc, o, e = run(["ubireader_extract_files", "-k", "-o", str(dest), str(p)], timeout=600, allow_fail=True)
        log.append((o + e)[-1500:])
    elif method == "jffs2":
        rc, o, e = run(["jefferson", "-f", "-d", str(dest / "root"), str(p)], timeout=600, allow_fail=True)
        log.append((o + e)[-1500:])
    elif method == "uimage":
        log.append(sh(["dumpimage", "-l", str(p)], timeout=60, allow_fail=True))
        run(["dumpimage", "-T", "kernel", "-p", "0", "-o", str(dest / "image0.bin"), str(p)],
            timeout=120, allow_fail=True)
    elif method == "7z":
        rc, o, e = run(["7z", "x", "-y", f"-o{dest}", str(p)], timeout=600, allow_fail=True)
        log.append((o + e)[-1500:])
    elif method == "lz4":
        rc, o, e = run(["lz4", "-d", "-f", str(p), str(dest / (p.stem or "out"))], timeout=300, allow_fail=True)
        log.append((o + e)[-1500:])
    elif method == "binwalk":
        rc, o, e = run(["binwalk", "-e", "-M", "-d", "3", "-C", str(dest), str(p)], timeout=900, allow_fail=True)
        log.append(o[-3000:])
    else:
        raise ToolError(f"unknown method '{method}'")

    files = [x for x in dest.rglob("*") if x.is_file()]
    base = out
    listing = "\n".join(f"{x.relative_to(base).as_posix()}  ({x.stat().st_size} bytes)" for x in files[:150])
    more = f"\n... and {len(files) - 150} more (use list_files)" if len(files) > 150 else ""
    return "\n".join(log) + f"\n\nExtracted {len(files)} files:\n{listing}{more}"

def _fdt_summary(data: bytes) -> str:
    """Hardware map from a flattened device tree: every device node with its compatible string, status,
    register ranges (decoded with the parent's #address-cells/#size-cells), interrupts, clocks and other
    phandle links resolved to node paths."""
    import struct
    if data[:4] != b"\xd0\x0d\xfe\xed":
        raise ToolError("not a device tree blob")
    _, _, off_struct, off_str, _, _, _, _, _, size_struct = struct.unpack(">10I", data[:40])
    strs = data[off_str:]
    i, end = off_struct, off_struct + size_struct
    stack, nodes = [], []

    def cstr(b, o):
        return b[o:b.index(b"\0", o)].decode(errors="replace")
    while i < end:
        tok = struct.unpack(">I", data[i:i + 4])[0]
        i += 4
        if tok == 1:  # BEGIN_NODE
            name = cstr(data, i)
            i = (i + len(name.encode()) + 1 + 3) & ~3
            parent = stack[-1] if stack else None
            path = "/" if not stack else (parent["path"].rstrip("/") + "/" + name)
            n = {"path": path, "name": name, "props": {}, "parent": parent}
            nodes.append(n)
            stack.append(n)
        elif tok == 2:
            stack.pop()
        elif tok == 3:
            ln, no = struct.unpack(">II", data[i:i + 8])
            i += 8
            stack[-1]["props"][cstr(strs, no)] = data[i:i + ln]
            i = (i + ln + 3) & ~3
        elif tok == 4:
            continue
        elif tok == 9:
            break
        else:
            raise ToolError(f"bad device tree token {tok} at {i - 4}")
    ph = {}
    for n in nodes:
        for k in ("phandle", "linux,phandle"):
            if k in n["props"] and len(n["props"][k]) == 4:
                ph[struct.unpack(">I", n["props"][k])[0]] = n["path"]

    def cells(n, key, dflt):
        v = n["props"].get(key) if n else None
        return struct.unpack(">I", v)[0] if v and len(v) == 4 else dflt

    def u32s(b):
        return list(struct.unpack(f">{len(b) // 4}I", b[:len(b) // 4 * 4]))

    def text(b):
        parts = [x.decode(errors="replace") for x in b.rstrip(b"\0").split(b"\0")]
        return ", ".join(parts)

    def num(c):
        v = 0
        for x in c:
            v = (v << 32) | x
        return v
    root = nodes[0] if nodes else {"props": {}}
    L = []
    for k in ("model", "compatible"):
        if k in root["props"]:
            L.append(f"{k}: {text(root['props'][k])}")
    for n in nodes:
        if n["path"] == "/chosen":
            for k in ("bootargs", "stdout-path"):
                if k in n["props"]:
                    L.append(f"chosen {k}: {text(n['props'][k])}")
    L.append("")
    L.append("DEVICES (path | compatible | status | reg [address size] | interrupts | links):")
    for n in nodes:
        pr = n["props"]
        if not ("compatible" in pr or "reg" in pr) or n["path"] == "/":
            continue
        par = n["parent"]
        ac, sc = cells(par, "#address-cells", 2), cells(par, "#size-cells", 1)
        regs = []
        if "reg" in pr and ac:
            c = u32s(pr["reg"])
            step = ac + sc
            for j in range(0, len(c) - step + 1, step):
                a0, s0 = num(c[j:j + ac]), num(c[j + ac:j + step]) if sc else 0
                regs.append(f"0x{a0:x}" + (f" +0x{s0:x}" if sc else ""))
        irq = ""
        if "interrupts" in pr:
            irq = "irq " + " ".join(str(x) for x in u32s(pr["interrupts"])[:12])
        links = []
        for k, v in pr.items():
            if k in ("clocks", "resets", "dmas", "phys", "power-domains", "interrupt-parent", "gpios") or k.endswith("-gpios") \
                    or k.endswith("-supply") or k.startswith("pinctrl-") and k != "pinctrl-names":
                tgt = [ph.get(x) for x in u32s(v)]
                named = sorted({t.rsplit("/", 1)[-1] for t in tgt if t})
                if named:
                    links.append(f"{k}->{','.join(named[:4])}")
        st = text(pr["status"]) if "status" in pr else "okay"
        comp = text(pr["compatible"]) if "compatible" in pr else "-"
        L.append(f"{n['path']} | {comp} | {st} | {' '.join(regs[:6]) or '-'} | {irq or '-'} | {' '.join(links) or '-'}")
    return "\n".join(L)


# ---------------------------------------------------------------- compare / signatures

def t_diff(pid, a, out, work):
    pa, pb = resolve(pid, a["path_a"]), resolve(pid, a["path_b"])
    mode = a.get("mode", "summary")
    if mode == "functions":
        return sh(["radiff2", "-AC", str(pa), str(pb)], timeout=600, allow_fail=True) or "(no output)"
    if mode == "text":
        import difflib
        ta = pa.read_text(errors="replace").splitlines()
        tb = pb.read_text(errors="replace").splitlines()
        d = list(difflib.unified_diff(ta, tb, a["path_a"], a["path_b"], n=1, lineterm=""))
        return (f"{len(d)} diff lines\n" + "\n".join(d[:1500])) if d else "the files are identical as text"
    if mode == "bytes":
        o = sh(["radiff2", str(pa), str(pb)], timeout=300, allow_fail=True)
        lines = o.splitlines()
        return f"{len(lines)} differing byte runs (offset a / bytes a / bytes b / offset b):\n" + "\n".join(lines[:400])
    sa, sb = pa.stat().st_size, pb.stat().st_size
    sim = sh(["radiff2", "-s", str(pa), str(pb)], timeout=300, allow_fail=True).strip()
    return (f"a: {a['path_a']} {sa} bytes sha256 {sha256(pa)}\nb: {a['path_b']} {sb} bytes sha256 {sha256(pb)}\n"
            f"{sim}\nUse mode=bytes for byte differences or mode=functions for function-level changes.")


def t_yara(pid, a, out, work):
    rules = a.get("rules") or ""
    if not rules.strip():
        raise ToolError("rules text is required")
    rf = work / "rules.yar"
    rf.write_text(rules)
    target = resolve(pid, a["path"]) if a.get("path") else proj(pid)
    rc, o, e = run(["yara", "-s", "-r", "-w", str(rf), str(target)], timeout=300, allow_fail=True)
    if rc != 0 and e.strip():
        raise ToolError(f"yara error: {e.strip()[-2000:]}")
    o = o.replace(str(proj(pid)) + "/", "")
    return o.strip() or "no rule matched"

# ---------------------------------------------------------------- captures

def t_pcap(pid, a, out, work):
    p = str(resolve(pid, a["path"]))
    mode, flt = a.get("mode", "summary"), a.get("filter")
    lim = str(clamp(a.get("limit"), 1, 2000, 200))
    if mode == "summary":
        info = sh(["capinfos", p], timeout=120, allow_fail=True)
        phs = sh(["tshark", "-n", "-r", p, "-q", "-z", "io,phs"], timeout=300, allow_fail=True)
        return info + "\n" + phs
    if mode == "conversations":
        return "\n".join(sh(["tshark", "-n", "-r", p, "-q", "-z", f"conv,{proto}"], timeout=300, allow_fail=True)
                         for proto in ("tcp", "udp"))
    if mode == "packets":
        cmd = ["tshark", "-n", "-r", p, "-c", lim] + (["-Y", flt] if flt else [])
        return sh(cmd, timeout=300, allow_fail=True) or "no packets matched"
    if mode == "detail":
        cmd = ["tshark", "-n", "-r", p, "-V", "-c", str(clamp(a.get("limit"), 1, 20, 3))] + (["-Y", flt] if flt else [])
        return sh(cmd, timeout=300, allow_fail=True) or "no packets matched"
    if mode == "fields":
        fields = a.get("fields") or []
        if not fields:
            raise ToolError("fields mode needs fields, e.g. ['ip.src','tcp.dstport']")
        cmd = ["tshark", "-n", "-r", p, "-T", "fields", "-E", "header=y", "-E", "separator=\t"]
        for f in fields:
            cmd += ["-e", str(f)]
        cmd += (["-Y", flt] if flt else []) + ["-c", lim]
        return sh(cmd, timeout=300, allow_fail=True)
    if mode == "follow":
        proto = a.get("protocol", "tcp")
        return sh(["tshark", "-n", "-r", p, "-q", "-z", f"follow,{proto},ascii,{clamp(a.get('stream'), 0, 10**6, 0)}"],
                  timeout=300, allow_fail=True)
    raise ToolError("mode must be summary, conversations, packets, detail, fields or follow")


STD_BAUDS = [300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 76800, 115200,
             230400, 250000, 460800, 500000, 921600, 1000000, 1500000, 2000000, 3000000]


def _uart_auto(p: Path, a: dict) -> str:
    """Raw 1-byte-per-sample dump -> measure the bit time on a channel, snap to a standard baud rate,
    decode 8N1 and return the text. Does the fiddly part (baud detection) for the model."""
    rate = int(a.get("samplerate") or 0)
    if rate <= 0:
        raise ToolError("uart_auto needs samplerate (samples per second of the capture, e.g. 1000000)")
    ch = int(str(a.get("channel", 0)).lstrip("Dd") or 0)
    data = p.read_bytes()
    if p.suffix.lower() in (".sr", ".vcd", ".csv"):
        raise ToolError("uart_auto reads raw one-byte-per-sample dumps; use mode decode for .sr/.vcd/.csv")
    bits = bytes((b >> ch) & 1 for b in data)
    runs, cur, n = [], bits[0], 0
    for b in bits:
        if b == cur:
            n += 1
        else:
            runs.append(n)
            cur, n = b, 1
    runs = sorted(r for r in runs[1:] if r > 1)  # drop the leading idle and 1-sample glitches
    if len(runs) < 20:
        raise ToolError(f"channel {ch} has almost no transitions ({len(runs)}); try another channel")
    bit = sum(runs[: max(5, len(runs) // 10)]) / max(5, len(runs) // 10)  # shortest pulses ≈ one bit
    est = rate / bit
    baud = min(STD_BAUDS, key=lambda s: abs(s - est) / s)
    inv = sum(bits) < len(bits) / 2  # idle low means an inverted line
    text = bytearray()
    step, i, N = rate / baud, 0, len(bits)
    idle = 0 if inv else 1
    while i < N - int(10 * step):
        if bits[i] != idle and (i == 0 or bits[i - 1] == idle):  # start bit edge
            c = 0
            for k in range(8):
                s = bits[int(i + (1.5 + k) * step)]
                c |= (s ^ inv) << k
            text.append(c)
            i = int(i + 9.5 * step)
        else:
            i += 1
    out = text.decode("latin-1")
    printable = sum(32 <= b < 127 or b in (9, 10, 13) for b in text) / max(len(text), 1)
    return (f"channel D{ch}: shortest pulses ≈ {bit:.1f} samples -> {est:.0f} baud, snapped to {baud} "
            f"(8N1{', inverted' if inv else ''}). {len(text)} bytes decoded, {printable:.0%} printable.\n"
            f"--- decoded text ---\n{out}")


def t_sigrok(pid, a, out, work):
    mode = a.get("mode", "decode")
    if mode == "list_decoders":
        o = sh(["sigrok-cli", "-L"], timeout=60)
        m = re.search(r"Supported protocol decoders:\n(.*?)(\n\n|\Z)", o, re.S)
        return m.group(1) if m else o
    if mode == "decoder_help":
        return sh(["sigrok-cli", "-P", a.get("decoder", "uart"), "--show"], timeout=60, allow_fail=True)
    p = str(resolve(pid, a["path"]))
    if mode == "uart_auto":
        return _uart_auto(Path(p), a)
    cmd = ["sigrok-cli", "-i", p]
    fmt = (a.get("input_format") or "").strip()
    if fmt.startswith(("raw", "bin:")) or (not fmt and not p.lower().endswith((".sr", ".vcd", ".csv"))):
        # raw dumps (1 sample per byte) are sigrok's 'binary' input; channels are named 0..7
        rate = a.get("samplerate") or (re.search(r"samplerate=(\d+)", fmt) or [None, None])[1]
        fmt = "binary:numchannels=8" + (f":samplerate={rate}" if rate else "")
    if fmt:
        cmd += ["-I", fmt]
    if a.get("decoder"):
        a["decoder"] = re.sub(r"=D(\d)\b", r"=\1", a["decoder"]) if fmt.startswith("binary") else a["decoder"]
    if mode == "show":
        return sh(cmd + ["--show"], timeout=120, allow_fail=True)
    if not a.get("decoder"):
        raise ToolError("decoder is required, e.g. 'uart:rx=D0:baudrate=115200' or 'i2c:scl=D0:sda=D1'")
    cmd += ["-P", a["decoder"]]
    if a.get("annotations"):
        cmd += ["-A", a["annotations"]]
    rc, o, e = run(cmd, timeout=600, allow_fail=True)
    if not o.strip():
        raise ToolError((e or "no output").strip()[-2000:])
    hexes = re.findall(r"(?m)^[\w-]+: ([0-9A-Fa-f]{2})$", o)
    if hexes and len(hexes) > 0.8 * len(o.splitlines()):  # byte-per-line decoder output: also show it as text
        txt = bytes(int(h, 16) for h in hexes).decode("latin-1")
        return f"{len(hexes)} bytes decoded. As text:\n{txt}\n--- raw decoder output (first 200 lines) ---\n" + \
            "\n".join(o.splitlines()[:200])
    return o

# ---------------------------------------------------------------- code execution (sandbox only)

ARCH_QEMU = [
    (r"aarch64|arm64", "qemu-aarch64"), (r"\bARM\b", "qemu-arm"),
    (r"MIPS.*MSB.*64|MIPS64.*MSB", "qemu-mips64"), (r"MIPS.*LSB.*64|MIPS64.*LSB", "qemu-mips64el"),
    (r"MIPS.*MSB", "qemu-mips"), (r"MIPS.*LSB", "qemu-mipsel"),
    (r"PowerPC.*64|64-bit PowerPC", "qemu-ppc64"), (r"PowerPC", "qemu-ppc"),
    (r"RISC-V.*64", "qemu-riscv64"), (r"RISC-V", "qemu-riscv32"),
    (r"Intel 80386|i386", "qemu-i386"), (r"SPARC", "qemu-sparc"), (r"Motorola|m68k", "qemu-m68k"),
]


def runner_for(ft: str) -> str | None:
    if "x86-64" in ft:
        return None  # native
    for rx, q in ARCH_QEMU:
        if re.search(rx, ft):
            return q
    raise ToolError(f"don't know how to run this file type: {ft}")


def t_python(pid, a, out, work):
    code = a.get("code") or ""
    if not code.strip():
        raise ToolError("code is required")
    (work / "out").mkdir(exist_ok=True)
    (work / "main.py").write_text(code)
    env = {"PATH": "/venv/bin:/usr/bin:/bin", "PROJECT": str(proj(pid)), "HOME": str(work),
           "PYTHONIOENCODING": "utf-8"}
    t = clamp(a.get("timeout"), 1, 300, 60)
    rc, o, e = run(["/venv/bin/python", "-I", "main.py"], timeout=t, cwd=str(work), env=env,
                   allow_fail=True, limit_mem=2 << 30)
    produced = [x for x in (work / "out").rglob("*") if x.is_file()]
    if produced:
        shutil.copytree(work / "out", out / "out", dirs_exist_ok=True)
    res = o
    if e.strip():
        res += ("\n--- stderr ---\n" if o else "") + e[-6000:]
    if rc != 0:
        res += f"\n[exit code {rc}]"
    if produced:
        res += "\n[saved to project: " + ", ".join("out/" + x.relative_to(work / "out").as_posix()
                                                     for x in produced[:30]) + "]"
    return res.strip() or "(no output; use print())"


def t_run(pid, a, out, work):
    p = resolve(pid, a["path"])
    ft = filetype(p)
    managed = None
    if "Mono/.Net assembly" in ft:
        managed = "dotnet"
    elif p.suffix.lower() == ".jar" or "Java archive" in ft:
        managed = "java"
    elif "ELF" not in ft:
        raise ToolError(f"can run ELF executables, .NET assemblies and .jar files; this is: {ft}")
    q = None if managed else runner_for(ft)
    exe = work / p.name
    shutil.copy(p, exe)
    exe.chmod(0o755)
    if managed == "dotnet":  # bring along sibling assemblies/config, and make a runtimeconfig if there is none
        for sib in p.parent.iterdir():
            if sib.is_file() and sib != p and sib.suffix.lower() in (".dll", ".json"):
                shutil.copy(sib, work / sib.name)
        rc_json = work / (p.stem + ".runtimeconfig.json")
        if not rc_json.exists():
            rc_json.write_text('{"runtimeOptions":{"tfm":"net10.0","rollForward":"Major","framework":'
                               '{"name":"Microsoft.NETCore.App","version":"6.0.0"}}}')
    args = [str(x) for x in (a.get("args") or [])]
    t = clamp(a.get("timeout"), 1, 120, 20)
    trace = bool(a.get("trace"))
    sysroot = str(resolve(pid, a["sysroot"])) if a.get("sysroot") else None
    if q:
        cmd = [q] + (["-L", sysroot] if sysroot else []) + (["-strace"] if trace else []) + [str(exe)] + args
    else:
        launch = {"dotnet": ["dotnet", str(exe)], "java": ["java", "-jar", str(exe)]}.get(managed, [str(exe)])
        cmd = (["strace", "-f", "-s", "200", "-o", str(work / "trace.txt")] if trace else []) + launch + args
    stdin = (a.get("stdin") or "").encode()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work)}
    if managed == "dotnet":
        env.update({"DOTNET_ROOT": "/usr/lib/dotnet", "DOTNET_ROLL_FORWARD": "Major", "DOTNET_NOLOGO": "1",
                    "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_CLI_HOME": str(work)})
    if managed == "java":
        env["JAVA_TOOL_OPTIONS"] = "-Djava.io.tmpdir=/tmp"
    try:
        rc, o, e = run(cmd, timeout=t, cwd=str(work), stdin=stdin, env=env, allow_fail=True)
    except ToolError as err:
        return f"{err}"
    res = [f"runner: {managed or q or 'native'}{' + syscall trace' if trace else ''}", f"exit code: {rc}",
           "--- stdout ---", o[-20000:] or "(empty)"]
    if e.strip():
        res += ["--- stderr ---", e[-20000:]]
    tf = work / "trace.txt"
    if tf.exists():
        res += ["--- strace ---", tf.read_text(errors="replace")[-30000:]]
    return "\n".join(res)


def t_gdb(pid, a, out, work):
    p = resolve(pid, a["path"])
    ft = filetype(p)
    if "ELF" not in ft:
        raise ToolError(f"gdb debugs ELF executables; this is: {ft}")
    if "x86-64" not in ft:
        return _gdb_qemu(pid, p, ft, a, work)
    exe = work / p.name
    shutil.copy(p, exe)
    exe.chmod(0o755)
    (work / "input.txt").write_text(a.get("stdin") or "")
    cmds = a.get("commands") or []
    if isinstance(cmds, str):
        cmds = [c for c in cmds.splitlines() if c.strip()]
    gcmd = ["gdb-multiarch", "-batch", "-nx", "-ex", "set pagination off", "-ex", "set confirm off",
            "-ex", "set disable-randomization on"]
    for c in cmds:
        if c.strip().startswith(GDB_BLOCKED):
            raise ToolError(f"gdb command not allowed: {c}")
    if any("$base" in c for c in cmds):
        # Stop at the first instruction, read where the binary got loaded, expose it as $base, then let
        # the model's own run/start continue the same process (restarting would move the base again).
        first_run = next((c.strip() for c in cmds if c.strip() and c.split()[0] in ("run", "r", "start")), "run")
        gcmd += ["-ex", "starti " + first_run.partition(" ")[2], "-ex",
                 "python m=[l.split()[0] for l in gdb.execute('info proc mappings',to_string=True)"
                 f".splitlines() if l.strip().endswith('{exe}')]; gdb.execute('set $base='+m[0])",
                 "-ex", "printf \"[$base = 0x%lx: load address of the binary]\\n\", $base"]
        cmds = [("continue" if c.strip().split()[0] in ("run", "r", "start") else c)
                for c in cmds if c.strip() and c.strip().split()[0] != "starti"]
    for c in cmds:
        gcmd += ["-ex", c]
    gcmd += ["--args", str(exe)] + [str(x) for x in (a.get("args") or [])]
    t = clamp(a.get("timeout"), 1, 180, 60)
    rc, o, e = run(gcmd, timeout=t, cwd=str(work), env={"PATH": "/usr/bin:/bin", "HOME": str(work)},
                   allow_fail=True)
    return (o + ("\n--- stderr ---\n" + e if e.strip() else ""))[-40000:] or "(no output)"


GDB_BLOCKED = ("shell", "!", "pipe", "|", "python", "source", "dump", "restore", "target", "attach", "file ",
               "exec-file", "symbol-file", "add-symbol-file", "remote")


def _gdb_qemu(pid, p: Path, ft: str, a: dict, work: Path) -> str:
    """Non-x86 ELF: run it under qemu-user with its gdb stub on loopback and drive gdb-multiarch."""
    import socket
    import subprocess
    q = runner_for(ft)
    exe = work / p.name
    shutil.copy(p, exe)
    exe.chmod(0o755)
    cmds = a.get("commands") or []
    if isinstance(cmds, str):
        cmds = [c for c in cmds.splitlines() if c.strip()]
    for c in cmds:
        if c.strip().startswith(GDB_BLOCKED):
            raise ToolError(f"gdb command not allowed: {c}")
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    sysroot = str(resolve(pid, a["sysroot"])) if a.get("sysroot") else None
    (work / "input.txt").write_text(a.get("stdin") or "")
    qcmd = [q, "-g", str(port)] + (["-L", sysroot] if sysroot else []) + [str(exe)] + [str(x) for x in (a.get("args") or [])]
    pout = open(work / "prog.out", "wb")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work)}
    proc = subprocess.Popen(qcmd, cwd=str(work), stdin=open(work / "input.txt", "rb"), stdout=pout,
                            stderr=subprocess.STDOUT, env=env, start_new_session=True)
    try:
        # the program is already started (stopped at its first instruction): run/start mean continue
        body = [("continue" if c.strip().split()[0] in ("run", "r", "start", "starti") else c)
                for c in cmds if c.strip()]
        base_py = ("python\n"
                   "import re\n"
                   "b=0\n"
                   "try:\n"
                   "    av=gdb.execute('info auxv',to_string=True)\n"
                   "    ent=int(re.search(r'AT_ENTRY\\s.*?(0x[0-9a-f]+)',av).group(1),16)\n"
                   "    st=int(re.search(r'Entry point: (0x[0-9a-f]+)',gdb.execute('info files',to_string=True)).group(1),16)\n"
                   "    b=ent-st\n"
                   "except Exception:\n"
                   "    pass\n"
                   "gdb.execute('set $base=%d' % b)\n"
                   "end\n")
        script = work / "cmds.gdb"
        script.write_text("set pagination off\nset confirm off\nset architecture auto\n"
                          f"target remote 127.0.0.1:{port}\n" + base_py +
                          'printf "[$base = 0x%lx: load address of the binary (0 if not position-independent)]\\n", $base\n' +
                          "\n".join(body) + "\n")
        import time as _t
        # Wait for the stub to listen. Never probe it by connecting: qemu accepts exactly one debugger
        # connection, so a probe would take gdb's place and let the program run free.
        want = f":{port:04X} "
        for _ in range(100):
            try:
                if any(want in ln and ln.split()[3] == "0A" for ln in open("/proc/net/tcp").read().splitlines()[1:]):
                    break
            except OSError:
                _t.sleep(0.5)
                break
            if proc.poll() is not None:
                break
            _t.sleep(0.05)
        t = clamp(a.get("timeout"), 1, 180, 60)
        rc, o, e = run(["gdb-multiarch", "-batch", "-nx", "-x", str(script), str(exe)], timeout=t,
                       cwd=str(work), env=env, allow_fail=True)
    finally:
        try:
            os.killpg(proc.pid, 9)
        except Exception:
            pass
        proc.wait(timeout=10)
        pout.close()
    prog = (work / "prog.out").read_text(errors="replace")
    head = f"[{q} gdb stub; {ft.split(',')[1].strip() if ',' in ft else ft}]\n"
    return (head + o + ("\n--- gdb stderr ---\n" + e if e.strip() else "") +
            ("\n--- program output ---\n" + prog[-8000:] if prog.strip() else ""))[-40000:]


# ---------------------------------------------------------------- managed code: Java/Android, .NET

MANAGED_CACHE = Path("/jobs/managed")
# Library packages hidden from the class list (still searchable and readable).
LIB_PREFIXES = ("android/", "androidx/", "kotlin/", "kotlinx/", "com/google/", "java/", "javax/",
                "org/intellij/", "org/jetbrains/", "okhttp3/", "okio/", "retrofit2/", "dagger/",
                "System/", "Microsoft/", "Newtonsoft/")


def _managed_kind(p: Path) -> str | None:
    ft = filetype(p).lower()
    with open(p, "rb") as fh:
        head = fh.read(4)
    if "mono/.net assembly" in ft or ".net" in ft and "pe32" in ft:
        return "dotnet"
    if head[:4] == b"dex\n" or head == b"\xca\xfe\xba\xbe" and "compiled java class" in ft:
        return "java"
    if head[:2] == b"PK" and p.suffix.lower() in (".apk", ".jar", ".aar", ".xapk", ".apks", ".war", ".zip"):
        return "java"
    if "compiled java class" in ft or "dalvik dex" in ft or "android package" in ft or "java archive" in ft:
        return "java"
    return None


def _managed_decompile(p: Path) -> tuple[str, Path, str]:
    kind = _managed_kind(p)
    if not kind:
        raise ToolError(f"not a Java/Android or .NET file ({filetype(p)}). For native code use decompile.")
    dest = MANAGED_CACHE / f"{sha256(p)[:24]}-{kind}"
    note = ""
    if not (dest / ".done").exists():
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        if kind == "java":
            cmd = ["/opt/jadx/bin/jadx", "--show-bad-code", "--deobf", "--deobf-min", "2",
                   "-j", "3", "-d", str(dest), str(p)]
            env = dict(os.environ, JAVA_OPTS="-Xmx2g", JADX_OPTS="-Xmx2g")
        else:
            cmd = ["/opt/ilspy/ilspycmd", "-p", "-o", str(dest / "sources"), str(p)]
            env = dict(os.environ, DOTNET_ROLL_FORWARD="Major", DOTNET_CLI_TELEMETRY_OPTOUT="1",
                       DOTNET_NOLOGO="1", HOME=str(dest))
        rc, o, e = run(cmd, timeout=1200, allow_fail=True, env=env)
        n = sum(1 for _ in dest.rglob("*.java")) + sum(1 for _ in dest.rglob("*.cs"))
        if n == 0:
            raise ToolError(f"{'jadx' if kind == 'java' else 'ILSpy'} produced no source (exit {rc}):\n"
                            + "\n".join((o + e).splitlines()[-20:]))
        (dest / ".done").write_text(str(rc))
        note = f"(decompiled with {'jadx' if kind == 'java' else 'ILSpy'}; later calls on this file are instant)\n"
        if rc != 0:
            note += f"(the decompiler reported errors on some methods; output is partial where it failed)\n"
    return kind, dest, note


def _src_files(dest: Path) -> list[tuple[str, Path]]:
    out = []
    for f in dest.rglob("*"):
        if f.suffix in (".java", ".cs") and f.is_file():
            r = f.relative_to(dest).as_posix()
            r = re.sub(r"^(sources/)", "", r)
            out.append((r, f))
    return sorted(out)


def t_decompile_managed(pid, a, out, work):
    p = resolve(pid, a["path"])
    kind, dest, note = _managed_decompile(p)
    files = _src_files(dest)
    cls = (a.get("class") or "").strip()
    grep = (a.get("grep") or "").strip()
    if grep:
        try:
            rx = re.compile(grep, re.I)
        except re.error as ex:
            raise ToolError(f"bad regex: {ex}")
        hits, total = [], 0
        for r, f in files:
            for i, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
                if rx.search(line):
                    total += 1
                    if len(hits) < 200:
                        hits.append(f"{r}:{i}: {line.strip()[:220]}")
        return note + (f"{total} matching lines" + (" (first 200)" if total > 200 else "") + ":\n"
                       + "\n".join(hits) if hits else f"no lines match /{grep}/")
    if cls:
        # accept "com.a.b.C", "com/a/b/C.java", "Kestrel.Licensing/Q.cs", "sources/..." alike
        norm = lambda x: re.sub(r"\.(java|cs)$", "", x.strip().lower().removeprefix("sources/")).replace(".", "/")
        want = norm(cls)
        exact = [(r, f) for r, f in files if norm(r) == want or norm(r).endswith("/" + want)]
        hits = exact or [(r, f) for r, f in files if want in norm(r)]
        if not hits:
            raise ToolError(f"no class matching '{cls}'. Call without class to list them, or use grep.")
        start = clamp(a.get("offset"), 0, 10**8, 0)
        parts = []
        for r, f in hits[:3]:
            src = f.read_text(errors="replace")
            body = src[start:start + 30000]
            more = len(src) - start - len(body)
            parts.append(f"// ==== {r} ({len(src)} chars) ====\n{body}"
                         + (f"\n// [{more} more chars: call again with offset={start + len(body)}]" if more > 0 else ""))
        extra = f"\n[{len(hits) - 3} more matches: {', '.join(r for r, _ in hits[3:12])}]" if len(hits) > 3 else ""
        return note + "\n".join(parts) + extra
    app = [(r, f) for r, f in files if not r.startswith(LIB_PREFIXES)]
    lib = len(files) - len(app)
    head = note + f"{kind}: {len(files)} source files ({len(app)} app, {lib} library hidden)\n"
    if kind == "dotnet":  # embedded resources: save them into the project so other tools can read them
        src_root = dest / "sources"
        res = [f for f in src_root.rglob("*") if f.is_file() and f.suffix not in (".cs", ".csproj")]
        if res:
            to = out / "extracted" / "resources" / p.stem
            head += f"embedded resources ({len(res)}), saved to the project:\n"
            for f in sorted(res)[:100]:
                r = f.relative_to(src_root).as_posix()
                if f.stat().st_size <= 50 << 20:
                    (to / r).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(f, to / r)
                head += f"  extracted/resources/{p.stem}/{r}\t{f.stat().st_size} bytes\n"
            head += "  (read them with hexdump or python)\n"
    man = next(dest.rglob("AndroidManifest.xml"), None)
    if man:
        head += "AndroidManifest.xml (start):\n" + man.read_text(errors="replace")[:3000] + "\n----\n"
    lines = [f"{r}\t{f.stat().st_size} bytes" for r, f in sorted(app, key=lambda x: x[0])][:600]
    return head + "\n".join(lines) + ("\n[list truncated at 600]" if len(app) > 600 else "") + \
        "\nCall again with class=<name or path> to read one, or grep=<regex> to search all sources."


# ---------------------------------------------------------------- FLARE: capa, FLOSS, GoReSym, demangle

FLARE = Path("/opt/flare")
FLARE_CACHE = Path("/jobs/flare")


def _flare_env(work):
    return {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": "/tmp", "LANG": "C.UTF-8",
            "COLUMNS": "160", "NO_COLOR": "1", "TERM": "dumb"}


def _cached(kind: str, p: Path, key: str, produce) -> str:
    """Caches slow whole-file analyses by file hash + options."""
    d = FLARE_CACHE / kind
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sha256(p)}-{hashlib.sha256(key.encode()).hexdigest()[:12]}.txt"
    if f.exists():
        return f.read_text(errors="replace")
    out = produce()
    f.write_text(out)
    return out


def _page(text: str, a: dict, size=20000) -> str:
    grep = (a.get("grep") or "").strip()
    if grep:
        try:
            rx = re.compile(grep, re.I)
        except re.error as ex:
            raise ToolError(f"bad regex: {ex}")
        lines = [l for l in text.splitlines() if rx.search(l)]
        return f"{len(lines)} matching lines" + (" (first 400)" if len(lines) > 400 else "") + ":\n" + "\n".join(lines[:400])
    start = clamp(a.get("offset"), 0, 10**9, 0)
    body = text[start:start + size]
    more = len(text) - start - len(body)
    return body + (f"\n[{more} more chars: call again with offset={start + len(body)}, or use grep]" if more > 0 else "")


def _capa_addr(a):
    v = a.get("value") if isinstance(a, dict) else a
    if isinstance(v, list):
        v = v[0] if v else None
    return hex(v) if isinstance(v, int) else str(v)


def t_capa(pid, a, out, work):
    p = resolve(pid, a["path"])
    fmt = (a.get("format") or "auto").strip()
    if fmt not in ("auto", "pe", "elf", "dotnet", "sc32", "sc64"):
        raise ToolError("format must be auto, pe, elf, dotnet, sc32 or sc64")
    verbose = bool(a.get("verbose"))

    def produce():
        cmd = [str(FLARE / "capa/capa"), "-j", "-f", fmt, str(p)]
        rc, o, e = run(cmd, timeout=900, cwd=str(work), env=_flare_env(work), allow_fail=True)
        try:
            return o if json.loads(o) else o
        except ValueError:
            raise ToolError("capa failed: " + (e.strip()[-2500:] or o[-1500:] or f"exit {rc}"))
    doc = json.loads(_cached("capa", p, f"json|{fmt}", produce))
    meta = doc.get("meta", {}).get("analysis", {})
    L = [f"format {meta.get('format')}  os {meta.get('os')}  arch {meta.get('arch')}"]
    att, mbc, caps = set(), set(), []
    for name, r in (doc.get("rules") or {}).items():
        m = r.get("meta", {})
        if m.get("lib") or m.get("is_subscope_rule"):
            continue
        for t in m.get("attack") or []:
            att.add(f"{t.get('tactic')}: {t.get('technique')}" + (f"::{t['subtechnique']}" if t.get("subtechnique") else "") + f" [{t.get('id')}]")
        for t in m.get("mbc") or []:
            mbc.add(f"{t.get('objective')}: {t.get('behavior')}" + (f"::{t['method']}" if t.get("method") else "") + f" [{t.get('id')}]")
        addrs = [_capa_addr(x[0]) for x in (r.get("matches") or []) if x]
        caps.append((m.get("namespace") or "", name, addrs))
    if att:
        L.append("\nATT&CK:\n" + "\n".join("  " + x for x in sorted(att)))
    if mbc:
        L.append("\nMBC (malware behavior catalog):\n" + "\n".join("  " + x for x in sorted(mbc)))
    L.append(f"\nCAPABILITIES ({len(caps)}), namespace / rule" + (" / where (function or file addresses)" if verbose else
             " (verbose=true adds the addresses)") + ":")
    for ns, name, addrs in sorted(caps):
        where = ""
        if verbose and addrs:
            where = "  @ " + ", ".join(addrs[:12]) + (f" (+{len(addrs) - 12} more)" if len(addrs) > 12 else "")
        L.append(f"  {ns:<40} {name}" + (f"  ({len(addrs)} match{'es' if len(addrs) != 1 else ''})" if not verbose and len(addrs) > 1 else "") + where)
    return _page("\n".join(L), a)


def t_floss(pid, a, out, work):
    p = resolve(pid, a["path"])
    is_pe = p.read_bytes()[:2] == b"MZ"
    fmt0 = (a.get("format") or "auto").strip()
    kinds = a.get("only") or (["decoded", "stack", "tight"] if is_pe or fmt0.startswith("sc") else ["static"])
    if isinstance(kinds, str):
        kinds = [k.strip() for k in kinds.split(",") if k.strip()]
    bad = [k for k in kinds if k not in ("static", "decoded", "stack", "tight")]
    if bad:
        raise ToolError("only may contain static, decoded, stack, tight")
    fmt = (a.get("format") or "auto").strip()
    if fmt not in ("auto", "pe", "sc32", "sc64"):
        raise ToolError("format must be auto, pe, sc32 or sc64")
    min_len = clamp(a.get("min_len"), 3, 100, 5)

    if not (is_pe or fmt.startswith("sc")):
        kinds = ["static"]

    def produce():
        cmd = [str(FLARE / "floss/floss"), "-q", "-n", str(min_len), "-f", fmt,
               "--only"] + kinds + ["--", str(p)]
        rc, o, e = run(cmd, timeout=1200, cwd=str(work), env=_flare_env(work), allow_fail=True)
        if rc != 0 and not o.strip():
            raise ToolError("FLOSS failed: " + (e.strip()[-2500:] or f"exit {rc}"))
        note = "" if (is_pe or fmt.startswith("sc")) else ("[not a PE: FLOSS's decoding/stack-string emulation only works on "
                                                           "Windows PE and shellcode, so this is its language-aware static pass "
                                                           "(Go/Rust strings split properly)]\n")
        if "only supports" in e or "not supported" in e.lower():
            note = "[FLOSS note: " + e.strip()[-600:] + "]\n"
        return note + (o or "(no strings found)")
    return _page(_cached("floss", p, f"{kinds}|{fmt}|{min_len}", produce), a)


def t_goresym(pid, a, out, work):
    p = resolve(pid, a["path"])

    def produce():
        rc, o, e = run([str(FLARE / "goresym/GoReSym"), "-t", "-p", str(p)], timeout=600, cwd=str(work),
                       env=_flare_env(work), allow_fail=True)
        try:
            d = json.loads(o)
        except ValueError:
            raise ToolError("GoReSym could not parse this file (is it a Go binary?): " + (e or o)[-1500:])
        if d.get("Error"):
            raise ToolError("GoReSym: " + str(d["Error"])[:1500])
        L = []
        ti, bi = d.get("TabMeta") or {}, d.get("BuildInfo") or {}
        L.append(f"Go version: {d.get('Version') or bi.get('GoVersion')}   "
                 f"pclntab at {hex(ti['VA']) if ti.get('VA') else '?'}")
        if bi.get("Path") or bi.get("Main"):
            L.append(f"module: {bi.get('Path')}  main: {(bi.get('Main') or {}).get('Path')}")
        for dep in (bi.get("Deps") or [])[:40]:
            L.append(f"  dep {dep.get('Path')} {dep.get('Version')}")
        for st in (bi.get("Settings") or [])[:30]:
            L.append(f"  build {st.get('Key')}={st.get('Value')}")
        mod = (bi.get("Path") or (bi.get("Main") or {}).get("Path") or "").strip()

        def is_user(fn):
            n = fn.get("FullName") or ""
            pkg = n.split(".", 1)[0] if "/" not in n.split(".", 1)[0] else n.rsplit("/", 1)[0] + "/" + n.rsplit("/", 1)[1].split(".", 1)[0]
            first = pkg.split("/", 1)[0]
            if n.startswith("main.") or (mod and (pkg == mod or pkg.startswith(mod + "/"))):
                return True
            return "." in first and not first.startswith(("golang.org", "vendor"))  # third-party module
        allf = d.get("UserFunctions") or []
        uf = [f for f in allf if is_user(f)]
        L.append(f"\nUSER functions ({len(uf)}: main, the module and third-party packages; {len(allf) - len(uf)} "
                 "Go runtime/internal ones hidden), address  name  [source file]:")
        for f in sorted(uf, key=lambda f: f.get("Start", 0)):
            L.append(f"  {hex(f.get('Start', 0))}  {f.get('FullName')}  [{f.get('FileName', '')}]")
        upk = {(f.get("FullName") or "").rsplit(".", 1)[0].split("(")[0].rstrip(".") for f in uf} | {"main"}

        def user_type(n):
            n = n.lstrip("*[]0123456789")
            for k in ("map[", "chan ", "func("):
                if n.startswith(k):
                    return False
            pkg = n.rsplit(".", 1)[0] if "." in n else ""
            return bool(pkg) and (pkg in upk or pkg.split("/")[0] in {u.split("/")[0] for u in upk if "." in u.split("/")[0]})
        alltypes = [t for t in (d.get("Types") or []) if t.get("Str")]
        types, seen_t = [], set()
        for t in alltypes:
            if user_type(t["Str"]) and t["Str"] not in seen_t:
                seen_t.add(t["Str"])
                types.append(t)
        L.append(f"\nUSER TYPES ({len(types)} of {len(alltypes)}; runtime and standard library hidden):")
        for t in types[:300]:
            rec = (t.get("Reconstructed") or "").strip()
            L.append(f"  {hex(t.get('VA', 0))}  {t.get('Str')}" + (f"\n      {rec[:800]}" if rec and "struct" in rec else ""))
        files = sorted({f.get("FileName", "") for f in uf if f.get("FileName")})
        L.append(f"\nSOURCE FILES ({len(files)}):\n" + "\n".join("  " + x for x in files[:200]))
        L.append(f"\n(standard library functions: {len(d.get('StdFunctions') or [])}; use decompile with an "
                 "address above to read a user function)")
        return "\n".join(L)
    return _page(_cached("goresym", p, "v3", produce), a)


def t_demangle(pid, a, out, work):
    names = a.get("names") or []
    if isinstance(names, str):
        names = names.split()
    names = [str(n) for n in names][:500]
    if not names:
        raise ToolError("give names: a list of mangled symbols (C++ _Z..., Rust _R.../_ZN...h<hash>E, D _D...)")
    style = (a.get("style") or "auto").strip()
    if style not in ("auto", "gnu-v3", "rust", "dlang", "java", "gnat"):
        raise ToolError("style must be auto, gnu-v3, rust, dlang, java or gnat")
    rc, o, e = run(["c++filt", "-s", style], timeout=30, stdin=("\n".join(names) + "\n").encode(),
                   env={"PATH": "/usr/bin:/bin"}, allow_fail=True)
    outl = o.splitlines()
    return "\n".join(f"{n}\n  -> {d}" for n, d in zip(names, outl))


# ---------------------------------------------------------------- browser_test

_BROWSER_PY = r"""
import json, sys, time
from playwright.sync_api import sync_playwright
a = json.loads(sys.argv[1])
res = {"console": [], "errors": [], "blocked": []}
with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"])
    pg = b.new_page()
    def route(r):
        u = r.request.url
        if u.startswith(("file:", "data:", "blob:", "about:")):
            r.continue_()
        else:
            res["blocked"].append(u[:200]); r.abort()
    pg.route("**/*", route)
    pg.on("console", lambda m: res["console"].append(f"[{m.type}] {m.text}"[:500]))
    pg.on("pageerror", lambda e: res["errors"].append(str(e)[:800]))
    pg.set_default_timeout(a["wait"] * 1000 + 5000)
    t0 = time.time()
    pg.goto("file://" + a["page"], wait_until="load")
    if a.get("upload"):
        sel = a.get("selector") or "input[type=file]"
        pg.set_input_files(sel, a["upload"])
    pg.wait_for_timeout(a["wait"] * 1000)
    if a.get("script"):
        try:
            v = pg.evaluate("async () => { return await (async () => { " + a["script"] + " })(); }")
            res["script_result"] = json.dumps(v)[:6000] if v is not None else "undefined"
        except Exception as e:
            res["script_error"] = str(e)[:1500]
    res["title"] = pg.title()
    res["text"] = pg.evaluate("() => document.body ? document.body.innerText : ''")
    res["seconds"] = round(time.time() - t0, 1)
    b.close()
print(json.dumps(res))
"""


def t_browser_test(pid, a, out, work):
    page = resolve(pid, a.get("path") or "")
    if page.suffix.lower() not in (".html", ".htm"):
        raise ToolError("path must be an .html file in the project (write it with write_file first)")
    wait = clamp(a.get("wait"), 0, 30, 2)
    args = {"page": str(page), "wait": wait, "script": a.get("script") or "",
            "selector": a.get("selector") or ""}
    if a.get("upload"):
        args["upload"] = str(resolve(pid, a["upload"]))
    (work / "b.py").write_text(_BROWSER_PY)
    env = {"PATH": "/venv/bin:/usr/bin:/bin", "HOME": str(work), "PLAYWRIGHT_BROWSERS_PATH": "/opt/pw",
           "TMPDIR": "/tmp"}
    hard = wait + 60
    # own process group so a hung page's chromium processes are all killed (no RLIMIT_AS: chromium
    # reserves huge address space; the container's memory limit applies)
    pr = subprocess.Popen(["/venv/bin/python", "-I", str(work / "b.py"), json.dumps(args)], cwd=str(work),
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        ob, eb = pr.communicate(timeout=hard)
    except subprocess.TimeoutExpired:
        os.killpg(pr.pid, 9)
        pr.communicate()
        return (f"PAGE HUNG: still busy after {hard}s, so it was killed. A script or self-test on the page "
                "never returns (e.g. an infinite loop). Fix that before anything else.")
    o, e = ob.decode("utf-8", "replace"), eb.decode("utf-8", "replace")
    try:
        os.killpg(pr.pid, 9)  # leftovers, if any
    except ProcessLookupError:
        pass
    if pr.returncode != 0 or not o.strip().startswith("{"):
        tail = (e or o)[-2500:]
        if "Timeout" in tail:
            return ("PAGE HUNG: the page did not finish loading in time (a script or self-test on the page "
                    "blocks it, e.g. an infinite loop). Details:\n" + tail)
        raise ToolError("browser run failed:\n" + tail)
    r = json.loads(o)
    parts = [f"title: {r.get('title')!r}   ({r.get('seconds')}s)"]
    parts.append("uncaught errors: " + ("none" if not r["errors"] else "\n  " + "\n  ".join(r["errors"][:15])))
    if r["blocked"]:
        parts.append("blocked network requests (the page must work offline): " + ", ".join(r["blocked"][:10]))
    parts.append("console (" + str(len(r["console"])) + " lines):" +
                 ("\n  " + "\n  ".join(r["console"][-60:]) if r["console"] else " none"))
    if "script_result" in r:
        parts.append("script result: " + r["script_result"])
    if "script_error" in r:
        parts.append("script error: " + r["script_error"])
    txt = r.get("text") or ""
    parts.append(f"visible page text ({len(txt)} chars):\n" + txt[:4000] + ("\n[...]" if len(txt) > 4000 else ""))
    return "\n".join(parts)


# ---------------------------------------------------------------- self-test (for the UI, not the model)

_PY = "/venv/bin/python"
# tool -> commands that must all succeed. Kept quick: version flags and tiny real runs.
SELFTEST = {
    "file_info": [["file", "-b", "/bin/true"], ["rabin2", "-I", "/bin/true"], ["upx", "-V"],
                  ["sh", "-c", "HOME=$(mktemp -d) QT_QPA_PLATFORM=offscreen diec -j $(readlink -f /bin/true) | grep -q ELF64 && echo diec ok"]],
    "xrefs": [["test", "-f", GHIDRA_SCRIPTS + "/Xrefs.java"], ["test", "-x", "/opt/ghidra/support/analyzeHeadless"]],
    "strings": [[_PY, "-c", "import re"]],
    "hexdump": [[_PY, "-c", "import struct"]],
    "search": [[_PY, "-c", "import re"]],
    "entropy": [[_PY, "-c", "import math"]],
    "find_crypto": [[_PY, "-c", "import struct"]],
    "r2": [[_PY, "-c", "import r2pipe; r=r2pipe.open('/bin/true',flags=['-2']); "
                        "assert 'ELF' in r.cmd('i'); r.quit()"]],
    "decompile": [["test", "-x", "/opt/ghidra/support/analyzeHeadless"], ["java", "-version"]],
    "decompile_managed": [["/opt/jadx/bin/jadx", "--version"], ["/opt/ilspy/ilspycmd", "--version"]],
    "read_symbol": [["rabin2", "-s", "/bin/true"]],
    "diff": [["radiff2", "-v"]],
    "yara": [["yara", "-v"]],
    "binwalk_scan": [["binwalk", "/bin/true"]],
    "extract": [["7z", "i"], ["sh", "-c", "d=$(mktemp -d); mksquashfs /etc/hostname $d/t.sqfs -noappend -quiet >/dev/null && unsquashfs -l $d/t.sqfs > $d/l && grep -q hostname $d/l; r=$?; rm -rf $d; [ $r = 0 ] && echo squashfs round-trip ok; exit $r"], ["apktool", "--version"], ["lz4", "-V"],
                ["dumpimage", "-V"], [_PY, "-c", "import ubireader, jefferson"]],
    "pcap": [["tshark", "-v"], ["capinfos", "-v"]],
    "sigrok": [["sigrok-cli", "-V"]],
    "python": [[_PY, "-I", "-c", "import capstone, unicorn, Crypto, elftools, lief, z3"]],
    "run": [["/bin/true"], ["strace", "-V"], ["qemu-arm", "--version"], ["qemu-mipsel", "--version"]],
    "gdb": [["gdb-multiarch", "-q", "-batch", "-ex", "show version"], ["qemu-aarch64", "--version"]],
    "capa": [[str(Path("/opt/flare/capa/capa")), "--version"]],
    "floss": [[str(Path("/opt/flare/floss/floss")), "--version"]],
    "goresym": [["/opt/flare/goresym/GoReSym", "-about"]],
    "demangle": [["sh", "-c", "echo _ZN3foo3barEv | c++filt | grep -q 'foo::bar()' && echo c++filt ok"]],
    "browser_test": [["sh", "-c", "d=$(mktemp -d); printf '<title>t</title><script>document.title=String(6*7)</script>' > $d/t.html; PLAYWRIGHT_BROWSERS_PATH=/opt/pw /venv/bin/python -c \"from playwright.sync_api import sync_playwright as s\nwith s() as p:\n b=p.chromium.launch(args=['--no-sandbox','--disable-gpu','--disable-dev-shm-usage']); g=b.new_page(); g.goto('file://$d/t.html'); print('chromium ok, page says', g.title()); assert g.title()=='42'\"; r=$?; rm -rf $d; exit $r"]],
}


def _check(tool: str, cmds: list[list[str]]) -> dict:
    t0, detail, ok = time.time(), [], True
    env = dict(os.environ, HOME="/tmp")
    for c in cmds:
        try:
            r = subprocess.run(c, capture_output=True, timeout=60, env=env)
            line = (r.stdout or r.stderr).decode("utf-8", "replace").strip().splitlines()
            if r.returncode != 0:
                ok = False
                detail.append(f"{c[0]}: exit {r.returncode} {line[-1][:120] if line else ''}")
            elif c[0] != _PY and line:
                detail.append(line[0][:80])
        except FileNotFoundError:
            ok = False
            detail.append(f"{c[0]}: not installed")
        except subprocess.TimeoutExpired:
            ok = False
            detail.append(f"{c[0]}: timed out")
    return {"tool": tool, "ok": ok, "detail": " · ".join(detail), "seconds": round(time.time() - t0, 2)}


def t_selftest(pid, a, out, work):
    import json
    with ThreadPoolExecutor(max_workers=6) as ex:
        res = list(ex.map(lambda kv: _check(*kv), SELFTEST.items()))
    return json.dumps(res)


IMPL = {
    "selftest": t_selftest,
    "decompile_managed": t_decompile_managed,
    "file_info": t_file_info, "strings": t_strings, "hexdump": t_hexdump, "search": t_search,
    "entropy": t_entropy, "find_crypto": t_find_crypto, "r2": t_r2, "decompile": t_decompile,
    "read_symbol": t_read_symbol,
    "binwalk_scan": t_binwalk_scan, "extract": t_extract, "diff": t_diff, "yara": t_yara,
    "pcap": t_pcap, "sigrok": t_sigrok, "python": t_python, "run": t_run, "gdb": t_gdb,
    "browser_test": t_browser_test,
    "xrefs": t_xrefs, "capa": t_capa, "floss": t_floss, "goresym": t_goresym, "demangle": t_demangle,
}
