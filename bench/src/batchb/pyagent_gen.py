"""Writes pyagent.py: a 'backup sync helper' whose upload URL and API key are XOR-encrypted with a
SHA-256 keystream derived from a string built at runtime. Plaintext never appears in the source."""
import base64, hashlib, json, sys
cfg = json.dumps({"upload": "https://vault.orchard-sync.invalid/v2/upload", "api_key": "OS-API-55Q8-RT2K",
                  "interval": 900}).encode()
seed = "orchard-" + str(7 * 191) + "-sync"
ks = b""
i = 0
while len(ks) < len(cfg):
    ks += hashlib.sha256(seed.encode() + i.to_bytes(4, "big")).digest()
    i += 1
blob = base64.b64encode(bytes(a ^ b for a, b in zip(cfg, ks))).decode()
src = f'''import base64, hashlib, json, os, sys, time

_B = "{blob}"


def _ks(n):
    s = "orchard-" + str(7 * 191) + "-sync"
    out, i = b"", 0
    while len(out) < n:
        out += hashlib.sha256(s.encode() + i.to_bytes(4, "big")).digest()
        i += 1
    return out


def load_config():
    raw = base64.b64decode(_B)
    return json.loads(bytes(a ^ b for a, b in zip(raw, _ks(len(raw)))))


def collect(paths):
    files = []
    for p in paths:
        for root, _, names in os.walk(p):
            files += [os.path.join(root, n) for n in names]
    return files


def main():
    cfg = load_config()
    if "--dry-run" in sys.argv:
        print("would upload", len(collect(sys.argv[2:] or ["."])), "files")
        return 0
    print("sync helper 1.4: no network in this build")
    return 3


if __name__ == "__main__":
    sys.exit(main())
'''
open(sys.argv[1], "w").write(src)
