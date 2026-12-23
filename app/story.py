"""Plain words for the UI: what a run did, told the way a person would tell it.

This module only reads what is already saved. It never talks to the model and never changes a run. It gives every
step a name ("Decompiled main"), groups the steps of a run into a short story (what was found, where it got stuck),
finds the one line of output that proves a finding, and takes the one-line answer out of a long one.

Everything it returns can contain text from analyzed files, so the page must insert it as text, never as HTML."""
import json
import re

# ---------------------------------------------------------------- words

IRREGULAR = {"run": ("ran", "running"), "read": ("read", "reading"), "find": ("found", "finding"),
             "write": ("wrote", "writing"), "get": ("got", "getting"), "take": ("took", "taking"),
             "keep": ("kept", "keeping"), "make": ("made", "making"), "copy": ("copied", "copying"),
             "try": ("tried", "trying"), "step": ("stepped", "stepping"), "map": ("mapped", "mapping"),
             "program": ("programmed", "programming"), "build": ("built", "building"),
             "stop": ("stopped", "stopping"), "put": ("put", "putting"), "drag": ("dragged", "dragging")}


def _past(verb: str) -> str:
    return IRREGULAR[verb][0] if verb in IRREGULAR else verb + ("d" if verb.endswith("e") else "ed")


def _now(verb: str) -> str:
    return IRREGULAR[verb][1] if verb in IRREGULAR else (verb[:-1] if verb.endswith("e") else verb) + "ing"


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _cap(t: str) -> str:
    return t[:1].upper() + t[1:]


def cut(text, n: int = 40) -> str:
    t = " ".join(str(text).split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def _base(path, other: str = "the file") -> str:
    return cut(str(path or "").rstrip("/").split("/")[-1] or other, 48)


def _q(text, n: int = 36) -> str:
    return f"“{cut(text, n)}”"


def _pattern(a: dict) -> str:
    """'Canon|Nikon|Sony' reads better as “Canon”, “Nikon” and 1 more."""
    p = str(a.get("pattern") or a.get("grep") or "")
    parts = p.split("|")
    if len(parts) > 1 and all(re.fullmatch(r"[\w .:/@-]{2,30}", x) for x in parts):
        if len(parts) == 2:
            return f"{_q(parts[0])} or {_q(parts[1])}"
        return f"{_q(parts[0], 24)}, {_q(parts[1], 24)} and {len(parts) - 2} more"
    return _q(p)


# ---------------------------------------------------------------- one step in words

# radare2 command -> (verb, rest). The last command of a line that we know decides.
R2 = [(r"p[dD]|pi", "read", " the code{at}"), (r"p[x8crb]|x", "look", " at the raw bytes{at}"),
      (r"p[sz]", "read", " the text{at}"), (r"iz", "list", " the text in {f}"),
      (r"afl", "list", " the functions in {f}"), (r"iS", "list", " the sections of {f}"),
      (r"i(I|h|H|\b|$)", "check", " what kind of program {f} is"), (r"i[il]", "list", " what {f} uses from outside"),
      (r"ie", "find", " where {f} starts"), (r"i[sEc]", "list", " the names in {f}"),
      (r"iV", "read", " the version details of {f}"), (r"ax", "look", " for what uses {to}"),
      (r"/", "search", " inside {f}"), (r"a", "map", " out the code in {f}")]

HW = {"serial_autobaud": ("find", " the console’s speed"), "smart": ("check", " the drive’s health"),
      "image": ("copy", " the whole drive"), "host_info": ("list", " what’s inside the computer"),
      "logic_capture": ("record", " the signals"), "spi_flash_read": ("copy", " the flash chip"),
      "i2c_scan": ("check", " which I2C addresses answer"), "swd_regs": ("read", " the chip’s registers"),
      "swd_dump": ("copy", " the chip’s memory"), "spi_flash_write": ("write", " to the flash chip"),
      "swd_program": ("program", " the chip"), "android_info": ("check", " what phone it is"),
      "android_screenshot": ("take", " a screenshot of the phone"), "apk_install": ("install", " the app on the phone")}

KEYS = {"\r": "Enter", "\n": "Enter", "\t": "Tab", "\x03": "Ctrl+C", "\x04": "Ctrl+D", "\x1b": "Esc", "\x7f": "Backspace"}


def typed(data) -> list[dict]:
    """What a serial_send types, as text and keys: 'help\\r' -> [{"text": "help"}, {"key": "Enter"}]."""
    s = str(data or "")
    s = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), s)
    for esc, ch in (("\\r", "\r"), ("\\n", "\n"), ("\\t", "\t")):
        s = s.replace(esc, ch)
    out = []
    for part in re.split(r"(\r\n|[\x00-\x1f\x7f])", s):
        if not part:
            continue
        if part == "\r\n" or len(part) == 1 and (ord(part) < 32 or ord(part) == 127):
            out.append({"key": "Enter" if part == "\r\n" else KEYS.get(part, f"Ctrl+{chr(ord(part) + 64)}")})
        else:
            out.append({"text": part})
    return out


def _python(a: dict) -> str:
    """The first comment of a script usually says what it is for."""
    for ln in str(a.get("code") or "").split("\n")[:6]:
        m = re.match(r"\s*#(?!!)\s*(\S.{4,})", ln)
        if m:
            t = m[1].strip().strip("=-# ").rstrip(":")
            if len(t) > 4 and re.search(r"[A-Za-z]{3}", t) and not re.match(r"(?i)(-\*-|coding|type:|noqa)", t):
                keep = re.match(r"[A-Z]{2}|[A-Z]\w*[A-Z0-9_]", t)   # EXIF, U-Boot, 2nd: not a normal first word
                return ": " + cut(t if keep else t[:1].lower() + t[1:], 60)
    return ""


def _r2(a: dict) -> tuple[str, str]:
    f = _base(a.get("path"))
    for part in reversed([x.strip() for x in str(a.get("command") or "").split(";") if x.strip()]):
        m = re.search(r"@\s*(\S+)", part)
        to = cut(m[1], 40) if m else ""
        for rx, verb, rest in R2:
            if re.match(rx, part):
                return verb, rest.format(f=f, at=f" at {to}" if to else f" of {f}", to=to or "it")
    return "look", f" around inside {f}"


