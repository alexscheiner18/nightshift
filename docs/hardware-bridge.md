# Hardware bridge: design proposal

Status: **proposal only, not built.** Everything RE Bench does today works on files. This page covers how it
could talk to real hardware (a failing drive, a board's UART/SWD header, a laptop's SPI flash) without weakening
the sandbox. A few decisions are yours, listed at the end.

## The rule it keeps

The model never touches a device directly. It asks, a small separate service on the machine the hardware is
plugged into does the work, and **anything that writes needs your click in the UI**. Reads produce files
(disk images, flash dumps, captures, logs) that land in the project, and from there the existing tools take over.
For example, recovery runs on the image, never on the original drive.

## Pieces

1. **Bridge agent** (`rebench-bridge`): a small Python service on the machine with the USB devices (the server,
   or a separate box: see decisions). It is the only process with device access, and it runs as its own user.
   It talks to the app over one authenticated local channel. It exposes **only an allow-list of operations**, never
   a shell:

   | Operation | Program | Reads / writes |
   |---|---|---|
   | list devices (USB, block, serial, PCI) | lsusb, lsblk, lspci, udevadm | read |
   | drive health | smartctl -a, nvme smart-log/error-log | read |
   | image a drive | ddrescue (with mapfile, so it can resume and retry bad sectors) | read source, write image file |
   | serial console capture | pyserial (fixed baud list), timed | read |
   | logic analyzer capture | sigrok-cli with a supported analyzer | read |
   | I²C scan / read | i2cdetect, i2cget / i2cdump | read; scans can confuse some chips, so ask first |
   | SPI flash read | flashrom -p <programmer> -r | read |
   | SWD/JTAG halt, dump memory | OpenOCD / pyOCD: halt, mdw, dump_image | read (halting affects the target) |
   | host info | dmidecode, acpidump, sensors | read |
   | **write ops** (flash, write disk, set registers, I²C/SPI write, erase) | flashrom -w, openocd program, i2cset | **write: needs your approval each time** |

2. **Device selection.** The UI gets a "Hardware" panel listing what the bridge sees. You tick the devices a
   project may use (by stable ID: USB serial number or WWN, never /dev/sdX, which changes between boots). The
   model can only name devices you ticked, so it can't wander onto the server's own disks.

3. **Approvals.** Write operations become a pending card in the run view ("flashrom will WRITE 8 MB to
   W25Q64 on CH341A #A1B2. Approve / Deny"). The run waits. Nothing destructive happens from a model decision
   alone. A per-project "allow writes" switch could exist for bench setups, off by default.

4. **Audit log.** Every bridge call (who asked, device, command, duration, sha256 of the output) goes in an
   append-only log the model can't edit, shown in the UI.

5. **Model tools**: a new `hardware` category with three or four small tools (`hw_devices`, `hw_read`,
   `hw_capture`, `hw_request_write`), loaded only when a project has devices ticked. Results are files plus a
   short summary, same as today.

## Where the hardware plugs in (decision 1)

- **A. The homeserver.** Simplest. But USB passthrough into containers, and a process with raw disk access, on
  the box that also runs Ambient, Omada, Vaultwarden and Plex. A mistake there has a bigger blast radius.
- **B. A separate small machine** (an old laptop or a Pi 5 running Kali or Ubuntu, which you already have) running
  only the bridge agent, reachable from RE Bench over Tailscale. Best isolation: a failing drive or a
  misbehaving board can't affect the server. **My recommendation.**
- **C. Your Windows PC.** Possible (most tools run on Windows), but mixing it with your daily machine is the
  least isolated option.

## Safety notes

- Imaging a failing drive: ddrescue reads only. Don't run SMART self-tests or filesystem repair on a dying drive
  before it's imaged. The bridge would enforce that order.
- BitLocker (Dislocker) needs your recovery key: you'd type it into the UI, never the model; it's used once and
  not stored.
- SWD/JTAG: halting a running device is safe for analysis but can trip watchdogs on live equipment. Flashing a
  microcontroller or BIOS can brick it; this is exactly what the approval card is for.
- Nothing from the bridge goes to the internet. The sandbox stays network-less; captured files reach it as
  normal project files.

## What you need to decide

1. Where hardware plugs in: A, **B (recommended)**, or C.
2. Which first: I'd start with **drive imaging + SMART** (most common recovery job, read-only) and **UART
   console capture**, then SPI flash read, then SWD.
3. Whether a per-project "allow writes without asking" switch should exist at all (default off).
4. Which adapters you own (USB-UART, CH341A, logic analyzer, ST-Link/J-Link, USB-SATA dock), so the first
   version is tested on real hardware rather than guesses.
