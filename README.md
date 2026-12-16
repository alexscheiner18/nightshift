# RE Bench

A self-hosted reverse-engineering workbench for homeserver. Upload a binary, firmware
image or blob, ask a question from your phone or PC, and watch a local model
investigate it with radare2, strings, hexdump and binwalk. You get back **findings that
each cite the tool output that proves them**.

Open it at **http://10.0.0.62:8095** (LAN or Tailscale).

## How it works

```
phone/PC ──► rebench container (:8095) ──► Ollama on host (:11434) ──► RTX 2070 + P2000 + RAM
              FastAPI + UI + RE tools
              SQLite: projects, files, runs, every step, findings
```

- **Our own agent loop** (`app/agent.py`). It talks straight to Ollama's tool-calling API, with no agent framework in between.
- **Narrow tools, no shell** (`app/tools.py`). The tools are `list_files`, `file_info`, `strings`,
  `hexdump`, `r2`, `binwalk_scan`, `binwalk_extract`, `get_output` and `record_finding`.
  radare2 runs with `cfg.sandbox` on and an allowlist of read-only commands. Paths can't
  leave the project folder.
- **Evidence-backed findings.** `record_finding` is rejected unless it cites real tool-result
  step ids. The exported report shows each finding with the output that supports it.
- **Every step is visible.** Each step is saved and streamed live. The UI always shows the current phase
  (queued → loading model → reading context → thinking → writing → running tool → done/failed/cancelled),
  plus tokens/s and a context gauge.
- **Context-aware.** Tool output over 6,000 characters is stored in full, and the model pages through it with
  `get_output`. At 80% context, or near the step limit, the model is told to record findings and wrap up.

## Models

Pick the model per project in the UI.

| Model | Size | Notes |
|---|---|---|
| `qwen3.5:35b-a3b-q4_K_M` | 22.1 GB | MoE with ~3B active parameters per token: fast on this hardware |
| `qwen3.8:27b-q4_K_M` | 17.7 GB | Dense and newer. Slower, because every token uses all 27B parameters |

Context can be set to 16K–256K per project. Bigger holds more, but every step re-reads it.

## Not breaking the rest of the server

Omada, ambient, Plex and the other containers together use about 2.5 GB of RAM.

1. **Pre-flight check.** Before loading a model, the app checks free RAM and refuses to start
   if loading would leave less than `RESERVE_GB` (6 GB) for everything else. It fails with a
   clear message instead of swapping.
2. **One run at a time.** Runs are queued.
3. **Container limits.** The app and its RE tools are capped at 3 GB of RAM and 4 CPUs, run at low CPU priority, and have no Linux capabilities.
4. **Ollama limits** (`host/50-rebench.conf`, applied with `./host/setup-host.sh`, which needs sudo once):
   - a 32 GB memory ceiling;
   - a CPU cap of 12 of 16 threads, at the lowest scheduling weight;
   - a low disk-I/O weight;
   - a raised OOM score, so if memory ever runs out the kernel kills Ollama and not your services;
   - one loaded model at a time.

## Deploy / update

On the server:

```bash
cd ~/rebench
docker compose up -d --build
./host/setup-host.sh      # once, needs sudo
```

## Layout

```
app/main.py      HTTP API, SSE live events, report export
app/agent.py     agent loop, Ollama client, pre-flight memory check
app/tools.py     RE tools + radare2 session pool
app/db.py        SQLite schema
app/static/      UI (plain HTML/CSS/JS, no build step)
host/            Ollama resource limits (systemd drop-in)
```
