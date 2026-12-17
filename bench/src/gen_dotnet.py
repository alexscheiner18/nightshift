#!/usr/bin/env python3
"""Writes lic.bin for the .NET case: the transformed key, AES-128-CBC encrypted.
usage: gen_dotnet.py <license_key> <assembly_version> <out.bin>"""
import hashlib
import sys

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

key, ver, out = sys.argv[1:4]
t, acc = [], 0x5A
for i, ch in enumerate(key.encode()):
    v = ((ch * 7 + i * 13) ^ acc) & 0xFF
    acc = (acc + v) & 0xFF
    t.append(v)
h = hashlib.sha256(("kestrel/" + ver).encode()).digest()
p = padding.PKCS7(128).padder()
data = p.update(bytes(t)) + p.finalize()
e = Cipher(algorithms.AES(h[:16]), modes.CBC(h[16:])).encryptor()
open(out, "wb").write(e.update(data) + e.finalize())
