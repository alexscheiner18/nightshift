"""Pretends to be a router's serial console on a pty: prints a boot log, then a U-Boot-like prompt."""
import os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_NOCTTY)
BOOT = (b"\r\nU-Boot 2019.07 (Mar 04 2025 - 10:11:12 +0800)\r\n\r\nCPU:   MediaTek MT7621AT ver 1, eco 3\r\n"
        b"Model: Lumenet AX1800 (board rev B2)\r\nDRAM:  256 MiB\r\nLoading kernel from 0x50000 ...\r\n"
        b"Starting kernel ...\r\n[    0.000000] Linux version 4.14.221 (builder@lumenet) #0 SMP\r\n")
env = b"bootcmd=bootm 0x50000\r\nethaddr=00:11:22:33:44:55\r\nserialnumber=LMN-2291-X\r\n"
def loop():
    while True:
        os.write(fd, BOOT)
        os.write(fd, b"=> ")
        end = time.time() + 6
        buf = b""
        while time.time() < end:
            try:
                import select
                r, _, _ = select.select([fd], [], [], 0.2)
                if r:
                    buf += os.read(fd, 256)
                    if b"\r" in buf or b"\n" in buf:
                        cmd = buf.strip()
                        buf = b""
                        if cmd == b"printenv":
                            os.write(fd, b"\r\n" + env + b"=> ")
                        elif cmd:
                            os.write(fd, b"\r\nUnknown command '" + cmd + b"'\r\n=> ")
            except OSError:
                pass
loop()
