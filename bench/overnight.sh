#!/bin/sh
# Waits for the running Qwen 3.5 bench to finish, then runs Qwen 3.8 (38 GPU layers, 32K)
# with a longer per-case timeout, then writes bench/REPORT.md. Run with nohup.
cd "$(dirname "$0")/.."
while ! grep -q BENCH-DONE bench/qwen35.log 2>/dev/null; do sleep 30; done
python3 bench/run_bench.py --model qwen3.8:27b-q4_K_M --ctx 32768 --gpu 38 --timeout 3600 > bench/qwen38.log 2>&1
echo BENCH-DONE >> bench/qwen38.log
python3 bench/report.py > /dev/null 2>&1
echo OVERNIGHT-DONE >> bench/qwen38.log
