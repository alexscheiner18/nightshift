"""Exercise the real tool queue with disposable volumes. See README.md."""
import base64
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

# The debugger: arguments, input, breakpoints and exit codes work the same for this computer's programs and for others, whichever way they are given.
result = call("python", code=r'''
import subprocess
open("t.c", "w").write("""#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <unistd.h>
__attribute__((noinline)) int secret(const char *s) { char b[32] = ""; for (int i = 0; i < 31 && s[i]; i++) b[i] = s[i] ^ 0x20; return printf("[%s]\\n", b); }
int main(int c, char **v) { char l[64] = "nothing"; if (c < 3) { puts("usage: t A B"); return 42; } if (fgets(l, 64, stdin)) l[strcspn(l, "\\n")] = 0;
  printf("%s,%s in=%s env=%s\\n", v[1], v[2], l, getenv("FOO") ? getenv("FOO") : "-"); fflush(stdout); secret(v[1]); if (getenv("HANG")) for (;;) pause(); return 9; }""")
for name, cc in {"pie": "gcc", "fixed": "gcc -no-pie", "arm": "aarch64-linux-gnu-gcc -static", "armpie": "aarch64-linux-gnu-gcc -static-pie"}.items():
    subprocess.run([*cc.split(), "-O1", "t.c", "-o", "out/" + name], check=True)
    nm = subprocess.run([("aarch64-linux-gnu-" if name[0] == "a" else "") + "nm", "out/" + name], capture_output=True, text=True).stdout
    print(name, "0x" + next(x.split()[0].lstrip("0") for x in nm.splitlines() if x.endswith(" T secret")))
    subprocess.run([("aarch64-linux-gnu-" if name[0] == "a" else "") + "strip", "out/" + name], check=True)
''')
at = dict(x.split() for x in result.splitlines() if " 0x" in x)
assert set(at) == {"pie", "fixed", "arm", "armpie"}, result


def debug(name, *commands, **options):
    return call("gdb", path="out/" + name, commands=[c.replace("SECRET", f"*($base+{at[name]})") for c in commands], **options)


for name, first in (("pie", "$rdi"), ("fixed", "$rdi"), ("arm", "$x0"), ("armpie", "$x0")):
    for commands, options, want in (
            (["break SECRET", "run 'a b' two", f"x/s {first}", "continue"], {"stdin": "hello\n"}, ["a b,two in=hello env=-", "Breakpoint 1, ", '"a b"', "[A", "exit code 9 in decimal"]),
            (["set args one two", "set environment FOO=bar", "run", "info registers"], {}, ["one,two in=nothing env=bar", "[ONE]", "no registers"]),
            (["run < /dev/null"], {"args": ["one", "two"]}, ["one,two in=nothing", "[ONE]"]),
            (["break SECRET", "run one two", "run three four", f"x/s {first}"], {}, ["one,two", "three,four", '"three"']),
            (["break main", "start", "run"], {}, ["has no symbols", "usage: t A B", "exit code 42 in decimal"])):
        result = debug(name, *commands, **options)
        assert all(w in result for w in want), (name, commands, options, result)
        assert [x[6:] for x in result.splitlines() if x.startswith("(gdb) ")] == [c.replace("SECRET", f"*($base+{at[name]})") for c in commands], result
print("PASS debugger: arguments, input and breakpoints, on this computer's programs and on others")
call("python", code=r'''
import subprocess
open("f.c", "w").write("""#include <stdio.h>
int main() { char l[64] = "nothing"; FILE *f = fopen("beside.txt", "r+"); if (f) { fgets(l, 64, f); fputs("more", f); } printf("read %s, wrote %d\\n", l, f && !fclose(f)); return 0; }""")
subprocess.run(["gcc", "f.c", "-o", "out/f"], check=True)
open("out/beside.txt", "w").write("hello")''')
for tool, options in (("run", {}), ("run", {"trace": True}), ("gdb", {"commands": ["run"]}), ("gdb", {"commands": ["run"], "stdin": "x"})):
    result = call(tool, path="out/f", **options)
    assert "read hello, wrote 1" in result, (tool, result)
