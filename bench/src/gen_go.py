#!/usr/bin/env python3
"""Fills the AES-256-GCM sealed config into the goagent source.
usage: gen_go.py <template> <out.go> <relay> <token>"""
import hashlib
import json
import sys

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

tmpl, out, relay, token = sys.argv[1:5]
key = hashlib.sha256(b"nimbus:12288/relay-core").digest()
nonce = bytes.fromhex("6e1f0c22a9d4b7e08113f5c4")  # fixed: reproducible build
cfg = json.dumps({"relay": relay, "token": token, "interval": 300, "jitter": 45}).encode()
blob = nonce + AESGCM(key).encrypt(nonce, cfg, None)
src = open(tmpl).read().replace("/*BLOB*/", ", ".join(f"0x{b:02x}" for b in blob))
open(out, "w").write(src)
