#!/usr/bin/python3 -I
"""Root helper for rebench-bridge. Installed root-owned at /usr/local/lib/rebench-bridge/helper and allowed
in sudoers for the rebench-bridge user ONLY as this one program. It does five things, after strict checks:

  grant <disk>    give rebench-bridge READ-ONLY access to one disk (ACL; gone on unplug/reboot)
  revoke <disk>   remove that access
  smart <disk>    smartctl -x -j
  dmidecode       firmware/board inventory
  acpidump        ACPI tables (text hex dump)

<disk> must be a /dev/disk/by-id/ path of a whole disk or partition with nothing mounted on it or its
partitions, no swap, and not part of LVM/RAID/dm. It never grants write access to anything.
"""
import json
import os
import re
import stat
import subprocess
import sys

USER = "rebench-bridge"


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(2)


def check_disk(path: str, in_use_ok: bool = False) -> str:
    if not re.fullmatch(r"/dev/disk/by-id/[A-Za-z0-9._:+@-]+", path) or ".." in path:
        die("disk must be a /dev/disk/by-id/ path")
    real = os.path.realpath(path)
    if not re.fullmatch(r"/dev/(sd[a-z]+\d*|nvme\d+n\d+(p\d+)?|mmcblk\d+(p\d+)?|vd[a-z]+\d*|hd[a-z]+\d*)", real):
        die(f"{real} is not a disk this helper handles")
    try:
        if not stat.S_ISBLK(os.stat(real).st_mode):
            die(f"{real} is not a block device")
    except FileNotFoundError:
        die(f"{path} does not exist")
    out = subprocess.run(["lsblk", "-J", "-o", "PATH,MOUNTPOINTS,FSTYPE,TYPE", real],
                         capture_output=True, text=True).stdout
    def walk(d):
        yield d
        for c in d.get("children") or []:
            yield from walk(c)
    for d in json.loads(out)["blockdevices"]:
        for x in walk(d):
            if any(m for m in (x.get("mountpoints") or []) if m):
                die(f"{x['path']} is mounted; unmount it first")
            if (x.get("fstype") or "") in ("swap", "LVM2_member", "linux_raid_member", "crypto_LUKS") and \
                    x["path"] != real and x.get("type") != "part":
                die(f"{x['path']} is in use ({x['fstype']})")
            if x.get("type") in ("lvm", "raid0", "raid1", "raid5", "raid6", "raid10", "crypt", "dm"):
                die(f"{x['path']} is an active {x['type']} volume; refusing")
    name = os.path.basename(real)
    holders = f"/sys/class/block/{name}/holders"
    if os.path.isdir(holders) and os.listdir(holders):
        die(f"{real} is held by {os.listdir(holders)} (LVM/RAID/dm); refusing")
    root = subprocess.run(["findmnt", "-n", "-o", "SOURCE", "/"], capture_output=True, text=True).stdout.strip()
    rootdisk = subprocess.run(["lsblk", "-n", "-s", "-o", "PATH", root], capture_output=True, text=True).stdout.split()
    if real in rootdisk:
        die("that is (part of) the system disk; refusing")
    return real


def main():
    if len(sys.argv) < 2:
        die(__doc__)
    cmd, args = sys.argv[1], sys.argv[2:]
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
    if cmd == "grant" and len(args) == 1:
        real = check_disk(args[0])
        subprocess.run(["setfacl", "-m", f"u:{USER}:r", real], check=True, env=env)
        print(f"read-only access granted on {real}")
    elif cmd == "revoke" and len(args) == 1:
        real = os.path.realpath(args[0])
        if re.fullmatch(r"/dev/[a-z0-9]+", real):
            subprocess.run(["setfacl", "-x", f"u:{USER}", real], env=env)
        print("revoked")
    elif cmd == "smart" and len(args) == 1:
        real = check_disk(args[0], in_use_ok=True)
        p = subprocess.run(["smartctl", "-x", "-j", real], capture_output=True, text=True, env=env)
        print(p.stdout)
        if p.returncode & 0b11:  # bits 0-1: command line / device open failed
            sys.exit(1)
    elif cmd == "dmidecode" and not args:
        sys.exit(subprocess.run(["dmidecode"], env=env).returncode)
    elif cmd == "acpidump" and not args:
        sys.exit(subprocess.run(["acpidump"], env=env).returncode)
    else:
        die("usage: helper grant|revoke|smart <disk> | dmidecode | acpidump")


if __name__ == "__main__":
    main()