print("PASS a program finds the files beside it")
for name in ("pie", "arm"):
    result = debug(name, "set environment HANG=1", "run one two", "x/i $pc", "continue", timeout=1)
    assert "still running after 1 s, so it was interrupted" in result and "=> 0x" in result and "[not done: the 1 s" in result, result
off = f"{int(at['pie'], 16) + 0x100000:#x}"
result = call("gdb", path="out/pie", commands=[f"break *{off}", "run one two", "x/2i $pc", "x/4bx " + at["pie"]])
assert f"so this is $base+{at['pie']}" in result and "Breakpoint 1, " in result and f"write $base+{at['pie']}" in result, result
result = call("gdb", path="out/pie", commands=["x/2i " + at["pie"]])
assert "started" not in result and at["pie"] + ":" in result, result
for commands in (["shell id"], ["break main", "commands\npython print(1)\nend"], []):
    try:
        raise SystemExit("allowed: " + call("gdb", path="out/pie", commands=commands))
    except tools.ToolError as e:
        assert "not allowed" in str(e) or "give the gdb commands" in str(e), e
result = call("r2", path="out/pie", command="iI~bits; echo ---; pi 1 @ " + at["pie"])
assert "[iI~bits]" in result and "64" in result and "echo" not in result and "endbr64" in result, result
result = call("r2", path="out/pie", command=f"pi 2 @ {int(at['pie'], 16) + 1:#x}; pi 1 @ {at['pie']}")       # one byte too far: that is no instruction
assert result.count("endbr64") == 2 and result.count("middle of an instruction") == 1, result
print("PASS debugger: programs that hang, addresses as other tools show them, commands that aren't allowed")

# A key check whose table is the last thing in its section, in a program without symbols: the list below the C code must not show what comes after it.
result = call("python", code=r'''
import subprocess
open("k.c", "w").write("""#include <stdio.h>
static const unsigned char T[16] = {0x74,0x70,0xe3,0x8b,0x1f,0x75,0x3c,0xee,0x73,0x6f,0xdb,0x31,0xa5,0x2e,0x11,0x37};
int main(int c, char **v) { if (c < 2) return 2; for (int i = 0; i < 16; i++) if ((unsigned char)(v[1][i] * 7 + i) != T[i]) return puts("no"), 1; return puts("yes"), 0; }""")
subprocess.run(["gcc", "-O1", "-fno-tree-vectorize", "-fno-unroll-loops", "k.c", "-o", "out/key"], check=True)
subprocess.run(["strip", "out/key"], check=True)
''')
result = call("decompile", path="out/key", function="main")
assert "(16 bytes, up to the end of .rodata): 74 70 e3 8b 1f 75 3c ee 73 6f db 31 a5 2e 11 37  |" in result and "size unknown" not in result.split("(16 bytes, up")[1].split("\n")[0], result
result = call("xrefs", path="out/key", target="sym.imp.puts")
assert " from (" in result and "main @ " in result, result
result = call("r2", path="out/key", command="afl | grep -i MAIN; ii 2>/dev/null; afl | head -2; afl | wc -l")
assert all(x in result for x in ("[afl~+MAIN]", "main", "[ii]", "puts", "[afl~:..2]", "[afl~?]")) and "ERROR" not in result, result
print("PASS a table that ends with its section, names as other tools write them, and habits from the shell")

# Firmware of an ARM Cortex-M chip: only its first bytes, the table of its handlers, say what it is. This one is made by hand: Reset calls a function
# that switches on a clock and one that sends a text, SysTick counts, IRQ2 receives, and all other handlers share one that does nothing.
(project / "pump.bin").write_bytes(base64.b64decode(
    "AFAAIFEAAAiVAAAIlwAACJUAAAiVAAAIlQAACAAAAAAAAAAAAAAAAAAAAACVAAAIlQAACAAAAACVAAAImQAACJUAAAiVAAAIqQAACJUAAAgQtQDwA/gA8An4/ucCSxpoQvAEAhpgcEcY"
    "EAJAELUCSADwBPgQvQC/vAAACDC1BEwBeAApAtAhYAEw+ecwvQC/BDgBQP7n/ucCSxpoATIaYHBHAL8AAAAgAksaaAJLWmBwRwC/BDgBQAAAACBwdW1wIDMgcmVhZHkNCgA="))
