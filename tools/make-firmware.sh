#!/usr/bin/env bash
# Builds the UEFI firmware of virtual machines: EDK2's payload package, with what is ratvisor's own (firmware/RatvisorPkg), as a file that ratvisor starts as it
# starts Linux (firmware/loader.S).
#
# usage: make-firmware.sh EDK2 OUT
#
# EDK2 is a clone of https://github.com/tianocore/edk2 at the tag edk2-stable202508, with the submodules that firmware/README.md names; firmware/edk2.patch is applied to it.
# Needs gcc, python3, nasm and iasl. TARGET=DEBUG has it say on the console what it does.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")/..; edk2=$(readlink -f "$1"); out=$(readlink -f -m "$2"); target=${TARGET:-RELEASE}
cd "$edk2"
if git diff --quiet; then git apply "$here/firmware/edk2.patch"; fi
make -s -C BaseTools EXTRA_OPTFLAGS=-Wno-error -j"$(nproc)" > /dev/null 2>&1
export WORKSPACE=$edk2 PACKAGES_PATH=$edk2:$here/firmware EDK_TOOLS_PATH=$edk2/BaseTools PYTHON_COMMAND=python3
export PATH=$edk2/BaseTools/BinWrappers/PosixLike:$edk2/BaseTools/Source/C/bin:$PATH
for f in target tools_def build_rule; do [ -f "Conf/$f.txt" ] || cp "BaseTools/Conf/$f.template" "Conf/$f.txt"; done
lib=$here/firmware/RatvisorPkg/Library/ParseLib
# There, as iasl writes the name that it is given into the file, which is in the repository: no folder of this computer is to be in it.
(cd "$lib"; iasl -p Dsdt -tc Dsdt.asl > /dev/null; mv Dsdt.hex Dsdt.h; rm -f Dsdt.aml)
build -q -a X64 -t GCC5 -b "$target" -n "$(nproc)" -p UefiPayloadPkg/UefiPayloadPkg.dsc -D PCIE_BASE_SUPPORT=FALSE -D SHELL_TYPE=NONE -D ATA_ENABLE=FALSE -D SD_ENABLE=FALSE \
  -D PS2_MOUSE_ENABLE=FALSE -D NVME_ENABLE=FALSE -D CPU_TIMER_LIB_ENABLE=FALSE
python3 "$here/firmware/wrap.py" "Build/UefiPayloadPkgLegacy/${target}_GCC5/FV/UEFIPAYLOAD.fd" "$out"
