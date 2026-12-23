"""Checks what RE Bench says about a job that is running: the round, how long and how much the model has been thinking, and that a long file
doesn't look like a standstill (it only arrives once it is complete). With a pretend model, so it needs no network:
docker run --rm --network none --tmpfs /data:mode=1777 --tmpfs /tmp:mode=1777 -v <repo>/app:/app:ro -v <repo>/bench:/b:ro -w /app \\
  rebench:latest python3 /b/test_progress.py"""
import asyncio
import json
import sys
import threading
import time

sys.path.insert(0, "/app")

import httpx  # noqa: E402

import agent  # noqa: E402
import db  # noqa: E402
import main  # noqa: E402
import pages  # noqa: E402

failed = 0


def check(name, cond, extra=""):
    global failed
    print(("PASS " if cond else "FAIL ") + name + (f"  <{str(extra)[:700]}>" if not cond else ""), flush=True)
    failed += not cond


def new_run(kind="app", status="running"):
    pid = db.ex("INSERT INTO projects(name,created,model,num_ctx,kind,platform) VALUES('Factory',?,'m',32768,?,?)", time.time(), kind, "desktop" if kind == "app" else None)
    db.project_dir(pid).mkdir(parents=True, exist_ok=True)
    return pid, db.ex("INSERT INTO runs(project_id,prompt,model,num_ctx,status,created,started) VALUES(?,?,?,?,?,?,?)", pid, "Build it", "m", 32768, status, time.time(), time.time())


# ---------------------------------------------------------------- one answer: a thought, then a file that takes a while
class Stream(httpx.AsyncByteStream):
    def __init__(self, parts):
        self.parts = parts

    async def __aiter__(self):
        for wait, chunk in self.parts:
            await asyncio.sleep(wait)
            yield (json.dumps(chunk) + "\n").encode()


END = {"done": True, "message": {}, "prompt_eval_count": 100, "eval_count": 50, "prompt_eval_duration": 1e9, "eval_duration": 1e9}
CALL = {"message": {"tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "a.py", "content": "x"}}}]}}


async def answer(rid, parts, at):
    """Runs one turn against a pretend model server and looks at the page's words at the given moments. -> {moment: (say, far)}"""
    agent.client = httpx.AsyncClient(base_url="http://m", transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Stream(parts))))
    seen, t0 = {}, time.time()
    turn = asyncio.create_task(agent.chat_turn(rid, "m", 32768, [], False))
    for t in at:
        await asyncio.sleep(max(0, t0 + t - time.time()))
        lv = agent.LIVE.get(rid)
        seen[t] = (pages.doing(rid, lv), pages.progress(lv))
    res = await turn
    return seen, res

pages.QUIET = 0.5
pid, rid = new_run()
agent.live(rid, round=1, rounds=120)
word = {"message": {"thinking": "conveyor "}}                  # 9 characters
t0 = time.time()
seen, res = asyncio.run(answer(rid, [(0.3, word)] + [(0.001, word)] * 399 + [(1.6, CALL), (0, END)], [0.15, 0.95, 1.9]))
say, far = seen[0.15]
check("before the first word: it reads, since the start", say == "Reading what it has so far" and far["round"] == 1 and far["rounds"] == 120 and abs(far["since"] - t0) < 0.3 and far["words"] == 0, seen[0.15])
say, far = seen[0.95]
check("during a thought: since its first word, and about how many", say == "Thinking about where to start" and 0.2 < far["since"] - t0 < 0.6 and far["words"] == 600, (seen[0.95], far["since"] - t0))
say, far = seen[1.9]
check("a silent model that still works is writing a file or a command, since its last word", say == "Writing a file or a command" and far["since"] - t0 > 0.7 and far["words"] == 0, (seen[1.9], far["since"] - t0))
check("the answer itself is the same as before", len(res["thinking"]) == 3600 and res["tool_calls"][0]["function"]["name"] == "write_file" and res["stats"]["gen_tokens"] == 50, res["stats"])
agent.live(rid, phase="running tool", detail="write_file {}")
check("while a tool runs there is no thought to count", pages.progress(agent.LIVE[rid]) == {"round": 1, "rounds": 120, "since": None, "words": 0}, pages.progress(agent.LIVE[rid]))
check("a run from before this, or none at all", pages.progress(None) == {"round": None, "rounds": None, "since": None, "words": 0} and pages.doing(rid, None) == "Working")


# ---------------------------------------------------------------- the rounds of a whole run
async def nothing(*a, **k):
    return None


def whole(kind, answers):
    pid, rid = new_run(kind, "queued")
    rounds = []

    async def turn(run_id, model, num_ctx, messages, use_tools):
        lv = agent.LIVE[run_id]
        rounds.append((lv["round"], lv["rounds"]))
        stats = {"ctx_used": 100, "num_ctx": num_ctx, "gen_tokens": 1}
        if len(rounds) < answers:       # two steps in one round
            return {"thinking": "", "content": "", "stats": stats, "tool_calls": [{"function": {"name": "list_files", "arguments": {}}}] * 2}
        return {"thinking": "", "content": "All done.", "stats": stats, "tool_calls": []}
    agent.chat_turn, agent.ensure_loaded, agent.has_vision, agent.reflect, agent.pace = turn, nothing, nothing, nothing, nothing
    asyncio.run(agent.run_agent(rid))
    return rid, rounds

rid2, rounds = whole("app", 4)
steps = db.one("SELECT count(*) AS n FROM steps WHERE run_id=? AND kind='tool_call'", rid2)["n"]
check("building: round 1 to 4 of 120, with two steps in each", rounds == [(1, 120), (2, 120), (3, 120), (4, 120)] and steps == 6, (rounds, steps))
rid3, rounds = whole("re", 200)
check("taking apart: 80 rounds, and the extra ones for the answer don't count beyond that", rounds[0] == (1, 80) and rounds[79] == (80, 80) and max(rounds) == (80, 80) and len(rounds) <= 82, (rounds[:2], rounds[-3:], len(rounds)))


# ---------------------------------------------------------------- what the pages get
async def ask():
    agent.client = httpx.AsyncClient(base_url="http://m", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"models": [], "version": "1"})))
    db.ex("UPDATE runs SET status='done' WHERE status='running'")
    agent.LIVE.clear()
    pid, rid = new_run()
    agent.live(rid, phase="thinking", round=7, rounds=120, since=time.time() - 540, chars=42000, heard=time.time() + 60, thinking="...", text="", detail="")
    threading.Timer(1.2, lambda: db.ex("UPDATE runs SET status='done', finished=? WHERE id=?", time.time(), rid)).start()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://x", timeout=20) as c:
        host, home = (await c.get("/api/host")).json(), (await c.get("/api/home")).json()
        return host, home, (await c.get(f"/api/runs/{rid}/events")).text, rid

host, home, stream, rid = asyncio.run(ask())
b = next(x for x in host["busy"] if x["run_id"] == rid)
check("the bar at the top gets it", b["far"]["round"] == 7 and b["far"]["words"] == 7000 and 530 < time.time() - b["far"]["since"] < 560, b["far"])
live = next(x for x in home["live"] if x["run_id"] == rid)
check("Home gets it", live["far"]["rounds"] == 120 and live["far"]["words"] == 7000 and live["say"].startswith("Thinking"), live)
first = json.loads(stream.split("event: state\ndata: ")[1].split("\n")[0])
check("the project's own page gets it", first["far"]["round"] == 7 and first["far"]["words"] == 7000 and first["say"].startswith("Thinking"), first)

print("ALL PASSED" if not failed else f"{failed} FAILED")
sys.exit(bool(failed))