result = call("file_info", path="pump.bin")
assert "Cortex-M chip" in result and "loaded at 0x08000000" in result and "binwalk" not in result, result
result = call("r2", path="pump.bin", command="pd 2 @ 0x08000050", arch="arm", bits=32, base_address="0x08000000")      # asked for the code such a chip can't run
assert "push {r4, lr}" in result and "bl fcn.0800005c" in result and "Thumb" in result, result
result = call("decompile", path="pump.bin")
assert all(x in result for x in ("base: 0x08000000", "\nReset @ 0x08000050", "\nHardFault @", "\nSysTick @", "\nIRQ2 @", "\nDefaultHandler @", "\nFUN_0800007c @")), result
result = call("decompile", path="pump.bin", function="SysTick", processor="ARM:LE:32:v7", base_address="0x8000000")
assert "+ 1;" in result and "analysis complete" not in result, result       # the same file, so it isn't analysed again
result = call("svd", mode="accesses", chip="STM32F103", path="pump.bin")
assert "RCC.APB2ENR" in result and "USART1.DR" in result, result
print("PASS firmware of a Cortex-M chip: recognized, disassembled, decompiled and traced without being told what it is")

# A WebAssembly module of my own: a check of a text, a function it takes from outside, 64-bit numbers, one that crashes and one that never ends
result = call("python", code=r'''
import subprocess
open("m.wat", "w").write(r"""(module (import "env" "log" (func $log (param i32 i32))) (memory (export "memory") 1) (data (i32.const 16) "OK-42") (data (i32.const 64) "hello from it\00")
  (func (export "check") (param $p i32) (param $n i32) (result i32) (local $i i32)
    (if (i32.ne (local.get $n) (i32.const 5)) (then (return (i32.const 0))))
    (loop $l (if (i32.ne (i32.load8_u (i32.add (local.get $p) (local.get $i))) (i32.load8_u offset=16 (local.get $i))) (then (return (i32.const 0))))
      (local.set $i (i32.add (local.get $i) (i32.const 1))) (br_if $l (i32.lt_u (local.get $i) (i32.const 5))))
    (call $log (i32.const 64) (i32.const 13)) (i32.store (i32.const 128) (i32.const 0x44434241)) (i32.const 1))
  (func (export "add") (param i64 i32) (result i64) (i64.add (local.get 0) (i64.extend_i32_s (local.get 1))))
  (func (export "boom") unreachable) (func (export "spin") (loop $l (br $l))))""")
subprocess.run(["wat2wasm", "m.wat", "-o", "out/m.wasm"], check=True)
''')
result = call("run", path="out/m.wasm")
assert "check(i32, i32) -> i32" in result and "env.log" in result and "memory: memory" in result, result
result = call("run", path="out/m.wasm", args=["check", "OK-42", ";", "check", "OK-43", ";", "check", "hex:4f4b2d3432", ";", "add", "9007199254740993", "-3"])
assert [x.rsplit(" -> ", 1)[1] for x in result.splitlines() if " -> " in x] == ["1", "0", "1", "9007199254740990"], result
assert 'it calls env.log(64 "hello from it", 13)' in result and 'changed in its memory: 0x80 (4 bytes): 41 42 43 44  "ABCD"' in result, result
assert "stopped: unreachable" in call("run", path="out/m.wasm", args=["boom"]) and "still running after 2 s" in call("run", path="out/m.wasm", args=["spin"], timeout=2)
result = call("decompile_managed", path="out/m.wasm")
assert "export function check" in result and "0x10, file offset 0x" in result and "(5 bytes): 4f 4b 2d 34 32" in result, result
print("PASS WebAssembly: its functions run with texts and numbers, and its data is shown as bytes")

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
