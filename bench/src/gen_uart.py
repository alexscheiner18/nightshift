"""Build-time helper: raw logic-analyzer dump of a UART boot log.
1 byte per sample at 1 MS/s, bit 0 = TX line, 57600 baud 8N1 (the baud rate is NOT given
to the model). usage: gen_uart.py <out.bin>"""
import random
import sys

BAUD, RATE = 57600, 1_000_000
LOG = (
    "\r\nU-Boot 2024.04 (Mar 02 2026 - 11:20:41 +0000)\r\n"
    "DRAM:  256 MiB\r\nLoading kernel from 0x9f050000 ...\r\nStarting kernel ...\r\n\r\n"
    "[    0.000000] Linux version 5.15.150 (builder@ci) #1 SMP\r\n"
    "[    1.284113] mtd: partition \"rootfs\" set to be root filesystem\r\n"
    "[    2.990412] init: starting factory provisioning\r\n"
    "[    3.004871] provision: serial=HR-88731-QX region=EU\r\n"
    "[    3.011209] provision: setting root password to 'tealCactus42'\r\n"
    "[    3.020001] provision: done\r\n"
    "\r\nAX3000-HR login: "
)

rng = random.Random(7)
samples = bytearray()
t = 0.0  # time in samples, fractional


def level(v, dur_bits):
    global t
    end = t + dur_bits * RATE / BAUD
    n = int(end) - int(t)
    samples.extend([v] * n)
    t = end


level(1, 200)  # idle
for ch in LOG.encode():
    level(0, 1)  # start bit
    for i in range(8):
        level((ch >> i) & 1, 1)
    level(1, 1)  # stop bit
    level(1, rng.choice([0, 0, 0, 1, 2]))  # occasional idle gap
level(1, 200)
# realistic noise on unused channels (bits 1-7)
out = bytes(s | (rng.getrandbits(7) << 1 if rng.random() < 0.02 else 0) for s in samples)
open(sys.argv[1], "wb").write(out)
