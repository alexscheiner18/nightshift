#!/bin/bash
# Lets RE Bench use virtual machines of this server (the ones Cockpit shows). Run it on the server:
#   vm/setup.sh                asks which ones
#   vm/setup.sh name [name…]   exactly these
#   vm/setup.sh --off          none any more
# It writes four lines into RE Bench's .env and starts the helper (rebench_vm.py) in a container of its own, the only
# one that can reach libvirt. A machine that isn't named here stays out of RE Bench's reach. It changes nothing in them.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

stop() { printf '%s\n' "$*" >&2; exit 1; }
put() {     # one line of .env; an empty value takes it out
  touch .env
  { grep -v "^$1=" .env || true; [ -z "$2" ] || printf "%s='%s'\n" "$1" "$2"; } > .env.new
  cat .env.new > .env
  rm .env.new
}
profiles() { sed -n "s/^COMPOSE_PROFILES=//p" .env 2>/dev/null | tr -d "'\"" | tr ',' '\n' | grep -vx 'vm' | grep . || true; }

if [ "${1:-}" = --off ]; then
  docker compose --profile vm rm -sf rebench-vm
  put COMPOSE_PROFILES "$(profiles | paste -sd,)"
  for k in VM_NAMES VM_SERVER_IPS LIBVIRT_GID; do put $k ''; done
  echo "RE Bench can't use virtual machines any more. The machines are as they were."
  exit
fi

command -v virsh >/dev/null || stop "virsh is missing: sudo apt install libvirt-clients"
gid=$(getent group libvirt | cut -d: -f3)
[ -n "$gid" ] || stop "There is no group 'libvirt' here, so no virtual machines that Cockpit could show."
mapfile -t all < <(virsh -c qemu:///system list --all --name | sed '/^$/d')
[ ${#all[@]} -gt 0 ] || stop "No virtual machines found. If Cockpit shows some, run this again with sudo."

names=("$@")
if [ $# -eq 0 ]; then
  echo "Virtual machines on this server:"
  for i in "${!all[@]}"; do printf '  %d) %s (%s)\n' $((i + 1)) "${all[i]}" "$(virsh -c qemu:///system domstate "${all[i]}" | head -1)"; done
  read -r -p "Which ones may RE Bench use? Numbers, separated by spaces: " pick
  for n in $pick; do
    [[ $n =~ ^[0-9]+$ ]] && [ "$n" -ge 1 ] && [ "$n" -le ${#all[@]} ] || stop "There is no number $n. Nothing was changed."
    names+=("${all[n - 1]}")
  done
  [ ${#names[@]} -gt 0 ] || stop "None chosen. Nothing was changed."
fi
for n in "${names[@]}"; do
  printf '%s\n' "${all[@]}" | grep -Fxq -- "$n" || stop "There is no virtual machine called '$n'. Nothing was changed."
  [[ $n != *[,\'\\]* ]] || stop "A name with a comma, a quote or a backslash doesn't work here: '$n'. Nothing was changed."
done

put COMPOSE_PROFILES "$( (profiles; echo vm) | paste -sd,)"
put VM_NAMES "$(IFS=,; echo "${names[*]}")"
put LIBVIRT_GID "$gid"
# what a machine with "internet only" must not reach either: this server under any of its own addresses
put VM_SERVER_IPS "$(ip -4 -o addr show scope global | awk '{split($4, a, "/"); print a[1]}' | sort -u | paste -sd,)"
docker compose up -d --build rebench-vm
for _ in 1 2 3 4 5 6 7 8 9 10; do docker logs rebench-vm 2>&1 | grep -q '^ready' && break; sleep 0.5; done
docker logs --tail 3 rebench-vm
docker exec rebench test -S /vm/sock 2>/dev/null || echo "RE Bench doesn't see the helper yet: docker compose up -d rebench"

cat <<END

RE Bench may use: $(IFS=,; echo "${names[*]}" | sed 's/,/, /g')
In each machine, once, in its own terminal (Cockpit shows its screen):
  sudo apt install -y qemu-guest-agent
then restart that machine. For programs with windows, also turn on automatic login in its settings (System, Users).
After that: RE Bench, Hardware.
END
