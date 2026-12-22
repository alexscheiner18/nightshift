"""App-side client for the rebench-sandbox container.

The two containers share only the /jobs volume. A job is a folder with job.json; the
sandbox runner writes result.json and any output files under out/, which mirror the
project folder and are copied into it here.

The sandbox runs untrusted programs, so everything it leaves in a job folder is untrusted too: links are never
followed out of the job folder (this container can read the database and the secrets, the sandbox must not)."""
import errno
import json
import os
import shutil
import stat
import sqlite3
import time
import uuid
from pathlib import Path

import db

JOBS = Path("/jobs/q")
HEARTBEAT = Path("/jobs/heartbeat")


LOCKED = Path("/jobs/locked")     # private work areas of locked projects

try:
    db.ex("ALTER TABLE projects ADD COLUMN sandbox_locked INTEGER NOT NULL DEFAULT 0")
except sqlite3.OperationalError:
    pass  # already there


class SandboxError(Exception):
    pass


def locked(pid: int) -> bool:
    r = db.one("SELECT sandbox_locked FROM projects WHERE id=?", pid)
    return bool(r and r["sandbox_locked"])


def set_locked(pid: int, on: bool):
    """Applies from the next tool call, also in the middle of a run."""
    db.ex("UPDATE projects SET sandbox_locked=? WHERE id=?", 1 if on else 0, pid)


def forget(pid: int):
    """Remove a locked project's private work area (saved tool results; can be over 1 GB with Wine)."""
    shutil.rmtree(LOCKED / str(pid), ignore_errors=True)


_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def _open_inside(root: int, rel: str) -> int:
    """Open a regular file below the folder root without following any link."""
    *dirs, name = rel.split("/")
    fd = os.dup(root)
    try:
        for part in dirs:
            nxt = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = nxt
        f = os.open(name, _FILE, dir_fd=fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(os.fstat(f).st_mode):
        os.close(f)
        raise OSError(errno.EINVAL, "not a regular file")
    return f


def _source(root: int, rel: str, dirfd: int, name: str) -> int:
    """The file itself, or what a link inside the folder points to when that is also inside."""
    for _ in range(8):
        try:
            target = os.readlink(name, dir_fd=dirfd) if dirfd is not None else os.readlink(rel, dir_fd=root)
        except OSError:
            return _open_inside(root, rel)      # not a link
        rel = os.path.normpath(os.path.join(os.path.dirname(rel), target))
        if target.startswith("/") or rel == "." or rel.split("/")[0] == "..":
            break
        dirfd = None
    raise OSError(errno.ELOOP, "link leaves the folder")


def collect(out: Path, dest: Path) -> list[str]:
    """Copy a job's output files into the project. Returns what was left out."""
    skipped: list[str] = []
    try:
        root = os.open(out, _DIR)
    except FileNotFoundError:
        return skipped
    except OSError:
        return [out.name]   # swapped for a link
    try:
        for folder, dirs, files, dirfd in os.fwalk(".", dir_fd=root, follow_symlinks=False):
            base = os.path.normpath(folder)
            for name in list(dirs) + files:
                rel = os.path.normpath(os.path.join(base, name))
                to = dest / rel
                try:
                    if stat.S_ISDIR(os.stat(name, dir_fd=dirfd, follow_symlinks=False).st_mode):
                        to.mkdir(parents=True, exist_ok=True)
                        continue
                    with os.fdopen(_source(root, rel, dirfd, name), "rb") as src:
                        st = os.fstat(src.fileno())
                        if to.is_symlink():
                            to.unlink()
                        with open(to, "wb") as f:
                            shutil.copyfileobj(src, f, 1 << 20)
                        os.chmod(to, st.st_mode & 0o777 | 0o600)
                        os.utime(to, ns=(st.st_atime_ns, st.st_mtime_ns))
                except OSError as e:
                    if e.errno in (errno.ENOSPC, errno.EDQUOT):
                        raise SandboxError("the server's disk is full; the tool's files could not be saved")
                    skipped.append(rel.encode("utf-8", "replace").decode())
    finally:
        os.close(root)
    return skipped


def alive() -> bool:
    try:
        return time.time() - HEARTBEAT.stat().st_mtime < 30
    except FileNotFoundError:
        return False


def _ready(result: Path) -> bool:
    """The runner's result is a plain file; a tool may have put something else in its place, which the runner clears."""
    try:
        return stat.S_ISREG(os.lstat(result).st_mode)
    except OSError:
        return False


def call(pid: int, tool: str, args: dict, timeout: int) -> str:
    if not alive():
        raise SandboxError("the analysis sandbox (rebench-sandbox container) is not running")
    jid = uuid.uuid4().hex
    d = JOBS / jid
    lock = locked(pid)
    d.mkdir(parents=True)
    tmp = d / "job.json.tmp"
    tmp.write_text(json.dumps({"id": jid, "pid": pid, "tool": tool, "args": args, "created": time.time(), "locked": lock}))
    os.replace(tmp, d / "job.json")
    deadline = time.time() + timeout
    try:
        while not _ready(d / "result.json"):
            if time.time() > deadline:
                raise SandboxError(f"{tool} did not finish within {timeout}s")
            if not alive():
                raise SandboxError("the analysis sandbox stopped while running this tool")
            time.sleep(0.2)
        try:
            with os.fdopen(os.open(d / "result.json", _FILE), encoding="utf-8") as f:
                res = json.load(f)
        except (OSError, ValueError) as e:
            raise SandboxError(f"{tool} left an unreadable result ({type(e).__name__})")
        if lock and not res.get("locked"):
            raise SandboxError("this project is locked down, but the sandbox did not apply it; nothing was saved")
        skipped = collect(d / "out", db.project_dir(pid))
        if not res.get("ok"):
            raise SandboxError(res.get("error") or "unknown sandbox error")
        note = f"\n[{len(skipped)} links or special files were not saved, e.g. {skipped[0][:200]}]" if skipped else ""
        return (res.get("output") or "(no output)") + note
    finally:
        shutil.rmtree(d, ignore_errors=True)
