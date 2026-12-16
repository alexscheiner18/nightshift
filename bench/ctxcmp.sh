#!/bin/sh
# 3 vault runs each at 128K and 256K, alternating, Qwen 4 with z3 tools.
cd "$(dirname "$0")/.."
for i in 1 2 3; do
  for c in 131072 262144; do
    echo "## round $i ctx $c" >> bench/ctxcmp.log
    python3 bench/run_bench.py --model qwen4:35b-a3b-q4_K_M --ctx $c --timeout 10800 --cases vm >> bench/ctxcmp.log 2>&1
  done
done
echo BENCH-DONE >> bench/ctxcmp.log
python3 bench/report.py > /dev/null 2>&1
