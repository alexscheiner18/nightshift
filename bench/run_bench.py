#!/usr/bin/env python3
"""Run the benchmark cases against RE Bench and grade them automatically.

usage: bench/run_bench.py --model qwen3.5:35b-a3b-q4_K_M [--ctx 65536] [--gpu 38]
                          [--cases license,implant] [--url http://localhost:8095]

Each case gets a fresh project (so no earlier findings leak in). A case passes when every
expected string appears in the final answer or the recorded findings. Results go to
bench/results/<timestamp>-<model>.json and a table is printed. Stdlib only."""
import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent


def call(base, method, path, body=None, form_file=None):
    headers, data = {}, None
    if form_file:
        b = uuid.uuid4().hex
        content = Path(form_file).read_bytes()
        data = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{Path(form_file).name}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n").encode() + content + f"\r\n--{b}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={b}"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"null")


def grade_html(base, pid, spec, image):
    """For 'build a tool' cases: run the model's HTML tool on hidden inputs in a headless browser."""
    tree = call(base, "GET", f"/api/projects/{pid}/tree")
    html = [f for f in tree if f["path"].startswith("out/") and f["path"].lower().endswith((".html", ".htm"))]
    if not html:
        return {"pass": False, "why": "no HTML file in out/"}
    f = max(html, key=lambda x: x["size"])
    d = tempfile.mkdtemp(prefix="grade-")
    try:
        os.chmod(d, 0o755)
        with urllib.request.urlopen(f"{base}/api/projects/{pid}/raw?path={urllib.parse.quote(f['path'])}") as r:
            Path(d, "tool.html").write_bytes(r.read())
        tests = []
        for i, t in enumerate(spec["tests"]):
            shutil.copy(HERE / t["file"], Path(d, f"in{i}.bin"))
            tests.append({"file": f"/t/in{i}.bin", "expect": t["expect"]})
        Path(d, "tests.json").write_text(json.dumps(tests))
        shutil.copy(HERE / "grade_html.py", Path(d, "grade_html.py"))
        for x in Path(d).iterdir():
            os.chmod(x, 0o644)
        r = subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{d}:/t:ro",
                            "-e", "PLAYWRIGHT_BROWSERS_PATH=/opt/pw", "--entrypoint", "/venv/bin/python",
                            image, "/t/grade_html.py", "/t/tool.html", "/t/tests.json"],
                           capture_output=True, text=True, timeout=300)
        try:
            rep = json.loads(r.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"pass": False, "why": "grader crashed: " + (r.stderr or r.stdout)[-500:]}
        rep["file"] = f["path"]
        return rep
    finally:
        shutil.rmtree(d, ignore_errors=True)


