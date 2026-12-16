"""App-side client for the rebench-sandbox container.

The two containers share only the /jobs volume. A job is a folder with job.json; the
sandbox runner writes result.json and any output files under out/, which mirror the
project folder and are copied into it here."""
import json
import os
import shutil
import time
import uuid
from pathlib import Path

import db

JOBS = Path("/jobs/q")
HEARTBEAT = Path("/jobs/heartbeat")


class SandboxError(Exception):
    pass


def alive() -> bool:
    try:
        return time.time() - HEARTBEAT.stat().st_mtime < 30
    except FileNotFoundError:
        return False


def call(pid: int, tool: str, args: dict, timeout: int) -> str:
    if not alive():
        raise SandboxError("the analysis sandbox (rebench-sandbox container) is not running")
    jid = uuid.uuid4().hex
    d = JOBS / jid
    d.mkdir(parents=True)
    tmp = d / "job.json.tmp"
    tmp.write_text(json.dumps({"id": jid, "pid": pid, "tool": tool, "args": args, "created": time.time()}))
    os.replace(tmp, d / "job.json")
    deadline = time.time() + timeout
    try:
        while not (d / "result.json").exists():
            if time.time() > deadline:
                raise SandboxError(f"{tool} did not finish within {timeout}s")
            if not alive():
                raise SandboxError("the analysis sandbox stopped while running this tool")
            time.sleep(0.2)
        res = json.loads((d / "result.json").read_text())
        out = d / "out"
        if out.exists() and any(out.iterdir()):
            shutil.copytree(out, db.project_dir(pid), dirs_exist_ok=True)
        if not res.get("ok"):
            raise SandboxError(res.get("error") or "unknown sandbox error")
        return res.get("output") or "(no output)"
    finally:
        shutil.rmtree(d, ignore_errors=True)
