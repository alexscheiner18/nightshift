#!/bin/sh
# Install the RE Bench hardware bridge on a Debian-family machine (Kali, Raspberry Pi OS, Ubuntu, Debian).
# Run from this folder:   sudo sh install.sh
# Re-running upgrades the code and keeps the existing token and config.
set -eu
[ "$(id -u)" = 0 ] || { echo "run with sudo: sudo sh install.sh"; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
U=rebench-bridge
PORT=${PORT:-8765}

echo "== packages"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  python3 python3-serial gddrescue smartmontools flashrom sigrok-cli openocd i2c-tools acl \
  dmidecode acpica-tools lm-sensors pciutils usbutils sudo util-linux >/dev/null
# acpidump comes from acpica-tools on Debian; on some releases it is a separate package
command -v acpidump >/dev/null || apt-get install -y -qq acpidump >/dev/null 2>&1 || true
# Android phones (Creator: install and try apps the model built). Optional; the udev rules let plugdev use them.
apt-get install -y -qq --no-install-recommends adb android-sdk-platform-tools-common >/dev/null 2>&1 \
  || apt-get install -y -qq --no-install-recommends adb >/dev/null 2>&1 || echo "   (adb not available: no Android support)"

echo "== user $U"
id $U >/dev/null 2>&1 || useradd --system --home-dir /var/lib/rebench-bridge --shell /usr/sbin/nologin $U
for g in dialout plugdev i2c spi gpio; do getent group $g >/dev/null && usermod -aG $g $U; done
install -d -o $U -g $U -m 0750 /var/lib/rebench-bridge

echo "== files"
install -d -m 0755 /opt/rebench-bridge /usr/local/lib/rebench-bridge
install -m 0644 "$HERE/rebench_bridge.py" /opt/rebench-bridge/rebench_bridge.py
install -o root -g root -m 0755 "$HERE/helper.py" /usr/local/lib/rebench-bridge/helper
cat > /etc/sudoers.d/rebench-bridge <<EOF
# RE Bench bridge: may run only its root helper (read-only disk access, SMART, dmidecode, acpidump)
$U ALL=(root) NOPASSWD: /usr/local/lib/rebench-bridge/helper
EOF
chmod 0440 /etc/sudoers.d/rebench-bridge
visudo -cf /etc/sudoers.d/rebench-bridge >/dev/null

# Let the bridge user open USB programmers/probes (CH341A, FT2232, ST-Link, J-Link, CMSIS-DAP, Pico probe)
cat > /etc/udev/rules.d/60-rebench-bridge.rules <<'EOF'
SUBSYSTEM=="usb", ATTR{idVendor}=="1a86", ATTR{idProduct}=="5512", MODE="0660", GROUP="plugdev"
SUBSYSTEM=="usb", ATTR{idVendor}=="0403", ATTR{idProduct}=="6010|6014", MODE="0660", GROUP="plugdev"
SUBSYSTEM=="usb", ATTR{idVendor}=="0483", ATTR{idProduct}=="3748|374b|374e|374f|3753|3754|dada", MODE="0660", GROUP="plugdev"
SUBSYSTEM=="usb", ATTR{idVendor}=="1366", MODE="0660", GROUP="plugdev"
SUBSYSTEM=="usb", ATTR{idVendor}=="2e8a", ATTR{idProduct}=="000c", MODE="0660", GROUP="plugdev"
SUBSYSTEM=="usb", ATTR{idVendor}=="0d28", ATTR{idProduct}=="0204", MODE="0660", GROUP="plugdev"
# ModemManager opens new serial ports to probe for cellular modems and holds them ("Device or resource busy").
# Keep it off Linux USB gadget consoles (phones/boards running Linux) and common USB-UART adapters.
ACTION=="add|change", SUBSYSTEM=="usb", ATTRS{idVendor}=="0525", ATTRS{idProduct}=="a4a2|a4a7|a4aa", ENV{ID_MM_DEVICE_IGNORE}="1"
ACTION=="add|change", SUBSYSTEM=="usb", ATTRS{idVendor}=="1d6b", ATTRS{idProduct}=="0104|0106", ENV{ID_MM_DEVICE_IGNORE}="1"
ACTION=="add|change", SUBSYSTEMS=="usb", ATTRS{idVendor}=="0525|1d6b|10c4|0403|1a86|067b", ENV{ID_MM_DEVICE_IGNORE}="1"
EOF
udevadm control --reload-rules && udevadm trigger --subsystem-match=usb || true

echo "== config"
install -d -m 0755 /etc/rebench-bridge
if [ ! -f /etc/rebench-bridge/config.json ]; then
  TS=$(tailscale ip -4 2>/dev/null | head -1 || true)
  LAN=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')
  ADDR=${LISTEN:-${TS:-$LAN}}
  TOKEN=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))")
  cat > /etc/rebench-bridge/config.json <<EOF
{
  "listen": "$ADDR:$PORT",
  "token": "$TOKEN",
  "data_dir": "/var/lib/rebench-bridge",
  "allow_writes": true
}
EOF
elif [ -n "${LISTEN:-}" ]; then
  # an explicit LISTEN on a re-run moves the existing config to that address (token kept)
  LISTEN_TO="$LISTEN:$PORT" python3 -c "import json,os;p='/etc/rebench-bridge/config.json';c=json.load(open(p));c['listen']=os.environ['LISTEN_TO'];open(p,'w').write(json.dumps(c,indent=2)+'\n')"
fi
chown root:$U /etc/rebench-bridge/config.json
chmod 0640 /etc/rebench-bridge/config.json

echo "== service"
cat > /etc/systemd/system/rebench-bridge.service <<EOF
[Unit]
Description=RE Bench hardware bridge
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
User=$U
Group=$U
ExecStart=/usr/bin/python3 -I /opt/rebench-bridge/rebench_bridge.py
Restart=on-failure
RestartSec=5
ProtectSystem=strict
ReadWritePaths=/var/lib/rebench-bridge -/run/sudo -/var/lib/sudo
ProtectHome=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
UMask=0027

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now rebench-bridge >/dev/null
systemctl restart rebench-bridge
sleep 2
systemctl --no-pager --lines=3 status rebench-bridge | sed -n 1,5p

L=$(python3 -c "import json;print(json.load(open('/etc/rebench-bridge/config.json'))['listen'])")
T=$(python3 -c "import json;print(json.load(open('/etc/rebench-bridge/config.json'))['token'])")
echo
echo "Bridge is running. In RE Bench open Hardware and enter:"
echo "  Address: http://${ADVERTISE:-$L}"
echo "  Token:   $T"
echo "(the token is also in /etc/rebench-bridge/config.json, readable by root and the bridge only)"
