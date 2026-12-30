# Microcode updates at boot

ratvisor can load a newer microcode into an Intel processor each time it starts, before any guest runs. It takes it from an optional
file on the disk that it boots from:

    \EFI\ratvisor\microcode.bin

**No microcode comes with ratvisor**, neither in this repository nor in what `tools/usb-image.sh` makes. Without the file ratvisor goes on with the
microcode that the firmware loaded, as before. A load lasts until the processor is reset or switched off, so it changes nothing for good; the
processor itself checks Intel's signature on it.

> [!IMPORTANT]
> This has not been tried on a real processor yet. It was tested with made-up updates in QEMU, where KVM ignores the load, and with a made-up
> microcode register. If the firmware's maker has a newer firmware, prefer that: Intel does as well.

## Get the file

Intel publishes the updates in
[Intel-Linux-Processor-Microcode-Data-Files](https://github.com/intel/Intel-Linux-Processor-Microcode-Data-Files), in the folder `intel-ucode`.
Linux distributions package the same files, for example as `intel-microcode` (Debian, Ubuntu) or `intel-ucode` (Arch Linux), and Linux looks for them in
`/lib/firmware/intel-ucode`. (The kernel's `linux-firmware` repository has only AMD's.) If they are compressed there (`.xz`, `.zst`), unpack them first; if they are only inside of an
`intel-ucode.img` for the boot loader, take them from Intel's repository.

Each file is named by family, model and stepping, in hexadecimal. On the PC that is to have it, under Linux:

    awk -F': ' '/^cpu family/ { f = $2 } /^model\t/ { m = $2 } /^stepping/ { printf "%02x-%02x-%02x\n", f, m, $2; exit }' /proc/cpuinfo
    grep -m1 microcode /proc/cpuinfo         # the revision that it runs now

For an i5-13420H the first says `06-ba-02`. Look at what the file has; the second word is the revision, the fourth the processor's signature:

    od -A d -t x4 -N 48 intel-ucode/06-ba-02

Do not take a file from `intel-ucode-with-caveats` (now only `06-4f-01`, Broadwell-EP/EX): Intel says that it needs special handling, and ratvisor has none.

## Install it

Copy it as it is, under the new name. On a stick from `tools/usb-image.sh`, with its EFI partition mounted at `/mnt`:

    sudo cp intel-ucode/06-ba-02 /mnt/EFI/ratvisor/microcode.bin

Or have it put into the image when that is made:

    MICROCODE=intel-ucode/06-ba-02 tools/usb-image.sh build/usb.img

For several PCs put the files one after another; each processor finds its own. All of Intel's together are about 19 MB, and 64 MiB is the most that is read:

    cat intel-ucode/06-ba-02 intel-ucode/06-9a-03 > microcode.bin
    MICROCODE="$(echo intel-ucode/*)" tools/usb-image.sh build/usb.img      # the names are split at blanks

In the image that goes with a stick you pass on, you redistribute Intel's files: see [Licence](#licence).

**A newer one:** replace the file, and start the PC again. **Without it:** delete the file, and switch the PC off and on. If a PC hangs with the file, take the stick to another PC and
delete it there; nothing of it is left in the processor once it has been without power.

## Check that it was loaded

ratvisor says on the screen and the serial port what came of it, before `ratvisor: starting`. Numbers are in hexadecimal:

| It says | What that means |
|---|---|
| `processor signature …`, `microcode revision …` | what the bootstrap processor is, and the revision that the firmware left |
| `microcode updated to …` | the update was loaded, and this is the revision that was read back afterwards |
| `no microcode file, going on with the firmware's` | there is no `microcode.bin` |
| `microcode.bin is there, but it is empty, too large, or cannot be read` | said by the loader; it goes on without |
| `whether there is a microcode.bin cannot be found out: the disk gave an error` | the same; it does not look on other disks then |
| `no good microcode for this processor in the file` | nothing in it has this signature and platform, or what has is damaged |
| `microcode not updated, the file has only …` | the file's newest is not newer than what runs already. That is the usual case with a new firmware |
| `the microcode file is damaged` | an update for this processor has a wrong checksum, or the file ends within an update, if only by a byte, or a header is no header: what comes after it is not read. A good update that was found is still loaded |
| `the processor did not take microcode …` | it was loaded, but the bootstrap processor runs another revision at the end: it refused it. On a virtual machine's processor this is always so |
| `loads that were not taken …` | after so many loads the processor still had another revision. If the lines above and below say nothing else, its core's other processor had more luck: all is well |
| `processors with another microcode …` | so many processors run another revision than the bootstrap processor, after the last load of all |
| `microcode not updated: not every processor came` | one of them refused to start, or did not come in time; nothing was loaded anywhere |
| `microcode is only updated on Intel's processors` | see [AMD](#amd) |

None of these keeps ratvisor from starting: the PC would then run with the same microcode, but without a hypervisor.

In the system that runs under `ratvisor.efi`, or after `system boot`, every processor should have the new revision:

    grep microcode /proc/cpuinfo | sort | uniq -c

The guest reads it from the processor itself. Compare it with the second word of `od` above, and with what the same PC says without ratvisor. Linux does not load microcode when
it runs under a hypervisor, and a guest's own load has no effect.

## What it does

1. The UEFI loader reads the file into memory. It looks on the disk that ratvisor came from, then on the others.
2. Every processor reads its vendor, signature, platform and revision, before the hypervisor's proved code reads anything of it, and before it turns VMX on. Only whether the processor has XSAVE, AVX2 and
   the like, and how much room its registers need, was asked before: an update is assumed not to change that.
3. If there is a file, all processors come together. Then one after the other has its turn, as Intel asks for processors that share a core. Each reads its revision anew, since the
   other one of its core may have changed it; asks which update it should have; loads it; and reads the revision again.
4. When the last one is done, each has a second turn, in which it only reads its revision: that of its core may have changed since its first. What ratvisor says is of these. Then all go on.

An update is chosen only if

- its header and loader versions are 1, its sizes are proper, and all of it is in the file, to the last byte;
- its signature is the processor's, and its flags name the processor's platform; or an entry of its table of further signatures has both, with a right checksum;
- its checksum is right, and its table's;
- it is newer than what the processor runs. Of several, the newest is taken. Revisions are signed numbers, as Intel defines them.

That this choice is right is proved ([crates/rv_microcode](../crates/rv_microcode/src/lib.rt)), against
[its own statement of the format](../crates/rv_microcode/specs/Lib.antt), which follows Intel's Software Developer's Manual, Vol. 3A, "Microcode Update Facilities".
**Trusted, and not proved,** are the loader that reads the file, and the assembly that reads the processor's registers, takes the turns and loads what was chosen (`microcode` in `boot/hv.S`).

## AMD

ratvisor needs Intel's VT-x and does not start on AMD's processors, so it does not load their microcode either. It looks at the vendor first, says that only Intel's are updated, and touches no
microcode register. AMD's files have another format (a container with a table of equivalent processors) and are loaded through another register. A loader for them could not be tried here at all, so it waits
until ratvisor runs on such a processor. It would go beside `choose` in `rv_microcode_choose`, which already gets the vendor.

## Limits

- Not tried on real hardware: that a processor takes the update, how long that takes, and that all processors come out of it well.
- The firmware has run before, and goes on as a guest afterwards. An update that takes a feature away could surprise it. Intel's header may name the lowest revision from which an update should be loaded
  into a running system (its eleventh word); ratvisor does not look at it.
- A system management interrupt or an NMI during a load is not guarded against. Once all processors have come together nobody waits with a time limit: if one never comes back from its load, the PC
  hangs before any guest runs. Switch it off, and take the file away.
- After sleep (S3) the processors have the firmware's microcode again.
- Whoever can write to the EFI partition can replace the file, but the processor takes only what Intel has signed. They can replace ratvisor as well.

## Licence

Intel's files are Intel's, under the licence that comes with them (`license` in Intel's repository). It allows redistribution in binary form without modification, with its copyright notice and
disclaimer, and forbids reverse engineering. ratvisor's GPL does not cover them. Do not add them to this repository.

## Tests

    tools/test-microcode.py --local                        # the compiled code, on made-up files; needs no KVM
    tools/test-microcode.py --local --real intel-ucode     # it also reads all of Intel's files, and loads none
    tools/test-microcode.py OUT --qemu                     # boots with a good, damaged, old, foreign, empty, or no file
    tools/test-microcode.py OUT2 --model                   # with a made-up microcode register for each core
    tools/test-microcode.py --make FILE 0xb06a2 0x5000     # writes a made-up update, for a virtual machine
