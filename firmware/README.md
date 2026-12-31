# The UEFI firmware of virtual machines

A machine with a CD drive, or whose disk has a system of its own, starts with this firmware. It is EDK2's payload package (`UefiPayloadPkg`), which was made to be started by
another program that already set the machine up, as coreboot does. Here that program is ratvisor. The firmware runs inside the machine as any guest does:
what it does wrong stays there, and nothing that is proved of ratvisor rests on it.

`tools/make-firmware.sh EDK2 OUT` makes it, and `OUT` goes to `images/shell/uefi` (on a disk, `\EFI\ratvisor\uefi`). It needs gcc, python3, nasm and iasl, and a clone:

    git clone --depth 1 --branch edk2-stable202508 https://github.com/tianocore/edk2
    git -C edk2 submodule update --init --depth 1 BaseTools/Source/C/BrotliCompress/brotli MdeModulePkg/Library/BrotliCustomDecompressLib/brotli \
      MdePkg/Library/BaseFdtLib/libfdt MdePkg/Library/MipiSysTLib/mipisyst

| | |
| --- | --- |
| `wrap.py`, `loader.S` | put the firmware into a file with the form of a Linux kernel, so that ratvisor starts it with the same code: it copies itself to 16 MiB, makes page tables, and goes to 64-bit code |
| `RatvisorPkg/Library/ParseLib` | what the payload asks of whoever started it: the memory map from Linux's boot parameters, the serial port, SMBIOS, and ACPI's tables (`Acpi.c`, `Dsdt.asl`) |
| `RatvisorPkg/TimerDxe`, `Library/TimerLib` | the time-stamp counter and its deadline, as a machine has no other timer |
| `RatvisorPkg/Library/ClockLib` | the date, from the one that ratvisor writes on Linux's command line |
| `RatvisorPkg/ConsoleDxe` | adds ` console=ttyS4,115200` to what a boot loader hands to Linux, unless a console is named there: Linux finds no serial port at 0x3f8, and would say nothing |
| `RatvisorPkg/Library/ResetLib` | a reset, by port 0xcf9 |
| `edk2.patch` | uses these, leaves out what a machine has not, and has the virtio disk's driver ask for no more than 128 KiB at once |

The file's bytes depend on the directories that EDK2 and this repository are in, as EDK2 writes paths into its modules: made twice in the same place it is the same, and made elsewhere
it is not, though it does the same. So a hash compares only files that were made at the same paths.

What it does not do: it keeps no variables, so a system has to be where firmware looks without any (`\EFI\BOOT\BOOTX64.EFI`, which Ubuntu's installer writes); it has no Secure Boot;
and it has a serial console only.

EDK2 is under the BSD-2-Clause-Patent license.
