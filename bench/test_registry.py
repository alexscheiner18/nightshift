"""Offline checks for app/registry.py: tool selection, validation, repeats, loop nudges.
Run inside the image: docker run --rm -e PYTHONPATH=/app -v <bench>:/b ... python /b/test_registry.py"""
import os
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


src = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "/b/out")
cases = {"goagent/syncd": ("go", "native"), "license/activate": ("native",), "apk/lumen-notes-2.3.1.apk": ("managed",),
         "dns/ws44.pcap": ("captures",), "pyinst/orchard-sync": ("managed", "native"),
         "wasm/serial.wasm": ("managed",), "peres/HarborSvc.exe": ("native",),
         "stm32/sensor-node_v0.9.bin": ("firmware",), "usbimg/evidence_usb.img": ("forensics",),
         "armdebug/meterd-svc": ("native",)}
for rel, want in cases.items():
    f = src / rel
    if not f.exists():
        print("skip", rel)
        continue
    db.ex("INSERT INTO projects(name,created) VALUES('t',0)")
    pid = db.one("SELECT max(id) m FROM projects")["m"]
    d = db.project_dir(pid)
    d.mkdir(parents=True, exist_ok=True)
    shutil.copy(f, d / f.name)
    db.ex("INSERT INTO files(project_id,name,size,sha256,created) VALUES(?,?,?,'',0)", pid, f.name, f.stat().st_size)
    names, cats = registry.initial_tools(pid, "What does this do?", S)
    check(f"categories for {rel}", all(c in cats for c in want), f"got {cats}, {len(names)} tools")
    check(f"tool count for {rel} is small", len(names) <= 24, str(len(names)))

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
