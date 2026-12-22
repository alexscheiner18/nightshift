"""Offline checks for the words and numbers on the pages: app/story.py and app/pages.py. No model, no network.
Run inside the image, with an empty /data:
    docker run --rm --network none --tmpfs /data:mode=1777 -e PYTHONPATH=/app -v "$PWD/app:/app:ro" -v "$PWD/bench:/b:ro" rebench:latest python3 /b/test_story.py"""
import json
import re
import time

import db  # noqa: E402  (needs an empty /data)
import pages  # noqa: E402
import story  # noqa: E402
import tools  # noqa: E402

fail = 0


def check(name, got, want=True):
    global fail
    ok = got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"\n     got  {got!r}\n     want {want!r}"))
    fail += not ok


# ---------------------------------------------------------------- a step in words
for tool, args, ok, want in [
    ("decompile", {"path": "a/app.exe", "function": "main"}, True, "Decompiled main"),
    ("decompile", {"path": "a/app.exe"}, True, "Listed the functions in app.exe"),
    ("decompile", {"path": "app.exe", "function": "sub_4012f0"}, False, "Couldn’t decompile sub_4012f0"),
    ("strings", {"path": "fw.bin", "grep": "Canon|Nikon|Sony"}, True, "Pulled the text out of fw.bin, looking for “Canon”, “Nikon” and 1 more"),
    ("search", {"pattern": "http://"}, True, "Searched every file for “http://”"),
    ("python", {"code": "# Undo the XOR with 0x5A\nprint(1)"}, True, "Ran a script: undo the XOR with 0x5A"),
    ("python", {"code": "# EXIF dates\nprint(1)"}, True, "Ran a script: EXIF dates"),
    ("python", {"code": "print(1/0)"}, False, "A script hit an error"),
    ("r2", {"path": "a.elf", "command": "aaa; pdf @ sym.main"}, True, "Read the code at sym.main"),
    ("r2", {"path": "a.elf", "command": "afl"}, True, "Listed the functions in a.elf"),
    ("disk", {"path": "usb.img", "mode": "ls", "deleted": True}, True, "Listed the deleted files on usb.img"),
    ("run", {"path": "out/a", "args": ["--key", "7"]}, True, "Ran a with --key 7"),
    ("run", {"path": "fw.bin", "system": "aarch64"}, True, "Started fw.bin on a virtual aarch64 board"),
    ("app_test", {"command": "python -m pytest -q"}, True, "Tested the app"),
    ("app_test", {"command": "go build ./..."}, True, "Built the app"),
    ("web_read", {"url": "https://www.example.org/a/b"}, True, "Read example.org"),
    ("deps_fetch", {"packages": ["rich==13.1", "httpx>=0.2"], "kind": "python"}, True, "Got Python packages: rich, httpx"),
    ("deps_fetch", {"packages": ["rich==13.1"]}, True, "Got libraries: rich"),
    ("deps_fetch", {"packages": ["github.com/charmbracelet/bubbletea/v2@v2.0.1", "github.com/spf13/cobra"]}, True, "Got Go modules: bubbletea, cobra"),
    ("deps_fetch", {"packages": ["chart.js@4.4.4", "@tiny/lib@1.0.0"], "kind": "js"}, True, "Got web libraries: chart.js, @tiny/lib"),
    ("manage_file", {"action": "delete", "path": "old.py"}, True, "Deleted old.py"),
    ("manage_file", {"action": "rename", "path": "a.py", "to": "lib/b.py"}, True, "Renamed a.py to b.py"),
    ("manage_file", {"action": "copy", "path": "logo.png", "to": "img/logo.png"}, True, "Copied logo.png into the app"),
    ("browser_test", {"path": "out/index.html"}, True, "Tried index.html in a browser"),
    ("browser_test", {"path": "out/index.html", "size": "phone"}, True, "Tried index.html at phone size"),
    ("browser_test", {"path": "http://127.0.0.1:8000/", "start": "python3 server.py", "size": "both"}, True, "Tried the app at phone and desktop size"),
    ("hw_read", {"op": "serial_capture", "seconds": 1}, True, "Recorded the console for 1 second"),
    ("hw_read", {"op": "serial_capture", "seconds": 8}, True, "Recorded the console for 8 seconds"),
    ("hw_write", {"op": "serial_send", "data": "printenv\\r"}, True, "Typed printenv on the console"),
    ("hw_write", {"op": "serial_send", "data": "\\x03"}, True, "Pressed Ctrl+C on the console"),
    ("hw_write", {"op": "spi_flash_write"}, False, "Couldn’t write to the flash chip"),
    ("mcp_notes_find_note", {}, True, "Used mcp notes find note"),
]:
    check(f"{tool}: {want}", story.say(tool, args, ok), want)
