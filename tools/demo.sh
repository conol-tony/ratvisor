#!/usr/bin/env bash
# Boots the Ubuntu cloud image under ratvisor in QEMU/KVM, logs in on the serial console, runs a
# script in the guest and keeps everything that the console said.
#
# usage: demo.sh RUN_DIR [GUEST_SCRIPT]     (default script: tools/guest/evidence.sh)
#
# The environment may set SMP (processors), MEM (MiB), TIMEOUT and CMD_TIMEOUT (seconds),
# QEMU_ARGS, and KEEP_DISK.
#
# RUN_DIR gets: serial.log (the whole console), guest.json and guest.transcript (the session), and
# an overlay disk, so the cloud image itself is never written.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
run=$(readlink -f -m "$1")
script=${2:-$here/guest/evidence.sh}
image=${UBUNTU_IMAGE:-$here/../images/ubuntu/noble-server-cloudimg-amd64.img}
mkdir -p "$run"
rm -f "$run/serial.sock" "$run/guest.json" "$run/guest.transcript"
# KEEP_DISK=1 boots the overlay that an earlier run left, to see what that run changed.
if [ "${KEEP_DISK:-}" != 1 ] || [ ! -e "$run/overlay.qcow2" ]; then
  rm -f "$run/overlay.qcow2"
  qemu-img create -q -f qcow2 -b "$(readlink -f "$image")" -F qcow2 "$run/overlay.qcow2"
fi
(cd "$here/guest" && xorriso -as mkisofs -quiet -output "$run/seed.iso" -volid cidata -joliet -rock \
  user-data meta-data network-config)

# QEMU_ARGS: more arguments for QEMU, split at blanks (for example "-overcommit cpu-pm=on").
"$here/run-qemu.sh" "$run" --disk "$run/overlay.qcow2" --seed "$run/seed.iso" --socket \
  --timeout "${TIMEOUT:-600}" -- ${QEMU_ARGS:-} &
qemu=$!
status=0
python3 "$here/guest/login_driver.py" --socket "$run/serial.sock" --user ubuntu --password ubuntu \
  --timeout 300 --cmd-timeout "${CMD_TIMEOUT:-120}" --script "$script" \
  --transcript "$run/guest.transcript" --json "$run/guest.json" --poweroff || status=$?
wait $qemu || true
echo "login driver exit: $status"
exit $status
