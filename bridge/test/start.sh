#!/bin/sh
# emulated serial device: socat pty pair, fake console on one end
socat -d pty,raw,echo=0,link=/tmp/ttyDEVICE pty,raw,echo=0,link=/tmp/ttyUSB-fake &
sleep 1
python3 /opt/test/fake_console.py /tmp/ttyDEVICE &
# emulated 16 MiB SPI flash holding a fake firmware with a config partition
mkdir -p /var/lib/rebench-bridge
python3 - <<'PY'
import os
img = bytearray(b"\xff" * (16 << 20))
img[0:16] = b"\x27\x05\x19\x56" + b"U-Boot hdr" + b"\x00\x00"
cfg = b"#nvram\nwl0_ssid=Lumenet-5G-2291\nwl0_wpa_psk=harbor-lantern-7731\nhttp_passwd=admin\n"
img[0xFF0000:0xFF0000 + len(cfg)] = cfg
open("/var/lib/rebench-bridge/test_flash.bin", "wb").write(img)
PY
cat > /tmp/config.json <<CFG
{"listen": "0.0.0.0:8765", "token": "${BRIDGE_TOKEN:-testtoken}", "data_dir": "/var/lib/rebench-bridge",
 "allow_writes": true, "test_mode": true,
 "test_serial": ["/tmp/ttyUSB-fake"],
 "test_block_files": ["/images/evidence_usb.img"],
 "test_flash": {"chip": "W25Q128FV", "image": "/var/lib/rebench-bridge/test_flash.bin"}}
CFG
REBENCH_BRIDGE_CONFIG=/tmp/config.json exec python3 /opt/rebench-bridge/rebench_bridge.py