def _disk(a: dict, f: str) -> tuple[str, str]:
    mode = str(a.get("mode") or "layout")
    what = a.get("name") or (f"file {a['inode']}" if a.get("inode") else "a file")
    return {"layout": ("check", f" how {f} is laid out"),
            "ls": ("list", f" the deleted files on {f}" if a.get("deleted") else f" the files on {f}, deleted ones too"),
            "cat": ("save", f" {cut(what, 40)} from {f}"), "recover": ("get", f" back the deleted files on {f}"),
            "timeline": ("list", f" the file times on {f}"), "carve": ("look", f" for lost files in {f}"),
            }.get(mode, ("look", f" at {f}"))


def _pcap(a: dict, f: str) -> tuple[str, str]:
    only = f" matching {_q(a['filter'], 30)}" if a.get("filter") else ""
    return {"summary": ("check", f" what’s in the capture {f}"), "conversations": ("list", f" who talked to whom in {f}"),
            "packets": ("list", f" the packets in {f}{only}"), "detail": ("open", f" a few packets in {f}{only}"),
            "fields": ("pull", f" fields out of {f}{only}"), "follow": ("follow", f" one conversation in {f}"),
            }.get(str(a.get("mode") or "summary"), ("read", f" the network capture {f}"))


def _sigrok(a: dict, f: str) -> tuple[str, str]:
    mode = a.get("mode") or ("decode" if a.get("decoder") else "show")
    if mode == "uart_auto":
        return "decode", f" {f} as serial text"
    if mode == "decode":
        return "decode", f" {f} as {cut(str(a.get('decoder') or 'signals').split(':')[0], 20)}"
    return ("check", f" the recording {f}") if mode == "show" else ("look", " up the signal decoders")


def _app_test(a: dict) -> tuple[str, str]:
    cmd = str(a.get("command") or "")
    if re.search(r"\b(py)?tests?\b|\bgo vet\b", cmd):
        return "test", " the app"
    if re.search(r"\bbuild\b|\bmake\b|\bgradle", cmd):
        return "build", " the app"
    return "run", " the app: " + cut(cmd, 44) if cmd else " the app"


def _hw(tool: str, a: dict) -> tuple[str, str]:
    op = str(a.get("op") or "")
    if op == "serial_send":
        keys = typed(a.get("data"))
        text = " ".join(k["text"].strip() for k in keys if "text" in k).strip()
        if text:
            return "type", f" {cut(text, 40)} on the console"
        return "press", f" {keys[0]['key'] if keys else 'Enter'} on the console"
    if op == "serial_capture":
        return "record", " the console" + (f" for {a['seconds']} second{'' if a['seconds'] == 1 else 's'}" if a.get("seconds") else "")
    if op == "i2c_dump":
        return "read", f" the chip at {cut(a.get('address') or 'its address', 12)}"
    if op in HW:
        return HW[op]
    return ("read", " from the device") if tool == "hw_read" else ("change", " the device")


# What the model calls the things it does with a machine's mouse and keyboard -> what they are
ACTS = {"click": "click", "click_xy": "click", "left_click": "click", "double": "double", "double_click": "double", "triple": "triple", "triple_click": "triple",
        "right": "right", "right_click": "right", "middle": "middle", "middle_click": "middle", "move": "move", "mouse_move": "move", "hover": "move",
        "drag": "drag", "left_click_drag": "drag", "drag_and_drop": "drag", "scroll": "scroll", "type": "type", "text": "type", "key": "key", "press": "key",
        "keys": "key", "hotkey": "key", "press_key": "key", "wait": "wait", "sleep": "wait"}
KEY = re.compile(r"((ctrl|control|alt|shift|super|meta|win|cmd)\+)+[^\s+]+|return|enter|esc(ape)?|tab|backspace|delete|page_?(up|down)|f[1-9]|f1[0-2]", re.I)
PLACES = ("click", "double", "triple", "right", "middle", "move", "drag", "scroll")     # those that happen somewhere on the screen


def _each(given) -> list:
    """The actions in what the model gave: a list of them, a single one, or either as JSON text."""
    if isinstance(given, str):
        for end in ("", "]", "}", "}]"):        # now and then it forgets to close them
            try:
                given = json.loads(given + end)
                break
            except ValueError:
                continue
        else:
            return [given]
    return [x for y in given for x in _each(y)] if isinstance(given, list) else [given]


def acts(given) -> list[tuple]:
    """The model's actions one by one: (what it is, its value, keys held meanwhile, as it was given). {"click": [640, 400], "wait": 1} is two of them,
    and {"action": "click", "x": 640, "y": 400} or {"type": "Return"} will do too. What it is is None where that can't be told."""
    out = []
    for one in _each(given):
        a, held, waits = dict(_dict(one)), [], []
        for k in ("hold", "modifiers", "modifier"):
            if k in a and len(a) > 1:
                v = a.pop(k)
                held += [x.strip().lower() for y in (v if isinstance(v, list) else [v]) for x in str(y or "").split("+") if x.strip()]
        first = next(iter(a), "")
        for k in ("wait", "sleep"):
            if k in a and len(a) > 1:
                waits.append(("wait", a.pop(k), [], one))
        name = next((a[k] for k in ("action", "type") if len(a) > 1 or k == "action" if isinstance(a.get(k), str) and a[k] in ACTS), "click" if {"x", "y"} <= set(a) else None)
        if name:
            rest = {k: v for k, v in a.items() if v != name}
            v = ([rest["x"], rest["y"], *[rest[k] for k in ("amount", "steps") if k in rest][:1]] if {"x", "y"} <= set(rest) else rest if ACTS[name] == "drag" else next(iter(rest.values()), ""))
            did = [(ACTS[name], v, held, one)]
        else:
            place = any(ACTS.get(k) in PLACES for k in a)
            keys = "key" not in a and KEY.fullmatch(str(a.get("type")))      # {"type": "ctrl+a"}: a model that also writes "type": "click" means the keys, not the letters
            did = [("key" if k == "type" and keys else ACTS.get(k), v, held if ACTS.get(k) in PLACES or not place else [], one) for k, v in a.items()] or [(None, None, held, one)]
        out += waits + did if first in ("wait", "sleep") else did + waits
    return out


