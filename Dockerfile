# .NET decompiler (ILSpy command line), built in its own stage so the SDK stays out of the image.
FROM ubuntu:26.04 AS ilspy
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends dotnet-sdk-10.0 ca-certificates \
 && DOTNET_CLI_TELEMETRY_OPTOUT=1 dotnet tool install --tool-path /opt/ilspy ilspycmd --version 11.3.0.10298

# Python bytecode decompiler/disassembler (pycdc, pycdas), pinned commit, built in its own stage.
FROM ubuntu:26.04 AS pycdc
ARG PYCDC_COMMIT=b4289760970dbc399684f1e155ec6d1ea1cc787e
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      cmake g++ make python3 curl ca-certificates \
 && curl -fsSL -o /tmp/p.tgz https://github.com/zrax/pycdc/archive/$PYCDC_COMMIT.tar.gz \
 && mkdir /src && tar xzf /tmp/p.tgz -C /src --strip-components=1 \
 && cmake -S /src -B /b -DCMAKE_BUILD_TYPE=Release >/dev/null && make -C /b -j4 pycdc pycdas >/dev/null \
 && mkdir -p /opt/pycdc && cp /b/pycdc /b/pycdas /opt/pycdc/

FROM ubuntu:26.04

# One image, two containers: "rebench" (web UI + agent, has network to reach Ollama)
# and "rebench-sandbox" (runs every RE tool, no network). See docker-compose.yml.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      python3 python3-venv ca-certificates curl unzip file \
      # static analysis
      radare2 binutils-multiarch yara openssl \
      # firmware / archives / filesystems
      binwalk 7zip squashfs-tools cpio mtd-utils lz4 zstd xz-utils lzop upx-ucl \
      u-boot-tools device-tree-compiler \
      # captures
      tshark sigrok-cli \
      # Android / Java (apktool) and Ghidra both need Java
      apktool default-jdk-headless \
      # .NET runtime for ILSpy
      dotnet-runtime-10.0 \
      # dynamic analysis (only ever runs in the no-network sandbox)
      qemu-user gdb-multiarch strace \
 && rm -rf /var/lib/apt/lists/*

# Ghidra headless decompiler, official NSA release, checksum-verified.
ARG GHIDRA_URL=https://github.com/NationalSecurityAgency/ghidra/releases/download/Ghidra_12.2_build/ghidra_12.2_PUBLIC_20261016.zip
ARG GHIDRA_SHA256=2c2cd776db3c1f6a097ba418922378ac3649cadd5e844a6f5f088ae628a7be67
RUN curl -fsSL -o /tmp/ghidra.zip "$GHIDRA_URL" \
 && echo "$GHIDRA_SHA256  /tmp/ghidra.zip" | sha256sum -c - \
 && unzip -q /tmp/ghidra.zip -d /opt && rm /tmp/ghidra.zip \
 && mv /opt/ghidra_* /opt/ghidra \
 && sed -i 's/^MAXMEM=.*/MAXMEM=3G/' /opt/ghidra/support/analyzeHeadless

# Java/Android decompiler (jadx), checksum-verified.
ARG JADX_URL=https://github.com/skylot/jadx/releases/download/v1.5.7/jadx-1.5.7.zip
ARG JADX_SHA256=1755e4242ade71a077438723689f404079592ec7764a3a0572f98fef94ebcbf3
RUN curl -fsSL -o /tmp/jadx.zip "$JADX_URL" \
 && echo "$JADX_SHA256  /tmp/jadx.zip" | sha256sum -c - \
 && unzip -q /tmp/jadx.zip -d /opt/jadx && rm /tmp/jadx.zip && chmod +x /opt/jadx/bin/jadx
COPY --from=ilspy --chmod=755 /opt/ilspy /opt/ilspy

# Mandiant FLARE tools, standalone Linux builds, checksum-verified:
# capa (what a binary does), FLOSS (obfuscated/stack strings), GoReSym (Go symbol recovery).
ARG CAPA_URL=https://github.com/mandiant/capa/releases/download/v10.0.0/capa-v10.0.0-linux.zip
ARG CAPA_SHA256=96cb5115f495024a478b0e9f9f77f9027058155589235fbd4c50e7382055fcca
ARG FLOSS_URL=https://github.com/mandiant/flare-floss/releases/download/v3.2.0/floss-v3.2.0-linux.zip
ARG FLOSS_SHA256=c449366960b688769b6510662cd6db6a3bf9edada4e8a8878056becd324df52c
ARG GORESYM_URL=https://github.com/mandiant/GoReSym/releases/download/v3.4.1/GoReSym-linux.zip
ARG GORESYM_SHA256=a557124857f95a589f8ce3525119c2d18c7c7fc7c4225c92ff94e3effb38748d
RUN set -e; mkdir -p /opt/flare; for t in "capa $CAPA_URL $CAPA_SHA256" "floss $FLOSS_URL $FLOSS_SHA256" "goresym $GORESYM_URL $GORESYM_SHA256"; do \
      set -- $t; curl -fsSL -o /tmp/$1.zip "$2"; echo "$3  /tmp/$1.zip" | sha256sum -c -; \
      mkdir -p /opt/flare/$1; unzip -q /tmp/$1.zip -d /opt/flare/$1; rm /tmp/$1.zip; done; \
    chmod -R a+rX /opt/flare; find /opt/flare -type f \( -name capa -o -name floss -o -name GoReSym \) -exec chmod 755 {} + ; \
    ls -R /opt/flare | head -20