def grade_app(base, pid, spec, image):
    """For Creator cases: unpack the app the model built and run hidden tests on it (no network)."""
    import io
    import zipfile
    d = tempfile.mkdtemp(prefix="gradeapp-")
    try:
        with urllib.request.urlopen(f"{base}/api/projects/{pid}/app.zip") as r:
            z = zipfile.ZipFile(io.BytesIO(r.read()))
        top = os.path.join(d, "w")
        z.extractall(top)
        inner = [x for x in os.listdir(top)]
        app = os.path.join(top, inner[0]) if len(inner) == 1 else top
        Path(d, "spec.json").write_text(json.dumps(spec))
        shutil.copy(HERE / "grade_app.py", Path(d, "grade_app.py"))
        for root, dirs, files in os.walk(d):
            for x in dirs:
                os.chmod(os.path.join(root, x), 0o777)
            for x in files:
                os.chmod(os.path.join(root, x), 0o666)
        os.chmod(d, 0o777)
        rel = os.path.relpath(app, d)
        r = subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{d}:/t",
                            "-e", "PLAYWRIGHT_BROWSERS_PATH=/opt/pw", "--entrypoint", "/venv/bin/python",
                            image, "/t/grade_app.py", f"/t/{rel}", "/t/spec.json"],
                           capture_output=True, text=True, timeout=600)
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"pass": False, "why": "grader crashed: " + (r.stderr or r.stdout)[-500:]}
    except Exception as e:
        return {"pass": False, "why": f"could not fetch the app: {e}"}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def run_case(base, case, model, ctx, gpu, timeout, image="rebench:latest"):
    body = {"name": f"bench {case['id']} · {model}", "model": model, "num_ctx": ctx}
    if case.get("app"):
        body.update(kind="app", platform=case["app"]["platform"], rebuild=bool(case["app"].get("rebuild")))
    p = call(base, "POST", "/api/projects", body)
    pid = p["id"]
    if gpu is not None:
        call(base, "PATCH", f"/api/projects/{pid}", {"num_gpu": gpu})
    for f in case["files"]:
        call(base, "POST", f"/api/projects/{pid}/files", form_file=HERE / f)
    if case.get("hardware"):  # devices on the (test) hardware bridge this project may use
        # device ids are "<bridge>/<device>"; cases name the device only and take it from whichever bridge has it
        have = {}
        for d in call(base, "GET", "/api/hardware").get("devices", []):
            have.setdefault(d["id"].split("/", 1)[-1], d)
        missing = [d for d in case["hardware"] if d not in have]
        if missing:
            return {"case": case["id"], "pass": False, "status": "skipped", "error": f"bridge lacks {missing}",
                    "missing": [], "seconds": 0, "tool_calls": 0, "tool_errors": 0, "verified_by_running": False}
        call(base, "PUT", f"/api/projects/{pid}/hardware", {"devices": [have[d] for d in case["hardware"]]})
    rid = call(base, "POST", f"/api/projects/{pid}/runs", {"prompt": case["prompt"]})["id"]
    t0 = time.time()
    approvals = {}
    first = None   # the spec run of a clean-room rebuild (the build run follows it)
    while True:
        r = call(base, "GET", f"/api/runs/{rid}")
        for s in r["steps"]:  # play the user: approve (or deny) what the model asks for
            aid = (s.get("meta") or {}).get("approval_id") if s["kind"] == "approval" else None
            if aid and aid not in approvals:
                d = case.get("approve", "approve")
                call(base, "POST", f"/api/approvals/{aid}", {"decision": d, "scope": "once"})
                approvals[aid] = f"{s['tool']}: {d}"
        if r["status"] not in ("queued", "running"):
            nxt = next((s["meta"]["next_run"] for s in r["steps"] if (s.get("meta") or {}).get("next_run")), None)
            if nxt and r["status"] == "done":   # clean-room rebuild: the build run follows the spec run
                first = r
                rid = nxt
                continue
            break
        if time.time() - t0 > timeout:
            call(base, "POST", f"/api/runs/{rid}/cancel")
            time.sleep(3)
            r = call(base, "GET", f"/api/runs/{rid}")
            r["error"] = (r.get("error") or "") + f" [bench timeout {timeout}s]"
            break
        time.sleep(5)
    proj = call(base, "GET", f"/api/projects/{pid}")
    findings = [f for f in proj["findings"] if f["run_id"] == rid]
    text = (r.get("answer") or "") + "\n" + "\n".join(f["title"] + "\n" + f["detail"] for f in findings)
    text += "\n" + re.sub(r"(?<=\d)[, \u00a0\u202f](?=\d{3}(?!\d))", "", text)       # "57,600" is 57600 too
    missing = [e for e in case.get("expect", []) if e not in text]
    graded = grade_html(base, pid, case["grade_html"], image) if case.get("grade_html") else None
    if graded is not None and not graded.get("pass"):
        missing.append("html tool failed hidden tests")
    if case.get("grade_app"):
        graded = grade_app(base, pid, case["grade_app"], image)
        if not graded.get("pass"):
            missing.append("app failed hidden tests")
    steps = (first["steps"] if first else []) + r["steps"]
    tools = [s["tool"] for s in steps if s["kind"] == "tool_call"]
    tps = [s["meta"]["gen_tps"] for s in steps if s.get("meta") and s["meta"].get("gen_tps")]
    return {
        "case": case["id"], "project": pid, "run": rid, "status": r["status"], "error": r.get("error"),
        "pass": r["status"] == "done" and not missing, "missing": missing,
        "seconds": round((r.get("finished") or time.time()) - ((first or r).get("started") or t0)),
        "tool_calls": len(tools), "tool_errors": sum(1 for s in steps if s["kind"] == "tool_error"),
        "tools_used": sorted(set(tools)),
        "verified_by_running": bool({"run", "gdb", "app_test", "browser_test"} & set(tools)),
        "findings": len(findings), "gen_tokens": r.get("gen_tokens"), "ctx_used": r.get("ctx_used"),
        "avg_tps": round(sum(tps) / len(tps), 1) if tps else None,
        **({"grade": graded} if graded is not None else {}),
        **({"approvals": list(approvals.values())} if approvals else {}),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--ctx", type=int, default=65536)
    ap.add_argument("--gpu", type=int, default=None)
    ap.add_argument("--cases", default="")
    ap.add_argument("--url", default="http://localhost:8095")
    ap.add_argument("--timeout", type=int, default=1800, help="seconds per case")
    a = ap.parse_args()
    cases = json.loads((HERE / "cases.json").read_text())
    if a.cases:
        want = set(a.cases.split(","))
        cases = [c for c in cases if c["id"] in want]
    results = []
    for c in cases:
        print(f"--> {c['id']}: {c['skill']}", flush=True)
        res = run_case(a.url, c, a.model, a.ctx, a.gpu, a.timeout)
        results.append(res)
        print(f"    {'PASS' if res['pass'] else 'FAIL'}  {res['seconds']}s  {res['tool_calls']} tools "
              f"({res['tool_errors']} errors)  verified={res['verified_by_running']}  "
              f"missing={res['missing']}  status={res['status']} {res['error'] or ''}", flush=True)
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    fn = out / f"{time.strftime('%Y%m%d-%H%M')}-{a.model.replace(':', '_').replace('/', '_')}.json"
    fn.write_text(json.dumps({"model": a.model, "ctx": a.ctx, "gpu": a.gpu, "results": results}, indent=2))
    passed = sum(r["pass"] for r in results)
    print(f"\n{a.model}: {passed}/{len(results)} passed, total {sum(r['seconds'] for r in results)}s -> {fn}")


if __name__ == "__main__":
    main()
