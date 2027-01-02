#!/usr/bin/env bash
# Runs tools/regress/regress.c against ratvisor's own machine code, as an ordinary program: a driver resets its ring while
# ratvisor is at one of its requests (disk, frames sent, frames got), and once more with the reset itself done by a second
# processor meanwhile; a status descriptor of no bytes; and a machine with connections is deleted and its number given to
# another; which disk a machine has: none, its partition or a volume; frames of each length around the bounds, with a tag and
# without; what a machine's CPUID says of who it is; where the shared words' new part is; the shell's one job, whose parts the
# test speaks for, and what may be typed while there is one or while the drive's records are not settled; a machine that has
# no place; the console of a machine that has another's number; a machine that is asked to stand still; `system boot` with a
# network card that does not stop; which processors a machine is given to where they are of two kinds, P and E cores; when a machine's gate opens as it starts, and that it stays shut after a start that does not end; a place that is worn out; which inventories the shell takes; what is said of the network card and its uplink; and a disk's answer that comes while the USB controller goes back. Then net-uplink.py's cards that do not do as they are told. Needs no KVM and no root.
#
# A CD drive: what it says of itself, and requests that it does not do. An NVMe drive that is set up, gets a request, and
# neither answers it in 30 s nor stops: it is hung then, its requests fail, and it is used again when it has stopped. And one that stops.
#
# usage: test-regress.sh [OUT]      (default OUT: build/regress; run tools/build.sh first)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
RATTLE_HOME=${RATTLE_HOME:-$HOME/.rattle}
rattle=$RATTLE_HOME/bin/rattle
library=$RATTLE_HOME/toolchain/root/bazel-out/k8-fastbuild/bin/library
out=${1:-build/regress}
mkdir -p "$out"
crates=(rv_hw rv_screen rv_serial rv_tables rv_setup rv_microcode rv_exit rv_volumes rv_state rv_switch rv_nvme rv_usb rv_area rv_nic rv_vm rv_net rv_term rv_shell ratvisor)
# The reset, a read of a device's registers and the exit for CPUID are functions of rv_vm's own, so the test takes a copy of that crate where they
# are public, which is all that differs,
# and compiles that and the crates that use it again.
again=(rv_vm rv_net rv_term rv_shell ratvisor)
for crate in "${again[@]}"; do mkdir -p $out/src/$crate; cp crates/$crate/src/*.rt $out/src/$crate/; done
# So is what came of the shell's last command.
sed -i 's|^    told: u64,$|    pub told: u64,|' $out/src/rv_shell/lib.rt
[ "$(diff crates/rv_shell/src/lib.rt $out/src/rv_shell/lib.rt | grep -c '^>')" = 1 ] || { echo "test-regress.sh: no told in rv_shell's Shell" >&2; exit 1; }
sed -i -E 's/^fn (virtio_write|virtio_read|has|exit_vm_cpuid)\(/pub fn \1(/' $out/src/rv_vm/lib.rt
[ "$(diff crates/rv_vm/src/lib.rt $out/src/rv_vm/lib.rt | grep -c '^>')" = 4 ] || { echo "test-regress.sh: no virtio_write, virtio_read, has or exit_vm_cpuid in rv_vm" >&2; exit 1; }
# A VMCS is built of a record before that is said to be in. No program can do that, so here it only says whether it is begun: vm-park.py and
# vm-clone.py have the rest.
awk '/^fn builds\(/ { its = 1 } its && /become_vm\(/ { sub(/!become_vm\(.*\) \{/, "rv_hw::hw_vmclear(hw, 0) != 0 {"); its = 0 } { print }' $out/src/rv_vm/lib.rt > $out/src/rv_vm/lib.new
[ "$(diff $out/src/rv_vm/lib.rt $out/src/rv_vm/lib.new | grep -c '^>')" = 1 ] || { echo "test-regress.sh: no builds in rv_vm" >&2; exit 1; }
mv $out/src/rv_vm/lib.new $out/src/rv_vm/lib.rt
# What it does with a place that is new is private too, so a function of the test's own is put behind it.
cat tools/regress/inside.rt >> $out/src/rv_vm/lib.rt
# So is what an inventory has to be for the shell: the test gives it the cases of graphs.txt, as test-volumes.py gives them to inventory.py.
cat tools/regress/inside-shell.rt >> $out/src/rv_shell/lib.rt
awk '/^base / { for (i = 2; i <= NF; i++) if ($i !~ /^0=/) base = base "{" gensub("=", ",", 1, $i) "}," }
     /^(good|bad) / { row = ""; for (i = 3; i <= NF; i++) row = row "{" gensub("=", ",", 1, $i) "},"
                      cases = cases "    {\"" $2 "\", " ($1 == "good") ", {" row "{0,0}}},\n" }
     END { print "static const u64 graph_base[][2] = {" base "{0,0}};\nstatic const struct { const char *name; int good; u64 words[24][2]; } graphs[] = {\n" cases "};" }' \
  tools/regress/graphs.txt > $out/graphs.h
# And the handling of one exit, of ratvisor's own.
sed -i 's/^fn handle(/pub fn handle(/' $out/src/ratvisor/lib.rt
[ "$(diff crates/ratvisor/src/lib.rt $out/src/ratvisor/lib.rt | grep -c '^>')" = 1 ] || { echo "test-regress.sh: no handle in ratvisor" >&2; exit 1; }
interfaces=(--interface $library/core/core.rti --codegen-interface $library/core/core.rtc)
bodies=($library/core/core.rtg) objects=()
for crate in "${crates[@]}"; do
  from=build
  if [[ " ${again[*]} " == *" $crate "* ]]; then
    from=$out
    $rattle interface --crate-name $crate --output $out/$crate.rti --codegen-output $out/$crate.rtc "${interfaces[@]}" $out/src/$crate/lib.rt
    $rattle bodies --crate-name $crate --output $out/$crate.rtb --export-output $out/$crate.rtg "${interfaces[@]}" $out/src/$crate/lib.rt
    $rattle object --crate-name $crate --output $out/$crate.rts $out/$crate.rtb "${bodies[@]}"
  fi
  interfaces+=(--interface $from/$crate.rti --codegen-interface $from/$crate.rtc)
  bodies+=($from/$crate.rtg) objects+=($from/$crate.rts)
done
$rattle interface --crate-name regress --output $out/regress.rti --codegen-output $out/regress.rtc "${interfaces[@]}" tools/regress/regress.rt
$rattle bodies --crate-name regress --output $out/regress.rtb --export-output $out/regress.rtg "${interfaces[@]}" tools/regress/regress.rt
$rattle object --crate-name regress --output $out/regress.rts $out/regress.rtb "${bodies[@]}"
objects+=($out/regress.rts)
$rattle imports --crate-name regress --output $out/imports.o "${objects[@]}" $library/core/core.rts
gcc -c -O1 -ffreestanding -fno-stack-protector -fno-pic -mno-red-zone -mgeneral-regs-only -Iboot -I$out -o $out/regress.o tools/regress/regress.c
# The assembly layer as it is built, with the names of the memory that the script looks at.
objcopy $(printf -- '--globalize-symbol=%s ' shared_words given_words vm_ranges rv_sectors rv_mac rv_buffer area_memory rv_nic rv_nic_kind rv_files cpu_count taken_words rv_nvme rv_disk_at) build/hv.o $out/hv.o
wraps=()
for name in hw_vm_ask16 hw_vm_get16 hw_vm_put16 hw_vm_put64 hw_vm_say hw_vm_buffer hw_out8 hw_in8 hw_rdmsr hw_wrmsr hw_ipi hw_vmread hw_vmwrite hw_vmclear hw_vmptrld hw_store_page hw_nic_get hw_nic_put hw_usb_there hw_usb_get hw_usb_put hw_word_put hw_index hw_cpus hw_cpuid hw_wait hw_fresh hw_slot_save hw_slot_out hw_slot_in hw_nvme_put line_setup; do wraps+=(--wrap=$name); done
ld -m elf_x86_64 -static -nostdlib -z noexecstack --no-warn-rwx-segments -T boot/hv.ld -e t_start "${wraps[@]}" -o $out/regress.image $out/hv.o $out/regress.o $out/imports.o
$rattle link --unproved --crate-name regress --table-space 65536 --output $out/regress --image $out/regress.image "${objects[@]}" $library/core/core.rts
chmod +x $out/regress
# On one processor: a machine's profile is what one of them says, and here they need not all be of one kind.
one=$(taskset -pc $$ | sed 's/.*: //; s/[-,].*//')
timeout 60 taskset -c "$one" $out/regress
rm -rf "$out/net-uplink"
timeout 60 python3 tools/net-uplink.py "$out/net-uplink" --direct --part broken
# What net-uplink.py says of a machine's frames, with a driver and a ratvisor that go on while it reads them.
timeout 300 python3 tools/test-net-uplink.py
# And the switches, the router, NAT for segments and the uplink, with every frame and who gets it.
rm -rf "$out/net-switch"
timeout 120 python3 tools/net-switch.py "$out/net-switch" --local
