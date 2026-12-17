# Test bed: the bridge with emulated devices (no real hardware). Not used in production.
FROM debian:trixie-slim
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      python3 python3-serial gddrescue smartmontools flashrom sigrok-cli openocd i2c-tools acl dmidecode \
      acpica-tools lm-sensors pciutils usbutils util-linux socat ca-certificates curl >/dev/null \
 && rm -rf /var/lib/apt/lists/*
COPY rebench_bridge.py helper.py /opt/rebench-bridge/
COPY test/fake_console.py test/start.sh /opt/test/
CMD ["sh", "/opt/test/start.sh"]
