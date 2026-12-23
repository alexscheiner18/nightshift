"""RE tool implementations. These run ONLY inside the rebench-sandbox container
(no network, read-only root fs, project files mounted read-only).

Each tool gets: pid, args, out (a job-private dir that mirrors the project dir; files
written there are copied into the project by the app afterwards), work (scratch)."""
import contextlib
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
STATE = Path(os.environ.get("REBENCH_STATE", "/jobs"))   # a locked project has its own (lockdown.py)
GHIDRA_CACHE = STATE / "ghidra/cache"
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
        late = ToolError(f"timed out after {timeout}s: {shlex.join(cmd)}\n{out[-4000:]}")
        late.so_far = out, (e.stderr or b"").decode("utf-8", "replace")
        raise late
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


RT_NAMES = {1: "CURSOR", 2: "BITMAP", 3: "ICON", 4: "MENU", 5: "DIALOG", 6: "STRING", 7: "FONTDIR", 8: "FONT",
            9: "ACCELERATOR", 10: "RCDATA", 11: "MESSAGETABLE", 12: "GROUP_CURSOR", 14: "GROUP_ICON",
            16: "VERSION", 17: "DLGINCLUDE", 19: "PLUGPLAY", 20: "VXD", 21: "ANICURSOR", 22: "ANIICON",
            23: "HTML", 24: "MANIFEST"}


def _pe_resources(pe):
    """Yield (type, name, lang, data) for every resource leaf."""
    if not hasattr(pe, "DIRECTORY_ENTRY_RESOURCE"):
        return
    for t in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        tn = str(t.name) if t.name else RT_NAMES.get(t.id, str(t.id))
        for n in getattr(t.directory, "entries", []):
            nn = str(n.name) if n.name else str(n.id)
            for l in getattr(n.directory, "entries", []):
                d = l.data.struct
                try:
                    data = pe.get_data(d.OffsetToData, d.Size)
                except Exception:
                    data = b""
                yield tn, nn, l.id, data


def _pe_summary(p: Path) -> str:
    import datetime
    import pefile
    try:
        pe = pefile.PE(str(p), fast_load=False)
    except Exception as e:
        return f"(pefile could not parse it: {e})"
    L = []
    fh, oh = pe.FILE_HEADER, pe.OPTIONAL_HEADER
    ts = fh.TimeDateStamp
    try:
        when = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (OverflowError, OSError, ValueError):
        when = "invalid"
    L.append(f"machine 0x{fh.Machine:x}  timestamp {ts} ({when})  subsystem {oh.Subsystem}  "
             f"image base 0x{oh.ImageBase:x}  entry RVA 0x{oh.AddressOfEntryPoint:x}  "
             f"{'DLL' if fh.Characteristics & 0x2000 else 'EXE'}")
    try:
        L.append(f"imphash {pe.get_imphash()}")
    except Exception:
        pass
    flags = []
    dc = oh.DllCharacteristics
    for bit, name in ((0x40, "ASLR"), (0x100, "DEP"), (0x4000, "CFG"), (0x400, "no SEH")):
        if dc & bit:
            flags.append(name)
    if flags:
        L.append("protections: " + ", ".join(flags))
    L.append("sections (name, virtual address, raw size, entropy, flags):")
    for sec in pe.sections:
        nm = sec.Name.rstrip(b"\0").decode(errors="replace")
        c = sec.Characteristics
        fl = ("R" if c & 0x40000000 else "-") + ("W" if c & 0x80000000 else "-") + ("X" if c & 0x20000000 else "-")
        L.append(f"  {nm:<9} 0x{sec.VirtualAddress:08x} {sec.SizeOfRawData:>9} {sec.get_entropy():5.2f} {fl}"
                 + ("  <- high entropy: packed/encrypted?" if sec.get_entropy() > 7.2 and sec.SizeOfRawData > 4096 else ""))
    ov = pe.get_overlay_data_start_offset()
    if ov:
        L.append(f"overlay: {p.stat().st_size - ov} bytes appended at file offset 0x{ov:x} (installers, configs, archives often live here)")
    if getattr(pe, "RICH_HEADER", None):
        L.append(f"rich header: {len(pe.RICH_HEADER.values) // 2} build-tool entries (MSVC toolchain fingerprint)")
    if hasattr(pe, "DIRECTORY_ENTRY_IMPORT"):
        L.append(f"imports ({len(pe.DIRECTORY_ENTRY_IMPORT)} DLLs):")
        for imp in pe.DIRECTORY_ENTRY_IMPORT[:40]:
            names = [(i.name or f"#{i.ordinal}".encode()).decode(errors="replace") for i in imp.imports]
            L.append(f"  {imp.dll.decode(errors='replace')}: " + ", ".join(names[:25]) + (f" (+{len(names) - 25})" if len(names) > 25 else ""))
    if hasattr(pe, "DIRECTORY_ENTRY_EXPORT"):
        ex = [(e.name or b"").decode(errors="replace") or f"#{e.ordinal}" for e in pe.DIRECTORY_ENTRY_EXPORT.symbols]
        L.append(f"exports ({len(ex)}): " + ", ".join(ex[:40]) + (" ..." if len(ex) > 40 else ""))
    if hasattr(pe, "DIRECTORY_ENTRY_TLS"):
        try:
            cb = pe.DIRECTORY_ENTRY_TLS.struct.AddressOfCallBacks
            L.append(f"TLS callbacks table at 0x{cb:x} (code that runs before the entry point: check it)" if cb else "TLS directory present")
        except Exception:
            pass
    sec_dir = oh.DATA_DIRECTORY[4] if len(oh.DATA_DIRECTORY) > 4 else None
    if sec_dir is not None and sec_dir.Size:
        L.append(f"Authenticode signature present ({sec_dir.Size} bytes)")
    if hasattr(pe, "DIRECTORY_ENTRY_DEBUG"):
        for dbg in pe.DIRECTORY_ENTRY_DEBUG:
            e = getattr(dbg, "entry", None)
            pdb = getattr(e, "PdbFileName", None) if e else None
            if pdb:
                L.append(f"PDB path: {pdb.rstrip(b'\0').decode(errors='replace')}")
    if hasattr(pe, "FileInfo"):
        for fi in pe.FileInfo or []:
            for entry in fi:
                for st in getattr(entry, "StringTable", []):
                    vals = {k.decode(errors="replace"): v.decode(errors="replace") for k, v in st.entries.items() if v}
                    if vals:
                        L.append("version info: " + "; ".join(f"{k}={v}" for k, v in list(vals.items())[:10]))
    res = list(_pe_resources(pe))
    if res:
        L.append(f"resources ({len(res)}; extract method=resources saves them):")
        for tn, nn, lang, data in res[:30]:
            L.append(f"  {tn}/{nn} lang {lang}: {len(data)} bytes" + (f"  starts {data[:16].hex(' ')}" if tn in ("RCDATA", "HTML") or not tn.isupper() else ""))
        if len(res) > 30:
            L.append(f"  [+{len(res) - 30} more]")
    pe.close()
    return "\n".join(L)


def _cortex_m(p: Path) -> tuple[int, int, int] | None:
    """The firmware of an ARM Cortex-M chip starts with the first address of its stack, then where it begins, then its other handlers. Such chips
    run Thumb code only, which is why those are odd. -> the first two, and where it is loaded as far as they tell; None for any other file"""
    size = p.stat().st_size
    with p.open("rb") as f:
        stack, start, *more = [int.from_bytes(f.read(4), "little") for _ in range(4)]
    base = start & -(1 << max(8, (size - 1).bit_length()))
    code = lambda x: x & 1 and 8 <= x - 1 - base < size
    known = size <= 16 << 20 and 0x10000000 <= stack < 0x40000000 and stack % 4 == 0 and code(start)
    return (stack, start, base) if known and (start - base < 16 or all(not x or code(x) for x in more)) else None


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
    python = "pyinstaller" in t or b"MEIPASS" in head or b"PyInstaller" in head or b"pyi-runtime" in head
    electron = "electron" in t or p.suffix.lower() == ".asar" or b"electron.asar" in head
    bundle = python or electron        # the program is what is packed inside: what its shell was compiled with leads the wrong way
    if ("packer" in t or "protector" in t or "cryptor" in t) and not python:
        h.append("a packer/protector was detected: static analysis sees the stub only; try extract, run with trace, or gdb to dump it after unpacking")
    if python:
        h.append("PyInstaller bundle, so a Python program, whatever compiler is named above: extract unpacks the .pyc files, decompile_managed turns them back into Python")
    if not bundle and ("compiler: go" in t or "lang     go" in t or b"Go build ID" in head or b"\xff Go buildinf:" in head):
        h.append("Go binary: goresym first (real function names even if stripped), then decompile those addresses")
    if not bundle and ("rust" in t or b"rustc" in head or b"/rustc/" in head):
        h.append("Rust binary: function names are mangled (_ZN..17h.. or _R..); demangle them, capa for behaviour")
    if ".net" in t or "mono/.net" in t:
        h.append(".NET assembly: decompile_managed (C# source); run executes it")
    if "android" in t or "apk" in t or "dalvik" in t or p.suffix.lower() in (".apk", ".dex", ".jar", ".class"):
        h.append("Java/Android: decompile_managed (Java source)")
    if electron:
        h.append("Electron app: the JavaScript lives in app.asar; extract it")
    if head[:2] == b"MZ" and ".net" not in t:
        h.append("Windows PE: imports/sections/resources are above; extract method=resources saves resources and "
                 "the overlay; decompile for the code")
    if "webassembly" in t or head[:4] == b"\0asm":
        h.append("WebAssembly module: decompile_managed decompiles it, run calls its functions")
    if ("elf" in t or "pe32" in t or "mach-o" in t) and not h:
        h.append("native executable: decompile (list functions, then main), capa for what it does, xrefs to trace who uses what")
    if ("data" == ft.strip().lower() or "unknown" in t or "firmware" in t or "u-boot" in t or "squashfs" in t) and not h:
        if m := _cortex_m(p):
            h.append(f"firmware of an ARM Cortex-M chip, nothing to extract: its stack starts at {m[0]:#010x} and its code at {m[1] - 1:#010x} (Thumb), so it is loaded at "
                     f"{m[2]:#010x}, or a little above if a bootloader comes first. svd mode=accesses with the chip's name shows which registers it sets and to what; "
                     "decompile (without function: lists them) and r2 recognize it, no processor needed")
        else:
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
    try:
        with open(p, "rb") as fh:
            is_pe = fh.read(2) == b"MZ"
    except OSError:
        is_pe = False
    if is_pe:
        lines.append("--- PE structure (pefile) ---\n" + _pe_summary(p))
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
            needles = [bytes.fromhex(re.sub(r"\\x|0x|[\s:,]", "", pat))]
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


def _from_shell(c: str) -> str:
    """What a model adds out of habit from the shell, in r2's own words: 2>/dev/null, | grep x, | head -5, | wc -l"""
    c = re.sub(r"\s*\d?>\s*(/dev/null|&\d)", "", c)
    if m := re.fullmatch(r"([^|]+?)\s*\|\s*(?:grep\s+(-i\s+)?(['\"]?)([\w. -]+)\3|head(?:\s+-(?:n\s*)?(\d+))?|(wc)\s+-l)\s*", c):
        c = m[1] + (f"~{'+' if m[2] else ''}{m[4].strip()}" if m[4] else "~?" if m[6] else f"~:..{m[5] or 10}")
    return c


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
        parts = [_from_shell(c.strip()) for c in command.split(";") if c.strip() and not re.match(r"echo\b", c.strip())]    # each stands above its output anyway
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

        def one(r, c):
            """A listing from the middle of an instruction shows others that don't exist, without a word about it: start where that one starts"""
            if m := re.fullmatch(r"(p[dDiI]\s+\d+)\s*(?:@\s*(0x[0-9a-fA-F]+))?\s*(~.*)?", c):
                at = int(m[2] or r.cmd("s"), 16)
                for b in r.cmdj(f"afbj @ {at}") or []:
                    if b["addr"] < at < b["addr"] + b["size"]:
                        for o in r.cmdj(f"pDj {b['size']} @ {b['addr']}") or []:
                            start = o.get("addr", o.get("offset"))
                            if start < at < start + o.get("size", 1):
                                return f"[{at:#x} is in the middle of an instruction, so this starts with it, at {start:#x}]\n" + r.cmd(f"{m[1]} @ {start}{m[3] or ''}")
            return r.cmd(c)

        def work():
            with self.lock:
                r = self._open(path, arch, bits, base)
                return one(r, parts[0]) if len(parts) == 1 else "\n".join(f"[{c}]\n{one(r, c)}" for c in parts)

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


    def close(self):
        with self.lock:
            for r in self.sessions.values():
                try:
                    r.process.kill()
                    r.process.wait(5)
                except Exception:
                    pass
            self.sessions.clear()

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


def _r2_as(p: Path, a: dict) -> tuple[tuple, str]:
    """-> arch, bits and load address for radare2, and a note where the file itself says something else than the call"""
    arch, bits, base = a.get("arch"), a.get("bits"), a.get("base_address")
    if (arch or "arm") == "arm" and (arch, bits) != ("arm", 16) and (m := _cortex_m(p)):
        base = base or f"{m[2]:#010x}"
        return ("arm", 16, base), f"[firmware of an ARM Cortex-M chip, which runs Thumb code only: read with arch=arm, bits=16, base_address={base}]\n"
    return (arch, bits, base), ""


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

    shown, go = None, re.match(r"[&*]*(gostr_|slice[\[_]\d)", want)
    if _parse_addr(want) is None:
        shown = _shown_name(p, a, want)

    def work(r):
        syms = r.cmdj("isj") or []
        addr = _parse_addr(want)
        note = ""
        if addr is None and shown is not None and (go or not any(want in (s.get("name"), s.get("realname")) for s in syms)):
            addr = shown
            note = f"({want} is a name from decompile, for 0x{shown:x})\n"
        if addr is not None:
            secs = [(s["vaddr"], s["vaddr"] + s.get("vsize", s.get("size", 0))) for s in (r.cmdj("iSj") or [])
                    if s.get("vaddr")]
            inside = lambda x: any(lo <= x < hi for lo, hi in secs)
            if secs and not inside(addr) and addr >= 0x100000 and inside(addr - 0x100000):
                note += f"(0x{addr:x} is a Ghidra address; this PIE is loaded at 0 here, so read 0x{addr - 0x100000:x})\n"
                addr -= 0x100000
        if addr is not None and go:         # what it is about is what the header points at
            at = _Loaded(r)
            head = at.read(addr, (2 if go[1] == "gostr_" else 3) * at.wide)
            if head and (v := at.go_value(head)):
                about, text, start, n = v
                data = b"" if text else at.read(start, min(n, maxlen)) or b""
                return note + f"{want} @ 0x{addr:x} ({about}): " + (text or f"\nbytes at 0x{start:x} ({len(data)} of {n}, if its elements are bytes):\n{hexrows(data, start)}")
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
            raise ToolError(f"no symbol named '{want}' (r2 'is' lists the symbols; for a name from decompile, xrefs shows its address)")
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
        place = _Loaded(r).offset(start)
        lines = [label, f"bytes at 0x{start:x} ({len(data)} of {size}" + (f", file offset 0x{place:x}" if place is not None else "") + "):", hexrows(data, start)]
        if data and all(32 <= b < 127 or b in (9, 10, 13) for b in data.rstrip(b"\0")) and data.rstrip(b"\0"):
            lines.append(f"as text: {data.rstrip(bytes([0])).decode('ascii', 'replace')!r}")
        if size > n:
            lines.append(f"[{size - n} more bytes; raise max_bytes]")
        return note + "\n".join(lines)

    how, said = _r2_as(p, a)
    return said + R2.raw(p, work, *how)


def t_r2(pid, a, out, work):
    p = resolve(pid, a["path"])
    how, said = _r2_as(p, a)
    return said + (R2.cmd(p, str(a.get("command", "")), *how) or "(no output)")

# ---------------------------------------------------------------- Ghidra decompiler

DATA_LINE = re.compile(r"^//   (\S+) @ 0x([0-9a-fA-F]+) \((\d+) bytes; ([^)]*)\): ([0-9a-f ]+?)  (\|.*)$")


def _in_c(name: str) -> str:
    """A name the way Ghidra writes it in C: slice[3]_006a0e00 is slice_3__006a0e00 there"""
    return re.sub(r"\W", "_", name)


class _Loaded:
    """The bytes of a program at the addresses it is loaded to (as r2 knows them, or Ghidra with its base), and where they lie in the file"""

    def __init__(self, r, ghidra_base=0):
        info = (r.cmdj("ij") or {}).get("bin", {})
        self.r, self.delta = r, ghidra_base - int(info.get("baddr") or 0) if ghidra_base else 0
        self.wide, self.order = (8 if info.get("bits") == 64 else 4), info.get("endian") or "little"
        self.parts = [x for x in (r.cmdj("iSSj") or r.cmdj("iSj") or []) if x.get("size") and x.get("vaddr") is not None] or [
            {"vaddr": x["from"], "paddr": x.get("delta", 0), "size": x["to"] - x["from"] + 1} for x in r.cmdj("omj") or []]

    def offset(self, at: int) -> int | None:
        at -= self.delta
        return next((x["paddr"] + at - x["vaddr"] for x in self.parts if x["vaddr"] <= at < x["vaddr"] + x["size"]), None)

    def read(self, at: int, n: int) -> bytes | None:
        if n <= 0 or self.offset(at) is None or self.offset(at + n - 1) is None:
            return None
        return bytes.fromhex((self.r.cmd(f"p8 {n} @ {at - self.delta}") or "").strip())

    def word(self, b: bytes, i: int) -> int:
        return int.from_bytes(b[i * self.wide:(i + 1) * self.wide], self.order)

    def go_value(self, header: bytes) -> tuple[str, str | None, int, int] | None:
        """Go keeps a string as pointer and length, a slice as pointer, length and capacity: -> what such a header is, the text it stands for, where, how long"""
        def text(at, n):
            b = self.read(at, min(n, 300)) if n else b""
            try:
                t = b.decode() if b is not None else None
            except UnicodeDecodeError:
                return None
            return None if t is None or any(ord(c) < 32 and c not in "\t\r\n" for c in t) else json.dumps(t, ensure_ascii=False) + (f" (the first 300 of {n} bytes)" if n > 300 else "")
        at, n = self.word(header, 0), self.word(header, 1)
        if self.offset(at) is None or not n:
            return None
        there = f"at 0x{at:x}, file offset 0x{self.offset(at):x}"
        if len(header) == 2 * self.wide:
            return f"Go string, {n} bytes {there}", text(at, n), at, n
        if n <= 64 and (b := self.read(at, n * 2 * self.wide)):
            items = [text(self.word(b, 2 * k), self.word(b, 2 * k + 1)) for k in range(n)]
            if None not in items and any(x != '""' for x in items):
                return f"Go slice of {n} strings {there}", ", ".join(items), at, n
        return f"Go slice, {n} elements {there}", None, at, n


