"""Entry point of the rebench-sandbox container: executes tool jobs from /jobs/q.

This container has no network, a read-only root filesystem and read-only project files.
Jobs run one at a time; radare2 sessions persist between jobs. Jobs of a project the user locked down
run in a separate, restricted process (lockdown.py)."""
import json
import os
import shutil
import signal
import threading
import time
import traceback
from pathlib import Path

import lockdown
import tools_impl

JOBS = Path("/jobs/q")
HEARTBEAT = Path("/jobs/heartbeat")


def heartbeat():
    while True:
        HEARTBEAT.write_text(str(time.time()))
        time.sleep(5)


def execute(job: dict, out: Path, work: Path) -> dict:
    try:
        fn = tools_impl.IMPL[job["tool"]]
        return {"ok": True, "output": fn(int(job["pid"]), job.get("args") or {}, out, work)}
    except KeyError as e:
        return {"ok": False, "error": f"missing argument or unknown tool: {e}"}
    except tools_impl.ToolError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}"}


def write_result(d: Path, res: dict):
    """The tool could write in this folder, so clear anything it left in the way and never write through a link."""
    if d.exists():
        os.chmod(d, 0o700)
    tmp, final = d / "result.json.tmp", d / "result.json"
    for x in (tmp, final):
        if x.is_dir() and not x.is_symlink():
            shutil.rmtree(x, ignore_errors=True)
        else:
            x.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as f:
        f.write(json.dumps(res))
    os.replace(tmp, final)


def reap():
    """Programs whose parent has ended become children of this process (the container's first one). Collect the
    finished ones: they would add up until the container's process limit is reached and no tool can start."""
    try:
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
    except ChildProcessError:
        pass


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
    if job.get("locked"):
        tools_impl.R2.close()
        try:
            res = lockdown.run(job, d)
        except Exception as e:
            res = {"ok": False, "error": f"lockdown could not be applied, so the tool did not run: {e}"}
        res["locked"] = True
    else:
        res = execute(job, out, work)
    shutil.rmtree(work, ignore_errors=True)
    res["seconds"] = round(time.time() - t0, 2)
    write_result(d, res)
    print(f"{job['tool']} pid={job['pid']}{' locked' if job.get('locked') else ''} ok={res['ok']} {res['seconds']}s", flush=True)


def main():
    signal.signal(signal.SIGINT, lambda *_: None)   # a program under test must not be able to stop the runner
    JOBS.mkdir(parents=True, exist_ok=True)
    (tools_impl.STATE / "home").mkdir(exist_ok=True)   # Ghidra needs its home folder to exist
    for stale in JOBS.iterdir():  # leftovers from a previous crash
        shutil.rmtree(stale, ignore_errors=True)
    threading.Thread(target=heartbeat, daemon=True).start()
    print("sandbox runner ready", flush=True)
    while True:
        jobs = sorted(JOBS.glob("*/job.json"), key=lambda p: p.stat().st_mtime)
        if not jobs:
            reap()
            time.sleep(0.15)
            continue
        try:
            handle(jobs[0].parent)
        except Exception as e:  # e.g. the app gave up and removed the job folder
            print(f"job {jobs[0].parent.name} abandoned: {e}", flush=True)


if __name__ == "__main__":
    main()
