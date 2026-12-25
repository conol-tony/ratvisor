#!/usr/bin/env bash
# Makes the initial file system of virtual machines from Ubuntu Base: a small Ubuntu, with the user
# ubuntu, whose password is ubuntu. It puts itself on the machine's root drive at the first start, and
# runs from there; without a disk it runs from memory (guest/init, guest/root).
#
# usage: make-guest.sh UBUNTU_BASE.tar.gz OUT
#
# It uses sudo, since the files belong to root.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")/../guest
base=$(readlink -f "$1"); out=$(readlink -f "$2")
tree=$(mktemp -d)
trap '[ -n "$tree" ] && sudo rm -rf -- "$tree"' EXIT
sudo tar -xzf "$base" -C "$tree"
sudo install -m 755 "$here/init" "$tree/init"
sudo install -m 755 "$here/net" "$tree/usr/sbin/ratvisor-net"
sudo install -m 755 "$here/root" "$tree/usr/sbin/ratvisor-root"
sudo install -m 644 "$here/size.sh" "$tree/etc/profile.d/size.sh"
for name in halt poweroff reboot; do sudo install -m 755 "$here/halt" "$tree/usr/sbin/$name"; done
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
