"""Alerts to the user's own devices, through a private Discord channel (a webhook).

A small watcher reads the database every few seconds and sends one short message when a run finishes or
fails, when the model waits for a hardware approval, or when selfcheck.py found a problem with the server. It never
touches the agent loop, and it sends only the project name and what happened: no questions, answers, findings, files or
device names.

The webhook link is a secret (whoever has it can post to the channel). It lives in its own volume that the
tool sandbox does not mount, and no API call returns it."""
import asyncio
import os
import re
import time
from pathlib import Path

import httpx

import agent
import db
import selfcheck  # noqa: F401  (makes the table _due() reads)

SECRET = Path(os.environ.get("SECRETS_DIR", "/secrets")) / "discord_webhook"
DISCORD = os.environ.get("DISCORD_URL", "https://discord.com")   # only changed for tests
UA = {"User-Agent": "RE-Bench (self-hosted, 1.0)"}
LINK_RE = re.compile(r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com(/api/(?:v\d+/)?webhooks/\d+/[\w-]+)/?")
KINDS = ("done", "failed", "approval", "server")
EVERY = 3               # seconds between looks at the database
GIVE_UP = 15 * 60       # keep trying this long when Discord or the internet is down
APPROVAL_TIMEOUT = 30 * 60

db.ex("CREATE TABLE IF NOT EXISTS notify_log(kind TEXT NOT NULL, ref INTEGER NOT NULL, status TEXT NOT NULL, "
      "created REAL NOT NULL, PRIMARY KEY(kind, ref))")

_problem = {"text": ""}  # last delivery problem, shown on the Alerts page


class NotifyError(Exception):
    """gone: the link itself is dead, retrying cannot help. wait: seconds to hold off."""
    def __init__(self, text: str, gone: bool = False, wait: float = 20):
        super().__init__(text)
        self.gone, self.wait = gone, wait


# ---------------------------------------------------------------- settings

def _get(key: str, default: str = "") -> str:
    r = db.one("SELECT value FROM settings WHERE key=?", "notify_" + key)
    return r["value"] if r else default


def _set(key: str, value: str):
    db.ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
          "notify_" + key, value)


def _path() -> str:
    try:
        return SECRET.read_text().strip()
    except OSError:
        return ""


def state() -> dict:
    last = db.one("SELECT max(created) AS t FROM notify_log WHERE status='sent'")
    return {"configured": bool(_path()), "problem": _problem["text"], "last_sent": last["t"],
            "hide_names": _get("hide_names", "0") == "1", "link": _get("link"),
            **{k: _get(k, "1") == "1" for k in KINDS}}


def save(webhook: str | None = None, link: str | None = None, **switches):
    if link is not None:
        link = link.strip().rstrip("/")
        if link and not re.fullmatch(r"https?://[\w.\-\[\]:]+", link):
            raise ValueError("RE Bench address: like http://10.0.0.5:8095")
        _set("link", link)
    if webhook and webhook.strip():
        m = LINK_RE.fullmatch(webhook.strip())
        if not m:
            raise ValueError("that is not a Discord webhook link (it starts with https://discord.com/api/webhooks/)")
        try:
            SECRET.parent.mkdir(parents=True, exist_ok=True)
            tmp = SECRET.with_suffix(".new")
            tmp.unlink(missing_ok=True)
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                f.write(m.group(1))
            tmp.replace(SECRET)
        except OSError as e:
            raise ValueError(f"could not store the link on the server ({e.strerror})")
        _set("since", str(time.time()))   # nothing from before this moment is announced
        _problem["text"] = ""
    for k, v in switches.items():
        if v is not None and k in (*KINDS, "hide_names"):
            _set(k, "1" if v else "0")


def forget():
    SECRET.unlink(missing_ok=True)
    _problem["text"] = ""


# ---------------------------------------------------------------- sending

async def send(text: str):
    path = _path()
    if not path:
        raise NotifyError("no Discord link saved", gone=True)
    try:
        async with httpx.AsyncClient(timeout=10, headers=UA) as c:
            # allowed_mentions: a project called "@everyone" must not ping anyone
            r = await c.post(DISCORD + path, json={"content": text[:1900], "allowed_mentions": {"parse": []}})
    except httpx.HTTPError as e:   # the type only: the message can contain the link
        raise NotifyError(f"could not reach Discord ({type(e).__name__})")
    if r.status_code in (200, 204):
        return
    if r.status_code in (401, 403, 404):
        raise NotifyError("Discord no longer accepts this link. Make a new webhook and paste it here.", gone=True)
    if r.status_code == 429:
        try:
            wait = float(r.headers.get("retry-after", 20))
        except ValueError:
            wait = 20
        raise NotifyError("Discord asked RE Bench to slow down", wait=min(max(wait, 1), 300))
    raise NotifyError(f"Discord answered with error {r.status_code}")


