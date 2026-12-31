#!/usr/bin/env bash
# Makes the initial file system of virtual machines from Ubuntu Base: a small Ubuntu, with the user
# ubuntu, whose password is ubuntu. It puts itself on the machine's root drive at the first start, and
# runs from there; without a disk it runs from memory (guest/init, guest/root).
#
# usage: make-guest.sh UBUNTU_BASE.tar.gz OUT [CLOUD_IMAGE]
#
# A machine on a trunk needs the kernel's modules for VLANs, which Ubuntu Base does not have. They are taken from the Ubuntu
# cloud image (default: UBUNTU_IMAGE, or images/ubuntu/noble-server-cloudimg-amd64.img, if it is there), which has to be of the
# same kernel as the machines' vmlinuz: the modules say for which kernel they are, and guest/clone-id takes no others.
# Without that image the guest is made all the same, and cannot use a trunk.
#
# It uses sudo, since the files belong to root.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")/../guest
base=$(readlink -f "$1"); out=$(readlink -f "$2")
cloud=${3:-${UBUNTU_IMAGE:-$here/../images/ubuntu/noble-server-cloudimg-amd64.img}}
tree=$(mktemp -d) work=$(mktemp -d "$(dirname "$out")/make-guest.XXXXXX")
trap '[ -n "$tree" ] && sudo rm -rf -- "$tree"; [ -n "$work" ] && rm -rf -- "$work"' EXIT
sudo tar -xzf "$base" -C "$tree"
# This folder is the guest's /, and mktemp made it for its maker alone: there, only root and a user of the same number could enter it.
sudo chown 0:0 "$tree"
sudo chmod 755 "$tree"
sudo install -m 755 "$here/init" "$tree/init"
sudo install -m 755 "$here/net" "$tree/usr/sbin/ratvisor-net"
sudo install -m 755 "$here/root" "$tree/usr/sbin/ratvisor-root"
sudo install -m 755 "$here/clone-id" "$tree/usr/sbin/ratvisor-clone-id"
sudo install -m 644 "$here/size.sh" "$tree/etc/profile.d/size.sh"
for name in halt poweroff shutdown reboot; do sudo install -m 755 "$here/halt" "$tree/usr/sbin/$name"; done
if [ -f "$cloud" ]; then
  # Read without mounting it, as a raw copy: debugfs takes the file system at the first partition's place.
  qemu-img convert -O raw "$cloud" "$work/cloud.raw"
  start=$(sfdisk -J "$work/cloud.raw" | python3 -c 'import json, sys; print(next(p["start"] for p in json.load(sys.stdin)["partitiontable"]["partitions"] if p["node"].endswith("raw1")))')
  look() { debugfs -R "$1" "$work/cloud.raw?offset=$((start * 512))" 2> /dev/null; }
  for release in $(look "ls -p /usr/lib/modules" | cut -d/ -f6 | grep '^[0-9]'); do
    sudo install -d "$tree/usr/lib/ratvisor/modules/$release"
    for m in llc/llc 802/stp 802/garp 802/mrp 8021q/8021q; do
      look "cat /usr/lib/modules/$release/kernel/net/$m.ko.zst" | zstd -dcq > "$work/m.ko"
      sudo install -m 644 "$work/m.ko" "$tree/usr/lib/ratvisor/modules/$release/${m#*/}.ko"
    done
    echo "make-guest.sh: with the VLAN modules of Linux $release"
  done
  [ -d "$tree/usr/lib/ratvisor/modules" ] || { echo "make-guest.sh: no Linux modules in $cloud" >&2; exit 1; }
else
  echo "make-guest.sh: no $cloud, so this guest has no VLAN modules, and cannot use a trunk" >&2
fi
sudo rm -rf -- "$tree/usr/share/doc" "$tree/usr/share/man" "$tree/usr/share/locale"
[ -e "$tree/dev/console" ] || sudo mknod -m 600 "$tree/dev/console" c 5 1
[ -e "$tree/dev/null" ] || sudo mknod -m 666 "$tree/dev/null" c 1 3
hash=$(openssl passwd -6 ubuntu)
grep -q '^ubuntu:' "$tree/etc/passwd" || {
  echo 'ubuntu:x:1000:1000:Ubuntu:/home/ubuntu:/bin/bash' | sudo tee -a "$tree/etc/passwd" >/dev/null
  echo 'ubuntu:x:1000:' | sudo tee -a "$tree/etc/group" >/dev/null
  echo 'ubuntu:!:20000:0:99999:7:::' | sudo tee -a "$tree/etc/shadow" >/dev/null
  sudo cp -r "$tree/etc/skel" "$tree/home/ubuntu"
  sudo chown -R 1000:1000 "$tree/home/ubuntu"
}
sudo sed -i -E "s|^(ubuntu\|root):[^:]*:|\1:$hash:|" "$tree/etc/shadow"
(cd "$tree" && sudo find . -print0 | sudo cpio --null --create --format=newc --quiet) | zstd -q -19 -T0 -f -o "$out"
ls -l "$out"
