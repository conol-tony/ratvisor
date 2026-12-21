#!/usr/bin/env bash
# Boots ratvisor under QEMU/KVM without a disk and, once the firmware runs as the guest, reads
# back from memory what ratvisor chose on the bootstrap processor: its layout, the firmware's
# state where it was called (the launch), and what it found (the config, from the host stack).
# These are the values that logic/model/RvModel/ConcreteData.antt records as l0, f0 and c0.
#
# usage: observe.sh RUN_DIR       (the environment may set SMP, MEM and CPU, as for run-qemu.sh)
#
# The output is lines "layout.base 0000000010000000", as in tools/observed/qemu-kvm-ovmf.txt.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")/..
run=$(readlink -f "$1")
mkdir -p "$run"
rm -f "$run/qmp.sock" "$run/region.bin"
"$here/tools/run-qemu.sh" "$run" --timeout 120 -- -qmp "unix:$run/qmp.sock,server=on,wait=off" &
qemu=$!
for _ in $(seq 600); do
  if grep -q 'the firmware now runs as the guest' "$run/serial.log" 2>/dev/null; then break; fi
  sleep 0.1
done
grep -q 'the firmware now runs as the guest' "$run/serial.log" || {
  echo "observe.sh: ratvisor did not start; see $run/serial.log" >&2; kill "$qemu"; exit 1; }
python3 -I "$here/tools/observe.py" "$run/qmp.sock" "$run/region.bin"
kill "$qemu" 2>/dev/null || true
wait "$qemu" 2>/dev/null || true
