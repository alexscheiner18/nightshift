#!/usr/bin/env python3
"""Run the benchmark cases against RE Bench and grade them automatically.

usage: bench/run_bench.py --model qwen3.5:35b-a3b-q4_K_M [--ctx 65536] [--gpu 38]
                          [--cases license,implant] [--url http://localhost:8095]

Each case gets a fresh project (so no earlier findings leak in). A case passes when every
expected string appears in the final answer or the recorded findings. Results go to
bench/results/<timestamp>-<model>.json and a table is printed. Stdlib only."""
import argparse
import json
import time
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


def run_case(base, case, model, ctx, gpu, timeout):
    p = call(base, "POST", "/api/projects", {"name": f"bench {case['id']} · {model}", "model": model, "num_ctx": ctx})
    pid = p["id"]
    if gpu is not None:
        call(base, "PATCH", f"/api/projects/{pid}", {"num_gpu": gpu})
    for f in case["files"]:
        call(base, "POST", f"/api/projects/{pid}/files", form_file=HERE / f)
    rid = call(base, "POST", f"/api/projects/{pid}/runs", {"prompt": case["prompt"]})["id"]
    t0 = time.time()
    while True:
        r = call(base, "GET", f"/api/runs/{rid}")
        if r["status"] not in ("queued", "running"):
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
    missing = [e for e in case["expect"] if e not in text]
    steps = r["steps"]
    tools = [s["tool"] for s in steps if s["kind"] == "tool_call"]
    tps = [s["meta"]["gen_tps"] for s in steps if s.get("meta") and s["meta"].get("gen_tps")]
    return {
        "case": case["id"], "project": pid, "run": rid, "status": r["status"], "error": r.get("error"),
        "pass": r["status"] == "done" and not missing, "missing": missing,
        "seconds": round((r.get("finished") or time.time()) - (r.get("started") or t0)),
        "tool_calls": len(tools), "tool_errors": sum(1 for s in steps if s["kind"] == "tool_error"),
        "tools_used": sorted(set(tools)), "verified_by_running": "run" in tools or "gdb" in tools,
        "findings": len(findings), "gen_tokens": r.get("gen_tokens"), "ctx_used": r.get("ctx_used"),
        "avg_tps": round(sum(tps) / len(tps), 1) if tps else None,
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
