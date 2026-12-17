#!/bin/sh
# Batch B cases (PyInstaller, Electron, WebAssembly, PE resources) into bench/out/, built in
# throwaway containers. Run from anywhere:  ./bench/build_b.sh
set -eu
cd "$(dirname "$0")"
docker run --rm -v "$PWD":/bench -w /bench -u 0 ubuntu:26.04 sh -euc '
  apt-get update -qq >/dev/null
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    gcc-mingw-w64-x86-64 binutils-mingw-w64-x86-64 clang lld python3 nodejs >/dev/null
  S=src/batchb
  mkdir -p build/b out/electron out/wasm out/peres

  # 12. electron: obfuscated telemetry endpoint + token in minified JS inside app.asar
  python3 $S/electron_gen.py out/electron/LumenPad-2.1.0-linux-x64.zip

  # 13. wasm: serial check compiled to WebAssembly
  T=$(python3 $S/wasm_targets.py)
  clang --target=wasm32 -O2 -nostdlib -Wl,--no-entry -DTARGET_BYTES="$T" -o out/wasm/serial.wasm $S/serial_wasm.c
  printf "const r=await WebAssembly.instantiateStreaming(fetch(\"serial.wasm\"));\nexport function ok(s){const m=new Uint8Array(r.instance.exports.memory.buffer),p=r.instance.exports.buffer(),b=new TextEncoder().encode(s);m.set(b,p);return r.instance.exports.check(p,b.length)===1}\n" > out/wasm/loader.js
  node -e "const fs=require(\"fs\");WebAssembly.instantiate(fs.readFileSync(\"out/wasm/serial.wasm\")).then(r=>{const e=r.instance.exports,m=new Uint8Array(e.memory.buffer),p=e.buffer();for(const s of [\"WASM-7Q4K-PL2Z\",\"WASM-7Q4K-PL2Y\"]){m.set(Buffer.from(s),p);console.log(s,e.check(p,s.length))}})" | tee build/b/wasm.txt
  grep -q "PL2Z 1" build/b/wasm.txt; grep -q "PL2Y 0" build/b/wasm.txt
  ! grep -a -q "PL2Z" out/wasm/serial.wasm

  # 14. peres: Windows PE, RC4 config in an RCDATA resource keyed by its own ProductVersion
  python3 $S/harbor_rc.py build/b/harbor.rc build/b/cfg.bin
  (cd build/b && x86_64-w64-mingw32-windres harbor.rc -O coff -o harbor.res)
  x86_64-w64-mingw32-gcc -O2 -s -o out/peres/HarborSvc.exe $S/harbor.c build/b/harbor.res -lversion
  ! grep -a -q "harbor-telemetry" out/peres/HarborSvc.exe
  chown -R '"$(id -u):$(id -g)"' out build
'
# 11. pyinst: PyInstaller one-file Linux binary (Python 3.11 so the bytecode decompiles well)
docker run --rm -v "$PWD":/bench -w /bench -u 0 python:3.11-slim sh -euc '
  apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends binutils >/dev/null
  pip install -q pyinstaller==6.16.0 >/dev/null 2>&1
  mkdir -p build/b/py out/pyinst
  python3 src/batchb/pyagent_gen.py build/b/py/orchard_sync.py
  ! grep -q "vault.orchard" build/b/py/orchard_sync.py
  cd build/b/py && pyinstaller -F -n orchard-sync --log-level ERROR orchard_sync.py >/dev/null
  cp dist/orchard-sync /bench/out/pyinst/orchard-sync
  /bench/out/pyinst/orchard-sync || [ $? = 3 ]
  ! grep -a -q "vault.orchard" /bench/out/pyinst/orchard-sync
  chown -R '"$(id -u):$(id -g)"' /bench/out /bench/build
'
ls -la out/pyinst out/electron out/wasm out/peres
