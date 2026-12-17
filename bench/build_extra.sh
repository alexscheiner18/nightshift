#!/bin/sh
# Extra native cases that need cross compilers: builds into bench/out/ with a throwaway container.
# Run from anywhere:  ./bench/build_extra.sh
set -eu
cd "$(dirname "$0")"
docker run --rm -v "$PWD":/bench -w /bench -u 0 ubuntu:26.04 sh -euc '
  apt-get update -qq >/dev/null
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    gcc libc6-dev gcc-aarch64-linux-gnu libc6-dev-arm64-cross qemu-user gcc-arm-none-eabi binutils-arm-none-eabi \
    dosfstools mtools fdisk libimage-exiftool-perl sleuthkit >/dev/null
  mkdir -p build out/armdebug out/stm32 out/usbimg

  # 10. armdebug: stripped static AArch64, unlock code derived at runtime (debug it under qemu)
  aarch64-linux-gnu-gcc -O2 -static -s -o out/armdebug/meterd-svc src/meterd.c
  gcc -O2 -DPRINT_CODE -o build/meterd-print src/meterd.c
  ./build/meterd-print SM-40021-77 x | head -1 > out/armdebug.expected
  echo "expected code: $(cat out/armdebug.expected)"
  qemu-aarch64 ./out/armdebug/meterd-svc SM-40021-77 "$(cat out/armdebug.expected)"
  ! qemu-aarch64 ./out/armdebug/meterd-svc SM-40021-77 AAAA-AAAA-AAAA-AAAA
  ! grep -a -q "$(cat out/armdebug.expected)" out/armdebug/meterd-svc
  mv out/armdebug.expected build/armdebug.expected

  # 15. stm32: bare-metal STM32F103 firmware as a raw flash image; only register writes say what it does
  arm-none-eabi-gcc -mcpu=cortex-m3 -mthumb -O2 -nostdlib -ffreestanding -Wl,--gc-sections -T src/stm32fw.ld -o build/stm32fw.elf src/stm32fw.c
  arm-none-eabi-objcopy -O binary build/stm32fw.elf out/stm32/sensor-node_v0.9.bin
  ! strings out/stm32/sensor-node_v0.9.bin | grep -qi usart

  # 16. usbimg: USB stick image with a deleted passphrase file and an EXIF-tagged photo
  sh src/forensic/make_usb.sh out/usbimg/evidence_usb.img
  fls -r -p -o 2048 out/usbimg/evidence_usb.img | grep -q "\* .*ecovery.txt"
  ! fls -r -p -o 2048 -u out/usbimg/evidence_usb.img | grep -q recovery.txt
  chown -R '"$(id -u):$(id -g)"' out build
'
ls -la out/armdebug out/stm32 out/usbimg; cat build/armdebug.expected
