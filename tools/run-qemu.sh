#!/usr/bin/env bash
# Boots build/ratvisor.efi under QEMU/KVM with OVMF, then whatever disk comes next.
#
# usage: run-qemu.sh RUN_DIR [--disk IMAGE.qcow2] [--seed SEED.iso] [--socket | --terminal] [--timeout SECONDS]
#                    [-- QEMU ARGS...]
#
# RUN_DIR gets serial.log, a copy of the firmware's variables, and the ESP folder that holds
# ratvisor.efi as the default boot file. The environment may set SMP, MEM (MiB), CPU, EFI (ratvisor-shell.efi for
# the shell), OVMF, BARE
# and REBOOT (below). With --socket the serial port is also the unix socket
# RUN_DIR/serial.sock, for a program to talk to the guest; with --terminal it is this terminal, and
# Ctrl-A X ends QEMU. The processor is the host's, with VMX passed through, so
# KVM's nested virtualization must be on.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")/..
run=$1; shift
disk= seed= socket= terminal= timeout=300 extra=()
while (($#)); do
  case $1 in
    --disk) disk=$2; shift ;;
    --seed) seed=$2; shift ;;
    --socket) socket=1 ;;
    --terminal) terminal=1 ;;
    --timeout) timeout=$2; shift ;;
    --) shift; extra=("$@"); break ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
ovmf=${OVMF:-/usr/share/edk2-ovmf/x64}
mkdir -p "$run/esp/EFI/BOOT"
cp "$here/build/${EFI:-ratvisor.efi}" "$run/esp/EFI/BOOT/BOOTX64.EFI"
cp "$ovmf/OVMF_VARS.4m.fd" "$run/vars.fd"
rm -f "$run/serial.log"
args=(-enable-kvm -cpu "${CPU:-host}" -m "${MEM:-2048}" -smp "${SMP:-1}" -machine q35
  -drive "if=pflash,format=raw,readonly=on,file=$ovmf/OVMF_CODE.4m.fd"
  -drive "if=pflash,format=raw,file=$run/vars.fd"
  -monitor none -display none)
# BARE=1 leaves ratvisor out, to compare: the firmware boots the next disk itself.
if [ "${BARE:-}" != 1 ]; then
  args+=(-drive "if=none,id=esp,format=raw,file=fat:rw:$run/esp" -device virtio-blk-pci,drive=esp,bootindex=0)
fi
# REBOOT=1 lets the guest reset the machine; otherwise QEMU exits when it does.
if [ "${REBOOT:-}" != 1 ]; then
  args+=(-no-reboot)
fi
if [ -n "$socket" ]; then
  args+=(-chardev "socket,id=serial,path=$run/serial.sock,server=on,wait=off,logfile=$run/serial.log"
    -serial chardev:serial)
elif [ -n "$terminal" ]; then
  args+=(-chardev "stdio,id=serial,mux=on,signal=off,logfile=$run/serial.log" -serial chardev:serial
    -mon chardev=serial,mode=readline)
else
  args+=(-serial "file:$run/serial.log")
fi
if [ -n "$disk" ]; then
  args+=(-drive "if=none,id=os,file=$disk,format=qcow2" -device virtio-blk-pci,drive=os,bootindex=1)
fi
if [ -n "$seed" ]; then
  args+=(-drive "file=$seed,if=virtio,format=raw,readonly=on")
fi
exec timeout --foreground "$timeout" qemu-system-x86_64 "${args[@]}" "${extra[@]}"