def _fix_data_sizes(p: Path, section: str, header: str, a: dict) -> str:
    """The data a function uses, below its C code. Ghidra often doesn't know a global's size, the binary's symbol table usually does: each line is
    cut to the exact object, and references that just point inside an object already listed are dropped (e.g. secret+1 from an indexed loop).
    Names are written as in the C code, with the place in the file, and what Go keeps as pointer and length is followed to what it says."""
    if "---- global data referenced" not in section:
        return section
    code, _, _ = section.partition("---- global data referenced")
    lines = [(line, DATA_LINE.match(line)) for line in section.splitlines()]
    is_go = lambda m: m and m[4] in ("string", "runtime.slice")

    def look(r):
        at, go = _Loaded(r, int(re.search(r"base: ([0-9a-fA-F]+)", header).group(1), 16)), {}
        for m in (m for _, m in lines if is_go(m)):
            if v := at.go_value(bytes.fromhex(m[5])):
                about, text, start, n = v
                first = "" if text else (at.read(start, min(n, 64)) or b"").hex(" ")
                go[m[2]] = f"({about}): {text or first}" + (f"  (the first 64 if they are bytes; read_symbol 0x{start:x} max_bytes={n} for all)" if first and n > 64 else "")
        ends = [(s["vaddr"], s["vaddr"] + s["vsize"], s.get("name")) for s in r.cmdj("iSj") or [] if s.get("vaddr") and s.get("vsize")]
        return r.cmdj("isj") or [], at.delta, {m[2]: at.offset(int(m[2], 16)) for _, m in lines if m}, go, ends
    try:
        syms, delta, offsets, go, ends = R2.raw(p, look, a.get("arch"), a.get("bits"), a.get("base_address"), timeout=60)
    except Exception:
        return section
    sized = [s for s in syms if s.get("size") and s.get("type") in ("OBJ", "OBJECT", "NOTYPE", None)]
    shown_ranges = [(int(m[2], 16), int(m[2], 16) + int(m[3])) for _, m in lines if is_go(m) and go.get(m[2])]
    text = lambda b: "".join(chr(x) if 32 <= x < 127 else "." for x in b)
    out = []
    for line, m in lines:
        if not m:
            out.append(line)
            continue
        name, gaddr, hexs = m[1], int(m[2], 16), m[5].split()
        if name not in code and _in_c(name) in code:
            name = _in_c(name)
        where = f"//   {name} @ 0x{m[2]}" + (f", file offset 0x{offsets[m[2]]:x}" if offsets.get(m[2]) is not None else "")
        if go.get(m[2]):
            out.append(f"{where} {go[m[2]]}")
            continue
        raddr = gaddr - delta
        if any(lo <= gaddr < hi for lo, hi in shown_ranges):
            continue  # element of an object already shown
        line = where + line[m.end(2):]
        sym = next((s for s in sized if s["vaddr"] <= raddr < s["vaddr"] + s["size"]), None)
        if sym is None:
            end, part = next(((hi, n) for lo, hi, n in ends if lo <= raddr < hi), (None, ""))
            if end and raddr + len(hexs) > end:         # what follows there is something else
                b = bytes.fromhex("".join(hexs[:end - raddr]))
                line = f"{where} ({len(b)} bytes, up to the end of {part}): {b.hex(' ')}  |{text(b)}|"
            out.append(line)
            continue
        if sym["vaddr"] != raddr:
            out.append(f"{line}  [inside {sym.get('name')}+{raddr - sym['vaddr']}]")
            continue
        size = sym["size"]
        shown_ranges.append((gaddr, gaddr + size))
        b = bytes(int(h, 16) for h in hexs[:size])
        more = "" if size <= len(hexs) else f"  (first {len(hexs)} of {size} shown; use read_symbol for all)"
        out.append(f"{where} ({size} bytes, exact size from symbol table): "
                   f"{' '.join(hexs[:size])}  |{text(b)}|{more}")
    return "\n".join(out)


def _shown_name(p: Path, a: dict, want: str) -> int | None:
    """The address of a name that only decompile shows: Ghidra's own ones, and those the model gave with annotate"""
    key, _ = _gkey(p, a)
    dump = GHIDRA_CACHE / f"{key}.c"
    if not dump.exists():
        return None
    want = want.lstrip("&*")
    for x in reversed(_annots(key)):
        want = next((old for old, new in x.get("renames", []) if new == want), want)
    for m in re.finditer(r"(?m)^// (?:  |==== FUNCTION )(\S+) @ 0x([0-9a-fA-F]+) ", dump.read_text(errors="replace")):
        if want in (m[1], _in_c(m[1])):
            return int(m[2], 16)
    m = re.fullmatch(r"\w+?_([0-9a-fA-F]{8,16})", want)      # most of them end with the address
    return int(m[1], 16) if m else None


def _annots(key: str) -> list:
    f = GHIDRA_CACHE / f"{key}.annot.json"
    try:
        return json.loads(f.read_text()) if f.exists() else []
    except ValueError:
        return []


def _decompile_at(p: Path, key: str, gproj: Path, addr: str, work) -> str:
    """Decompile the function at/containing an address, creating it if analysis missed it."""
    ver = len(_annots(key))
    cached = GHIDRA_CACHE / f"{key}.{addr.lower()}{f'.a{ver}' if ver else ''}.c"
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


def _ghidra_as(p: Path, a: dict) -> tuple[str | None, str | None, str]:
    """-> processor and load address for Ghidra, and what the model should know about them"""
    proc, base = a.get("processor") or None, a.get("base_address") or None
    with open(p, "rb") as fh:
        magic = fh.read(4)
    if magic == b"\x7fELF" or magic[:2] == b"MZ" or magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
        # Executable formats carry their own architecture and load address; forcing a processor
        # would load them as a raw blob (BinaryLoader) and lose all structure.
        return None, None, "(processor/base_address ignored: this is an ELF/PE/Mach-O file, so Ghidra detects them itself)\n" if proc or base else ""
    if re.match(r"ARM:LE:32:|$", proc or "") and (m := _cortex_m(p)):
        at, said = m[2], proc == "ARM:LE:32:Cortex" and base
        if base:
            with contextlib.suppress(ValueError):
                at = base if isinstance(base, int) else int(str(base), 16)
        base = f"{at:#010x}"        # always written the same way: another spelling would be analysed again
        return "ARM:LE:32:Cortex", base, "" if said else f"(firmware of an ARM Cortex-M chip, so read as ARM:LE:32:Cortex, loaded at {base})\n"
    return proc, base, ""


def t_decompile(pid, a, out, work):
    p = resolve(pid, a["path"])
    proc, base, pre = _ghidra_as(p, a)
    key, gproj = _gkey(p, a)          # the project is kept, so decompiling an address later skips analysis
    GHIDRA_CACHE.mkdir(parents=True, exist_ok=True)
    dump = GHIDRA_CACHE / f"{key}.c"
    note = pre
    if not dump.exists():
        shutil.rmtree(gproj, ignore_errors=True)
        gproj.mkdir(parents=True)
        cmd = [str(GHIDRA_HOME / "support" / "analyzeHeadless"), str(gproj), "p", "-import", str(p),
               "-scriptPath", GHIDRA_SCRIPTS, "-postScript", "DecompileDump.java", str(dump) + ".tmp",
               "-max-cpu", "3", "-analysisTimeoutPerFile", "1800"]
        if proc:
            cmd += ["-processor", proc]
            cmd += ["-loader", "BinaryLoader"] + (["-loader-baseAddr", str(base)] if base else [])
            if proc == "ARM:LE:32:Cortex" and _cortex_m(p):
                cmd += ["-preScript", "CortexM.java"]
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
    ann = _annots(key)
    renames = {}
    for x in ann:
        for old, new in x.get("renames", []):
            renames = {k: (new if v == old else v) for k, v in renames.items()}
            renames[old] = new
    if renames:  # apply the model's renames to the function index
        def ren(sec):
            h, _, rest = sec.partition("\n")
            m = re.match(r"// ==== FUNCTION (\S+)( .*)", h)
            if m and m.group(1) in renames:
                h = f"// ==== FUNCTION {renames[m.group(1)]}{m.group(2)}"
            return h + "\n" + rest
        funcs = [ren(x) for x in funcs]
        note += f"({len(ann)} annotation(s) applied; renamed functions show their new names)\n"
    if not want:
        idx = [s.splitlines()[0].replace("// ==== FUNCTION ", "").replace(" ====", "")
               for s in funcs if " thunk" not in s.splitlines()[0]]
        named = [i for i in idx if not i.startswith("FUN_")]
        anon = sorted((i for i in idx if i.startswith("FUN_")),
                      key=lambda i: -int(re.search(r"size=(\d+)", i).group(1)))
        tip = ""
        if any(i.startswith("main ") for i in named):
            tip = "main was identified (for a stripped binary: via the entry point). "
        if not idx and proc:
            tip = ("No functions found automatically in this raw image. For Cortex-M firmware the image starts with "
                   "the vector table: word 0 is the initial stack pointer, word 1 the reset handler (odd = Thumb; "
                   "decompile that address minus 1), then the exception/IRQ handlers. hexdump the first 64 bytes. ")
        if proc and base:       # Ghidra calls it 0 for a raw file, wherever that was loaded
            header = re.sub(r"base: 0+\b", f"base: {base}", header, count=1)
        return (note + header.strip() + f"\n{len(idx)} functions (name @ address size): named ones first, "
                f"then unnamed FUN_ ones largest first. {tip}Call decompile again with "
                "function=<name or address>.\n" + "\n".join(named + anon))

    def find(want, part=True):
        w = want.lower().removeprefix("0x").lstrip("0")
        hits = []
        for s in funcs:
            m = re.match(r"// ==== FUNCTION (\S+) @ 0x(\S+)", s.splitlines()[0])
            if not m:
                continue
            name, addr = m.group(1).lower(), m.group(2).lower().lstrip("0")
            if want.lower() in (name, _in_c(name)) or (w and w == addr):
                return [s]
            if part and want.lower() in name:
                hits.append(s)
        return hits
    if re.fullmatch(r"entry\d*|_?start", want):         # r2 calls the entry point entry0
        hits = find(want, part=False) or find("entry", part=False) or find("_start", part=False)
        if not hits and (at := R2.raw(p, lambda r: next((x["vaddr"] + _Loaded(r, int((re.search(r"base: ([0-9a-fA-F]+)", header) or [0, "0"])[1], 16)).delta for x in r.cmdj("iej") or []), None))):
            hits = find(want := f"0x{at:x}")
    else:
        hits = find(want)
        for other in re.findall(r"^(?:sym|dbg|loc|method|obj|reloc)\.(?:imp\.|go\.)?(.+)", want):         # what it puts in front of names
            hits = hits or find(other)
    if ann and hits:
        # annotated program: decompile fresh from the saved Ghidra project so names, types and comments show
        fresh = []
        for s_ in hits[:5]:
            m = re.match(r"// ==== FUNCTION (\S+) @ 0x(\S+)", s_.splitlines()[0])
            if m:
                try:
                    fresh.append(_decompile_at(p, key, gproj, m.group(2).lower().lstrip("0") or "0", work))
                except ToolError:
                    fresh.append(s_)
        hits = fresh or hits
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
    proc, base, _ = _ghidra_as(p, a)
    script = (Path(GHIDRA_SCRIPTS) / "DecompileDump.java").read_bytes()
    key = hashlib.sha256(f"{sha256(p)}|{proc}|{base}|".encode() + script).hexdigest()[:24]
    return key, STATE / "ghidra/projects" / key


def t_xrefs(pid, a, out, work):
    p = resolve(pid, a["path"])
    target = str(a.get("target") or "").strip()
    if not target:
        raise ToolError("give target: a function name, address (0x...), global name, or str:<text of a string>")
    target = re.sub(r"^(?:(?:sym|dbg|loc|reloc)\.(?:imp\.)?|[\w-]+\.(?:dll|DLL|so)[._](?=[A-Za-z_]))", "", target)      # as r2 and the import list write them
    mode = (a.get("mode") or "refs").strip()
    if mode not in ("refs", "callees", "callers"):
        raise ToolError("mode must be refs, callees or callers")
    depth = clamp(a.get("depth"), 1, 5, 2)
    key, gproj = _gkey(p, a)
    note = ""
    if not (gproj / "p.gpr").exists() or not (GHIDRA_CACHE / f"{key}.c").exists():
        t_decompile(pid, {k: a[k] for k in ("path", "processor", "base_address") if a.get(k)}, out, work)
        note = "(ran Ghidra analysis first; later calls are fast)\n"

    def ask(target):
        ck = hashlib.sha256(f"{mode}|{target}|{depth}|{len(_annots(key))}".encode() + (Path(GHIDRA_SCRIPTS) / "Xrefs.java").read_bytes()).hexdigest()[:16]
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
        return cached.read_text(errors="replace")
    text = ask(target)
    if text.startswith("NOTFOUND "):
        raise ToolError(text[9:].strip() + ". Call decompile without function to list function names.")
    if re.fullmatch(r"str:[A-Za-z_]\w+", target) and "  no references to it" in text:        # the text may only be the name of a function
        if not (named := ask(target[4:])).startswith("NOTFOUND "):
            text = f"No code uses this text itself, it is the name of a function. That one:\n{named}"
    return note + _page(text, a, 16000)


ANNOT_ACTIONS = ("rename_function", "rename_global", "rename_variable", "comment", "set_signature", "set_type")


def t_annotate(pid, a, out, work):
    p = resolve(pid, a["path"])
    action = (a.get("action") or "").strip()
    if action not in ANNOT_ACTIONS:
        raise ToolError("action must be one of " + ", ".join(ANNOT_ACTIONS))
    target = str(a.get("target") or "").strip()
    value = str(a.get("value") or "").strip()
    func = str(a.get("function") or "").strip()
    if not target or (not value and action != "comment"):
        raise ToolError("give target (function/variable name or address) and value (new name, comment, prototype or type)")
    if action.startswith("rename") and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,80}", value):
        raise ToolError("a new name must be a C identifier (letters, digits, _)")
    key, gproj = _gkey(p, a)
    if not (gproj / "p.gpr").exists() or not (GHIDRA_CACHE / f"{key}.c").exists():
        t_decompile(pid, {k: a[k] for k in ("path", "processor", "base_address") if a.get(k)}, out, work)
    tmp = work / "annot.out"
    cmd = [str(GHIDRA_HOME / "support" / "analyzeHeadless"), str(gproj), "p", "-process", p.name,
           "-noanalysis", "-scriptPath", GHIDRA_SCRIPTS, "-postScript", "Annotate.java", str(tmp), action, target,
           value] + ([func] if func else [])
    rc, o, e = run(cmd, timeout=600, allow_fail=True, cwd=str(work))
    res = tmp.read_text(errors="replace") if tmp.exists() else ""
    if not res.strip():
        raise ToolError(f"Ghidra annotate failed (exit {rc}):\n" + "\n".join((o + e).splitlines()[-15:]))
    if res.startswith("ERROR"):
        raise ToolError(res[6:].strip())
    renames = [l.split()[1:3] for l in res.splitlines() if l.startswith("RENAME ") and len(l.split()) >= 3]
    ann = _annots(key)
    ann.append({"action": action, "target": target, "value": value, "function": func, "renames": renames})
    (GHIDRA_CACHE / f"{key}.annot.json").write_text(json.dumps(ann))
    msg = "\n".join(l for l in res.splitlines() if not l.startswith("RENAME "))
    return msg + f"\n(saved in this file's Ghidra project: {len(ann)} annotation(s); decompile and xrefs now show them)"


SVD_DIR = Path("/opt/svd")
SVD_CACHE = STATE / "svd"
CORTEX_M_CORE = [  # always-present Arm Cortex-M system peripherals (often missing from vendor SVDs)
    {"name": "SysTick", "base": 0xE000E010, "size": 0x10, "desc": "Cortex-M system timer",
     "regs": [["CTRL", 0, 32, "control/status", []], ["LOAD", 4, 32, "reload value", []], ["VAL", 8, 32, "current value", []],
              ["CALIB", 12, 32, "calibration", []]]},
    {"name": "NVIC", "base": 0xE000E100, "size": 0x400, "desc": "Cortex-M interrupt controller",
     "regs": [[f"ISER{i}", i * 4, 32, "interrupt set-enable", []] for i in range(8)] +
             [[f"ICER{i}", 0x80 + i * 4, 32, "interrupt clear-enable", []] for i in range(8)]},
    {"name": "SCB", "base": 0xE000ED00, "size": 0x90, "desc": "Cortex-M system control block",
     "regs": [["CPUID", 0, 32, "CPU id", []], ["ICSR", 4, 32, "interrupt control/state", []], ["VTOR", 8, 32, "vector table offset", []],
              ["AIRCR", 0xC, 32, "app interrupt/reset control (write 0x05FA0004 = reset)", []], ["SCR", 0x10, 32, "system control", []],
              ["CCR", 0x14, 32, "configuration/control", []], ["SHCSR", 0x24, 32, "handler control/state", []],
              ["CPACR", 0x88, 32, "coprocessor (FPU) access", []]]},
]


def _svd_chips() -> dict:
    return {f.name.removesuffix(".svd.xz"): f for f in sorted(SVD_DIR.glob("*.svd.xz"))} if SVD_DIR.exists() else {}


def _svd_parse(xml: bytes) -> dict:
    """Minimal CMSIS-SVD parser: peripherals (derivedFrom), registers, clusters, dim arrays, fields: [name, first bit, width, what it is, {value: meaning}]"""
    from defusedxml import ElementTree as ET
    root = ET.fromstring(xml)

    def num(t, d=0):
        if t is None or t.text is None:
            return d
        x = t.text.strip().lower().replace("#", "0b")
        try:
            return int(x, 0)
        except ValueError:
            try:
                return int(x, 16)
            except ValueError:
                return d

    def txt(e, tag):
        t = e.find(tag)
        return " ".join((t.text or "").split()) if t is not None and t.text else ""

    def dims(e, name, off):
        n = num(e.find("dim"), 0)
        if not n:
            return [(name, off)]
        inc = num(e.find("dimIncrement"), 4)
        idx = txt(e, "dimIndex")
        labels = idx.split(",") if "," in idx else [str(i) for i in range(n)]
        if "-" in idx and "," not in idx:
            a, b = idx.split("-")
            labels = [str(i) for i in range(int(a), int(b) + 1)] if a.isdigit() else labels
        return [(name.replace("[%s]", l).replace("%s", l), off + i * inc) for i, l in enumerate(labels[:64])]

    def fields(r):
        out = []
        for f in r.iter("field"):
            nm = txt(f, "name")
            if f.find("bitOffset") is not None:
                lo, w = num(f.find("bitOffset")), num(f.find("bitWidth"), 1)
            elif f.find("lsb") is not None:
                lo, w = num(f.find("lsb")), num(f.find("msb")) - num(f.find("lsb")) + 1
            else:
                br = txt(f, "bitRange").strip("[]")
                hi, _, lo_s = br.partition(":")
                lo = int(lo_s or 0)
                w = int(hi or 0) - lo + 1
            means = {}
            for e in f.iter("enumeratedValue"):
                with contextlib.suppress(ValueError):
                    v, n, t = txt(e, "value").lower().replace("#", "0b"), txt(e, "name"), txt(e, "description")
                    means[str(int(v, 0 if v[:2] in ("0x", "0b") else 10))] = (n if not t or t.lower() == n.lower() else f"{n}: {t}")[:70]
            out.append([nm, lo, w, txt(f, "description")[:90], means])
        return out[:40]

    def regs(container, base_off=0, prefix=""):
        out = []
        for ch in container:
            if ch.tag == "register":
                for nm, off in dims(ch, txt(ch, "name"), base_off + num(ch.find("addressOffset"))):
                    out.append([prefix + nm, off, num(ch.find("size"), 32), txt(ch, "description")[:90], fields(ch)])
            elif ch.tag == "cluster":
                for nm, off in dims(ch, txt(ch, "name"), base_off + num(ch.find("addressOffset"))):
                    out += regs(ch, off, prefix + nm + ".")
        return out
    periph, by = [], {}
    for p_ in root.iter("peripheral"):
        name = txt(p_, "name")
        base = num(p_.find("baseAddress"))
        ab = p_.find("addressBlock")
        size = num(ab.find("size"), 0x400) if ab is not None else 0x400
        rs = p_.find("registers")
        d = {"name": name, "base": base, "size": size, "desc": txt(p_, "description")[:90],
             "regs": regs(rs) if rs is not None else [], "from": p_.get("derivedFrom")}
        periph.append(d)
        by[name] = d
    for d in periph:
        if d["from"] and d["from"] in by:
            src = by[d["from"]]
            if not d["regs"]:
                d["regs"] = src["regs"]
            if d["size"] == 0x400 and src["size"]:
                d["size"] = src["size"]
            d["desc"] = d["desc"] or src["desc"]
    cpu = root.find("cpu")
    return {"device": txt(root, "name"), "cpu": txt(cpu, "name") if cpu is not None else "", "peripherals": periph}


