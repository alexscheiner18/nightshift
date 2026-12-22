# A small Ubuntu with a guest agent and a plain desktop, for testing vm/rebench_vm.py on a machine of its own (make_guest.sh)
FROM ubuntu:26.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      systemd systemd-sysv systemd-resolved udev dbus dbus-user-session libpam-systemd qemu-guest-agent linux-image-virtual weston iproute2 curl python3 \
      fonts-dejavu-core seatd xkb-data ca-certificates >/dev/null \
 && useradd -m -s /bin/bash tester && usermod -aG video,render,input,tty tester \
 && printf '[Match]\nName=en* eth*\n[Network]\nDHCP=ipv4\n[DHCPv4]\nClientIdentifier=mac\n' > /etc/systemd/network/10-all.network \
 && systemctl enable systemd-networkd systemd-resolved >/dev/null 2>&1; systemctl disable getty@tty1 >/dev/null 2>&1; true
RUN printf '#!/bin/sh\n(for i in 1 2 3 4 5 6 7 8 9 10; do [ -S "$XDG_RUNTIME_DIR/wayland-1" ] && break; sleep 0.5; done; WAYLAND_DISPLAY=wayland-1 systemctl --user import-environment WAYLAND_DISPLAY XDG_SESSION_TYPE) &\nexec weston --socket=wayland-1 --idle-time=0 --log=/tmp/weston.log\n' > /usr/local/bin/desk && chmod 755 /usr/local/bin/desk \
 && printf '[Unit]\nAfter=systemd-user-sessions.service\n[Service]\nUser=tester\nPAMName=login\nTTYPath=/dev/tty7\nTTYReset=yes\nTTYVHangup=yes\nStandardInput=tty-fail\nEnvironment=XDG_SESSION_TYPE=wayland XDG_SESSION_CLASS=user\nExecStartPre=+/bin/chvt 7\nExecStart=/usr/local/bin/desk\nUtmpIdentifier=tty7\nUtmpMode=user\n[Install]\nWantedBy=multi-user.target\n' > /etc/systemd/system/desk.service \
 && systemctl enable desk.service >/dev/null 2>&1; apt-get install -y -qq --no-install-recommends kbd >/dev/null; rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man; ls -l /boot
