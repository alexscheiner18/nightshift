"""Entry point of the rebench-sandbox container: executes tool jobs from /jobs/q.

This container has no network, a read-only root filesystem and read-only project files.
Jobs run one at a time; radare2 sessions persist between jobs."""
import json
import os
import shutil
import threading
import time
import traceback
from pathlib import Path

import tools_impl

JOBS = Path("/jobs/q")
HEARTBEAT = Path("/jobs/heartbeat")


def heartbeat():
    while True:
        HEARTBEAT.write_text(str(time.time()))
        time.sleep(5)


def handle(d: Path):
    taken = d / "job.taken"
    try:
        os.replace(d / "job.json", taken)
    except FileNotFoundError:
        return
    job = json.loads(taken.read_text())
    out, work = d / "out", d / "work"
    out.mkdir(exist_ok=True)
    work.mkdir(exist_ok=True)
    t0 = time.time()
    try:
        fn = tools_impl.IMPL[job["tool"]]
        res = {"ok": True, "output": fn(int(job["pid"]), job.get("args") or {}, out, work)}
    except KeyError as e:
        res = {"ok": False, "error": f"missing argument or unknown tool: {e}"}
    except tools_impl.ToolError as e:
        res = {"ok": False, "error": str(e)}
    except Exception as e:
        res = {"ok": False, "error": f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}"}
    shutil.rmtree(work, ignore_errors=True)
    res["seconds"] = round(time.time() - t0, 2)
    tmp = d / "result.json.tmp"
    tmp.write_text(json.dumps(res))
    os.replace(tmp, d / "result.json")
    print(f"{job['tool']} pid={job['pid']} ok={res['ok']} {res['seconds']}s", flush=True)


def main():
    JOBS.mkdir(parents=True, exist_ok=True)
    for stale in JOBS.iterdir():  # leftovers from a previous crash
        shutil.rmtree(stale, ignore_errors=True)
    threading.Thread(target=heartbeat, daemon=True).start()
    print("sandbox runner ready", flush=True)
    while True:
        jobs = sorted(JOBS.glob("*/job.json"), key=lambda p: p.stat().st_mtime)
        if not jobs:
            time.sleep(0.15)
            continue
        try:
            handle(jobs[0].parent)
        except Exception as e:  # e.g. the app gave up and removed the job folder
            print(f"job {jobs[0].parent.name} abandoned: {e}", flush=True)


if __name__ == "__main__":
    main()
