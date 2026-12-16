#!/usr/bin/env python3
"""Write bench/REPORT.md comparing the latest result file of each model.
usage: bench/report.py"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
latest = {}
for f in sorted((HERE / "results").glob("*.json")):
    d = json.loads(f.read_text())
    latest[d["model"]] = (f.name, d)

cases = [c["id"] for c in json.loads((HERE / "cases.json").read_text())]
lines = ["# RE Bench results", ""]
for model, (fname, d) in latest.items():
    rs = d["results"]
    passed = sum(r["pass"] for r in rs)
    lines += [f"## {model}  ({passed}/{len(rs)} passed)",
              f"context {d['ctx'] // 1024}K, GPU layers {d['gpu'] if d['gpu'] is not None else 'auto'} · `{fname}`", "",
              "| case | result | time | tool calls | errors | verified by running | avg tok/s | missing |",
              "|---|---|---|---|---|---|---|---|"]
    for r in rs:
        lines.append(f"| {r['case']} | {'PASS' if r['pass'] else 'FAIL'} ({r['status']}) | {r['seconds'] // 60}m{r['seconds'] % 60:02d}s "
                     f"| {r['tool_calls']} | {r['tool_errors']} | {'yes' if r['verified_by_running'] else 'no'} "
                     f"| {r['avg_tps']} | {', '.join(r['missing']) or '-'} |")
    errs = [f"- {r['case']}: {r['error']}" for r in rs if r.get("error")]
    lines += [""] + (["Errors:"] + errs + [""] if errs else [])

if len(latest) > 1:
    lines += ["## Side by side", "", "| case | " + " | ".join(latest) + " |", "|---|" + "---|" * len(latest)]
    for c in cases:
        cells = []
        for _, d in latest.values():
            r = next((x for x in d["results"] if x["case"] == c), None)
            cells.append("-" if r is None else f"{'✅' if r['pass'] else '❌'} {r['seconds'] // 60}m")
        lines.append(f"| {c} | " + " | ".join(cells) + " |")
(HERE / "REPORT.md").write_text("\n".join(lines) + "\n")
print("\n".join(lines))
