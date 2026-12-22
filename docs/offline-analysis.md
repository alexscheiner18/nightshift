# Offline analysis

These additions use the existing tools. They require a rebuilt image. The sandbox has no
network and receives project files read-only. Test the image on a private instance first.

## Firmware and Linux

Use `extract` with `method="unblob"` for a second opinion after binwalk.
It uses one worker and three levels of recursion. Only regular files are published.
Use `method="vmlinux-to-elf"` on a Linux kernel with embedded kallsyms.
Check `extracted/<filename>/vmlinux-to-elf/vmlinux.elf` with file_info before decompiling.
Automatic extraction is unchanged.

The Python tool can compile a small ARM64 Linux program from a project source file.

```python
import os, subprocess
from pathlib import Path
project = Path(os.environ["PROJECT"])
subprocess.run(["aarch64-linux-gnu-gcc", "-static", project / "hello.c", "-o", "out/hello"], check=True)
```

Use `run` on `out/hello` after the job completes. C++ uses `aarch64-linux-gnu-g++`.
Kernel modules require a matching configured kernel build tree and any necessary symbol versions.
Copy sources into scratch before building. The Python job has a 2 GiB address space limit and
a maximum runtime of 300 seconds. Large kernel builds may exceed those limits.

For full-system emulation, pass a compatible Linux kernel to `run`. Example arguments

```json
{"system":"aarch64","path":"Image","initrd":"initramfs.cpio.gz","append":"console=ttyAMA0 rdinit=/init","timeout":45}
```

The ARM and AArch64 targets use QEMU virt (`arm` and `aarch64`, console ttyAMA0).
The PC target uses `x86_64` and ttyS0. MIPS Malta uses `mips` (big endian) or
`mipsel` (little endian) with ttyS0. An optional `disk` is a read-only raw virtio drive.
Include the appropriate root device and `ro` in `append` if needed. Without an initrd,
the kernel needs built-in drivers for the boot device and filesystem.
The VM uses software emulation, one CPU, 512 MiB RAM, no NIC and no interactive monitor.
It stops after 30 seconds by default, up to 90 seconds, and returns the last 64 KB of serial
output. Console logs are capped at 4 MiB. A timeout or process exit alone does not prove
that Linux started. Check for kernel messages and userspace startup. Vendor firmware
requiring a specific SoC, bootloader or peripherals may not boot on these boards.

## Captures and images

Python includes NumPy, SciPy, Pillow (`from PIL import Image`), Scapy for saved packets
and cantools for CAN database files. For example, load a DBC with
`cantools.database.load_file(str(project / "vehicle.dbc"))` and call
`db.decode_message(frame_id, payload_bytes)` on the returned database.

## Memory and dependency inventory

The Python tool exposes two additional commands via subprocess. Each job gets a fresh
home directory. Use a project folder with trusted matching Volatility symbols for
the OS being inspected. No online symbol downloads are available.

```python
import os, subprocess
from pathlib import Path
project = Path(os.environ["PROJECT"])
subprocess.run(["vol", "--offline", "-s", project / "symbols", "-f", project / "memory.raw",
                "windows.info"], check=True)
```

For maintenance of your own software, supply a trusted database snapshot from the same
version of [CVE Binary Tool](https://cve-bin-tool.readthedocs.io/en/latest/how_to_guides/offline.html).
Refresh and export it on a separate connected system. Record the snapshot date with results.
No database is bundled or updated automatically. Import and check a component inventory
in the same Python job. Use a CSV with vendor, product and version columns.

```python
import os, subprocess
from pathlib import Path
project = Path(os.environ["PROJECT"])
subprocess.run(["cve-bin-tool", "--offline", "--import", project / "inventory.db"], check=True)
r = subprocess.run(["cve-bin-tool", "--offline", "--input-file", project / "components.csv"])
print("Inventory check exit code", r.returncode)
```

Confirm version matches with vendor advisories before drawing conclusions. The tool can
report a nonzero exit for matches. Check diagnostics for errors or missing data.
