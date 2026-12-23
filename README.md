# RE Bench

A self-hosted reverse-engineering workbench for homeserver. Upload a binary, firmware
image or blob, ask a question from your phone or PC, and watch a local model
investigate it with Ghidra, radare2, binwalk and some fifty other tools. You get back **findings that
each cite the tool output that proves them**. It also builds small apps.

Open it at **http://10.0.0.62:8095** (LAN or Tailscale).

## The pages

The same five pages on a PC (along the top) and on a phone (along the bottom). `Ctrl K` jumps to any project.

- **Home** starts things. Drop a file or say what you want to know, pick hardware if you like, and press Start. Give the
  project a name in the box above the buttons, or leave it empty and it names itself. Below that: what runs now, what
  waits for your OK, and what finished while you were away. **Build an app** makes an app instead, see [below](#building-apps).
  **Plan it** works the prompt out with you first, for either of the two, see [plan it](docs/plan-it.md).
- **Projects** lists everything, with search and sorting. The pen renames a project, here (on a phone: ⋯)
  and beside its name once it is open. Deleted ones stay under *Recently deleted* for 14 days and can be put back.
  Empty and benchmark projects are tucked away.
- **A project** opens with the answer in one line. *How it got there* tells the run as a short story; every step opens in
  full, and *Full log* has all of it. Findings, files and hardware are in the panel beside it (on a phone: tabs).
- **Hardware** shows what is plugged in where, your virtual machines, and what was done with them. See
  [the bridge](docs/hardware-bridge.md) and [virtual machines](docs/virtual-machines.md).
- **Memory** holds the notes it keeps from run to run. See [memory](docs/memory.md).
- **Setup** has the Discord alerts, the tools (check them, add your own) and connected MCP servers.

The words come from `app/story.py`: it only reads what a run saved and never talks to the model.
Check: `bench/test_story.py`.

## How it works

```
phone/PC ──► rebench (:8095)  ─────────────► Ollama on host (:11434) ──► RTX 2070 + P2000 + RAM
             FastAPI + UI + agent loop
             SQLite: projects, runs, steps, findings
                 │
                 ├──► rebench-sandbox   NO network · read-only root fs · project files read-only
                 │                      radare2 · Ghidra · binwalk · tshark · sigrok · yara · python · qemu-user · gdb
                 │                      (jobs go through the shared /jobs volume)
                 │
                 └──► rebench-vm        NO network · works the virtual machines you chose, through libvirt
                                        (only there once you connect one)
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
| Orient | `list_files`, `file_info` (type, arch, protections, libraries, UPX detection), `read_file`, `pdf_text`, `metadata` (ExifTool) |
| Bytes | `strings` (ascii/utf-16, grep, paging), `hexdump`, `search` (text/hex/regex across all files), `entropy` (finds packed/encrypted regions), `find_crypto` (AES/SHA/MD5/CRC32/TEA/Blowfish/ChaCha/DES constants, Base64, PEM/DER), `floss` (strings a program decodes while it runs) |
| Code | `decompile` (Ghidra 12.2 headless, cached per file; finds `main` in stripped binaries via the entry point on x86 and ARM, recovers functions analysis missed, decompiles any code address on demand; each function ends with the globals it uses: their bytes, their offset in the file, and in Go programs the texts themselves; raw firmware of ARM Cortex-M chips is recognized by its first bytes, and its handlers are named), `read_symbol`, `r2` (radare2 with a read/analysis allowlist; arch/bits/base for raw firmware), `diff` (radiff2: bytes or changed functions), `yara`, `xrefs` (who uses what, call trees), `annotate` (keeps the names it worked out), `capa` (what a program does), `decompile_managed` (Java, Android, .NET, Python), `goresym`, `demangle` |
| Firmware | `binwalk_scan`, `extract` (auto: 7z archives, SquashFS, UBI, JFFS2, UPX, APK via apktool, device trees, uImage, recursive binwalk). Explicit methods include `unblob` and `vmlinux-to-elf`. `svd` (names a chip's registers, their fields and what those do), `disk` (disk images, deleted files) |
| Captures | `pcap` (tshark: summary, conversations, filters, fields, stream follow), `sigrok` (UART/I2C/SPI/CAN/100+ decoders; raw dumps read directly; `uart_auto` detects the baud rate and returns the text) |
| Compute + run | `python` (exact byte math; capstone, unicorn, pycryptodome, pyelftools, lief; `gcc` and all 4 processor cores for searches that take too long in Python; files in `out/` are saved), `run` (ELF natively or under QEMU for ARM/MIPS/PPC/RISC-V, Windows programs, .NET, Java, WebAssembly functions, scripts; a program finds the project's files by name and can't change the originals; optional syscall trace, and for Windows programs a plain list of what they read, wrote, set in the registry and started), `gdb` (batch; x86-64, and ARM/MIPS/PPC/RISC-V under QEMU; every command stands above what it printed; `$base` = PIE load address, so breakpoints survive ASLR; what still runs when the time is up is interrupted and can be looked at) |
| Write + build | `write_file`, `edit_file`, `manage_file`; for apps also `app_test`, `browser_test`, `app_gui`, `deps_fetch` ([below](#building-apps)) |
| Hardware | `hw_devices`, `hw_read`, `hw_write`, `hw_job` ([the bridge](docs/hardware-bridge.md)) |
| Virtual machine | `vm_run`, `vm_copy`, `vm_screen`, `vm_reset` ([virtual machines](docs/virtual-machines.md)) |
| Web | `web_search`, `web_read`, when the project allows it |
| Report + memory | `record_finding` (must cite real tool steps, not its own notes; can replace an earlier finding), `get_output`, `recall`, `remember` ([memory](docs/memory.md)) |
| More tools | `tool_catalog`, `load_tools`: a run starts with the tools that fit its files and loads others when it needs them |

**Add your own** under Setup > Add a tool: a Python package, an Ubuntu program or an uploaded file. No rebuild or restart.
They are kept in the data volume (`app/addons.py`) and run only in the offline sandbox. Python packages need a ready-made wheel.

**MCP servers** (Setup > Connected servers): connect servers that have a web address and tick the tools the model may use. Each project
opts in; tools not marked read-only ask first. Addresses and tokens stay in the secrets volume (`app/mcp_client.py`).

**Virtual machines**: a project can work in one of the server's own virtual machines, after your OK: commands, installers, programs
with windows, mouse and keyboard. The machine's state is saved first, and nothing is undone by itself: you go in, look at what it
did, and put it back if you want. See [virtual machines](docs/virtual-machines.md).

The system prompt requires the model to use `python` for any byte math and to **verify** recovered
passwords/keys by running the binary before recording them. The first test showed why: the model found
everything correctly, then got two letters' case wrong doing XOR in its head.
- **Evidence-backed findings.** `record_finding` is rejected unless it cites real tool-result
  step ids. The exported report shows each finding with the output that supports it.
- **Every step is visible.** Each step is saved and streamed live. The page always says what it is doing right now
  ("Decompiling main"), how long that usually takes, and its thinking if you want to see it.
- **It keeps its reasoning.** What the model thought at each step stays in its conversation, so it knows what it has worked
  out already, and the pictures of a screen it looked at stay there too. When space gets short, older results are shortened
  first, then older thoughts.
- **You can tell it something while it works.** **Tell it now** reaches it before its next step, **Ask it after this**
  waits until the run is done.
- **Context-aware.** Tool output over 6,000 characters is stored in full, and the model pages through it with
  `get_output`. At 80% context, or near the step limit, the model is told to record findings and wrap up.
  A run gets 80 rounds, building an app 120. A round is one answer of the model and can hold several steps. The pages show
  the round, and on a long answer since when it has been at it and about how many words (`bench/test_progress.py`).

## Building apps

**Build an app** on Home. Say what it should do and pick what kind it is:

| Kind | What you get |
|---|---|
| Web app | A page that opens by double-click and works offline. You try it right in the project |
| Command line | A Python program, or one file made with Go that just runs, for Windows and ARM too |
| For my server | A small web server (Python or Go) with a `compose.yaml`: unpack it on the server, then `docker compose up -d` |
| Linux desktop | A program with its own window, as a `.deb` |
| Android | An `.apk`. Needs Google's Android tools, which are off by default (`ANDROID_SDK` in the `Dockerfile`) |

- **Start from my code**: add one zip or the files, then say what should change. In a project, **Put your version in**
  (Files) takes the code back after you changed it yourself.
- **Rebuild one I have**: it studies a program you own and writes your own version of it. It writes the new one in a
  second step that only sees the description, not the original.
- Every finished change is kept as a **version**. *What changed* shows the lines, and you can go back to any version.
- It tests what it makes: `app_test` runs the tests, `browser_test` opens a page (at phone size too), clicks and types,
  `app_gui` does the same with a window. The pictures of the last test show on the app's page. With a virtual machine
  switched on it can also install and try the finished app there.
- Libraries come from PyPI, npm and the Go module server through `deps_fetch`, by exact name. The sandbox itself stays offline.

Checks: `bench/test_creator.py`.

## Models

Pick the model per project, under Options when you start or later in Settings. Only one is loaded at a time.

| Model | Size | Notes |
|---|---|---|
| `qwen4:35b-a3b-q4_K_M` | 36 GB | The default |
| `qwen4-uncensored:35b-q4` | 39 GB | The uncensored one |
| `qwen3.5:35b-a3b-q4_K_M` | 22 GB | Older and smaller, for when memory is short |

Context can be set to 16K–256K per project. Bigger holds more, but takes graphics memory away from the model, so it gets a little slower.

**Speed.** Qwen 4 guesses its next words ahead and then checks each of them, so a wrong guess costs time, not quality. Its makers let it
guess 4 at a time. Here, where most of the model runs on the processor, only the first guess is usually right (76%), so
RE Bench asks for 1: measured 33 tokens a second instead of 21 when it thinks, and 33 instead of 24 when it writes code. `DRAFT_TOKENS` in
`docker-compose.yml` changes it.

## Not breaking the rest of the server

The server has 45.5 GB of RAM. Omada, Ambient, Plex and the other services hold about 5 GB of it and have about 4 GB more in swap.
A virtual machine takes its own memory on top (`ubuntu-sandbox`: 8 GB).

1. **Pre-flight check.** Before loading a model, the app checks free RAM and refuses to start
   if loading would leave less than `RESERVE_GB` (6 GB) for everything else. It fails with a
   clear message instead of swapping.
2. **One run at a time.** Runs are queued.
3. **Container limits.** The app is capped at 1 GB of RAM and 2 CPUs, the sandbox at 5 GB and 4 CPUs. Both run at low CPU priority with no Linux capabilities.
4. **Ollama limits** (`host/50-rebench.conf`, put in place with `./host/setup-host.sh`, which asks for the sudo password):
   - 30 GB of memory, with a hard stop at 32 GB;
   - a CPU cap of 12 of 16 threads, at the lowest scheduling weight;
   - a low disk-I/O weight;
   - a raised OOM score, so if memory ever runs out the kernel kills Ollama and not your services;
   - one loaded model at a time.

   To change a limit, edit that file and run the script again. Limits apply at once, without restarting Ollama. Don't use
   `systemctl set-property`: it writes files of its own, and they lose against this one the next time systemd reads its files,
   which every system update makes it do. `./host/setup-host.sh --check` shows whether the file, systemd and the kernel agree.
5. **It watches itself.** Every 20 seconds the app looks at its own RAM, Ollama's limits, the server's RAM and the disk
   (`app/selfcheck.py`). What stays wrong for 40 seconds shows up on every page and under Setup > The server, and goes to Discord
   once. A full swap alone doesn't count: idle programs are parked there. For this the app may read two folders of the server
   (see `docker-compose.yml`), and change nothing in them.

## Alerts

Setup > Alerts sends a Discord message (private channel webhook) when a run is done or failed, when the model
waits for your OK (hardware, a virtual machine or an MCP tool), or when the server has a problem. Only the project name and what happened are sent. The webhook link is kept in the
`rebench-secrets` volume, which the sandbox does not mount. Code: `app/notify.py`.

## Deploy / update

On the server:

```bash
cd ~/rebench
docker compose up -d --build
./host/setup-host.sh      # Ollama's limits; asks for the sudo password if something has to change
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
app/registry.py    which tools a run starts with, and the rest on demand
app/sandbox.py     app-side job client for the sandbox
app/runner.py      sandbox entry point (job loop)
app/lockdown.py    limits one project's tool calls to its own files
app/addons.py      tools the user adds in Setup
app/mcp_client.py  MCP servers: connection, safety rules, approvals
app/talk.py        "Plan it": talking about a job before it starts, and the prompt that comes out of it
app/creator.py     building apps: kinds, versions, libraries, clean-room rebuilds
app/hardware.py    hardware bridges, approvals, the log
app/vm.py          virtual machines, RE Bench's side
app/tools_impl.py  tool implementations (run only in the sandbox)
app/web.py         web search and page reading
app/memory.py      notes kept from run to run, and the search over earlier work
app/notify.py      Discord alerts
app/selfcheck.py   looks after RE Bench itself and its server: memory, limits, disk
app/story.py       a run in plain words: steps, story, headline, proof lines
app/pages.py       what each page shows, put together from the database
app/db.py          SQLite schema
ghidra_scripts/    headless Ghidra: decompile everything, find the handlers in chip firmware, xrefs, annotations
app/static/        UI (plain HTML/CSS/JS, no build step): core.js is shared, home/projects/project/lab/vm/setup.js are the pages
bridge/            runs on another computer and works its hardware
vm/                virtual machine helper (its own container) and its setup script
host/              Ollama resource limits (systemd drop-in)
```