def _screen(actions) -> tuple[str, str]:
    """What it did with the machine's mouse and keyboard. The text it typed says most, then the clicks, then the keys."""
    clicks, texts, keys, did = 0, [], [], set()
    for k, v, _, _ in acts(actions):
        if k == "type":
            texts.append(str(v).strip())
        elif k == "key":
            keys.append("Enter" if str(v).lower() in ("return", "enter") else "+".join(map(str, v)) if isinstance(v, list) else str(v))
        elif k in ("drag", "move", "scroll"):
            did.add(k)
        elif k and k != "wait":
            clicks += 1
    said, where = " ".join(t for t in texts if t), " in the virtual machine"
    if said:
        return "type", f" {_q(said)}{where}"
    if clicks:
        return "click", (f" {clicks} times" if clicks > 1 else "") + where
    if keys:
        return "press", f" {cut(', '.join(keys), 30)}{where}"
    if "drag" in did:
        return "drag", " something" + where
    return ("scroll", where) if "scroll" in did else ("move", " the mouse" + where) if did else ("look", " at the virtual machine’s screen")


def _vm(tool: str, a: dict) -> tuple[str, str]:
    if tool == "vm_copy":
        v = a.get("to_vm") or a.get("from_vm")
        names = [_base(x) for x in (v if isinstance(v, list) else [v]) if x]
        return "copy", f" {names[0] if len(names) == 1 else f'{len(names)} files' if names else 'files'} {'into' if a.get('to_vm') else 'out of'} the virtual machine"
    if tool == "vm_screen":
        return _screen(a.get("actions"))
    if tool == "vm_reset":
        return "put", " the virtual machine back to its start"
    return "run", f" {cut(a.get('command') or 'a command', 44)} in the virtual machine"


def _svd(a: dict) -> tuple[str, str]:
    mode = a.get("mode") or ("lookup" if a.get("addresses") else "peripherals")
    chip = cut(a.get("chip") or "the chip", 24)
    if mode in ("accesses", "scan"):
        return "list", f" the chip registers {_base(a.get('path'))} uses"
    return ("look", " up which chips it knows") if mode == "chips" else ("look", f" up {chip}’s registers")


def _annotate(a: dict, f: str) -> tuple[str, str]:
    if str(a.get("action", "")).startswith("rename") and a.get("value"):
        return "name", f" {cut(a.get('target') or 'it', 28)} {_q(a['value'], 32)}"
    return "make", f" notes in {f}"


def phrase(tool: str, args: dict | None) -> tuple[str, str]:
    """(verb, rest) for a tool call: ("decompile", " main")."""
    a = args if isinstance(args, dict) else {}         # the model wrote these: any key can hold anything
    f = _base(a.get("path"))
    every = f if a.get("path") else "every file"
    has = lambda k: a.get(k) not in (None, "", [])
    look = f", looking for {_pattern({'grep': a.get('grep')})}" if has("grep") else ""
    if tool == "python":
        return "run", " a script" + _python(a)
    if tool == "r2":
        return _r2(a)
    if tool in ("hw_read", "hw_write"):
        return _hw(tool, a)
    if tool == "disk":
        return _disk(a, f)
    if tool == "pcap":
        return _pcap(a, f)
    if tool == "sigrok":
        return _sigrok(a, f)
    if tool == "app_test":
        return _app_test(a)
    if str(tool).startswith("vm_"):
        return _vm(tool, a)
    if tool == "svd":
        return _svd(a)
    if tool == "annotate":
        return _annotate(a, f)
    if tool == "run":
        if has("system"):
            return "start", f" {f} on a virtual {cut(a['system'], 10)} board"
        given = a.get("args")
        given = " ".join(map(str, given)) if isinstance(given, list) else str(given or "")
        return "run", f" {f}" + (f" with {cut(given, 34)}" if given.strip() else "")
    if tool == "decompile":
        return ("decompile", " " + cut(a["function"], 44)) if has("function") else ("list", f" the functions in {f}")
    if tool == "decompile_managed":
        if has("grep") and not has("class"):
            return "search", f" the code of {f} for {_pattern({'grep': a['grep']})}"
        return "decompile", " " + (_base(a["class"]) if has("class") else f)
    if tool == "xrefs":
        t = str(a.get("target") or "it")
        return "look", " for what uses " + (f"the text {_q(t[4:])}" if t.startswith("str:") else cut(t, 40))
    if tool == "hexdump":
        off = a.get("offset")
        at = "" if off in (None, "", 0) else f" at {hex(off) if isinstance(off, int) else cut(off, 14)}"
        return "look", f" at the raw bytes of {f}{at}"
    if tool == "diff":
        return "compare", f" {_base(a.get('path_a'))} and {_base(a.get('path_b'))}"
    if tool == "deps_fetch":
        pk, kind = a.get("packages"), a.get("kind")
        names = [str(x) for x in (pk if isinstance(pk, list) else [pk]) if x]
        if kind == "go" or not kind and any(re.match(r"[a-z0-9.-]+\.[a-z]{2,}/", x) for x in names):
            kind, names = "go", [_base(re.sub(r"(/v\d+)?(@.*)?$", "", x)) for x in names]
        else:
            names = [re.split(r"[=<>~!\[ ]", x)[0] for x in names]
            names = [x[:1] + x[1:].split("@")[0] for x in names]
        what = {"go": " Go modules", "js": " web libraries"}.get(str(kind), " Python packages" if kind == "python" else " libraries")
        return "get", what + (": " + cut(", ".join(names), 40) if names else "")
    if tool == "manage_file":
        act, to = a.get("action"), str(a.get("to") or "")
        if act == "rename":
            return "rename", f" {f} to {_base(to, 'another name')}"
        if act == "copy":
            return "copy", f" {f}" + (" into the app" if not str(a.get("path") or "").startswith("out/") else "")
        return "delete", f" {f}"
    if tool == "browser_test":
        what = "the app" if has("start") else f
        return "try", f" {what} " + {"phone": "at phone size", "both": "at phone and desktop size"}.get(str(a.get("size")), "in a browser")
    if tool == "web_read":
        host = re.sub(r"^https?://(www\.)?", "", str(a.get("url") or "")).split("/")[0]
        return "read", f" {cut(host or 'a web page', 40)}{look}"
    simple = {
        "file_info": lambda: ("check", f" what {f} is"),
        "strings": lambda: ("pull", f" the text out of {f}{look}"),
        "search": lambda: ("search", f" {every} for {_pattern(a)}"),
        "entropy": lambda: ("check", f" which parts of {f} are packed"),
        "find_crypto": lambda: ("look", f" for known encryption in {every}"),
        "read_symbol": lambda: ("read", f" {cut(a.get('name') or 'a value', 40)} out of {f}"),
        "yara": lambda: ("check", f" {every} against rules"),
        "binwalk_scan": lambda: ("look", f" for files hidden in {f}"),
        "extract": lambda: ("unpack", f" {f}"),
        "gdb": lambda: ("step", f" through {f}"),
        "capa": lambda: ("list", f" what {f} can do"),
        "floss": lambda: ("recover", f" hidden text from {f}"),
        "goresym": lambda: ("get", f" the names back in {f}"),
        "demangle": lambda: ("make", " names readable"),
        "metadata": lambda: ("read", f" the hidden details in {f}"),
        "pdf_text": lambda: ("read", f" {f}{look}"),
        "read_file": lambda: ("read", f" {f}"),
        "write_file": lambda: ("add", f" to {f}") if a.get("append") else ("write", f" {f}"),
        "edit_file": lambda: ("change", f" {f}"),
        "app_gui": lambda: ("try", " the app on a screen"),
        "hw_devices": lambda: ("list", " what’s plugged in"),
        "hw_job": lambda: ("stop", " the long job") if a.get("cancel") else ("check", " on the long job"),
        "list_files": lambda: ("list", " the project’s files"),
        "get_output": lambda: ("read", f" more of step {cut(a.get('step_id'), 12)}"),
        "tool_catalog": lambda: ("look", " for more tools"),
        "load_tools": lambda: ("load", " more tools"),
        "record_finding": lambda: ("save", " a finding"),
        "recall": lambda: ("look", f" through earlier work for {_q(a.get('query') or '')}"),
        "remember": lambda: ("keep", " a note for next time"),
        "web_search": lambda: ("search", f" the web for {_q(a.get('query') or '', 60)}")}
    if tool in simple:
        return simple[tool]()
    return "use", f" {cut(str(tool or 'a tool').replace('_', ' '), 40)}" + (f" on {f}" if a.get("path") else "")


