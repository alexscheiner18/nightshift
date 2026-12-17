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
