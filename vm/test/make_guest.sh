#!/bin/sh
# Makes the throwaway test machine "rebench-selftest" in this server's libvirt (make_guest.sh), or removes it and
# everything that belongs to it (make_guest.sh remove). Needs docker, virsh and membership in the libvirt group.
set -eu
export LIBVIRT_DEFAULT_URI=qemu:///system; N=rebench-selftest; cd "$(dirname "$0")"
remove() {
  virsh destroy $N >/dev/null 2>&1 || true
  virsh undefine $N --snapshots-metadata >/dev/null 2>&1 || true
  for v in $N.qcow2 $N.vmlinuz; do virsh vol-delete $v --pool default >/dev/null 2>&1 || true; done
}
remove; [ "${1:-}" = remove ] && { docker rmi $N >/dev/null 2>&1 || true; echo "removed"; exit 0; }
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
docker build -q -t $N -f guest.Dockerfile . >/dev/null
c=$(docker create $N); docker export "$c" -o "$W/root.tar"; docker rm "$c" >/dev/null
docker run --rm --network none -u "$(id -u):$(id -g)" -v "$W:/w" rebench:latest sh -ec '
  cd /w; k=$(tar -tf root.tar | grep "^boot/vmlinuz-" | head -1); tar -xOf root.tar "$k" > vmlinuz
  tar --delete -f root.tar .dockerenv etc/hostname etc/resolv.conf   # with these it would believe it is a container
  mkdir -p x/etc; echo selftest > x/etc/hostname; ln -s ../run/systemd/resolve/stub-resolv.conf x/etc/resolv.conf
  tar -rf root.tar --owner=0 --group=0 -C x etc/hostname etc/resolv.conf
  truncate -s 4G disk.raw; LC_ALL=C.UTF-8 mke2fs -q -t ext4 -L root -d root.tar disk.raw'
qemu-img convert -O qcow2 "$W/disk.raw" "$W/disk.qcow2"
virsh vol-create-as default $N.qcow2 4G --format qcow2 >/dev/null; virsh vol-upload $N.qcow2 "$W/disk.qcow2" --pool default
virsh vol-create-as default $N.vmlinuz "$(stat -c %s "$W/vmlinuz")" --format raw >/dev/null; virsh vol-upload $N.vmlinuz "$W/vmlinuz" --pool default
D=$(dirname "$(virsh vol-path $N.qcow2 --pool default)")
cat > "$W/vm.xml" <<X
<domain type='kvm'><name>$N</name><description>Throwaway machine for RE Bench's own tests</description>
<memory unit='MiB'>1024</memory><vcpu>2</vcpu>
<os><type arch='x86_64' machine='q35'>hvm</type><kernel>$D/$N.vmlinuz</kernel><cmdline>root=/dev/vda rw console=ttyS0</cmdline></os>
<features><acpi/><apic/></features><cpu mode='host-passthrough'/><on_poweroff>destroy</on_poweroff><on_reboot>restart</on_reboot>
<devices><disk type='file' device='disk'><driver name='qemu' type='qcow2' discard='unmap'/><source file='$D/$N.qcow2'/><target dev='vda' bus='virtio'/></disk>
<interface type='network'><source network='default'/><model type='virtio'/></interface>
<serial type='pty'/><channel type='unix'><target type='virtio' name='org.qemu.guest_agent.0'/></channel>
<input type='tablet' bus='usb'/><graphics type='vnc' port='-1' autoport='yes'/><video><model type='virtio' heads='1' primary='yes'/></video>
<rng model='virtio'><backend model='random'>/dev/urandom</backend></rng></devices></domain>
X
virsh define "$W/vm.xml" >/dev/null; echo "made $N"
