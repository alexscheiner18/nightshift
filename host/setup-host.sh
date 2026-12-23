#!/usr/bin/env bash
# Ollama's limits on the server, from 50-rebench.conf beside this script. Run as alex on homeserver:
#   ./host/setup-host.sh           puts them in place; asks for the sudo password if something has to change. Ollama keeps running.
#   ./host/setup-host.sh --check   only looks whether the file here, systemd and the kernel agree. No password.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
unit=${UNIT:-ollama.service} etc=${ETC:-/etc/systemd/system} ctl=${CTL:-systemctl} root=${ROOT-sudo}   # other values only to try this on another service
file=50-rebench.conf; there=$etc/$unit.d/$file
names=$(sed -nE 's/^([A-Za-z]+)=.*/\1/p' "$file" | grep -vx Environment | sort -u | paste -sd'|')    # what the file sets

want()   { sed -n "s/^$1=//p" "$file" | tail -n1; }                                  # what the file here says
now()    { $ctl show "$unit" -p "$1" --value; }                                      # what systemd goes by
kernel() { cat "/sys/fs/cgroup$(now ControlGroup)/$1" 2>/dev/null || true; }         # what is enforced; empty while the service is off
gb()     { case $1 in ''|max|infinity) echo "no limit";; *) numfmt --to=iec "$1" | sed 's/G$/ GB/';; esac; }
others() {                                                                           # further files that set the same things
  { now DropInPaths | tr ' ' '\n'; ls "$etc.control/$unit.d"/*.conf "$etc/$unit.d"/*.conf 2>/dev/null || true; } | sort -u |
    while read -r f; do if [ -f "$f" ] && [ "${f##*/}" != "$file" ] && grep -qE "^($names)=" "$f"; then echo "$f"; fi; done
}

check() {
  local wrong=() k v f is
  cmp -s "$file" "$there" || wrong+=("the file on the server is not the one here: $there")
  for f in $(others); do wrong+=("a second file sets the same things: $f ($(grep -E "^($names)=" "$f" | paste -sd' '))"); done
  [ "$(now NeedDaemonReload)" = no ] || wrong+=("a file was changed and systemd hasn't read it yet")
  for k in High Max; do
    v=$(numfmt --from=iec "$(want Memory$k)")
    is=$(now Memory$k); [ "$is" = "$v" ] || wrong+=("systemd goes by Memory$k = $(gb "$is"), the file says $(gb "$v")")
    is=$(kernel "memory.${k,,}"); [ -z "$is" ] || [ "$is" = "$v" ] || wrong+=("the kernel enforces Memory$k = $(gb "$is"), the file says $(gb "$v")")
  done
  if [ ${#wrong[@]} = 0 ]; then
    echo "Ollama's limits are in order: $(gb "$(now MemoryHigh)") of memory, hard stop at $(gb "$(now MemoryMax)"). File, systemd and kernel agree."
  else
    echo "Ollama's limits are not in order:"; printf '  - %s\n' "${wrong[@]}"; return 1
  fi
}

case ${1:-} in --check) check; exit;; '') ;; *) echo "Only --check is known."; exit 2;; esac
if check; then exit 0; fi

echo; echo "Putting that right. Ollama keeps running."
$root true                                                    # the password first: without it nothing is touched
keep=~/rebench-backups/ollama-limits-$(date +%Y%m%d-%H%M%S); mkdir -p "$keep"; chmod 700 "$keep"
for f in "$there" $(others); do if [ -f "$f" ]; then cp "$f" "$keep/"; fi; done
env=$(now Environment)
$root install -d "$etc/$unit.d"; $root install -m 644 "$file" "$there"
for f in $(others); do
  if [[ $f == "$etc.control/"* ]] && ! grep -qvE "^(#.*|\[Service\]|($names)=.*|)$" "$f"; then $root rm "$f"; echo "  removed $f"      # left by "systemctl set-property"
  else echo "  left alone, it isn't only about these limits: $f"; fi
done
$root rmdir "$etc.control/$unit.d" 2>/dev/null || true
$root $ctl daemon-reload
echo "  the files from before are in $keep"; echo
[ "$(now Environment)" = "$env" ] || echo "The Environment lines changed. Ollama takes them over when it is started again: sudo systemctl restart ollama (not while something runs)."
check
