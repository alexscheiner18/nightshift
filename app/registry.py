"""Tool registry: which tools the model sees, per run.

A small local model picks tools worse when it is shown dozens of them, and every schema costs
context on every turn. So a run starts with the CORE tools plus the categories that fit the
uploaded files and the question; the model can see the catalog and load more with load_tools,
and a call to a real tool that is not loaded yet loads its category instead of failing.

Also: argument validation against each tool's schema (with safe coercion), and a per-run
memory of calls to catch exact repeats and error loops."""
import json
import re
from pathlib import Path

import db

CORE = ["list_files", "file_info", "strings", "hexdump", "search", "python", "get_output",
        "record_finding", "tool_catalog", "load_tools", "recall", "remember", "web_search", "web_read"]

# What an app-building (Creator) run starts with, plus the "app" category.
APP_CORE = ["list_files", "python", "get_output", "tool_catalog", "load_tools", "recall", "remember",
            "web_search", "web_read"]

CATEGORIES = {
    "native": ("Native executables (ELF, PE, Mach-O): decompile, disassemble, capabilities, hidden "
               "strings, run and debug",
               ["decompile", "xrefs", "annotate", "r2", "read_symbol", "capa", "floss", "find_crypto", "demangle", "run", "gdb"]),
    "go": ("Go binaries, even stripped: real function names, types, build info", ["goresym", "decompile", "xrefs", "run"]),
    "managed": ("Java/Android, .NET, Python (PyInstaller, .pyc), Electron/JavaScript, WebAssembly: unpack "
                "and decompile to source, run", ["decompile_managed", "extract", "run", "find_crypto"]),
    "firmware": ("Firmware images and blobs: scan, entropy, unpack filesystems, analyse raw code",
                 ["binwalk_scan", "entropy", "extract", "find_crypto", "decompile", "xrefs", "r2", "read_symbol", "run", "gdb",
                  "svd"]),
    "captures": ("Network captures (pcap) and logic-analyzer dumps (UART, I2C, SPI...)", ["pcap", "sigrok"]),
    "text": ("Scripts, source code, configs and logs: read them with line numbers, run a script", ["read_file", "run"]),
    "build": ("Build deliverables: write files for the user and test HTML tools in a browser",
              ["write_file", "edit_file", "browser_test", "read_file"]),
    "compare": ("Compare files or versions, match byte patterns", ["diff", "yara"]),
    "hardware": ("Real hardware on the bridge machine (only devices the user enabled): drive health and imaging, "
                 "serial consoles, logic analyzer, I2C, SPI flash, SWD/JTAG debug probes",
                 ["hw_devices", "hw_read", "hw_write", "hw_job"]),
    "app": ("Building apps (Creator projects): read and write source, run tests and builds offline, fetch PyPI "
            "packages, test web pages and desktop windows",
            ["read_file", "write_file", "edit_file", "manage_file", "app_test", "deps_fetch", "browser_test", "app_gui"]),
    "web": ("Web lookup (read-only, public internet): search, read pages and PDFs such as datasheets and manuals",
            ["web_search", "web_read", "pdf_text"]),
    "forensics": ("Disk images (dd, E01): partitions, files incl. deleted, recovery, timelines, carving; file "
                  "metadata (EXIF, GPS, documents)", ["disk", "metadata", "extract", "entropy"]),
}

_BUILTIN = {c: (d, list(ts)) for c, (d, ts) in CATEGORIES.items()}


def set_added(added: dict[str, str]):
    """Tools the user added on the Tools page: {tool name: category}. "added" means every analysis run."""
    global CATEGORIES
    cats = {c: (d, ts + [t for t, k in added.items() if k == c]) for c, (d, ts) in _BUILTIN.items()}
    always = [t for t, k in added.items() if k not in _BUILTIN]
    if always:
        cats["added"] = ("Extra programs the user installed", always)
    CATEGORIES = cats


