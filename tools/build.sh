#!/usr/bin/env bash
# Builds build/ratvisor.efi: the Rattle crates, the assembly layer, and the UEFI stub around them.
# This build checks no proofs (tools/prove.sh does); it only makes the machine code.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."

RATTLE_HOME=${RATTLE_HOME:-$HOME/.rattle}
rattle=$RATTLE_HOME/bin/rattle
library=$RATTLE_HOME/toolchain/root/bazel-out/k8-fastbuild/bin/library
out=build
mkdir -p $out

# The Rattle crates, each after those that it uses. `interface` says what a crate offers,
# `bodies` compiles it to MIR, and `object` to machine code.
crates=(rv_hw rv_screen rv_serial rv_tables rv_setup rv_microcode rv_exit rv_volumes rv_state rv_switch rv_nvme rv_usb rv_area rv_nic rv_vm rv_net rv_term rv_shell ratvisor)
declare -A uses=(
  [rv_hw]=""
  [rv_screen]="rv_hw"
  [rv_serial]="rv_hw rv_screen"
  [rv_nic]="rv_hw"
  [rv_usb]="rv_hw rv_screen rv_serial rv_nvme"
  [rv_nvme]="rv_hw"
  [rv_volumes]=""
  [rv_state]=""
  [rv_switch]=""
  [rv_area]="rv_hw rv_screen rv_serial rv_nvme rv_usb rv_volumes"
  [rv_vm]="rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_area rv_usb"
  [rv_net]="rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_switch rv_area rv_nic rv_usb rv_vm"
  [rv_term]="rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_area rv_usb rv_vm"
  [rv_shell]="rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_switch rv_area rv_nic rv_usb rv_vm rv_net rv_term"
  [rv_tables]="rv_hw"
  [rv_setup]="rv_hw rv_screen rv_serial rv_tables"
  [rv_microcode]="rv_hw rv_screen rv_serial"
  [rv_exit]="rv_hw rv_screen rv_serial rv_tables rv_setup"
  [ratvisor]="rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_switch rv_area rv_nic rv_usb rv_vm rv_net rv_term rv_shell"
)
objects=()
for crate in "${crates[@]}"; do
  interfaces=(--interface $library/core/core.rti --codegen-interface $library/core/core.rtc)
  bodies=($library/core/core.rtg)
  for used in ${uses[$crate]}; do
    interfaces+=(--interface $out/$used.rti --codegen-interface $out/$used.rtc)
    bodies+=($out/$used.rtg)
  done
  $rattle interface --crate-name $crate --threads 4 --output $out/$crate.rti \
    --codegen-output $out/$crate.rtc "${interfaces[@]}" crates/$crate/src/lib.rt
  $rattle bodies --crate-name $crate --threads 4 --output $out/$crate.rtb \
    --export-output $out/$crate.rtg "${interfaces[@]}" crates/$crate/src/lib.rt
  $rattle object --crate-name $crate --threads 4 --output $out/$crate.rts \
    $out/$crate.rtb "${bodies[@]}"
  objects+=($out/$crate.rts)
done

# The stubs through which that code and the foreign image call each other.
$rattle imports --crate-name ratvisor --threads 4 --output $out/imports.o \
  "${objects[@]}" $library/core/core.rts

# The foreign image: the assembly layer and those stubs, at the hypervisor's fixed address.
gcc -c -ffreestanding -nostdinc -Iboot -o $out/hv.o boot/hv.S
ld -m elf_x86_64 -static -nostdlib -z noexecstack --no-warn-rwx-segments -T boot/hv.ld -o $out/hv.image $out/hv.o $out/imports.o

# Join the two, and flatten the result into the bytes that the stub copies into place.
$rattle link --unproved --crate-name ratvisor --threads 4 --table-space 65536 \
  --output $out/hv.elf --image $out/hv.image "${objects[@]}" $library/core/core.rts
python3 tools/mkflat.py $out/hv.elf $out/hv.bin $out/image.h rv_entry rv_prepare rv_screen rv_files rv_ucode

# Every processor's record says that its thread-local data starts at 0, and all of them share one
# record page layout (hv.S): that holds only while the code has no thread-local data, which it
# would address through r14, where the runtime's `_enter` puts that start.
# In .rattle.imports each name's few instructions end with a jump, and its address is after that: what those 8
# bytes look like as instructions says nothing, so there it stops at the jump until the next name.
tls=$(objdump -d $out/hv.elf | awk '
  /^Disassembly of section/ { imports = /\.rattle\.imports/ }
  /^[0-9a-f]+ <.*>:$/ { over = 0 }
  !over && /\(%r14/ { n++ }
  imports && /jmp +\*%rax/ { over = 1 }
  END { print n + 0 }')
if [ "$tls" != 0 ]; then
  echo "build.sh: $tls instructions address thread-local data through r14, which hv.S does not give" >&2
  exit 1
fi

# The UEFI application around it.
gcc -c -ffreestanding -nostdinc -Iboot -I$out -Wa,-I$out -o $out/efi_stub.o boot/efi_stub.S
ld -m elf_x86_64 --oformat binary -Ttext 0 -e 0 -o $out/ratvisor.efi $out/efi_stub.o
# The same with the shell, which manages virtual machines, before the next disk boots.
gcc -c -ffreestanding -nostdinc -DRV_SHELL -Iboot -I$out -Wa,-I$out -o $out/efi_stub_shell.o boot/efi_stub.S
ld -m elf_x86_64 --oformat binary -Ttext 0 -e 0 -o $out/ratvisor-shell.efi $out/efi_stub_shell.o
ls -l $out/ratvisor.efi $out/ratvisor-shell.efi