def _svd_load(pid, a) -> dict:
    import lzma
    if a.get("svd"):
        raw = resolve(pid, a["svd"]).read_bytes()
        label = a["svd"]
    else:
        chips = _svd_chips()
        want = (a.get("chip") or "").strip().lower()
        if not want:
            raise ToolError("give chip (e.g. STM32F103, nrf52840, rp2040, esp32) or svd=<a .svd file in the project>. "
                            "Bundled: " + ", ".join(chips))
        hit = [k for k in chips if k.lower() == want] or [k for k in chips if want in k.lower()] or \
              [k for k in chips if k.lower().rstrip("x") in want or want.startswith(k.lower().rstrip("xx_"))]
        if not hit:
            raise ToolError(f"no bundled SVD matches '{a['chip']}'. Bundled: {', '.join(chips)}. Or upload the "
                            "vendor .svd file and pass svd=<path>.")
        raw = lzma.decompress(chips[hit[0]].read_bytes())
        label = hit[0]
    key = hashlib.sha256(raw).hexdigest()[:20]
    cf = SVD_CACHE / f"{key}-2.json"
    if cf.exists():
        d = json.loads(cf.read_text())
    else:
        try:
            d = _svd_parse(raw)
        except Exception as e:
            raise ToolError(f"could not parse the SVD: {e}")
        SVD_CACHE.mkdir(parents=True, exist_ok=True)
        cf.write_text(json.dumps(d))
    d["label"] = label
    if not d["cpu"] or d["cpu"].upper().startswith("CM"):
        names = {x["name"] for x in d["peripherals"]}
        d["peripherals"] += [c for c in CORTEX_M_CORE if c["name"] not in names]
    return d


