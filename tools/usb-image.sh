#!/usr/bin/env bash
# Makes the image of a USB stick that boots Ubuntu under ratvisor on a real machine: UEFI, an Intel
# processor with VT-x on, and Secure Boot off.
#
# usage: usb-image.sh OUT.img
#
# OUT.img is the Ubuntu cloud image (UBUNTU_IMAGE, default images/ubuntu/noble-server-cloudimg-
# amd64.img) as a raw disk, with these changes:
# - build/ratvisor.efi is \EFI\ratvisor\ratvisor.efi on its ESP;
# - \EFI\ratvisor\microcode.bin is what the files that MICROCODE names hold, one after another, if it is
#   set: Intel's microcode updates, which ratvisor does not come with (docs/MICROCODE.md);
# - \EFI\ubuntu\grub.cfg, and a copy in \EFI\BOOT, is a GRUB menu whose first entry starts the
#   hypervisor and then boots Ubuntu as its guest; \EFI\ratvisor\boot has a loader for the shell's
#   command "boot" (the image's own is kept as grub.cfg.ubuntu);
# - GRUB is copied next to shim in \EFI\BOOT, and shim's fallback loader is moved out of it, so
#   that booting the stick writes no boot entry into the machine's firmware;
# - /var/lib/cloud/seed/nocloud holds a cloud-init seed: user ubuntu, password ubuntu, on the
#   console only; the guest scripts as ratvisor-evidence, ratvisor-smp and ratvisor-numa; no
#   automatic upgrades, since a new shim or GRUB would rewrite the menu.
# It mounts the image's partitions through a loop device, with sudo, and writes nothing else.
# Then, to write the stick (every byte on it is lost):
#   sudo dd if=OUT.img of=/dev/sdX bs=4M conv=fsync oflag=direct status=progress
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
out=$(readlink -f -m "$1")
image=${UBUNTU_IMAGE:-$here/../images/ubuntu/noble-server-cloudimg-amd64.img}
efi=$here/../build/ratvisor.efi
[ -e "$out" ] && { echo "usb-image.sh: $out exists" >&2; exit 2; }
[ -f "$efi" ] || { echo "usb-image.sh: no $efi; run tools/build.sh" >&2; exit 2; }
read -r -a microcode <<< "${MICROCODE:-}"
for f in "${microcode[@]}"; do  # each is one of Intel's files, as it is: whole KiB, and its first word is 1
  if [ ! -f "$f" ] || [ ! -s "$f" ] || (($(stat -L -c %s "$f") % 1024)) || [ "$(od -A n -t x4 -N 4 "$f")" != " 00000001" ]; then
    echo "usb-image.sh: $f is no file of Intel's microcode updates; see docs/MICROCODE.md" >&2; exit 2
  fi
done
qemu-img convert -O raw "$image" "$out"

work=$(mktemp -d)
loop=
cleanup() {
  for m in esp root; do
    if mountpoint -q "$work/$m"; then sudo umount "$work/$m"; fi
  done
  if [ -n "$loop" ]; then sudo losetup -d "$loop"; fi
  rmdir "$work/esp" "$work/root" "$work" 2>/dev/null || true
}
trap cleanup EXIT
if [ -f "$here/../images/shell/initrd" ] && "$here/guest-old.sh" "$here/../images/shell/initrd"; then
  echo "usb-image.sh: images/shell/initrd is older than guest/, so machines would lack what is new there; run tools/fetch-guest.sh" >&2; exit 1
fi
mkdir "$work/esp" "$work/root"
loop=$(sudo losetup -P -f --show "$out")
sudo udevadm settle
part() {  # the partition of the image whose column $1 is $2
  sudo lsblk -n -r -o PATH,"$1" "$loop" | awk -v v="$2" 'tolower($2) == tolower(v) { print $1 }'
}
esp=$(part PARTTYPE c12a7328-f81f-11d2-ba4b-00a0c93ec93b)
boot=$(part LABEL BOOT)
root=$(part LABEL cloudimg-rootfs)
[ -n "$esp" ] && [ -n "$boot" ] && [ -n "$root" ] || { echo "usb-image.sh: unexpected partitions" >&2; exit 1; }
esp_uuid=$(sudo blkid -s UUID -o value "$esp")
boot_uuid=$(sudo blkid -s UUID -o value "$boot")