check("a step that is still running", story.now("running tool", {"tool": "decompile", "args": {"function": "main"}}, True), "Decompiling main")
check("before the first step", story.now("thinking", None, False), "Thinking about where to start")
check("keys and text", story.typed("help\\r\\x03"), [{"text": "help"}, {"key": "Enter"}, {"key": "Ctrl+C"}])

# whatever the model puts into a call, there are words for it
odd, broke, long_, plain = [None, "", 0, 7, True, [], ["a", 1], {"a": 1}, "x" * 5000, "\x00\x1b[31m", "a|b|c|d", "%s {0} \\"], [], [], []
schemas = {x["function"]["name"]: x["function"] for x in tools.SCHEMAS}
for tool in [*schemas, "gone_tool"]:
    keys = {"path", "function", "grep", "mode", "op", "data", "command", "args", "evidence", "step_id", "packages", "seconds", "address", "system"}
    keys |= set(schemas.get(tool, {}).get("parameters", {}).get("properties", {}))
    for args in [None, [], "text", 5, {}, *({k: v} for k in keys for v in odd), *({k: v for k in keys} for v in odd)]:
        for ok in (True, False):
            try:
                t = story.say(tool, args, ok) + story.doing(tool, args) + story.line(tool, str(args), ok)
                if len(t) > 900:
                    long_.append((tool, args))
            except Exception as e:
                broke.append((tool, str(args)[:80], repr(e)))
    if tool != "gone_tool" and story.phrase(tool, {})[0] == "use":
        plain.append(tool)
check("odd arguments never break the page", broke[:5], [])
check("and never flood it", long_[:3], [])
if plain:
    print("     note: no words of their own yet:", ", ".join(plain))

# ---------------------------------------------------------------- the answer in one line
for answer, head, cites in [
    ("The key of the box is `7F3A-11C0`. It sits at 0x40.", "The key of the box is `7F3A-11C0`.", []),
    ("The key is `7F3A`. It sits at 0x40.", "The key is `7F3A`. It sits at 0x40.", []),
    ("## Answer\n\n**The password is `hunter2`** [step 12].\n\nMore text.", "The password is `hunter2`.", [12]),
    ("## Summary\nThe image has three parts [step 4].\n\nRest.", "The image has three parts.", [4]),
    ("The key is:\n```\nABCD-1234\n```\nand so on", "The key is: `ABCD-1234`", []),
    ("Yes. The file is signed with an old key.", "Yes. The file is signed with an old key.", []),
]:
    h = story.headline(answer) or {}
    check(f"headline: {head}", (re.sub(r"\s+\.$", ".", h.get("head", "")), h.get("cites")), (head, cites))
check("no headline out of nothing", [story.headline(x) for x in (None, "", "```\ncode\n```", "| a | b |\n|---|---|")], [None] * 4)
text = "Done and verified.\n\n1. First thing, see `a.txt`.\n2. Second thing.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n**The total is 42 bytes** (step 3)."
h, words = story.headline(text), lambda t: set(re.findall(r"\w+", t))
check("nothing of an answer gets lost", words(text) - words(h["head"] + " " + h["rest"]) - {"step", "3"}, set())

# ---------------------------------------------------------------- the story of a run
T, ID = [100.0], [0]


def s(kind, tool=None, args=None, content="", meta=None):
    T[0] += 1
    ID[0] += 1
    return {"id": ID[0], "kind": kind, "tool": tool, "args": args, "content": content, "meta": meta, "created": T[0]}