def _svd_where(d, addr: int):
    for pe in d["peripherals"]:
        if pe["base"] <= addr < pe["base"] + max(pe["size"], 4):
            off = addr - pe["base"]
            for r in pe["regs"]:
                if r[1] <= off < r[1] + max(r[2] // 8, 1):
                    return pe, r
            return pe, None
    return None, None


def _fields_txt(r, val, how):
    """Name the fields of register r touched by value val; how: '=' (store), '|=' (set bits), '&=~' (clear bits)."""
    out = []
    for f in r[4]:
        m = ((1 << f[2]) - 1) << f[1]
        if val & m:
            v = (val & m) >> f[1]
            means = (f[4] if len(f) > 4 else {}).get(str(v))         # raw bits as the manuals write them: PPRE1=0b100 is "divided by 2", not by 4
            out.append((f[0] if f[2] == 1 else f"{f[0]}={v:#0{f[2] + 2}b}" if f[2] <= 4 else f"{f[0]}={v}") + (f" ({means})" if means else ""))
    return " ".join(out[:16])


def _fields_list(r) -> str:
    """The fields of a register, one per line, with what is known about them"""
    out = []
    for name, low, width, *more in r[4]:
        what, means = (more + ["", {}])[:2]
        out.append(f"  [{low + width - 1}:{low}] {name}" if width > 1 else f"  [{low}] {name}")
        out[-1] += (f"  {what}" if what else "") + ("  | " + ", ".join(f"{int(v):#0{width + 2}b} {t}" if width <= 4 else f"{v} {t}" for v, t in list(means.items())[:16]) if means else "")
    return "\n".join(out)


def _svd_accesses(pid, a, d) -> str:
    """Follow constants through ARM Thumb code (movw/movt, mov, ldr from literal pools, add) and name every
    peripheral register the code reads or writes, with the bits it sets. A linear sweep: approximate."""
    import capstone
    from capstone import arm as A
    p = resolve(pid, a["path"])
    blob = p.read_bytes()
    try:
        base = int(str(a.get("base_address") or (_cortex_m(p) or (0, 0, 0x08000000))[2]), 0)
    except ValueError:
        raise ToolError("base_address must be a number like 0x08000000")
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    md.detail = True
    md.skipdata = True
    # vector table: SP, then handler pointers (odd, inside the image); code starts after the table
    vec_end, handlers = 8, []
    for i in range(1, min(len(blob) // 4, 256)):
        w = int.from_bytes(blob[i * 4:i * 4 + 4], "little")
        if w == 0 or (w & 1 and base <= w - 1 < base + len(blob)):
            vec_end = i * 4 + 4
            if w:
                handlers.append(w - 1)
        else:
            break
    start = min(handlers) - base if handlers else vec_end
    start = max(start, vec_end) if handlers and min(handlers) - base >= vec_end else vec_end
    def u32(addr):
        o = addr - base
        return int.from_bytes(blob[o:o + 4], "little") if 0 <= o <= len(blob) - 4 else None
    regs, ops = {}, {}
    rows, touched = [], {}
    pool = set()
    for ins in md.disasm(blob[start:], base + start):
        if ins.address in pool or ins.mnemonic == ".byte" or ins.mnemonic == ".short":
            continue
        m = ins.mnemonic.split(".")[0]
        try:
            o = ins.operands
        except Exception:
            o = []
        if (m == "bx" and "lr" in ins.op_str) or (m == "pop" and "pc" in ins.op_str):
            regs.clear(); ops.clear()
            continue
        if m in ("bl", "blx"):
            for r in (A.ARM_REG_R0, A.ARM_REG_R1, A.ARM_REG_R2, A.ARM_REG_R3, A.ARM_REG_R12, A.ARM_REG_LR):
                regs.pop(r, None)
            continue
        if not o:
            continue
        d0 = o[0].reg if o[0].type == A.ARM_OP_REG else None
        mem = next((x.mem for x in o if x.type == A.ARM_OP_MEM), None)
        imm = next((x.imm & 0xffffffff for x in o if x.type == A.ARM_OP_IMM), None)
        if m.startswith("ldr") and mem is not None and mem.base == A.ARM_REG_PC:
            la = ((ins.address + 4) & ~3) + mem.disp
            v = u32(la)
            pool.update(range(la, la + 4))
            if d0 is not None:
                regs[d0] = v; ops[d0] = []
            continue
        if m.startswith(("str", "ldr")) and mem is not None and mem.base in regs and regs[mem.base] is not None \
                and mem.index == 0:
            addr = (regs[mem.base] + mem.disp) & 0xffffffff
            pe, r = _svd_where(d, addr)
            if pe:
                name = f"{pe['name']}.{r[0]}" if r else f"{pe['name']}+0x{addr - pe['base']:x}"
                touched.setdefault(pe["name"], set()).add(r[0] if r else hex(addr - pe["base"]))
                if m.startswith("str"):
                    src = d0
                    if src in regs and regs[src] is not None:
                        val = regs[src]
                        what = f"= 0x{val:x}" + (f"  [{_fields_txt(r, val, '=')}]" if r else "")
                    else:
                        parts = []
                        for kind, v in ops.get(src, []):
                            if r:
                                parts.append(f"{kind}0x{v:x} [{_fields_txt(r, v, kind)}]")
                            else:
                                parts.append(f"{kind}0x{v:x}")
                        what = ("read-modify-write: " + ", ".join(parts)) if parts else "= (computed value)"
                    rows.append(f"0x{ins.address:08x}  W  0x{addr:08x} {name:<22} {what}")
                else:
                    rows.append(f"0x{ins.address:08x}  R  0x{addr:08x} {name}")
                    if d0 is not None:
                        regs.pop(d0, None); ops[d0] = []
                continue
        if d0 is None or m.startswith(("str", "cmp", "tst", "cmn", "teq", "b", "cb", "it")):
            continue
        srcs = [x for x in o[1:]]
        if m in ("mov", "movs", "movw", "mvn", "mvns") and imm is not None and len(o) == 2:
            v = imm if not m.startswith("mvn") else (~imm & 0xffffffff)
            regs[d0] = v; ops[d0] = []
        elif m == "movt" and imm is not None:
            regs[d0] = ((regs.get(d0) or 0) & 0xffff) | ((imm & 0xffff) << 16)
        elif m in ("mov", "movs") and len(o) == 2 and o[1].type == A.ARM_OP_REG:
            regs[d0] = regs.get(o[1].reg); ops[d0] = list(ops.get(o[1].reg, []))
        elif m in ("add", "adds", "sub", "subs") and imm is not None:
            rn = o[1].reg if len(o) == 3 and o[1].type == A.ARM_OP_REG else d0
            b0 = regs.get(rn)
            regs[d0] = None if b0 is None else ((b0 + imm) if m.startswith("add") else (b0 - imm)) & 0xffffffff
        elif m in ("orr", "orrs", "bic", "bics", "and", "ands") and imm is not None:
            rn = o[1].reg if len(o) == 3 and o[1].type == A.ARM_OP_REG else d0
            kind = {"o": "|=", "b": "&=~", "a": "&="}[m[0]]
            prev = list(ops.get(rn, []))
            if regs.get(rn) is not None:
                v0 = regs[rn]
                regs[d0] = (v0 | imm) if kind == "|=" else (v0 & ~imm & 0xffffffff) if kind == "&=~" else (v0 & imm)
            else:
                regs[d0] = None
            ops[d0] = prev + [(kind, imm if kind != "&=" else (~imm & 0xffffffff))]
            if kind == "&=":
                ops[d0][-1] = ("&=~", ~imm & 0xffffffff)
        else:
            regs.pop(d0, None); ops[d0] = []
    head = (f"{d['label']}: register accesses found by following constants through the Thumb code "
            f"(load address 0x{base:08x}; linear sweep from 0x{base + start:08x}, approximate: verify key ones "
            "in the decompile). W = write, R = read; |= sets bits, &=~ clears bits. FIELD=0b100 are its raw bits: what they stand for is in "
            "the chip's manual, or in lookup where the register map says it.\n")
    if not rows:
        return head + "no peripheral accesses resolved (not Thumb code? wrong base_address? addresses computed in loops?)"
    summ = "peripherals used: " + "; ".join(f"{k} ({', '.join(sorted(v))})" for k, v in sorted(touched.items()))
    return head + summ + "\n" + _page("\n".join(rows), a, 16000)


def t_svd(pid, a, out, work):
    mode = (a.get("mode") or "lookup").strip()
    if mode == "chips":
        return "Bundled SVD register maps: " + ", ".join(_svd_chips()) + "\n(or upload a vendor .svd and pass svd=<path>)"
    d = _svd_load(pid, a)
    head = f"{d['label']}: device {d['device']} cpu {d['cpu'] or '?'}, {len(d['peripherals'])} peripherals\n"
    if mode == "peripherals":
        rows = sorted(d["peripherals"], key=lambda x: x["base"])
        g = (a.get("grep") or "").lower()
        rows = [x for x in rows if not g or g in x["name"].lower() or g in x["desc"].lower()]
        return head + "name  base  size  registers  description\n" + "\n".join(
            f"{x['name']:<14} 0x{x['base']:08x} 0x{x['size']:<6x} {len(x['regs']):>3}  {x['desc']}" for x in rows[:400])
    if mode == "lookup":
        items = a.get("addresses") or []
        if isinstance(items, str):
            items = re.split(r"[,\s]+", items)
        L, items = [], [str(x).strip() for x in items if str(x).strip()][:80]
        few = len(items) <= 6          # then with every field on a line of its own and what it does

        def shown(r):
            fl = " ".join(f"{f[0]}[{f[1]}{':' + str(f[1] + f[2] - 1) if f[2] > 1 else ''}]" for f in r[4][:24])
            return ("\n" + _fields_list(r) if few else "  fields: " + fl) if fl else ""
        for it in items:
            if "." in it and not re.fullmatch(r"(0x)?[0-9a-fA-F]+", it):  # NAME.REG -> address
                pn, _, rn = it.partition(".")
                pe = next((x for x in d["peripherals"] if x["name"].lower() == pn.lower()), None)
                r = next((r for r in (pe or {}).get("regs", []) if r[0].lower() == rn.lower()), None) if pe else None
                L.append(f"{it} = 0x{pe['base'] + r[1]:08x} ({r[3]}){shown(r)}" if r else f"{it}: not found")
                continue
            try:
                v = int(it, 16) if not it.lower().startswith("0x") else int(it, 0)
            except ValueError:
                L.append(f"{it}: not an address")
                continue
            pe, r = _svd_where(d, v)
            if not pe:
                L.append(f"0x{v:08x}: not a peripheral register in {d['label']}")
            elif not r:
                L.append(f"0x{v:08x}: {pe['name']} + 0x{v - pe['base']:x} ({pe['desc']}), no register at that offset")
            else:
                L.append(f"0x{v:08x} = {pe['name']}.{r[0]} ({r[3]}){shown(r)}")
        return head + "\n".join(L or ["give addresses=[...] (hex) or names like RCC.CR"])
    if mode == "accesses":
        return head + _svd_accesses(pid, a, d)
    if mode == "scan":
        p = resolve(pid, a["path"])
        lb = a.get("base_address")
        try:
            lbase = int(str(lb), 0) if lb else None
        except ValueError:
            lbase = None
        data = p.read_bytes()[:64 << 20]
        import struct
        hits = {}
        for off in range(0, len(data) - 3, 4):
            v = struct.unpack_from("<I", data, off)[0]
            if v < 0x20000000 and v >= 0x0:
                continue
            pe, r = _svd_where(d, v)
            if pe:
                k = (pe["name"], ("(base) " if v == pe["base"] else "") + (r[0] if r else f"+0x{v - pe['base']:x}"))
                h = hits.setdefault(k, [0, []])
                h[0] += 1
                if len(h[1]) < 4:
                    h[1].append(f"0x{off:x}" + (f"=0x{lbase + off:x}" if lbase is not None else ""))
        if not hits:
            return head + "no 32-bit words in this file point at this chip's peripherals (wrong chip, or the code builds addresses differently)"
        per = {}
        for (pn, rn), (c, _) in hits.items():
            per[pn] = per.get(pn, 0) + c
        L = [head + f"32-bit constants in {a['path']} that point at peripheral registers (literal pools / tables). "
             "Peripherals by number of references:"]
        L += [f"  {pn:<14} {c}" for pn, c in sorted(per.items(), key=lambda x: -x[1])[:40]]
        L.append("Registers (peripheral.register  count  first file offsets" + ("=addresses" if lbase is not None else
                 "; pass base_address to also see load addresses") + "):")
        for (pn, rn), (c, offs) in sorted(hits.items(), key=lambda x: -x[1][0])[:80]:
            L.append(f"  {pn}.{rn:<18} {c:>3}  {' '.join(offs)}")
        L.append("Compiled code usually loads a peripheral's BASE address and writes registers at offsets from it "
                 "(str r1,[r3,#0x8]), so '(base)' entries mean that peripheral is used; decompile (processor e.g. "
                 "ARM:LE:32:Cortex, base_address 0x08000000 for STM32 flash) to see the offsets, then lookup base+offset "
                 "to name the register and its fields. Not every base appears here: some are computed (e.g. base of "
                 "another peripheral + 0x800).")
        return "\n".join(L)
    raise ToolError("mode must be lookup, peripherals, scan or chips")


# ---------------------------------------------------------------- disk images: forensics and recovery
# Everything works on image FILES (raw dd, E01/EWF) inside the project; nothing here touches a device.

def _orel(pid, out: Path, x: Path) -> str:
    """Project-relative name for a file a tool wrote under out/ (sandbox job dir) or read from the project."""
    for b in (out, proj(pid)):
        try:
            return x.resolve().relative_to(b.resolve()).as_posix()
        except ValueError:
            pass
    return x.name


def _parts(img: Path) -> list[dict]:
    rc, o, e = run(["mmls", str(img)], timeout=120, allow_fail=True)
    parts = []
    for l in o.splitlines():
        m = re.match(r"\s*(\d+):\s+(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(.*)", l)
        if m and not m.group(2).startswith("Meta") and "Unallocated" not in m.group(6) and m.group(2) != "-------":
            parts.append({"slot": m.group(1), "start": int(m.group(3)), "len": int(m.group(5)), "desc": m.group(6).strip()})
    return parts


def _part_offset(img: Path, a: dict) -> int:
    v = a.get("partition")
    if v in (None, ""):
        ps = _parts(img)
        fsps = [x for x in ps if run(["fsstat", "-o", str(x["start"]), str(img)], timeout=60, allow_fail=True)[0] == 0]
        if len(fsps) == 1:
            return fsps[0]["start"]
        if not ps:
            return 0
        raise ToolError("this image has several partitions: give partition=<start sector from mode layout> "
                        "(or the slot number shown there)")
    v = str(v).strip()
    ps = _parts(img)
    for x in ps:
        if v == x["slot"] or v.lstrip("0") == x["slot"].lstrip("0"):
            return x["start"]
    try:
        return int(v, 0)
    except ValueError:
        raise ToolError(f"partition '{v}' not understood: give the start sector from mode layout")


def t_disk(pid, a, out, work):
    img = resolve(pid, a["path"])
    mode = (a.get("mode") or "layout").strip()
    dest_base = out / "extracted" / img.name
    if mode == "layout":
        L = [f"image: {a['path']} ({img.stat().st_size} bytes)"]
        rc, o, e = run(["img_stat", str(img)], timeout=60, allow_fail=True)
        if o.strip():
            L.append("--- image (img_stat) ---\n" + o.strip()[:1500])
        rc, o, e = run(["mmls", str(img)], timeout=120, allow_fail=True)
        L.append("--- partitions (mmls; start/length in sectors) ---\n" + (o.strip() or "(no partition table: a bare filesystem, or damaged)"))
        targets = [x["start"] for x in _parts(img)] or [0]
        for st in targets[:12]:
            rc, o, e = run(["fsstat", "-o", str(st), str(img)], timeout=120, allow_fail=True)
            if rc == 0:
                keep = [l for l in o.splitlines() if re.match(r"(File System Type|Volume Label|Volume Name|Volume ID|OEM Name|"
                                                              r"Last Written|Last Mount|Last mounted|Sector Size|Cluster Size|Block Size|"
                                                              r"Block Range|Total Range|Total Cluster|Source OS|Version|Inode Range)", l.strip())]
                L.append(f"--- filesystem at sector {st} ---\n" + "\n".join(keep[:20]))
            else:
                L.append(f"--- sector {st}: no filesystem TSK can read (encrypted? damaged? try mode carve) ---")
        L.append("next: mode ls (files, deleted ones marked *), cat (one file by inode), recover, timeline, carve")
        return "\n".join(L)
    if mode in ("ls", "timeline", "cat", "recover"):
        off = _part_offset(img, a)
    if mode == "ls":
        cmd = ["fls", "-r", "-p", "-o", str(off)] + (["-d"] if a.get("deleted") else []) + [str(img)]
        rc, o, e = run(cmd, timeout=600, allow_fail=True)
        if rc != 0 and not o.strip():
            raise ToolError("fls failed: " + e.strip()[-800:])
        lines = o.splitlines()
        dele = sum(1 for l in lines if " * " in l[:14] or "*" in l.split(":")[0])
        head = (f"{len(lines)} entries ({dele} deleted, marked *); columns: type (r=file d=dir) [*=deleted] inode: path. "
                "Read a file with mode cat inode=<n>.\n")
        return head + _page(o, a, 20000)
    if mode == "cat":
        ino = str(a.get("inode") or "").strip()
        if not ino:
            raise ToolError("give inode (the number before ':' in mode ls)")
        name = re.sub(r"[^A-Za-z0-9._-]", "_", str(a.get("name") or f"inode_{ino}"))[:80]
        to = dest_base / "files" / name
        to.parent.mkdir(parents=True, exist_ok=True)
        with open(to, "wb") as fh:
            p = subprocess.run(["icat", "-o", str(off), str(img), ino], stdout=fh, stderr=subprocess.PIPE, timeout=600)
        if p.returncode != 0 and to.stat().st_size == 0:
            raise ToolError("icat failed: " + p.stderr.decode(errors="replace")[-800:])
        data = to.read_bytes()[:4096]
        rc, istat, _ = run(["istat", "-o", str(off), str(img), ino], timeout=60, allow_fail=True)
        preview = data[:1500].decode("utf-8", "replace") if sum(32 <= b < 127 or b in (9, 10, 13) for b in data[:512]) > 0.85 * min(len(data), 512) \
            else hexrows(data[:256], 0)
        return (f"saved {_orel(pid, out, to)} ({to.stat().st_size} bytes; type: {filetype(to)})\n--- metadata (istat) ---\n"
                + "\n".join(istat.splitlines()[:25]) + f"\n--- content start ---\n{preview}")
    if mode == "recover":
        to = dest_base / ("recovered_all" if a.get("all") else "recovered_deleted")
        to.mkdir(parents=True, exist_ok=True)
        rc, o, e = run(["tsk_recover", "-o", str(off)] + (["-e"] if a.get("all") else []) + [str(img), str(to)],
                       timeout=1200, allow_fail=True)
        files = [x for x in to.rglob("*") if x.is_file()]
        return (f"tsk_recover ({'all files' if a.get('all') else 'deleted files only'}): {o.strip()[-300:]}\n"
                + "\n".join(f"{_orel(pid, out, x)}  ({x.stat().st_size} bytes)" for x in files[:150])
                + (f"\n... and {len(files) - 150} more" if len(files) > 150 else ""))
    if mode == "timeline":
        body = work / "body.txt"
        with open(body, "wb") as fh:
            subprocess.run(["fls", "-r", "-m", "/", "-o", str(off), str(img)], stdout=fh, stderr=subprocess.DEVNULL, timeout=900)
        rc, o, e = run(["mactime", "-b", str(body), "-d", "-y"], timeout=600, allow_fail=True)
        lines = o.splitlines()
        head = (f"filesystem timeline (mactime): {max(len(lines) - 1, 0)} events; columns Date, Size, Type "
                "(m=modified a=accessed c=changed b=born), Mode, UID, GID, Meta(inode), File name. Use grep to filter "
                "(e.g. a date or a path).\n")
        return head + _page(o, a, 20000)
    if mode == "carve":
        engine = (a.get("engine") or "foremost").strip()
        to = dest_base / f"carved_{engine}"
        shutil.rmtree(to, ignore_errors=True)
        if engine == "photorec":
            to.mkdir(parents=True, exist_ok=True)
            rc, o, e = run(["photorec", "/log", "/d", str(to / "f"), "/cmd", str(img), "options,paranoid,search"],
                           timeout=1800, allow_fail=True, cwd=str(work))
        else:
            rc, o, e = run(["foremost", "-t", "all", "-i", str(img), "-o", str(to)], timeout=1800, allow_fail=True, cwd=str(work))
        files = [x for x in to.rglob("*") if x.is_file() and x.name not in ("audit.txt", "photorec.ses")]
        by = {}
        for x in files:
            by[x.suffix.lower() or "(none)"] = by.get(x.suffix.lower() or "(none)", 0) + 1
        aud = to / "audit.txt"
        return (f"carved {len(files)} files with {engine} (by signature, ignoring the filesystem; names are lost): "
                + ", ".join(f"{k} {v}" for k, v in sorted(by.items())) + "\n"
                + "\n".join(f"{_orel(pid, out, x)}  ({x.stat().st_size} bytes)" for x in sorted(files)[:120])
                + (f"\n... and {len(files) - 120} more" if len(files) > 120 else "")
                + (("\n--- foremost audit ---\n" + "\n".join(aud.read_text(errors="replace").splitlines()[-25:])) if aud.exists() else ""))
    raise ToolError("mode must be layout, ls, cat, recover, timeline or carve")


def t_metadata(pid, a, out, work):
    p = resolve(pid, a["path"])
    cmd = ["exiftool", "-j", "-G1", "-a", "-api", "LargeFileSupport=1"] + (["-r"] if p.is_dir() else []) + [str(p)]
    rc, o, e = run(cmd, timeout=600, allow_fail=True)
    try:
        items = json.loads(o or "[]")
    except ValueError:
        raise ToolError("exiftool failed: " + (e or o)[-800:])
    skip = re.compile(r"^(ExifTool|System|File):(ExifToolVersion|FileName|Directory|FilePermissions|FileAccessDate|"
                      r"FileInodeChangeDate|FileTypeExtension)$")
    L = []
    g = (a.get("grep") or "").lower()
    for it in items[:300]:
        src = it.get("SourceFile", "")
        kv = [(k, v) for k, v in it.items() if k != "SourceFile" and not skip.match(k)]
        if g:
            kv = [(k, v) for k, v in kv if g in k.lower() or g in str(v).lower()]
            if not kv:
                continue
        L.append(f"== {_orel(pid, out, Path(src)) if src.startswith('/') else src}")
        L += [f"  {k}: {str(v)[:200]}" for k, v in kv[:80]]
    txt = "\n".join(L) or "no metadata matched"
    if "Unknown file type" in txt and p.is_file() and p.stat().st_size >= 1 << 20:
        txt = ("This looks like a disk image or raw blob, not a single file: use disk (mode ls, then cat inode=<n> to "
               "save a file), then metadata on the saved file.\n") + txt
    return _page(txt, a, 20000)


def t_pdf_text(pid, a, out, work):
    """PDF -> text with pdftotext, here in the no-network sandbox (PDFs from the web are untrusted)."""
    p = resolve(pid, a["path"])
    rc, o, e = run(["pdftotext", "-layout", "-enc", "UTF-8", str(p), "-"], timeout=180, allow_fail=True,
                   limit_mem=2 << 30)
    if rc != 0 and not o.strip():
        raise ToolError("pdftotext failed: " + (e or "")[-500:])
    o = re.sub(r"\n{3,}", "\n\n", o.replace("\f", "\n"))
    if not o.strip():
        raise ToolError("this PDF has no text layer (scanned images); OCR is not available")
    if a.get("full"):
        return o[:8_000_000]
    return _page(o, a, 20000)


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
        with open(p, "rb") as fh:
            head = fh.read(16)
        big = p.read_bytes() if p.stat().st_size <= 300 << 20 else b""
        if p.suffix.lower() == ".apk" or "android package" in low:
            method = "apktool"
        elif b"MEI\x0c\x0b\x0a\x0b\x0e" in big[-(64 << 10):] or b"pyi-runtime-tmpdir" in big or b"_MEIPASS" in big:
            method = "pyinstaller"
        elif p.suffix.lower() == ".asar" or (head[:4] == b"\x04\0\0\0" and b'{"files":' in head + big[16:64]):
            method = "asar"
        elif "upx" in sh(["upx", "-t", str(p)], timeout=30, allow_fail=True).lower() and \
                run(["upx", "-t", str(p)], timeout=30, allow_fail=True)[0] == 0:
            method = "upx"
        elif "squashfs" in low:
            method = "unsquashfs"
        elif (b"_FVH" in big[:16 << 20] and (b"\x78\xe5\x8c\x8c" in big[:16 << 20] or p.stat().st_size in (4 << 20, 8 << 20, 16 << 20, 32 << 20))) \
                or p.suffix.lower() in (".rom", ".cap", ".fd") and b"_FVH" in big:
            method = "uefi"
        elif head[:4] in (b"DSDT", b"SSDT", b"FACP", b"APIC", b"MCFG", b"HPET", b"DMAR") or p.suffix.lower() in (".aml", ".dsl") \
                or b"DSDT @ 0x" in big[:1 << 20]:
            method = "acpi"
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
        elif head[:2] == b"MZ":
            # installers / self-extracting archives open with 7z; plain programs: their resources
            method = "7z" if run(["7z", "l", str(p)], timeout=60, allow_fail=True)[0] == 0 and \
                "Type = PE" not in sh(["7z", "l", str(p)], timeout=60, allow_fail=True) else "resources"
        else:
            method = "binwalk"
    log.append(f"type: {ft}\nmethod: {method}")

    if method == "apktool":
        rc, o, e = run(["apktool", "d", "-f", "-o", str(dest / "apktool"), str(p)], timeout=600, allow_fail=True)
        log.append((o + e)[-2000:])
        run(["7z", "x", "-y", f"-o{dest / 'raw'}", str(p)], timeout=600, allow_fail=True)
    elif method == "pyinstaller":
        rc, o, e = run(["/venv/bin/pyinstxtractor-ng", str(p)], timeout=600, allow_fail=True, cwd=str(dest))
        log.append("\n".join(l for l in (o + e).splitlines() if "Extracting" not in l)[-2500:])
        log.append("next: decompile_managed on the extracted folder (or one .pyc) gives Python source; the "
                   "entry-point script is the .pyc at the top of the folder (not pyi_rth_*/pyiboot*)")
    elif method == "asar":
        log.append(_asar_extract(p, dest / "app"))
        log.append("next: decompile_managed on extracted/.../app (beautified JavaScript, node_modules hidden), "
                   "or on a single .js file")
    elif method == "resources":
        import pefile
        pe = pefile.PE(str(p))
        n = 0
        for tn, nn, lang, data in _pe_resources(pe):
            ext = {"MANIFEST": ".xml", "HTML": ".html", "ICON": ".ico.raw", "BITMAP": ".bmp.raw", "VERSION": ".bin",
                   "STRING": ".strtab"}.get(tn, ".bin")
            to = dest / tn / f"{nn}_{lang}{ext}"
            to.parent.mkdir(parents=True, exist_ok=True)
            to.write_bytes(data)
            n += 1
        ov = pe.get_overlay_data_start_offset()
        if ov:
            (dest / "overlay.bin").write_bytes(p.read_bytes()[ov:])
            log.append(f"overlay ({p.stat().st_size - ov} bytes from 0x{ov:x}) saved as overlay.bin")
        pe.close()
        log.append(f"saved {n} resources (type/name_lang)")
    elif method == "uefi":
        rc, o, e = run(["/opt/uefi/UEFIExtract", str(p), "all"], timeout=900, allow_fail=True, cwd=str(work))
        dumped = work / (p.name + ".dump")
        if dumped.exists():
            shutil.move(str(dumped), str(dest / "dump"))
        rep_ = work / (p.name + ".report.txt")
        if rep_.exists():
            shutil.copy(rep_, dest / "report.txt")
        log.append((o + e)[-1500:])
        if (dest / "report.txt").exists():
            rows = (dest / "report.txt").read_text(errors="replace").splitlines()
            log.append("--- UEFI structure (UEFIExtract report: type, subtype, base, size, name) ---\n" + "\n".join(rows[:150])
                       + (f"\n[{len(rows) - 150} more rows in report.txt]" if len(rows) > 150 else ""))
        log.append("modules are under dump/ (PE32 image sections are normal PE files: decompile them)")
    elif method == "acpi":
        tdir = dest
        srcs = [p]
        if b"DSDT @" in p.read_bytes()[:1 << 20] or p.suffix.lower() in (".txt", ".out", ".log"):  # acpidump text output
            run(["acpixtract", "-a", str(p)], timeout=120, allow_fail=True, cwd=str(tdir))
            srcs = sorted(tdir.glob("*.dat"))
        else:
            shutil.copy(p, tdir / p.name)
            srcs = [tdir / p.name]
        for f in srcs:
            rc, o, e = run(["iasl", "-d", str(f)], timeout=300, allow_fail=True, cwd=str(tdir))
            log.append(f"{f.name}: " + ("ok" if f.with_suffix(".dsl").exists() else (o + e).strip()[-400:]))
        log.append("the .dsl files are readable ACPI source (devices, methods, OperationRegions = hardware register ranges)")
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
    elif method in ("unblob", "vmlinux-to-elf"):
        if not p.is_file():
            raise ToolError("expected a regular input file")
        scratch = work / "result"
        scratch.mkdir()
        if method == "unblob":
            cmd = ["/opt/firmware/bin/unblob", "-p", "1", "-d", "3", "-e", str(scratch), str(p)]
        else:
            kernel = scratch / "vmlinux.elf"
            cmd = ["/opt/firmware/bin/vmlinux-to-elf", str(p), str(kernel)]
        rc, o, e = run(cmd, timeout=900, cwd=work, env=dict(os.environ, HOME=str(work)), allow_fail=True)
        if rc:
            raise ToolError(f"{method} exited {rc}: {(o + e)[-2400:]}")
        if method == "vmlinux-to-elf":
            if not kernel.is_file() or kernel.is_symlink():
                raise ToolError("no ELF produced; the kernel may lack kallsyms")
            with kernel.open("rb") as f:
                if f.read(4) != b"\x7fELF":
                    raise ToolError("invalid ELF output")
        # Publish only regular files. Never copy links or device nodes into the shared job output.
        for item in scratch.rglob("*"):
            if not item.is_symlink() and item.is_file():
                target = dest / method / item.relative_to(scratch)
                target.parent.mkdir(parents=True, exist_ok=True)
                item.replace(target)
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

def _asar_extract(p: Path, dest: Path) -> str:
    """Electron .asar: 16-byte pickle header, JSON file table, then file data. Unpacked files
    (stored in app.asar.unpacked next to it) are copied if present."""
    import struct
    data = p.read_bytes()
    hsize = struct.unpack("<I", data[4:8])[0]
    jlen = struct.unpack("<I", data[12:16])[0]
    table = json.loads(data[16:16 + jlen].decode("utf-8", "replace"))
    base = 8 + hsize
    unpacked = p.with_name(p.name + ".unpacked")
    count, skipped = 0, 0

    def walk(node, rel: Path):
        nonlocal count, skipped
        for name, ent in node.get("files", {}).items():
            if "/" in name or name in ("..", ".") or "\\" in name:
                skipped += 1
                continue
            r = rel / name
            if "files" in ent:
                walk(ent, r)
                continue
            to = dest / r
            to.parent.mkdir(parents=True, exist_ok=True)
            if ent.get("unpacked"):
                src = unpacked / r
                if src.is_file():
                    shutil.copy(src, to)
                    count += 1
                continue
            if "link" in ent:
                skipped += 1
                continue
            off, size = int(ent.get("offset", 0)), int(ent.get("size", 0))
            to.write_bytes(data[base + off: base + off + size])
            count += 1
    walk(table, Path("."))
    pkg = dest / "package.json"
    info = ""
    if pkg.exists():
        try:
            j = json.loads(pkg.read_text(errors="replace"))
            info = f"package.json: name={j.get('name')} version={j.get('version')} main={j.get('main')}"
        except ValueError:
            pass
    return f"asar: {count} files extracted" + (f", {skipped} links/odd names skipped" if skipped else "") + ("\n" + info if info else "")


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


SCRIPT = "_script.py"       # what the model's code is called; its folder also holds the project's files


def _beside(base: Path, work: Path) -> dict:
    """Puts the project's files where a script starts, so open('fw.bin') and open('out/key.bin') just work: as links, which can't be written to.
    What is in out/ is copied instead, since scripts write there again. Returns those, to tell afterwards which of them changed."""
    from itertools import islice
    left, had = 64 << 20, {}
    for top in sorted(base.iterdir()):
        to, inside = work / top.name, []
        if top.name in (SCRIPT, "_start.py"):
            continue
        if top.is_dir() and not top.is_symlink():       # real folders, so that a script can walk through them; very large ones are one link
            inside = list(islice(top.rglob("*"), 20001))
        if not top.is_dir() or top.is_symlink() or len(inside) > 20000 and top.name != "out":
            to.symlink_to(top)
            continue
        to.mkdir(exist_ok=True)
        for x in sorted(inside[:20000]):
            y = work / x.relative_to(base)
            if x.is_dir() and not x.is_symlink():
                y.mkdir()
            elif top.name == "out" and x.is_file() and x.stat().st_size <= left:
                left -= x.stat().st_size
                shutil.copy2(x, y)
                had[y] = _state(y)
            else:
                y.symlink_to(x)
                had[y] = None
    return had


def _around(base: Path, p: Path, work: Path):
    """What a program finds where it is started: the files beside it and those of the project. The small ones are copies, so that it may write to them
    (nothing of that is kept); the rest are links to what can't be changed."""
    left = 64 << 20
    for folder in dict.fromkeys((p.parent, base)):
        there = sorted(folder.iterdir())
        for x in there:
            to = work / x.name
            if to.exists() or to.is_symlink():
                continue
            size = x.stat().st_size if x.is_file() else left + 1
            if size <= left and len(there) <= 200:
                shutil.copyfile(x, to)
                to.chmod(0o755)
                left -= size
            else:
                to.symlink_to(x)


def _state(x: Path):
    s = x.lstat()
    return s.st_mtime_ns, s.st_size, s.st_ino


def _where(pid, err: str) -> str:
    """What to do about a script that tried to change a project file in place"""
    if m := re.search(rf"Read-only file system: '(?:{re.escape(str(proj(pid)))}/|\./)?([^/'][^']*)'", err):
        if m[1].startswith("out/"):         # a large one, so it is only linked
            return f"\n(That one is read-only here. Write to another name in ./out/ instead: it is saved to the project.)"
        return f"\n(Project files are read-only here. Write it to ./out/{m[1]} instead: that is saved to the project.)"
    return ""


def _cores() -> int:
    """How many processor cores a job may use: the limit of its container (docker-compose.yml), not all that the computer has"""
    try:
        most, per = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        return max(1, int(most) // int(per))
    except (OSError, ValueError):       # no limit, or not in a container
        return os.cpu_count() or 1


def t_python(pid, a, out, work):
    code = a.get("code") or ""
    if not code.strip():
        raise ToolError("code is required")
    had = _beside(proj(pid), work)
    (work / "out").mkdir(exist_ok=True)
    (work / SCRIPT).write_text(code)
    env = {"PATH": "/venv/bin:/usr/bin:/bin:/opt/inventory/bin", "PROJECT": str(proj(pid)), "HOME": str(work),
           "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
           "PYTHONIOENCODING": "utf-8"}
    t = clamp(a.get("timeout"), 1, 300, 60)
    start = SCRIPT
    # Since Python 3.14 the helpers of multiprocessing run the script again from its first line, and one without 'if __name__ == ...' fails.
    # Here they start as they always did on Linux, as copies of it: that is what scripts expect.
    helpers = "import multiprocessing.context as m\nm._default_context._default_context = m._default_context.get_context('fork')\ndel m\n" if re.search(r"\b(multiprocessing|concurrent)\b", code) else ""
    if a.get("_site") or helpers:    # packages the user added: found after the built-in ones
        start = "_start.py"
        (work / start).write_text("import sys\n" f"sys.path += {[str(s) for s in a.get('_site') or []]!r}\n" + helpers +
                                  f"__file__ = {SCRIPT!r}\nsys.argv = [__file__]\n"
                                  "exec(compile(open(__file__, encoding='utf-8').read(), __file__, 'exec'))\n")
    try:
        rc, o, e = run(["/venv/bin/python", "-I", "-u", "-X", f"cpu_count={_cores()}", start], timeout=t, cwd=str(work), env=env,      # -u: what it printed is there also when it had to be stopped
                       allow_fail=True, limit_mem=2 << 30)
    except ToolError as late:
        if not hasattr(late, "so_far"):
            raise
        said = "\n".join(x[-4000:] for x in late.so_far if x.strip())
        raise ToolError(f"stopped after {t} s, it was still running (" + ("the most a script gets here" if t >= 300 else "timeout can be up to 300") + "). "
                        + (f"It had printed:\n{said}" if said else "It had printed nothing.")
                        + f"\n(If it was computing: there are {_cores()} cores, multiprocessing.Pool uses them. gcc is there too, through subprocess: simple steps are 10 to 1,000 times as fast in C.)")
    for x, was in had.items():
        if x.is_symlink() if was is None else x.is_file() and _state(x) == was:
            x.unlink()          # as it was, so the project has it already
    produced = [x for x in (work / "out").rglob("*") if x.is_file()]
    if produced:
        shutil.copytree(work / "out", out / "out", dirs_exist_ok=True)
    res = o
    if e.strip():
        res += ("\n--- stderr ---\n" if o else "") + e[-6000:]
    if rc != 0:
        res += f"\n[exit code {rc}]" + _where(pid, e)
    if produced:
        res += "\n[saved to project: " + ", ".join("out/" + x.relative_to(work / "out").as_posix()
                                                     for x in produced[:30]) + "]"
    return res.strip() or "(no output; use print())"


# ---------------------------------------------------------------- tools the user added (see addons.py)

ADDONS = Path("/data/addons")
OUT_CAP = 2 << 20


def _addon_env(root: Path, work: Path) -> dict:
    dirs = [root / x for x in ("usr/bin", "usr/sbin", "usr/games", "usr/local/bin", "bin", "sbin")]
    libs = [root / x for x in ("usr/lib/x86_64-linux-gnu", "lib/x86_64-linux-gnu", "usr/lib", "lib", "usr/local/lib")]
    env = {"PATH": ":".join([str(d) for d in dirs if d.is_dir()] + ["/venv/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
           "HOME": str(work), "TMPDIR": str(work), "LC_ALL": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
           "OPENBLAS_NUM_THREADS": "2", "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPATH": f"{root}:{root}/usr/lib/python3/dist-packages", "PERL5LIB": f"{root}/usr/share/perl5"}
    if any(d.is_dir() for d in libs):
        env["LD_LIBRARY_PATH"] = ":".join(str(d) for d in libs if d.is_dir())
    return env


def _addon_binds(root: Path) -> list[str]:
    """proot options that show the tool's own files where it expects them (/usr/share/x, /etc/x...)."""
    out = []

    def walk(rel: str, depth: int):
        for c in sorted((root / rel).iterdir()):
            r = f"{rel}/{c.name}".lstrip("/")
            if r in ("usr/share/doc", "usr/share/man", "usr/share/lintian", "usr/share/locale"):
                continue
            host = Path("/") / r
            if not host.exists():
                out.extend(["-b", f"{c}:/{r}"])
            elif c.is_dir() and not c.is_symlink() and depth < 6:
                walk(r, depth + 1)
    walk("", 0)
    return out[:1200]


def _addon_run(ad: dict, program: str | None, argv: list[str], work: Path, cwd: Path, timeout: int):
    root, progs = ADDONS / str(int(ad["id"])), ad["spec"].get("programs") or {}
    program = program or next(iter(progs))
    if program not in progs:
        raise ToolError(f"no program '{program}'; there is: {', '.join(progs)}")
    where = progs[program]
    exe = where if where.startswith("/") else str(root / where)
    env = _addon_env(root, work)
    pre = ["/venv/bin/python"] if ad["kind"] == "pip" or exe.endswith(".py") else ["sh"] if exe.endswith(".sh") else []
    rc, o, e = run([*pre, exe, *argv], timeout=timeout, cwd=str(cwd), env=env, allow_fail=True, stdin=b"")
    if rc != 0 and ad["spec"].get("data") and shutil.which("proot"):
        # it may look for its own files at fixed paths: once more with those paths in place
        env2 = {**env, "PROOT_NO_SECCOMP": "1", "PROOT_TMP_DIR": str(work)}
        rc2, o2, e2 = run(["proot", *_addon_binds(root), *pre, exe, *argv], timeout=timeout, cwd=str(cwd), env=env2,
                          allow_fail=True, stdin=b"")
        if rc2 == 0 or len(o2) > len(o):
            rc, o, e = rc2, o2, e2
    return rc, o, e


def t_addon(pid, a, out, work):
    try:
        argv = shlex.split(str(a.get("args") or ""))
    except ValueError as e:
        raise ToolError(f"could not read args: {e}")
    keep = work / "keep"
    keep.mkdir()
    argv = [x.replace("{out}", str(keep)) for x in argv]
    cwd = proj(pid) if proj(pid).is_dir() else work
    rc, o, e = _addon_run(a["_addon"], a.get("program"), argv, work, cwd, clamp(a.get("timeout"), 1, 900, 120))
    made = [x for x in keep.rglob("*") if x.is_file() and not x.is_symlink()]
    for x in made:
        t = out / "out" / x.relative_to(keep)
        t.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(x, t)
    res = o[:OUT_CAP].rstrip()
    if e.strip():
        res += ("\n--- stderr ---\n" if res else "") + e.strip()[-6000:]
    if rc != 0:
        res += f"\n[exit code {rc}]"
    if "Read-only file system" in e:
        res += "\n[the project folder is read-only: write output files to {out}/name]"
    if made:
        res += "\n[saved to project: " + ", ".join("out/" + x.relative_to(keep).as_posix() for x in made[:30]) + "]"
    return res.strip() or "(no output)"


_BROKEN = re.compile(r"error while loading shared libraries|cannot execute|Exec format error|ModuleNotFoundError|ImportError|"
                     r"Can't locate |required file not found|No such file or directory: '/|GLIBC_|bad interpreter", re.I)


def t_addon_check(pid, a, out, work):
    """Does an added tool start here? Imports its modules, asks its first program for its version or help."""
    ad = a["_addon"]
    ok, detail = True, []
    mods = ad["spec"].get("modules") or []
    if mods:
        code = f"import importlib\nfor m in {mods[:1]!r}:\n    x = importlib.import_module(m)\nprint('imports fine')"
        r = t_python(0, {"code": code, "timeout": 120, "_site": [str(ADDONS / str(int(ad["id"])))]}, out, work)
        ok = "imports fine" in r
        detail.append(f"import {mods[0]} works" if ok else r.strip().splitlines()[-2 if "[exit" in r else -1][:300])
    if ok and ad["spec"].get("programs"):
        last, start = "", ""
        for flag in ("--version", "--help", "-h", "-V", ""):
            try:
                rc, o, e = _addon_run(ad, None, [flag] if flag else [], work, work, 40)
            except ToolError as x:
                last = str(x)
                continue
            text = (o.strip() or e.strip())
            last = text or f"exit code {rc}, no output"
            if text and not _BROKEN.search(o + e) and rc not in (126, 127) and rc >= 0:
                line = next((ln for ln in text.splitlines() if re.search(r"[A-Za-z0-9]{2}", ln)), text).strip()[:120]
                if not re.search(r"(invalid|unrecogni[sz]ed|unknown|illegal|bad) (option|argument|switch)|No such file", text, re.I):
                    start = line
                    break
                start = start or "it starts"    # runs, but doesn't know this option: try the next one
        if start:
            detail.append(start)
        else:
            ok = False
            m = _BROKEN.search(last)
            line = next((ln for ln in last.splitlines() if m and m.group(0) in ln), last.strip().splitlines()[-1])
            detail.append(line.strip()[:300])
    return json.dumps({"ok": ok, "detail": " · ".join(detail)})


def _tail(t: str, n: int) -> str:
    return t if len(t) <= n else f"[... {len(t) - n} chars cut ...]\n" + t[-n:]


class _DepsFailed(Exception):
    pass


def _app_prepare(pid, a, work):
    """Scratch copy of the app plus the environment its commands run in (offline)."""
    src = proj(pid) / "out"
    app = work / "app"
    if a.get("_originals"):   # clean-room spec step: a scratch copy of the original app the user uploaded
        app.mkdir()
        for n in a["_originals"]:
            f = (proj(pid) / n).resolve()
            if proj(pid).resolve() in f.parents and f.is_file():
                shutil.copy2(f, app / f.name)
                if f.suffix.lower() in (".zip",):
                    shutil.unpack_archive(f, app / f.stem)
                os.chmod(app / f.name, 0o755)
    else:
        if not src.is_dir() or not any(src.iterdir()):
            raise ToolError("the app folder is empty: write the files first with write_file")
        shutil.copytree(src, app, ignore=shutil.ignore_patterns("dist", "__pycache__", ".pytest_cache"))
    if a.get("_platform") == "android" and (src / "dist" / "debug.keystore").is_file():
        (app / "dist").mkdir(exist_ok=True)   # same signing key every build, so updates install over the old app
        shutil.copy2(src / "dist" / "debug.keystore", app / "dist" / "debug.keystore")
    ups = work / "uploads"      # next to the app: files the user added (sample data, pictures), read-only
    ups.mkdir()
    for n in a.get("_uploads") or []:
        f = (proj(pid) / n).resolve()
        if proj(pid).resolve() in f.parents and f.is_file():
            (ups / f.name).symlink_to(f)
    site = work / "site"
    notes = []
    req = app / "requirements.txt"
    wheels = proj(pid) / "deps" / "wheels"
    if req.is_file() and req.read_text(errors="replace").strip():
        rc, o, e = run(["/venv/bin/python", "-m", "pip", "install", "--isolated", "--no-index", "--no-input",
                        "--disable-pip-version-check", "--only-binary=:all:", "--find-links", str(wheels),
                        "--target", str(site), "-r", str(req)], timeout=240, allow_fail=True,
                       env={"PATH": "/venv/bin:/usr/bin:/bin", "HOME": str(work), "PIP_NO_CACHE_DIR": "1"})
        if rc != 0:
            raise _DepsFailed("DEPENDENCY INSTALL FAILED (nothing was run). The sandbox is offline: fetch missing "
                              "packages with deps_fetch first and pin the versions it reports in requirements.txt.\n"
                              + _tail(e or o, 3000))
        notes.append("installed requirements.txt from the offline cache")
    env = {"PATH": f"{site}/bin:/venv/bin:/usr/lib/go/bin:/usr/local/bin:/usr/bin:/bin", "HOME": str(work),
           "PYTHONPATH": str(site), "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
           "TMPDIR": "/tmp", "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
           "GOPATH": str(work / "go"), "GOCACHE": "/tmp/gocache", "GOFLAGS": "-mod=mod -modcacherw", "GOPROXY": "off",
           "GOTOOLCHAIN": "local", "GOTELEMETRY": "off", "CGO_ENABLED": "0"}
    quiet = work / ".config/go/telemetry"     # else go leaves a helper running that still writes here while we clean up
    quiet.mkdir(parents=True)
    (quiet / "mode").write_text("off")
    mods = proj(pid) / "deps" / "gomod"       # Go modules fetched with deps_fetch, laid out like a module proxy
    if mods.is_dir():
        env.update(GOPROXY=f"file://{mods}", GOSUMDB="off")
    if shutil.disk_usage("/tmp").free < 400 << 20:     # /tmp is small: Go's build cache must not fill it up for everyone
        shutil.rmtree("/tmp/gocache", ignore_errors=True)
    plat = a.get("_platform") or "cli"
    if plat == "desktop":   # the system Python has GTK 4 (python3-gi) and pytest; the venv does not
        env["PATH"] = f"{site}/bin:/usr/local/bin:/usr/bin:/bin:/usr/lib/go/bin"
    if plat == "android":
        env.update(ANDROID_HOME="/opt/android-sdk", JAVA_HOME="/usr/lib/jvm/default-java")
        env["PATH"] = "/opt/rebench/bin:" + env["PATH"]
    return app, env, notes, plat


class _Display:
    """A private virtual screen (Xvfb) for desktop apps; the sandbox has no real display."""

    def __enter__(self):
        n = next(n for n in range(90, 190) if not Path(f"/tmp/.X{n}-lock").exists()
                 and not Path(f"/tmp/.X11-unix/X{n}").exists())
        self.name = f":{n}"
        self.p = subprocess.Popen(["Xvfb", self.name, "-screen", "0", "1280x800x24", "-nolisten", "tcp", "-noreset"],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  start_new_session=True)
        t0 = time.time()
        while not Path(f"/tmp/.X11-unix/X{n}").exists():
            if self.p.poll() is not None or time.time() - t0 > 15:
                raise ToolError("could not start the virtual screen (Xvfb)")
            time.sleep(0.1)
        return self

    def env(self, work: Path) -> dict:
        xdg = work / "xdg"
        xdg.mkdir(mode=0o700, exist_ok=True)
        return {"DISPLAY": self.name, "GDK_BACKEND": "x11", "GSK_RENDERER": "cairo", "LIBGL_ALWAYS_SOFTWARE": "1",
                "XDG_RUNTIME_DIR": str(xdg), "GTK_A11Y": "atspi", "NO_AT_BRIDGE": "0"}

    def __exit__(self, *exc):
        try:
            os.killpg(self.p.pid, 9)
        except ProcessLookupError:
            pass
        self.p.wait()


def t_app_test(pid, a, out, work):
    """Creator: run a command on a scratch copy of the app (out/), offline. Python deps come from the
    project's wheel cache; whatever the command writes to dist/ is saved to out/dist/. Desktop apps get a
    virtual screen and a D-Bus session, so GUI tests can open windows."""
    cmd = (a.get("command") or "").strip()
    if not cmd:
        raise ToolError("command is required, e.g. 'python3 -m pytest -q' or 'go test ./...'")
    try:
        app, env, notes, plat = _app_prepare(pid, a, work)
    except _DepsFailed as e:
        return str(e)
    if plat == "desktop":
        with _Display() as dsp:
            env.update(dsp.env(work))
            return _app_exec(pid, app, env, notes, cmd, a, out, work, gui=True)
    if re.search(r"\bwine(64)?\b", cmd):       # trying the app's Windows build
        with _wine(work):
            env.update({k: v for k, v in _wine_env(work, False).items() if k.startswith(("WINE", "XDG"))})
            env.pop("TMPDIR")       # this Wine crashes at the start when it is set
            return _app_exec(pid, app, env, notes, cmd, a, out, work)
    return _app_exec(pid, app, env, notes, cmd, a, out, work)


def _app_exec(pid, app, env, notes, cmd, a, out, work, gui=False):
    t = clamp(a.get("timeout"), 5, 600, 180)
    t0 = time.time()
    (work / "_command.sh").write_text(cmd)      # from a file: "pkill -f app.py" would end its own shell too if that had the words in its command line
    argv = ["dbus-run-session", "--"] * gui + ["sh", str(work / "_command.sh")]
    pr = subprocess.Popen(argv, cwd=str(app), env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        ob, eb = pr.communicate(timeout=t)
        rc = pr.returncode
    except subprocess.TimeoutExpired:
        os.killpg(pr.pid, 9)
        ob, eb = pr.communicate()
        rc = None
    try:
        os.killpg(pr.pid, 9)  # background processes it left behind
    except ProcessLookupError:
        pass
    o, e = ob.decode("utf-8", "replace"), eb.decode("utf-8", "replace")
    kept = []
    if (app / "dist").is_dir():
        files = [x for x in (app / "dist").rglob("*") if x.is_file()]
        if files:
            shutil.copytree(app / "dist", out / "out" / "dist", dirs_exist_ok=True)
            kept = ["out/dist/" + x.relative_to(app / "dist").as_posix() for x in files[:30]]
    src = proj(pid) / "out"
    for n in ("go.mod", "go.sum"):        # Go completes these while it builds; without them the user's own build fails
        if not a.get("_originals") and (app / n).is_file() and not (app / n).is_symlink() and (
                not (src / n).is_file() or (src / n).read_bytes() != (app / n).read_bytes()):
            (out / "out").mkdir(exist_ok=True)
            shutil.copyfile(app / n, out / "out" / n)
            kept.append(f"out/{n}")
    head = (f"TIMED OUT after {t}s (killed): a test or the program never finished" if rc is None
            else f"exit code {rc}") + f" · {time.time() - t0:.1f}s"
    parts = [head] + notes
    if o.strip():
        parts.append("--- stdout ---\n" + _tail(o, 9000))
    if e.strip():
        parts.append("--- stderr ---\n" + _tail(e, 6000))
    if kept:
        parts.append("[saved: " + ", ".join(kept) + "]")
    return "\n".join(parts)


def t_app_gui(pid, a, out, work):
    """Creator, desktop apps: start the app on a virtual screen, do the given actions through its
    accessibility tree, then report the widget tree (roles, names, texts), its output and a screenshot."""
    cmd = (a.get("command") or "").strip()
    if not cmd:
        raise ToolError("command is required: how to start the app, e.g. 'python3 main.py'")
    actions = a.get("actions") or []
    if not isinstance(actions, list) or len(actions) > 60:
        raise ToolError("actions must be a list (at most 60) of objects like {\"click\": \"Count\"}")
    try:
        app, env, notes, _ = _app_prepare(pid, {**a, "_platform": "desktop"}, work)
    except _DepsFailed as e:
        return str(e)
    shot = work / "shot.png"
    spec = {"cmd": cmd, "cwd": str(app), "actions": actions, "shot": str(shot),
            "wait": clamp(a.get("wait"), 0, 30, 1), "start_timeout": clamp(a.get("start_timeout"), 3, 120, 25)}
    (work / "spec.json").write_text(json.dumps(spec))
    with _Display() as dsp:
        env.update(dsp.env(work))
        rc, o, e = run(["dbus-run-session", "--", "/usr/bin/python3", "/app/deskdrive.py", str(work / "spec.json")],
                       timeout=spec["start_timeout"] + 60 + sum(min(float(x.get("wait", 0) or 0), 30)
                                                                for x in actions if isinstance(x, dict)),
                       cwd=str(app), env=env, allow_fail=True)
    try:
        r = json.loads(o.strip().splitlines()[-1])
    except (IndexError, ValueError):
        raise ToolError("the desktop driver failed: " + _tail(e or o, 3000))
    parts = notes[:]
    if r.get("error"):
        parts.append("PROBLEM: " + r["error"])
    if r.get("windows"):
        parts.append(f"Window(s): {', '.join(json.dumps(w) for w in r['windows'])} · shown after {r.get('startup_s')}s · "
                     + ("still running when checked (then closed)" if r.get("running")
                        else f"the app exited (code {r.get('exit_code')})"))
    for i, x in enumerate(r.get("actions", []), 1):
        parts.append(f" {i}. {json.dumps(x.get('action')) if x.get('action') else ''} -> {x['result']}")
    if r.get("tree"):
        parts.append("--- widget tree ([role] \"name\" text=...) ---\n" + r["tree"])
    if (r.get("log") or "").strip():
        parts.append("--- app output ---\n" + _tail(r["log"], 4000))
    if shot.is_file():
        name = f"gui-{time.strftime('%Y%m%d-%H%M%S')}.png"
        (out / "screens").mkdir(parents=True, exist_ok=True)
        shutil.copy(shot, out / "screens" / name)
        parts.append(f"[image: screens/{name}]")
    return "\n".join(parts)


WINE_PREFIX = STATE / "wine/prefix-v1"
WINESERVER = "/usr/lib/x86_64-linux-gnu/wine/wineserver"
WINE_REGS = ("system.reg", "user.reg", "userdef.reg")


def _wine_env(work: Path, trace: bool) -> dict:
    return {"PATH": "/usr/bin:/bin", "HOME": str(STATE / "home"), "WINEPREFIX": str(WINE_PREFIX),
            "WINEDEBUG": "+pid,+loaddll,+process,+file,+reg" if trace else "-all",
            "WINEDLLOVERRIDES": "mscoree,mshtml=;winedbg.exe=d", "XDG_RUNTIME_DIR": str(work),
            "WINEARCH": "win64"}


@contextlib.contextmanager
def _wine(work: Path):
    """The one shared Wine prefix (made on first use), for one program at a time. Afterwards its registry is put back, so
    programs cannot leave changes behind, and leftover Wine processes are stopped. -> True if it was just made"""
    import fcntl
    (STATE / "home").mkdir(parents=True, exist_ok=True)
    WINE_PREFIX.parent.mkdir(parents=True, exist_ok=True)
    env, snap = _wine_env(work, False), WINE_PREFIX / ".clean"
    with open(WINE_PREFIX.parent / "lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        new = not (WINE_PREFIX / "system.reg").exists() or not snap.exists()
        if new:
            shutil.rmtree(WINE_PREFIX, ignore_errors=True)
            run(["wine64", "wineboot", "-i"], timeout=180, cwd=str(work), env=env, allow_fail=True)
            run([WINESERVER, "-w"], timeout=60, env=env, allow_fail=True)
            snap.mkdir(exist_ok=True)
            for r in WINE_REGS:
                if (WINE_PREFIX / r).exists():
                    shutil.copy(WINE_PREFIX / r, snap / r)
        try:
            yield new
        finally:
            run([WINESERVER, "-k"], timeout=30, env=env, allow_fail=True)
            for r in WINE_REGS:
                if (snap / r).exists():
                    shutil.copy(snap / r, WINE_PREFIX / r)


# What Wine does by itself for every program: keys it sets, and more that it only opens
WINE_SETS = r"(?i)software\\wine\b|\\TimeZoneInformation|\\Keyboard Layout\\Preload"
WINE_OPENS = WINE_SETS + r"|Control Panel\\(International|Desktop)$|Session Manager|Environment$|Control\\Nls|\\Time Zones|\\MUI Cache|\\Hardware Profiles\\Current"


def _wine_did(trace: str, folder: str) -> tuple[list[str], list[str]]:
    """-> what the program itself wrote to stderr, and what it and the processes it started did, a line each. Wine's services write a hundred times
    as much as the program, and one that does nothing has to be told from one that does."""
    said, did, seen, dlls, own, keys, asked = [], [], set(), [], {}, {}, {}
    plain = lambda t: t.replace("\\\\", "\\").removeprefix("\\??\\")
    def path(t):
        t = plain(t)
        return t[len(folder):] or "its folder" if t.lower().startswith(folder.lower()) else t
    def key(t):
        return re.sub(r"(?i)^\\Registry\\(Machine|User\\S-1-5-21-[\d-]+)", lambda m: "HKLM" if m[1].lower() == "machine" else "HKCU", t)
    def event(pid, text):
        text = (f"{own[pid]}: " if own[pid] else "") + text
        if text not in seen:
            seen.add(text)
            did.append(text)
    for l in trace.splitlines():
        m = re.match(r"([0-9a-f]{4}):([0-9a-f]{4}):(\w+):(\w+):(\S+) ?(.*)", l)
        if not m:
            said.append(l)
            continue
        pid, tid, kind, _, call, rest = m.groups()
        own = own or {pid: ""}                  # the first one is the program
        if pid not in own:
            continue
        text = re.findall(r'L"((?:[^"\\]|\\.)*)"', rest)
        if call == "NtCreateUserProcess" and text and not re.search(r"(?i)\\(wineboot|conhost|services)\.exe$", text[0]):
            if m := re.search(r'" pid ([0-9a-f]{4}) ', rest):
                own[m[1]] = text[0].rsplit("\\", 1)[-1]
            else:
                event(pid, "starts: " + plain(text[-1]))
        elif " at " in rest and rest.startswith("Loaded ") and text:
            dlls += [plain(text[0]).rsplit("\\", 1)[-1]] if rest.endswith("builtin") else []
            if rest.endswith("native"):
                event(pid, "loads " + path(text[0]))
        elif call in ("DeleteFileW", "RemoveDirectoryW") and text:
            event(pid, "deletes " + path(text[0]))
        elif call == "MoveFileWithProgressW" and len(text) > 1:
            event(pid, f"moves {path(text[0])} to {path(text[1])}")
        elif call == "NtCreateFile" and text:
            f, how = path(text[0]), re.search(r"access=([0-9a-f]+) .* options=([0-9a-f]+)", rest)
            system = re.search(r"(?i)^\w:\\windows\\|\\?unix\\|\\share\\wine\\|\.nls$|\.manifest$", f)
            if not how and "not found" in rest:
                verb = next((v for v in ("reads ", "writes ") if did and did[-1].endswith(v + f)), None)
                if verb:            # that one didn't work out
                    seen.discard(did.pop())
                    missing = re.search(r"\(c00000(34|3a)\)", rest)
                    if not (missing and f.lower().endswith(".dll")):
                        event(pid, f"looks for {f}: not there" if missing and verb == "reads " else f"fails to {verb.strip()[:-1]} {f}" + (": no such folder" if missing else ""))
            elif how and (writes := int(how[1], 16) & 0x50000006) or how and int(how[1], 16) & 0x80000001 and not system:
                event(pid, ("writes " if writes else "lists " if int(how[2], 16) & 1 else "reads ") + f)
        elif call in ("NtCreateKey", "NtOpenKeyEx", "NtOpenKey"):
            if rest.startswith("<- "):
                keys[pid, rest[3:]] = asked.pop(tid, "")
            elif text:
                parent = rest[1:].split(",")[0]
                asked[tid] = (keys.get((pid, parent), "?") + "\\" if parent != "(nil)" else "") + plain(text[0])
                if call == "NtCreateKey" and not re.search(WINE_OPENS, asked[tid]) and "\\" in key(asked[tid]):
                    event(pid, "opens or creates the registry key " + key(asked[tid]))
        elif call in ("NtSetValueKey", "NtDeleteValueKey", "NtDeleteKey"):
            at = keys.get((pid, rest[1:].split(",")[0].rstrip(")")), "?")
            if not re.search(WINE_SETS, at):
                event(pid, ("sets " if call == "NtSetValueKey" else "deletes ") + key(at) + (f"\\{plain(text[0])}" if text else "") + " in the registry")
    if not own:
        return said, ["(nothing was traced: it did not get as far as starting)"]
    if not any(re.search(r"(^|: )(writes|sets|deletes|moves|starts|opens or creates)[ :]", x) for x in did):
        did.append("It wrote no files, changed nothing in the registry and started no other program.")
    return said, did + (["loaded from Windows itself: " + ", ".join(dict.fromkeys(dlls))] if dlls else [])


def _run_wine(pid, p: Path, a: dict, work: Path) -> str:
    """Windows PE under Wine."""
    trace = bool(a.get("trace"))
    env = _wine_env(work, trace)
    with _wine(work) as new:
        note = "(created the Wine prefix: first run takes longer)\n" if new else ""
        exe = work / p.name
        shutil.copy(p, exe)
        _around(proj(pid), p, work)     # DLLs and config next to it, and what it reads
        args = [str(x) for x in (a.get("args") or [])]
        t = clamp(a.get("timeout"), 1, 120, 30)
        try:
            rc, o, e = run(["wine64", str(exe)] + args, timeout=t, cwd=str(work),
                           stdin=(a.get("stdin") or "").encode(), env=env, allow_fail=True)
        except ToolError as err:
            if not hasattr(err, "so_far"):
                raise
            rc, (o, e) = None, err.so_far
    said, did = _wine_did(e, "Z:" + str(work).replace("/", "\\") + "\\") if trace else (e.splitlines(), [])
    err_lines = [l for l in said if not re.search(r"XDG_RUNTIME_DIR|nodrv_CreateWindow|Make sure that your display|fixme:|elf_search_auxv", l)]
    res = [note + "runner: Wine (Windows PE; no display, so console programs only)" + (" + Wine trace" if trace else ""),
           _ended(rc, t), "--- stdout ---", o[-20000:] or "(empty)"]
    if err_lines:
        res += ["--- stderr ---", "\n".join(err_lines)[-25000:]]
    if trace:
        res += [f"--- what it did{' until then' if rc is None else ''} (from Wine's trace of the program and what it starts, in this order) ---",
                "\n".join(did[:300]) + (f"\n[{len(did) - 300} more]" if len(did) > 300 else "")]
    if rc == 5 or "page fault" in e:
        res.append("(the program crashed under Wine: an unsupported API, an anti-emulation check, or a real crash)")
    return "\n".join(res)


BOOT_TARGETS = {
    "aarch64": ("virt", "cortex-a57", "ttyAMA0"),
    "arm": ("virt", "cortex-a15", "ttyAMA0"),
    "mips": ("malta", "24Kf", "ttyS0"),
    "mipsel": ("malta", "24Kf", "ttyS0"),
    "x86_64": ("pc", "qemu64", "ttyS0"),
}


def _boot_kernel(pid, a, work):
    arch = a["system"]
    if arch not in BOOT_TARGETS:
        raise ToolError("system must be one of " + ", ".join(BOOT_TARGETS))
    if any(a.get(k) for k in ("args", "stdin", "sysroot", "trace")):
        raise ToolError("system boot accepts append for the kernel command line, no program arguments")
    machine, cpu, console = BOOT_TARGETS[arch]
    cmd = [f"qemu-system-{arch}", "-machine", machine, "-cpu", cpu, "-accel", "tcg",
           "-m", "512", "-smp", "1", "-nodefaults", "-display", "none", "-monitor", "none",
           "-serial", "stdio", "-nic", "none", "-no-reboot"]
    for key, option in (("path", "-kernel"), ("initrd", "-initrd"), ("disk", "-drive")):
        if key != "path" and not a.get(key):
            continue
        source = resolve(pid, a[key])
        if not source.is_file():
            raise ToolError(f"{key} must be a regular project file")
        # Keep user filenames out of QEMU's comma-separated option syntax.
        (work / key).symlink_to(source)
        cmd.extend([option, key if key != "disk" else "file=disk,format=raw,if=virtio,readonly=on"])
    cmd.extend(["-append", a.get("append") or f"console={console} panic=1"])
    timeout = clamp(a.get("timeout"), 1, 90, 30)

    def limit_log():
        resource.setrlimit(resource.RLIMIT_FSIZE, (4 << 20, 4 << 20))

    with (work / "console.log").open("w+b") as log:
        try:
            result = subprocess.run(cmd, cwd=work, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=timeout, preexec_fn=limit_log)
            if result.returncode:
                log.seek(max(0, log.tell() - 4000))
                raise ToolError(f"QEMU exit {result.returncode}\n" + log.read().decode("utf-8", "replace"))
            status = "exit 0"
        except subprocess.TimeoutExpired:
            status = f"stopped at {timeout}s limit"
        log.seek(max(0, log.tell() - 64000))
        serial = log.read().decode("utf-8", "replace")
    return f"QEMU {arch} {machine}: {status}. Check serial output for boot progress.\n{serial}"


SCRIPTS = {"sh": "sh", "dash": "sh", "ash": "sh", "bash": "bash", "python": "python3", "perl": "perl", "node": "node", "nodejs": "node"}


def _script(p: Path) -> str | None:
    """The program that runs a script: the one its first line names (#!), else known by the file's ending."""
    with open(p, "rb") as f:
        first = f.readline(300)
    if first.startswith(b"#!"):
        words = [w.rsplit("/", 1)[-1] for w in first[2:].decode("latin-1").split()]
        name = next((w for w in words if w != "env" and w[:1] != "-" and "=" not in w), "")
    else:
        name = {".sh": "sh", ".bash": "bash", ".py": "python", ".pl": "perl", ".js": "node", ".mjs": "node"}.get(p.suffix.lower(), "")
    return SCRIPTS.get(re.sub(r"[\d.]+$", "", name))


def _ended(rc, limit) -> str:
    return f"exit code: {rc}" if rc is not None else f"still running after {limit} s, so it was stopped: this is what it did until then (timeout: up to 120; a program that waits for input gets it from stdin)"


# ---- WebAssembly: node runs it. A function of a module takes numbers only, so a text is put into its memory first.

def _wasm(b: bytes) -> dict:
    """What a WebAssembly module takes, offers and starts with: {"imports", "exports", "data": [(address in its memory, place in the file, length)]}"""
    kinds = {0x7f: "i32", 0x7e: "i64", 0x7d: "f32", 0x7c: "f64", 0x7b: "v128", 0x70: "funcref", 0x6f: "externref"}
    at = 8

    def byte():
        nonlocal at
        at += 1
        return b[at - 1]

    def num(signed=False):
        r = s = 0
        while True:
            x = byte()
            r |= (x & 127) << s
            s += 7
            if x < 128:
                return r - (1 << s) if signed and x & 64 else r

    def name():
        nonlocal at
        n = num()
        at += n
        return b[at - n:at].decode("utf-8", "replace")
    listed = lambda f: [f() for _ in range(num())]

    def limits():
        flag = byte()
        return {"initial": num(), **({"maximum": num()} if flag & 1 else {})}

    def func():
        byte()
        return listed(lambda: kinds.get(byte(), "?")), listed(lambda: kinds.get(byte(), "?"))

    def imported():
        x = {"module": name(), "name": name(), "kind": byte()}
        if x["kind"] == 0:
            x["type"] = types[num()]
            funcs.append(x["type"])
        elif x["kind"] == 1:
            byte()
            x["limits"] = limits()
        elif x["kind"] == 2:
            x["limits"] = limits()
        else:
            x["value"], x["mutable"] = kinds.get(byte(), "i32"), bool(byte())
        return x

    def segment():
        nonlocal at
        flag, where = num(), None
        if flag == 2:
            num()
        if flag != 1:
            if byte() == 0x41:          # i32.const
                where = num(True) & 0xffffffff
            while byte() != 0x0b:       # the end of the expression
                pass
        n = num()
        at += n
        return where, at - n, n
    types, funcs, r = [], [], {"imports": [], "exports": {}, "data": []}
    try:
        while at < len(b):
            kind, size = byte(), num()
            end = at + size
            if kind == 1:
                types = listed(func)
            elif kind == 2:
                r["imports"] = listed(imported)
            elif kind == 3:
                funcs += [types[i] for i in listed(num)]
            elif kind == 7:
                for n, k, i in listed(lambda: (name(), byte(), num())):
                    r["exports"][n] = funcs[i] if k == 0 else ("table", "memory", "global")[k - 1]
            elif kind == 11:
                r["data"] = listed(segment)
            at = end
    except (IndexError, TypeError):
        pass            # damaged or newer than this: what was read until here
    return r


def _wasm_data(b: bytes) -> str:
    """The data a module starts with as bytes: its decompiler shows them as text with escapes"""
    L = [f"//   {'(placed by the code)' if where is None else f'0x{where:x}'}, file offset 0x{at:x} ({n} bytes): {b[at:at + min(n, 64)].hex(' ')}" + ("  (the first 64)" if n > 64 else "")
         for where, at, n in _wasm(b)["data"][:40] if n]
    return "\n// ---- the data it starts with: address in its memory, place in the file, bytes ----\n" + "\n".join(L) if L else ""


WASM_RUN = r'''
import fs from "node:fs";
const C = JSON.parse(process.argv[2]), mod = await WebAssembly.compile(fs.readFileSync(C.file)), lib = {};
let memory = null, room = 0, end = 0;
const all = () => new Uint8Array(memory.buffer), hex = (b) => Buffer.from(b).toString("hex").replace(/(..)(?=.)/g, "$1 ");
function text(at, n) {                                  // readable text at an address, up to its 0 or n bytes long
  at = Number(at); if (!memory || !(at > 0 && at < memory.buffer.byteLength)) return null;
  const m = all(), to = n === undefined ? m.indexOf(0, at) : at + Number(n);
  if (to - at < 2 || to - at > 4000 || to > m.length) return null;
  try { const t = new TextDecoder("utf-8", { fatal: true }).decode(m.slice(at, to)); return /^[^\p{Cc}]+$/u.test(t.replace(/[\t\r\n]/g, "")) ? JSON.stringify(t) : null; } catch { return null; }
}
const shown = (v, next) => { const t = next === undefined ? null : text(v, next); return String(v) + (t ? " " + t : ""); };
for (const x of C.imports) {
  const zero = (t) => t === "i64" ? 0n : 0, box = lib[x.module] ??= {};
  if (x.kind === 0) box[x.name] = (...a) => {
    console.log("  it calls " + x.module + "." + x.name + "(" + a.map((v, i) => shown(v, a[i + 1]) + (a.length === 1 && text(v) ? " " + text(v) : "")).join(", ") + ")" + (x.type[1].length ? ", which returns 0 here" : ""));
    return x.type[1].length > 1 ? x.type[1].map(zero) : x.type[1].length ? zero(x.type[1][0]) : undefined;
  };
  else if (x.kind === 1) box[x.name] = new WebAssembly.Table({ element: "anyfunc", ...x.limits });
  else if (x.kind === 2) box[x.name] = memory = new WebAssembly.Memory(x.limits);
  else box[x.name] = new WebAssembly.Global({ value: x.value, mutable: x.mutable }, zero(x.value));
}
let wasi = null;
if (C.wasi) { const { WASI } = await import("node:wasi"); wasi = new WASI({ version: "preview1", args: [C.name, ...(C.program ? C.args : [])], env: {}, preopens: {} }); Object.assign(lib, wasi.getImportObject()); }
const it = await WebAssembly.instantiate(mod, lib);
memory = Object.values(it.exports).find((x) => x instanceof WebAssembly.Memory) ?? memory;
if (C.program) process.exit(wasi.start(it) ?? 0);
if (wasi && it.exports._initialize) wasi.initialize(it);
function put(b) {                                       // into a new page at the end, which nothing of the module uses
  if (!memory) throw new Error("it has no memory to put a text in: give numbers");
  if (room + b.length + 1 > end) { const pages = Math.ceil((b.length + 1) / 65536); try { room = memory.grow(pages) * 65536; } catch { throw new Error("its memory cannot grow, so there is no room for a text: give numbers"); } end = room + pages * 65536; }
  all().set(b, room); const at = room; room += (b.length + 16) & ~15; return at;
}
for (const { name, params, args } of C.calls) {
  const isNumber = (a) => /^[-+]?(0x[0-9a-f]+|\d+(\.\d+)?(e[-+]?\d+)?)$/i.test(a), bytes = (a) => a.startsWith("hex:") ? Buffer.from(a.slice(4).replace(/\s/g, ""), "hex") : Buffer.from(a.replace(/^text:/, ""));
  const texts = args.filter((a) => !isNumber(a)).length, n = params.length;
  const how = args.length === n ? [false, false] : args.length + texts === n ? [false, true] : 2 * args.length === n ? [true, true] : null;     // are numbers texts too?  does a text's length follow it?
  if (!how) { console.log(name + " takes " + n + " value(s) (" + params.join(", ") + "), and these are " + args.length + ": a text counts as one (its address) or two (address and length)"); process.exitCode = 1; break; }
  const given = [], said = [];
  for (const a of args) {
    if (isNumber(a) && !how[0]) { given.push(a); said.push(a); continue; }
    const b = bytes(a), at = put(b); given.push(at); if (how[1]) given.push(b.length);
    said.push((a.startsWith("hex:") ? a : JSON.stringify(b.toString())) + " at 0x" + at.toString(16) + (how[1] ? ", " + b.length : ""));
  }
  const before = memory && memory.buffer.byteLength <= 1 << 26 ? all().slice() : null;
  const values = given.map((v, i) => params[i] === "i64" ? BigInt(v) : Number(v));
  let r; try { r = it.exports[name](...values); } catch (e) { console.log(name + "(" + said.join(", ") + ") stopped: " + e.message + "\n" + String(e.stack).split("\n").filter((x) => x.includes("wasm")).slice(0, 6).join("\n")); process.exitCode = 1; break; }
  const t = typeof r === "number" ? text(r) : null;
  console.log(name + "(" + said.join(", ") + ") -> " + (r === undefined ? "nothing" : String(r)) + (typeof r === "number" && r > 255 ? " = 0x" + r.toString(16) : "") + (t ? ", where its memory says " + t : ""));
  if (before) {                                         // what it left in its memory
    const m = all(), spots = []; for (let i = 0; i < before.length && spots.length < 9; i++) if (m[i] !== before[i]) { const s = spots.at(-1); if (s && i - s[1] < 16) s[1] = i; else spots.push([i, i]); }
    for (const [a, b] of spots.slice(0, 8)) console.log("  changed in its memory: 0x" + a.toString(16) + " (" + (b - a + 1) + " bytes): " + hex(m.slice(a, Math.min(b + 1, a + 64))) + (text(a, b - a + 1) ? "  " + text(a, b - a + 1) : ""));
    if (spots.length > 8) console.log("  [and more]");
  }
}
'''


def _run_wasm(p: Path, a: dict, work: Path) -> str:
    b, args = p.read_bytes(), [str(x) for x in (a.get("args") or [])]
    m = _wasm(b)
    funcs = {n: t for n, t in m["exports"].items() if isinstance(t, tuple)}
    wasi = any(x["module"].startswith("wasi_") for x in m["imports"])
    program = wasi and "_start" in funcs
    if not args and not program:
        sig = lambda n, t: f"  {n}({', '.join(t[0])})" + (f" -> {', '.join(t[1])}" if t[1] else "")
        return "\n".join(["WebAssembly module. It exports:"] + [sig(n, t) for n, t in list(funcs.items())[:80]] + [f"  {n}: {t}" for n, t in m["exports"].items() if n not in funcs]
                         + (["It takes from outside: " + ", ".join(f"{x['module']}.{x['name']}" for x in m["imports"][:60])] if m["imports"] else [])
                         + ['To call a function, give it in args: ["check", "some text"]. A text is put into its memory and passed as its address, or as address and length if the function takes two values for it. '
                            '"hex:00ff10" are bytes, "text:123" is a number as text. Several calls in a row, on the same memory: ["init", ";", "check", "abc"].'])
    calls, part = [], []
    for x in [] if program else args + [";"]:
        if x != ";":
            part.append(x)
        elif part:
            if part[0] not in funcs:
                raise ToolError(f"it exports no function '{part[0]}'. It has: {', '.join(list(funcs)[:60]) or 'none'}")
            calls.append({"name": part[0], "params": funcs[part[0]][0], "args": part[1:]})
            part = []
    (work / "run.mjs").write_text(WASM_RUN)
    job = {"file": str(p), "name": p.name, "wasi": wasi, "program": program, "args": args, "calls": calls, "imports": [x for x in m["imports"] if not x["module"].startswith("wasi_")]}
    t = clamp(a.get("timeout"), 1, 120, 20)
    try:
        rc, o, e = run(["node", "--no-warnings", str(work / "run.mjs"), json.dumps(job)], timeout=t, cwd=str(work), stdin=(a.get("stdin") or "").encode(), env={"PATH": "/usr/bin:/bin", "HOME": str(work)}, allow_fail=True)
    except ToolError as err:
        if not hasattr(err, "so_far"):
            raise
        rc, (o, e) = None, err.so_far
    return "\n".join(["runner: node (WebAssembly)", _ended(rc, t), "--- stdout ---", o[-20000:] or "(empty)"] + (["--- stderr ---", e[-6000:]] if e.strip() else []))


def t_run(pid, a, out, work):
    if a.get("system"):
        return _boot_kernel(pid, a, work)
    if any(a.get(k) for k in ("append", "initrd", "disk")):
        raise ToolError("boot options require system")
    p = resolve(pid, a["path"])
    ft = filetype(p)
    managed = script = None
    if "Mono/.Net assembly" in ft:
        managed = "dotnet"
    elif p.suffix.lower() == ".jar" or "Java archive" in ft:
        managed = "java"
    elif "PE32" in ft and "MS Windows" in ft:
        return _run_wine(pid, p, a, work)
    elif "WebAssembly" in ft:
        return _run_wasm(p, a, work)
    elif "ELF" not in ft:
        script = _script(p)
        if not script:
            raise ToolError(f"can run ELF executables, scripts (sh, bash, Python, Perl, Node), Windows PE (Wine), WebAssembly, .NET assemblies and .jar files; this is: {ft}")
    q = None if managed or script else runner_for(ft)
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
    _around(proj(pid), p, work)
    args = [str(x) for x in (a.get("args") or [])]
    t = clamp(a.get("timeout"), 1, 120, 20)
    trace = bool(a.get("trace"))
    sysroot = str(resolve(pid, a["sysroot"])) if a.get("sysroot") else None
    if q:
        cmd = [q] + (["-L", sysroot] if sysroot else []) + (["-strace"] if trace else []) + [str(exe)] + args
    else:
        launch = [script, str(p)] if script else {"dotnet": ["dotnet", str(exe)], "java": ["java", "-jar", str(exe)]}.get(managed, [str(exe)])
        cmd = (["strace", "-f", "-s", "200", "-o", str(work / ".strace")] if trace else []) + launch + args
    stdin = (a.get("stdin") or "").encode()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work)}
    if script:      # started where it lies, so it finds the files beside it; it can't write there
        env.update({"PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "PYTHONDONTWRITEBYTECODE": "1"})
    if managed == "dotnet":
        env.update({"DOTNET_ROOT": "/usr/lib/dotnet", "DOTNET_ROLL_FORWARD": "Major", "DOTNET_NOLOGO": "1",
                    "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_CLI_HOME": str(work)})
    if managed == "java":
        env["JAVA_TOOL_OPTIONS"] = "-Djava.io.tmpdir=/tmp"
    try:
        rc, o, e = run(cmd, timeout=t, cwd=str(work), stdin=stdin, env=env, allow_fail=True)
    except ToolError as err:
        if not hasattr(err, "so_far"):
            return f"{err}"
        rc, (o, e) = None, err.so_far
    res = [f"runner: {managed or script or q or 'native'}{' + syscall trace' if trace else ''}", _ended(rc, t),
           "--- stdout ---", o[-20000:] or "(empty)"]
    if e.strip():
        res += ["--- stderr ---", e[-20000:]]
    tf = work / ".strace"
    if tf.exists():
        res += ["--- strace ---", tf.read_text(errors="replace")[-30000:]]
    return "\n".join(res)


# ---- gdb: a script inside gdb starts the program, stops it at its first instruction and then gives the model's commands one by one, so
# x86-64 programs and those of other processors (under qemu) behave the same, and every command stands right above what it printed.

GDB_BLOCKED = ("shell", "!", "pipe", "|", "python", "source", "dump", "restore", "target", "attach", "file ",
               "exec-file", "symbol-file", "add-symbol-file", "remote")
GDB_BEFORE = re.compile(r"(un)?set\s+(args|env\w*|cwd|exec-wrapper|startup-with-shell|disable-randomization)\b|cd\b")      # has to come before the start
GDB_READS = re.compile(r"(x|disas\w*|info\s+(files|functions|symbol|line|variables|types|address|target)|p|print|output|echo|printf|l|list|ptype|whatis|set|show|q|quit)\b")
GDB_DRIVER = r'''
import gdb, json, os, re, signal, socket, subprocess, threading, time
C = json.load(open(os.environ["GDB_JOB"]))
bias, pid, untouched, running, late = 0, 0, True, False, False
MOVES = re.compile(r"(c|cont|continue|fg|fin|finish|u|until|adv|advance|j|jump|signal|r|run|start)\b")


def out(text):
    """A line of its own, whatever the program or gdb printed last"""
    gdb.flush()
    with open(C["log"], "rb") as f:
        n = f.seek(0, 2)
        f.seek(max(0, n - 1))
        gdb.write(("\n" if n and f.read(1) != b"\n" else "") + text + "\n")
    gdb.flush()


def in_file(address):
    """-> the offset from $base, for an address as r2 or Ghidra shows it, where nothing is loaded while the program runs"""
    return next((x for x in (int(address, 16), int(address, 16) - 0x100000) if bias and 0 < x < C["size"]), None)


def do(command, quiet=False):
    try:
        text = gdb.execute(command, to_string=quiet)
        gdb.flush()
        return text or True
    except (gdb.error, KeyboardInterrupt) as e:
        if not quiet:
            m = re.search(r"Cannot access memory at address (0x[0-9a-f]+)", str(e))
            at = in_file(m[1]) if m else None
            out(str(e) + (f" (the program was loaded at $base: write $base+{at:#x})" if at else ""))
    return None


def listening(port, p):
    """Never by connecting: qemu takes exactly one debugger, and a try would be that one."""
    while p.poll() is None:
        if any(f":{port:04X} " in x and x.split()[3] == "0A" for x in open("/proc/net/tcp").read().splitlines()[1:]):
            return True
        time.sleep(0.02)


def begin(typed):
    """Start the program with these arguments, stopped at its first instruction, and find out where it was loaded"""
    global bias, pid, untouched
    if gdb.selected_inferior().pid:
        do("kill", True)
    again = []
    for b in gdb.breakpoints() if bias else ():       # started before: this time it is loaded somewhere else, and they go with it
        if b.type == gdb.BP_BREAKPOINT and (b.location or "").startswith("*"):
            again.append((b.location, b.temporary, b.enabled, b.condition, b.commands))
            b.delete()
    if C["qemu"]:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = dict(x.split("=", 1) for x in gdb.execute("show environment", to_string=True).splitlines() if "=" in x)
        p = subprocess.Popen(["/bin/sh", "-c", f"exec {C['qemu'].replace('PORT', str(port), 1)} {typed}"], env=env, stdin=subprocess.DEVNULL)
        ok = listening(port, p) and do(f"target remote 127.0.0.1:{port}")
    else:
        ok = do("starti " + typed)
    if not ok or not gdb.selected_inferior().pid:
        return out("[the program could not be started]")
    untouched, pid = True, p.pid if C["qemu"] else gdb.selected_inferior().pid
    entry = re.search(r"AT_ENTRY.*?(0x[0-9a-f]+|\d+)\s*$", do("info auxv", True) or "", re.M)
    bias = int(entry[1], 0) - C["entry"] if entry else 0
    do(f"set $base = {bias}", True)
    out(f"[started, stopped at its first instruction. $base = {bias:#x}: " + ("where it was loaded]" if bias else "it has fixed addresses, use them as they are]"))
    for where, temporary, enabled, condition, commands in again:
        b = gdb.Breakpoint(where, temporary=temporary)
        b.enabled, b.condition = enabled, condition
        if commands:
            b.commands = commands
    return True


def moves(event):
    global untouched, running
    untouched, running = False, True


def stopped(event):
    global running
    running = False
    if getattr(event, "exit_code", 0) > 7:       # gdb shows it in octal
        out(f"[exit code {event.exit_code} in decimal]")


def interrupt():
    global late
    late = True
    if command.startswith("while"):         # a loop of steps: gdb itself has to stop it
        return os.kill(os.getpid(), signal.SIGINT)
    for _ in range(99):
        if running:             # qemu only hands on signals that would dump core, any other ends it
            return os.kill(pid, signal.SIGTRAP if C["qemu"] else signal.SIGINT)
        time.sleep(0.02)


gdb.events.cont.connect(moves)
gdb.events.stop.connect(stopped)
gdb.events.exited.connect(stopped)
do("set breakpoint pending on")
do("unset environment GDB_JOB")
if C["sysroot"]:
    do("set sysroot " + C["sysroot"])
steps, command = C["steps"], ""
for command in C["before"]:
    out("(gdb) " + command)
    do(command)
if C["live"] and not begin(C["typed"]):
    steps = []
timer = threading.Timer(C["seconds"], interrupt)
timer.daemon = True
timer.start()
for command, how, typed in steps:
    out("(gdb) " + command.replace("\n", "\n> "))
    if command in ("q", "quit"):
        break
    was = late
    if late and MOVES.match(command):
        out(f"[not done: the {C['seconds']} s for this call are over]")
    elif not how:
        m = re.match(r"(b|br|break|tb|tbreak)\s+(?:(main)|\*\s*\(?(0x[0-9a-fA-F]+)\)?)(\s.*)?$", command)
        at = in_file(m[3]) if m and m[3] else None
        if m and m[2] and not do("info address main", True):
            out('Function "main" not defined: the program has no symbols. Use addresses from r2 or decompile, or start, which stops at its entry point.')
        elif at:
            out(f"[the program was loaded at $base, so this is $base+{at:#x}]")
            do(f"{m[1]} *($base+{at:#x}){m[4] or ''}")
        else:
            do(command)
    elif (untouched and typed == C["typed"]) or begin(typed):
        at_main = how == "start" and do("info address main", True)
        if how == "starti" or how == "start" and not at_main and int(gdb.parse_and_eval("$pc")) == C["entry"] + bias:
            out("[it is there]" if how == "starti" else "[it is at its entry point already, and has no symbols that say where main is]")
        else:
            if how == "start":
                do("tbreak main" if at_main else f"tbreak *{C['entry'] + bias}", True)
            do("continue")
    if late and not was:
        out(f"[it was still running after {C['seconds']} s, so it was interrupted here]")
gdb.flush()
if gdb.selected_inferior().pid:
    do("kill", True)
'''


def _gdb_steps(cmds, a: dict) -> tuple[list[str], list[list]]:
    """The model's commands -> those that have to come before the start, and the others as [command, how it starts the program, with which
    arguments]. Arguments are what 'run …' or 'set args …' say, or args; a redirection after run comes on top of them."""
    lines = [x.strip() for c in ([cmds] if isinstance(cmds, str) else cmds) for x in str(c).splitlines() if x.strip()]
    whole, depth = [], 0        # commands … end, while … end and so on are one command
    for x in lines:
        if x.startswith(GDB_BLOCKED):
            raise ToolError(f"gdb command not allowed: {x}")
        if depth:
            whole[-1] += "\n" + x
        else:
            whole.append(x)
        word = x.split()[0]
        depth += (word in ("commands", "if", "while", "define", "document")) - (word == "end" and depth > 0)
    typed, before, steps = shlex.join(str(x) for x in a.get("args") or []), [], []
    for c in whole:
        if m := re.fullmatch(r"set\s+args\b\s*(.*)", c):
            typed = m[1]
        m = re.fullmatch(r"(run|r|starti|start)(?:\s+(.*))?", c)
        if m and m[2]:
            typed = f"{typed} {m[2]}".strip() if re.match(r"\d?[<>]", m[2]) else m[2]
        if GDB_BEFORE.match(c) and not any(how for _, how, _ in steps):
            before.append(c)
        else:
            steps.append([c, m and m[1], typed])
    if a.get("stdin"):
        for s in steps:
            if "<" not in re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.", "", s[2]):
                s[2] = f"{s[2]} < .gdb/input".strip()
    return before, steps


def t_gdb(pid, a, out, work):
    p = resolve(pid, a["path"])
    ft = filetype(p)
    if "ELF" not in ft:
        raise ToolError(f"gdb debugs ELF executables; this is: {ft}")
    q = runner_for(ft)
    before, steps = _gdb_steps(a.get("commands") or [], a)
    if not steps:
        raise ToolError("give the gdb commands to run, e.g. ['break *($base+0x12ee)', 'run', 'info registers']")
    head = p.open("rb").read(64)
    wide, order = head[4] == 2, "little" if head[5] == 1 else "big"
    exe, own = work / p.name, work / ".gdb"
    shutil.copy(p, exe)
    exe.chmod(0o755)
    own.mkdir()
    (own / "input").write_text(a.get("stdin") or "")
    _around(proj(pid), p, work)
    t = clamp(a.get("timeout"), 1, 180, 60)
    sysroot = str(resolve(pid, a["sysroot"])) if a.get("sysroot") and q else None
    job = {"log": str(own / "log"), "steps": steps, "before": before, "seconds": t, "size": p.stat().st_size, "sysroot": sysroot,
           "typed": next((typed for _, how, typed in steps if how), steps[-1][2]),
           "live": any(how or "$" in c or not GDB_READS.match(c) for c, how, _ in steps),        # only looking at the file needs no running program
           "entry": int.from_bytes(head[24:32] if wide else head[24:28], order),
           "qemu": q and shlex.join([q, "-g", "PORT", *(["-L", sysroot] if sysroot else []), str(exe)])}
    (own / "job.json").write_text(json.dumps(job))
    (own / "driver.py").write_text(GDB_DRIVER)
    with open(own / "log", "ab") as log:         # gdb and the program write to one file, so everything stands where it happened
        g = subprocess.Popen(["gdb-multiarch", "-batch", "-nx", "-x", str(own / "driver.py"), str(exe)], cwd=str(work), stdin=subprocess.DEVNULL,
                             stdout=log, stderr=log, env={"PATH": "/usr/bin:/bin", "HOME": str(work), "GDB_JOB": str(own / "job.json")}, start_new_session=True)
        end, why = time.time() + t + 5, ""
        try:
            while g.poll() is None and not why:
                time.sleep(0.05)
                why = f"stopped after {t} s" if time.time() > end else "stopped: more than 64 MB of output" if os.fstat(log.fileno()).st_size > 64 << 20 else ""
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(g.pid, 9)
            g.wait()
    text = (own / "log").read_text(errors="replace")
    if len(text) > 40000:
        text = text[:10000] + f"\n[{len(text) - 40000} characters left out]\n" + text[-30000:]
    text = re.sub(r"(?m)^(qemu-.*Terminated via GDBstub|warning: Error disabling address space randomization.*|\[Thread debugging using .*|Using host libthread_db .*|\n?Program stopped\.\n0x.*)\n|^0x.*\n(?=\[started, )", "", text)
    if q and not sysroot and "Could not open '/lib" in text:
        text += "\n[it needs the libraries of its own system: give sysroot=<the folder with its extracted root filesystem>]"
    return f"[{ft.split(',')[1].strip()}" + (f", run by {q}" if q else "") + "]\n" + text + (f"\n[{why}]" if why else "")


# ---------------------------------------------------------------- managed code: Java/Android, .NET

MANAGED_CACHE = STATE / "managed"
# Library packages hidden from the class list (still searchable and readable).
LIB_PREFIXES = ("android/", "androidx/", "kotlin/", "kotlinx/", "com/google/", "java/", "javax/",
                "org/intellij/", "org/jetbrains/", "okhttp3/", "okio/", "retrofit2/", "dagger/",
                "System/", "Microsoft/", "Newtonsoft/", "node_modules/")
PYC_MAGIC_TAIL = b"\r\n"
SRC_SUFFIXES = (".java", ".cs", ".py", ".pyasm", ".js", ".dcmp", ".wat")
PYCDC = "/opt/pycdc/pycdc"
PYCDAS = "/opt/pycdc/pycdas"


def _is_pyc(p: Path, head: bytes) -> bool:
    return p.suffix.lower() == ".pyc" or (len(head) >= 4 and head[2:4] == PYC_MAGIC_TAIL and head[0] > 0 and head[1] in (0x0c, 0x0d))


def _managed_kind(p: Path) -> str | None:
    if p.is_dir():
        return "tree"
    ft = filetype(p).lower()
    with open(p, "rb") as fh:
        head = fh.read(4)
    if head == b"\0asm":
        return "wasm"
    if _is_pyc(p, head) or "python" in ft and "byte-compiled" in ft:
        return "python"
    if p.suffix.lower() in (".js", ".mjs", ".cjs", ".jsx"):
        return "js"
    if "mono/.net assembly" in ft or ".net" in ft and "pe32" in ft:
        return "dotnet"
    if head[:4] == b"dex\n" or head == b"\xca\xfe\xba\xbe" and "compiled java class" in ft:
        return "java"
    if head[:2] == b"PK" and p.suffix.lower() in (".apk", ".jar", ".aar", ".xapk", ".apks", ".war", ".zip"):
        return "java"
    if "compiled java class" in ft or "dalvik dex" in ft or "android package" in ft or "java archive" in ft:
        return "java"
    return None


def _pyc_one(f: Path, to: Path) -> str:
    """pycdc source; if it fails or is partial, also pycdas disassembly. Returns a status word."""
    to.parent.mkdir(parents=True, exist_ok=True)
    rc, o, e = run([PYCDC, str(f)], timeout=60, allow_fail=True)
    bad = rc != 0 or not o.strip() or "Unsupported" in e or "Unsupported" in o or "Error" in e
    if o.strip():
        to.with_suffix(".py").write_text(o + (f"\n# [pycdc warnings]\n# " + e.strip().replace("\n", "\n# ") if e.strip() else ""))
    if bad:
        rc2, o2, e2 = run([PYCDAS, str(f)], timeout=60, allow_fail=True)
        if o2.strip():
            to.with_suffix(".pyasm").write_text(o2)
        return "partial" if o.strip() else "disasm"
    return "ok"


def _js_one(f: Path, to: Path):
    import jsbeautifier
    to.parent.mkdir(parents=True, exist_ok=True)
    src = f.read_text(errors="replace")
    if len(src) > 8 << 20:
        to.write_text(src)
        return
    opts = jsbeautifier.default_options()
    opts.indent_size = 2
    to.write_text(jsbeautifier.beautify(src, opts))


def _wasm_one(f: Path, to: Path):
    to.parent.mkdir(parents=True, exist_ok=True)
    rc, o, e = run(["wasm-decompile", str(f), "-o", str(to.with_suffix(".dcmp"))], timeout=300, allow_fail=True)
    run(["wasm2wat", "--generate-names", str(f), "-o", str(to.with_suffix(".wat"))], timeout=300, allow_fail=True)
    if not to.with_suffix(".dcmp").exists() and not to.with_suffix(".wat").exists():
        raise ToolError("wabt could not read this WebAssembly module: " + (o + e)[-1500:])


def _bytecode_decompile(kind: str, p: Path, dest: Path) -> str:
    """Python bytecode, JavaScript and WebAssembly (one file or a whole extracted folder)."""
    stats = {}
    if kind == "tree":
        items = []
        for f in sorted(p.rglob("*")):
            if not f.is_file() or f.stat().st_size > 64 << 20:
                continue
            with open(f, "rb") as fh:
                h = fh.read(4)
            k = "wasm" if h == b"\0asm" else "python" if _is_pyc(f, h) else "js" if f.suffix.lower() in (".js", ".mjs", ".cjs") else None
            if k:
                items.append((k, f, f.relative_to(p)))
        if not items:
            raise ToolError("no .pyc, .js or .wasm files in that folder")
        items = items[:3000]
    else:
        items = [(kind, p, Path(p.name))]
    for k, f, r in items:
        to = dest / "sources" / r
        try:
            if k == "python":
                st = _pyc_one(f, to)
            elif k == "js":
                _js_one(f, to)
                st = "ok"
            else:
                _wasm_one(f, to)
                st = "ok"
        except ToolError:
            if kind != "tree":
                raise
            st = "failed"
        stats[f"{k} {st}"] = stats.get(f"{k} {st}", 0) + 1
    return ", ".join(f"{v} {k}" for k, v in sorted(stats.items()))


def _managed_decompile(p: Path) -> tuple[str, Path, str]:
    kind = _managed_kind(p)
    if not kind:
        raise ToolError(f"not a managed/bytecode file ({filetype(p)}): this handles Java/Android, .NET, Python "
                        ".pyc, JavaScript, WebAssembly, or a folder of those. For native code use decompile.")
    if kind in ("tree", "python", "js", "wasm"):
        key = hashlib.sha256((sha256(p) if p.is_file() else
                              "|".join(f"{f.relative_to(p)}:{f.stat().st_size}:{f.stat().st_mtime_ns}" for f in sorted(p.rglob("*")) if f.is_file())
                              ).encode()).hexdigest()[:24]
        dest = MANAGED_CACHE / f"{key}-{kind}"
        note = ""
        if not (dest / ".done").exists():
            shutil.rmtree(dest, ignore_errors=True)
            dest.mkdir(parents=True)
            summary = _bytecode_decompile(kind, p, dest)
            (dest / ".done").write_text(summary)
            note = (f"(decompiled: {summary}; pycdc for Python, jsbeautifier for JavaScript, wabt for WebAssembly; "
                    "where Python decompiling failed there is a .pyasm disassembly next to it)\n")
        return kind, dest, note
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
        if f.suffix in SRC_SUFFIXES and f.is_file():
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
        norm = lambda x: re.sub(r"\.(java|cs|py|pyasm|js|dcmp|wat|pyc)$", "", x.strip().lower().removeprefix("sources/")).replace(".", "/")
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
        return note + "\n".join(parts) + extra + (_wasm_data(p.read_bytes()) if kind == "wasm" else "")
    import sys as _sys
    std = set(getattr(_sys, "stdlib_module_names", ())) | {"pyimod01_archive", "pyimod02_importers",
                                                          "pyimod03_ctypes", "pyimod04_pywin32", "pyiboot01_bootstrap"}

    def is_lib(r):
        if r.startswith(LIB_PREFIXES) or "/node_modules/" in r:
            return True
        parts = r.split("/")
        if kind in ("tree", "python"):
            if parts[-1].startswith(("pyi_rth_", "pyiboot", "pyimod")):
                return True
            pyz = [i for i, x in enumerate(parts) if x.endswith(".pyz_extracted")]
            if pyz and len(parts) > pyz[0] + 1:
                top = parts[pyz[0] + 1].split(".")[0]
                return top in std or top.startswith("_")
        return False
    app = [(r, f) for r, f in files if not is_lib(r)]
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
    if kind == "wasm":
        small = next((f for _, f in app if f.suffix == ".dcmp" and f.stat().st_size <= 12000), None)
        return head + "\n".join(lines) + (f"\n\n// ==== {small.name} ====\n{small.read_text(errors='replace')}" if small else "") + _wasm_data(p.read_bytes()) + \
            "\n\nCall again with class=<name> to read " + ("the other one" if small else "one") + ", or grep=<regex> to search both. run calls its functions."
    return head + "\n".join(lines) + ("\n[list truncated at 600]" if len(app) > 600 else "") + \
        "\nCall again with class=<name or path> to read one, or grep=<regex> to search all sources."


# ---------------------------------------------------------------- FLARE: capa, FLOSS, GoReSym, demangle

FLARE = Path("/opt/flare")
FLARE_CACHE = STATE / "flare"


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
import json, os, sys, time
from playwright.sync_api import sync_playwright
a = json.loads(open(sys.argv[1]).read())
LAYOUT = '''() => {
  const W = document.documentElement.clientWidth, name = (e) => e.tagName.toLowerCase() + (e.id ? '#' + e.id :
    typeof e.className === 'string' && e.className.trim() ? '.' + e.className.trim().split(/\\s+/)[0] : '');
  const seen = (e) => { const r = e.getBoundingClientRect(), s = getComputedStyle(e); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' ? r : null; };
  const out = {width: W, full: Math.max(document.documentElement.scrollWidth, document.body ? document.body.scrollWidth : 0), wide: [], small: [],
    meta: !!document.querySelector('meta[name=viewport]')};
  if (out.full > W + 1) for (const e of document.querySelectorAll('body *')) {
    const r = seen(e); if (r && r.right > W + 1 && out.wide.length < 4 && !out.wide.some((x) => x[2].contains(e))) out.wide.push([name(e), Math.round(r.right), e]);
  }
  out.wide = out.wide.map((x) => x.slice(0, 2));
  if (W < 600) for (const e of document.querySelectorAll('button, a[href], input, select, [role=button]')) {
    const r = seen(e); if (r && (r.height < 24 || r.width < 24) && out.small.length < 4) out.small.push([name(e), Math.round(r.width), Math.round(r.height)]);
  }
  return out;
}'''
SIZES = {"desktop": {"viewport": {"width": 1280, "height": 800}},
         "phone": {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True}}
own = tuple(a["own"]) + ("data:", "blob:", "about:")

def visit(b, size):
    res = {"size": size, "console": [], "errors": [], "blocked": [], "dialogs": [], "downloads": []}
    c, saved = b.new_context(**SIZES[size]), []
    def route(r):
        if r.request.url.startswith(own):
            r.continue_()
        else:
            res["blocked"].append(r.request.url[:200])
            r.abort()
    def dialog(d):
        res["dialogs"].append(f"{d.type}: {d.message}"[:300])
        d.accept()
    c.route("**/*", route)
    pg = c.new_page()
    pg.on("console", lambda m: res["console"].append(f"[{m.type}] {m.text}"[:500]))
    pg.on("pageerror", lambda e: res["errors"].append(str(e)[:800]))
    pg.on("dialog", dialog)
    pg.on("download", lambda d: saved.append(d))
    pg.set_default_timeout(a["wait"] * 1000 + 5000)
    t0 = time.time()
    pg.goto(a["url"], wait_until="load")
    if a.get("upload"):
        pg.set_input_files(a.get("selector") or "input[type=file]", a["upload"])
    pg.wait_for_timeout(a["wait"] * 1000)
    if a.get("script"):
        try:
            v = pg.evaluate("async () => { return await (async () => { " + a["script"] + " })(); }")
            res["script_result"] = json.dumps(v)[:6000] if v is not None else "undefined"
        except Exception as e:
            res["script_error"] = str(e)[:1500]
        pg.wait_for_timeout(300)
    for d in saved[:5]:
        try:
            f = d.path()
            res["downloads"].append(f"{d.suggested_filename} ({os.path.getsize(f)} bytes) starts with {open(f, 'rb').read(120)!r}")
        except Exception as e:
            res["downloads"].append(f"{d.suggested_filename}: {str(e)[:200]}")
    res["title"] = pg.title()
    res["text"] = pg.evaluate("() => document.body ? document.body.innerText : ''")
    res["layout"] = pg.evaluate(LAYOUT)
    try:
        pg.screenshot(path=f"{a['shot']}-{size}.png", animations="disabled", timeout=8000)
    except Exception as e:
        res["no_picture"] = str(e)[:200]
    res["seconds"] = round(time.time() - t0, 1)
    c.close()
    return res

with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"])
    done = [visit(b, size) for size in a["sizes"]]
    b.close()
print(json.dumps(done))
"""


class _AppServer:
    """The app's own web server, started on a scratch copy of the app; stopped again afterwards."""

    def __init__(self, cmd: str, port: int, app: Path, env: dict, work: Path):
        self.cmd, self.port, self.app, self.env, self.log = cmd, port, app, env, work / "server.log"

    def __enter__(self):
        import socket
        with open(self.log, "wb") as f:
            self.p = subprocess.Popen(["sh", "-c", self.cmd], cwd=str(self.app), env=self.env, stdin=subprocess.DEVNULL,
                                      stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        t0 = time.time()
        while time.time() - t0 < 60:
            with socket.socket() as s:
                s.settimeout(1)
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return self
            if self.p.poll() is not None:
                break
            time.sleep(0.2)
        why = (f"it ended right away (exit code {self.p.returncode})" if self.p.poll() is not None
               else f"nothing answers on 127.0.0.1:{self.port} after 60 s")
        self.__exit__()
        raise ToolError(f"the app's server did not start: {why}.\n--- its output ---\n{self.text()}")

    def text(self) -> str:
        return _tail(self.log.read_text(errors="replace"), 3000).strip() or "(nothing)"

    def __exit__(self, *exc):
        try:
            os.killpg(self.p.pid, 9)
        except ProcessLookupError:
            pass
        self.p.wait()


def t_browser_test(pid, a, out, work):
    size = a.get("size") or "desktop"
    args = {"sizes": ["desktop", "phone"] if size == "both" else [size], "wait": clamp(a.get("wait"), 0, 30, 2),
            "script": a.get("script") or "", "selector": a.get("selector") or "", "shot": str(work / "shot"), "own": ["file:"]}
    if a.get("upload"):
        args["upload"] = str(resolve(pid, a["upload"]))
    path, start = str(a.get("path") or ""), str(a.get("start") or "").strip()
    if not start:
        own = proj(pid) / "out" / path.lstrip("/")      # "index.html" instead of "out/index.html"
        page = resolve(pid, path if (proj(pid) / path.lstrip("/")).exists() or not own.is_file() else f"out/{path.lstrip('/')}")
        if page.suffix.lower() not in (".html", ".htm"):
            raise ToolError("path must be an .html file in the project (write it with write_file first), or give start= "
                            "(the command that starts the app's own server) and path='http://127.0.0.1:8000/'")
        return _browse({**args, "url": page.as_uri()}, out, work)
    named = "://" not in path and not path.startswith("/")
    if named:       # the program's file instead of an address: its front page; anything else is a page of the app
        path = "/" if any((proj(pid) / d / path).exists() for d in ("", "out")) else f"/{path}"
    m = re.match(r"(?:https?://(?:127\.0\.0\.1|localhost)(?::(\d{2,5}))?)?(/.*)?$", path)
    if not m:
        raise ToolError("with start, path is the address of the page, e.g. 'http://127.0.0.1:8000/' (only the app itself can be reached)")
    port = int(m[1] or 8000)
    try:
        app, env, notes, _ = _app_prepare(pid, a, work)
    except _DepsFailed as e:
        return str(e)
    if named:
        notes.append(f"(opened http://127.0.0.1:{port}{path})")
    env.setdefault("PORT", str(port))
    with _AppServer(start, port, app, env, work) as srv:
        res = _browse({**args, "url": f"http://127.0.0.1:{port}{m[2] or '/'}",
                       "own": [f"http://127.0.0.1:{port}/", f"http://localhost:{port}/", f"ws://127.0.0.1:{port}/", f"ws://localhost:{port}/"]}, out, work)
        ended = srv.p.poll()
        return "\n".join(notes + [res, "--- the app's server " + ("(still running, now stopped)" if ended is None else
                                  f"STOPPED BY ITSELF, exit code {ended}") + " ---", srv.text()])


def _browse(args: dict, out: Path, work: Path) -> str:
    (work / "b.py").write_text(_BROWSER_PY)
    (work / "b.json").write_text(json.dumps(args))
    env = {"PATH": "/venv/bin:/usr/bin:/bin", "HOME": str(work), "PLAYWRIGHT_BROWSERS_PATH": "/opt/pw",
           "TMPDIR": "/tmp"}
    hard = (args["wait"] + 45) * len(args["sizes"])
    # own process group so a hung page's chromium processes are all killed (no RLIMIT_AS: chromium
    # reserves huge address space; the container's memory limit applies)
    pr = subprocess.Popen(["/venv/bin/python", "-I", str(work / "b.py"), str(work / "b.json")], cwd=str(work),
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
    if pr.returncode != 0 or not o.strip().startswith("["):
        tail = (e or o)[-2500:]
        if "Timeout" in tail:
            return ("PAGE HUNG: the page did not finish loading in time (a script or self-test on the page "
                    "blocks it, e.g. an infinite loop). Details:\n" + tail)
        raise ToolError("browser run failed:\n" + tail)
    parts, first = [], None
    for r in json.loads(o):
        parts += _browser_report(r, first)
        first = first or r
        shot = work / f"shot-{r['size']}.png"
        if shot.is_file():
            name = f"page-{time.strftime('%Y%m%d-%H%M%S')}-{r['size']}.png"
            (out / "screens").mkdir(parents=True, exist_ok=True)
            shutil.copy(shot, out / "screens" / name)
            parts.append(f"[image: screens/{name}]")
        elif r.get("no_picture"):
            parts.append("(no picture: " + r["no_picture"] + ")")
    return "\n".join(parts)


def _browser_report(r: dict, first: dict | None) -> list[str]:
    """What the page did at one size. first: the same page at the size before; only what differs is said again."""
    lay = r.get("layout") or {}
    parts = [("\n" if first else "") + f"== {r['size']} ({lay.get('width')} px wide) · title: {r.get('title')!r}   ({r.get('seconds')}s)"]
    parts.append("uncaught errors: " + ("none" if not r["errors"] else "\n  " + "\n  ".join(r["errors"][:15])))
    bad = []
    if lay.get("full", 0) > lay.get("width", 0) + 1:
        bad.append(f"the page is wider than the screen ({lay['full']} px on {lay['width']} px), so it scrolls sideways"
                   + ("; too wide: " + ", ".join(f"{n} (ends at {x} px)" for n, x in lay["wide"]) if lay.get("wide") else ""))
    if r["size"] == "phone" and not lay.get("meta"):
        bad.append("no <meta name=viewport content='width=device-width, initial-scale=1'>: phones show the page tiny")
    if lay.get("small"):
        bad.append("too small to tap: " + ", ".join(f"{n} ({w}x{h} px)" for n, w, h in lay["small"]))
    parts.append("layout: " + ("; ".join(bad) if bad else "fits the screen"))
    if r["blocked"]:
        parts.append("blocked network requests (the page must work offline): " + ", ".join(r["blocked"][:10]))
    for k, what in (("dialogs", "dialogs (answered with OK)"), ("downloads", "files the page saved")):
        if r[k]:
            parts.append(f"{what}: " + " | ".join(r[k][:8]))
    if not first or r["console"] != first["console"]:
        parts.append("console (" + str(len(r["console"])) + " lines):" +
                     ("\n  " + "\n  ".join(r["console"][-60:]) if r["console"] else " none"))
    if "script_result" in r:
        parts.append("script result: " + r["script_result"])
    if "script_error" in r:
        parts.append("script error: " + r["script_error"])
    txt = r.get("text") or ""
    if first and txt == first.get("text"):
        parts.append("visible page text: the same")
    else:
        parts.append(f"visible page text ({len(txt)} chars):\n" + txt[:4000] + ("\n[...]" if len(txt) > 4000 else ""))
    return parts


# ---------------------------------------------------------------- self-test (for the UI, not the model)

_PY = "/venv/bin/python"
# tool -> commands that must all succeed. Kept quick: version flags and tiny real runs.
SELFTEST = {
    "file_info": [["file", "-b", "/bin/true"], ["rabin2", "-I", "/bin/true"], ["upx", "-V"],
                  ["sh", "-c", "HOME=$(mktemp -d) QT_QPA_PLATFORM=offscreen diec -j $(readlink -f /bin/true) | grep -q ELF64 && echo diec ok"]],
    "xrefs": [["test", "-f", GHIDRA_SCRIPTS + "/Xrefs.java"], ["test", "-x", "/opt/ghidra/support/analyzeHeadless"]],
    "annotate": [["test", "-f", GHIDRA_SCRIPTS + "/Annotate.java"]],
    "disk": [["mmls", "-V"], ["fls", "-V"], ["foremost", "-V"], ["sh", "-c", "photorec /version | head -3"],
             ["ewfinfo", "-V"], ["sh", "-c", "d=$(mktemp -d); truncate -s 8M $d/i && mkfs.vfat -C $d/f 4096 >/dev/null 2>&1; "
                                       "fsstat $d/f | grep -q FAT && echo TSK reads a fresh FAT image; r=$?; rm -rf $d; exit $r"]],
    "metadata": [["exiftool", "-ver"]],
    "pdf_text": [["pdftotext", "-v"]],
    "app_test": [["go", "version"], ["node", "--version"], ["/venv/bin/python", "-m", "pytest", "--version"]],
    "app_gui": [["/usr/bin/python3", "-c", "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Atspi', "
                 "'2.0'); from gi.repository import Gtk, Atspi; print('GTK', Gtk.get_major_version(), "
                 "Gtk.get_minor_version())"], ["sh", "-c", "command -v Xvfb xdotool scrot dbus-run-session"]],
    "svd": [["sh", "-c", "n=$(ls /opt/svd/*.svd.xz | wc -l); [ $n -ge 30 ] && echo $n chip register maps"],
            [_PY, "-c", "import lzma, defusedxml.ElementTree as E; r=E.fromstring(lzma.decompress(open('/opt/svd/STM32F103xx.svd.xz','rb').read())); "
                        "assert any(p.findtext('name')=='RCC' for p in r.iter('peripheral')); print('STM32F103 SVD parses')"]],
    "strings": [[_PY, "-c", "import re"]],
    "hexdump": [[_PY, "-c", "import struct"]],
    "search": [[_PY, "-c", "import re"]],
    "entropy": [[_PY, "-c", "import math"]],
    "find_crypto": [[_PY, "-c", "import struct"]],
    "r2": [[_PY, "-c", "import r2pipe; r=r2pipe.open('/bin/true',flags=['-2']); "
                        "assert 'ELF' in r.cmd('i'); r.quit()"]],
    "decompile": [["test", "-x", "/opt/ghidra/support/analyzeHeadless"], ["java", "-version"]],
    "decompile_managed": [["/opt/jadx/bin/jadx", "--version"], ["/opt/ilspy/ilspycmd", "--version"],
                          ["sh", "-c", "/opt/pycdc/pycdc 2>&1 | grep -q 'input file' && /opt/pycdc/pycdas 2>&1 | grep -q 'input file' && echo pycdc pycdas ok"],
                          ["wasm-decompile", "--version"], [_PY, "-c", "import jsbeautifier"]],
    "read_symbol": [["rabin2", "-s", "/bin/true"]],
    "diff": [["radiff2", "-v"]],
    "yara": [["yara", "-v"]],
    "binwalk_scan": [["binwalk", "/bin/true"]],
    "extract": [["7z", "i"], ["sh", "-c", "d=$(mktemp -d); mksquashfs /etc/hostname $d/t.sqfs -noappend -quiet >/dev/null && unsquashfs -l $d/t.sqfs > $d/l && grep -q hostname $d/l; r=$?; rm -rf $d; [ $r = 0 ] && echo squashfs round-trip ok; exit $r"], ["apktool", "--version"], ["lz4", "-V"],
                [_PY, "-c", "import pefile"], ["/venv/bin/pyinstxtractor-ng", "--help"],
                ["/opt/uefi/UEFIExtract", "--version"], ["iasl", "-v"],
                ["dumpimage", "-V"], [_PY, "-c", "import ubireader, jefferson"],
                ["/opt/firmware/bin/unblob", "--help"], ["/opt/firmware/bin/vmlinux-to-elf", "--help"]],
    "pcap": [["tshark", "-v"], ["capinfos", "-v"]],
    "sigrok": [["sigrok-cli", "-V"]],
    "python": [[_PY, "-I", "-c", "import capstone, unicorn, Crypto, elftools, lief, z3"],
               [_PY, "-I", "-c", "import numpy, scipy.signal, PIL.Image, scapy.all, cantools"],
               ["aarch64-linux-gnu-gcc", "--version"], ["aarch64-linux-gnu-g++", "--version"],
               ["/opt/inventory/bin/vol", "--offline", "--help"], ["/opt/inventory/bin/cve-bin-tool", "--version"]],
    "run": [["/bin/true"], ["strace", "-V"], ["qemu-arm", "--version"], ["qemu-mipsel", "--version"],
            ["wine64", "--version"], *[[f"qemu-system-{arch}", "--version"] for arch in BOOT_TARGETS]],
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
    "selftest": t_selftest, "addon": t_addon, "addon_check": t_addon_check,
    "decompile_managed": t_decompile_managed,
    "file_info": t_file_info, "strings": t_strings, "hexdump": t_hexdump, "search": t_search,
    "entropy": t_entropy, "find_crypto": t_find_crypto, "r2": t_r2, "decompile": t_decompile,
    "read_symbol": t_read_symbol,
    "binwalk_scan": t_binwalk_scan, "extract": t_extract, "diff": t_diff, "yara": t_yara,
    "pcap": t_pcap, "sigrok": t_sigrok, "python": t_python, "run": t_run, "gdb": t_gdb,
    "browser_test": t_browser_test,
    "xrefs": t_xrefs, "annotate": t_annotate, "svd": t_svd, "disk": t_disk, "metadata": t_metadata, "pdf_text": t_pdf_text, "app_test": t_app_test, "app_gui": t_app_gui, "capa": t_capa, "floss": t_floss, "goresym": t_goresym, "demangle": t_demangle,
}