sudo mount -o rw,nosuid,nodev,noexec,uid="$(id -u)",gid="$(id -g)",umask=022 "$esp" "$work/esp"
e=$work/esp/EFI
mkdir "$e/ratvisor"
cp "$efi" "$e/ratvisor/ratvisor.efi"
cp "${efi%.efi}-shell.efi" "$e/ratvisor/ratvisor-shell.efi"
# What the shell's machines run, if tools/fetch-guest.sh got it.
for f in vmlinuz initrd initrd-disk; do
  if [ -f "$here/../images/shell/$f" ]; then cp "$here/../images/shell/$f" "$e/ratvisor/$f"; else
    echo "usb-image.sh: no images/shell/$f (tools/fetch-guest.sh): the shell cannot start machines" >&2; fi
done
if [ -f "$here/../images/shell/uefi" ]; then cp "$here/../images/shell/uefi" "$e/ratvisor/uefi"; else
  echo "usb-image.sh: no images/shell/uefi (tools/make-firmware.sh): no machine can start from an ISO image" >&2; fi
if ((${#microcode[@]})); then cat "${microcode[@]}" > "$e/ratvisor/microcode.bin"; fi
mv "$e/ubuntu/grub.cfg" "$e/ubuntu/grub.cfg.ubuntu"
cat > "$e/ubuntu/grub.cfg" <<EOF
# GRUB menu of the ratvisor USB stick. The entries "under ratvisor" first start the hypervisor
# (\\EFI\\ratvisor\\ratvisor.efi). It returns once the firmware, and GRUB with it, runs as its guest,
# and GRUB then boots Ubuntu, which runs as its guest too. ratvisor needs an Intel processor with
# VT-x on, and Secure Boot off: with Secure Boot on, GRUB refuses the unsigned hypervisor and boots
# Ubuntu without it. Each entry finds the partition of /boot before it starts the hypervisor, so
# that GRUB reads no other disk under it.
# Linux's messages go to the screen only: a serial console without a speed runs at 9600 baud, and
# added a minute to a boot. cpu_init_udelay=10000 has Linux wait 10 ms between the INIT and the
# SIPI that start a processor: without it a SIPI may come while ratvisor handles the INIT, and is
# lost (README, "What it does").
set default=0
set timeout=10
set timeout_style=menu
set esp=\$root
search --no-floppy --fs-uuid --set=esp $esp_uuid
export esp

menuentry 'Ubuntu under ratvisor' {
	search --no-floppy --fs-uuid --set=root $boot_uuid
	chainloader (\$esp)/EFI/ratvisor/ratvisor.efi
	boot
	echo 'ratvisor.efi has returned (GRUB says "image not loaded" once it is back); loading Linux'
	linux /vmlinuz root=LABEL=cloudimg-rootfs ro console=tty1 cpu_init_udelay=10000
	initrd /initrd.img
	boot
}
menuentry 'Ubuntu under ratvisor, Linux on one processor (nosmp)' {
	search --no-floppy --fs-uuid --set=root $boot_uuid
	chainloader (\$esp)/EFI/ratvisor/ratvisor.efi
	boot
	echo 'ratvisor.efi has returned (GRUB says "image not loaded" once it is back); loading Linux'
	linux /vmlinuz root=LABEL=cloudimg-rootfs ro console=tty1 nosmp
	initrd /initrd.img
	boot
}
menuentry 'ratvisor shell (type boot there to go on to Ubuntu)' {
	search --no-floppy --fs-uuid --set=root $boot_uuid
	chainloader (\$esp)/EFI/ratvisor/ratvisor-shell.efi
	boot
	echo 'ratvisor-shell.efi has returned (GRUB says "image not loaded" once it is back); loading Linux'
	linux /vmlinuz root=LABEL=cloudimg-rootfs ro console=tty1 cpu_init_udelay=10000
	initrd /initrd.img
	boot
}
menuentry 'Ubuntu without ratvisor' {
	search --no-floppy --fs-uuid --set=root $boot_uuid
	linux /vmlinuz root=LABEL=cloudimg-rootfs ro console=tty1
	initrd /initrd.img
	boot
}
menuentry 'UEFI firmware settings' {
	fwsetup
}
EOF
cp "$e/ubuntu/grub.cfg" "$e/BOOT/grub.cfg"
cp "$e/ubuntu/grubx64.efi" "$e/BOOT/grubx64.efi"
# The loader that the shell's command "boot" starts when ratvisor had the USB controller: the one
# that started ratvisor no longer knows the disks then. It reads the menu next to it.
mkdir "$e/ratvisor/boot"
cp "$e/ubuntu/grubx64.efi" "$e/ratvisor/boot/grubx64.efi"
cat > "$e/ratvisor/boot/grub.cfg" <<EOF
search --no-floppy --fs-uuid --set=root $boot_uuid
echo 'loading Linux'
linux /vmlinuz root=LABEL=cloudimg-rootfs ro console=tty1 cpu_init_udelay=10000
initrd /initrd.img
boot
EOF
mv "$e/BOOT/fbx64.efi" "$e/ubuntu/fbx64.efi.unused"
sudo umount "$work/esp"

# The seed. Each guest script goes in as base64, with a first line that names bash.
seed=$work/seed
mkdir -m 0700 "$seed"
script() {
  { head -c2 "$1" | grep -q '^#!' || echo '#!/bin/bash'; sed 's/\^10000000-103fffff/^10000000-/' "$1"; } | base64 -w0
}
{
  cat <<'EOF'
#cloud-config
# ratvisor USB stick seed (NoCloud). User ubuntu, password ubuntu, on the console only: SSH takes
# no passwords.
password: ubuntu
chpasswd:
  expire: false
ssh_pwauth: false
ssh_genkeytypes: [ed25519]
package_update: false
package_upgrade: false
final_message: "ratvisor-seed: cloud-init finished at $TIMESTAMP, up $UPTIME seconds"
write_files:
EOF
  for name in evidence smp numa; do
    printf '  - path: /usr/local/bin/ratvisor-%s\n    permissions: "0755"\n    encoding: b64\n    content: %s\n' \
      "$name" "$(script "$here/guest/$name.sh")"
  done
  cat <<'EOF'
  - path: /etc/update-motd.d/05-ratvisor
    permissions: "0755"
    content: |
      #!/bin/sh
      # ratvisor USB stick: says at each login whether Ubuntu runs under the hypervisor.
      modprobe cpuid 2>/dev/null
      python3 - <<'PY' || echo "ratvisor: CPUID leaf 0x40000000 could not be read"
      import os, struct
      fd = os.open('/dev/cpu/0/cpuid', os.O_RDONLY)
      a, b, c, d = struct.unpack('<4I', os.pread(fd, 16, 0x40000000))
      name = struct.pack('<3I', b, c, d).decode('latin-1')
      n = len(os.sched_getaffinity(0))
      if name == 'ratvisor/x86':
          print('ratvisor: Ubuntu runs under ratvisor (CPUID leaf 0x40000000 says "ratvisor/x86"), on %d processor%s.' % (n, '' if n == 1 else 's'))
      else:
          print('ratvisor: Ubuntu runs without ratvisor (CPUID leaf 0x40000000 says %r).' % name)
      PY
  - path: /etc/motd
    content: |

      ratvisor USB stick. To see what runs under Ubuntu:
        sudo ratvisor-evidence   CPUID leaf 0x40000000, MSRs, VMCALL (on ratvisor: "ratvisor/x86")
        sudo ratvisor-smp        every processor, then each one offline and online again
        sudo ratvisor-numa       NUMA nodes and where their memory comes from

  - path: /etc/apt/apt.conf.d/20auto-upgrades
    content: |
      // ratvisor USB stick: no automatic upgrades. A new shim or GRUB would rewrite
      // \EFI\ubuntu\grub.cfg and drop the menu that starts the hypervisor.
      APT::Periodic::Update-Package-Lists "0";
      APT::Periodic::Unattended-Upgrade "0";
EOF
} > "$seed/user-data"
printf '%s\n' 'instance-id: ratvisor-usb-001' 'local-hostname: ratvisor-guest' > "$seed/meta-data"
cp "$here/guest/network-config" "$seed/network-config"
sudo mount -o rw,nosuid,nodev "$root" "$work/root"
sudo install -d -m 0755 "$work/root/var/lib/cloud/seed/nocloud"
for f in user-data meta-data network-config; do
  sudo install -m 0600 -o root -g root "$seed/$f" "$work/root/var/lib/cloud/seed/nocloud/$f"
done
sudo umount "$work/root"
rm "$seed/user-data" "$seed/meta-data" "$seed/network-config"
rmdir "$seed"
sync
echo "usb-image.sh: wrote $out ($(stat -c %s "$out") bytes), ESP $esp_uuid, /boot $boot_uuid"
