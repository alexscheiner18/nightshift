# .NET decompiler (ILSpy command line), built in its own stage so the SDK stays out of the image.
FROM ubuntu:26.04 AS ilspy
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends dotnet-sdk-10.0 ca-certificates \
 && DOTNET_CLI_TELEMETRY_OPTOUT=1 dotnet tool install --tool-path /opt/ilspy ilspycmd --version 11.3.0.10298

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
ENV DOTNET_ROLL_FORWARD=Major DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1 DOTNET_ROOT=/usr/lib/dotnet

COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /venv && /venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt
ENV PATH="/venv/bin:$PATH" PYTHONUNBUFFERED=1

# Headless Chromium for browser_test (the model tests the HTML tools it builds; sandbox has no network).
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw
RUN /venv/bin/playwright install --with-deps --only-shell chromium && chmod -R a+rX /opt/pw \
 && rm -rf /var/lib/apt/lists/*

RUN useradd -u 10001 -m app && mkdir -p /data /jobs && chown app:app /data /jobs
COPY ghidra_scripts /opt/rebench/ghidra_scripts
COPY app /app
WORKDIR /app
USER app

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
