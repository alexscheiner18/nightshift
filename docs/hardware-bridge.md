# Hardware bridge

Lets RE Bench's model work with real hardware (drives, serial consoles, flash chips, debug probes) plugged into
a **separate machine** (your Kali ThinkPad, or a Pi 5), never the homeserver.

## How it stays safe

- **No shell.** The bridge (`bridge/rebench_bridge.py`) accepts only 14 named operations, each with checked
  settings. Anything else is refused.
- **You choose the devices.** Each project has a Hardware card; the model can only use devices you tick there.
- **Reads are automatic; anything else asks you.** Operations that change a device (serial_send, flash write,
  microcontroller programming) or may disturb it (I2C scan, halting a CPU over SWD) show an approval card in the
  run. The run waits up to 30 minutes; no answer counts as "no". A denied action is not retried. Typing into a
  serial console can be approved for the rest of one run.
- **"Change hardware without asking" switch, per project, off by default.** When on, those operations run as
  soon as the model asks (you confirm once when turning it on; the card turns red). Each one is still shown in
  the run as "ran without asking" and logged. Turning it off applies from the model's next request, even
  mid-run. Backups, read-only drive imaging and the protected-disk rule apply either way.
- **Drives can't be written.** To image a drive, the root helper gives the bridge user a temporary *read-only*
  permission on that one disk. Disks with anything mounted (or used by swap, LVM or RAID), and the bridge
  machine's own system disk, can't be imaged; SMART health checks still work on them.
- **Backups before writes.** Before writing a flash chip, the bridge reads it until two reads match and saves
  that as backup_before_write.bin. The image must match the chip size, and flashrom must report VERIFIED after
  writing. Before programming a microcontroller, the bridge saves the current contents first.
- **Audit log.** The bridge appends every request to `/var/lib/rebench-bridge/audit.jsonl`, which the model
  can't reach. RE Bench keeps its own log and every approval decision (Hardware page, Activity log).
- **Token + private network.** The bridge requires a random token, and it's best reached over Tailscale.

## Operations

| Op | Risk | Device | Tool on the bridge |
|---|---|---|---|
| smart | read | drive | smartctl (SATA/NVMe health) |
| image | read | drive | ddrescue (fast pass, then retries; map of unreadable areas) |
| host_info | read | the bridge machine | dmidecode, acpidump, lspci, lsusb, sensors |
| serial_autobaud / serial_capture | read | USB-serial adapter | pyserial |
| logic_capture | read | logic analyzer | sigrok-cli (.sr, decoded in RE Bench) |
| i2c_dump | read | I2C bus | i2cdump |
| spi_flash_read | read | CH341A / FT2232 / Pi SPI | flashrom (read until two reads match) |
| i2c_scan, swd_regs, swd_dump | caution | I2C / debug probe | i2cdetect, OpenOCD |
| serial_send, spi_flash_write, swd_program | write | | pyserial, flashrom, OpenOCD |

Results land in the project under `hardware/` and the normal tools analyse them (disk, binwalk, sigrok,
decompile...).

## Setting up the ThinkPad (or a Pi 5)

1. Copy the `bridge` folder from the repo to it, e.g. `scp -r bridge you@thinkpad:`.
2. On it: `cd bridge && sudo sh install.sh`. This installs the tools and a `rebench-bridge` system user, the
   root helper plus a sudoers rule that allows only that helper, udev rules for USB programmers, and a systemd
   service. It prints an address and a token.
3. In RE Bench, open **Hardware**, paste the address and token, and press Save.
4. Plug in an adapter, reload, then tick it in a project's Hardware card.

A Pi Zero 2 W is too small (512 MB of RAM, one USB port, too slow for imaging drives).

## Tested so far

Tested with emulated devices (TEST MODE bridge on the homeserver; the Hardware page says so):
- serial console: autobaud, capture, send with approval
- flashrom emulated W25Q128 chip: read, wrong-size write refused, write with backup and verify, readback
- sigrok demo analyzer
- imaging from a disk-image file
- denied approvals, a device not ticked for the project, path tricks on downloads, no token

Qwen 4 passed the `hwrouter` benchmark: it identified the board from the console, read the serial number with
one approved `printenv`, and found the Wi-Fi password in the flash dump.

**Not yet tested on real hardware:** SWD/JTAG (OpenOCD), I2C, real USB adapters, and real drives (the
read-only permission, SMART). The install script is untested on Kali itself. Check these the first time
you plug something in.

## Adapters worth having (cheap, all supported)

- **USB-UART adapter, 3.3 V** (CP2102 or FT232RL; one with a 1.8 V option helps with newer boards): serial
  consoles.
- **CH341A programmer + SOIC-8 test clip** (get the 1.8 V adapter too): reading SPI flash on routers, BIOS
  chips, and IoT boards.
- **USB logic analyzer** (24 MHz 8-channel "Saleae-compatible" fx2lafw): decoding UART, SPI and I2C.
- **ST-Link V2** (or a Raspberry Pi Pico flashed as debugprobe): SWD on STM32 and other Cortex-M chips.
- **USB 3 to SATA/NVMe dock or adapter**: imaging and checking drives.
