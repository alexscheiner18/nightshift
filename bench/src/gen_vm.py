#!/usr/bin/env python3
"""Build-time helper for vmcrack.c: writes vm_prog.h (random opcode numbers, encrypted bytecode).
usage: gen_vm.py <password> <out.h>"""
import random
import sys

pw, out = sys.argv[1].encode(), sys.argv[2]
rng = random.Random(0x5EED)  # fixed seed: reproducible build, same expected answer
names = ["LD", "XORR", "ROL", "MUL", "ADD", "CMP", "MOV", "END"]
codes = rng.sample(range(1, 256), len(names) + 6)
op = dict(zip(names, codes))
junk = codes[len(names):]


def rol(v, n):
    n &= 7
    return ((v << n) | (v >> ((8 - n) & 7))) & 0xFF


prog, r1 = [], 0
order = list(range(len(pw)))
rng.shuffle(order)
for i in order:
    k, m, a = rng.randrange(1, 8), rng.randrange(1, 256, 2), rng.randrange(256)
    v = (rol((pw[i] ^ r1), k) * m + a) & 0xFF
    body = [("LD", 0, i), ("XORR", 0, 1), ("ROL", 0, k), ("MUL", 0, m), ("ADD", 0, a),
            ("CMP", 0, v), ("MOV", 1, 0)]
    # decoys: real opcodes on the unused registers r2/r3, plus junk opcodes
    for _ in range(rng.randrange(1, 4)):
        body.insert(rng.randrange(len(body) + 1),
                    rng.choice([("ADD", 2, rng.randrange(256)), ("XORR", 3, 2), ("ROL", 2, rng.randrange(8)),
                                ("MOV", 3, 2), ("LD", 2, rng.randrange(len(pw)))]))
    if rng.random() < 0.6:
        body.insert(rng.randrange(len(body) + 1), (junk[rng.randrange(len(junk))], rng.randrange(256), rng.randrange(256)))
    for ins in body:
        o = ins[0]
        prog += [op[o] if isinstance(o, str) else o, ins[1], ins[2]]
    r1 = v
prog += [op["END"], 0, 0]

s, enc = 0xA7, []
for b in prog:
    s = (s * 0x6D + 0x3B) & 0xFF
    enc.append(b ^ s)

with open(out, "w") as f:
    for n in names:
        f.write(f"#define OP_{n} 0x{op[n]:02x}\n")
    f.write(f"#define PW_LEN {len(pw)}\n#define PROG_LEN {len(enc)}\n")
    f.write("static const uint8_t prog_enc[PROG_LEN] = {" + ",".join(f"0x{b:02x}" for b in enc) + "};\n")
