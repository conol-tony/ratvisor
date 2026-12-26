#!/usr/bin/env bash
# Runs tools/regress/regress.c against ratvisor's own machine code, as an ordinary program: a driver resets its ring while
# ratvisor is at one of its requests (disk, frames sent, frames got), a status descriptor of no bytes, and a machine with
# connections is deleted and its number given to another. Needs no KVM and no root.
#
# usage: test-regress.sh [OUT]      (default OUT: build/regress; run tools/build.sh first)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
RATTLE_HOME=${RATTLE_HOME:-$HOME/.rattle}
rattle=$RATTLE_HOME/bin/rattle
library=$RATTLE_HOME/toolchain/root/bazel-out/k8-fastbuild/bin/library
out=${1:-build/regress}
mkdir -p "$out"
crates=(rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_volumes rv_nvme rv_usb rv_area rv_nic rv_vm rv_net rv_term rv_shell ratvisor)
interfaces=(--interface $library/core/core.rti --codegen-interface $library/core/core.rtc)
bodies=($library/core/core.rtg) objects=()
for crate in "${crates[@]}"; do
  interfaces+=(--interface build/$crate.rti --codegen-interface build/$crate.rtc)
  bodies+=(build/$crate.rtg) objects+=(build/$crate.rts)
done
$rattle interface --crate-name regress --output $out/regress.rti --codegen-output $out/regress.rtc "${interfaces[@]}" tools/regress/regress.rt
$rattle bodies --crate-name regress --output $out/regress.rtb --export-output $out/regress.rtg "${interfaces[@]}" tools/regress/regress.rt
$rattle object --crate-name regress --output $out/regress.rts $out/regress.rtb "${bodies[@]}"
objects+=($out/regress.rts)
$rattle imports --crate-name regress --output $out/imports.o "${objects[@]}" $library/core/core.rts
gcc -c -O1 -ffreestanding -fno-stack-protector -fno-pic -mno-red-zone -mgeneral-regs-only -Iboot -o $out/regress.o tools/regress/regress.c
# The assembly layer as it is built, with the names of the memory that the script looks at.
objcopy $(printf -- '--globalize-symbol=%s ' shared_words vm_ranges rv_sectors rv_mac rv_buffer area_memory) build/hv.o $out/hv.o
wraps=()
for name in hw_vm_ask16 hw_vm_put16 hw_vm_put64 hw_vm_say hw_vm_buffer hw_out8 hw_in8 hw_rdmsr hw_wrmsr hw_ipi; do wraps+=(--wrap=$name); done
ld -m elf_x86_64 -static -nostdlib -z noexecstack -T boot/hv.ld -e t_start "${wraps[@]}" -o $out/regress.image $out/hv.o $out/regress.o $out/imports.o
$rattle link --unproved --crate-name regress --table-space 65536 --output $out/regress --image $out/regress.image "${objects[@]}" $library/core/core.rts
chmod +x $out/regress
timeout 60 $out/regress