def say(tool: str, args: dict | None, ok: bool = True) -> str:
    """What a finished step did."""
    verb, rest = phrase(tool, args)
    if ok:
        return _cap(_past(verb)) + rest
    if tool == "python":
        return "A script hit an error" + rest.removeprefix(" a script")
    return f"Couldn’t {verb}{rest}"


def doing(tool: str, args: dict | None) -> str:
    """What a step that is still running does."""
    verb, rest = phrase(tool, args)
    return _cap(_now(verb)) + rest


PHASES = {"starting": "Getting ready", "loading model": "Loading the model", "queued": "Waiting its turn",
          "reading context": "Reading what it has so far", "writing": "Writing it up", "writing call": "Writing a file or a command",
          "saving vm": "Saving the virtual machine’s state", "starting vm": "Turning on the virtual machine",
          "putting vm back": "Putting the virtual machine back",
          "waiting for your approval": "Waiting for your OK", "saving notes for next time": "Saving notes for next time"}


def now(phase: str | None, call: dict | None, any_steps: bool) -> str:
    """One line for "what is it doing right now". call: the tool call in progress ({"tool", "args"})."""
    if phase == "running tool" and call:
        if call["tool"] == "record_finding":
            return "Writing down a finding"
        return doing(call["tool"], call["args"])
    if phase == "thinking":
        return "Thinking about what came back" if any_steps else "Thinking about where to start"
    return PHASES.get(phase or "", "Working")


# ---------------------------------------------------------------- the line that says most about a result

NOISE = re.compile(r"""^\s*(?:$|[-=~*_#\s|+]{3,}$|---.*---$|\(no\ output\)|\((?:ran|decompiled|Ghidra|loaded)\b.*\)$|\([\w.-]+\ (?:is\ ready|had\ been\ turned\ off)\b.*\)$|
    DECIMAL\s|runner:|exit\ code:?\s*0\b|Scan\ Time|Target\ File|MD5\ Checksum|Signatures:|method:|path:|
    //\s*(?:program|====)|/\*\ WARNING|\[\w{1,4}\]$|Bridge[: ]|Devices\ you\ may\ use|Earlier\ work\ matching|
    \[Thread\ debugging|Using\ host\ libthread|saved\ to\ the\ project|Units\ are\ in|Traceback)""", re.X)


def line(tool: str, text: str | None, ok: bool = True) -> str:
    """One short line of a step's output for the list of steps."""
    rows = [x.strip() for x in str(text or "").replace("\r", "").split("\n")]
    if not ok:
        first = next((x for x in rows if x), "").removeprefix("ERROR:").strip()
        last = next((x for x in reversed(rows) if re.match(r"[\w.]*(Error|Exception|Exit)\b", x)), "")
        return cut(last if first.startswith("Traceback") and last else first or "It gave no reason", 180)
    if tool == "app_test":
        best = next((x for x in reversed(rows) if re.search(r"\b\d+ (passed|failed)|^(ok|FAIL|PASS)\b", x)), None)
        if best:
            return cut(best.strip("= "), 180)
    if tool == "browser_test":
        errs = next((rows[i + 1] for i, x in enumerate(rows[:-1]) if x == "uncaught errors:"), None)
        lay = next((x[8:] for x in rows if x.startswith("layout: ") and x != "layout: fits the screen"), None)
        if errs or lay:
            return cut(errs or _cap(lay), 180)
        if "uncaught errors: none" in rows:
            return "No errors" + (", and it fits the screen" if "layout: fits the screen" in rows else "")
    if tool == "vm_run":            # what it printed, or else how it ended
        said = [x for x in rows if x and not NOISE.match(x)]
        return cut(next((x for x in said if not x.startswith("exit code:")), said[0] if said else "No output"), 180)
    if tool == "vm_screen":         # the picture itself is in the step
        left = next((x.split(": ", 1)[-1] for x in rows if x.startswith("NOT typed")), None)
        same = next((re.sub(r" (at|from|to) \[[\d, ]+\]", "", x.split(".")[0]).replace("NOTHING", "nothing") for x in rows if " changed NOTHING on the screen" in x), None)
        return f"Couldn’t type {cut(left, 60)}" if left else cut(same or "Picture of its screen", 180)
    if tool == "vm_copy":
        best = next((x for x in reversed(rows) if x and not x.startswith(("[image", "("))), None)
        return cut(_cap(best or "Done"), 180)
    if tool == "file_info":
        best = next((x for x in rows if x.startswith("type:")), None)
        if best:
            return cut(best[5:], 180)
    if tool in ("hw_read", "hw_write") and rows and re.match(r"\w+ on \S+:", rows[0]):
        return cut(rows[0].split(": ", 1)[-1], 180)
    if tool == "strings" and len(rows) > 1 and "matching string" in rows[0]:
        return cut(rows[1] if re.match(r"[0-9a-f]+\s", rows[1]) else rows[0].split(" (")[0], 180)
    if tool == "search" and rows and re.match(r"\d+ hit", rows[0]):
        n = int(rows[0].split()[0])
        return "1 match" if n == 1 else f"{n} matches"
    if "--- stderr ---" in rows:
        cutoff = rows.index("--- stderr ---")
        if not any(x and not NOISE.match(x) for x in rows[:cutoff]):    # it printed nothing before it broke
            why = next((x for x in reversed(rows) if re.match(r"[\w.]*(Error|Exception|Exit|Interrupt)\b", x)), None)
            if why:
                return cut(why, 180)
        else:
            rows = rows[:cutoff]
    return cut(next((x for x in rows if x and not NOISE.match(x)), None)
               or next((x for x in rows if x and x != "(no output)"), "No output"), 180)


