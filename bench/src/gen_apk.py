#!/usr/bin/env python3
"""Fills the secrets into the Java sources of the apk case.
usage: gen_apk.py <src_dir> <out_dir> <api_key> <pro_code> <url>"""
import pathlib
import shutil
import sys

src, out, key, code, url = sys.argv[1:6]
PKG = "com.lumen.notes"


def jhash(s):  # java.lang.String.hashCode
    h = 0
    for ch in s:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    return h


def enc(text, tweak):
    s = jhash(PKG) ^ tweak
    out = []
    for ch in text:
        s = (s * 1103515245 + 12345) & 0xFFFFFFFF
        out.append((ord(ch) ^ (s >> 16)) & 0xFF)
    return out


table = []
for i, ch in enumerate(code):
    v = ((ord(ch) ^ ord(key[i % len(key)])) + 3 * i) & 0xFF
    r = (i % 5) + 1
    table.append(((v << r) | (v >> (8 - r))) & 0xFF)

shutil.rmtree(out, ignore_errors=True)
shutil.copytree(src, out)
j = lambda xs: ", ".join(str(x) for x in xs)
for name, marks in {"c.java": {"KEY": enc(key, 0x5A17), "URL": enc(url, 0x1F00)},
                    "a.java": {"TABLE": table}}.items():
    f = pathlib.Path(out, "java/com/lumen/notes/a", name)
    t = f.read_text()
    for m, v in marks.items():
        t = t.replace("/*%s*/" % m, j(v))
    f.write_text(t)