def finding(n, title, ev, conf="high"):
    return s("tool_result", "record_finding", {"title": title, "evidence": ev, "confidence": conf}, f"finding #{n} recorded")


run = [s("status"), s("tool_result", "list_files", {}, "a.bin"), s("tool_result", "search", {"pattern": "key"}, "3 hits\nx"),
       finding(1, "The key is ABCD", [3]), s("tool_error", "decompile", {"function": "x"}, "ERROR: no such function"),
       s("tool_error", "decompile", {"function": "y"}, "ERROR: no such function"), s("tool_result", "get_output", {"step_id": 3}, "more"), s("answer")]
b = story.build(run, "done")
check("rows of a story", [(r["kind"], r["title"], len(r["steps"])) for r in b["rows"]],
      [("found", "The key is ABCD", 2), ("stuck", "Couldn’t decompile y", 2), ("steps", "Read more of step 2", 1), ("answer", "Wrote the answer", 0)])
check("steps are numbered, findings are not steps", [(x["n"], x["line"]) for x in b["steps"]],
      [(1, "a.bin"), (2, "3 matches"), (3, "no such function"), (4, "no such function"), (5, "more")])
check("a replaced finding is only a first idea", [r["kind"] for r in story.build(run, "done", replaced={1})["rows"]][0], "first")
check("a run that still works ends in a row for now", [r["kind"] for r in story.build(run[:3], "running")["rows"]], ["now"])
asked = [s("tool_call", "hw_write", {"op": "serial_send", "data": "help\\r"}), s("approval", meta={"approval_id": 9}),
         s("tool_result", "hw_write", {"op": "serial_send", "data": "help\\r"}, "serial_send on bench/serial:x: sent 5 bytes")]
said = lambda status, scope="once": story.build(asked, "done", {9: {"status": status, "scope": scope}})["steps"][0]["say"]
check("what you said is part of the story", [said("approved"), said("approved", "run"), said("approved", "auto"), said("denied"), said("expired")],
      ["Typed help on the console." + x for x in (" You allowed it.", " You allowed it for this run.", " It didn’t have to ask.", " You said no.", " Nobody answered in time.")])
check("odd saved steps do not break it", bool(story.build([s("tool_result", None, None, None), s("tool_result", "get_output", [1], None), s("tool_error", "record_finding", None, None),
                                                          finding(2, None, None), finding(3, "x", 7), s("approval"), s("weird")], "failed")))

# ---------------------------------------------------------------- proof, questions, small things
f = {"title": "The password is hunter2-ABC", "detail": "", "evidence": [5, 6]}
check("the line that proves a finding", story.proof({**f, "title": 'The password is "hunter2-ABC"'}, {5: "nothing", 6: "a\nb\npass = hunter2-ABC\nc"}), {"step": 6, "line": "pass = hunter2-ABC", "at": 2})
check("no proof, no line", story.proof(f, {}), None)
q = {"id": 1, "run_id": 2, "project_id": 3, "project": "p", "op": "serial_send", "device": "bench/serial:x", "risk": "write", "created": 1, "status": "pending", "scope": "once",
     "params": json.dumps({"data": "printenv\\r", "baud": 115200}), "summary": "Device: usb-FTDI_FT232R_USB_UART_A5028-if00-port0 (bench/serial:x)\nModel's reason: to read it"}
a = story.ask(q)
check("a question about the console", (a["say"], a["keys"], a["facts"], a["reason"], a["can_run"]),
      ("It wants to type this on the console:", [{"text": "printenv"}, {"key": "Enter"}], ["Through FTDI FT232R USB UART at 115200 baud. Nothing else is sent."], "to read it", True))
