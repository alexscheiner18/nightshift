"""Build-time helper: assemble a fake router firmware image.
Layout: 64-byte vendor header | 192 KiB high-entropy "kernel" | SquashFS rootfs.
usage: gen_firmware.py <rootfs.sqfs> <out.bin>"""
import os
import struct
import sys
import zlib

rootfs = open(sys.argv[1], "rb").read()
kernel = os.urandom(192 * 1024)  # looks compressed/encrypted, a realistic distraction
hdr = struct.pack(">4sI16s16sII", b"HRFW", 2, b"AX3000-HR", b"v1.4.27-build889",
                  len(kernel), len(rootfs))
hdr += struct.pack(">I", zlib.crc32(kernel + rootfs))
hdr = hdr.ljust(64, b"\xff")
with open(sys.argv[2], "wb") as f:
    f.write(hdr + kernel + rootfs)
