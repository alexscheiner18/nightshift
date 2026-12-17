# RE Bench: overnight report, 2026-12-17

Everything below is live on the homeserver (self-test 36/36; Ambient and Omada were up after every deploy).
Six commits are local only: `4c7573a` to `6239c9f`. **Nothing is pushed to GitHub yet; that needs your OK.**

## What was added

| Batch | Added |
|---|---|
| Registry | The model starts with only the tools that fit the files (12-23 of 36) and loads more by category; argument checking and coercion; repeat-call detection; a nudge after 4 failures in a row |
| Earlier | capa, FLOSS, GoReSym, C++ demangling |
| A | Ghidra cross-references and call trees (`xrefs`), gdb for ARM/MIPS/RISC-V binaries under QEMU, Detect It Easy, device-tree summaries, "suggested next steps" in file_info |
| B | PyInstaller unpack + Python bytecode decompile, Windows PE structure/resources/version info, Electron .asar, JavaScript beautify, WebAssembly decompile |
| C | Windows programs under Wine, persistent Ghidra renames/comments/signatures (`annotate`), 38 microcontroller register maps (`svd`), including a mode that names every register the firmware touches |
| D | Disk-image forensics with The Sleuth Kit: partitions, files including deleted ones, recovery, timelines, carving. ExifTool metadata, UEFI firmware extraction, ACPI table decompiling |
| Prompt | When a runtime-computed key can't be rebuilt in two tries, break at the crypto call in gdb instead of brute-forcing |

## Qwen 4 35B results (128K context)

| Case | Skill | Result | Time | Tool calls |
|---|---|---|---|---|
| goagent | stripped Go binary, AES-GCM config | PASS | 47 min | 54 |
| armdebug | AArch64 binary debugged under QEMU | PASS | 56 min | 22 |
| pyinst | PyInstaller app | PASS | 3 min | 10 |
| electron | Electron app | PASS | 2 min | 10 |
| peres | Windows PE, RC4 config in a resource | PASS | 6 min | 19 |
| wasm | WebAssembly serial check | PASS | 45 min | 44 |
| usbimg | USB image: deleted file + photo GPS | PASS | 2 min | 13 (was 24 min / 50 before a fix) |
| stm32 | bare-metal STM32 firmware | **FAIL** | 16 min | 10 |

**stm32:** the first run named the serial port from memory and got it wrong. I added the `svd` accesses mode, and
on the rerun Qwen found USART2, PC13 and the clock setup correctly. It still computed the baud rate in its head and
misread two datasheet encodings (APB1 prescaler value 4 = ÷2, and the ×16 in the baud formula), so it answered
~920k instead of 57600. The register map file doesn't contain those encodings, so the tool can't supply them.
I didn't hard-code STM32 clock tables just to pass the test. Options: try a bigger model on this case, or add a
datasheet-notes tool later.

**Bug found by the bench:** `disk` mode cat/recover failed inside the real sandbox (wrong output path). My
tests had used the project folder as the output folder, which hid it. Fixed and re-verified.

## Needs your decision

1. **Push** the 6 local commits to GitHub.
2. **Hardware bridge:** design in [hardware-bridge.md](hardware-bridge.md). Four questions at the end; the main one is
   where hardware plugs in (I recommend a separate small machine, not the homeserver).

## Not done (from the spec)

- Live hardware access (by design: proposal only until you decide).
- Volatility 3 (memory images) and RegRipper/Plaso: not added yet. Volatility needs symbol packs and a test
  memory image; RegRipper is a Perl package that's easy to add next.
- ngspice and Dislocker: skipped, as agreed.