# ---------------------------------------------------------------- the story of a run

def _allowed(a: dict | None) -> str:
    """How an approval ended, to put behind the step it belongs to."""
    if not a:
        return ""
    if a["status"] == "approved":
        return {"auto": " It didn’t have to ask.", "run": " You allowed it for this run."}.get(a["scope"], " You allowed it.")
    return {"denied": " You said no.", "expired": " Nobody answered in time."}.get(a["status"], "")


def build(steps: list[dict], status: str, approvals: dict[int, dict] | None = None,
          replaced: set[int] | None = None, first_no: int = 1) -> dict:
    """steps: rows from db.steps_after. -> {"steps": [...], "rows": [...], "call": tool call in progress or None}

    A row ends at each finding ("found"), and at each run of failures ("stuck"). "first" marks a finding the model
    later replaced, "said" what the user wrote while it worked. Steps left over at the end form a plain "steps" row, or the "now" row while the run works."""
    approvals, replaced = approvals or {}, replaced or set()
    live = status in ("queued", "running")
    out, rows, open_, call, asked = [], [], [], None, None
    numbers: dict[int, int] = {}
    began = steps[0]["created"] if steps else 0
    mark = began                       # when the row being built started

    def close(kind: str, title: str, at: float, **more):
        nonlocal mark, open_
        rows.append({"kind": kind, "title": title, "steps": [s["id"] for s in open_], "secs": max(0, at - mark), **more})
        mark, open_ = at, []

    for s in steps:
        k = s["kind"]
        if k == "tool_call":
            call = {"tool": s["tool"], "args": _dict(s["args"]), "since": s["created"]}
        elif k == "approval":
            asked = approvals.get((s["meta"] or {}).get("approval_id"))
        elif k in ("tool_result", "tool_error"):
            tool, args, ok = s["tool"], _dict(s["args"]), k == "tool_result"
            text, call = s["content"] or "", None
            if tool == "record_finding":
                asked = None
                m = re.search(r"finding #(\d+) recorded", text)
                if not ok or not m:
                    continue           # a finding that was refused (no evidence): not part of the story
                f = {"id": int(m[1]), "title": cut(args.get("title") or "a finding", 300),
                     "unsure": args.get("confidence", "medium") != "high", "first": int(m[1]) in replaced}
                last = rows[-1] if rows else None
                cited = args.get("evidence")
                proof_ids = {int(x) for x in (cited if isinstance(cited, list) else [cited]) if str(x).isdecimal()}
                before = next((r for r in reversed(rows) if r["kind"] == "steps" and proof_ids & set(r["steps"])), None)
                if not open_ and before:       # proven a little earlier, with only failures since: that row led to it
                    before.update(kind="first" if f["first"] else "found", title=f["title"], id=f["id"], unsure=f["unsure"], more=[])
                    before["secs"] += max(0, s["created"] - mark)
                    mark = s["created"]
                    continue
                if not open_ and last and last["kind"] in ("found", "first"):
                    last["more"].append(f)      # several findings in a row share one row
                    last["secs"] += max(0, s["created"] - mark)
                    mark = s["created"]
                    if last["kind"] == "first" and not f["first"]:   # lead with one that still stands
                        old = {k2: last[k2] for k2 in ("id", "title", "unsure")} | {"first": True}
                        last["more"][-1] = old
                        last.update(kind="found", id=f["id"], title=f["title"], unsure=f["unsure"])
                    continue
                close("first" if f["first"] else "found", f["title"], s["created"], id=f["id"], unsure=f["unsure"], more=[])
                continue
            n = first_no + len(out)
            numbers[s["id"]] = n
            words = say(tool, args, ok)
            if tool == "get_output":
                try:
                    seen = numbers.get(int(args.get("step_id")))
                except (TypeError, ValueError):
                    seen = None
                words = words.rsplit(" step ", 1)[0] + (f" step {seen}" if seen else " an earlier result")
            words += ("." + _allowed(asked)) if asked and _allowed(asked) else ""
            asked = None
            step = {"id": s["id"], "n": n, "tool": tool, "say": words, "line": line(tool, text, ok), "ok": ok,
                    "ms": (s["meta"] or {}).get("ms"), "at": s["created"]}
            out.append(step)
            if not ok:
                if open_ and open_[-1]["ok"]:
                    close("steps", open_[-1]["say"], open_[-1]["at"])
                if not open_ and rows and rows[-1]["kind"] == "stuck":
                    rows[-1]["steps"].append(step["id"])
                    rows[-1]["title"] = words
                    rows[-1]["secs"] += max(0, s["created"] - mark)
                    mark = s["created"]
                else:
                    open_.append(step)
                    close("stuck", words, s["created"])
            else:
                open_.append(step)
        elif k == "said":                      # the user wrote something while it worked
            if open_:
                close("steps", open_[-1]["say"], open_[-1]["at"])
            rows.append({"kind": "said", "title": cut(s["content"], 1000), "steps": [], "secs": None, "read": bool(s["meta"])})
        elif k == "answer":
            if open_:
                close("steps", open_[-1]["say"], open_[-1]["at"])
            close("answer", "Wrote the answer", s["created"])
    if live:
        rows.append({"kind": "now", "title": "", "steps": [s["id"] for s in open_], "secs": None})
    elif open_:
        close("steps", open_[-1]["say"], open_[-1]["at"])
    return {"steps": out, "rows": rows, "call": call if live else None}


