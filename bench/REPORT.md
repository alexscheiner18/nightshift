# RE Bench results

## qwen3.5:35b-a3b-q4_K_M  (5/6 passed)
context 64K, GPU layers auto · `20261216-0558-qwen3.5_35b-a3b-q4_K_M.json, 20261216-1259-qwen3.5_35b-a3b-q4_K_M.json, 20261216-1924-qwen3.5_35b-a3b-q4_K_M.json`

| case | result | time | tool calls | errors | verified by running | avg tok/s | missing |
|---|---|---|---|---|---|---|---|
| license | PASS (done) | 12m50s | 27 | 3 | yes | 25.9 | - |
| implant | PASS (done) | 29m41s | 53 | 3 | yes | 22.5 | - |
| firmware | PASS (done) | 14m28s | 22 | 1 | yes | 25.8 | - |
| uart | PASS (done) | 1m34s | 5 | 0 | no | 26.3 | - |
| dns | PASS (done) | 4m02s | 10 | 0 | no | 26.9 | - |
| vm | FAIL (failed) | 50m07s | 41 | 5 | yes | 22.0 | N3sted-VM_4ever! |

Errors:
- vm: model stopped without an answer or a tool call

## qwen3.8:27b-q4_K_M  (5/5 passed)
context 32K, GPU layers 38 · `20261216-0840-qwen3.8_27b-q4_K_M.json, 20261216-1638-qwen3.8_27b-q4_K_M.json, 20261216-1707-qwen3.8_27b-q4_K_M.json`

| case | result | time | tool calls | errors | verified by running | avg tok/s | missing |
|---|---|---|---|---|---|---|---|
| license | PASS (done) | 30m38s | 17 | 2 | yes | 4.1 | - |
| implant | PASS (done) | 75m15s | 18 | 3 | yes | 3.7 | - |
| firmware | PASS (done) | 24m54s | 23 | 0 | yes | 3.9 | - |
| uart | PASS (done) | 3m26s | 2 | 0 | no | 4.1 | - |
| dns | PASS (done) | 9m25s | 7 | 0 | no | 3.9 | - |

## qwen4:35b-a3b-q4_K_M  (9/9 passed)
context 128K, GPU layers auto · `20261216-1733-qwen4_35b-a3b-q4_K_M.json, 20261216-2213-qwen4_35b-a3b-q4_K_M.json, 20261217-0137-qwen4_35b-a3b-q4_K_M.json, 20261217-0218-qwen4_35b-a3b-q4_K_M.json`

| case | result | time | tool calls | errors | verified by running | avg tok/s | missing |
|---|---|---|---|---|---|---|---|
| license | PASS (done) | 6m22s | 10 | 0 | yes | 19.7 | - |
| implant | PASS (done) | 7m10s | 14 | 0 | yes | 18.7 | - |
| firmware | PASS (done) | 6m16s | 16 | 0 | yes | 18.9 | - |
| uart | PASS (done) | 1m32s | 5 | 1 | no | 19.7 | - |
| dns | PASS (done) | 2m29s | 6 | 0 | no | 20.1 | - |
| vm | PASS (done) | 12m53s | 18 | 0 | yes | 19.9 | - |
| apk | PASS (done) | 26m41s | 62 | 6 | yes | 18.9 | - |
| dotnet | PASS (done) | 10m47s | 34 | 1 | yes | 19.3 | - |
| uarttool | PASS (done) | 28m58s | 53 | 2 | no | 18.6 | - |

## Side by side

| case | qwen3.5:35b-a3b-q4_K_M | qwen3.8:27b-q4_K_M | qwen4:35b-a3b-q4_K_M |
|---|---|---|---|
| license | ✅ 12m | ✅ 30m | ✅ 6m |
| implant | ✅ 29m | ✅ 75m | ✅ 7m |
| firmware | ✅ 14m | ✅ 24m | ✅ 6m |
| uart | ✅ 1m | ✅ 3m | ✅ 1m |
| dns | ✅ 4m | ✅ 9m | ✅ 2m |
| vm | ❌ 50m | - | ✅ 12m |
| apk | - | - | ✅ 26m |
| dotnet | - | - | ✅ 10m |
| uarttool | - | - | ✅ 28m |