def _name(project: str) -> str:
    if _get("hide_names", "0") == "1":
        return "A project"
    return "**" + re.sub(r"([\\*_~`|>#\[\]()<:])", r"\\\1", " ".join(project.split())) + "**"


def _open(pid: int, rid: int) -> str:
    base = _get("link")
    return f"\n<{base}/#/p/{pid}/r/{rid}>" if base else ""


def _setup() -> str:
    base = _get("link")
    return f"\n<{base}/#/setup>" if base else ""


def _took(s: float) -> str:
    m = round(s / 60)
    return "under a minute" if m < 1 else f"{m} min" if m < 60 else f"{m // 60} h {m % 60} min"


async def test():
    base = _get("link")
    await send("👋 RE Bench alerts are working." + (f"\n<{base}/>" if base else ""))
    _problem["text"] = ""


# ---------------------------------------------------------------- the watcher

def _due() -> list[tuple[str, int, str, float]]:
    """(kind, id, message, when it happened) for everything not handled yet, approvals first, then problems with the server."""
    since, now, out = float(_get("since", "0") or 0), time.time(), []

    def skip(kind, ref, why):
        db.ex("INSERT OR IGNORE INTO notify_log VALUES(?,?,?,?)", kind, ref, why, now)

    for a in db.q("SELECT a.id, a.run_id, a.project_id, a.created, a.risk, p.name FROM approvals a "
                  "JOIN runs r ON r.id=a.run_id JOIN projects p ON p.id=a.project_id "
                  "WHERE a.status='pending' AND r.status='running' AND a.created>? AND NOT EXISTS "
                  "(SELECT 1 FROM notify_log n WHERE n.kind='approval' AND n.ref=a.id) ORDER BY a.id", since):
        left = round((a["created"] + APPROVAL_TIMEOUT - now) / 60)
        if _get("approval", "1") != "1" or a["name"].startswith("bench ") or left < 1:
            skip("approval", a["id"], "skipped")
            continue
        out.append(("approval", a["id"], f"✋ {_name(a['name'])} needs your OK to use {'an MCP tool' if a['risk'] == 'mcp' else 'your virtual machine' if a['risk'] == 'vm' else 'hardware'}. {left} min left."
                    + _open(a["project_id"], a["run_id"]), a["created"]))
    for t in db.q("SELECT t.id, t.title, t.text, t.help, t.began FROM troubles t WHERE t.ended IS NULL AND t.began>? AND NOT EXISTS "
                  "(SELECT 1 FROM notify_log n WHERE n.kind='server' AND n.ref=t.id) ORDER BY t.id", since):
        if _get("server", "1") != "1":
            skip("server", t["id"], "skipped")
            continue
        out.append(("server", t["id"], f"⚠️ **{t['title']}.** {t['text']}\nWhat helps: {t['help']}" + _setup(), t["began"]))
    for r in db.q("SELECT r.id, r.project_id, r.status, r.started, r.finished, r.title, p.name, p.rebuild FROM runs r "
                  "JOIN projects p ON p.id=r.project_id WHERE r.status IN ('done','failed') AND r.finished>? AND NOT "
                  "EXISTS (SELECT 1 FROM notify_log n WHERE n.kind='run' AND n.ref=r.id) ORDER BY r.id", since):
        if _get(r["status"], "1") != "1" or r["name"].startswith("bench "):
            skip("run", r["id"], "skipped")
            continue
        if r["rebuild"]:   # a clean-room rebuild goes straight on to its build run: only that one is "done"
            if r["id"] in agent.LIVE:
                continue   # still wrapping up; whether a build run follows is not known yet
            if db.one("SELECT id FROM steps WHERE run_id=? AND kind='status' AND meta LIKE '%\"next_run\"%'", r["id"]):
                skip("run", r["id"], "skipped")
                continue
        took = f" (took {_took(r['finished'] - r['started'])})" if r["started"] else ""
        what = "✅ {} is done" if r["status"] == "done" else "❌ {} failed"
        step = re.match(r"Step \d+ of \d+", r["title"] or "")         # only the number: what the step is about stays here
        out.append(("run", r["id"], what.format(_name(r["name"]) + (", " + step[0].lower() if step else "")) + took + "." + _open(r["project_id"], r["id"]),
                    r["finished"]))
    return out


async def watch():
    while True:
        pause = EVERY
        try:
            if _path():
                for kind, ref, text, when in _due():
                    try:
                        await send(text)
                        status = "sent"
                        _problem["text"] = ""
                    except NotifyError as e:
                        _problem["text"] = str(e)
                        if not e.gone and time.time() - when < GIVE_UP:
                            pause = e.wait
                            break   # try again after a pause
                        status = "failed"
                    db.ex("INSERT OR REPLACE INTO notify_log VALUES(?,?,?,?)", kind, ref, status, time.time())
        except Exception as e:  # alerts must never take the app down
            _problem["text"] = f"internal error: {type(e).__name__}"
        await asyncio.sleep(pause)
