"""Offline checks for app/registry.py: tool selection, validation, repeats, loop nudges.
Run inside the image: docker run --rm -e PYTHONPATH=/app -v <bench>:/b ... python /b/test_registry.py"""
import pathlib
import shutil
import sys
import tempfile

import db  # noqa: E402  (run with a tmpfs at /data)
import registry  # noqa: E402
import tools  # noqa: E402

S = tools.SCHEMAS
fail = 0


def check(name, cond, extra=""):
    global fail
    print(("PASS " if cond else "FAIL ") + name + (f"  {extra}" if extra else ""))
    fail += not cond


# Independent snapshots for a default project. A single size limit missed swaps
# and penalized inputs that intentionally load more than one category.
core = set("list_files file_info strings hexdump search python get_output record_finding "
           "tool_catalog load_tools recall remember web_search web_read".split())
native = set("decompile xrefs annotate r2 read_symbol capa floss find_crypto demangle run gdb".split())
expected = {
    "native": native,
    "go": {"goresym", "decompile", "xrefs", "run"},
    "managed": {"decompile_managed", "extract", "run", "find_crypto"},
    "captures": {"pcap", "sigrok"},
    "firmware": set("binwalk_scan entropy extract find_crypto decompile xrefs r2 read_symbol run gdb svd".split()),
    "forensics": {"disk", "metadata", "extract", "entropy"},
    "text": {"read_file", "run"},
}


def check_selection(f, rel, want):
    pid = db.ex("INSERT INTO projects(name,created) VALUES('t',0)")
    shutil.copy(f, db.project_dir(pid) / f.name)
    db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,'',0)", pid, f.name, f.stat().st_size)
    names, cats = registry.initial_tools(pid, "What does this do?", S)
    check(f"categories for {rel}", set(cats) == set(want), f"got {cats}, expected {want}")
    wanted = core.union(*(expected[c] for c in want))
    check(f"initial tools for {rel}", names == wanted,
          f"{len(names)} tools" if names == wanted else
          f"missing {sorted(wanted - names)}, unexpected {sorted(names - wanted)}")
    return pid


src = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "/b/out")
cases = {"goagent/syncd": ("go", "native"), "license/activate": ("native",), "apk/lumen-notes-2.3.1.apk": ("managed",),
         "dns/ws44.pcap": ("captures",), "pyinst/orchard-sync": ("managed", "native"),
         "wasm/serial.wasm": ("managed",), "peres/HarborSvc.exe": ("native",),
         "stm32/sensor-node_v0.9.bin": ("captures", "firmware"), "usbimg/evidence_usb.img": ("forensics",),
         "armdebug/meterd-svc": ("native",)}
for rel, want in cases.items():
    f = src / rel
    if not f.exists():
        print("skip", rel)
        continue
    check_selection(f, rel, want)

# Loading firmware requires a project that doesn't already have it. Keep
# these checks independent of which optional fixtures happen to be present.
with tempfile.TemporaryDirectory() as tmp:
    sample = pathlib.Path(tmp) / "sample.elf"
    sample.write_bytes(b"\x7fELF")
    pid = check_selection(sample, sample.name, ("native",))
    # Words are read, data written out as text still gets the tools for data.
    dump = "".join(f"{i:08x}  " + " ".join(f"{(i * 7 + j) % 256:02x}" for j in range(16)) + "  |................|\n" for i in range(0, 1600, 16))
    for name, text, want in (("setup.sh", "#!/bin/sh\nset -e\necho hi\n", ("text",)), ("fanctl", "#!/usr/bin/env python3\nprint('hi')\n", ("text",)),
                             ("boot.log", "[    0.000000] Booting Linux on physical CPU 0x0\n" * 60, ("text",)), ("notes.md", "Prüfung der Anlage " * 300, ("text",)),
                             ("app.hex", ":10010000214601360121470136007EFE09D2190140\n" * 30, ("captures", "firmware")), ("mem.txt", dump, ("captures", "firmware")),
                             ("blob.txt", "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo" * 40, ("captures", "firmware")), ("page.html", "<!doctype html><title>x</title>", ("build",))):
        f = pathlib.Path(tmp) / name
        f.write_text(text)
        expected.setdefault("build", set("write_file edit_file browser_test read_file".split()))
        check_selection(f, name, want)

empty = db.ex("INSERT INTO projects(name,created) VALUES('t',0)")
for text, want in (("Go through it and tell me the number", False), ("Where does the data go?", False), ("Please go ahead and decrypt it", False), ("What happens if I go over 30?", False),
                   ("Is this Go binary safe?", True), ("It is written in Go.", True), ("compiled with go 1.22", True), ("a golang agent", True), ("Which Go version built it?", True)):
    check(f"the language, not the verb: {text}", ("go" in registry.initial_tools(empty, text, S)[1]) == want)

names, cats = registry.initial_tools(pid, "Build me a standalone HTML tool that decodes this", S)
check("build prompt adds build tools", "build" in cats and "browser_test" in names, str(cats))

registry.start(99, pid, "x", S)
before = len(registry.schemas_for(99, S))
new = registry.load(99, "firmware", S)
check("load adds tools", len(registry.schemas_for(99, S)) > before and "extract" in new, new)
check("catalog lists categories", "firmware [loaded]" in registry.catalog(99, S, "router firmware"))

v = registry.validate("hexdump", {"path": "a", "offset": "0x10", "length": "64", "bogus": 1}, S)
check("coerces hex string to int", v["offset"] == 16 and v["length"] == 64, str(v))
check("reports unknown args", v.get("__ignored__") == ["bogus"])
try:
    registry.validate("hexdump", {"offset": 1}, S)
    check("missing required raises", False)
except ValueError as e:
    check("missing required raises", "path" in str(e), str(e)[:120])
v = registry.validate("floss", {"path": "a", "only": "stack"}, S)
check("string becomes list for array", v["only"] == ["stack"], str(v))
try:
    registry.validate("load_tools", {"category": "nope"}, S)
    check("enum enforced", False)
except ValueError:
    check("enum enforced", True)

registry.remember(99, "strings", {"path": "a"}, 7, True)
check("exact repeat detected", registry.seen(99, "strings", {"path": "a"}) == 7)
check("different args not a repeat", registry.seen(99, "strings", {"path": "a", "grep": "x"}) is None)
check("python never deduplicated", registry.seen(99, "python", {"code": "1"}) is None)
for i in range(4):
    registry.remember(99, "r2", {"cmd": str(i)}, 10 + i, False)
check("4 failures -> nudge", registry.loop_hint(99) is not None)
check("nudge resets", registry.loop_hint(99) is None)
for sch in S:
    p = sch["function"]["parameters"]
    bad = [r for r in p.get("required", []) if r not in p.get("properties", {})]
    if bad:
        check(f"schema {sch['function']['name']} required in properties", False, str(bad))
every = set().union(*[set(t) for _, t in registry.CATEGORIES.values()]) | set(registry.CORE)
missing = registry.all_tool_names(S) - every
check("every tool is reachable by some category", not missing, str(missing))
print("FAILED" if fail else "ALL PASS", fail)
sys.exit(1 if fail else 0)
