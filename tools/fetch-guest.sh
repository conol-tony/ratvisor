#!/usr/bin/env bash
# Gets what the shell's virtual machines need, into images/: Ubuntu's kernel (vmlinuz), its initial
# file system for machines with a disk (initrd-disk), and the small Ubuntu for those without one
# (initrd), which tools/make-guest.sh makes with sudo. With --image also the Ubuntu cloud image
# (600 MB), for the machines' disks and tools/usb-image.sh.
#
# usage: fetch-guest.sh [--image]
#
# The files come from Ubuntu's servers by HTTPS, and are checked against the checksums there.
# What is there already is kept (but for initrd, if guest/ has changed since), so take all of them away to change to a newer release: the kernel
# has to be the one that the cloud image has modules for.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
images=$(readlink -f -m "$here/../images")
cloud=https://cloud-images.ubuntu.com/noble/current
base=https://cdimage.ubuntu.com/ubuntu-base/releases/24.04/release
mkdir -p "$images/shell" "$images/ubuntu"
get() {  # get FOLDER_URL NAME FILE
  [ ! -e "$3" ] || return 0
  local want
  want=$(curl -fsSL "$1/SHA256SUMS" | awk -v n="*$2" '$2 == n { print $1 }')
  [ -n "$want" ] || { echo "fetch-guest.sh: $1 lists no $2" >&2; exit 1; }
  echo "fetching $2"
  curl -fL --progress-bar -o "$3.part" "$1/$2"
  echo "$want  $3.part" | sha256sum --check --quiet
  mv "$3.part" "$3"
}
get "$cloud/unpacked" noble-server-cloudimg-amd64-vmlinuz-generic "$images/shell/vmlinuz"
get "$cloud/unpacked" noble-server-cloudimg-amd64-initrd-generic "$images/shell/initrd-disk"
if [ "${1:-}" = --image ]; then
  get "$cloud" noble-server-cloudimg-amd64.img "$images/ubuntu/noble-server-cloudimg-amd64.img"
fi
# The small Ubuntu is made anew when what this repository puts in it has changed.
if [ ! -e "$images/shell/initrd" ] || "$here/guest-old.sh" "$images/shell/initrd"; then
  tar=ubuntu-base-24.04.5-base-amd64.tar.gz
  get "$base" "$tar" "$images/shell/$tar"
  "$here/make-guest.sh" "$images/shell/$tar" "$images/shell/initrd.part"
  mv "$images/shell/initrd.part" "$images/shell/initrd"
fi
ls -l "$images/shell"