check("a question with broken data still shows", story.ask({**q, "op": "swd_program", "params": "{", "summary": None})["say"], "It wants to program the chip. The current contents are saved first.")
check("a question from a connected server", (lambda x: (x["say"], x["can_run"]))(story.ask({**q, "risk": "mcp", "op": "find_note", "device": "notes"})), ("It wants to use find_note on notes:", True))
check("how long runs take", (story.usual([60, 60, 60]), story.usual([None, 0, 60, 120, 180, 240])), (None, [120, 240]))
check("why a run stopped", [(story.stopped(*x) or {}).get("text") for x in (("done", None), ("cancelled", None), ("failed", "reached the 40-turn limit"), ("failed", "odd"))],
      [None, "You stopped this one.", "It used all 40 turns before it had an answer.", "This one failed."])

# ---------------------------------------------------------------- the pages, from a small database
now = time.time()
A, B = (db.ex("INSERT INTO projects(name,created,model,num_ctx) VALUES(?,?,'m',32768)", n, now) for n in ("Router", "bench uart"))
ids = {}
for pid, name in ((A, "one"), (A, "two"), (B, "three")):
    rid = ids[name] = db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,status,answer,created,started,finished) VALUES(?,?,'m',32768,'done',?,?,?,?)",
                            pid, name, "The name is Lumenet AX1800. It says so early.", now, now, now + 60)
    for i in range(3):
        ids[name, i] = db.ex("INSERT INTO steps(run_id,kind,tool,args,content,created) VALUES(?,'tool_result','search',?,?,?)", rid, '{"pattern": "Lumenet"}', "2 hits\nLumenet AX1800", now + i)
db.ex("INSERT INTO findings(project_id,run_id,title,detail,evidence,confidence,created) VALUES(?,?,?,?,?,?,?)", A, ids["two"], "It is a Lumenet AX1800", "see `Lumenet AX1800`", json.dumps([ids["two", 1], ids["two", 2]]), "medium", now)
check("steps count from 1 in every run", [pages.numbers(A)[ids[k]]["n"] for k in (("one", 0), ("one", 2), ("two", 0))], [1, 3, 1])
p = db.one("SELECT * FROM projects WHERE id=?", A)
p["runs"] = db.q("SELECT * FROM runs WHERE project_id=? ORDER BY id", A)
p["findings"] = [{**x, "evidence": json.loads(x["evidence"])} for x in db.q("SELECT * FROM findings WHERE project_id=?", A)]
p = pages.project(p)
check("a project: headline, proof, other steps", (p["runs"][1]["head"], p["findings"][0]["proof"]["n"], p["findings"][0]["proof"]["line"], p["findings"][0]["unsure"], [x["n"] for x in p["findings"][0]["also"]], p["unseen"], p["made"]),
      ("The name is Lumenet AX1800. It says so early.", 2, "Lumenet AX1800", True, [3], True, False))
h = pages.home()
check("Home: new results, benchmarks left out", ([x["project"] for x in h["done"]], h["fresh"]), (["Router"], True))
pages.seen(A)
check("Home: seen is no longer new", (pages.home()["fresh"], [x["unseen"] for x in pages.projects() if x["id"] == A]), (False, [False]))
db.ex("UPDATE projects SET trashed=? WHERE id=?", now, A)
check("the trash hides a project everywhere", ([x["name"] for x in pages.projects()], [x["name"] for x in pages.projects(trash=True)], pages.home()["done"]), (["bench uart"], ["Router"], []))
check("one step in full", (lambda x: (x["say"], x["ok"], [m["line"] for m in x["marks"]]))(pages.step(ids["two", 1])), ("Searched every file for “Lumenet”", True, [1]))
check("a run told as a story", [r["kind"] for r in pages.run_story(ids["one"])["rows"]], ["steps"])
check("things that are not there", (pages.step(99999), pages.run_story(99999)), (None, None))
db.ex("INSERT INTO approvals(run_id,project_id,op,device,risk,params,summary,status,scope,created) VALUES(?,?,'serial_send','bench/serial:x','write',?,'','denied','once',?)", ids["one"], A, '{"data": "help\\\\r"}', now)
check("the hardware log says what you answered", [(x["say"], x["how"]) for x in pages.hardware_log()], [("Asked to type help on the console", "you said no")])

print("\nall passed" if not fail else f"\n{fail} FAILED")
raise SystemExit(bool(fail))
