#!/usr/bin/env bash
# Adds disks for virtual machines 0 to COUNT-1 to a disk that has a GPT, in the free space at its
# end, each with the Ubuntu cloud image on it. What is on the disk already stays.
#
# usage: make-disks.sh DISK COUNT GIB
#
# DISK is a USB stick that tools/usb-image.sh's image was just written to (before its first boot, at
# which its Ubuntu takes the free space), or a file, made here if it is not there. The first 16 GiB of
# free space are left to that Ubuntu. It uses sudo, and asks first if DISK is a real one.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
disk=$(readlink -f -m "$1"); count=$2; gib=$3
image=${UBUNTU_IMAGE:-$here/../images/ubuntu/noble-server-cloudimg-amd64.img}
[[ $count =~ ^[1-9][0-9]?$ ]] && [ "$count" -le 64 ] && [[ $gib =~ ^[1-9][0-9]{0,3}$ ]] && [ "$gib" -ge 4 ] ||
  { echo "make-disks.sh: 1 to 64 disks of 4 GiB or more" >&2; exit 2; }
[ -f "$image" ] || { echo "make-disks.sh: no $image; run tools/fetch-guest.sh --image" >&2; exit 2; }
size=$((gib * 2097152)); loop=; keep=33554432
trap '[ -z "$loop" ] || sudo losetup -d "$loop"' EXIT
if [ -b "$disk" ]; then
  [ "$(lsblk -dno TYPE "$disk")" = disk ] || { echo "make-disks.sh: $disk is not a whole disk" >&2; exit 2; }
  [ -z "$(lsblk -no MOUNTPOINTS "$disk" | tr -d ' \n')" ] || { echo "make-disks.sh: $disk is in use" >&2; exit 2; }
  lsblk -o NAME,SIZE,TRAN,MODEL,PARTLABEL,FSTYPE,LABEL "$disk"
  read -r -p "Add $count partitions of $gib GiB to $disk? Type yes: " answer
  [ "$answer" = yes ] || exit 1
  dev=$disk
else
  if [ ! -e "$disk" ]; then
    truncate -s $(((count * gib) * 1073741824 + 4194304)) "$disk"
    echo 'label: gpt' | sfdisk -q "$disk"
    keep=0
  fi
  loop=$(sudo losetup --find --show --partscan "$disk"); dev=$loop
fi
# The table's copy goes to the end of the disk, which is larger than the image that was written.
sudo sfdisk -q --relocate gpt-bak-std "$dev"
if sudo sfdisk -d "$dev" | grep -qi 'uuid=72617476-6973-6f72-80'; then
  echo "make-disks.sh: $disk has machines' disks already" >&2; exit 2
fi
total=$(sudo blockdev --getsz "$dev")
last=$(sudo sfdisk -d "$dev" | sed -n 's/.*start= *\([0-9]*\), size= *\([0-9]*\).*/\1 \2/p' |
  awk '$1 + $2 > e { e = $1 + $2 } END { print e + 0 }')
start=$(((total - 2048) / 2048 * 2048 - count * size))
[ "$start" -ge $((last + keep)) ] || { echo "make-disks.sh: not enough free space on $disk" >&2; exit 2; }
for ((n = 0; n < count; n++)); do
  guid=$(printf '72617476-6973-6f72-8000-0000000000%02x' "$n")
  echo "start=$((start + n * size)), size=$size, type=linux, uuid=$guid, name=\"ratvisor vm $n\"" |
    sudo sfdisk -q --append --no-reread "$dev"
done
sudo partprobe "$dev" 2>/dev/null || sudo blockdev --rereadpt "$dev"
sudo udevadm settle
for ((n = 0; n < count; n++)); do
  guid=$(printf '72617476-6973-6f72-8000-0000000000%02x' "$n")
  part=$(lsblk -nro PATH,PARTUUID "$dev" | awk -v g="$guid" '$2 == g { print $1 }')
  [ -b "$part" ] || { echo "make-disks.sh: no partition $guid" >&2; exit 1; }
  echo "writing Ubuntu for vm $n to $part"
  "$here/make-disk.sh" "$image" "$n" "$part"
done
sync