# ---------------------------------------------------------------- why a run stopped

def stopped(status: str, error: str | None) -> dict | None:
    """Plain words for a run without an answer. "again": asking it to carry on makes sense."""
    e = error or ""
    if status == "cancelled":
        return {"text": "You stopped this one.", "again": True}
    if status != "failed":
        return None
    m = re.search(r"reached the (\d+)-turn limit", e)
    if m:
        return {"text": f"It used all {m[1]} turns before it had an answer.", "again": True}
    if "not enough free RAM" in e:
        return {"text": "There wasn’t enough free memory to load the model.", "again": True}
    if "server restarted" in e:
        return {"text": "The server restarted in the middle of this one.", "again": True}
    if "stopped without an answer" in e:
        return {"text": "The model stopped without giving an answer.", "again": True}
    if "gave up after" in e:
        return {"text": "The model’s replies came out garbled several times in a row.", "again": True}
    if "lost connection to Ollama" in e or "Ollama" in e:
        return {"text": "The model server had a problem.", "again": True}
    return {"text": "This one failed.", "again": False}


# ---------------------------------------------------------------- the answer in one line

GENERIC = re.compile(r"^(?:\d+[.)]\s*)?(?:the\s+)?(?:final\s+)?(?:short\s+|direct\s+)?(?:answers?|summary|results?|findings?|conclusion|"
                     r"overview|report|tl;?dr|done|verdict|bottom line|recovered (?:values?|items?))\b[\s:.!✅*]*$", re.I)
LEAD_IN = re.compile(r"^(?:(?:all|both)\s+(?:\w+\s+){0,3})?(?:done|finished|completed?|verified|recovered|working|everything|good|great)\b.{0,30}$"
                     r"|^(?:the\s+)?(?:findings?|results?)\s+(?:is|are)\s+(?:recorded|saved)\b.{0,12}$", re.I)
_NUMS = r"\d+(?:(?:\s*[,&–-]\s*|\s+and\s+)(?:steps?\s+)?\d+)*"
CITE = re.compile(rf"\s*[\[(]\s*(?:see\s+)?steps?\s+{_NUMS}\s*[\])]|(?<!\w)\s*\[{_NUMS}\](?!\()", re.I)
ANSWER = re.compile(r"^\s*(?:#+\s*(?:\*\*)?|\*\*)\s*(?:the\s+)?(?:final\s+|short\s+|direct\s+)?answers?\b", re.I)
SAYS = re.compile(r"^\*\*\s*((?:final\s+|short\s+|direct\s+)?(?:answers?|summary|results?|conclusion|verdict))\s*:?\s*\*\*\s*[:—-]?\s*"
                  r"|^(?:final\s+|short\s+)?(?:answer|tl;?dr)\s*:\s*", re.I)


def _plain(ln: str) -> str:
    return re.sub(r"\*\*|__|`", "", re.sub(r"^\s*(?:#+\s*|[-*•]\s+|\d+[.)]\s+)", "", ln)).strip()


def _sentences(t: str) -> list[str]:
    """Split at sentence ends, but not inside `code` and not after "e.g."."""
    out, cur = [], ""
    for part in re.split(r"((?<=[.!?])\s+|(?<=[.!?]\*\*)\s+|(?<=[.!?][)\"”’])\s+)", t):
        cur += part
        if part.strip() and cur.count("`") % 2 == 0 and cur.count("**") % 2 == 0 \
                and re.search(r"[.!?](\*\*|[)\"”’])?$", cur) \
                and not re.search(r"(?i)\b(e\.g|i\.e|vs|approx|no|fig|etc|rev|ver)\.$", cur):
            out.append(cur)
            cur = ""
        elif not part.strip() and out and not cur.strip():
            out[-1] += cur
            cur = ""
    return out + [cur] if cur.strip() else out


def _topic(ln: str) -> bool:
    """A heading that only names what comes next ("## Evidence", "**How it works**")."""
    p = _plain(ln)
    whole = re.match(r"\s*#", ln) or re.fullmatch(r"\s*(?:\d+[.)]\s+)?\*\*[^*]+\*\*:?\s*", ln)
    return bool(whole) and "`" not in ln and len(p) < 60 and not re.search(r"[.!?]$|:\s+\S|\s[—–]\s", p)


def _shorten(t: str, n: int = 230) -> str:
    """The first part of an endless sentence, cut where it pauses."""
    best = 0
    for m in re.finditer(r"\s+[—–]\s+|[;:]\s+|,\s+(?:and|which|where|then|using|so)\s+|\s+\(", t[:n]):
        a = t[:m.start()]
        if m.start() >= 40 and a.count("`") % 2 == 0 and a.count("**") % 2 == 0 and a.count("(") == a.count(")"):
            best = m.start()
    return t[:best].rstrip(" ,;:") if best else ""


def headline(answer: str | None) -> dict | None:
    """The one-line answer and what is left of the text: {"head", "rest", "cites"}. None if there is no good line.
    Nothing gets lost: every word is in head or in rest."""
    lines = str(answer or "").replace("\r", "").split("\n")
    first, tries = None, 0
    n = next((j for j, ln in enumerate(lines) if ANSWER.match(ln)), 0)     # start at "## Answer" if there is one
    while n < len(lines) and tries < 5:
        ln = lines[n]
        if re.match(r"\s*```", ln):
            n = next((j for j in range(n + 1, len(lines)) if re.match(r"\s*```", lines[j])), len(lines)) + 1
            continue
        p = _plain(ln)
        if not p or GENERIC.match(p) or re.match(r"^\s*[|]|^[\s|=_*-]+$", ln) or _topic(ln):
            n += 1
            continue
        tries += 1
        got, end = _line_as_head(lines, n)
        if got and not LEAD_IN.match(_plain(got["head"]).rstrip(":")):
            if not (first and re.match(r"\s*[-*•]\s|\W*(?:verified|tested|files?|built|usage|run|how)\b", ln, re.I)):
                return got
        first = first or got                  # "All done and verified." unless the next lines say more
        n = end
    return first


