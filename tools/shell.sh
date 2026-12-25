#!/usr/bin/env bash
# Runs ratvisor's shell in QEMU/KVM on this terminal, to make and use virtual machines there.
# Ctrl-] leaves a machine's console, and Ctrl-A X ends QEMU.
#
# usage: shell.sh RUN_DIR [DISK] [-- QEMU ARGS...]
#
# Without DISK, the machines run a small Ubuntu from memory. DISK is a file of `tools/volumes.py make`, with a partition
# for volumes, where `vm create` puts each machine's root drive (after `stor format`, once); or one of tools/make-disks.sh,
# with the disks of machines 0, 1 and so on. What the machines write stays in it. The environment may set
# SMP (6) and MEM (8192 MiB), of which the machines get what is above 3 GiB or so.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
run=$(readlink -f -m "$1"); shift
files=$here/../images/shell; disk=()
if [ $# -gt 0 ] && [ "$1" != -- ]; then
  disk=(-drive "if=none,id=vms,file=$(readlink -f "$1"),format=raw" -device nvme,drive=vms,serial=vms); shift
fi
[ "${1:-}" != -- ] || shift
mkdir -p "$run/esp/EFI/ratvisor"
for f in vmlinuz initrd initrd-disk; do
  [ -f "$files/$f" ] || { echo "shell.sh: no $files/$f; run tools/fetch-guest.sh" >&2; exit 2; }
  cp "$files/$f" "$run/esp/EFI/ratvisor/$f"
done
if "$here/guest-old.sh" "$files/initrd"; then
  echo "shell.sh: $files/initrd is older than guest/; run tools/fetch-guest.sh" >&2; exit 2
fi
EFI=ratvisor-shell.efi SMP=${SMP:-6} MEM=${MEM:-8192} exec "$here/run-qemu.sh" "$run" --terminal --timeout 0 -- \
  -device intel-iommu,intremap=off,aw-bits=48 "${disk[@]}" -nic user,model=igb "$@"