# Exact repeats of these return the earlier result instead of running again (pure lookups).
# Tools that change state or depend on files the model writes are never deduplicated.
IDEMPOTENT = {"file_info", "strings", "hexdump", "search", "entropy", "find_crypto", "decompile",
              "decompile_managed", "read_symbol", "capa", "floss", "goresym", "demangle", "pcap", "sigrok",
              "binwalk_scan", "get_output", "diff", "yara", "xrefs", "svd", "metadata"}

RUN_TOOLS: dict[int, set] = {}      # run_id -> loaded tool names
RUN_SCHEMAS: dict[int, list] = {}   # run_id -> the tool list, fixed for the whole run (a change would re-read the prompt)
RUN_CALLS: dict[int, dict] = {}     # run_id -> {call key: step id}
RUN_ERRS: dict[int, list] = {}      # run_id -> recent (tool, error) pairs


def all_tool_names(schemas) -> set:
    return {s["function"]["name"] for s in schemas}


def category_of(name: str) -> list[str]:
    return [c for c, (_, ts) in CATEGORIES.items() if name in ts]


# ---------------------------------------------------------------- initial selection

def _sniff(p: Path) -> str:
    try:
        with open(p, "rb") as f:
            h = f.read(4096)
    except OSError:
        return ""
    n = p.name.lower()
    if h[:4] == b"\x7fELF":
        return "go" if b"Go build" in h or b"\xff Go buildinf" in h else "elf"
    if h[:2] == b"MZ":
        return "pe"
    if h[:4] == b"\0asm" or n.endswith((".pyc", ".asar", ".js", ".wasm")):
        return "managed"
    if h[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
        return "java" if n.endswith(".class") else "macho"
    if h[:4] == b"PK\x03\x04":
        if n.endswith((".apk", ".jar", ".aar", ".xapk")):
            return "managed"
        return "archive"
    if h[:4] == b"dex\n":
        return "managed"
    if h[:4] in (b"\xd4\xc3\xb2\xa1", b"\xa1\xb2\xc3\xd4", b"\x0a\x0d\x0d\x0a", b"\x4d\x3c\xb2\xa1"):
        return "pcap"
    if n.endswith((".e01", ".ex01", ".dd", ".img", ".raw", ".vhd", ".vmdk", ".001", ".iso")) or h[510:512] == b"\x55\xaa" \
            and (h[0x1be + 4] or h[0x1ce + 4] or b"EFI PART" in h or b"FAT" in h[0x36:0x5a] or b"NTFS" in h[3:8]):
        return "disk"
    if h[:8] == b"EVF\x09\x0d\x0a\xff\x00":
        return "disk"
    if n.endswith((".jpg", ".jpeg", ".heic", ".png", ".tif", ".pdf", ".docx", ".mp4", ".mov")):
        return "media"
    if n.endswith((".sr", ".vcd", ".csv")) or "logic" in n or "capture" in n or "uart" in n:
        return "logic"
    if n.endswith((".html", ".htm", ".js")):
        return "web"
    return "text" if _words(h, n) else "blob"


def _words(h: bytes, name: str) -> bool:
    """A script, source code, a config or a log, not data written out as text (Intel HEX, S-records, hexdumps, Base64)."""
    if not h or b"\0" in h or name.endswith((".hex", ".ihex", ".srec", ".s19", ".mot")):
        return False
    try:
        t = h.decode()
    except UnicodeDecodeError as e:
        if e.start < len(h) - 3:            # not just a letter cut in half at the end
            return False
        t = h[:e.start].decode()
    if sum(c.isprintable() or c in "\t\r\n\x1b" for c in t) < 0.97 * len(t) or re.match(r":[0-9A-Fa-f]{10}|S[0-9][0-9A-Fa-f]{8}", t):
        return False
    pairs = 3 * len(re.findall(r"(?<!\S)(?:0x)?[0-9A-Fa-f]{2},?(?!\S)", t))
    return pairs < 0.4 * len(t) and max((len(w) for w in t.split()), default=0) < max(200, 0.5 * len(t))


def _go_tail(p: Path) -> bool:
    """Go build info can be far into the file; check cheaply for the marker."""
    try:
        if p.stat().st_size > 200 << 20:
            return False
        return b"\xff Go buildinf:" in p.read_bytes()
    except OSError:
        return False


def _pyinst(p: Path) -> bool:
    try:
        if p.stat().st_size > 300 << 20:
            return False
        b = p.read_bytes()
        return b"MEI\x0c\x0b\x0a\x0b\x0e" in b[-(64 << 10):] or b"_MEIPASS" in b
    except OSError:
        return False


PROMPT_HINTS = [
    (r"\b(build|make|create|write)\b.*\b(tool|html|page|decoder|script|parser)\b|\bhtml\b", "build"),
    (r"firmware|vmlinu[xz]|kernel|unblob|qemu|initrd|router|squashfs|flash dump|bootloader|u-?boot|\.bin\b|stm32|nrf5|rp2040|esp32|microcontroller|mcu\b|"
     r"register|peripheral|cortex-m", "firmware"),
    (r"pcap|packet|network capture|wireshark|dns|traffic", "captures"),
    (r"logic|uart|i2c|spi|serial|baud|debug header|sigrok", "captures"),
    (r"\bapk\b|android|\.dex|\bjar\b|java|\.net|\bc#|dotnet|assembly|python|pyinstaller|\.pyc|electron|asar|"
     r"javascript|\bjs\b|wasm|webassembly", "managed"),
    # the language, not the verb ("go through it")
    (r"golang|\bgo[ -](binar|program|module|executable|source|code|app\b|build|version|package|runtime)|\b(in|with|using) go\b(?=\s*([.,;:!?)]|$|1\.))|\bgo ?1\.\d", "go"),
    (r"compare|diff|version|patch(ed)?\b|changed", "compare"),
    (r"disk image|\bimage of|forensic|deleted|recover|partition|usb stick|hard drive|\bssd\b|sd card|e01|timeline|"
     r"exif|gps|metadata|photo", "forensics"),
]


def initial_tools(pid: int, prompt: str, schemas) -> tuple[set, list[str]]:
    p = db.one("SELECT kind, platform, web_enabled FROM projects WHERE id=?", pid)
    if p and p["kind"] == "app":   # Creator: builder tools instead of analysis tools
        import creator
        if creator.stage(pid) == "spec":   # clean-room analyst: study the original, write only SPEC.md
            p2 = dict(p)
            names, cats = _re_tools(pid, prompt, schemas)
            names |= {"read_file", "write_file", "edit_file", "app_gui" if p2["platform"] == "desktop" else "run"}
            names.discard("record_finding")
            if not p2["web_enabled"]:
                names -= set(CATEGORIES["web"][1])
            return names & all_tool_names(schemas), ["spec"] + cats
        names = set(APP_CORE) | set(CATEGORIES["app"][1])
        if p["platform"] not in ("web", "server"):
            names.discard("browser_test")
        if p["platform"] != "desktop":
            names.discard("app_gui")
        if db.one("SELECT 1 x FROM hw_allowed WHERE project_id=? LIMIT 1", pid):
            names |= set(CATEGORIES["hardware"][1])
        if not p["web_enabled"]:
            names -= set(CATEGORIES["web"][1])
        return names & all_tool_names(schemas), ["app"]
    return _re_tools(pid, prompt, schemas, p)


def _re_tools(pid: int, prompt: str, schemas, p=None) -> tuple[set, list[str]]:
    cats = set()
    base = db.project_dir(pid)
    for f in db.q("SELECT name FROM files WHERE project_id=?", pid):
        kind = _sniff(base / f["name"])
        if kind == "elf" and _go_tail(base / f["name"]):
            kind = "go"
        if kind in ("elf", "pe") and _pyinst(base / f["name"]):
            cats.add("managed")
        cats |= {"elf": {"native"}, "pe": {"native"}, "macho": {"native"}, "go": {"go", "native"},
                 "managed": {"managed"}, "java": {"managed"}, "pcap": {"captures"}, "logic": {"captures"},
                 "archive": {"firmware"}, "web": {"build"}, "blob": {"firmware", "captures"},
                 "disk": {"forensics"}, "media": {"forensics"}, "text": {"text"}}.get(kind, set())
    for rx, c in PROMPT_HINTS:
        if re.search(rx, prompt or "", re.I):
            cats.add(c)
    hw = db.q("SELECT kind FROM hw_allowed WHERE project_id=?", pid)
    if hw:
        cats.add("hardware")
        for h in hw:
            cats |= {"serial": {"captures"}, "logic": {"captures"}, "block": {"forensics"}, "spi": {"firmware"},
                     "swd": {"firmware"}, "i2c": {"captures"}}.get(h["kind"], set())
    if not cats:
        cats = {"native", "firmware"}
    names = set(CORE)
    if "added" in CATEGORIES:
        names |= set(CATEGORIES["added"][1])
    for c in cats:
        names |= set(CATEGORIES[c][1])
    w = db.one("SELECT web_enabled FROM projects WHERE id=?", pid)
    if w and not w["web_enabled"]:
        names -= set(CATEGORIES["web"][1])
    return names & all_tool_names(schemas), sorted(cats)


def start(run_id: int, pid: int, prompt: str, schemas, always=frozenset()) -> list[str]:
    names, cats = initial_tools(pid, prompt, schemas)
    names |= set(always) & all_tool_names(schemas)
    RUN_TOOLS[run_id] = names
    RUN_SCHEMAS[run_id] = schemas
    RUN_CALLS[run_id] = {}
    RUN_ERRS[run_id] = []
    return cats


def finish(run_id: int):
    for d in (RUN_TOOLS, RUN_SCHEMAS, RUN_CALLS, RUN_ERRS):
        d.pop(run_id, None)


def schemas_for(run_id: int, schemas) -> list:
    names = RUN_TOOLS.get(run_id)
    return [s for s in schemas if names is None or s["function"]["name"] in names]


def load(run_id: int, category: str, schemas) -> str:
    category = (category or "").strip().lower()
    if category not in CATEGORIES:
        raise KeyError(category)
    have = RUN_TOOLS.setdefault(run_id, set(CORE))
    new = [t for t in CATEGORIES[category][1] if t not in have and t in all_tool_names(schemas)]
    have |= set(CATEGORIES[category][1])
    return ", ".join(new) if new else ""


def load_for(run_id: int, name: str, schemas) -> str:
    """A real tool that is not loaded yet: loads its category, or only itself when it is in none."""
    cats = category_of(name)
    if cats:
        load(run_id, cats[0], schemas)
        return f"loaded the '{cats[0]}' category for {name}"
    RUN_TOOLS.setdefault(run_id, set(CORE)).add(name)
    return f"loaded {name}"


def catalog(run_id: int, schemas, objective: str = "") -> str:
    have = RUN_TOOLS.get(run_id, set())
    L = ["Tool categories (load one with load_tools(category=...)):"]
    for c, (desc, ts) in CATEGORIES.items():
        loaded = all(t in have for t in ts)
        L.append(f"- {c}{' [loaded]' if loaded else ''}: {desc}. Tools: {', '.join(ts)}")
    if objective:
        sug = sorted({c for rx, c in PROMPT_HINTS if re.search(rx, objective, re.I)})
        if sug:
            L.append("Suggested for that objective: " + ", ".join(sug))
    L.append("Loaded now: " + ", ".join(sorted(have)))
    return "\n".join(L)


# ---------------------------------------------------------------- argument validation

def _schema(name, schemas):
    for s in schemas:
        if s["function"]["name"] == name:
            return s["function"]["parameters"]
    return None


MAY_BE_EMPTY = {"content", "new"}     # write_file: an empty file (__init__.py); edit_file: take the old text out


def validate(name: str, args, schemas) -> dict:
    """Checks and gently coerces arguments. Raises ValueError with a message for the model."""
    sch = _schema(name, schemas)
    if sch is None:
        raise ValueError("unknown tool")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError(f"arguments must be a JSON object, got {type(args).__name__}")
    props, req = sch.get("properties", {}), sch.get("required", [])
    unknown = [k for k in args if k not in props]
    out = {k: v for k, v in args.items() if k in props}
    missing = [k for k in req if out.get(k) is None or (out[k] == "" and k not in MAY_BE_EMPTY)]
    if missing:
        raise ValueError(f"missing required argument(s) {missing}. {name} takes: " +
                         ", ".join(f"{k}{'*' if k in req else ''} ({p.get('type', '?')})" for k, p in props.items()) +
                         " (* = required)")
    for k, v in list(out.items()):
        t = props[k].get("type")
        try:
            if t == "integer" and not isinstance(v, int):
                s = str(v).strip().lower()
                out[k] = int(s, 16) if s.startswith("0x") else int(float(s))
            elif t == "boolean" and not isinstance(v, bool):
                out[k] = str(v).strip().lower() in ("1", "true", "yes", "on")
            elif t == "string" and not isinstance(v, str):
                out[k] = json.dumps(v) if isinstance(v, (dict, list)) else str(v)
            elif t == "array" and not isinstance(v, list):
                if isinstance(v, str):
                    try:
                        j = json.loads(v)
                        out[k] = j if isinstance(j, list) else [v]
                    except ValueError:
                        out[k] = [v]
                else:
                    out[k] = [v]
        except (ValueError, TypeError):
            raise ValueError(f"argument '{k}' must be {t}, got {v!r}")
        en = props[k].get("enum")
        if en and out[k] not in en:
            raise ValueError(f"argument '{k}' must be one of {en}, got {out[k]!r}")
    if unknown:
        out["__ignored__"] = unknown
    return out


# ---------------------------------------------------------------- repeats and loops

def call_key(name: str, args: dict) -> str:
    return name + json.dumps({k: v for k, v in args.items() if k != "__ignored__"}, sort_keys=True)


def seen(run_id: int, name: str, args: dict):
    if name not in IDEMPOTENT:
        return None
    return RUN_CALLS.get(run_id, {}).get(call_key(name, args))


# Pure lookups in these tools read files that never change. The rest may write files, after which an earlier look at
# out/ or at the whole project is out of date.
READS_ONLY = IDEMPOTENT | {"list_files", "read_file", "tool_catalog", "load_tools", "record_finding", "recall", "remember",
                           "web_search", "browser_test", "hw_devices"}


def _may_have_changed(key: str) -> bool:
    name, args = key[:key.index("{")], json.loads(key[key.index("{"):])
    paths = [str(args[k]).lstrip("/") for k in ("path", "path_a", "path_b") if args.get(k)]
    return any(p == "out" or p.startswith("out/") for p in paths) if paths else name in ("search", "find_crypto", "yara")


def remember(run_id: int, name: str, args: dict, step_id: int, ok: bool):
    if name not in READS_ONLY:
        calls = RUN_CALLS.get(run_id, {})
        for k in [k for k in calls if _may_have_changed(k)]:
            del calls[k]
    if ok and name in IDEMPOTENT:
        RUN_CALLS.setdefault(run_id, {})[call_key(name, args)] = step_id
    errs = RUN_ERRS.setdefault(run_id, [])
    errs.append((name, None if ok else "err"))
    del errs[:-8]


def loop_hint(run_id: int) -> str | None:
    errs = RUN_ERRS.get(run_id, [])
    last = errs[-4:]
    if len(last) == 4 and all(e for _, e in last):
        RUN_ERRS[run_id] = []
        return ("[system] Your last 4 tool calls all failed. Stop and rethink: read the error messages, "
                "check argument names with the tool descriptions, call tool_catalog if you need a different "
                "kind of tool, or take a different approach.")
    return None