def _line_as_head(lines: list[str], i: int) -> tuple[dict | None, int]:
    raw = lines[i]
    mark = re.match(r"\s*(#+\s*|[-*•]\s+|\d+[.)]\s+)?", raw)
    body, end, item = raw[mark.end():].rstrip(), i + 1, bool(mark[1]) and not mark[1].startswith("#")
    body = re.sub(r"^\*\*\d+[.)]\s+", "**", SAYS.sub("", body, count=1))
    if re.match(r"(?:\*\*)?(?:`[\w./-]+`|[\w/-]+\.\w{1,5})(?:\*\*)?\s*(?:\([^)]*\)\s*)?(?:[—–:,-]|$)", body):
        return None, end                      # one file of a list of files
    if LEAD_IN.match(_plain(body).rstrip(":")):
        pass
    elif re.search(r":\**\s*$", body):        # "The key is:" and the key on the next line
        j = next((x for x in range(end, len(lines)) if lines[x].strip()), None)
        if j is not None and re.match(r"\s*```", lines[j]):
            shut = next((x for x in range(j + 1, len(lines)) if re.match(r"\s*```", lines[x])), None)
            code = [x for x in lines[j + 1:shut] if x.strip()] if shut else []
            if len(code) == 1 and len(code[0]) <= 90 and "`" not in code[0]:
                body, end = f"{body} `{code[0].strip()}`", shut + 1
        elif j is not None and not re.match(r"\s*([-*•]\s|\d+[.)]\s|#|\|)", lines[j]) and len(_plain(lines[j])) <= 160:
            body, end = f"{body} {lines[j].strip()}", j + 1
        elif j is not None and re.match(r"\s*([-*•]|\d+[.)])\s", lines[j]) and len(_plain(lines[j])) <= 160 and not item:
            after = next((x for x in range(j + 1, len(lines)) if lines[x].strip()), None)
            if after is None or not re.match(r"\s*([-*•]|\d+[.)])\s", lines[after]):       # a list of one
                body, end = f"{body} {re.sub(r'^\s*([-*•]|\d+[.)])\s+', '', lines[j]).strip()}", j + 1
    parts = _sentences(body)
    if not parts:
        return None, end
    empty = lambda t: not re.search(r"\w", t) or LEAD_IN.match(_plain(t)) or GENERIC.match(_plain(t))
    k = next((n for n, x in enumerate(parts) if not empty(x)), None)
    if k is None:                             # "All working. Done." says one thing, so it stays together
        k, parts = 0, ["".join(parts)]
    take = parts[k:k + 1]
    if len(_plain(parts[k])) < 30 and k + 1 < len(parts):     # "Yes." and what follows it
        take = parts[k:k + 2]
    left = "".join(parts[:k]) + "".join(parts[k + len(take):])
    text = "".join(take).strip()
    m = CITE.match(" " + "".join(parts[k + len(take):])) if k + len(take) < len(parts) else None
    if m:                                     # "The key is X. (step 12)"
        text += m[0]
        left = "".join(parts[:k]) + "".join(parts[k + len(take):])[m.end() - 1:].lstrip(" .")
    cites = [int(x) for c in CITE.finditer(text) for x in re.findall(r"\d+", c[0])]
    head = CITE.sub("", text).strip()
    whole = False                             # the head repeats a part of the line, so the line stays below
    if len(_plain(head)) > 250 or re.search(r":\**$", head):
        if len(re.sub(r"\([^)]*\)", "", _plain(head)).split()) < 4:
            return None, end                  # "Built (all in out/):" only announces a list
        head, whole = _shorten(head) or (re.sub(r":(\**)$", r"\1", head) if len(_plain(head)) <= 250 else ""), True
    if head.count("**") % 2:                  # half of a bold pair stayed behind
        head = head.replace("**", "")
    head = re.sub(r"^\*\*([^*]+)\*\*([.:]?)$", r"\1\2", re.sub(r"(?i)^(\*\*)?(?:final\s+)?answer\s*:\s*", r"\1", head))
    head = re.sub(r"^((?:\*\*)?)([a-z])(?=[a-z]*\s)", lambda m: m[1] + m[2].upper(), head)
    if not 12 <= len(_plain(head)) <= 260 or GENERIC.match(_plain(head)):
        return None, end
    above = [x for x in lines[:i] if x.strip() and not GENERIC.match(_plain(x))]
    if item or whole:
        rest = lines[i:]                      # leave the list or the long line as it is
    else:
        rest = ([left.strip()] if left.strip() else []) + lines[end:]
    return {"head": head, "rest": "\n".join(above + ([""] if above else []) + rest).strip(), "cites": cites}, end


# ---------------------------------------------------------------- the line that proves a finding

def _tokens(text: str) -> list[str]:
    s = [next(x for x in m if x) for m in re.findall(r"`([^`\n]{3,80})`|\"([^\"\n]{4,80})\"|'([^'\n]{4,80})'|“([^”\n]{4,80})”", text)]
    s += re.findall(r"\b0x[0-9a-fA-F]{2,}\b|\b[\w.-]+\.(?:txt|jpg|bin|img|so|c|py|js|html|conf|json|db|elf|exe|key|pem)\b"
                    r"|\b[A-Z0-9]{2,}(?:-[A-Z0-9]{2,})+\b|\b\d[\d.,:]{3,}\b|\b[A-Za-z_]\w*(?:[_.]\w+)+\b|\b[A-Z][a-z]+[A-Z]\w+\b", text)
    return list(dict.fromkeys(x.rstrip(".,:") for x in s if len(x.rstrip(".,:")) >= 4))


def best_line(finding: dict, text: str) -> tuple[float, int, str] | None:
    """(score, line number from 0, line) of the line in a tool's output that shows most of what a finding says."""
    title, detail = _tokens(finding.get("title") or ""), _tokens(finding.get("detail") or "")
    if not (title or detail):
        return None
    best = None
    for n, ln in enumerate(str(text or "")[:400_000].split("\n")):
        if len(ln) < 4:
            continue
        sc = sum(3 + len(t) / 10 for t in title if t in ln) + sum(1 + len(t) / 20 for t in detail if t in ln)
        if sc:
            sc -= min(1.5, len(ln) / 600)
            if best is None or sc > best[0]:
                best = (sc, n, ln)
    return best


