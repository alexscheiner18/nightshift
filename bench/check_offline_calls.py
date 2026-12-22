"""Exercise the real tool queue with disposable volumes. See README.md."""
import json
import os
import time
import zipfile
from pathlib import Path

if os.environ.get("REBENCH_PRIVATE_TEST") != "1" or Path("/data/rebench.db").exists():
    raise SystemExit("Requires a fresh test volume and REBENCH_PRIVATE_TEST=1")

import addons
import db
import main
import registry
import sandbox
import tools

for _ in range(100):
    if sandbox.alive():
        break
    time.sleep(0.1)
assert sandbox.alive(), "private sandbox unavailable"
pid = db.ex("INSERT INTO projects(name,created) VALUES('offline test',0)")
project = db.project_dir(pid)
rows = {row["name"]: row for row in main._tool_list()}
assert len(rows) == len(tools.SCHEMAS)
for name in ("extract", "python", "run"):
    row = rows[name]
    assert row["where"] == "sandbox" and row["engine_help"]
    assert all(engine in row["engine"] and purpose for engine, purpose in row["engine_help"].items())
    assert name not in registry.IDEMPOTENT
print("PASS Tools page labels and sandbox routing")


def call(name, **args):
    validated = registry.validate(name, args, tools.schemas())
    assert validated == args, validated
    return tools.execute(pid, 1, name, validated)


with zipfile.ZipFile(project / "tiny.zip", "w") as archive:
    archive.writestr("hello.txt", "hello from test")
for options in ({}, {"method": "unblob"}):
    result = call("extract", path="tiny.zip", **options)
    folder = project / "extracted/tiny.zip" / options.get("method", "")
    assert any(f.read_bytes() == b"hello from test" for f in folder.rglob("hello.txt")), result[:500]
    print("PASS extract", options.get("method", "auto"))

result = call("python", code=r'''
import os, subprocess
from pathlib import Path
import numpy, scipy.signal, PIL.Image, scapy.all, cantools
assert scipy.signal.find_peaks(numpy.array([0, 3, 0]))[0].tolist() == [1]
assert os.statvfs(os.environ["PROJECT"]).f_flag & os.ST_RDONLY
assert set(os.listdir("/sys/class/net")) <= {"lo"}
for cmd in (["vol", "--offline", "--help"], ["cve-bin-tool", "--version"]):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
Path("hello.c").write_text('#include <stdio.h>\nint main(int n,char **v){puts(v[1]);return 0;}')
subprocess.run(["aarch64-linux-gnu-gcc", "-static", "hello.c", "-o", "out/hello"], check=True)
print("fixture ready")
''')
assert "fixture ready" in result, result[-1000:]
result = call("run", path="out/hello", args=["hello ARM64"])
assert "hello ARM64" in result and "exit code: 0" in result, result
print("PASS Python libraries, offline CLI startup, isolation, ARM64 build and user-mode run")

# Scripts run where they lie, find the files beside them, and get arguments and input.
(project / "setup").mkdir()
for name, text in {"common.sh": "GREETING=hello\n", "a.sh": '#!/bin/sh -e\n. "$(dirname "$0")/common.sh"\nread who\necho "$GREETING $who $1"\n', "b": "#!/usr/bin/env bash\narr=(one two)\necho ${arr[1]}\nexit 3\n",
                   "helper.py": "value = 42\n", "c.py": "import helper, sys\nprint(helper.value, sys.argv[1:])\n", "d.pl": "#!/usr/bin/perl\nprint 6*7, qq(\\n);\n", "e.js": "console.log([1,2].length)\n"}.items():
    (project / "setup" / name).write_text(text)
for name, options, want in (("a.sh", {"args": ["there"], "stdin": "you\n"}, ["runner: sh", "hello you there", "exit code: 0"]), ("b", {}, ["runner: bash", "two", "exit code: 3"]),
                            ("c.py", {"args": ["x"]}, ["runner: python3", "42 ['x']"]), ("d.pl", {}, ["42"]), ("e.js", {}, ["runner: node", "2"]), ("a.sh", {"trace": True, "stdin": "me\n"}, ["+ syscall trace", "--- strace ---", "common.sh"])):
    result = call("run", path="setup/" + name, **options)
    assert all(w in result for w in want), (name, result[:800])
try:
    raise SystemExit("ran a zip: " + call("run", path="tiny.zip"))
except tools.ToolError as e:
    assert "scripts (sh, bash, Python, Perl, Node)" in str(e), e
print("PASS scripts")

# A tiny ARM64 test image writes OK to the virt board's serial port, then waits.
result = call("python", code=r'''
from pathlib import Path
import subprocess
Path("test.s").write_text("""
.global _start
_start:
    mov x0, #0x09000000
    mov w1, #79
    str w1, [x0]
    mov w1, #75
    str w1, [x0]
1:  wfi
    b 1b
""")
subprocess.run(["aarch64-linux-gnu-as", "test.s", "-o", "test.o"], check=True)
subprocess.run(["aarch64-linux-gnu-objcopy", "-O", "binary", "-j", ".text", "test.o", "out/uart.bin"], check=True)
''')
assert "out/uart.bin" in result, result
result = call("run", path="out/uart.bin", system="aarch64", timeout=3)
assert "OK" in result and "3s limit" in result, result
print("PASS full-system ARM64 serial output and timeout")

# Simulate a ready library without downloading packages or calling the installer.
spec = json.dumps({"modules": ["bench_fixture"]})
aid = db.ex("INSERT INTO addons(kind,package,status,spec,created) VALUES('pip','bench-fixture','ready',?,0)", spec)
site = addons.ROOT / str(aid)
site.mkdir(parents=True)
(site / "bench_fixture.py").write_text("value = 42")
assert "bench_fixture" in json.dumps(tools.schemas())
assert call("python", code="import bench_fixture; print(bench_fixture.value)") == "42"
print("PASS Python add-on discovery and import")
