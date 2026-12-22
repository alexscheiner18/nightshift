"""Lockdown: for a project the user switched it on for, a tool call sees only that project.

Runs in the sandbox container. runner.py starts this file as a new process for every tool call of a locked project:
- Landlock (a Linux kernel feature that needs no privileges) limits the process, and everything it starts, to the
  installed programs, this project's files (read-only), added tools, its own job folder, /tmp and a private work
  area (/jobs/locked/<project>). It cannot be lifted from inside. The database, other projects and other
  projects' tool results cannot be opened.
- Before and after the call, every other process in the container is stopped and /tmp is emptied, so nothing is
  left running or lying around between projects.
- If any of this cannot be set up, the tool does not run.

Not covered by Landlock: a program can still tell whether a path it guesses exists (and its size), and change
permissions of files the sandbox user owns in the shared work area. It cannot read them."""
import ctypes
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

STATE = Path("/jobs/locked")
MIN_ABI = 6    # 6 also keeps signals and abstract sockets inside
RESULT_CAP = 64 << 20

_READ = 1 | 4 | 8                  # execute, read files, list folders
_ALL = (1 << 16) - 1               # every file right up to ABI 5
_PROC = _READ | 2 | 16384          # /proc/self/... settings; other processes' files stay closed (ptrace rule)
_CREATE, _ADD, _RESTRICT = 444, 445, 446


class LockError(Exception):
    pass


class _Ruleset(ctypes.Structure):
    _fields_ = [("fs", ctypes.c_uint64), ("net", ctypes.c_uint64), ("scoped", ctypes.c_uint64)]


_libc = ctypes.CDLL(None, use_errno=True)
_libc.syscall.restype = ctypes.c_long


def _sys(what: str, *args) -> int:
    r = _libc.syscall(*args)
    if r < 0:
        raise LockError(f"{what}: {os.strerror(ctypes.get_errno())}")
    return r


def restrict(pid: int, job: Path):
    """Limit this process and all its future children. Call before any thread starts."""
    abi = _sys("Landlock is not available", _CREATE, None, ctypes.c_size_t(0), ctypes.c_uint32(1))
    if abi < MIN_ABI:
        raise LockError(f"the server's kernel is too old for lockdown (Landlock {abi}, needs {MIN_ABI})")
    attr = _Ruleset(_ALL, 0, 3)
    rs = _sys("create rules", _CREATE, ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint32(0))

    def allow(path, access, needed=True):
        try:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as e:
            if needed:
                raise LockError(f"{path}: {e.strerror}")
            return
        rule = struct.pack("=Qi", access, fd)     # struct landlock_path_beneath_attr (packed)
        _sys(f"allow {path}", _ADD, rs, 1, rule, ctypes.c_uint32(0))
        os.close(fd)

    for d in sorted(Path("/").iterdir()):   # the installed system; the shared volumes are never on this list
        if d.is_symlink() or not d.is_dir() or d.name in ("data", "jobs", "secrets", "tmp", "dev", "proc", "root", "home"):
            continue
        allow(d, _READ)
    allow("/dev", _ALL)
    allow("/proc", _PROC)
    allow("/tmp", _ALL)
    allow(job, _ALL)
    allow(STATE / str(pid), _ALL)
    allow(f"/data/projects/{pid}", _READ, needed=False)
    allow("/data/addons", _READ, needed=False)
    if _libc.prctl(38, 1, 0, 0, 0):
        raise LockError("no_new_privs could not be set")
    _sys("apply rules", _RESTRICT, rs, ctypes.c_uint32(0))
    os.close(rs)


# ---------------------------------------------------------------- runner side

def _others() -> list[int]:
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit() and int(p.name) != os.getpid():
            try:
                if (p / "stat").read_text().rpartition(")")[2].split()[0] not in "ZX":
                    out.append(int(p.name))
            except (OSError, IndexError):
                pass
    return out


def clean():
    """Stop every other process in the container and empty /tmp."""
    if os.getpid() != 1:
        raise LockError("lockdown needs the sandbox runner to be the container's first process")
    end = time.time() + 10
    while True:
        try:
            os.kill(-1, signal.SIGKILL)    # everything except this process
        except ProcessLookupError:
            pass
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass
        if not _others():
            break
        if time.time() > end:
            raise LockError("a leftover process could not be stopped")
        time.sleep(0.05)
    for x in Path("/tmp").iterdir():
        if x.is_dir() and not x.is_symlink():
            shutil.rmtree(x, onexc=lambda f, p, e: None)
        else:
            x.unlink(missing_ok=True)
    left = [x for x in Path("/tmp").iterdir()]
    for x in left:   # folders a program made unreadable
        subprocess.run(["chmod", "-R", "u+rwx", "--", str(x)], capture_output=True)
        shutil.rmtree(x, ignore_errors=True)
    if any(Path("/tmp").iterdir()):
        raise LockError("/tmp could not be emptied")


def run(job: dict, d: Path) -> dict:
    """Run one job locked down; returns its result."""
    pid = int(job["pid"])
    state = STATE / str(pid)
    (state / "home").mkdir(parents=True, exist_ok=True)
    clean()
    env = dict(os.environ, REBENCH_STATE=str(state), HOME=str(state / "home"),
               JAVA_TOOL_OPTIONS=f"-Djava.io.tmpdir=/tmp -Duser.home={state}/home")
    rd, wr = os.pipe()
    chunks, size = [], 0

    def read():
        nonlocal size
        while b := os.read(rd, 1 << 16):
            size += len(b)
            if size <= RESULT_CAP:
                chunks.append(b)
    try:
        p = subprocess.Popen([sys.executable, str(Path(__file__)), str(d), str(wr)], env=env, pass_fds=[wr],
                             stdin=subprocess.DEVNULL, cwd="/")
        os.close(wr)
        t = threading.Thread(target=read, daemon=True)
        t.start()
        while p.poll() is None:
            if not d.exists():    # the app gave up waiting
                break
            time.sleep(0.1)
        clean()                   # also closes any copy of the pipe a leftover program held
        t.join(10)
    finally:
        os.close(rd)
    if size > RESULT_CAP:
        return {"ok": False, "error": "the tool's result was too large"}
    try:
        res = json.loads(b"".join(chunks))
        return {"ok": bool(res.get("ok")), "output": str(res.get("output") or ""), "error": str(res.get("error") or "")}
    except (ValueError, AttributeError):
        return {"ok": False, "error": f"the tool stopped without a result (exit code {p.poll()})"}


def main():
    d, fd = Path(sys.argv[1]), int(sys.argv[2])
    os.set_inheritable(fd, False)
    job = json.loads((d / "job.taken").read_text())
    try:
        restrict(int(job["pid"]), d)
    except LockError as e:
        res = {"ok": False, "error": f"lockdown could not be applied, so the tool did not run: {e}"}
    else:
        from runner import execute    # only now, so all tool code runs inside the limits
        res = execute(job, d / "out", d / "work")
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(res))


if __name__ == "__main__":
    main()
