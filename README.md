# RE Bench

A self-hosted reverse-engineering workbench for homeserver. Upload a binary, firmware
image or blob, ask a question from your phone or PC, and watch a local model
investigate it with radare2, strings, hexdump and binwalk. You get back **findings that
each cite the tool output that proves them**.

Open it at **http://10.0.0.62:8095** (LAN or Tailscale).

## The pages

The same five pages on a PC (along the top) and on a phone (along the bottom). `Ctrl K` jumps to any project.

- **Home** starts things. Drop a file or say what you want to know, pick hardware if you like, and press Start. Give the
  project a name in the box above the buttons, or leave it empty and it names itself. Below that: what runs now, what
  waits for your OK, and what finished while you were away. **Build an app** makes an app instead.
- **Projects** lists everything, with search and sorting. The pen renames a project, here (on a phone: ⋯)
  and beside its name once it is open. Deleted ones stay under *Recently deleted* for 14 days and can be put back.
  Empty and benchmark projects are tucked away.
- **A project** opens with the answer in one line. *How it got there* tells the run as a short story; every step opens in
  full, and *Full log* has all of it. Findings, files and hardware are in the panel beside it (on a phone: tabs).
- **Hardware** shows what is plugged in where, and what was done with it. See [the bridge](docs/hardware-bridge.md).
- **Memory** holds the notes it keeps from run to run. See [memory](docs/memory.md).
- **Setup** has the Discord alerts, the tools (check them, add your own) and connected MCP servers.

The words come from `app/story.py`: it only reads what a run saved and never talks to the model.
Check: `bench/test_story.py`.

## How it works

```
phone/PC ──► rebench (:8095)  ─────────────► Ollama on host (:11434) ──► RTX 2070 + P2000 + RAM
             FastAPI + UI + agent loop
             SQLite: projects, runs, steps, findings
                 │  jobs via shared /jobs volume
                 ▼
             rebench-sandbox   NO network · read-only root fs · project files read-only
             radare2 · Ghidra · binwalk · tshark · sigrok · yara · python · qemu-user · gdb
```

- **Our own agent loop** (`app/agent.py`). It talks straight to Ollama's tool-calling API, with no agent framework in between.
- **Every RE tool runs in the sandbox container** (`app/runner.py`, `app/tools_impl.py`). Even if a
  malicious sample exploits a parser or gets executed, it has no network and can't modify your files.
- **Lockdown is a switch per project** (Settings, off by default; `app/lockdown.py`). Normally a sample that gets
  executed can read the whole data volume: other projects and the database. With lockdown on, the kernel (Landlock)
  limits every tool call to that project's files, and other processes and `/tmp` are cleared before and after it.
  If that can't be applied, the tool refuses to run. Turn it on before the first run of an untrusted file. It covers
  the sandbox only: Memory, web lookup and MCP servers have their own switches or rules. It needs a kernel with
  Landlock ABI 6 (Linux 6.12 or newer). Check: `bench/check_lockdown.py`.

### Tools the model can use

See [offline analysis examples](docs/offline-analysis.md) for ARM64 cross-compilation,
Linux kernel conversion, unblob, full-system QEMU, Python libraries, memory dumps and CVE inventory.
In **Setup**, under Tools, open `extract`, `python` or `run` to see what each additional engine
does. The model uses the same three tool names and arguments as before.

To check these calls on a private build, run `docker build -t rebench:offline-check .` and
`bash bench/check_offline_calls.sh rebench:offline-check` from the repository root.
The check uses two offline containers and disposable volumes. It exercises archive extraction,
ARM64 compilation and execution, QEMU serial output, and Python add-on loading without Ollama.

| Area | Tools |
|---|---|
| Orient | `list_files`, `file_info` (type, arch, protections, libraries, UPX detection) |
| Bytes | `strings` (ascii/utf-16, grep, paging), `hexdump`, `search` (text/hex/regex across all files), `entropy` (finds packed/encrypted regions), `find_crypto` (AES/SHA/MD5/CRC32/TEA/Blowfish/ChaCha/DES constants, Base64, PEM/DER) |
| Code | `decompile` (Ghidra 12.2 headless, cached per file; finds `main` in stripped binaries via the entry point on x86 and ARM, recovers functions analysis missed, decompiles any code address on demand; each function ends with the bytes of the globals it uses), `read_symbol`, `r2` (radare2 with a read/analysis allowlist; arch/bits/base for raw firmware), `diff` (radiff2: bytes or changed functions), `yara` |
| Firmware | `binwalk_scan`, `extract` (auto: 7z archives, SquashFS, UBI, JFFS2, UPX, APK via apktool, device trees, uImage, recursive binwalk). Explicit methods include `unblob` and `vmlinux-to-elf`. |
| Captures | `pcap` (tshark: summary, conversations, filters, fields, stream follow), `sigrok` (UART/I2C/SPI/CAN/100+ decoders; raw dumps read directly; `uart_auto` detects the baud rate and returns the text) |
| Compute + run | `python` (exact byte math; capstone, unicorn, pycryptodome, pyelftools, lief; files in `out/` are saved), `run` (execute ELF natively or under QEMU for ARM/MIPS/PPC/RISC-V, optional syscall trace), `gdb` (batch, x86-64; `$base` = PIE load address, so breakpoints survive ASLR) |
| Report | `record_finding` (must cite real tool-result steps; can replace an earlier finding), `get_output` |