def proof(finding: dict, outputs: dict[int, str]) -> dict | None:
    """Which cited step shows the finding best, and its line: {"step", "line", "at"}."""
    best = None
    for sid in finding.get("evidence") or []:
        b = best_line(finding, outputs.get(sid, ""))
        if b and (best is None or b[0] > best[0]):
            best = (*b, sid)
    if not best:
        return None
    ln = best[2].strip()
    if len(ln) > 320:        # a very long line: keep the part around the first match
        hit = min((ln.find(t) for t in _tokens(finding.get("title") or "") + _tokens(finding.get("detail") or "") if t in ln), default=0)
        a = max(0, hit - 80)
        ln = ("…" if a else "") + ln[a:a + 300] + "…"
    return {"step": best[3], "line": ln, "at": best[1]}


# ---------------------------------------------------------------- a question that waits for the user

ASKS = {"i2c_scan": "It wants to check which I2C addresses answer. That can upset some chips.",
        "swd_regs": "It wants to pause the chip and read its registers.",
        "swd_dump": "It wants to pause the chip and copy its memory.",
        "spi_flash_write": "It wants to write to the flash chip. The current contents are saved first.",
        "swd_program": "It wants to program the chip. The current contents are saved first.",
        "apk_install": "It wants to install an app on the phone."}


VM_NET = {"off": "It has no network while the run uses it.", "internet": "It can reach the internet, but not your home network.",
          "open": "It uses its normal network, so it can reach the other devices in your home."}
VM_WORDS = {      # (is it on now, does the user decide afterwards)
    (False, False): "Its state is saved first. It is turned on, and put back as it was afterwards.",
    (False, True): "Its state is saved first. Afterwards nothing is undone: you can go in, look at what it did, and put it back if you want.",
    (True, False): "{} is on right now. It is saved as it is and put back to that point afterwards, so anything you do in it meanwhile is lost. Finish your own work in it first.",
    (True, True): "{} is on right now and stays on. Its state is saved first. Afterwards nothing is undone: you can look at what it did, and put it back if you want."}


def device(label: str, full_id: str) -> str:
    """"usb-FTDI_FT232R_USB_UART_A5028-if00-port0" -> "FTDI FT232R USB UART". Same rule as deviceName() in core.js."""
    if "/serial:" in f"/{full_id}":
        parts = re.sub(r"-if\d.*$", "", re.sub(r"^usb-", "", label.split("serial:")[-1])).split("_")
        if len(parts) > 2 and re.fullmatch(r"(?=.*\d)[0-9A-Z:.]{4,}", parts[-1]):
            parts.pop()                                    # the adapter's own serial number
        return cut(" ".join(parts), 60)
    if "/swd:" in f"/{full_id}":
        return "the debug probe"
    return cut(label.split(";")[0], 80)


def ask(a: dict) -> dict:
    """An approval in plain words. "exact" is the full text the run saved, always shown on request."""
    try:
        params = json.loads(a.get("params") or "{}")
    except ValueError:
        params = {}
    lines = (a.get("summary") or "").split("\n")
    get = lambda label: next((x[len(label):].strip() for x in lines if x.startswith(label)), "")
    out = {"id": a["id"], "run_id": a["run_id"], "project_id": a["project_id"], "project": a.get("project"),
           "op": a["op"], "device": a["device"], "risk": a["risk"], "created": a["created"], "status": a["status"],
           "scope": a["scope"], "keys": [], "args": "", "facts": [], "exact": a.get("summary") or "",
           "can_run": a["op"] == "serial_send" or a["risk"] == "mcp"}
    if a["risk"] == "mcp":
        out["say"] = f"It wants to use {cut(a['op'], 60)} on {cut(a['device'], 40)}:"
        out["args"] = json.dumps(params, indent=1, ensure_ascii=False)[:4000] if params else "(nothing extra)"
        out["reason"] = ""
        return out
    if a["risk"] == "vm":
        name = cut(a["device"], 60)
        out.update(say=f"It wants to use your virtual machine {name}. First it would:", args=str(params.get("first") or "")[:4000], reason="", yes="Allow")
        waits, back, keep = params.get("waits"), params.get("back"), params.get("after") == "keep"
        before = [f"“{cut(str(x), 40)}”" for x in params.get("before") or []]
        out["facts"] = [f"{name} is put back first to how it was before the first step, so nothing of the original is left in it. What was done in it since then is lost." if back else
                        "It is still on from an earlier run, for you to look at. It is turned off first, so programs that are open in it end." if waits else "",
                        VM_WORDS[bool(params.get("on")) and not waits and not back, keep].format(name),
                        f"What was done in it for {' and '.join([', '.join(before[:-1])] * (len(before) > 1) + before[-1:])} is still there." if before and not back else "",
                        VM_NET.get(params.get("net"), ""),
                        "Your OK covers this whole run, and what you ask next while it’s still on." if keep else "Your OK covers this whole run and what you ask right after it."]
        out["facts"] = [x for x in out["facts"] if x]
        out["can_net"] = params.get("net") == "off"
        return out
    label = device(re.sub(r"\s+\(\S+\)$", "", get("Device:")) or a["device"], a["device"])
    if a["op"] == "serial_send":
        out["keys"] = typed(params.get("data"))
        only_key = len(out["keys"]) == 1 and "key" in out["keys"][0]
        out["say"] = "It wants to press this key on the console:" if only_key else "It wants to type this on the console:"
        baud = f" at {params['baud']} baud" if params.get("baud") else ""
        out["facts"].append(f"Through {label}{baud}. Nothing else is sent.")
    else:
        out["say"] = ASKS.get(a["op"], f"It wants to change {label}: {a['op'].replace('_', ' ')}")
        extra = ", ".join(f"{k} {v}" for k, v in params.items() if k != "data")
        out["facts"].append(f"On {label}" + (f" ({extra})" if extra else "") + ".")
        if get("File to write:"):
            out["facts"].append("File: " + get("File to write:"))
    why = get("Model's reason:")
    out["reason"] = "" if why == "(none given)" else why
    return out


# ---------------------------------------------------------------- numbers

def usual(seconds: list[float]) -> list[int] | None:
    """The middle half of how long runs took, e.g. [480, 1380]. None when there is too little to go on."""
    v = sorted(x for x in seconds if x and x > 0)
    if len(v) < 4:
        return None
    at = lambda p: v[min(len(v) - 1, int(len(v) * p))]
    return [round(at(.25)), round(at(.75))]
