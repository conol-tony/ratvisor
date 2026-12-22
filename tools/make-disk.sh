#!/usr/bin/env bash
# Puts the Ubuntu cloud image on a virtual machine's disk: a partition whose unique GUID is
# 72617476-6973-6f72-8000-0000000000NN, NN being machine N, 0 to 63, in hexadecimal. Everything on it is lost.
#
# usage: make-disk.sh IMAGE.qcow2 N TARGET
#
# TARGET is that partition's device, or a file, which gets the image alone. The machine's name is
# vmN, and its user ubuntu, with the password ubuntu. It uses sudo to mount the system.
set -euo pipefail
image=$(readlink -f "$1"); n=$2; target=$(readlink -f "$3")
[[ $n =~ ^[0-9]{1,2}$ ]] && n=$((10#$n)) && [ "$n" -lt 64 ] || { echo "make-disk.sh: N is 0 to 63" >&2; exit 2; }
guid=$(printf '72617476-6973-6f72-8000-0000000000%02x' "$n")
if [ -b "$target" ]; then
  id=$(sudo blkid -p -s PART_ENTRY_UUID -o value "$target")
  [ "$id" = "$guid" ] ||
    { echo "make-disk.sh: $target is not machine $n's disk" >&2; exit 2; }
fi
work=$(mktemp -d); loop=
trap '[ -z "$loop" ] || { sudo umount "$work/esp" "$work/root" 2>/dev/null || true; sudo losetup -d "$loop"; }; [ -z "$work" ] || rm -rf -- "$work"' EXIT
sudo qemu-img convert -n -O raw "$image" "$target" 2>/dev/null || sudo qemu-img convert -O raw "$image" "$target"
loop=$(sudo losetup --find --show --partscan "$target")
sudo udevadm settle
# The image's file systems get UUIDs of their own, and the EFI partition's boot loader another name:
# GRUB and the firmware look into partitions within partitions, and are not to take these for those
# of a system on the same drive. The machine needs neither: ratvisor starts its Linux.
for part in 1 16; do
  sudo e2fsck -f -p "${loop}p$part" > /dev/null || [ $? = 1 ]
  sudo tune2fs -U random "${loop}p$part" > /dev/null
done
[ "$(sudo dd if="${loop}p15" bs=1 skip=82 count=5 status=none)" = FAT32 ]
head -c 4 /dev/urandom | sudo dd of="${loop}p15" bs=1 seek=67 conv=notrunc status=none
mkdir "$work/esp"
sudo mount "${loop}p15" "$work/esp"
sudo mv "$work/esp/EFI/BOOT" "$work/esp/EFI/unused"
sudo umount "$work/esp"
mkdir "$work/root"
sudo mount "${loop}p1" "$work/root"
seed=$work/root/var/lib/cloud/seed/nocloud
sudo mkdir -p "$seed"
printf 'instance-id: ratvisor-vm%s\nlocal-hostname: vm%s\n' "$n" "$n" | sudo tee "$seed/meta-data" > /dev/null
sudo tee "$seed/user-data" > /dev/null <<'SEED'
#cloud-config
password: ubuntu
chpasswd: {expire: false}
ssh_pwauth: true
bootcmd:
  # ratvisor has no clock for Linux to read, but says on the command line when it started.
  - "for w in $(cat /proc/cmdline); do case $w in ratvisor.time=*) date -u -s @$(($(echo ${w#*=} | sed 's/^0*//') + $(cut -d. -f1 /proc/uptime)));; esac; done"
SEED
sudo tee "$seed/network-config" > /dev/null <<'SEED'
version: 2
ethernets:
  all: {match: {name: "e*"}, dhcp4: true, link-local: []}
SEED
sudo umount "$work/root"
sync
