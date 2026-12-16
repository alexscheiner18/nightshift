# RE Bench results

## qwen3.5:35b-a3b-q4_K_M  (2/5 passed)
context 64K, GPU layers auto · `20261216-0558-qwen3.5_35b-a3b-q4_K_M.json`

| case | result | time | tool calls | errors | verified by running | avg tok/s | missing |
|---|---|---|---|---|---|---|---|
| license | PASS (done) | 12m50s | 27 | 3 | yes | 25.9 | - |
| implant | FAIL (failed) | 26m08s | 40 | 4 | yes | 24.5 | update-check.invalid/api/v2/beacon, OPAL-7731 |
| firmware | FAIL (failed) | 22m11s | 42 | 6 | yes | 22.9 | Tw1light-Gate#9 |
| uart | FAIL (failed) | 26m27s | 39 | 6 | no | 24.6 | tealCactus42 |
| dns | PASS (done) | 4m02s | 10 | 0 | no | 26.9 | - |

Errors:
- implant: reached the 40-turn limit without a final answer
- firmware: reached the 40-turn limit without a final answer
- uart: reached the 40-turn limit without a final answer

## qwen3.8:27b-q4_K_M  (2/5 passed)
context 32K, GPU layers 38 · `20261216-0840-qwen3.8_27b-q4_K_M.json`

| case | result | time | tool calls | errors | verified by running | avg tok/s | missing |
|---|---|---|---|---|---|---|---|
| license | PASS (done) | 30m38s | 17 | 2 | yes | 4.1 | - |
| implant | FAIL (cancelled) | 60m01s | 32 | 9 | yes | 3.9 | update-check.invalid/api/v2/beacon, OPAL-7731 |
| firmware | FAIL (cancelled) | 60m01s | 25 | 7 | no | 3.9 | Tw1light-Gate#9 |
| uart | FAIL (failed) | 1m26s | 3 | 0 | no | 4.3 | tealCactus42 |
| dns | PASS (done) | 9m25s | 7 | 0 | no | 3.9 | - |

Errors:
- implant: cancelled by user [bench timeout 3600s]
- firmware: cancelled by user [bench timeout 3600s]
- uart: Ollama: XML syntax error on line 8: unexpected EOF

## Side by side

| case | qwen3.5:35b-a3b-q4_K_M | qwen3.8:27b-q4_K_M |
|---|---|---|
| license | ✅ 12m | ✅ 30m |
| implant | ❌ 26m | ❌ 60m |
| firmware | ❌ 22m | ❌ 60m |
| uart | ❌ 26m | ❌ 1m |
| dns | ✅ 4m | ✅ 9m |