# Detect It Easy (compiler / packer / protector / format signatures), CLI used via diec.
ARG DIE_URL=https://github.com/horsicq/DIE-engine/releases/download/4.0.0/die_4.0.0_noble_amd64.deb
ARG DIE_SHA256=4cd107f2269c5ddcd3327272a279c5c9d7e726ff194a2d4c5fe46f9f90427480
RUN set -e; curl -fsSL -o /tmp/die.deb "$DIE_URL"; echo "$DIE_SHA256  /tmp/die.deb" | sha256sum -c -; \
    apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends /tmp/die.deb; \
    rm -rf /tmp/die.deb /var/lib/apt/lists/*; diec --version
# WebAssembly toolkit (wasm-decompile, wasm2wat, wasm-objdump) and the Python bytecode decompiler.
# Wine runs Windows console programs in the no-network sandbox (32- and 64-bit, WoW64).
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends wabt wine64 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=pycdc --chmod=755 /opt/pycdc /opt/pycdc
# Disk-image forensics and recovery (on image files only), file metadata, ACPI tables, UEFI firmware.
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      sleuthkit testdisk foremost ewf-tools libimage-exiftool-perl acpica-tools dosfstools mtools poppler-utils golang-go nodejs \
 && rm -rf /var/lib/apt/lists/*
# Creator, Linux desktop apps: GTK 4 for the system Python, a virtual screen to run them headless,
# xdotool to click and type, scrot for screenshots, dpkg-deb (base image) for .deb packages.
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      python3-gi python3-gi-cairo gir1.2-gtk-4.0 python3-pytest xvfb xauth xdotool scrot x11-utils \
      dbus dbus-x11 fonts-dejavu-core adwaita-icon-theme at-spi2-core gir1.2-atspi-2.0 zip \
 && rm -rf /var/lib/apt/lists/*
# Creator, Android apps (the JDK is already here for Ghidra): Google's Android build tools and platform (official zips, SHA-1 from Google's
# repository2-3.xml). Off unless built with --build-arg ANDROID_SDK=yes, which means the user has read and
# accepted the Android SDK License Agreement (https://developer.android.com/studio/terms).
ARG ANDROID_SDK=no
ARG ANDROID_BT_URL=https://dl.google.com/android/repository/build-tools_r36.1_linux.zip
ARG ANDROID_BT_SHA1=936a0d6bd5ae3e2118a7567dddbc95ff67ed46e9
ARG ANDROID_PF_URL=https://dl.google.com/android/repository/platform-36_r02.zip
ARG ANDROID_PF_SHA1=2c1a80dd4d9f7d0e6dd336ec603d9b5c55a6f576
RUN if [ "$ANDROID_SDK" = yes ]; then set -e; \
      mkdir -p /opt/android-sdk/build-tools /opt/android-sdk/platforms /tmp/asdk; \
      curl -fsSL -o /tmp/asdk/bt.zip "$ANDROID_BT_URL" && echo "$ANDROID_BT_SHA1  /tmp/asdk/bt.zip" | sha1sum -c -; \
      curl -fsSL -o /tmp/asdk/pf.zip "$ANDROID_PF_URL" && echo "$ANDROID_PF_SHA1  /tmp/asdk/pf.zip" | sha1sum -c -; \
      unzip -q /tmp/asdk/bt.zip -d /tmp/asdk/bt && mv /tmp/asdk/bt/* /opt/android-sdk/build-tools/36.1.0; \
      unzip -q /tmp/asdk/pf.zip -d /tmp/asdk/pf && mv /tmp/asdk/pf/* /opt/android-sdk/platforms/android-36; \
      rm -rf /tmp/asdk; chmod -R a+rX /opt/android-sdk; \
    fi
COPY --chmod=755 app/bin/apkbuild /opt/rebench/bin/apkbuild
ARG UEFIEXTRACT_URL=https://github.com/LongSoft/UEFITool/releases/download/A78/UEFIExtract_NE_A78_x64_linux.zip
ARG UEFIEXTRACT_SHA256=c77cdfbffd5654e639da24af1500de061d2d5f6807736ea4407e65d136a874b6
RUN curl -fsSL -o /tmp/ue.zip "$UEFIEXTRACT_URL" && echo "$UEFIEXTRACT_SHA256  /tmp/ue.zip" | sha256sum -c - \
 && mkdir -p /opt/uefi && unzip -q /tmp/ue.zip -d /opt/uefi && rm /tmp/ue.zip && mv /opt/uefi/uefiextract /opt/uefi/UEFIExtract && chmod 755 /opt/uefi/UEFIExtract
# CMSIS-SVD register maps for common microcontrollers (cmsis-svd-data, pinned commit), xz-compressed.
ARG SVD_COMMIT=c65f8551e57c770344d229dcaa0bf838fa29aff4
ARG SVD_FILES="STMicro/STM32F030 STMicro/STM32F042x STMicro/STM32F072x STMicro/STM32F103xx STMicro/STM32F20x STMicro/STM32F303 STMicro/STM32F401 STMicro/STM32F407 STMicro/STM32F411 STMicro/STM32F7x6 STMicro/STM32F765 STMicro/STM32G071 STMicro/STM32G0B1 STMicro/STM32H743x STMicro/STM32L0x3 STMicro/STM32L4x1 STMicro/STM32L4x6 Nordic/nrf51 Nordic/nrf52 Nordic/nrf52840 Nordic/nrf9160 Nordic/nrf5340_application RaspberryPi/rp2040 Espressif/esp32 Espressif/esp32c3 Espressif/esp32s3 Espressif-Community/esp8266 Atmel/ATSAMD21G18A Atmel/ATSAM3X8E Atmel/ATSAME51J19A Freescale/MK20D7 Freescale/MKL25Z4 NXP/LPC176x5x_v0.2 NXP/MIMXRT1062 GigaDevice/GD32VF103 SiFive-Community/e310x TexasInstruments/TM4C123GH6PM TexasInstruments/MSP432P401R"
RUN set -e; mkdir -p /opt/svd; for f in $SVD_FILES; do \
      curl -fsSL "https://raw.githubusercontent.com/cmsis-svd/cmsis-svd-data/$SVD_COMMIT/data/$f.svd" | xz -9 > /opt/svd/$(basename $f).svd.xz; done; \
    ls /opt/svd | wc -l; du -sh /opt/svd
ENV DOTNET_ROLL_FORWARD=Major DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1 DOTNET_ROOT=/usr/lib/dotnet

COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /venv && /venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt
# pyinstxtractor-ng pins an old pycryptodome (only needed for encrypted pre-6.0 bundles): no deps.
RUN /venv/bin/pip install --no-cache-dir --no-deps pyinstxtractor-ng==2026.7.3
ENV PATH="/venv/bin:$PATH" PYTHONUNBUFFERED=1

# Headless Chromium for browser_test (the model tests the HTML tools it builds; sandbox has no network).
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw
RUN /venv/bin/playwright install --with-deps --only-shell chromium && chmod -R a+rX /opt/pw \
 && rm -rf /var/lib/apt/lists/*

# Tools added from the Tools page that look for their files at fixed paths run through proot.
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends proot \
 && rm -rf /var/lib/apt/lists/*

# Keep this late so changes do not invalidate the Ghidra and browser layers.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      gcc-aarch64-linux-gnu g++-aarch64-linux-gnu libc6-dev-arm64-cross \
      build-essential python3-dev flex bison bc libssl-dev libelf-dev \
      qemu-system-arm qemu-system-mips qemu-system-x86 seabios \
      android-sdk-libsparse-utils e2fsprogs unar lziprecover libhyperscan-dev \
      liblzo2-dev zlib1g-dev libmagic1t64 libarchive-dev gpg \
 && rm -rf /var/lib/apt/lists/*
RUN /venv/bin/pip install --no-cache-dir numpy==2.5.5 scipy==1.18.1 Pillow==13.0.0 scapy==2.8.0 cantools==46.0.0 \
 && /venv/bin/python -I -c "import numpy, scipy.signal, PIL.Image, scapy.all, cantools"
# Isolate CLI dependencies from the app and its Python scripts.
RUN /usr/bin/python3 -m venv /opt/firmware \
 && /opt/firmware/bin/pip install --no-cache-dir 'setuptools<82' unblob==26.11.26 vmlinux-to-elf==1.4.0 \
 && /opt/firmware/bin/unblob --help >/dev/null \
 && /opt/firmware/bin/vmlinux-to-elf --help >/dev/null
RUN /usr/bin/python3 -m venv /opt/inventory \
 && /opt/inventory/bin/pip install --no-cache-dir 'setuptools>=70,<82' volatility3==2.28.2 cve-bin-tool==3.4 \
 && /opt/inventory/bin/vol --offline --help >/dev/null \
 && /opt/inventory/bin/cve-bin-tool --version
RUN printf 'int main(void){return 0;}\n' | aarch64-linux-gnu-gcc -static -x c - -o /tmp/arm-check \
 && qemu-aarch64 /tmp/arm-check && rm /tmp/arm-check \
 && qemu-system-aarch64 --version && qemu-system-arm --version && qemu-system-x86_64 --version \
 && qemu-system-mips --version && qemu-system-mipsel --version

# MCP client library (app/mcp_client.py).
RUN /venv/bin/pip install --no-cache-dir mcp==2.4.0

# /vm is where the socket of the virtual machine helper appears (vm/Dockerfile makes the same folder)
RUN useradd -u 10001 -m app && mkdir -p /data /jobs /secrets && chown app:app /data /jobs /secrets && chmod 700 /secrets \
 && install -d -o 65534 -g 10001 -m 2750 /vm
COPY ghidra_scripts /opt/rebench/ghidra_scripts
COPY app /app
WORKDIR /app
USER app

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
