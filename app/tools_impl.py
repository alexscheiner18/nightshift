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

def t_file_info(pid, a, out, work):
    p = resolve(pid, a["path"])
    lines = [f"path: {a['path']}", f"size: {p.stat().st_size} bytes", f"sha256: {sha256(p)}",
             f"type: {filetype(p)}"]
    rc, info, _ = run(["rabin2", "-I", str(p)], timeout=30, allow_fail=True)
    if rc == 0 and "arch" in info:
        lines.append("--- binary info (rabin2 -I) ---\n" + info.strip())
        libs = sh(["rabin2", "-l", str(p)], timeout=30, allow_fail=True).strip()
        if libs:
            lines.append("--- linked libraries ---\n" + libs)
    rc, upx, _ = run(["upx", "-t", str(p)], timeout=30, allow_fail=True)
    if rc == 0:
        lines.append("--- packer --- UPX packed (use extract to unpack)")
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
        elif "device tree blob" in low:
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
        rc, o, e = run(["dtc", "-I", "dtb", "-O", "dts", "-o", str(dest / (p.stem + ".dts")), str(p)],
                       timeout=60, allow_fail=True)
        log.append((o + e)[-1500:])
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

# ---------------------------------------------------------------- compare / signatures

def t_diff(pid, a, out, work):
    pa, pb = resolve(pid, a["path_a"]), resolve(pid, a["path_b"])
    mode = a.get("mode", "summary")
    if mode == "functions":
        return sh(["radiff2", "-AC", str(pa), str(pb)], timeout=600, allow_fail=True) or "(no output)"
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
    if "x86-64" not in ft:
        raise ToolError("gdb is available for x86-64 binaries only; use run with trace for other architectures")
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
        if c.strip().startswith(("shell", "!", "pipe", "|", "python", "source", "dump", "restore")):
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
    "file_info": [["file", "-b", "/bin/true"], ["rabin2", "-I", "/bin/true"], ["upx", "-V"]],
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
    "gdb": [["gdb-multiarch", "-q", "-batch", "-ex", "show version"]],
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
}