**Add your own** under Setup > Add a tool: a Python package, an Ubuntu program or an uploaded file. No rebuild or restart.
They are kept in the data volume (`app/addons.py`) and run only in the offline sandbox. Python packages need a ready-made wheel.

**MCP servers** (Setup > Connected servers): connect servers that have a web address and tick the tools the model may use. Each project
opts in; tools not marked read-only ask first. Addresses and tokens stay in the secrets volume (`app/mcp_client.py`).

The system prompt requires the model to use `python` for any byte math and to **verify** recovered
passwords/keys by running the binary before recording them. The first test showed why: the model found
everything correctly, then got two letters' case wrong doing XOR in its head.
- **Evidence-backed findings.** `record_finding` is rejected unless it cites real tool-result
  step ids. The exported report shows each finding with the output that supports it.
- **Every step is visible.** Each step is saved and streamed live. The page always says what it is doing right now
  ("Decompiling main"), how long that usually takes, and its thinking if you want to see it.
- **Context-aware.** Tool output over 6,000 characters is stored in full, and the model pages through it with
  `get_output`. At 80% context, or near the step limit, the model is told to record findings and wrap up.

## Models

Pick the model per project in the UI.

| Model | Size | Notes |
|---|---|---|
| `qwen3.5:35b-a3b-q4_K_M` | 22.1 GB | MoE with ~3B active parameters per token: fast on this hardware |
| `qwen3.8:27b-q4_K_M` | 17.7 GB | Dense and newer. Measured 3.8 tok/s: Ollama put only 21/66 layers on the GPUs. Use the per-project **GPU layers** setting to push more |

Context can be set to 16K–256K per project. Bigger holds more, but every step re-reads it.

## Not breaking the rest of the server

Omada, ambient, Plex and the other containers together use about 2.5 GB of RAM.

1. **Pre-flight check.** Before loading a model, the app checks free RAM and refuses to start
   if loading would leave less than `RESERVE_GB` (6 GB) for everything else. It fails with a
   clear message instead of swapping.
2. **One run at a time.** Runs are queued.
3. **Container limits.** The app is capped at 1 GB of RAM and 2 CPUs, the sandbox at 5 GB and 4 CPUs. Both run at low CPU priority with no Linux capabilities.
4. **Ollama limits** (`host/50-rebench.conf`, applied with `./host/setup-host.sh`, which needs sudo once):
   - a 32 GB memory ceiling;
   - a CPU cap of 12 of 16 threads, at the lowest scheduling weight;
   - a low disk-I/O weight;
   - a raised OOM score, so if memory ever runs out the kernel kills Ollama and not your services;
   - one loaded model at a time.

## Alerts

Setup > Alerts sends a Discord message (private channel webhook) when a run is done or failed, or when the model
waits for a hardware approval. Only the project name and what happened are sent. The webhook link is kept in the
`rebench-secrets` volume, which the sandbox does not mount. Code: `app/notify.py`.

## Deploy / update

On the server:

```bash
cd ~/rebench
docker compose up -d --build
./host/setup-host.sh      # once, needs sudo
```

## Benchmark

`bench/` holds five hard cases with known answers: a stripped license check, an RC4-encrypted
implant config, router firmware with a static ARM auth daemon, a raw UART capture at an unstated baud
rate, and DNS-tunnel exfiltration. The answers never appear in the files the model gets.

```sh
./bench/build.sh                                            # build the cases (throwaway container)
python3 bench/run_bench.py --model qwen3.5:35b-a3b-q4_K_M   # each case in a fresh project, graded
python3 bench/report.py                                     # bench/REPORT.md: latest run per model
```

## Layout

```
app/main.py        HTTP API, SSE live events, downloads, report export
app/agent.py       agent loop, Ollama client, pre-flight memory check
app/tools.py       tool schemas the model sees + dispatch
app/sandbox.py     app-side job client for the sandbox
app/runner.py      sandbox entry point (job loop)
app/lockdown.py    limits one project's tool calls to its own files
app/addons.py      tools the user adds in Setup
app/mcp_client.py  MCP servers: connection, safety rules, approvals
app/tools_impl.py  tool implementations (run only in the sandbox)
app/story.py       a run in plain words: steps, story, headline, proof lines
app/pages.py       what each page shows, put together from the database
app/db.py          SQLite schema
ghidra_scripts/    headless Ghidra decompile-all script
app/static/      UI (plain HTML/CSS/JS, no build step): core.js is shared, home/projects/project/lab/setup.js are the pages
host/            Ollama resource limits (systemd drop-in)
```
