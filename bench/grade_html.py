#!/usr/bin/env python3
"""Runs inside the rebench image (headless Chromium, no network): loads a model-built HTML tool,
feeds it each hidden test file through its file input and checks the decoded text.
usage: grade_html.py <tool.html> <tests.json>   (tests: [{"file": path, "expect": [str, ...]}])"""
import json
import sys

from playwright.sync_api import sync_playwright

page_path, tests = sys.argv[1], json.load(open(sys.argv[2]))
report = {"tests": [], "errors": []}
with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"])

    def load():
        pg = b.new_page()
        pg.route("**/*", lambda r: r.continue_() if r.request.url.startswith(("file:", "data:", "blob:"))
                 else r.abort())
        pg.on("pageerror", lambda e: report["errors"].append(str(e)[:300]))
        pg.set_default_timeout(20000)
        pg.goto("file://" + page_path, wait_until="load")
        return pg

    try:
        pg = load()
        pg.wait_for_timeout(3000)
        report["on_load_text"] = pg.evaluate("() => document.body.innerText")[:3000]
        pg.close()
        for t in tests:
            pg = load()
            pg.set_input_files("input[type=file]", t["file"])
            pg.wait_for_timeout(5000)
            txt = pg.evaluate("() => document.body.innerText")
            report["tests"].append({"file": t["file"], "missing": [e for e in t["expect"] if e not in txt],
                                    "text": txt[:1500]})
            pg.close()
    except Exception as e:
        report["fatal"] = str(e)[:1000]
    b.close()
report["pass"] = "fatal" not in report and bool(report["tests"]) and all(not t["missing"] for t in report["tests"])
print(json.dumps(report))
