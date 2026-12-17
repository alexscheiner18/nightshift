#!/usr/bin/env python3
"""Captures for the 'uarttool' case: raw logic-analyzer dumps, 1 byte per sample at 1 MS/s,
UART 8N1 on bit 0, noise on the other bits. The model gets capture.bin; the grader feeds the
model's HTML tool the two hidden captures (other baud rates, other text) that it never saw.
usage: gen_uart_tool.py <given.bin> <hidden_dir>"""
import os
import random
import sys

RATE = 1_000_000


def capture(text, baud, seed):
    rng = random.Random(seed)
    s, t = bytearray(), 0.0

    def level(v, bits):
        nonlocal t
        end = t + bits * RATE / baud
        s.extend([v] * (int(end) - int(t)))
        t = end

    level(1, 300)
    for ch in text.encode():
        level(0, 1)
        for i in range(8):
            level((ch >> i) & 1, 1)
        level(1, 1)
        level(1, rng.choice([0, 0, 0, 1, 3]))
    level(1, 300)
    return bytes(b | (rng.getrandbits(7) << 1 if rng.random() < 0.03 else 0) for b in s)


GIVEN = ("\r\nBootROM v2.1 (secure boot: off)\r\nSPI flash: W25Q128 16 MiB\r\n"
         "Loading stage2 @ 0x80010000 ... ok\r\nstage2: board=CAM-IPX4 rev C\r\n"
         "stage2: console on ttyS0, debug shell enabled\r\nlogin: ")
HIDDEN = [
    ("h1_9600.bin", 9600, "\r\nPreloader 1.0\r\nDDR init ok\r\nmarker: ORCHID-5521 done\r\n"),
    ("h2_57600.bin", 57600, "\r\nU-Boot 2025.01\r\nHit any key to stop autoboot: 0\r\n"
                             "marker: BASALT-0937 ready\r\n# "),
]
open(sys.argv[1], "wb").write(capture(GIVEN, 115200, 11))
os.makedirs(sys.argv[2], exist_ok=True)
for i, (name, baud, text) in enumerate(HIDDEN):
    open(os.path.join(sys.argv[2], name), "wb").write(capture(text, baud, 20 + i))
