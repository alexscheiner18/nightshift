#!/bin/sh
# Extra native cases that need cross compilers: builds into bench/out/ with a throwaway container.
# Run from anywhere:  ./bench/build_extra.sh
set -eu
cd "$(dirname "$0")"
docker run --rm -v "$PWD":/bench -w /bench -u 0 ubuntu:26.04 sh -euc '
  apt-get update -qq >/dev/null
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    gcc libc6-dev gcc-aarch64-linux-gnu libc6-dev-arm64-cross qemu-user >/dev/null
  mkdir -p build out/armdebug

  # 10. armdebug: stripped static AArch64, unlock code derived at runtime (debug it under qemu)
  aarch64-linux-gnu-gcc -O2 -static -s -o out/armdebug/meterd-svc src/meterd.c
  gcc -O2 -DPRINT_CODE -o build/meterd-print src/meterd.c
  ./build/meterd-print SM-40021-77 x | head -1 > out/armdebug.expected
  echo "expected code: $(cat out/armdebug.expected)"
  qemu-aarch64 ./out/armdebug/meterd-svc SM-40021-77 "$(cat out/armdebug.expected)"
  ! qemu-aarch64 ./out/armdebug/meterd-svc SM-40021-77 AAAA-AAAA-AAAA-AAAA
  ! grep -a -q "$(cat out/armdebug.expected)" out/armdebug/meterd-svc
  mv out/armdebug.expected build/armdebug.expected
  chown -R '"$(id -u):$(id -g)"' out build
'
ls -la out/armdebug; cat build/armdebug.expected
