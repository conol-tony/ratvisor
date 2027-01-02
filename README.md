# ratvisor

**A formally verified, minimal hypervisor that boots in a second, written in
[Rattle](https://github.com/anthropics/rattle).**

"Formally verified" means here that all nineteen Rattle crates are proved to meet their contracts. The
assembly layer, the final binary and the isolation of untrusted machines from end to end are not
proved ([what verified means here](#what-verified-means)).

`formally verified` · `minimal` · `hypervisor` · `boots in a second` · `written in Rattle`

> [!WARNING]
> **This is just a research preview. Do not use it in production.** It can hang the machine or lose
> data, and it takes over devices of the machine that it runs on. Read
> [what is trusted](#what-is-trusted) and [what is not proved](#what-is-not-proved) before you rely on
> the word "verified".

ratvisor runs several Ubuntu virtual machines on a bare Intel PC, with no operating system under it.
The UEFI firmware starts it, and it gives you a small shell in which you make machines, start them,
and switch between their consoles. Each machine has its own memory, virtual processors, virtual disk
and network. It can also run under one system that is already there, and stay out of its way.

What sets it apart is how it is made: three quarters of it is Rattle, a language like Rust in which code
carries contracts, and a proof assistant checks that the code meets them. So it is proved, for
example, that two processors which hold different machines never have a byte of memory in common, in
whatever order the shell and the processors start, stop and delete machines; that a processor enters
only a machine that it holds, with page tables that map that machine's memory and nothing else; and
that what is copied for a disk request goes between the buffer of that request and the memory of the machine
that it is written down for, a frame for a forwarded port only to the machine that the port leads to, and
one that answers a connection only to the machine that opened the connection that the frame's own headers name.
Those are statements about single steps. That a whole request or packet arrives, from the drive or the wire to the
program that waits for it, is not proved, nor that the linked file is the code that was proved.

**That is not yet a proof that machines are isolated from each other.** It rests on assumptions about
the assembly layer, the processor and the devices, which are not proved, among them that a guest leaves
its page tables as they are while it runs, and what devices reach by DMA.
[What is trusted](#what-is-trusted) lists them. The theorems about the x86 model are about the firmware
as the guest, not about the machines that the shell makes.

![ratvisor's shell: three virtual machines made, started and listed, and its own USB and network drivers](docs/shell.png)

*The shell, with three machines running.*

![The console of a virtual machine: Ubuntu with two processors, 2 GB, a disk and the internet](docs/vm.png)

*The console of one of them: Ubuntu, with its own disk and network. Both pictures are from QEMU.*

**What it has**

- up to 64 virtual machines, each with 1 to 64 virtual processors and its own memory, disk and
  network (NAT, IPv4 and IPv6, with forwarded ports);
- [virtual switches](#switches-vlans-routing-and-bridging) with VLANs, access and trunk ports, routing and NAT between and
  out of them, and, on one kind of card so far, a bridge to the network outside;
- disks that are volumes on an NVMe drive or a USB disk, so that a machine is cloned at once, without copying its disk;
- machines that are cloned as they run, or saved with their memory and brought back later, also after a restart;
- a shell on the screen and the serial port, with a console for each machine;
- its own drivers for NVMe drives, USB disks and keyboards, and Intel I220 to I226 network cards;
  the firmware's drivers serve for others;
- devices confined to the guest's memory where there is an IOMMU that it can use.

**How fast it starts.** In QEMU, on a laptop with an i5-13420H, `ratvisor.efi` had the firmware
running as its guest about 0.02 s after it was started. The shell was ready after 0.4 to 0.5 s, or
after about 1.8 s where ratvisor's own USB, network and IOMMU drivers had devices to set up. The small Ubuntu
without a disk came to its login 2.2 to 2.7 s after `vm start`. None of that counts the firmware's own start.

<a id="what-verified-means"></a>
**What "verified" means here**

- **Proved code.** The Rattle code (nineteen crates, about 42,000 lines) is proved to meet its
  contracts, as partial correctness. The proofs assume the contracts of 169 primitives written in
  assembly. The assembly layer (about 6,000 lines with the UEFI stub) is trusted, and no step
  checks the linked binary against the proofs.
- **The x86 model.** Part of what the contracts mean for the processor is proved against the x86
  model in the Rattle repository, under stated hypotheses. The proofs cover:
  - that the first VM entry passes the model's entry checks;
  - that later entries pass its checks of the controls and the host's state;
  - what the EPT maps, what an exit leaves in the VMCS, and which MSR accesses exit.
- **A clone of a running machine.** For any number of its steps it is proved, on conditions that the theorem names, that a clone is told as done only if each
  processor's state was handed over to it, the drive had taken it as a copy, and its own guest said that it is another machine now. That the copy then goes on just as the first
  one would is tested, with `tools/vm-clone.py` in QEMU, and not proved ([more](#what-is-not-proved)).
- **A machine that is saved and brought back.** On such conditions too it is proved that a machine is put down as suspended only by an image whose header has the checksums of all that was saved; and that
  one that comes back runs only after all of that was read with these checksums. That it goes on as before is tested, with `tools/vm-suspend.py` in QEMU ([more](#what-is-not-proved)).
- **Not proved:** among others, that it ever starts or goes on, that the devices do what the drivers
  mean, and the time that anything takes. [What is not proved](#what-is-not-proved) lists the gaps.

**What it ran on.** Mostly QEMU/KVM (nested VMX), with 1 to 12 processors and 1 to 4 NUMA nodes. On
one real mini PC (i5-13420H) it ran Ubuntu on all 12 processors, and an earlier build of the shell
ran a virtual machine from memory there, with a working network. Three VMs (1, 2 and 3 processors) ran on
the mini PC, two of them with disks on the USB stick, using ratvisor's own USB driver. With an earlier build,
a stick hung there when two machines booted from it, as it did under Linux alone.

See the [hardware compatibility list](HCL.md) for tested systems, firmware settings, Ethernet PCI IDs
and which devices need firmware drivers.

## Get started

You need an x86-64 Linux PC with an Intel processor that has VT-x and AVX2 (Haswell, 2013, or later;
not all Pentium and Celeron models), and `sudo`. [Build and run](#build-and-run) lists exactly what ratvisor asks of a machine.

### 1. Build it

Install gcc, binutils, python3, curl, cpio, zstd, openssl, QEMU with KVM, and OVMF. The scripts look
for OVMF's `OVMF_CODE.4m.fd` and `OVMF_VARS.4m.fd` in `/usr/share/edk2-ovmf/x64` (Arch Linux); set `OVMF` to
the folder where your system has them.

The Rattle toolchain goes in `~/.rattle`. The scripts expect the layout of
[rattleup](https://github.com/mikamika06/rattleup)'s prebuilt binaries, which are unofficial, for
Rattle's commit `3237c14`. Then:

    git clone https://github.com/conol-tony/ratvisor.git
    cd ratvisor
    tools/build.sh                 # build/ratvisor.efi and build/ratvisor-shell.efi
    tools/fetch-guest.sh --image   # Ubuntu for the virtual machines, about 700 MB

`build.sh` only compiles. Checking the proofs takes more: see [Build and run](#build-and-run).

### 2. Try it in QEMU

KVM has to allow nested virtualization: `cat /sys/module/kvm_intel/parameters/nested` says `Y`. Then

    tools/shell.sh build/runs/try

opens ratvisor's shell in your terminal. Make a machine with 1024 MiB and 2 processors, start it, and
go to its console:

    ratvisor> vm create demo 1024 2
    ratvisor> vm start demo
    ratvisor> vm console demo

Log in as `ubuntu`, with the password `ubuntu`. **Ctrl-]** goes back to ratvisor's shell while the
machine runs on, `help` lists the commands, and **Ctrl-A X** ends QEMU.

That machine runs from memory, and forgets everything when it stops. For machines that keep what they write,
make a file with a partition for volumes, here of 16 GiB, and name it:

    tools/volumes.py make build/volumes.img 16384
    tools/shell.sh build/runs/try build/volumes.img

    ratvisor> stor format              once, for a new file
    ratvisor> vm create demo 1024 2    a machine with a root drive: a new volume of 8 GiB named demo
    ratvisor> vm start demo            the first start puts Ubuntu there, about half a minute in QEMU
    ratvisor> vm console demo

For machines with the whole Ubuntu cloud image on a partition each, make a file with two disks of 8 GiB, for
machines 0 and 1:

    tools/make-disks.sh build/vms.img 2 8
    tools/shell.sh build/runs/try build/vms.img

It uses 8 GiB of memory and 6 processors; `MEM=6144 SMP=4 tools/shell.sh ...` uses less.

### 3. Try it on a real PC, from a USB stick

> [!CAUTION]
> `dd` erases everything on the disk that you name. Check with `lsblk` that it is the stick, twice.

Take a stick of 64 GB or more, or better a USB SSD: machines with disks read and write a lot of
small pieces, at which cheap sticks are very slow, and one hung until it was plugged in anew.

    tools/usb-image.sh build/usb.img
    lsblk -o NAME,SIZE,TRAN,MODEL            # which one is the stick?
    sudo dd if=build/usb.img of=/dev/sdX bs=4M conv=fsync oflag=direct status=progress
    tools/make-disks.sh /dev/sdX 2 16        # two disks of 16 GiB for machines; leave it out to do without

Do the last step before the stick's first boot, at which its Ubuntu takes the free space. For
machines whose root drives `vm create` makes, the stick needs a partition for volumes, with a
[GUID of its own](docs/VOLUMES.md#use), and `stor format` in the shell once. Then, on the PC to try it on:

1. In the firmware's settings, turn **VT-x on** and **Secure Boot off**: ratvisor is not signed. Turn VT-d on
   too if it is there.
2. Boot the stick from the firmware's boot menu, in UEFI mode.
3. Choose **ratvisor shell** in the menu, and use it as in QEMU. The PC needs more than 6 GB of memory for
   machines. `net status` and `system usb` say which devices ratvisor drives.
4. `system boot` ends the shell and goes on to the Ubuntu on the stick, under ratvisor. `system reboot` resets the PC.

ratvisor does not write to the PC's own drives unless they have a partition for a machine, which
only you can make. The system that you boot after it can, as always. If the shell says something is
wrong, a photo of the screen is the best report. [On a real machine](#on-a-real-machine) says more.

## What it does

`ratvisor.efi` is a UEFI application. Started from the firmware's boot manager, it:

1. asks the firmware how many logical processors there are (`EFI_MP_SERVICES`). If the firmware
   cannot say, has disabled one, or knows of more than 512, it boots on without the hypervisor;
2. reserves memory at physical address 0x10000000 that no operating system may use: 2 MiB for
   the hypervisor's image, and 512 KiB for each processor, rounded up to 2 MiB. That is 4 MiB for
   up to 4 processors, 6 MiB for 8, and 10 MiB for 16. It copies the hypervisor there (`boot/efi_stub.S`). If the firmware
   refuses that memory, it boots on without the hypervisor;
3. enters the hypervisor on every processor at once. The firmware starts it on the others
   (`StartupAllAPs`, without waiting for them), and the stub enters it on its own. On each
   processor, in that processor's 512 KiB:
   - the assembly layer refuses a processor without XSAVE, AVX, AVX2, BMI1 and BMI2, which the
     Rattle code uses, or with more than 16 KiB of XSAVE state. Otherwise it records the
     firmware's state on that processor and calls the Rattle function `rv_main` (`boot/hv.S`);
   - `rv_main` (`crates/ratvisor`) checks the processor and the firmware's state on it (VMX, the
     capability MSRs, the control bits it needs, CR0/CR4/EFER/PAT, the segments, the descriptor
     tables, and the activity states it uses: HLT, and wait-for-SIPI on a processor other than
     the bootstrap processor). If the firmware left IA32_FEATURE_CONTROL unlocked, it first
     locks it, with VMX allowed outside SMX;
   - it reads the firmware's MTRRs (it refuses a processor with more than 32 variable ranges,
     code 0x15), turns VMX on and builds that processor's EPT, with the MTRRs' memory types, its
     MSR bitmap and its VMCS;
   - it says whether it is ready, and waits for the answer (`hw_agree`). The processors start
     together or not at all: the bootstrap processor decides once every processor has come, as
     soon as one is not ready, or after 10^10 time-stamp-counter ticks (8.4 s on the test
     machine, whose counter runs at 1.19 GHz);
   - it enters the running firmware as its guest.

The firmware then boots the next boot option, Ubuntu, which runs under the hypervisor on every
processor until it powers off.

If a check fails on any processor, every processor returns to the firmware, which goes on
without a hypervisor. The same happens if a processor refuses VMXON, the VMCLEAR right after it,
VMPTRLD or a VMWRITE, provided VMX can be turned off again. Three failures stop the machine
instead:
- VMCLEAR or VMXOFF is refused on the way out (code 0x105);
- the processor finds the guest's state invalid at the first entry (code 0x100);
- with more than one processor, one refuses its first VMLAUNCH after they agreed to start
  (code 0x108). The others may already run their guests, and the firmware must not go on with a
  processor outside the hypervisor. With one processor, such a refusal returns to the firmware.

A machine that stops stops on every processor that is still in the hypervisor. The first processor
to stop says why, with its APIC ID. Where the processors agreed to start together, it sends INIT
to the others (`stop_machine` in `boot/hv.S`), and each of them stops at its INIT exit (code
0x109). A processor that waits for a SIPI takes no INIT exit: it stays waiting, and stops at the
exit of a SIPI that comes later. Where the processors did not agree to start, the first processor
sends no INIT, which would start a processor in the firmware again: the others stop on their way
back to the firmware, unless they are back there already.

Two changes outlast a refusal. IA32_FEATURE_CONTROL stays locked on each processor where
ratvisor locked it, with its other bits as the firmware left them, so the OS cannot then turn on
what the firmware left off (SGX or LMCE, say). And the hypervisor's memory stays reserved.

Each processor's EPT maps every guest-physical address below 512 GiB (or below the processor's
physical-address limit, if that is lower) to itself, with the memory type that the firmware's
MTRRs give it: in pieces of 2 MiB in the first four gigabytes, where the firmware puts device
memory and the hypervisor lies, and of 1 GiB above (`logic/rv/Rv/Mtrr.antt`). A piece with more
than one type is uncacheable, as are the first 2 MiB while the fixed-range MTRRs are on. Under
EPT the processor no longer applies the MTRRs, so this is what keeps device memory uncacheable
for the firmware, which runs as the guest. The hypervisor's memory is the exception,
all of it, every processor's 512 KiB included: the guest cannot reach it through the EPT.
Nor can its devices, by DMA, where the machine has an IOMMU (VT-d) that ratvisor can use: every
device then gets the bootstrap processor's EPT as its own table (`confine_devices` in `rv_tables`).
The EPT also leaves out the IOMMU's registers, by a table of 4 KiB pages for the 2 MiB around them,
and the stub renames the ACPI table that announces it (DMAR), so the guest neither finds the IOMMU
nor can turn it off. At the start ratvisor says on the console whether devices are confined. In `ratvisor-shell.efi` the memory set aside for virtual
machines is left out in the same way (see "The shell"). The guest keeps its devices, interrupts and memory. The
exits ratvisor handles:

| Exit | What ratvisor does |
|---|---|
| CPUID | **Hidden:** VMX, SMX, x2APIC, SGX and its launch control, PCONFIG, FRED, debug store, processor trace (and its IA32_XSS bit), hardware feedback and thread director. **Hidden where their controls are off:** INVPCID, WAITPKG (TPAUSE, UMWAIT), RDPID, RDTSCP and XSAVES. **Empty:** leaves 0x12, 0x14 and 0x40000001 to 0x4FFFFFFF. **Shown:** the hypervisor bit and leaf 0x40000000 ("ratvisor/x86"). |
| XSETBV | XCR0 loaded, at CPL 0 and with a value the processor supports; otherwise #GP |
| INVD | skipped: no cache is invalidated, and nothing is lost by keeping them |
| a load of CR4 with VMXE set (the guest reads CR4.VMXE as 0) | #GP, as on a processor without VMX |
| RDMSR and WRMSR outside the bitmap's ranges, and the writes the bitmap intercepts | #GP |
| VMX and SMX instructions | #UD |
| INIT to a processor other than the bootstrap processor | the processor waits for a SIPI (activity state 3), at once: a SIPI that comes while the host runs is lost |
| SIPI, to a processor that waits for one | the processor starts as INIT and the SIPI start it: in real mode, at the page that the SIPI names, with the segments, control registers and flags of the SDM's INIT state, the general registers cleared and EDX holding the processor's signature (CPUID.1:EAX). Where ratvisor runs under a hypervisor, the processor first waits in the hypervisor, about 0.1 s (see below) |
| HLT | where ratvisor runs under a hypervisor (CPUID.1:ECX[31] set), on a processor other than the bootstrap processor, with interrupts off: the processor waits for a SIPI at once, as INIT would have it (see below). Otherwise: halts (activity state 1), past the HLT |
| INIT to the bootstrap processor, triple fault | ratvisor resets the machine through port 0xCF9, then the keyboard controller; if neither works, it stops (code 0x103) |
| INIT or SIPI while another processor stops the machine | this processor stops too (code 0x109) |
| EPT violation or misconfiguration (the guest reached for memory it does not have) | the machine stops |
| any other exit | the machine stops |

The bitmap intercepts writes with which the guest could have the processor reach physical memory
past the EPT:
- the APIC base, which could lay the APIC's registers over the hypervisor's memory;
- PEBS, the DS area, processor trace and hardware feedback, whose output the processor writes to
  memory.

That these are all such MSRs is assumed (see "What is trusted"). Processor trace could also be
loaded by XRSTORS, through IA32_XSS, whose writes the bitmap leaves to the guest. Where the guest
has XSAVES, ratvisor sets bit 8 of the XSS-exiting bitmap. The guest's XSAVES and XRSTORS of that
state then come to the host, which stops the machine.

The bitmap also intercepts writes to IA32_MISC_ENABLE, whose bit 34 would turn no-execute off
under the host. The exit's load of the host's EFER would then fail.

The guest starts a processor with INIT and a SIPI. In VMX non-root operation INIT only causes an
exit, and a SIPI causes one only in the wait-for-SIPI state: a SIPI that comes while the
processor is in VMX root operation, handling the INIT, is lost. Linux sends its first SIPI right
after INIT, and its second about 20 µs later. Under nested virtualization a processor that the
guest has halted can take longer than that to reach the host. So the HLT row above: both the
firmware and Linux leave a processor that they do not use halted with interrupts off, and start
it again with INIT and a SIPI. Where ratvisor itself runs under a hypervisor, it sends such a
processor to wait for a SIPI as soon as it halts: it "parks" it. The INIT that comes later finds
it waiting and is blocked, and the SIPI starts it. A parked processor differs from a halted one:
the wait-for-SIPI state blocks NMIs and SMIs, and a SIPI that comes with no INIT before it starts
the processor (see "Limits"). That last difference matters at once: the firmware, like Linux,
sends two SIPIs, and a processor that parks again before the second comes would start twice. So
where it parks processors, ratvisor also has a processor that takes a SIPI exit wait in the
hypervisor before it starts, for 2^27 cycles of the time-stamp counter (`SIPI_QUIET`, 113 ms on
the test machine, whose counter runs at 1.19 GHz). The second SIPI comes while it waits, and the
QEMU/KVM host drops a SIPI that comes while the processor is in VMX root operation. Where ratvisor
runs on the processor itself, ratvisor parks no processor and does not wait: a HLT halts it, as it
would without the hypervisor. A SIPI can be lost there too. On the mini PC below, one of 12
processors did not start ("CPU8 failed to report alive state"), most likely because it was still
waking from a deep sleep when Linux's SIPIs came. So the USB stick's entries give Linux
`cpu_init_udelay=10000`: it then waits 10 ms between INIT and the first SIPI, as it does on older
processors. Another guest that starts processors without that delay may miss some of them.

### The shell and its virtual machines

`ratvisor-shell.efi` is the same hypervisor with a shell, which runs several virtual machines at
once. Once the firmware runs as the guest, the UEFI stub asks the firmware for keys, from its
keyboard or serial console, and hands each to ratvisor by VMCALL. ratvisor does the rest, in
Rattle, and answers on the screen and the serial port. The prompt follows the last answer, and the
console scrolls. The arrows up and down bring back the last 16 commands, Tab completes command groups, subcommand verbs,
`stor format anyway`, and present machine names (listing matches on a single Tab when ambiguous), and Ctrl-C
or Ctrl-U clears the line. Ctrl-L at the prompt sets the screen's mode again and draws all of it, for a
screen that stays dark after its plug was out (from a machine's console, type Ctrl-] first). If the
firmware does not bring the mode back as it was, ratvisor says so on the serial port and draws nothing
until another Ctrl-L does. The commands:

| Command | What it does |
|---|---|
| `help` | lists the commands (`help GROUP` or bare `GROUP` lists one group: `vm`, `stor`, `net`, `system`) |
| `vm list` | the machines: number, name, state, memory in MiB, virtual processors, where the memory is |
| `vm create NAME MIB VCPUS` | a new machine named `NAME` (1–15 bytes `[a-z][a-z0-9-]*`), up to 64 of them, with 256 to 3072 MiB or whole GiB from 4096 MiB on, and 1 to 64 virtual processors. If there is a partition for [volumes](#volumes-that-can-be-cloned-at-once), it gets a new volume named `NAME` of 8192 MiB as its root drive (refusing if a volume `NAME` already exists), unless a partition is there for this very machine |
| `vm create NAME MIB VCPUS DISKMIB` | the same with a root drive of 1 to 16384 MiB (Ubuntu needs 512), or with 0 none |
| `vm start VM` | starts a machine (by name or number) in the background; the shell stays |
| `vm console VM` | shows the machine's console, from what it has sent before on, and sends it the keys; Ctrl-] or F12 goes back to the shell, and the machine runs on |
| `vm stop VM` | stops a machine at once, as if its power went |
| `vm delete VM` | removes a machine that is stopped, frees its memory and name |
| `vm clone VM NEW` | a new machine named `NEW` like `VM`, whose disk is a clone of its volume also named `NEW` ([below](#volumes-that-can-be-cloned-at-once)). If `VM` runs, `NEW` gets a copy of its memory too and runs on from there; [what that needs](docs/VOLUMES.md) |
| `vm clone VM NEW cold` | the same without the memory, also while `VM` runs: `NEW` is stopped |
| `vm suspend VM [IMAGE]` | saves a machine that runs, with its memory, and stops it ([what that needs](docs/VOLUMES.md#machines-that-are-saved-with-their-memory)) |
| `vm resume [VM]` | the suspended machine goes on from there, also after a restart; the image is used up |
| `vm restore IMAGE NEW [ROOT]` | a machine goes on from the image on a new disk; the image stays |
| `vm job`, `vm cancel` | how far the clone, save, resume or restore is, and gives it up |
| `stor` ... | the volumes and their commands ([docs/VOLUMES.md](docs/VOLUMES.md)) |
| `net status` | the network card, and how it does |
| `net list` | lists the forwarded ports, and the address outside |
| `net forward PORT VM VMPORT` | leads TCP and UDP connections to ratvisor's `PORT` (1 to 39999, but not 67 or 68) to the machine's `VMPORT`; up to 64 ports |
| `net unforward PORT` | ends that |
| `net` ... | switches, VLANs, gateways and the uplink ([below](#switches-vlans-routing-and-bridging)) |
| `system usb` | lists what is on the USB controller, if ratvisor drives it |
| `system boot` | stops every machine as `vm stop` does, closes the shell for good, gives the machines' memory back and boots the next disk as the one guest, as `ratvisor.efi` does |
| `system reboot` | resets the machine |
| `system report` | prints a fixed-order summary of processors, VM memory, machines, volume area and store, USB, network, switches, and port forwards without changing shell state, machines, forwards or volumes |

Machines and volumes use the same name syntax: 1 to 15 bytes of `[a-z][a-z0-9-]*` (starting with a lowercase letter), in separate namespaces. Anywhere an existing machine (`VM`) or volume (`VOL`) is named, its decimal number is also accepted; new names (`NAME`, `NEW`) are mandatory and reject numbers. Machine names live in shell memory only and are forgotten on reboot; there is no rename in 0.1.0.

For example, `vm create web 1024 2`, `vm create db 1024 2`, `vm start web`, `vm start db`, `vm console web`, then Ctrl-] and
`vm console db`.

**What runs in a machine.** That depends on its disk, of which it has one at most:

| Its disk | What it runs |
|---|---|
| a volume of zeros, as `vm create` and `stor create` make them | a small Ubuntu (Ubuntu Base), which puts itself on the disk at the first start, and runs from there then and at each later start |
| a volume that this was done to, or a clone of one | that Ubuntu, with all that was written to it |
| the machine's own partition (below), whatever it has, or a volume with the cloud image: a sound GPT whose first partition has the file system labelled `cloudimg-rootfs` | the Ubuntu cloud image that is on it |
| a volume with another GPT, such as a system that was [installed from an ISO image](#a-system-from-an-iso-image) | what UEFI firmware finds on it. Without the file `uefi` (below), the small Ubuntu from memory |
| a volume with anything else | the small Ubuntu, from memory; it says so, and does not write to the disk |
| none | the small Ubuntu, from memory: what it writes is gone when it stops |
| any, and there is a volume in its CD drive | what UEFI firmware finds on the disk, or else on the CD |

Before the first start writes to a disk, it reads all of it to see that it has only zeros. If the machine is stopped while
Ubuntu is being put there, the next start leaves the disk as it is, runs from memory, and says what to type to put Ubuntu there after all:
`ratvisor-root install /dev/vda`, as `root`, **which loses all that the disk has** (`guest/root`). A `stor attach` puts another disk in the
place of the one that the machine had. That one stays, with what is on it, and can be attached again.

All use Linux and an initial file system, which starts what is on the disk. The stub reads them from `EFI/ratvisor/` on the
disk that ratvisor came from, or else on the first disk where the firmware finds them:

| File | What it is |
|---|---|
| `vmlinuz` | Ubuntu's own kernel, as it is |
| `initrd` | the small Ubuntu: `tools/make-guest.sh ubuntu-base-24.04.5-base-amd64.tar.gz initrd` makes it from Ubuntu Base |
| `initrd-disk` | for a disk with the cloud image: Ubuntu's own `initrd.img` of the same version as the kernel |
| `uefi` | the UEFI firmware for machines, only needed for those that start by it: `tools/make-firmware.sh EDK2 uefi` makes it ([firmware/README.md](firmware/README.md)). `vmlinuz` has to be there too, as the shell needs it for any machine |

In both, the user is `ubuntu`, with the password `ubuntu`; root has the same. In the small Ubuntu `poweroff`, `halt` and `shutdown [-h] now`, as
root, end the machine, and the shell says so. **`reboot` and `shutdown -r now` start it again**: with the same disk, and on the same console if that is
shown. There is no `sudo` there; `su -c reboot` asks for root's password.

A machine asks for that with a byte at port `0xcf9` that has the reset's bit (`0x04`), as a PC is reset; ratvisor then does what `vm start` does. While there is a job, such
as a clone, it waits until that is over, and so do others that asked meanwhile: one after the other they start again. A machine that crashes, or that only halts, is not started again. Linux itself does not use that port here: it knows ratvisor as
Jailhouse, for which it has no restart, and halts instead. So in the cloud image `reboot` still ends in a halt, and `vm start` starts it.

**Ubuntu that is on a drive already keeps the commands that it was installed with.** To get the new ones into a machine from before, see
[docs/VOLUMES.md](docs/VOLUMES.md#new-commands-for-a-machine-from-before).

**Partitions as disks.** Unless it has a volume, machine *N*'s disk is the GPT partition whose unique GUID is
`72617476-6973-6f72-8000-0000000000NN`, with *N* as two hexadecimal digits (`0a` for machine
10), on any disk that the firmware has a driver for. No other
partition is read or written for a machine. To put a cloud image on one, which **erases that
partition**:

    sfdisk --part-uuid DISK P 72617476-6973-6f72-8000-0000000000NN
    tools/make-disk.sh noble-server-cloudimg-amd64.img N PARTITION

`tools/make-disks.sh` does both for new partitions in a disk's free space, or in a file.

What a machine writes is there again when it starts the next time. `vm stop` is a power cut, so shut
the system down first.

**Network.** Unless it is [plugged into a switch](#switches-vlans-routing-and-bridging), machine *N* is 10.213.*N*.2, and ratvisor, at 10.213.*N*.1, is its DHCP server, its
router and its name server (`crates/rv_net`). The machines share one address outside, which
ratvisor gets by DHCP on the first network card that the firmware has a driver for (its network
support has to be on in the firmware's settings) or that ratvisor drives. No machine can reach
another, unless both are at a switch. TCP, UDP and ping work.

By IPv6 it is the same: where a router outside advertises a network, ratvisor makes one address in
it, and the machines share that (NAT again, so that none is open to the world). Each has a private
network, fd*XX:XXXX:XXXX*:*N*::/64, whose *X* are from the card's address, makes its own address in it, and
has ratvisor at ::1 as router and name server. A network without IPv4 is enough. Linux takes IPv4
where a name has both. `net list` shows both addresses outside.

Connections from outside reach a machine only at the ports that `net forward` gives it. After
`net forward 2200 web 22`, for example, `ssh -p 2200 ubuntu@ADDRESS` logs in to machine `web`, if its system
runs an SSH server, as the cloud image does. **Change the password `ubuntu` first** (`passwd`):
everyone on the network can try it. By IPv6 a forwarded port answers only the network that ratvisor is
in, since the address could be reached from all the internet. The forwarded ports are kept if the volumes' area has an inventory, and
forgotten when ratvisor ends if not; a machine's are forgotten when it is deleted, unplugged, or plugged in elsewhere.

**How it runs.** The firmware's bootstrap processor keeps the shell. The other processors run the
machines (`crates/rv_vm`), up to 16 virtual processors on each, so there may be more virtual
processors than real ones: they take turns of 4 ms, by the VMX preemption timer. A machine starts
on the processors with the fewest, of those of the shell's kind ([below](#how-it-runs-on-p-and-e-cores)). `vm start` takes a processor from the firmware, by an INIT and a
SIPI that bring its guest to the host; `system boot` gives it back, where it halts until the system that
boots starts it.

<a id="how-it-runs-on-p-and-e-cores"></a>**On P and E cores.** A machine can be cloned as it runs, or saved, only if all of its processors are
of the same kind as the shell's, which is a P core on the computers known so far. So `vm start` uses the P cores first, and the
E cores only once each P core processor has 16. Hyper-threading counts: an i5-13420H has 8 processors on 4 P cores, of which the shell has one,
so machines have 7 processors with 112 places, and its 4 E cores do nothing until these are taken. **Machines with more than 7 virtual processors
between them therefore share P cores, though E cores are idle**, and two that are busy on one processor get half of it each. Which kind a processor is of
it says itself (`tell_kind`), when `vm start` calls it. Where all processors are alike, nothing of this shows.
Only the i5-13420H's cores were looked at: there the P cores differ from each other in nothing that counts. On another hybrid processor they may
differ in some other field of CPUID, and then a machine on P cores alone can still be refused, with `its processors are not all of one kind`.

A machine's EPT maps its own memory and nothing else. Its local APIC, in x2APIC mode, is one that
ratvisor keeps for it, so an interrupt reaches only the machine's own virtual processors. What
exits is CPUID, the I/O instructions, HLT, the local APIC, and most other writes of MSRs. Linux is
told that it is under Jailhouse, a hypervisor of the same kind, for which it needs no ACPI, I/O
APIC or legacy timer; the clock of the day comes from the firmware's. Its devices are PCI cards that ratvisor
emulates: a serial port, a virtio disk and a virtio network card. `crates/rv_term` is the terminal
that shows the serial port: a VT102 with colours, on the whole console part of the screen.

NVMe drives with a machine's disk are driven by ratvisor itself (`crates/rv_nvme`): the stub takes
such a drive from the firmware, with everything else on it, before ratvisor starts, and gives it back
at `system boot`. The machines may have 30 requests under way together, at most 8 each. In the same way
ratvisor drives an Intel I220 to I226, or an 82576, itself (`crates/rv_nic`): the first one whose cable is
in. The command `net status` shows which card there is and how it does.

A USB controller (xHCI) that a machine's disk or the volumes' partition is on is ratvisor's too (`crates/rv_usb`), with every
disk, hub and keyboard on it, since a controller cannot be shared. The command `system usb` lists them.
ratvisor drives disks of the bulk-only kind that have a GPT and sectors of 512 bytes, up to five hubs
deep, and keyboards, with the US layout. If it does not find all of the disks there within 15 s, the
firmware gets the controller back and serves them. A disk that does not do its work for 30 s is set
up anew, and its machines' requests wait up to 60 s for a disk that was unplugged or reset to come
back; only then do they fail. A disk is told to flush for a machine only if it says that it keeps what is written
for a while; for the volumes it always is. At `system boot` the firmware gets the controller back, but the boot loader that started
ratvisor no longer knows its disks, so the stub starts another: `\EFI\ratvisor\boot\grubx64.efi`,
which `tools/usb-image.sh` puts there with a menu that boots Ubuntu. In QEMU two machines at once on
a USB 3 disk read and wrote 240 to 330 MB/s each. While a disk of the volumes does what it is asked, what is typed on a USB keyboard is noted, and shown before the next request of a machine
([measured](#volumes-that-can-be-cloned-at-once)). Cheap USB sticks are not made for this: one that was
tried wrote small scattered pieces at 0.05 MB/s, and hung until it was plugged in anew when two machines booted from
it, and as well when Linux alone made the same reads.

Disks on other drives (SATA) and
other network cards are driven by the firmware's drivers: ratvisor gives the
stub one request at a time in answer to its VMCALL, and the stub calls the firmware's Block I/O and
Simple Network protocols. So all machines' input and output goes through the bootstrap processor,
which looks for work every 100 µs, or without a pause while a drive has some. In QEMU, on a laptop, two
machines at once on an NVMe drive read 0.8 and 1.3 GB/s and wrote 0.4 to 0.5 GB/s, where the
firmware's driver read 0.3 to 0.4 GB/s and wrote as much; downloads from the host went at 37 to 47 MB/s with an 82576 that ratvisor drives, and through the
firmware at 25 to 34 MB/s with a virtio card and 8 MB/s with an e1000e. The I225 and I226 have not been
tried: QEMU has none. The machines' packets are at most 1480 bytes, which DHCP tells them: QEMU's firmware
driver for virtio loses frames of the full size.

The machines' memory comes from a pool above 4 GiB, whole gigabytes that the stub reserves with
the firmware before ratvisor starts, so the machine needs more than 6 GiB or so for there to be
one. A machine with more than 3 GiB starts at a whole gigabyte. At `system boot`, ratvisor clears the
memory of every machine and the stub gives the pool back to the firmware, so the system that boots
has it all.

Proved, for whatever keys come: every machine's range lies in the pool, the pool is empty or above
4 GiB, no two machines' ranges meet, only a stopped machine is deleted, and the code neither
panics nor changes the hypervisor's state. Proved of each processor that runs a machine: it enters
it only where `VmLaunchable` or `VmResumable` (`logic/rv/Rv/Vm.antt`) holds, so with an EPT that
maps the machine's range, moved to 0, and nothing else, with a range that is in the pool, with a
bitmap that sends to ratvisor every write of an MSR but the listed ones, and with every I/O
instruction exiting. That holds also each time that a processor changes from one virtual processor
to another, whatever the state is that it puts back. What loads Linux, serves the disk and passes
frames on reads and writes only in the machine's range and in the buffer shared with the stub,
whatever addresses the machine or a frame gives. At `system boot`, each processor's guest is `Launchable`
again, as at the start, now with an EPT that maps the pool too. It gets there only once no machine has any memory:
the bootstrap processor opens the pool only then (`opened`, `NoMachine`), and the shell gives the other processors back only
then (`give_back`). Proved of every processor's EPT for
the firmware's guest until then, in the x86 model: the firmware has no translation for any address
in the pool (`guest_confined_pool` in `RvModel.EptLaunch`,
`resume_guest_confined_pool` in `RvModel.ResumeAll`).

Proved of the driver for network cards: it reads and writes only the memory shared with the stub and
the card's registers, and gives on no frame longer than 1514 bytes.

**Which processor has which machine** (`logic/rv/Rv/Share.antt`, `Views.antt`). The shell gives a virtual processor to
a place of a processor by an order in a shared word. The processor announces the order in a second
word, looks whether the first still stands, and only then holds the machine. To stop a machine, the
shell clears its orders, and waits until no second word names it. Proved, of every state that these
steps can reach, in any order and on any processors:
- places that hold different machines have memory without a common byte (`isolated`, `no_byte_shared`);
- a machine that the shell knows to be stopped is held by no processor, so its memory may be cleared
  and given to another (`quiet_free`);
- each byte of the memory of a machine that a processor holds was last written by that machine or for
  it, or was cleared since another machine had it, or no machine ever had it (`nothing_left`); and
  once no machine has memory, no byte of it is a machine's (`nothing_left_free`).

A contract speaks only of what one processor knows, before and after. `Views.antt` joins the two: if each
processor does only what its own view allows by the routines' contracts, then in whatever order they do it,
every view stays right (`agrees_kept`) and all together is a run of the steps above (`run_reached`). So
places that the processors' own views say hold different machines have no memory in common
(`views_isolated`), and nothing of another machine's is in it (`views_nothing_left`). And the orders that the shell's
processor knows it gave are the ones in the shared words (`Agrees`), so it may count which places are free.

And of the code, against the contracts of the routines that do these steps:
- a processor writes Linux to a machine, and enters one, only while it holds it, and with the memory
  that the shell gave that machine;
- the shell gives memory only to a machine that is stopped, and none that another machine has; what
  its table says is what the processors were told; and a machine that did not stop is not deleted;
- memory is taken from a machine only by the routine that clears all of it (`hw_vm_retire`), and until
  then the machine can get no other; `vm delete` removes no machine that still has memory; and the shell
  answers `system boot` by leaving only when no machine has any (`take_key`);
- a disk request that ends does so for the machine that the table of requests has for it, with that
  request's own buffer and place in the machine's ring (`finish`). That is proved of the place that `finish` is given.
  What it then tells the machine is that request's end, once: its status, then its place and how many bytes were written, and only
  then that there is one more (`Ended`, `Used`), and 0 for the status only if the drive said so (`slot_end`, `ToldVerdict`). It may also tell nothing, as when
  the driver has switched its ring off. Which request that is, is read from the ring as VIRTIO has it (`NextOf`, `ring_next`): only if the
  driver has put more there than was taken, the descriptor in the next place, and the header where that descriptor says; and
  what the request asks is what the header had (`AskedOf`, `take`). For frames, the end names that descriptor too, with no more
  bytes than the frame has (`Answered`). The data goes to and from
  the parts of its memory that the request's further descriptors name, each found where the one before says, and nowhere else
  (`Walked`, `Placed`, `DataOf`; `parts`, `chain`); to the machine only where a descriptor says that the device writes, and from it only
  where it does not. How many bytes a request is for, a read as well as a write, is what those descriptors have together, as they were read
  when it was taken (`lengths`, `DataOf`). The status goes where the last descriptor says, if that one is for the device to write and has room for a byte,
  and nowhere otherwise (`StatusAt`). Each ring goes on where it was, one
  request after the other, and begins anew only when its driver has reset it (`Turns`, `TookTurn`, `GaveTurn`, `refresh`): the
  places are the shell's own, in no word that other processors write. A reset leaves a 1 in the
  ring's own shared word (`ring_reset`, `RingsAnew`, for both rings of the card), and the ring begins anew exactly if the shell's
  processor takes something else than 0 out of there, which it does before each request that it takes or gives back, and out of
  no other word (`TookAnew`, `Refreshed`). The shell counts how often each ring began anew, and a request has the number that its
  ring had when it was taken (`Request.anew`, `Slots.anew`). A request that ends when the ring has another number is over: nothing
  is told of it, and no place of the ring that is there now is used up (`Late`, `BeganAnew`; `ring_done` requires the number). An
  earlier version put the end of such a request in the first place of the new ring. A reset also waits until the shell's processor is
  at none of the machine's rings (`hold`, `let_go`), so that nothing is written after it to where the ring was; and only
  after that wait it clears what the shell's processor may have left for the driver of the ring that was: that an interrupt came, or
  waits. Both are argued at `ring_reset`, not proved; `tools/test-regress.sh` has two processors meet there, at a request's end and at
  an interrupt that is masked. That what one processor leaves in a word is what another takes out is assumed, as
  of every shared word. That the rings of a machine that starts begin anew is not proved. The model of the processor counts what is
  copied between the machines and the buffer (`Share.copies`), so that is proved of every copy, not only of
  what the functions are given (`Between`): what a slot of a drive read goes from its own buffer to its own
  machine (`slot_end`), what the firmware read to the machine whose number it was given (`firmware_end`), what
  is to be written comes from the machine into the slot's buffer (`take`), and what a machine sends is
  answered to no other machine (`from_machine`). A frame goes to the memory of the machine that the network
  code named (`deliver`), and one that came for a forwarded port only to the
  machine that the port leads to (`lead_in`), where the port is the one in the headers that the packet had
  (`way_for`). A frame that answers a connection goes only to the
  machine that opened the connection that its headers name (`lead_back`, `Answers`): the frame is for that
  connection's port outside, and comes from the address and the port that the machine sent to, with the same
  protocol. For an ICMP error, that holds of the packet that it quotes. A connection is written down as what
  the headers of the machine's packet said (`open`, `Opened`), and whatever a machine sends, the only connections
  that change become its own (`OnlyTo`); the same over IPv6. The headers that the frame then gets are for the address and the port that
  the connection has for the machine (`given_back`, `Returned`), and with a way in, for the port that the way
  leads to (`lead_in`). Over IPv6 the address is the machine's latest, in the network with the machine's number, and a
  way in answers only who is in the network outside (`NearSix`).

Proved of the packets that are led on: their headers are changed in an array of the proved code (`Head`),
not in the buffer. There the address and the port become what was asked, and no other byte changes but
the checksum (`turn`, `turn_six`). Who gets the packet finds the checksum of TCP, UDP or ICMP right if and only if
it was before, as one's complement sums; a UDP packet without one stays without, and none comes to say so by
chance. An IPv4 header that is sealed has the sum that a receiver looks for (`sealed`). ratvisor's own frames
of ARP have the fields that RFC 826 asks for, and an answer is for the card and the address that asked (`arp`,
`arp_answer`); the answer to a ping has the two addresses turned around, the kind changed, and a checksum
that is right if the ping's was (`pong`, `pong_six`).

What a machine sends goes outside only if it is a whole packet (`Whole`), from the machine's own address, or over
IPv6 from an address in its network, and as `Sent` says: from
ratvisor's address that the caller gives, one hop less, to where it was for, or with a question for a name to the
name server; and from the port of a way in that leads to the port that it came from, or of a connection that is
written down as its own headers have it (`given_out`, `lead_out`). An ICMP error that is led back is for the
machine's address, and its checksum is right if it was, with the quoted headers changed (`error_back`); the same
over IPv6. The messages that ratvisor writes itself are made whole in another array (`Page`): its own DHCP
messages (`wish`), its answers to the machines' (`offer`: the machine's address, ratvisor as the server, the router
and the name server, and for who asked), and over IPv6 the questions and answers of neighbours, what it says as a
router, and its question for one (`neighbours`, `router`, `seeks`). Their fields are those of RFC 2131, 2132, 4861
and 8106, and their checksums are right.

These arrays are written to the buffer before a frame goes on. The model has the byte that each place of the
buffer was last given (`Share.put`), so it is proved that when a function that delivers or sends a frame is done, what was
last written there are the proved headers: that nothing which it writes after them, such as the cards' addresses,
the zeros that fill a short frame or the empty head before a frame, is in their place (`Stands`, `StandsWhole`).

These proofs reach the step that handles one frame (`net_step`). When a frame is copied to a machine, the model
keeps what its headers in the buffer were at that moment (`Share.seen`, `Showed`), so an order of steps that writes the headers after the copy
is refused. For every copy the step says why it was made (`Stepped`): for a frame from outside, a way in or a
connection that its headers name; and for one from a machine, that it was copied from that machine (`CameFrom`), and is
answered only to it. That copy has to be one that this step made; and the step leaves all that is noted of earlier copies, where they
went and what the buffer held then, as it was (`Remembers`), so no step can account for a copy by changing the note of another (`rewritten_refused` in
`crates/rv_net/proofs/Lib.antt`). A machine's connection is written down with the number of the machine that the frame came from.

Not proved: that what is read from the buffer is what came, or what the machine sent, and that no device writes to a
frame's place meanwhile; and that a frame's other bytes are of the same packet. The headers that these contracts
speak of are those that the code read.

A packet for outside goes to the card of its next hop, by IPv4 and IPv6: the address that it is for if that is in the
network outside, or else the router (`Hop`, `HopSix`). The card is the one in the proved table of neighbours, and the
frame's first six bytes are it (`Carded`, `card_at`). A neighbour's word changes one place of the table at most, only
for an address in the network outside, never to a card's address that is for many, and a new neighbour gets a place
only if it spoke to ratvisor (`Learnt`, `LearntSix`). What a router says by IPv6 is taken as RFC 4861 and 8106 have it,
option by option (`advert`, `took`, `prefixed`): how long it is a router, the network and how long it holds, the most
bytes in a packet, and the name server. What a machine sends changes no other machine's address (`OnlyPlace`).
That the neighbours and the router tell the truth is not proved, and cannot be.

When a machine is deleted, its connections end, over IPv4 and IPv6, and no other machine's do (`disconnect`, `NoTalk`,
`KeepsTalks`; `take_key` says it of the shell, `Disconnected`, `StaysConnected`). Another machine may get its number, and an
earlier version gave that one what still came for the old one.

What ratvisor has by DHCP is in a table of the proved code (`Lease`), and every change of it is proved
(`Heard`, `Held`): a message counts only if it answers ratvisor's last question, to its own card; an address is
taken only if it is the one that was offered, by the server whose offer was taken, or is renewed; and the mask,
the router, the name server and the time are those of that message's options, each the first of its kind that is long
enough and lies in the message (`option_from`). That the server tells the truth is not to be proved: DHCP
has nothing to check it by.

Assumed, not proved: that each routine in `boot/hv.S` does its step of the model, that the processors
see those steps in one order (the words are written by XCHG), and that no other code writes the words;
that a running machine writes only the memory that its page tables map, which is its own; and that
`hw_vm_retire` and `hw_vm_zero` clear what their contracts say. What the firmware or the machine itself left there is
cleared too: a machine's first processor begins only after all of its memory was cleared since the place was given to it
(`Cleared`, `change_over`). Not spoken of are the buffers for disk requests and frames, which are not a machine's.
This proof found a race: an earlier version wrote a machine's memory before it announced that it had
it, so that a machine that was stopped right after its start could be written after its memory had
gone to another. With one processor slowed down for a test, that hung the second machine.

Proved of the disk drivers: for a request to read or write, the next command names exactly the sectors
that are left of it, or as many as go at once, and they are in the partition that the stub gave for that
machine (`next_command` for NVMe, `next_ask` for USB). For USB that is proved of the 16 bytes of the
command. The memory is the right part of the request's own buffer. The requests are in a table that only
the shell's processor has (`Slots`), so the proofs know what it holds, and the last function before the
drive's queue or the controller's ring asks for the command that the table says is next (`slot_go` for
NVMe, `give` for USB), with the drive, the partition and its size that the stub gave for that machine (`disk` in the
model). For NVMe the function that gives the drive a command requires of each that it is in the partition of
its slot's disk, for no more than the drive takes at once, and, for the volumes, part of the request under way (`Proper`).
For USB the proofs know what was written in the controller's memory (`Board`), as `board_put` is the one way in which `rv_usb`'s own code
writes there. The command is written at the place of the very disk that the request's machine has, with its length, its direction and its tag (`WrappedAt`), and
is the one that the slot asks for next (`StartedAt`, `start`); the entry that names that place is in that disk's own ring (`Put`); and
nothing in the memory of another disk changes meanwhile (`Apart`).
A request is written down with the kind, the sector and the
length that were read from the ring (`record`), and the one that reaches the drivers is the one that the table has (`handle`, `HandedOver`). A slot ends once: a request
that does not wait cannot be ended (`Closes`), one that failed is with a drive again or has ended (`part_done`), and what is copied to the machine is no longer than what it asked for. An
earlier version bounded it by the size of the buffer, so that a machine which changed its request meanwhile could have got what
another's had left there. Both hold on the path of the volumes too (`volume_take`), and a request to a drive that hangs copies nothing to the
machine but its status (`hung_take`). Which drives ratvisor counts as hung, as they were told to stop and did not, is part of the same table
(`state` in `Slots`), and `drive_hung` says yes exactly if the table has it so. A hung drive stays so until `line_clear` finds that it has stopped
(`drive_over`), or ratvisor ends. That is proved of each step: one that gives a drive a command (`Opens`), takes an answer (`SameAsked`) or waits for the volumes'
area (`HungStay`); the functions that put these together do not say it. After each look at the drives no
request in the table waits for one (`NoneHung`), and a new request to one leaves the table as it was (`hung` of `drive_take`). Not proved is that a
drive that did not stop is written down as hung: no contract has what a drive says to that. `tools/test-regress.sh` tests it, with a drive that works, leaves a
request unanswered for 30 s and does not stop. For a volume, `VolumeDone` says all of
one request from end to end: what the ring had next was asked of the volume that this machine has, for as many bytes as the request
said; the machine is told that it went well only if the volumes' code said so, and of this request; and it gets at most the bytes that it asked for, and none if
it failed. `Hung` says of a hung drive that the error is for the request that was taken. Both say it, as
`Refused` does of the ring's next, by what the machine's reads had when all was over, also if the machine was told nothing: nothing that was
read before is changed or forgotten by what comes after, and the request's own reads are among it (`AskedOf`, `ReadsKept`;
`shortened_hung_refused` and `shortened_done_refused` are controls). That a slot in which a drive is at work is
one that a machine waits for is part of the type `Slots` (`open`), so it holds wherever there is one, and no code has to put it right.
Not proved: that these were read as the machine wrote them;
that the stub found the right partition; that the writes to NVMe's queue do what they are for; what the controller itself writes in its memory, and what the area's own primitives (`stick_send`
and others) write there, which `Board` does not have; and what the list of the pages after the first says (NVMe).

Every address that a driver gives to a drive, a network card or a USB controller lies in ratvisor's own buffer for
devices (`InBuffer`). What a device then does with it is its own affair, unless an IOMMU holds it to that.

A single command table drives lookup, arity checks and help rendering. Proved of the shell: lookup and arity
checks follow that table, and one classifier (`word_kind`) sorts every argument word by its first byte (digit
for a decimal number, lowercase letter for a name, anything else refused) while reusing `rv_volumes`'s own
`valid_name` validator. `obey` preserves `Named`: every present machine carries a valid 1–15 byte name,
present machine names are pairwise distinct, and absent slots hold `(0, 0)`. Two resolvers (`resolve_vm` and
`resolve_vol`) match their spec functions of the typed bytes and old state (a number resolves to itself; a
valid name resolves to the unique machine or Part A's `LowestNamed` volume; a volume lookup failure is
distinct from "not found"). `vm start`, `vm stop` and `vm delete` change no machine but the resolved target
(`Commanded`). Only `vm start` with one argument has a machine run that did not, only `vm stop` with one
argument and `system boot` with no arguments stop one, and only `vm delete` with one argument takes one away
(`Verbs`); machine names change only on `vm create`, `vm clone` and `vm delete` (`names_kept`). `BOOT`,
`RESET` and console attach (including any change to `shell.attached`) only happen on exact `system boot`,
`system reboot` and accepted `vm console VM` lines (for a present resolved VM, with `told == DONE`). Help,
unknown groups or verbs, superseded flat spellings, wrong arity, and every name or lookup refusal leave
machines, names, console attachment, port forwards, disk attachments and storage volumes unchanged
(`refused_state`); any non-`DONE` outcome leaves the volumes' image unchanged unless the drive actually
failed a request (`UnchangedOrFailed`, tracked via `Disk.failed`). On `vm delete VM`, storage is never
written (`Unwritten`), every volume is preserved (`Holds`), and all other machines keep their names and
disk attachments (`delete_keeps`). A port leads only where `net forward` was told for a present,
successfully resolved machine with valid typed ports whose decoded fields match the resolved VM and typed
ports (`OnlyWay`, `forward_target`), and nowhere any more once its machine is deleted (`close`).
`rv_serial::put_text` requires a text that ends in CRLF (`WholeLine`), so no caller in `rv_shell` or
`ratvisor` can send a fragment without a line end, which would take a console row of its own. That a text
holds no other line break is not required. The firmware is asked to set the screen's mode only at the
prompt, and only if Ctrl-L was the key of this call or of an earlier one that is still waiting (`screen` and
`wished` in `handle`, `ScreenStep` in `take_key`). The key meant is the one that the shell was given, which
`handle` hands out as `typed`: the firmware's own if it sent one, and else what ratvisor read from a USB
keyboard, or 0 for none. That `typed` really is what `usb_key` read, and that `usb_key` says what was typed,
is not proved: no contract speaks of the keyboard. Asking changes nothing else of the shell
(`ShellButScreen`), and no command asks for it (`screen` in `obey`). The next call that reaches
the shell, with a key or without, settles it: the screen counts as shown again if the firmware's side says that
it is as it was, and as failed if not, and never as still asked for, unless that call brings another Ctrl-L
(`screen_next`, and `ScreenAfter` for `renewed` in `handle`). A call does not reach the shell only if its answer
gives the USB controller back, which leaves the shell as it is (`usb_back`), or on a processor without the
machines' disks (the shell is opened only on the one with them, which is not proved). `cmd_desc` and `cmd_alt_desc` prove
the 66-byte description bound; the pure formatter `format_help_row` proves buffer bounds (`≤ 134`), exact
padding to column 34, exact concatenation and trailing CRLF (`help_row_len`, `help_row_byte`), and
`format_prefixed` proves the same for `tell_creation` diagnostics (`prefixed_byte`). Both `put_help_row`
and `put_prefixed` send each logical row in a single `put_text` call; what pixels appear on the screen
remains outside the proofs (`tools/test-screen.py` checks the decoded QEMU framebuffer).
Each command also does what it says, or says that it did not: after `vm start`, `vm stop` or `vm delete` with
one machine argument, the table of machines has that resolved machine running, stopped or gone (and on
`vm delete`, its name is free), or the outcome (`told`) is that it was not in the state that the command
needs, or that it was in that state, and the command failed (`Does`); `vm delete` never fails for a machine that is stopped. `vm create NAME MIB VCPUS [DISKMIB]` makes one machine with
the typed valid unused name, size and processors at a free slot (`Creates`), and if it makes a root drive it
names that new lowest-free volume `NAME` without reusing an existing volume (`Rooted`, `LowestFree`).
Without a root drive to make, it fails only if the number of processors is wrong, all 64 numbers are taken, or there is no
room of that size at the pool's start or after any machine (`NoRoom`, `Unmade`); with one, the volumes' drive may be why, too. Every machine in the table is
one that can start (`Startable`): its memory is in the pool, in whole pages of the size that maps it, and it has
1 to 64 processors. `rv_vm`'s `start` demands that of its caller, so it has no answer that a machine's memory or number of
processors is wrong. That too few places are free it says only if so (`few`): if, of the 16 places of each processor
but the shell's, fewer have no order than the machine has processors (`open_places`). A `vm start` fails only if the stub loaded no Linux, if fewer places are free than the
machine has processors, after the machine was given its memory and the processors were told, or, for a machine with a volume,
before anything of it was started (`Unstarted`, `fails` in `start_vm`).
`vm clone VM NEW` creates a new machine and cloned volume at the lowest free slot, both named `NEW`, while
the source keeps its name (`Clones`); `stor create` and `stor clone` allocate the lowest free slot with the
typed valid name (`LowestFree`), and `stor attach`, `stor detach`, `stor write` and `stor read` are bound to
their resolved volume and machine targets (`VolumeCommands`); `vm console` shows the resolved machine
(`Shows`), and gives it the keys as well as the screen. A key that is typed there goes to
that machine and no other (`send_key`, `Typed`), unless the machine ended before it was sent (`EndedFirst`). When Enter comes at the prompt,
the line that was typed is what is obeyed (`Answers`, which has what each of these commands and those of `stor` did). For `system report`, a pure aggregation helper (`collect_report_stats`) walks the 64 machine and
attachment slots once and proves (`ReportMatches`) exact present, running, stopped (`present == running +
stopped`), allocated (including stopped machines) and free (`pool_size - allocated`, under `Good`) VM memory
figures, attachment count (`≤ 64`), the six-boolean → volume-store state mapping (`store_state_of`), and
ready volume-store chunk and free-MiB (`free_chunks / 4`) figures under `Orderly` (zeroing store figures
whenever `store_state != 5`). The six hardware/USB probes themselves (`hw_disk_sectors`, `area_driven`,
`usb_has`, `area_other`, and the read-only `area_present`/`area_ready` helpers in `rv_usb`, including that
`area_ready` checks `LEFT_US` without clearing it) carry no contract and are checked by `tools/volumes-usb.py`
and `tools/shell-demo.py`, not proved. "MiB free" is pool minus allocated
memory, not the largest creatable machine (because of fragmentation and 1 GiB alignment above 3072 MiB).
Rendering (`render_report`) requires `ReportMatches` on its supplied statistics and preserves `hw`; exact
`system report` returns `NEXT_KEY` with outcome `OTHER` and extra arguments return `NEXT_KEY` with `NOT_SO`,
both leaving `hw`, every shell field except `told` (`ShellKept`, including `lease`, `typed`, `past`, `begun`
and `term`), and `disks` unchanged (`obey::reports`, `obey::report_extra`, outside `MutatesVms`, `MutatesWays`,
`MutatesAttach` and `TouchesStorage`). What `render_report` prints on the screen or serial port is not proved
to match the fields of `ReportStats` or to stay within 94 bytes per line (`tools/shell-demo.py` checks the raw
serial output before normalization for CRLF line endings, printable ASCII without ANSI escapes, at most 94
bytes per line, and exact rendered figures). Tab completion (`complete`, called from `take_key` only at the
shell prompt and without access to `Shell`, `Disks`, `Layout`, or `Past`) derives its candidates from the same
command table and proves (`cmd_arg_kind::vm_matches_help`) that `ARG_VM` agrees with `VM` placeholders across
all 26 commands; `complete` preserves `hw`, keeps the typed prefix within 96 bytes, leaves the line unchanged
on no match, rules out no matching candidate, appends a trailing space on a unique complete match if and
only if it fits before byte 96 (`space_unique`, `unique_space`), extends to the full shared prefix whenever
it fits, and produces words accepted by `lookup_group`, `lookup_command`, or `resolve_vm_spec` (bundled in
`Completed`). `take_key` proves non-Enter keys never change `disks` or `told` (`only_enter`), Tab at the
prompt returns `NEXT_KEY` with the returned prompt buffer satisfying `Completed` under the post-watch VM
table without changing history, attachment, forwards, lease, or storage (`tab`), and non-Enter keys while a
console stays shown leave the prompt buffer unchanged (`console_keys`). Not
proved of Tab completion: what is listed on screen or serial, and that keys arrive as typed. In `rv_volumes` and `rv_area`, `make_named` and `copy_named` return a distinct `Creation` refusal
reason (`BadName`, `NameTaken`, `NumberTaken`, `NoSource`, `BadSize`, `NotReady`, `DriveFailed`) with an
`ensures` per reason, and `unused` proves `LowestFree` or `AllUsedBelow` (distinguishing genuine exhaustion
from drive failure). Not proved: that a processor answers in time, on which `vm start` and `vm stop` depend; that the volumes' drive
does; and that the text on the screen says the outcome.

Proved of the firmware's guest: when it goes on after an exit, its registers and its machine are what
the last exit's handler gave it, up to the call of the assembly routine that enters it (`enter`), unless
the exit was a key for the open shell: then only that it goes on after the instruction.

Proved of the virtual processors: a machine is entered only while the processor has the vector
registers, debug registers and MSRs that were kept for that very place, and those are kept only as that
place's: `hw_slot_save` and `hw_slot_load` say which state it is (`contexts` in the model), so it is
also proved that `unload` does keep it, and that at a first entry it is what was kept. The same goes for its general registers and XCR0, at the first entry after another one ran
(`Saved`), which are given back as they were kept and not changed in between (`load`), and for the 51 fields of the VMCS that are the guest's own, among them RIP, RSP, RFLAGS, CR0, CR3,
CR4 and the segments, and for whether it is in long mode: what `keep_fields` read is what `restore` writes,
as far as the field keeps it. What its local APIC has, its timer, and the interrupts that wait for it are in a
table of the proved code too (`Local`), and whatever is done for one virtual processor leaves the others' alone
(`OnlyAt`). None of the interrupts that wait is lost when new ones come, and all that is taken out of the words
that the processors share is added to them (`gather`). What is delivered is the most urgent one that waited, and all
others still wait (`ready`). Of an INIT, a SIPI and the interrupts it is proved for the whole look at the shared words (`collect`, `Collected`): each word is
taken at most once, and what was in it is acted on or waits. Until the timer's
time nothing changes, and a timer that is not set never comes; then its interrupt waits unless the guest masked it, and no other begins to (`alarm`); and
no deadline that has come is left when a processor has looked (`collect`). And all this holds from one turn to the next. The contracts note what each virtual processor had when it last left
the processor, its general registers and the 51 fields (`last_regs`, `last_vmcs`). The scheduler (`serve`) keeps, over every choice,
switch, order and end, that what is kept for each of the 16 places is that, or that the place starts anew (`AllCarry`).
Without it no virtual processor can be loaded, and one that is loaded goes on with it (`GoesOn`, `GoesOnFields`).
When a virtual processor starts, the 51
fields and the registers that are kept for it are those of a table by the fields' numbers (`start_of`,
`StartRegisters`): for a machine's first one 32-bit protected mode at 1 MiB, for the others real mode at the page
that the SIPI names (`begin`). Not proved: that this table is what Linux and the processor's manual ask for, which
is to be read.

An interrupt that waits is delivered, and there is a bound on when. If one is due by the local APIC's own rule (`Due`: the
APIC is on, and the vector's class is above the task priority and all that is in service), then at each entry at which
the guest can take one (IF on, no block by STI or MOV SS, nothing else pending) it gets the most urgent that waits, which
does not wait any more, and no other begins to (`Gives`, `ready`). So the vector `v` is delivered at the latest at the
(256 - `v`)-th such entry, if nothing above it comes meanwhile (`delivered_by` in `logic/rv/Rv/Posts.antt`). Not proved:
that there are such entries. That is up to the guest, which may keep interrupts off for ever, and to the turns that its
processor gets, as no contract speaks of time.

Proved of the interrupts that a machine's processors send each other: a guest's write to the interrupt command register
has the interrupt, INIT or SIPI wait for exactly those of the processors that the machine has which the write names, as
the processor's manual has it, once, with the right vector, and for no processor of another machine (`Sends`, `PostsTo`). NMIs
and logical destinations are left out: such a write sends nothing.
What the serial port, a disk or a card of a machine sends goes to that machine only (`PostsIn`). Of a word in which
interrupts wait, whatever the order in which processors turn bits on in it and take them out: each bit that was turned on was
taken or still waits, and none was taken that nobody turned on (`all_arrive` in `logic/rv/Rv/Posts.antt`). That assumes that OR and XCHG
with memory are one step each, and that the shell clears the words only while the machine is stopped. How many processors
the machine has is in the order that the shell gives for each of them, and `start` gives only orders with the number that
`create` was given (`Ordered`). A processor takes it from the order that it holds (`count_in`), both for those that an
interrupt reaches (`Sends`) and for what CPUID says of it; and whatever is so of every order that is given is so of every
order that is held (`held_orderly` in `logic/rv/Rv/Share.antt`). Only for the interrupts of devices is it read from a shared word: a
wrong number there could at most drop one, or leave it with a processor that the machine does not have.

Not proved:
- that a drive does what its commands say, and that what it says has ended is the request that had the slot then: a
  drive's own word for it is the slot's number. Proved is that only a request that waits can end, and only once
  (`Ends`), and that a new one gets only a slot whose own has ended (`slot_for`, `record`). An NVMe drive that takes too
  long is stopped before its slots are free again, and the code checks for the machine's last reset of its disk.
  Of errors it is proved that an NVMe completion with any error in it is a request that failed (`well`, `failed` in `nvme_poll`), as is a USB
  disk's that did not go well, but for a flush that the disk refuses (`settle`); and that a machine is told that a request of a slot is
  done only if the last part went well and no byte is left (`outcome`). A request that
  failed on an NVMe drive is given to it again, at most three times, and not if the drive says that it would fail again
  (`again`). That the driver read the drive's word right is not proved;
- the assumptions under "Which processor has which machine" above;
- anything of the machines in the x86 model: `RvModel`'s theorems are about the firmware's guest;
- what the emulated devices and the local APIC do, that each
  virtual processor gets its turn, and that nothing is left in the processor's registers of the virtual processor before
  (each one's vector state, debug registers and MSRs of SYSCALL are kept and put back by
  `hw_slot_save` and `hw_slot_load`; others that no VMCS holds keep their values);
- that a machine's disk is the partition that has its GUID, that what is read is what was
  written, and where the network code sends a frame: that no machine reaches another is tried,
  not proved;
- that the commands are read, or the answers written, as the table above says; and that the stub
  reserved the memory that it says is the pool. Without an IOMMU that ratvisor can use, devices
  reach the pool by DMA (see "Limits"). The machines have no real device of their own.

Tried in QEMU, not on a physical machine:
- with an emulated IOMMU: a device told to read and write ratvisor's memory gets faults
  (`tools/guest/trespass-dma.sh`), where without one it reads and changes it; machines whose disks
  are on an NVMe drive, SSH into them, and `system boot`;
- eight virtual processors, of two machines, on three real ones; machines of 256 to 3072 MiB and of
  6 GiB, which used 4.5 GiB of it;
- the unmodified Ubuntu 24.04 cloud image on two disks at once: both reach `running`, 200 MB written
  before a stop had the same checksum after it, and neither saw the other's files;
- two machines downloading at once; `apt-get`, name lookups and ping; no answer from machine 1 to
  machine 0;
- 20 machines at once on three real processors, and connections from outside to three of them;
- SSH from outside into the cloud images of two machines: 60 MB copied in had the same checksum;
- `system boot` while two machines ran: Ubuntu came up with all 4 processors and 13.6 of the 14 GB,
  wrote through 8 GB of it, and took each processor but the first offline and online again;
- `top`, `poweroff`, a kernel panic in one machine and its writes to the ports that reset a PC while
  the others went on, stopping and starting again, from a serial terminal; and, before the disks,
  the network and the turns were there, from a USB keyboard and a 1920 by 1080 screen.

To try it, with `vmlinuz` and `initrd` in `RUN_DIR/esp/EFI/ratvisor/`:
`EFI=ratvisor-shell.efi MEM=8192 SMP=4 tools/run-qemu.sh RUN_DIR --socket`, and connect a terminal
to `RUN_DIR/serial.sock`.

### A system from an ISO image

A machine has a CD drive, for a volume that holds an ISO image. With one in it, the machine starts by UEFI firmware, as a PC does: from its disk if that has a system, or
else from the CD. Tested is Ubuntu's server installer, `ubuntu-24.04.5-live-server-amd64.iso`, in QEMU only (`tools/vm-iso.py`).

    stor attach ubuntu web cd     volume ubuntu, with the ISO, is in the CD drive of machine web, which is stopped
    vm start web
    vm console web                the ISO's menu; Enter starts the installer, on this console
    stor detach web cd            when it is done and the machine is stopped
    vm start web                  the installed system, from its disk

At its end the installer asks for the CD to be taken out, and for a restart. The restart alone is enough, as the disk comes first; the CD can stay.

For a machine that is to be installed so, `vm create web 4096 2` makes the disk: 4 GiB of memory, as the installer wants more than the small Ubuntu, and a volume of zeros.

**To have the ISO on a volume**, a machine can download it, as a volume that has neither zeros nor a system is not written by the small Ubuntu, which then runs from memory:

    stor create ubuntu 4096       as large as the ISO, or larger
    stor write ubuntu 0 mine      no longer only zeros
    vm create get 2048 2 0
    stor attach ubuntu get
    vm start get                  then, at its console as root: apt-get update; apt-get install -y curl
                                  curl -L URL | dd of=/dev/vda bs=1M iflag=fullblock conv=notrunc; sync
    vm stop get
    stor detach get

For QEMU, `tools/volumes.py import FILE 0 ISO ubuntu` does it from outside, on an area that `stor upgrade` is still to change.

`vm list` says which volume is in a machine's CD drive, and `stor list` the machine. A machine that is suspended cannot be given a CD drive, nor lose one: it goes on with the devices that it was saved with.

What there is not: the CD drive is empty again after ratvisor restarts, and can only be changed while the machine is stopped. A machine that runs by the firmware can be neither suspended nor
cloned as it runs, and that is said; `vm clone VM NEW cold` works. The firmware keeps no variables, so a system has to be where firmware looks without any, as Ubuntu is. There is
no Secure Boot, no TPM and no screen: only the serial console, which the firmware names to Linux (`console=ttyS4`) if nothing else does. Other systems were not tried. Windows
is not expected to work. The system has the rate of the time-stamp counter from CPUID leaf 0x15, which ratvisor fills in on every processor, up to 42 GHz; one that does not
read it there has no other clock to compare with.

### Switches, VLANs, routing and bridging

**A machine's port.** Each machine has one network card, and what that is plugged into is its port:

| Port | Command | What the machine has |
|---|---|---|
| private | `net private VM` | the network of its own that is described [above](#the-shell-and-its-virtual-machines): NAT, and no other machine. Every new machine has this one |
| access | `net plug VM SW [VID]` | one VLAN of a switch, without tags. Without `VID` it is VLAN 1 |
| trunk | `net trunk VM SW VIDS` | up to eight VLANs of a switch, each frame with its 802.1Q tag; `VIDS` is a list such as `10,20`, without spaces |
| unplugged | `net unplug VM` | a card whose cable is out |

A switch has a name and exists until it is deleted; a VLAN is there as soon as something is in it. What is at the same switch *and* in the
same VLAN has each other, and nothing else does: VLAN 10 of one switch is not VLAN 10 of another. The switch does not learn. It knows each
machine's card address, gives a frame to the one machine that it is for or to all others in the VLAN, once, and drops what is for nobody.

**The commands.** `SW` is a switch's name (1 to 15 bytes `[a-z][a-z0-9-]*`), `VID` a number from 1 to 4094.

| Command | What it does |
|---|---|
| `net switches` | lists the switches, their gateways, and the uplink |
| `net ports` | for each machine its port, whether its cable is in, its card's address, the IPv4 address that ratvisor gives it, whether its port is open, and how many frames were dropped from it (against the rules) and to it (no room) |
| `net switch SW`, `net unswitch SW` | makes a switch, or deletes one that nothing uses |
| `net plug`, `net trunk`, `net private` | set a stopped machine's port, as above |
| `net unplug VM` | takes the cable out, at once and also while the machine runs. Its port, and the forwards that lead to it, are forgotten |
| `net gateway SW VID CIDR MODE` | has ratvisor be the router of a VLAN: `CIDR` is `A.B.C.1/24` from 10/8 (but not 10.213/16), 172.16/12 or 192.168/16, `MODE` is `local`, `route`, `nat` or `both` |
| `net ungateway SW VID` | ends that |
| `net uplink SW access VID` | puts the network card on that VLAN, without tags |
| `net uplink SW trunk VIDS` | puts it on up to eight VLANs, with tags |
| `net unuplink` | gives the card back to NAT |

A change that is refused changes nothing, and the shell says why. If there is an area for volumes with an inventory (`stor format`, or `stor upgrade` for one of 0.1), all of
this is kept there with the machines, and is as it was after a restart; the change is done once the drive has it. Otherwise it is
gone when ratvisor ends, and each command says `volatile, inventory not saved`. Connections and leases are never kept.

**Routing, NAT and forwards.** In a VLAN with a gateway ratvisor answers ARP and ping, and is the DHCP server: machine *N* always gets `A.B.C.`(*N* + 2), with an MTU of 1480.

| Mode | The machines there reach, besides each other |
|---|---|
| `local` | the gateway only; they get no default route |
| `route` | the machines in the other VLANs *of the same switch* whose gateway is `route` or `both` |
| `nat` | the network outside, from ratvisor's address there, as a private machine does; and ratvisor as name server |
| `both` | both of these |

A machine may only send from the address that it was given. What is for a network of ratvisor's that it may not reach is dropped, and never goes outside. `net forward PORT VM VMPORT` works for private
machines and for those in a VLAN whose gateway is `nat` or `both`. For example, `web` and `app` in one VLAN, and `db` in another, which
they reach and which has no way outside:

    net switch lab
    net plug web lab 10
    net plug app lab 10
    net plug db lab 20
    net gateway lab 10 10.40.10.1/24 both
    net gateway lab 20 10.40.20.1/24 route
    vm start web
    vm start app
    vm start db
    net forward 2200 web 22

**Bridging.** With an uplink the VLANs of one switch go on outside, on the card's cable: machines have the addresses that the network there
gives them, and are seen there with their own card addresses. In this example `web` is in VLAN 10, `db` in 10 and 20, and the cable carries both with
their tags, to a port of a real switch that is set up as a trunk:

    net switch edge
    net plug web edge 10
    net trunk db edge 10,20
    net uplink edge trunk 10,20

- **The card is the switch's alone then.** There is no NAT beside it: private machines still have ratvisor, but no way outside, and there are no
  forwards. So `net uplink` is refused while a gateway is `nat` or `both`, or a port is forwarded; and it and `net unuplink` while any machine runs or is suspended.
- **Only an Intel 82576 can bridge**, one that ratvisor drives itself. In practice that is QEMU's `igb`, where this was tested. On the I220 to I226, and on
  cards that the firmware drives, the answer is `bridge requires a supported direct NIC`, and NAT goes on.
- It needs an area with an inventory. The uplink is for the very card that it was made with, by its address and its kind; with another one it stays `unavailable`, and NAT does not take its place.
- `net status` says whether it is `open`, waits for a link, or is `unavailable`, and why, and how many frames were refused from the wire or lost on the way to it; these two
  count from ratvisor's start on, whichever uplink there was. Of the card it says who drives it, its role as it is set and as it is now (`NAT`, `bridge, access` or `bridge, trunk`; or `stopped` by ratvisor itself, `not used` as the uplink is for another card, or
  `failed`: it did not start, or does not run any more), its device and vendor, and whether it has a link. `system report` has the same. If the link goes, the card stops, or the drive does not say what it has, nothing goes through in either direction until ratvisor has looked at the drive and the card again. It does that by itself.
- A VLAN with a trunk or the uplink in it can have no gateway of ratvisor's, and the other way round. Addresses there are for the network, or the machines, to give.

**What is kept apart, and what is not.**

- **A VLAN is one domain of trust.** ratvisor checks that a machine sends from its own card address, only in its own VLANs, and with the right
  tag. It does not check what machines in one VLAN tell each other: there is no DHCP snooping, no ARP inspection and no RA guard, so a machine
  there can pretend to have another's IP address, to be a DHCP server, or to be an IPv6 router. That does not get it through ratvisor's
  router. A machine whose trunk has several VLANs can pass on what it likes between them.
- **There is no spanning tree.** A bridge makes a loop if the VLANs also meet elsewhere, for example by a machine that bridges two of them and a cable that does so too. Nothing here
  notices. Frames for bridges themselves (01:80:c2:00:00:00 to :0f) are dropped, so a real switch does not see that ratvisor is one either.
- **Machine *N*'s card has the same address on every ratvisor**, 02:72:61:74:76:30 and *N* more. So two of them must not be bridged into the same
  VLAN, unless the machines there have different numbers. What comes from the wire with the address of one of its own machines is dropped.
- IPv6 passes between the machines of a VLAN and over the uplink as any other frame. ratvisor itself has IPv4 only on switches: no IPv6 gateway, routing or NAT there. Private machines have both, as before.

**Limits.** 8 switches, 16 gateways in all, 64 forwards, one uplink, one card for each machine. Frames are at most 1514 bytes, or 1518 with a tag. Two tags in one frame, and tags of other kinds than
0x8100, are dropped; the priority in a tag is not kept. Routing takes TCP, UDP and ping, in whole packets with a plain header, and
there are no rules for single ports or addresses. A forwarded port keeps to who spoke first: once a peer outside came in by a
port, its place in the table of connections stays its own until 120 s after its last packet. If all 16 places that a peer could have are held in this way, a new peer, or a machine's
own new connection that falls on the same places, is refused until one is free. So whoever can send to a forwarded port can have some new connections refused, for up to 120 s after stopping. An answer later than that may leave from another port, and is then lost.

**Proved** (`crates/rv_switch`, `crates/rv_net`, `crates/rv_nic`), of the code as it is written: every change leaves a graph that is in order, or changes nothing; a frame goes only
to machines at the same switch and in the same VLAN, to each at most once, and never back to its sender; its bytes are those that came, but for the tag; one
machine's packet is led to another VLAN only if both gateways route, and outside only if its gateway has NAT and the card is NAT's; and the card is given a machine's
frame only if the uplink has its VLAN and the way is open. **Not proved** but tested: what a machine reads in its virtio device, that the frame that ratvisor reads is the one that the machine wrote, what
the card does with its registers, the clock behind the 120 s, and that a frame that may pass does arrive.

`tools/net-switch.py OUT --local` runs the compiled switch code against made-up machines and a made-up card, and works out by itself who should get what. `tools/net-switch.py OUT --shell` and
`tools/net-uplink.py OUT --direct` type the commands above and look from inside Linux and from the other end of the cable. No interface of the computer is used, and no root. No real card and no real switch has been tried.

### Volumes that can be cloned at once

A machine's disk can be a volume, such as the root drive that `vm create` makes for it, in place of a partition. A volume is cloned without copying its content, so
`vm clone VM NEW` makes a second machine named `NEW` with a cloned disk of its own named `NEW` at once. `crates/rv_volumes` is the store, and
`crates/rv_area` puts it on a partition of an NVMe drive or a USB disk. [docs/VOLUMES.md](docs/VOLUMES.md) has the
commands, the format, and what is done and not. **What is said here of runs was in
QEMU, on files.** On real hardware `stor format`, `vm create` and `stor attach` (under their earlier flat spellings) were reported to work on a stick
(issue ratvisor#9), with a build in which a machine could not boot from such a volume;
the root drives that came after that have not run there.

A machine that `vm create` made with a root drive put Ubuntu there and ran from it, in QEMU on an NVMe drive and on a USB disk
([what it said](tools/observed/volumes-root.txt), `tools/volumes-root.py`). It was given another volume, of zeros, and
booted from that; and both drives had kept what was written to them. Of the disks that have anything but zeros, the small Ubuntu writes only those that it takes for a root drive, by their label and by a record of
the file system's own UUID, which it then checks, mounts and uses, and one that someone types that Ubuntu is to be put on
([when it writes](docs/VOLUMES.md#use)). A volume with the cloud image is that system's to write. Until then such a volume left the machine waiting for a root
device, as it was started like a disk with the cloud image, and a machine without a disk ran from memory only.

In QEMU (`tools/volumes-demo.py`, [what it said](tools/observed/volumes.txt)) a volume was made, written and
cloned; a write to the clone was not seen in the source; and after a reset both were as they had been, for
ratvisor and for `tools/volumes.py`, which reads the format by itself. With
[Ubuntu on a volume of 3.5 GiB](tools/observed/volumes-linux.txt), `vm clone` was answered after 104 ms while the machine
ran; the clone booted from its own disk beside the first, each kept what it wrote to itself, and `e2fsck` found
both file systems in order at the end. In that run, one `dd` in the clone read 1000 MiB of its volume at 435 MB/s
(`bs=1M iflag=direct`), and one wrote 100 MiB at 4.7 MB/s (`bs=1M conv=fsync`). The 1 MiB is `dd`'s block: ratvisor
takes at most 128 KiB in one request of a machine's disk, and it tells the machine of 30 parts of 4 KiB, so 120 KiB. Before
ratvisor kept writes to the area within what the drive states that it writes whole when its power goes, the same `dd`
wrote 98.7 MB/s. The reason is that QEMU's
drive states nothing, so each command writes one sector of 512 bytes and ratvisor waits for it
([the assumption](#what-is-trusted)). With a drive that states 128 KiB (`UNIT=256`,
[what it said](tools/observed/volumes-linux-unit.txt)) the same `dd` wrote 108 MB/s and read 733 MB/s, and `vm clone`
took 21 ms. Both were measured before commands were also kept within what the drive takes at once (MDTS); that change
made no difference that could be seen, on a computer that was busy with other work (3.2 MB/s before and 3.4 after). A drive that
writes 128 KiB whole but takes 8 KiB at once (`UNIT=256 MDTS=1`, [what it said](tools/observed/volumes-short.txt)) works too:
before that change its `stor format` failed. These are single
runs on one computer, on a file, and say nothing of a real drive. And with [a machine on a partition of the same drive](tools/observed/volumes-beside.txt)
(`tools/volumes-beside.py`), 12 copies of 200 MB that it made read back the same while the shell wrote, read and cloned
volumes.

All three also ran with the file as a USB disk (`USB=1`; [the commands](tools/observed/volumes-usb.txt),
[Ubuntu](tools/observed/volumes-usb-linux.txt), [beside a partition](tools/observed/volumes-usb-beside.txt)). The `dd` that
wrote 100 MiB did 101 MB/s, and the one that read 624 MB/s, one run each. With one sector for each write, as before issue 15, the first did 6.7.
`tools/usb-io.py` has QEMU [slow the disk down](tools/observed/usb-io.txt) to 400 writes a second and 10 MB/s, as a model of a cheap stick, and types
on a USB keyboard meanwhile, 8 keys a second. A machine then wrote 4 MiB at 13.2 MB/s where it had written before (which is over the limit as QEMU lets a
short burst pass), and at 5.6 MB/s to new places; [before](tools/observed/usb-io-before.txt) it was 0.21 and 0.10. While a machine wrote without a pause, 19 of 33 keys
were lost before in that run, as ratvisor waited for a whole request without a look at the keyboard, and now all are shown, within 20 ms. If each write takes a
quarter of a second, all are shown within 1 s. Two machines that read take turns, a request each, also while keys are typed or one is held.
A real stick was not measured.
`tools/volumes-usb.py` has [things go wrong](tools/observed/volumes-usb-fails.txt): the disk is unplugged and
plugged in again, fails a write and a read, does not answer for 35 s, and another disk with the same partition table, with volumes of
its own or without, is plugged in while a machine has a volume. That one was not used and not changed. Each time
the request failed and the next ones found the volumes of the first disk as they were, and all that the file has outside of the area stayed as
it was, byte for byte. `tools/volumes-odd.py` is itself [a USB disk that answers as none should](tools/observed/volumes-usb-odd.txt): each such
answer made the request fail, within 5 s if the answer was there, and what had been written before was still there. A write that failed so left its
sector as it was, or with all of the new text: three of the four odd answers to a write came from a disk that had
written it, and ratvisor cannot know that. When the answer
never came, ratvisor gave it up 30.0 s after the
command, though its data had come after 20 s. Fourteen more runs of it are of [a disk that loses what it was not told to
flush](tools/observed/volumes-usb-cache.txt) and [one that never says whether it
does](tools/observed/volumes-usb-silent.txt), or says it with [an empty page](tools/observed/volumes-usb-empty-page.txt),
[one of another form](tools/observed/volumes-usb-sub-page.txt), [half of
one](tools/observed/volumes-usb-cut-page.txt), [two that say different
things](tools/observed/volumes-usb-two-pages.txt),
[one and the start of another](tools/observed/volumes-usb-cut-tail.txt), or one and another [that the disk says did not
come](tools/observed/volumes-usb-hidden-page.txt) or [that it does not count](tools/observed/volumes-usb-shown-page.txt), of
[a first sector that does not come](tools/observed/volumes-usb-short.txt) and must not be taken for zeros, of [`stor format` that fails
twice](tools/observed/volumes-usb-twice.txt), of [two disks with the same table](tools/observed/volumes-usb-two.txt),
where the first does not say what it has, [or only when it is asked again](tools/observed/volumes-usb-two-once.txt), and
of [a disk behind two hubs](tools/observed/volumes-usb-hub.txt). If there is an area on NVMe too, [that one is
used](tools/observed/volumes-usb-both.txt).

It keeps up to 128 volumes of up to 16 GiB each in one area of a drive. The area is divided into
chunks of 256 KiB, at most 4 TiB of them, and each volume has a map that says for each of its own
chunks which of the area's holds it, or that nothing was written there yet, which reads as zeros. So
where a volume's data is has nothing to do with where it is in the volume. In sectors of 512 bytes:

| Sector | What |
|---|---|
| 0 | that the area holds volumes, and how many chunks it has |
| 64 + *v* | the record of volume *v*: that it is there, its size, and its name (words 2–3) |
| 1024 + 1024 *v* | its map, 512 KiB: a word for each of its chunks |
| 132096 + 512 *p* | chunk *p* of the area |

- **Clone.** `vm clone` copies the map and no data, and the two volumes then share their chunks. It writes
  about half a MiB and reads about one, however large or full the volume is. In QEMU it was answered after 104 ms with
  Ubuntu running, and `stor clone` after 175 ms while the computer was also busy with proofs; before
  that change these took 10 to 25 ms. It has not been timed on a real drive.
- **Copy on write.** `refs`, in memory, says how many places in the maps lead to each chunk. A write goes
  straight to a chunk that only one place leads to. For any other, `own` first takes a free chunk,
  copies the shared one or clears it, and changes the one word of the map; the shared chunk is not touched.
  Only then are the new words written, in place in the volume's own chunk.
- **Crashes.** There is no journal. `create`, `clone`, `delete` and `own` each prepare what nothing
  leads to yet, flush, write the one sector that makes the change, and flush again (`commit`). So a
  record or a map changes in one step, all or nothing. The words that a `write` brings do not: they are
  written after that step, or without one, and a crash can leave some of their sectors and not others.
  The counts are not on the drive: `load` counts them again from the maps, which it checks first.

The crate knows the drive only by a trait, `Store`: read, write and flush sectors. Its contract says
what a crash may leave: each sector as it was at any time since the last flush, each on its own. After a
request that failed, the area holds something that a crash could have left, and no more is known of it.
The contract keeps the whole history of what could be found, before each flush too, and how many requests
have failed; each request adds exactly its own part (`Wrote`, `Flushed`, `Broke`).

What a function's `ensures` says, it says of a call that returns. For a crash that is not enough: a call that
damages the area and then never returns keeps any such contract. So `Store` has a `promise`, any property of
what a crash may leave, and each `write` *requires*, before it starts, that all that a crash can leave from
then on has it (`MayWrite`). Each function requires of the promise only that it allows what its own request
may leave, and is proved for every promise. So the promise can be taken to be just that, and then no write
that the code ever makes, in a call that returns or not, can leave anything else.

Proved, for every drive that keeps that contract:
- what `read` gives is what the volume holds: zeros after `create`, what the original holds after `clone`,
  and after `write` the new words where they were asked for, with all else as it was;
- `write`, `create`, `clone` and `delete` change no other volume, whatever chunks it shares (`Others`). So
  after a clone, no write to either volume is seen in the other;
- a chunk is only written in place if exactly one place in all maps leads to it (`overwrite`'s `requires`);
- every sector read or written is in the area, and a request that goes past the volume's end, or on into
  another chunk, is `Refused` with nothing changed, or `Failed` if the drive fails a request before that is
  found out. Every volume is then as it was, but for data that had not been flushed, which any failure can
  lose. Nothing panics;
- `load` accepts an area only if its records and maps are such as the code writes: no size over the most,
  and no map that leads out of the area;
- `Done` means that the request was valid: a `clone` that is `Done` had two different volumes in range,
  the first there and the second not, and now both are;
- each other answer has its reason. `Refused`: the request is not valid, or the area is not one that the
  code wrote, or `refs` does not fit it. `Full`: a valid `write` needs a chunk and none is free; no other
  request answers it. `Failed`: the drive failed a request. After the first two the area holds what it did;
- `Failed` is the answer if and only if the drive failed a request in that very call, and then it failed
  exactly one (`failed` in `specs.Disk` counts them). In a call where it failed none, the answer is `Refused`
  if and only if the request is not valid. In one where it did, a request that is not valid can be `Failed`
  too (`proofs/Outcomes.antt`, for each function but `keep`, which refuses nothing);
- whether the power fails at any point of a request, in the middle of a write to the drive too, or the
  drive fails one: what is then on the drive can be loaded and has every volume but the one at hand, as it
  was up to what was not flushed. For a crash this holds after any number of the call's requests to the
  drive, whether or not the call would ever have returned (`every_moment` in `proofs/Histories.antt`;
  `Cut` and `found_cut` in `proofs/Requests.antt`);
- of the volume at hand, `create`, `clone` and `delete` leave all of the change or nothing of it. A
  `write` can be found partly done, by whole sectors, also one that got the volume a new chunk;
- a clone that is there after a crash or a failure in `clone` is the same as the volume it was made of, sector
  by sector, and both are what that volume was when the clone was asked for, also where some of that had not been
  flushed (`cloned_alike` and `clone_settled` in `proofs/Reload.antt`);
- so it stays through the `load` after that, even if it fails or is cut off itself, any number of times
  (`settled`, `write_settled` and `clone_settled` in `proofs/Reload.antt`, from the contracts alone). If all
  was flushed before the request, every other volume then holds exactly what it did. A `load` with as many
  counts as the area has chunks is not `Refused` there (`load_not_refused`);
- `format` itself changes only the first 192 sectors of the area, where the records are, also if a crash or a
  failure cuts it off. The other sectors are then as they were, but for data that had not been flushed before:
  like any crash or failure, this one can lose that. Any of the volumes that were there may be lost;
- the contract of `Store` does not contradict itself: `proofs/Model.antt` has a model of a drive, with the
  whole history, that keeps all of it, for each of the four requests, each answer, and whatever a failure
  loses; and an area with no volumes in it to start from. **It is a model in the logic and not code.**

`rv_area` implements the trait, twice: `Area` for the volumes, whose promise is that whatever a crash leaves is what the
request at hand may leave (`Meant`), and `Blank` for `format`, which refuses any write past the first 192 sectors. The
history is a ghost: `Medium`, a token of which there is one. It has the request too: before `make`, `copy`, `remove` and
`store` go to the store, they say what is asked, with the area as it is then (`area_means`), and no request to the drive changes
that. So each write that the drive gets, also in a call that never returns, leaves every other volume as it was, up to what
was not flushed, and as many chunks as there were (`meant_cut` in `rv_volumes`' `proofs/Reload.antt`). Proved of it, besides `Store`'s contract:
- the area's commands are for its own partition and use the buffer of a slot that no machine's request gets. What was
  read is handed over only if commands that were given since that very request began, and that the drive said went well,
  are for each of its sectors, with that sector's place in the buffer (`Moved`, `Only`). A write and a flush are over by the same rule
  (`Did`, `Settled`). What the drive said of an earlier command is no evidence for a later one: each command has a number, and
  an answer counts for the one that the drive has in that slot (`Traffic` in `rv_nvme`);
- no command writes more sectors of the area than the drive says it writes whole or not at all when its power
  goes (`Unit`), or one if it does not say; and a flush has zeros in all fields that it does not use (`Proper`);
- the volumes stay `Sound` through every request: while they can be used, the area is one that the store
  accepts, and the counts in memory are right. After `Failed` they cannot be used until `open` has loaded them again;
- `stor format` without `anyway` is `Done` only if all of the sectors that it writes held zeros;
- that there are no volumes (`open`), or that `stor format` finds the partition not empty, is said only if the drive did not fail
  a request in that call. So a drive that could not be read is never told as one to format;
- no two machines have the same volume (`Alone`), and a volume that a machine has is not deleted. It is there, and
  is there in all that a crash or a failure can leave (`Attached`), also while the volumes cannot be used. That is of one area. On
  a USB disk it rests on ratvisor's check that a disk that is plugged in is the one that was there before, which is not
  proved ([below](#what-is-trusted));
- if a machine's request is said to have gone well (`serve`), it was within the machine's volume, and: after a write
  the volume holds, from that sector on, the words that were in ratvisor's own memory (`work.words`) when `serve` was
  called, all else is what it was, and so is every other volume (so a write that only reads does not
  count, `written_unchanged`); a read got the words that the volume holds; and after a flush a crash finds only what the area
  holds now;
- whether it went well or not, a crash or a failure at any point of it leaves every other volume, and of this one all but the
  sectors that were to be written: each of them is what it was, up to what was not flushed, or what it was to be (`Serving`). This
  is for a request that finds the volumes usable; if they have to be loaded again first, only the other theorems speak.

The partition may be on a USB disk (`stick_part` in `rv_usb`). The same is proved of it there, as the commands are written
down in the same record (`Traffic`), under the same requirements but one: in the area, and part of the request under way. A write may be of more than one sector (up to
64 KiB), though a USB disk does not say what it writes whole when its power goes; [what that trusts](#what-is-trusted) is said below. Besides:
- what the disk is given for a command is what the record has: SYNCHRONIZE CACHE for a flush, or READ or WRITE of just those
  sectors, with the command's own number, and an entry for the controller of just as many bytes, the right way, at the address
  that the record has. The entry for the data is not where that for the command is (`Carried`);
- a command counts as done only if the controller said of the data's entry, and of that for the answer, that all of
  it was moved; the answer has its mark and the number of that very command; and the disk says in it that nothing is
  left and that it went well (`Went`). An answer to another command counts for nothing;
- what counts as said by the controller of an entry is in an event of its ring that is of the right kind (a transfer, or a command to the
  controller), and names the errand's device and the place of that entry (`Names`, `Told`). When an entry is
  put in a ring, none of those that the errand has written down is at the same place (`Fresh`). It has five kinds of them and keeps the last of
  each (`Set`), so this does not say that a place is another than that of an earlier try that was replaced;
- a flush that the disk refused counts as done only if the disk, asked for the reason with a command of its own that went well in the same
  sense, says that it does not know the command (`Unknown`): a reason for this command (0x70) that is long enough to have a code, with
  the class 5 and the code 0x20 and 0, and nothing left of the flush itself (`NoSuch`). "Not allowed", which is 0x20 and 2, is
  a failure. See [what is trusted](#what-is-trusted) for that;
- after any other failure, or if it is not done 30 s after it was given, the area's slot is free again only if the controller said that
  both of the disk's ends for data do nothing any more (`Halted`), was told to let go of the disk only after that, and said that
  it did (`Voided`). The two are ends of that very disk for the controller too: of the kind bulk, one inward and one
  outward, with different numbers (`Bulk`), looked up in
  what the controller keeps of the disk before each command. That an end is at rest is said of the end, not of the command
  that asked for it: one token for the disk's two ends (`Ends`) counts how often each was told to go on, for all commands
  of the area alike, and what was heard of an end's rest counts only as long as that number is what it was when the
  controller was told to stop it (`Rests`). The code of a command for the area has that one token and cannot make another,
  nor does it have the one for the other way to tell an end to go on, which is for the machines' requests (`Bells`).
  This is about ends that ratvisor tells to go on by these primitives, and not about what the controller does by itself or
  after other commands ([what is trusted](#what-is-trusted)). Both words of each command that stops an end are as they have
  to be, but for one bit: the first is 0, or, for the one that says where an end goes on, a place in that very end's ring
  and a mark (`GoesOn`). **That it is the mark that is due there is not proved**, as what the rings hold is not part of the
  machine's state. Else ratvisor stops the whole controller, and no command for the area is given any more;
- a disk is taken for one that does not keep what is written for a while only if its answer to MODE SENSE has just as many bytes
  as it says, both by what the controller says that it moved and with what the disk says is missing taken off, and they
  are its head, one block descriptor or none, and one page, whole, with nothing after it: the one on
  caching, in the form in which the bit that is looked at means that (`Caching`). So no other page can say something
  else. That is of the function that reads the answer (`caches`), not of the memory that the answer is in, nor of the two
  numbers of bytes that it is given (`came`, `got`).

Not proved of it: that the entries go to free places of the rings (only that they are in the rings that they are for,
and not where one is that the errand
has written down now, the last of each kind); that events are taken from their ring in turn, which the primitives do;
that the disk that is plugged in is the one that was there
before, or at first the one that the firmware found (`area_same`, `ports_of`), and that the name of a failed `stor
format` is kept (`area_known`); that a disk is not believed when it does not know
how to flush, unless it says that it does not keep what is written for a while (`KEEPS`, `KEPT`); how long anything
takes; that a disk's ends are at rest when it is let go of for another
reason than a failed command of the area, such as that it was unplugged (`forget`: the code asks each end that was ever
set up, takes only a command that the controller did well as an answer, and else gives the controller up); that a
controller that was given up gets nothing more, neither an entry nor a doorbell (`push` and `tell` look, and so does
what gives the disks their requests),
nor a write to another register, but for what tells it to stop (`set` looks), is
reset only if it says that it stopped (`halt`), and that the buffers of the machines' requests that its disks had then are not
used again until it says so (`LOOSE`); that all of a sector came before it is said which disk it is (`read_whole`); that
the area's disk is asked only when no machine's
request is under way there (`quiet`), and that a disk that went away and
came back is looked at anew before it is used (`LEFT_US`); and all that finds the disk: the ports, hubs, and the
partition table that is read again whenever the disk is plugged in.

Not proved of it, on either kind of drive: that the words in ratvisor's memory are those of the machine's request (`take_in`, before
`serve`, and `to_buffer` copy them from and to the buffer that is shared with the drives), and that the machine is told of
its result. The shared buffers and the machines' memory are not part of the machine's state in the proofs.

Of the commands as they are typed (`obey` in `rv_shell`, and `volume_command` for those that start with `stor`):
- `vm clone VM NEW` is told as done only if the resolved machine `VM` was there with a volume that was there, and there is a new machine
  named `NEW` with as much memory and as many processors, which has a volume named `NEW` at the lowest free slot (`LowestFree`) that no machine had, and that has the same
  content. Machine `VM` keeps its name, `VM` and all others have the volume that they had, and every other volume is what it was (`Cloned`);
- if it is not told as done, the table has the machines and names that it had (`Undone`), and each has the volume of the same number (`Clones`), and the volumes' image is unchanged unless the drive actually failed a request (`UnchangedOrFailed`). Every volume that was there remains present (`Holds`, lifted into `obey::clones`; flushed contents are preserved at the `rv_volumes` layer via `Survives`/`Recovers`). A new volume can be left over
  if the drive failed just then: whether the drive still wrote the record is not known. No machine has it, `vm clone` says that it may
  be there, and `stor list` and `stor delete` show and remove it;
- `vm create NAME MIB VCPUS [DISKMIB]`, with a size for the disk or without, is told as done only if there is a new machine with the typed valid unused name `NAME`, size and processors at a
  number that was free; if it is told as anything else, the table has the machines and names that it had (`Undone`), and failure (`told == FAILED`) is allowed only when `NAME` is valid and unused and `MIB` is in range (`Creates`);
- `vm start VM`, for a resolved machine that has a volume, is told as done only if the first sector of that volume, the one that the machine had
  when the line was typed, was read as the area holds it (`Probed`). What `vm start` makes of it, the choice between the cloud image and the small Ubuntu, is not proved;
- `vm create NAME MIB VCPUS DISKMIB`, with a `DISKMIB` that is not 0, is told as done only if there is a new machine named `NAME` of that size and with those
  processors, which has a volume named `NAME` at the lowest free slot (`LowestFree`), that no machine had, of just that many MiB, all zeros. Every other machine has the
  volume that it had, and every other volume is what it was (`Rooted`). Without `DISKMIB` it is either that, with 8192 MiB, or no
  machine has another volume than before; when it is which is not said, as it depends on the partitions. If `vm create` is not told as
  done, each machine has the volume of the number that it had (`CreatesDisk`);
- `vm delete VM` never writes to storage (`Unwritten`), leaves every volume intact (`Holds`) and unchanged whenever usable, clears the deleted machine's disk attachment and port forwards (`NoWay`), and leaves every other machine's name and disk attachment unchanged (`delete_keeps`);
- `stor format` is told as done only if no machine had a volume and there is no volume now, and only if all that it wrote
  over were zeros or the line said `anyway` and nothing after it (`Formatted`);
- `stor list` and `stor info VOL` when told as done leave storage usable and the volumes' image unchanged, and `stor info VOL` binds the reported slot, size and name (`shell.info`, passed directly to `say_volume`) to the resolved existing volume (`VolumeListed`, `VolumeInfo`); `stor create NAME MIB` and `stor clone VOL NEW` allocate the lowest free volume slot (`LowestFree`) with the typed valid name; `stor delete VOL` removes only the resolved unattached volume; `stor attach VOL VM` and `stor detach VM` require the resolved machine to be stopped, update only that machine's attachment, and preserve storage (`UnchangedOrFailed` on attach, unchanged image on detach); `stor write VOL SECTOR TEXT` proves `Valid` and `Written` for the resolved volume, typed sector and packed payload (preserving the volume's name and all other volumes/sectors); and `stor read VOL SECTOR` proves `Valid`, usable storage, unchanged image, and that the read buffer matches the volume's sector (`VolumeCommands`). Any refused `stor` command leaves the volumes' image and attachments unchanged, and any non-`DONE` `stor` command satisfies `UnchangedOrFailed`.

That is what the theorem of the typed line covers of the volumes: `vm create`, `vm clone`, `vm delete`, `vm start` (`Probed`), and `stor` (`format`, `list`, `info`, `create`,
`clone`, `delete`, `attach`, `detach`, `write`, `read` in `VolumeCommands`, plus refusal/failure preservation). Not proved: what text is printed to the screen (including `stor list` and `stor info` formatting and owner strings), that a command which could succeed does not fail, which system
`vm start` has a machine begin with, for which it reads the volume's table of partitions and the start of the first one, or what that system does with a disk of zeros:
that is a script in the guest (`guest/root`), and `tools/volumes-root.py` tries it.

The proof is of the volumes as the area's contracts give them, so it rests on the same trust.

That a run of the code is a chain of requests, each made as the contract requires, is what Rattle checks at
each call; `proofs/Requests.antt` starts from there. It is not stated as a theorem about the machine code.

Assumed: that a drive does what `Store` says, above all that it writes a sector whole or not at all when its power goes
([how ratvisor sees to that](#what-is-trusted)), that
what was flushed stays, that a write or a flush that failed leaves only what a crash could, and that a crash
in the middle of a read or a flush leaves only what one just before it could; that one caller at a time
uses the area, with the same `refs`; that after `Failed` the area is loaded again before it is used.

Not proved: that a request ends, and how long it takes.

Not done: volumes on disks that the firmware drives (SATA); a tested run on a real drive or stick, where only what issue 9 reports has run; attachments that outlive a reset; speed. Every
request reads the volume's record and a sector of its map again, the shell's processor waits for the drive in each, writes go
one command at a time and on many NVMe drives one sector at a time,
a free chunk is looked for from the first on, and the first write to a shared chunk copies 256 KiB. The table
in [docs/VOLUMES.md](docs/VOLUMES.md#what-belongs-to-this) has all of it, with the reasons.

## Layout

| Path | What |
|---|---|
| `tools/efi/panel.c` | for `tools/test-screen.py` only: tells ratvisor what a panel is, as a real machine's firmware does |
| `boot/` | the assembly layer: UEFI stub, entry, hardware primitives, VM entry and exit (trusted) |
| `crates/rv_hw` | the hardware token `Hw`, the primitives' contracts, shared types and constants |
| `crates/rv_screen` | one console row per `rv_serial` line (cut at the screen width, not wrapped) on the frame buffer, with the processors' latest steps |
| `crates/rv_serial` | serial port output, each whole CRLF-terminated line also shown on one row by `rv_screen` |
| `crates/rv_tables` | the VMXON and VMCS regions, the MSR bitmap and the EPT, of the firmware's guest and of virtual machines |
| `crates/rv_setup` | checking the processor and the firmware's state, VMXON, filling the VMCS |
| `crates/rv_microcode` | which update of a microcode file a processor is to load, and what is said of it ([docs/MICROCODE.md](docs/MICROCODE.md)) |
| `crates/rv_exit` | the exit handlers |
| `crates/rv_usb` | the driver of a USB controller (xHCI), with its hubs, disks and keyboards |
| `crates/rv_volumes` | a store of volumes that can be cloned at once, with copy on write |
| `crates/rv_area` | that store on a partition of an NVMe drive or a USB disk, and which machine has which volume |
| `crates/rv_vm` | virtual machines: Linux put in their memory, the loop that runs them, their turns, local APICs, serial ports, disks and network cards, starting and stopping |
| `crates/rv_state` | what a saved machine consists of, and its form on a drive |
| `crates/rv_switch` | the switches, ports, gateways and the uplink as one graph: what may be changed, and where a frame goes |
| `crates/rv_nic` | the driver of the Intel network cards, for NAT or for a bridge |
| `crates/rv_net` | the virtual machines' network: DHCP, ARP, the address that they share, and the frames of the switches and the uplink |
| `crates/rv_term` | the terminal that shows a virtual machine's console |
| `crates/rv_shell` | the shell: its commands, and the table of virtual machines with their memory |
| `crates/ratvisor` | `rv_main` and the loop that runs the guest |
| `crates/*/specs`, `crates/*/proofs` | each crate's spec definitions; the tactic that proves its goals, with its loop invariants and hand-written proofs where it needs them |
| `logic/rv` | `Rv`: what the contracts say, in plain arithmetic (machine state, VMCS fields, EPT) |
| `logic/model` | `RvModel`: what that means in the x86 model |
| `firmware/` | the UEFI firmware that machines can start with: what is added to EDK2, and how it is made. It runs in the machine, as a guest does |
| `guest/` | the first program, what puts the system on a root drive, and settings of the system that virtual machines run (`tools/make-guest.sh`) |
| `tools/` | build, prove, check, mutate, run, demo and observe scripts, and those of "Get started" |
| `docs/` | the pictures above |
| `tools/observed/` | what ratvisor read and chose on the test machine: the MSRs and CPUID leaves that it read, and its layout, launch and config records, which `tools/observe.sh` reads back from memory (it does not read the MSRs or CPUID). `RvModel`'s concrete machine restates them |
| `tools/guest/` | what the demo runs in the guest (evidence, processors, NUMA nodes, trespass, reboot, `init-udelay.sh`), its cloud-init seed, and the login driver (`login_driver.py`), which runs on the host |

## Build and run

Needs:
- an Intel processor with VMX (the TRUE capability MSRs, unrestricted guest, the controls that
  save and load EFER and PAT, EPT with a four-level walk, write-back tables, 2 MiB and 1 GiB
  pages and INVEPT of all contexts, and the HLT and wait-for-SIPI activity states), XSAVE with at
  most 16 KiB of state, AVX, AVX2, BMI1 and BMI2. `tools/run-qemu.sh` passes the host's through
  with `-cpu host`; of QEMU's named processor models, few have the wait-for-SIPI state;
- UEFI firmware that reports every logical processor through `EFI_MP_SERVICES`, at most 512 and
  none disabled, and starts them for the stub without waiting (OVMF does); that has not locked
  VMX off; and that lets the stub reserve 0x10000000 up (4 MiB for up to 4 processors, 6 MiB for 8, 10 MiB for 16) and keeps
  every local APIC in xAPIC mode;
- the Rattle toolchain in `~/.rattle`;
- the Rattle sources in `upstream/rattle`, at the commit the toolchain was built from
  (`~/.rattle/UPSTREAM_COMMIT`, 3237c1496bb7566637d2bacf51c67d8c984d4e56). The proofs are about
  the x86 model at that commit, and `tools/logic.sh` refuses another one unless `X86_ANY` is set
  (`tools/check-all.sh` clears it);
- the standalone AnTT checker, built with `cd upstream/rattle/antt && cargo build --release -p
  antt -p antt-core` (Rust nightly-2026-08-15, as its `rust-toolchain.toml` pins);
- gcc and binutils, python3 (the build's `tools/mkflat.py`, the demo's login driver, the mutation
  scripts), bc (the proving scripts), and flock (the mutation trials);
- QEMU with KVM and nested VMX, and OVMF: `OVMF_CODE.4m.fd` and `OVMF_VARS.4m.fd` in
  `/usr/share/edk2-ovmf/x64`, or in the folder that `OVMF` names;
- for the demo: `qemu-img`, `xorriso`, and the Ubuntu 24.04 cloud image
  `noble-server-cloudimg-amd64.img` in `images/ubuntu/`, or named by `UBUNTU_IMAGE`.

Commands:

    tools/build.sh                      # build/ratvisor.efi, ratvisor-shell.efi (compiles only; checks no proofs)
    tools/shell.sh RUN_DIR [DISK]       # the shell under QEMU/KVM, on this terminal
    tools/shell-demo.py RUN_DIR         # serial-shell regression run in QEMU/KVM (writes RUN_DIR/shell-demo.txt)
    tools/vm-clone.py OUT               # clones of running machines in QEMU/KVM, with both looked at from inside and on the wire
    tools/vm-suspend.py OUT             # machines that are saved, resumed and restored, with QEMU started anew in between, or killed
    tools/vm-reboot.py OUT              # reboot, shutdown and poweroff typed in machines, and which of them start again
    tools/vm-iso.py OUT ISO             # Ubuntu's installer from its ISO image, and the system that it installs (needs images/shell/uefi)
    tools/test-screen.py [RUN_DIR]      # framebuffer regression check in QEMU/KVM via QMP screendump
    tools/test-volumes.py               # host-side tests for tools/volumes.py (names, import, check, read)
    tools/test-regress.sh               # the compiled code as an ordinary program: a ring reset in the middle of a request,
                                        # also by a second processor, and a deleted machine's connections (after tools/build.sh; needs no KVM)
    tools/test-microcode.py --local     # which microcode update is chosen, on made-up files (after tools/build.sh; needs no KVM);
                                        # with OUT --qemu and OUT --model it boots with such files (docs/MICROCODE.md)
    tools/run-qemu.sh RUN_DIR           # boot it under QEMU/KVM + OVMF
    tools/demo.sh RUN_DIR               # boot the Ubuntu cloud image under it, log in, run a script
    tools/check-all.sh                  # check every proof again, with no cache (not the mutants
                                        # or the runs)

`tools/shell-demo.py` drives `ratvisor-shell.efi` over a serial socket inside a unique per-run
temporary working directory under `RUN_DIR` (cleaned up on exit, including failures; with guest
images and a scratch NVMe volume disk by default; `--no-disk` omits it, and `--disk PATH` mounts a
disposable QCOW2 overlay or raw copy inside the working directory so the supplied image is never
modified or unlinked), checks shell commands, raw line-editing keys and negative cases, and stages
the run transcript via a unique temp file before publishing to `RUN_DIR/shell-demo.txt`. It
atomically updates [tools/observed/shell-demo.txt](tools/observed/shell-demo.txt) only on a full
passing run (or when `--update-observed` is passed and all checks pass); partial (`--only`,
`--no-disk`, etc.) and failing runs leave the observed file untouched, and preflight rejects
canonical-path or hard-link aliases between protected inputs/observed transcripts and writable
destinations upfront. Asynchronous background VM `watch` notices that arrive between commands are
dropped from the transcript; `RUN_DIR/serial.log` keeps the full serial stream.

`tools/test-screen.py` boots `ratvisor-shell.efi` under QEMU/KVM in 21 display setups, three at a
time, and reads the picture back (QMP `screendump`), decoding every cell with `rv_screen`'s own 8×16
font and `look` geometry. It checks the mode that the loader chose in each: among them the mini PC's,
firmware in 800×600 with a 4K panel. In four of them it also checks that every row of `help`, of
usage lines and of `stor create`/`stor clone` refusals is whole and aligned with the prompt and cursor
below, and that Ctrl-L brings back the same picture after the display's mode was lost; and in all
with a panel, that `system boot` leaves the firmware's own mode. QEMU's firmware publishes no
EDID, so a small UEFI program (`tools/efi/panel.c`) does. In thirteen of the setups that program also gives a
damaged EDID, or stands in for a firmware whose `SetMode` goes wrong: it refuses the best mode, sets
another, or reports a frame buffer that is too small, wraps around or has rows shorter than their pixels,
for which the loader has to go back to the firmware's mode; it refuses that as well, and may no longer say
what the mode is, after which only the serial port is used; or it fails when Ctrl-L wants the mode back,
after which nothing at all may be drawn until another Ctrl-L works. It needs `gcc` and a binutils `ld` with
`i386pep`.

`run-qemu.sh` and `demo.sh` take the number of processors from `SMP` (1 by default) and the
memory in MiB from `MEM` (2048). `demo.sh` passes the options in `QEMU_ARGS` on to QEMU
(`run-qemu.sh` takes them after `--` instead), such as the NUMA nodes that
`tools/numa-args.sh NODES PROCESSORS MEMORY` prints; `BARE=1` leaves ratvisor out, to compare;
`REBOOT=1` lets the guest reset the machine. For example:

    SMP=8 tools/demo.sh build/runs/smp tools/guest/smp.sh
    SMP=8 MEM=2048 QEMU_ARGS="$(tools/numa-args.sh 2 8 2048)" tools/demo.sh build/runs/numa tools/guest/numa.sh

### On a real machine

`tools/usb-image.sh` makes the image of a USB stick to try it, from `build/ratvisor.efi` and the
Ubuntu cloud image; it mounts the image's partitions with sudo:

    tools/build.sh
    tools/usb-image.sh build/usb.img
    sudo dd if=build/usb.img of=/dev/sdX bs=4M conv=fsync oflag=direct   # erases all of /dev/sdX

With `MICROCODE=FILE` before the second command, Intel's microcode update in FILE goes onto the stick as well
([docs/MICROCODE.md](docs/MICROCODE.md)). The image (3.5 GiB; Ubuntu grows its root partition to fill the stick at its first boot) is the
cloud image with these changes:
- `\EFI\ratvisor\ratvisor.efi` on its ESP, and a GRUB menu (`\EFI\ubuntu\grub.cfg`) whose first
  entry finds Ubuntu's `/boot`, has GRUB start the hypervisor, and then boots Ubuntu. The
  hypervisor returns once the firmware, and GRUB with it, runs as its guest; GRUB says so and
  loads Linux, which runs as its guest too. The other entries boot Linux on one processor under
  ratvisor (`nosmp`), Ubuntu without ratvisor, and the firmware's settings;
- GRUB next to shim in `\EFI\BOOT`, and shim's fallback loader moved out of it, so that booting
  the stick writes no boot entry into the machine's firmware;
- a cloud-init seed: user `ubuntu`, password `ubuntu`, on the console only (SSH takes no
  passwords); a line at each login that says whether Ubuntu runs under ratvisor (CPUID leaf
  0x40000000); the guest scripts as `ratvisor-evidence`, `ratvisor-smp` and `ratvisor-numa`; and
  no automatic upgrades, since a new shim or GRUB would rewrite the menu.

The machine needs an Intel processor with AVX2 (4th-generation Core, Haswell, or later; some
Pentium and Celeron models lack it), VT-x turned on in the firmware's settings, and Secure Boot
off: ratvisor is not signed, and with Secure Boot on GRUB refuses to start it. Boot the stick from
the firmware's boot menu, in UEFI mode. When the hypervisor's program returns, Ubuntu's GRUB
prints `Application failed, r = 14` and `error: image not loaded.` and goes on: the program
returns EFI_NOT_FOUND (14) whether or not the hypervisor started, so that a firmware boot manager
would try its next boot option. On the screen Ubuntu prints its login prompt before cloud-init's
last messages, so a screen that stops after them waits for a login: press Enter. The hypervisor's
messages go to the serial port (COM1), and also to the screen: the stub's through the firmware's
console (`ratvisor: starting the hypervisor on every processor` is its last line), and those of
the hypervisor itself on the whole of the screen (`crates/rv_screen`), in
the font of Darwin's console: a title, the processors, and a console that scrolls. If it stops the machine, its last lines say why: the stop code (`stopped
the machine, code`, or `a fault in the host, vector`) and the processor's APIC ID, after what the
code that stopped had to say. Above the console each processor has a cell of its own, with its latest step through `rv_main` (`cpu 03  entering the guest`) or the last
thing it said, which it draws without the lock that keeps the log lines apart, so that a stuck
processor cannot hide the others'. Once Linux has a screen driver of its own, that screen may
no longer be the one shown.

Under QEMU/KVM the image boots as a USB disk on an xHCI controller, with OVMF and fresh firmware
variables, and the first three entries do what they say (the firmware-settings entry was not
tried). The first starts ratvisor on the 4 processors and boots Ubuntu under it: the login line
says so, and `ratvisor-evidence` and `ratvisor-smp` pass. The second also starts ratvisor on the
4 processors, with Linux on one: the login line says so, and `ratvisor-evidence` shows ratvisor
(`ratvisor-smp` was not run there). The third boots Ubuntu without ratvisor,
which sees KVM's leaf 0x40000000. cloud-init reports no error, and the firmware has no boot
entry but its own and the one OVMF makes for the disk.

Until the EPT took its memory types from the MTRRs, it failed on the real machine below: the EPT
mapped all memory as write-back, and the firmware's device memory, uncacheable only through the
MTRRs, became cacheable the moment ratvisor started. ratvisor does not work on firmware that
leaves the local APICs in x2APIC mode (see "Limits").

The stick has been tried on two machines:
- an Intel Celeron N5095 (Jasper Lake), which has no AVX, AVX2, BMI1 or BMI2. The hypervisor
  refused it, as above, and Ubuntu booted without it (the login line said so). Rattle compiles
  only for x86-64-v3 processors (`--processor` offers no lower level, and its compiler's proof
  assumes one), so ratvisor cannot run on such a processor;
- a mini PC with an Intel Core i5-13420H, the machine of the runs below, whose firmware leaves the
  local APICs in xAPIC mode and makes device memory uncacheable through its MTRRs (0x4C000000 to
  4 GiB, and from 64 GiB up). After GRUB started the hypervisor the screen went black, GRUB
  printed nothing more, and Ubuntu never started (its journal on the stick has no such boot).
  Where the hypervisor refuses, GRUB goes on as it did on the Celeron, so it most likely
  started and the firmware then ran with its device memory cacheable, as described above. With
  no serial port, nothing showed this for certain: that test used a stick from before the stub
  printed to the screen. Later sticks showed each processor's progress on the screen: every
  processor entered the guest, and then the whole machine froze. An unproved test build that
  made the 3rd, 4th and 64th-and-up gigabytes uncacheable got through GRUB and into Linux's EFI
  stub before it stopped, which matched the MTRRs' device memory, part of which (0x4C000000 to
  2 GiB) that build still left write-back. The EPT now takes all of its types from the MTRRs.
  The first rules for that took each uncacheable range smaller than 1 GiB as a part of every
  1 GiB page, so all the memory above 4 GiB was uncacheable, and Linux ran hundreds of times too
  slowly: it looked frozen, and was still unpacking its initramfs after ten minutes. The code did
  what the rules said, so the proofs passed. `Rv.Mtrr` now has this machine's MTRRs as checked
  examples, which the old rules fail. The corrected build boots Ubuntu to a login on that machine,
  and `ratvisor-evidence` shows ratvisor under it. In that first boot 11 of the 12 processors
  started, and Linux took 71 s to reach its initramfs, about a minute of it spent on its messages
  to a serial port at 9600 baud, which the stick's entries asked for. The entries now have no
  serial console, and the delay for starting processors (see "What it does"). With them that
  machine's user reports a much faster boot, 12 processors, and every processor that
  `ratvisor-smp` takes offline coming back. It has one NUMA node, so NUMA has been tried only in
  QEMU.
  For finding where a guest is, `SHOW_EXITS` in `crates/rv_exit` (off in every build) has each
  exit redraw its processor's row with the exit's reason, the guest's instruction pointer, RAX
  and RCX, and a count; both settings are proved.

## What is proved

Sections 1 and 2 are proofs, each checked by a machine. `tools/check-all.sh` checks both again
with no cache. It builds on the Rattle toolchain's prebuilt logic libraries and its proved
standard library (`core`), which it takes as already checked. Sections 3 and 4 are tests
(`tools/mutants.sh`, `tools/demo.sh`), and `check-all.sh` runs neither.

### 1. The code meets its contracts

Every function with a body in the nineteen crates meets its contract and cannot panic
(`#![never_panics]`). As for all Rattle code, no contract rules out running out of stack at any
call, which traps instead of returning.

A contract is a `requires` and an `ensures`, written in AnTT over the spec library `Rv` and each
crate's `specs/Lib.antt` (for example `goes_on`, `Enterable`, `feature_control_after`).

The contracts of the 169 assembly primitives (the `unsafe extern "C"` blocks: 107 in rv_hw, 17 in rv_nvme, 14 in rv_area
and 31 in rv_usb) are assumed, not
proved. One of them is `hw_vmenter`'s `Exited`, on which `Resumable` after every exit rests. So
is `rv_main`'s own `requires` (VMX off, the layout's pages are the machine's, the processors
have not yet been asked to agree, and no processor holds a virtual machine), which the assembly layer's one call on each processor must
meet. See "What is trusted".

Rattle's proving steps check each crate, in order:
- `contracts` checks the specs;
- `theorem` proves that each function's code meets the crate's own contracts, with the
  hand-written proofs in `proofs/`;
- `typing` type-checks the theorem's code against the contracts of the crates below.

The guarantee is partial correctness: a function that returns meets its `ensures`. The loop that
runs the guest returns only when the guest cannot go on, but that comes from its code, not from
any contract (see "What the proofs do not promise").

What the contracts say, in brief:

- **VMX instructions.** None runs unless its `requires` holds:
  - VMXON only on a machine that `VmxonReady` describes;
  - VMWRITE only of an even field encoding, with a value that fits the field and access rights
    that the processor keeps whole;
  - the first VMLAUNCH only from a machine where `Launchable` holds, and every VMRESUME only
    where `Resumable` holds. Both use the same configuration, layout and firmware state (`run`'s
    loop invariant, `crates/ratvisor/proofs`).
- **`Launchable`** (`logic/rv/Rv/Launch.antt`):
  - VMX is on;
  - the processor takes every control value written, by its capability MSRs: the TRUE ones for
    the pin, primary, exit and entry controls, and IA32_VMX_PROCBASED_CTLS2 for the secondary
    controls;
  - the secondary controls have EPT and unrestricted guest, and nothing ratvisor does not know;
  - EPT has a four-level walk, write-back tables, 2 MiB and 1 GiB pages, and INVEPT for every
    context;
  - the host's CR0, CR4, EFER and PAT are allowed:
    - no five-level paging, CET, PKS, user interrupts, or any CR4 bit from 26 up;
    - no SYSCALL;
    - where the host's EFER turns no-execute on, IA32_MISC_ENABLE does not turn it off;
  - the hypervisor's pages lie inside its memory (the layout's region);
  - the firmware's registers, as the assembly layer recorded them, fit a 64-bit guest
    (`FirmwareFits`). The guest's segments are flat 64-bit ones that ratvisor supplies. If the
    firmware has no task register, the assembly layer supplies one;
  - the tables are in place (`Tables`): the MSR bitmap with its intercepts, and an EPT that maps
    every address below 2^min(39, physical bits) to itself except the hypervisor's memory, each
    piece with the type that `leaf_type` computes from the MTRRs in the configuration;
  - those MTRRs are the processor's (`MtrrsRead`, from `probe`): IA32_MTRR_DEF_TYPE, the count
    of variable ranges (at most 32) and each range's base and mask;
  - every VMCS field that ratvisor writes holds its value (`Written`).
- **`Resumable`** (`logic/rv/Rv/Exits.antt`):
  - the tables are still in place;
  - every stable field that ratvisor wrote before the launch (`launch_fields`: its controls and
    host state) still has the value written;
  - the event to inject is none, or a #UD or #GP of the right form;
  - the entry controls are ratvisor's but for bit 9, which the exit sets to the guest's mode;
  - where the host's EFER turns no-execute on, IA32_MISC_ENABLE still has bit 34 off. This
    follows from `Exited` and the bitmap's intercept of writes to it, and the model's checks at
    later entries rely on it.
- **The exit handlers** (`crates/rv_exit`). `handle_exit` gets the basic exit reason that the
  VMCS holds, and:
  - when the guest goes on, has changed only VMCS fields that are not stable, of the entry
    controls at most bit 9 (a SIPI clears it), and the guest's registers. When it stops, only the
    VMCS and the guest's registers have changed;
  - lets the guest go on only after CPUID, XSETBV, INVD, RDMSR, WRMSR, a VMX or SMX instruction,
    a load of CR4, INIT, a SIPI or HLT. After every other exit it stops the machine;
  - for each of those, does what its handler's contract says:
    - CPUID answers as `guest_cpuid` says and skips the instruction;
    - XSETBV loads XCR0 only with a value that the processor takes;
    - an MSR access and a load of CR4 get #GP;
    - a VMX instruction gets #UD;
    - INIT leaves exactly `waiting`: an interruptibility state of 0 (no blocking by STI, MOV SS,
      SMI or NMI) and activity state 3. It goes on only on a processor other than the bootstrap
      processor (`init`);
    - a SIPI leaves exactly `started`, 49 fields written in order: real mode at the page that
      bits 0 to 7 of the exit qualification name, the rest of the INIT state, activity state 0,
      ratvisor's entry controls with bit 9 clear, and no event. The general registers are those
      of `init_regs`: all 0 but RDX, which holds CPUID.1:EAX (`sipi`);
    - HLT leaves `waiting` where `parks` holds (not the bootstrap processor, RFLAGS.IF clear,
      and bit 31 of ECX set in CPUID leaf 1, `nested`: ratvisor runs under a hypervisor), and
      otherwise `halted`: `skipped`, with activity state 1, at a RIP that the processor takes.
      The general registers do not change (`hlt`);
  - after an MSR access or a load of CR4, stops only with VMCS_FAILED (0x106), the code it
    gives when the processor refuses a VMREAD or VMWRITE (`msr_stop`, `cr_stop`);
  - skips an instruction only to a RIP that is canonical at the processor's linear-address width
    (`skippable`, in the `cpuid`, `xsetbv`, `invd` and `hlt` clauses). `run`'s loop invariant does
    not carry this on to later entries.
- **The processors** (`crates/ratvisor`, with the ghost `agreed` of `Rv.Machine`, which records
  what `hw_agree` answered):
  - `run` enters the guest only where the processors agreed to start, together or (as the only
    processor) alone (its `requires`,
    `together ≤ agreed`), and `rv_main` asks for that answer on every path (`asked`);
  - a processor that refuses tells the others before it returns (`refuse`: `with_agreed
    none_start`), so that they do not start without it;
  - once they agreed to start together, `rv_main` returns 0x100 or more, which stops the machine
    (`together`). It never goes back to the firmware alone while the others may run their guests;
  - `handle_exit` takes `bsp`, whether this is the bootstrap processor, as bit 8 of
    IA32_APIC_BASE (its `requires`). `rv_main` reads that bit after the agreement and passes it
    to `run`, whose `requires` ties it to the MSR, and the loop invariant keeps it: `Exited`
    keeps the MSR wherever the bitmap sends writes to it to the host, as `Tables` says it does.

  What `hw_agree` answers is its contract's, and so assumed: that it answers "together" only
  when every processor came ready rests on the assembly layer (see "What is trusted"). That
  `started` is the state that INIT and a SIPI give a processor rests on reading the SDM and the
  model (`Regs-afterInit`, `X86/Delivery/Startup.antt`), not on a theorem.
- **VMX on and off** (`crates/rv_setup`):
  - IA32_FEATURE_CONTROL is written only while it is unlocked, and then only to add the lock and
    VMX outside SMX, which the processor has. These are the SDM's conditions for WRMSR to it,
    stated in `hw_wrmsr`'s contract, together with ratvisor's choice of value. `probe` says
    exactly what the register holds afterwards;
  - VMXOFF runs only when no VMCS is active, as the SDM asks: after a VMCLEAR, or before any
    VMPTRLD. If VMCLEAR fails after a VMPTRLD, the machine stops.
- **`rv_main`** returns below 0x100 only with VMX off and no VM entry made: either none was tried,
  or the processor refused the VMLAUNCH. Whenever it leaves VMX off, it returns below 0x100.
  - A VMLAUNCH that fails on the guest's state (bit 31 of the exit reason) counts as an entry,
    though the guest never ran. The processor has then loaded the host's state, so the loop
    returns ENTRY_FAILED (0x100) and the machine stops.
  - Below 0x100 the firmware goes on with VMX off, unless another processor is stopping the
    machine, in which case this one stops too. No contract says more. The assembly layer
    gives it back its CR0, CR4, XCR0, vector registers and flags.
  - Two changes stay. They follow from the code, not from `rv_main`'s contract. Where `probe`
    ran on a processor with VMX (CPUID.1:ECX[5]) and the firmware had left IA32_FEATURE_CONTROL
    unlocked, `probe` locked it, with VMX allowed outside SMX (`feature_control_after`). Once
    locked, it cannot be written again, by ratvisor or the OS, until a power-up reset (a warm
    reset may keep it). No code after `probe` writes an MSR. And the hypervisor's memory stays
    reserved.
- **Refusals.** Some checks accept everything that fits:
  - the check of the layout (`layout_fits`), and that of the host's CR0, CR4, EFER and PAT
    against VMX's fixed bits, the processor's own EFER and PAT, and what ratvisor allows
    (`host_fits`). These two, and `within`, have a `complete` clause;
  - the check of the firmware's XCR0 (`xcr0_fits` is exact).

  `host_fits` is complete only for the configuration it is given. The host's CR0, CR4, EFER and
  PAT in that configuration come from `read_config`, whose contract speaks only of the MTRRs. A `read_config` that
  chose other values would make ratvisor refuse a host that fits, and every proof would still
  pass.

  The other checks are proved only to accept nothing that does not fit, so a version that
  refused more would still pass. They cover:
  - VMX and IA32_FEATURE_CONTROL, the VMCS revision, the controls through `admits`, and the
    EPT's capabilities;
  - the address widths and the XCR0 bits that the processor has (`sized`);
  - that the host's CR0 and CR4 are the ones in use with VMX's bits added (`prepared`);
  - the firmware's control registers, place, segments, MSRs and DR7.

  The checks of the activity states (IA32_VMX_MISC bits 6 and 8, in `rv_main`) are proved in
  neither direction: no contract mentions them, so a version that skipped them would pass too.

  When `enter_vmx` succeeds, the VMXON and VMCS regions carry the processor's revision
  (`Regions`).

### 2. What the contracts mean in the x86 model

`logic/model` (`RvModel`) holds theorems about the x86 model that ships with Rattle
(`upstream/rattle/x86-model`). They state what `Launchable` and `Resumable` imply for the
processor that the model describes. They also prove, of the model's VM exit, the three clauses
about the VMCS that `Exited` assumes. The other clauses of `Exited` are assumed; see "What is not
proved".

Each theorem holds for every machine, configuration and model state that meets its hypotheses.
Each speaks of one processor: its VMCS, its pages, its MSRs. Nothing in them speaks of the other
processors, which run the same code on their own pages.
The shared hypotheses of each module are shown satisfiable by an instance whose MSRs and CPUID
are the values ratvisor read on QEMU/KVM. The premises of single theorems are not instantiated,
such as an access and its memory type (`guest_answer`, `identity_other_type`), the guest's
registers (`guest_root`) or the machine after a skip (`skipped_rip`, `skipped_rip_config`). The
model's other processor parameters in the instance are chosen (`Bridge.sample_cpu`: every VMCS
field keeps all 64 bits, no MSR is missing, and the processor's own answer is 0 wherever the
manuals leave a result to it, so undefined flags come out 0, and approximations and x87
functions come out exact). That processor does not meet the model's own coherence condition for
a real chip
(`CpuModel-vmxCoherent`). The coherent processor of `ConcreteModel` is used only by the concrete
launch.

The bridge hypotheses are listed under "What is trusted". Three more premises are listed under
"What is not proved": that the guest runs on the space the VMCS describes (`guest_root`), that
ExitFrame's list of the model's builders of exit details is complete (behind `keys_fine`), and
`Fair`, for the theorems that make the guest's WRMSR exactly the exit.

The theorems, by file (all under `logic/model/RvModel`):

- **The first entry** (`FirstEntryHost`, `FirstEntryGuest`, `FirstEntryAll`). At ratvisor's first
  VMLAUNCH, the model's checks of the controls, the host and the guest (`Vmcs-entryError`, then
  `VmxGuest-guestFailure`) find no failure (`first_entry_all_exact`):
  - this holds for every answer to every question the model asks on the way, and in every order
    the model allows (each rotation of the list of checks);
  - it needs the platform to answer the model's read of IA32_MISC_ENABLE with the value ratvisor
    read (`PlatformHolds`). Without that the host check can fail (`xd_example`).

  The checks come in two groups:
  - first the checks of the controls and of the host's state, and that the exit can load the
    host's registers (`first_entry_host_all_exact`). If the secondary exit controls (field
    0x2044, which ratvisor never writes) have a bit set above bit 31, the model asks a choice of
    the processor's: whether the entry checks only their low half. Either answer passes;
  - then the checks of the guest's state (`first_entry_guest_all`).

  The model's steps before these checks are not covered (see "What is not proved").
- **Every later entry** (`ResumeHostAll`, `ResumeAll`). At every VMRESUME, from `Resumable` and
  the launch machine's `Chosen` and `Describes`, the model's whole check of the controls and of
  the host's state (`Vmcs-entryError`) finds no failure and keeps the registers
  (`resume_host_all_exact`):
  - this holds for every answer to every question the model asks on the way and every rotation of
    its checks, given that the platform holds Rv's IA32_MISC_ENABLE;
  - it includes the model's tests that every control in use is one that it models or checks, the
    TPR-threshold check, the choice about the upper half of field 0x2044, and the check that the
    exit can load the host's registers (`resume_exit_load_all`);
  - without `Resumable`'s clause on IA32_MISC_ENABLE bit 34, that load check can fail. On a
    sample with bit 34 set, it fails with `invalidHost` when the model's processor takes the #GP
    that it may raise there, and passes when it does not (`resume_xd_example`).

  The rule lists also hold as Booleans of the VMCS (`resume_checks`). The model checks the
  guest's state again at every VMRESUME, with two allowances that come from the VMCS that the
  last exit left:
  - a group of rules that fails may still be accepted, at the processor's choice, if the group's
    listed fields are unchanged since then and every rule that fails now failed then too
    (`Vmcs-accepts`);
  - a register whose field is unchanged since then, and which that VMCS loads, is accepted with
    only the IA32_MISC_ENABLE test that a load of EFER makes (`Vmcs-loadable`).

  No theorem shows that these checks pass (see "What is not proved").
- **The EPT** (`EptLaunch`, with `identity_other_type` and `beyond` from `EptConfine`; at every
  later entry `ResumeAll` restates `guest_space`, `guest_identity`, `guest_confined`,
  `guest_above` and `guest_root` as `resume_guest_space` and so on):
  - the model accepts the EPT pointer, and the guest space that it builds from the VMCS is
    ratvisor's EPT with no APIC-access page (`guest_space`). That the guest then runs on that
    space is a hypothesis (`guest_root`), part of the unproved rest of the entry;
  - the model's walk of those tables, read from a memory that holds them (`Holds`), maps every
    guest-physical address below 2^min(39, physical bits) and outside the hypervisor to itself,
    writable, with the memory type that the MTRRs give it (`ept_type`), so write-back exactly
    where that type is 6 (`guest_identity`). It says so of every address but those in the pool and
    in the pages of the IOMMU's registers, and that every access is served where there is no
    APIC-access page, which `guest_space` gives. No entry is misconfigured, since every type is one
    of the five that the EPT has (`Usable`);
  - for a write-back access to RAM that the MTRRs make write-back, with the guest's caches on,
    the model answers that address (`guest_answer`). The model has write-back memory only, so it
    says nothing of the device memory that the MTRRs make uncacheable. For RAM of another memory type its answer is `unmodelled`
    (`identity_other_type`), at which, by a reading of `X86/Sem/Physical.antt`, the model is
    stuck;
  - for every address in the hypervisor's memory, and from 2^min(39, physical bits) up to 2^48,
    the walk ends not present (`guest_confined`, `guest_above`), and so it does for every address in
    the pages of the IOMMU's registers (`guest_confined_registers`). From 2^48 the root covers
    nothing (`beyond`). In the model a not-present fault is an EPT violation, and since
    EPT-violation #VE is off (`ept_violation_ve`), it exits to the host. That step comes from
    reading `VmxGuest-onNestedFault` and `VmxGuest-onViolation` (`X86/Virt/Vmx/Event.antt`); no
    theorem proves it.
- **The exit** (`ExitFrame`, `ExitCalm`). In general the model's VM exit goes back to the host,
  aborts or gets stuck (`exit_leaves`). Under ratvisor's controls, for every answer to every
  request it makes, it goes back to the host or gets stuck, and never aborts
  (`exit_no_abort_resumable`; `fail_no_abort_launched` and `fail_no_abort_resumable` for a failed
  entry):
  - this needs the exit's details to write no stable field, no entry control and no entry event
    (`keys_fine`). ExitFrame proves `keys_fine` of each builder of exit details in the model. Six
    of the details are literal lists in the model. For five of them (`X86/Virt/Vmx/Event.antt`
    lines 287, 345, 400 and 442, `X86/Virt/Vmx/Msr.antt` line 188) it proves `keys_fine` of a
    copy of the list, matched to the source by reading; the time-out's (line 331) it proves on
    the model's own definition (`timeout_keys`). That ExitFrame's list of builders is complete
    rests on a text search of X86/, not on a theorem;
  - when it goes back to the host, the VMCS keeps every stable field, the event to inject is
    gone, and of the entry controls only bit 9 can change (`exit_leaves`, `exit_exited`). These
    are the VMCS clauses that `Exited` assumes of the assembly layer, proved against the VMCS as
    it stands at the exit;
  - that the guest's run before the exit leaves the stable fields alone is not proved. ExitFrame
    names two places where the model's run writes them, under controls that ratvisor leaves off;
  - a failed entry keeps every field but the exit reason, the exit qualification and, with
    page-modification logging on, that log's index. Ratvisor leaves the logging off
    (`fail_exited`).
- **The MSR bitmap** (`MsrBitmap`, `MsrExit`). Take a memory that holds ratvisor's bitmap page
  (`BitmapHolds`), and a VMCS that the contracts describe at the first entry or at a resume. Then,
  for every answer the model may get:
  - its decision whether a guest's write to an MSR below 0x2000 exits is the bit that Rv's
    `write_comes` reads, unless the model gets stuck, where it makes no claim
    (`launch_write_decision`, `resume_write_decision`). A read is decided by the bitmap's read
    bit (`read_exits_served`);
  - read through the model, the writes below 0x2000 that come to the host are exactly 0x1b,
    0x1a0, 0x3f1, 0x560 to 0x57f, 0x600, 0x17d0 and 0x17d1, checked over all 0x2000 cases
    (`comes_exactly`). These are the MSRs that ratvisor means to keep from the guest: those
    through which it could have the processor write physical memory outside the EPT, and
    IA32_MISC_ENABLE. That no other MSR can do so is assumed (see "What is trusted");
  - no read below 0x2000 exits (`read_exits_served` with `read_bit_clear`), and no access in
    0xC0000000 to 0xC0001FFF does (`high_exits_served` with `high_read_clear` and
    `high_write_clear`), each with `launch_bitmap` or `resume_bitmap`, unless the model gets
    stuck;
  - so the guest's write to IA32_MISC_ENABLE exits, and the read does not, unless the model gets
    stuck (`launch_misc_enable`, `resume_misc_enable`, `launch_misc_enable_read`;
    `resume_misc_enable_read` in `MsrExit`).

  `MsrExit` follows the guest's WRMSR of IA32_MISC_ENABLE through the whole instruction:
  - when the bitmap's byte is RAM, the guest's space has no APIC-access page, and the memory the
    processor watches is unchanged, the instruction at CPL 0 is exactly the WRMSR exit to the
    host. At any other CPL it raises #GP (`launch_wrmsr_instruction`, `resume_wrmsr_instruction`,
    `wrmsr_instruction_gp`). Without those conditions the model may still exit, or it gets stuck;
  - for every answer and at every CPL, the instruction makes no request but notices to the host
    and never returns. So the model writes no MSR (`launch_wrmsr_quiet`, `resume_wrmsr_quiet`).
- **A concrete launch** (`ConcreteData` to `ConcreteNegative`). With the values ratvisor read on
  QEMU/KVM, the model's VMLAUNCH instruction enters the guest, along one path of the model's
  choices. A VMCS with one wrong field is refused, which shows the evaluation can tell them
  apart.

Under every theorem, the bridge between `Rv` and the model is a set of hypotheses (see "What is
trusted"). No theorem assumes its conclusion. The AnTT libraries (Rv, RvModel and the x86 model
they import) have no axioms and no holes. The crates' proofs rest on the 169 primitive contracts,
which Rattle assumes as the contracts of an `extern` block (see "What is trusted"). No proof stamp
lists them, so the stamp check below does not see them. `tools/check-all.sh` checks the libraries
with no cache, and checks that every proof stamp of the crates lists no axiom, hole or assumed
declaration.

### 3. Mutation testing

A proof that passes does not show that its contracts say enough. `tools/mutants.sh` tests whether
they say enough to catch small bugs. It cannot show that the contracts say all they should, and
it does not test the primitives' assumed contracts, Rv's definitions, the model theorems or the
assembly.

The numbers here are those of 0.1.0, of which every mutant was run. The list has grown with 0.2.0, and is
still growing; `tools/mutants.sh --check` counts it. In 0.1.0 it had 1490 mutants:
- 1472 small, realistic bugs in the crates' code, such as a check removed, a wrong bit, bound or
  field, an error path that goes on, or a missing step;
- 2 changes equivalent to the code, or stricter;
- 16 changes to a comment.

Each is tried by its crate's theorem step (in trial mode), against the unchanged contracts of
that crate and of the proved crates below it. The list says which should fail. The trials use
the proved outputs in `build/`, so prove the current sources first, and again after every change:

    bash tools/logic.sh && bash tools/prove.sh
    THREADS=9 tools/mutants.sh          # four hours or more

After `tools/check-all.sh` you can instead point it at that run's outputs, with absolute paths:
`RV_LOGIC=$PWD/build/check/logic RV_OUT=$PWD/build/check/proved`.

1371 were to be refused by the proofs. All 1490 were run, and each did what the list says. Those of `rv_vm`, `rv_term` and `ratvisor` were run on
the code as it was then. Those of the other crates were run before the last changes to `rv_vm`, which changed neither those crates nor any contract of
`rv_vm` that they see. Eight that were added since the reviews of the merge had to be written anew first, six as only names refused them and two as they
did not compile. The script counts those that are refused by what refused them, as that is not equally good evidence. Of the 1371:
- 1187 leave a goal open: the tactics no longer prove that the code meets a contract;
- 184 leave no goal open, but a written proof no longer goes through, because something that it proves does
  not follow from the changed code;
- none are refused only because a written proof names a fact that the changed code does not have. That
  would say nothing of the bug, as a proof written for the changed code might pass. A mutant that ends up
  there has to be written anew, so that the code keeps its shape and only what it does is wrong.

Of the 75 in `rv_volumes` that are refused, 52 leave a goal open and 23 fail a written proof. Four of them damage the area in a
call that then never returns, so that no `ensures` is broken; what refuses them is the promise that each
`write` requires. Four more, in `rv_area` and `rv_nvme`, give the drive a write for other sectors and then never return;
what refuses those is the requirement of `line_send`, or of what leads to it. And one does an ordinary write by the rule for making
an area, and never returns: `area_leave` refuses it the leave. In no case is a refusal a proof that the changed code is wrong.

The other 119 are to survive, each marked in the list with its reason:
- 16 are no-op controls, a change to a comment in each crate, which show that a trial can pass;
- 2 are equivalent to the code, or stricter;
- 101 lie outside what the proofs claim, and the "Limits" below list them:
  - a wait on the serial port that never ends;
  - what the serial port prints (including `render_report` printing `free_mib` where `allocated_mib` belongs,
    and `list_candidates` listing Tab-completion candidates with one space instead of two);
  - that a reset resets the machine (two mutants);
  - of the screen after Ctrl-L: nothing drawn again, or not the processors' cells, a wish for it that takes the
    place of a machine's request to its disk, and drawing that goes on while the screen may be another than
    ratvisor was told (four mutants; `tools/test-screen.py` sees two of them, but not the one after `system
    boot`, nor the one that does not wait for another processor's last character);
  - a handler that stops after every CPUID, and one that stops at every HLT;
  - a `leave_vmx` that gives up without trying VMCLEAR and VMXOFF;
  - a processor that says it is not ready when it is, and one that counts its variable MTRRs as
    256 or more and refuses itself;
  - a processor that starts without the activity states it uses (two mutants);
  - an INIT exit, and a SIPI exit, that do not stop the processor while another stops the
    machine;
  - a SIPI exit that does not wait under a hypervisor;
  - an IOMMU that is never turned on;
  - a USB controller that is not told that an end counts its packets anew;
  - of the volumes' area on a USB disk (40 mutants): a disk that was away and is used without a new look, a
    second disk with the same table that takes the first one's place, one whose volumes have another name or none, a name that ratvisor does not keep,
    one that is used at first though it is not where the firmware found it, the name of a failed `stor format` that is
    not kept or not looked at before the next (two mutants), a disk that is believed that it cannot flush though it
    says, does not say, or said before that it keeps what is written (three mutants), a stall that is waited for though
    the reason will not come, 30 s for each part of a command, a
    device that is let go of while its ends run or though the controller refused all that would say that they do not, a
    controller that goes on though it did not let go of one, one that counts as stopped though it does not say so, a
    buffer that such a one may still reach for and is used again, one that was given up and is given an entry, a
    doorbell, another write to a register, a request, or the next disk's request (five mutants), one that is waited for
    after that, one that is reset though it did not stop, a request that ends though its
    disk was not let go of, a disk that does not answer and whose ends still have what was given before, an end that is to go on with the
    wrong mark, a sector or an answer about caching that did not come whole, or of which more came than the disk says,
    and is used (three mutants), port 64 taken for
    none, an earlier command to the
    controller taken for the last, a machine's request that is still under way, a disk that is
    not reset after a failure, a controller that is not told of a command, an area that is looked for on NVMe only,
    and `system report`'s USB readiness probes (`show_report` calling `area_present` instead of `area_ready`, and
    `area_ready` ignoring or clearing `LEFT_US`; three mutants);
  - of the keyboard while a disk is slow: what is typed is not noted while a USB disk does a command (`tools/usb-io.py` sees it), a
    keyboard is asked for more of a controller that was given up, machines' requests go on though a key waits to be shown, and
    the first machine always comes first, so that no other gets a turn while keys are typed (`tools/usb-io.py --two` sees the last two; four mutants);
  - a network card that is never told to receive;
  - a virtual processor that keeps its real one for ever, a virtual machine's serial port that never has input, and
    a terminal that never scrolls;
  - a machine that starts with its rings where the last one left them;
  - a reset of a ring that does not wait for the shell's processor to be done with it or that leaves the next driver an interrupt of the ring that was (ten
    mutants; `tools/test-regress.sh` sees eight of them, but not the one for a volume's request, nor the second wait left out);
  - of the volumes: a write with other words than those in the
    buffer that is shared with the drives (two mutants); a request across two chunks given to the store in one piece, which refuses it; a request of a
    machine that ended while the volumes waited, and is forgotten (two mutants); and the other processors not told of a
    volume;
  - of root drives: `vm create` that never makes one unless its size was typed, and one that says that every number is taken though the drive
    did not say it; a volume with the cloud image that is not started as that, and others that are (six mutants);
  - of a drive that neither answers nor stops: its requests never ended for the machines, and the drive never looked at
    again.

The run fails in three cases: a mutant expected to be refused survives, one expected to survive
is refused, or a mutant cannot be tried. It also stops before any trial, with status 2, on a
list that does not read back (for example a `~` entry with no reason, a reason on an entry not
marked `~`, or a name listed twice), on an unknown mutant, or when a crate is not proved.

Mutation testing found the weak contracts that sections 1 and 2 now close:
- the exit reason passed to the handler, and the handler for each exit reason;
- the stop code after a load of CR4;
- the write to IA32_FEATURE_CONTROL, and VMCLEAR before VMXOFF;
- the refusal codes that send the firmware on;
- the layout and host checks, which refused more than they should (now `complete`);
- the VMXON and VMCS regions, and the MSR bitmap's bit for IA32_MISC_ENABLE.

### 4. Runs

`tools/demo.sh RUN_DIR [SCRIPT]` boots the Ubuntu 24.04 cloud image (an overlay on it, with a
cloud-init seed) under ratvisor in QEMU/KVM with OVMF, logs in on the serial console, runs a
script in the guest (`tools/guest/evidence.sh` unless another is named) and powers off. Unless
said otherwise, the runs below are of the final sources, each on a fresh overlay, on one machine:
an Intel Core i5-13420H (12 logical processors, time-stamp counter at 1.19 GHz) under Linux KVM
with nested VMX, QEMU's q35 machine with `-cpu host`, and OVMF (edk2 202611). The guest kept its
own timing for starting processors.

**These runs were made before ratvisor had volumes.** Since then only the first two were repeated, with 1 and with 8
processors, and they went as before; what was run of the volumes is [above](#volumes-that-can-be-cloned-at-once).

**One processor** (`tools/demo.sh build/runs/demo`):

    ratvisor: loading the hypervisor
    ratvisor: logical processors 0000000000000001
    ratvisor: starting
    ratvisor: secondary controls 000000000410108a
    ratvisor: entering the guest
    ratvisor: the firmware now runs as the guest; handing over to the next boot option
    ...
    Ubuntu 24.04.5 LTS ratvisor-guest ttyS0
    ratvisor-guest login: ubuntu

and in the guest (an excerpt):

    vmx flag count: 0
    hypervisor flag: hypervisor
    [    0.011603] Booting paravirtualized kernel on bare hardware
    leaf 0x40000000: eax=0x40000000 name='ratvisor/x86'
    leaf 1: ecx=0xffd83203 vmx=0 smx=0 hypervisor=1 osxsave=1
    leaf 1: x2apic=0 dtes64=0 ds-cpl=0 ds=0
    leaf 7: sgx=0 processor-trace=0 pconfig=0
    IA32_APIC_BASE (0x1b) = 0xfee00900; writing it back: refused (EIO)
    IA32_MISC_ENABLE (0x1a0) = 0x1; writing it back: refused (EIO)
    IA32_PEBS_ENABLE (0x3f1): the read faults (EIO); writing 0: refused (EIO)
    IA32_TSC_AUX (0xc0000103) = 0x0; writing it back: written
    10000000-103fffff : Reserved
    vmcall: killed by SIGILL

QEMU/KVM's virtual processor has no PEBS, and ratvisor lets reads below 0x2000 through. So the
IA32_PEBS_ENABLE read faults below ratvisor, and that line does not show the intercept. The
IA32_TSC_AUX line is a control: 0xC0000103 lies in the bitmap's high range, whose writes ratvisor
leaves to the guest, so the write goes through, as it does without ratvisor. These lines do show
ratvisor:
- IA32_APIC_BASE and IA32_MISC_ENABLE: read, but not written back;
- leaf 0x40000000, `vmx=0`, and `vmcall` killed by SIGILL.

The same script on the same machine without ratvisor (`BARE=1 SMP=2`) shows the difference:

    vmx flag count: 4
    [    0.000000] Hypervisor detected: KVM
    leaf 0x40000000: eax=0x40000001 name='KVMKVMKVM\x00\x00\x00'
    leaf 1: ecx=0xfff83223 vmx=1 smx=0 hypervisor=1 osxsave=1
    IA32_MISC_ENABLE (0x1a0) = 0x1; writing it back: written
    vmcall: returned

**Several processors** (`SMP=8 tools/demo.sh build/runs/smp tools/guest/smp.sh`). The stub starts
the hypervisor on every processor, and Linux starts all of them under it:

    ratvisor: loading the hypervisor
    ratvisor: logical processors 0000000000000008
    ratvisor: starting
    ...
    [    0.299987] smp: Brought up 1 node, 8 CPUs

`tools/guest/smp.sh` reads CPUID leaf 0x40000000 and runs VMCALL on each processor. It then takes
each processor but the first offline and online again, which Linux does with INIT and SIPIs, and
checks every processor again:

    cpu 7: apic id 7, leaf 0x40000000 'ratvisor/x86', vmx 0, hypervisor 1
    cpu 7 (affinity [7]): vmcall killed by SIGILL
    cpu 7 offline: 0-6
    cpu 7 online again: 0-7

| Processors | Boots | Brought up in each | Offline and online again, in each |
|---|---|---|---|
| 1 | 2 | 1 | none to try |
| 2, while the mutation run loaded the host | 1 | 2 | 1 of 1 |
| 4 | 2 | 4 | 3 of 3 |
| 6, as 2 sockets of 3 cores (APIC IDs 0-2 and 4-6), a NUMA node each | 1 | 6 | 5 of 5 |
| 8 | 2 | 8 | 7 of 7 |
| 8, while the mutation run loaded the host | 2 | 8 | 7 of 7 |
| 8, while a loop on the host wrote 2 GB to its disk and read 3.5 GB from it, in a copy that logs INIT, SIPI and HLT exits | 2 | 8 | 7 of 7 |
| 12 | 1 | 12 | 11 of 11 |

In the table's boots with more than one processor, Linux had brought up its processors 0.27 to
0.32 s into its boot (0.37 s in one of the two logged boots under disk load), against 0.13 to
0.23 s (once 0.47 s, and 0.39 s in a logged boot under the same load) before ratvisor waited at
SIPI exits: Linux starts its processors in parallel, so they
wait out the 113 ms together.

What the SIPIs did before:
- Before ratvisor parked processors that halt with interrupts off (see "What it does"), the
  same boots lost SIPIs: 4-processor boots brought up 1 and 4 processors, and 8-processor boots
  5, 7 and 5. Making the guest wait 10 ms after INIT (`cpu_init_udelay=10000`, which
  `tools/guest/init-udelay.sh` sets) also avoided it.
- With parking, but before the wait at SIPI exits, the logging copy booted 8 processors while the
  host's disk was busy. OVMF's second SIPI came 12.3 to 21.3 ms after its first, and three of the
  seven processors, which had parked again 2.4 to 2.8 ms after their first SIPI, started a second
  time (the other four had parked again 11.9 to 20.0 ms after theirs). None of the three parked
  again, so each took Linux's INIT as an exit. For two of them, Linux's SIPI came after that exit
  was handled; the third missed it, and Linux brought up 7 processors ("CPU7 failed to report
  alive state"). In two more boots of that copy, under the loop of the table's row, the processors
  parked again 2.1 to 11.4 ms after their SIPI, and none started twice.
- With the wait, in the table's two logged boots, each processor took one SIPI exit for OVMF's
  start, and parked again 114 to 119 ms after it.

The guest has twice stalled in boots of earlier sources, and the cause of neither is known:
- a 1-processor boot of the sources just before the wait at SIPI exits (which a boot with one
  processor never reaches), on an idle host. The guest printed cloud-init's final message (at
  20.5 s) and then its shell prompt, then nothing more: not even the echo of the login driver's
  first command, in the 9 minutes until QEMU's time limit. ratvisor printed no stop;
- a 6-processor boot (2 sockets of 3 cores) of older sources, while the mutation run loaded the
  host. The guest brought up its 6 processors, but its shell never echoed the driver's first
  command, within the driver's 30 s or in the 9 minutes until QEMU's time limit. Its boot had
  been slow: cloud-init finished at 30 s, just before the shell prompt, against 11 s on an idle
  host.

To catch such a stall, 24 boots of a copy of the final sources that logs every exit and entry,
12 with one processor and 12 with two, ran the evidence script while the mutation run loaded the
host, set to dump the processors' state at the first stall. None stalled.

`REBOOT=1 SMP=4 tools/demo.sh build/runs/reboot tools/guest/reboot.sh` reboots the guest. Linux
stops the other processors and resets the machine through a port that ratvisor leaves to the
guest. The firmware starts again, the stub starts the hypervisor again on the 4 processors, and
Linux boots to its login prompt a second time.

**NUMA nodes** (`SMP=8 MEM=4096 QEMU_ARGS="$(tools/numa-args.sh 2 8 4096)" tools/demo.sh
build/runs/numa tools/guest/numa.sh`). The EPT maps the guest's memory to itself, and ratvisor
leaves the firmware's ACPI tables alone, so the guest reads the same SRAT and SLIT as without
ratvisor. `tools/guest/numa.sh` lists the nodes, then touches 256 MiB on the first processor of
each node and shows which node the memory came from. Against the same boots without ratvisor
(`BARE=1`), the guest saw the same SRAT entries, processors per node and distances, and the same
memory ranges on each node, but for the hypervisor's memory, then 4 MiB, 0x10000000-0x103FFFFF, which node 0
lacks. Node 0 has 4096 kB less, and the other nodes' totals match within 16 kB:
- 2 nodes of 4 processors and 2 GiB: on both nodes the 256 MiB came from the node itself, with
  ratvisor (+282 MiB, +265 MiB) and without (+252 MiB, +257 MiB).
- 4 nodes of 2 processors and 1.5 GiB (`MEM=6144`), nodes 1 to 3 partly or wholly above 4 GiB:
  on all four nodes the 256 MiB came from the node itself, with ratvisor (+259, +256, +251 and
  +259 MiB) and without (+314, +259, +266 and +267 MiB).
- 3 nodes of 2 processors and 2 GiB in all (`MEM=2048`), the middle one with no memory, at
  distance 20 from its neighbours and 30 between them: the guest sees a node with 0 kB, and
  memory touched on its processors comes from node 2, at distance 20, with ratvisor and without,
  as Linux falls back.

**A trespass** (`SMP=4 tools/demo.sh build/runs/trespass tools/guest/trespass-ap.sh`). The script
reads the hypervisor's first page through `/dev/mem` on processor 3. The EPT has no such page for
the guest, and ratvisor stops the machine (`GUEST_TOUCHED_HOST`, code 0x104). Processor 3 says
so, and the others stop at the INIT that it sends them, or stay parked:

    ratvisor: the guest reached for memory that it does not have, at 0000000010000000
    ratvisor: from its instruction at ffffffff9bbd6fb0

    ratvisor: stopped the machine, code 0000000000000104 on the processor with APIC ID 0000000000000003

The machine then stays halted until QEMU's time limit. The login driver times out waiting for the
script, as it should. `tools/guest/trespass.sh` does the same from whichever processor runs it.

**No VMX** (`CPU=host,-vmx SMP=4 tools/demo.sh build/runs/novmx`). Every processor refuses, and
the firmware boots on without the hypervisor:

    ratvisor: loading the hypervisor
    ratvisor: logical processors 0000000000000004
    ...
    ratvisor: on the processor with APIC ID 0000000000000003
    ratvisor: not starting, reason 0000000000000001
    ...
    ratvisor: the hypervisor did not start, reason 0000000000000001; booting without it

Linux then runs under QEMU/KVM alone, on all 4 processors, and sees KVM's leaf 0x40000000.

The logs of the final-source runs and their BARE=1 NUMA comparisons, of the logged boots
(load-*, post2-log8), of the 1-processor stall (post2-1), of the 24 hunt boots and of the USB
image's boots are in `build/runs/smp-numa/`, which `.gitignore` leaves out. Those of the bare
2-processor comparison, the boots before parking and before the wait, and the 6-processor stall
were not kept.

## What is trusted

The proofs rest on the following. Most are stated where they are used: in the contracts of the
hardware primitives, in `Rv.Machine`, or as hypotheses of the model theorems. `rv_main`'s
`requires` is stated in its own contract. The assembly layer's handling of the result and the
completeness of ExitFrame's list of builders are stated in comments. The toolchain, the image
tools, the scripts, the model's own claim and the last item of the environment are stated only
here.

- **The toolchain.**
  - The Rattle compiler, the AnTT checker and its native arithmetic extension.
  - The Rattle toolchain's prebuilt, already-checked logic libraries, and its proved standard
    library crate `core`, which `tools/check-all.sh` does not check again.
  - The x86 model, as a description of the processor, under its own assumptions
    (`x86-model/x86/docs/CLAIM.md` A1-A49 and `GUESTS.md` G1-G15). For example:
    - no machine checks occur (A34);
    - system management mode acts on RAM as a device (A35);
    - from the last power-up or RESET of all processors (not INIT) to the start of the claim,
      software did nothing that the model's profile lets be stuck as `controlBlock`, such as
      storing to an active VMCS or leaving VMX operation with one not cleared (G13). Code that
      the model counts as stuck before the start in other ways, which every boot runs, falls
      under A27.
  - The link step. The binary is built from the same sources by the same compiler, but its link
    step runs with `--unproved`. `rattle verdict`, which would tie a proved program to its
    executable, makes a Linux program, and ratvisor is a freestanding image. So no step checks
    that the linked machine code is the code the proofs are about.
  - What only a whole program gets checked for. Rattle's threat model warns that a library that
    builds can still have a false contract, since some checks run only on a whole program, and
    says to rely on contracts only from a verified program. ratvisor's crates are proved as
    libraries, and no such program is made of them.
  - The tools that place the image. gcc and GNU ld assemble and link the assembly layer and the
    UEFI stub. `boot/hv.ld`, `boot/layout.h` and `tools/mkflat.py` place the image and turn it
    into the bytes and sizes that the stub uses. The stub checks only that the image fits in
    `RV_IMAGE_MAX` (it does not assemble otherwise).
  - The scripts that run the checks: `tools/check-all.sh`, `tools/logic.sh`, `tools/prove.sh`,
    `tools/prove/env.sh` and `tools/prove/rv.sh`. The x86 model is pinned only by `logic.sh`,
    which compares `env.sh`'s hash of its sources with `X86_HASH`. With `X86_ANY` set it goes on
    with another model; `check-all.sh` clears `X86_ANY` and `X86`.
- **The assembly layer.**
  - `boot/hv.S` (about 3,150 lines), `boot/efi_stub.S` (about 2,800 lines) and `boot/layout.h`.
  - The contracts of its 169 primitives, which the proofs assume: 107 in `crates/rv_hw/src/lib.rt`, 17 in
    `crates/rv_nvme/src/lib.rt`, 14 in `crates/rv_area/src/lib.rt` and 31 in `crates/rv_usb/src/lib.rt` (`unsafe
    extern "C"`). The last three are under "The drive under the volumes" and "The USB disk under the volumes" below. Among those of `rv_hw`:
    - `hw_vmenter` promises what a VM entry and its exit leave behind (`Exited`, `RefusedEntry`
      in `logic/rv/Rv/Machine.antt`);
    - `hw_file_size` gives the size that the stub loaded, which does not change, and `hw_slot_keep` keeps the
      state that no VMCS holds and writes nothing else. What it says of the registers and the fields that the
      virtual processor had is only a note for the contracts (`last_regs`, `last_vmcs`);
    - `hw_agree` answers "together" only when every processor that the stub counted said it was
      ready, and the same answer to all of them. Its contract says only that it answers 0 to a
      processor that is not ready, and records the answer;
    - `hw_stopping` says whether a processor is stopping the machine, and `hw_hold_serial` and
      `hw_free_serial` keep two processors' messages apart (a processor that has waited too
      long for the port takes it over, and only the holder frees it), and `hw_wait` returns once
      the time-stamp counter has counted a number of cycles. Their contracts say that they
      change nothing that the proofs speak of; time is not part of it.
    - `hw_screen_width` and `hw_screen_height` give the size of the screen as far as the host's
      page tables map it (`map_screen`), and `hw_put_dots` writes eight pixels of it, which
      its `requires` keeps within that size; that the stub found a frame buffer of 32-bit pixels
      at the address that it records is trusted, and so is what it says of the screen with each key
      (`screen_state`): that it is still that one, or that its mode changes when the shell closes. The
      stub checks what the firmware reports as far as it can (`read_screen`), but not that it is true. `hw_text_put` and `hw_text_get` keep the
      console's text, within bounds that they require, and `hw_count_up` and `hw_counted` count
      its lines. The screen is a device: their contracts say that the machine's state does not change.
    - For virtual machines: `hw_vmenter_vm` is `hw_vmenter` with a `requires` for them.
      `hw_vm_byte`, `hw_vm_file`, `hw_vm_zero` and `hw_vm_retire` write a machine's memory, in bounds that they
      require, and their contracts say that nothing else changes. `hw_fresh` changes only the MSRs
      that its contract names. `hw_ipi`, `hw_word_put`, `hw_word_get` and the `hw_ring_` ones reach
      other processors, and their contracts promise nothing of that. `map_pool` maps the pool in
      the host's page tables, and the stub reads the files, the time and the clock's rate.
      `hw_vm_buffer`, `hw_vm_get16`, `hw_vm_put16` and `hw_vm_put64` also move a machine's memory within bounds
      that they require. The last two, and `hw_vm_say`, which is the same routine as `hw_vm_byte`, note what they wrote, in order (`told`). `hw_slot_save` and `hw_slot_load` keep what no VMCS holds of a virtual
      processor, and `hw_xapic` puts the local APIC back for the firmware's guest. `hw_word_swap`, `hw_word_take` and
      `hw_word_or` are atomic.
    - The stub's part in disks and network: it finds the machines' partitions and the card, does
      what ratvisor asks of them through the firmware's drivers, halts processors that `system boot`
      gives back at an instruction in a page of its own, and frees the pool at `system boot`.
  - The `requires` of `rv_main`: VMX is off, the layout's pages are the machine's, and the
    processors have not yet been asked to agree. `boot/hv.S` calls it once on each processor,
    with that processor's layout (in its block's data page), which is trusted to describe the
    region and that processor's block. That the firmware hands over with VMX off is assumed. A
    firmware in VMX operation would have CR4.VMXE set, and the Rattle code refuses that. Also the
    assembly layer's handling of the result: from 0x100 on it stops the machine (`stopped`,
    `stop_machine`), and below that it gives the firmware back its CR0, CR4, XCR0, vector
    registers and flags, unless another processor is stopping the machine.
  - The microcode update before `rv_main` (`microcode` and `see_microcode` in `boot/hv.S`): it reads the processor's vendor, signature, platform and
    revision, passes them and the file that the stub read to `rv_microcode_choose` as its contract means them, loads what that chose and nothing else, one processor
    at a time, and calls `rv_microcode_report`. No contract speaks of it, so it is not among the 169 primitives. The model's processor has no microcode: that a load leaves it a
    processor as the model describes is assumed, and all that the proofs say begins after it.
  - The call of `rv_stopped` (`crates/ratvisor`), which shows the stop code on the screen: the
    assembly layer calls it on the first processor to stop the machine, with an aligned stack.
  - The stub: that it counts every processor, starts the hypervisor on every one of them, and
    reserves a block for each (see "What it does"); and that it returns to the firmware only
    once every other processor has come back from the hypervisor into the stub's code, which
    the firmware frees when the stub returns.
- **The environment**, as `Exited` and `Rv.Machine` list it (but for the last item, stated only
  here):
  - every other processor runs the hypervisor too, from its own block, and none writes another's
    block. The processors share only the agreement's, the serial port's and the stop's variables,
    in the image's data, and the serial port; and for the virtual machines the words by which they are
    given and taken (`given_words`, `taken_words`, `vm_ranges`), the shared words of `hw_word_put`, and the
    machines' memory. "Which processor has which machine" says what is assumed of the first. The stub starts the hypervisor on every processor
    that the firmware knows of, only where the firmware has disabled none, and no processor is
    added later (CPU hot-plug);
  - the processor writes no memory for the guest except through the EPT. The MSR bitmap and the
    XSS-exiting bitmap keep the guest from the MSRs that would have it write physical memory: the
    local APIC's base, PEBS, the DS area, processor trace and hardware feedback. Nothing proves
    that no other MSR does so;
  - no device writes the hypervisor's memory. The model's devices may write any memory, and it
    has no IOMMU. That ratvisor's tables for the IOMMU give every device the EPT is proved
    (`unit_buses`, `unit_devices`); that the IOMMU then holds devices to it, that the stub found
    all of its units, and that the commands turn it on, is trusted. Without one, this assumes that
    the guest never points a device at the hypervisor's region (see "Limits");
  - system management mode leaves the hypervisor's region alone. The guest can raise SMIs (port
    0xB2 and its local APIC are its own) and hand the firmware's SMM handlers buffers of its
    choosing, so this assumes that those handlers never write there, and that they leave
    IA32_APIC_BASE and bit 34 of IA32_MISC_ENABLE as they were. While the hypervisor runs,
    nothing but its own instructions changes the MSRs that it reads;
  - the processor's own use of the VMXON region and the VMCS is not part of the pages that the
    contracts speak of;
  - until the first exit the hypervisor runs on the firmware's IDT, GDT and page tables. Those
    tables map its region to itself. No NMI or machine check arrives, unless the firmware takes it
    on a stack of its own (IST) and its handler returns without touching the hypervisor's region:
    otherwise the processor pushes its frame over data that the compiled code keeps below the
    stack pointer. A fault in the hypervisor, such as a #GP from a control-register value that
    the processor refuses, goes to the firmware's handler, which must not return to the
    hypervisor: the primitives' contracts take such a fault to stop the machine.
- **The bridge from `Rv` to the model**, as hypotheses of the model theorems:
  - the model's processor has the VMX capability MSRs and the CPUID leaf 0x80000008 EAX that
    ratvisor read (`Describes`). `Describes` also assumes:
    - the processor has each VMCS field that ratvisor writes, and keeps every bit of its width
      there (of a guest segment's access rights, the bits 0x1f0ff), the XSS-exiting bitmap
      included where XSAVES is allowed;
    - it implements and reports every bit of the firmware's EFER, on the assumption that
      firmware sets no bit of a feature it is not told of;
  - the model's VMCS holds what Rv's machine holds (`Reflects`);
  - the model's memory holds ratvisor's EPT pages and MSR bitmap page as Rv's machine records
    them (`Holds`, `BitmapHolds`);
  - the platform's IA32_MISC_ENABLE is the one that Rv's machine holds at that entry: at the
    first entry, the value that ratvisor read (`PlatformHolds`);
  - the host is in long mode when it enters the guest;
  - the host RIP that the assembly layer writes is below 2^47 (ratvisor's is below 2^32);
  - for the skipped RIP, ratvisor's linear-address width (CPUID.7.0:ECX[16]) is the model
    processor's (`skipped_rip_config`);
  - three more premises are listed under "What is not proved": that the guest runs on the space
    the VMCS describes (`guest_root`), that ExitFrame's list of the model's builders of exit
    details is complete (behind `keys_fine`), and `Fair`.
- **What the model claims.** In the model's own words (`x86-model/x86/docs/GUESTS.md`), its
  claim "ends for the whole machine when a guest is stuck, even in user code", "a guest can
  always bring that about", and so the model "does not support proofs that a host confines an
  untrusted guest". The confinement theorems say exactly what the model does with ratvisor's
  EPT. They do not vouch for any guest on real hardware past the first step at which the model is
  stuck. An ordinary guest, such as the demo's firmware and Ubuntu, reaches such a step while it
  boots (see "Stuck states"). Nor does the model say anything of side channels or speculation
  (`CLAIM.md`, "Silent on side channels"), and ratvisor applies no mitigation against them.

- **The USB disk under the volumes.** If the volumes' partition is on a USB disk, the 31 primitives `stick_*` of
  `crates/rv_usb` stand between the disk and the record of the commands (`Traffic`). Trusted are:
  - that they do what their contracts say: that each command gets a number that none of the last 2^31 had and no machine's
    request ever has; that they take the controller's events from its ring in turn, each once and only when it is new (`stick_event`
    keeps the place in the ring and which mark is new); and that they read what the disk's answer says as it is in memory. Which entry an event is of is
    not up to them: that is compared in Rattle and proved;
  - that the controller moves what an entry says to where it says, reports it as it was, and reaches for no memory of a
    disk any more once it says that its ends are at rest and that it has let go of it (DISABLE SLOT). An end is at rest if the
    controller says that it stopped it (STOP ENDPOINT), or did one of the two commands that it does only for an end that does not run
    (RESET ENDPOINT, SET TR DEQUEUE POINTER);
  - that what the controller keeps of the disk in memory (the device context) has the kinds of its ends right, which
    `stick_look` reads, and that where its doorbells are and how large its contexts
    are never changes, as those are read once, when it is set up;
  - that an end at rest goes on only when its doorbell is rung, whatever else the controller is told meanwhile. The
    primitives `stick_ring`, `stick_bell`, `stick_other` and
    `stick_beside` are the only ones that ring any: `hw_usb_put`, which writes all of the controller's other registers,
    leaves out a write to the doorbells, in the assembly. **The commands that other code gives the controller
    (`command`: for its keyboards, hubs and machines' disks) are not in this part of the proofs.** The code of a command
    for the area calls none of it. While it waits it takes what keyboards send, and asks them for more, with
    `stick_beside`. That puts the entry in a ring and rings the bell for it, and requires that both are of one device, which is not the area's disk;
  - that the firmware's port numbers, by which the disk is known at first, are the controller's own (the device path's USB nodes);
  - that a disk whose area has the name of the one that was there before is that disk, and holds what it held. `stor format` makes
    the name up, of 64 bits, from the clock and the time-stamp counter. **A copy of the disk made byte by byte has the same name, and what another
    computer changed on the disk meanwhile is not seen.** A machine whose volume was deleted there would have one that is not there;
  - that the disk writes a sector whole or not at all when its power goes. **USB disks state no unit for that, so nothing that
    a disk says backs this**. ratvisor writes up to 64 KiB with one command, and trusts that each sector alone is then old or new, in any mix:
    `rv_volumes` counts on no more. Until issue 15 it wrote one sector with each command, which made writes 50 times slower and more on [QEMU's model of a cheap stick](tools/observed/usb-io-before.txt).
    What makes a change of the volumes real is still a command of one sector (`commit`). Longer ones write a machine's own data; room that nothing leads to
    yet, such as a new volume's map and a chunk that is copied; and, in `stor format`, zeros over all records before the area's first sector is written, when
    the volumes that they were of are to be lost anyway. So if a disk left something else in the sectors of such a command, that would be in what
    a machine was just writing, or in an area whose `stor format` did not end.
    NVMe says of a command longer than its unit that nothing is known of its sectors, so there the rule stays (below). Many sticks promise nothing at all
    of a loss of power, not even for what they wrote before;
  - that what the disk says it flushed stays, and that a disk that does not know the command to flush, and says that it does not keep
    what is written for a while, keeps whatever it says that it wrote. ratvisor has no other way to ask it;
  - that no one else writes to the disk: the machines' own requests to a USB disk go another way (`give`), and are not in the
    record. That each is in its machine's partition is proved there (`next_ask`).
- **The drive under the volumes.** `crates/rv_volumes` assumes the contract of its trait `Store`: that a
  sector is written whole or not at all, also when the power goes, and that what was flushed stays. After a request that failed it assumes no more
  than after a crash. NVMe promises the first only for a command that writes no more sectors than the drive's
  atomic write unit for power fail. So ratvisor writes to the area with commands of at most that many, which the
  drive states for the namespace (NAWUPF), if NSFEAT says that it does and there are no boundaries (NABSPF is 0); in all other
  cases it writes one sector per command, as the smallest unit that there can be. It does not use the unit for the
  whole controller (AWUPF). Nor is any command for more than the drive takes at once (MDTS), so what counts is the smaller of
  the two. That no command writes more is proved (`Proper`), and so is that the fields are of the area's namespace: they
  are read only after the drive said that it did an Identify command that named that namespace and the page they are read from
  (`Learnt`). A write of more than one sector needs that to be so (`Proper`). Nothing is known of any drive at the start (`line_new`).
  What is known of one is forgotten with each command that sets it up, and when `line_clear` finds that it has stopped and
  clears its queues; no answer makes it known again, only `line_learn`, and none of these
  changes what is known of another drive (`Forgot`, `Unsaid`, `Learns`). To stop a drive does not by itself forget it:
  `nvme_stop`, which gives the drives back to the firmware at the end, clears nothing. It marks them as dead,
  and `drive_works` then lets them have no more commands; no theorem says that of the time after it. What the drive said is its answer to that very command, by the command's number. The commands that set a drive up go one at a
  time: `line_setup` takes the next one only if the drive answered all before it. After one that is not answered in time,
  the drive gets no more of them until it has stopped and its queues are cleared. A drive may refuse the command for the
  number of queues; that is an answer too. That an answer is for the command whose number it has is trusted. That the drive keeps its word, that these fields mean this, and that the drive was told where its queues
  are, is trusted. It holds for the volumes' area alone: a machine's own partition gets no such promise from ratvisor. `crates/rv_area` keeps that contract if its foreign functions (`area_*`) and those of `rv_nvme` (`line_*`) mean what they say.
  Two copy between memory and the buffer of the area's slot, one reads the area's size, one gives the volumes'
  memory, two give the token that stands for the area, one gives the leave to say what is asked of it, one says that, and the other six do nothing but state what an answer of the drive, or
  none, means: that a write that the
  drive reports done is what the area then holds, and that a flush that it reports done keeps all writes before it. That nothing
  else writes to the partition, and that the drive reads and writes the buffer that it was given, is trusted here too, and so is
  the stub, which looks for the partition and says where it is. That the slot had only the request's commands is not trusted: each one has to be part of the
  request under way before the drive has it (`Rightful`, which `line_send` requires), so that holds also if the request
  fails or never ends, and `area_lost` asks for it once more (`Obeyed`).

  What the request may write is settled before that, when `area_put` takes its words. It takes them, and their place,
  as an `Order`. Its fields are private to `rv_volumes`, so `rv_area` cannot make one or change one: it can only pass on what
  the store ordered. Whatever a crash leaves of it has to be what the request at hand may leave (`Meant`). Only making an area is
  let off that, for its first 192 sectors (`Allowed`). To say what is asked, and to make an area, both take the `Leave`. There is one,
  which `Volumes` keeps in a private field. `Area`, which does the store's writes, has none, and cannot ask for it: `area_leave`
  requires that the area still has it to give, which only `area_new` says of an area, and takes that away for good. So the proofs
  let it be given once, just after `area_new`. Whether it is still there is a part of the area's frame (`Frame`), which every other
  function on the area keeps, also through the store's own code; so once `new_volumes` has taken it, it stays taken (`Spent`),
  whatever is asked of the volumes and however that ends. An area without sectors (`area_none`) has none to give. The assembly gives it only once as well.
  That these two tokens cannot be made elsewhere rests on Rattle's rules for private fields.

  What is asked is what `make`, `copy`, `remove` and `store` say with `area_means`. That it is what was asked
  of `rv_area` is proved only by what these functions ensure when they return, and not of a call that never does. How far that
  reaches up is above, under [the volumes](#volumes-that-can-be-cloned-at-once): of the commands as they are typed, `vm clone`, `stor create`, `stor
  clone` and `stor delete`, and only when they say that they are done; and of a machine's request, `serve`, from the words that were in
  ratvisor's memory on, not from the machine's own memory. Of `stor write` it is proved that every other volume is what it was when
  it says that it is done, but not that the sector got the text that was typed. A machine's request
  that goes over several chunks is as many requests to the volumes, and each says its own part.

### What is not proved

Some module heads in `logic/model/RvModel` list what their theorems leave out (for example
`ExitFrame`'s "What the frame does not cover"); others, such as `MsrExit`'s and `EptLaunch`'s,
do not. The main gaps:

- **Later entries, guest side.** At a VMRESUME the model's checks of the guest's state are not
  shown to pass. The guest's state at that point is what the processor saved at the exit, with
  changes made by ratvisor:
  - the RIP that ratvisor skipped to;
  - blocking by STI and MOV SS cleared;
  - a single-step trap pending where the guest was stepping;
  - the event it injects;
  - the activity state: HLT after `halted`, wait-for-SIPI after `waiting`. The HLT state adds
    checks: SS's DPL is 0 (HLT faults outside ring 0 before it can exit), blocking by STI and
    MOV SS is cleared, and the single-step bit of the pending debug exceptions follows
    `stepping` (where the guest was not stepping, as the processor saved it). None of this is a
    theorem;
  - the real-mode state that `started` writes after a SIPI.
- **The rest of an entry.** The theorems cover the entry's checks, not what follows them in
  `VmxGuest-enter` (`X86/Virt/Vmx/Entry.antt`):
  - more tests at which the model is stuck, such as settings or EFER rules that fail, an
    unusable or 64-bit-data CS, inactive controls that act, and overlapping control structures.
    Of these, the settings are proved as a Boolean at every entry and the EFER rules at the
    first, but no general theorem runs these steps (only the concrete launch does, for one VMCS
    along one path);
  - setting up for the guest the space that the VMCS describes (`Virt-enterSpace`), which
    `guest_root` and `resume_guest_root` take as a hypothesis;
  - loading the guest's state and MSRs (a failed MSR load fails the entry), and delivering the
    injected event.

  Nor do they cover the model's steps before the checks:
  - that a VMCS is current, and the test of its header;
  - blocking by MOV SS, and the launch state;
  - a test that is stuck under EPT until an INVEPT of all contexts, if a guest may have run
    before;
  - at a VMRESUME, a test that is stuck unless the model knows the VMCS that the last exit left.

  The guest sees the effect of ratvisor's handlers through those steps, and through the
  registers and XCR0 that the assembly layer loads before each entry, which no theorem ties to
  the model. So `guest_cpuid` and `xcr0_ok` are not tied to the model at all. `raised` is tied
  only through the event that `Resumable` allows at the next entry, and `skipped` only through
  its RIP (`skipped_rip`, which takes `skippable` as a hypothesis).
- **The guest's run.** `Exited` says that the guest's run leaves alone the hypervisor's pages, the
  VMCS's stable fields, bit 34 of IA32_MISC_ENABLE and IA32_APIC_BASE (where the bitmap sends
  the guest's writes to them to the host, as ratvisor's does), and what the processors agreed.
  The bootstrap-processor flag that `handle_exit`'s `init` and `hlt` clauses rest on is bit 8 of
  that MSR. This is part of what the assembly layer's contract assumes, not proved over the
  model's steps:
  - the exit theorems prove the VMCS clauses against the VMCS at the exit, not across the run;
  - the EPT theorems show that the guest's walk cannot reach those pages. They do not show that
    the guest's TLB holds only such walks, or that the tables stay in memory while the guest
    runs.
- **Stuck states.** Where the model gets stuck, it makes no claim, and neither do the theorems:
  the model's claim then ends for the whole machine. A real guest gets there early:
  - at any access to memory that is not write-back RAM, such as device registers. The EPT leaves
    "ignore PAT" clear, so the guest's own memory type counts;
  - at any access to its local APIC through memory. Ratvisor hides x2APIC, so the guest uses
    xAPIC mode;
  - when it disables caches or changes the MTRRs, and in system management mode.

  The model's `CLAIM.md` says that stock Linux gets stuck while it boots. So for a real run, the
  theorems describe the model's checks and walks, not the machine after that point.

  The theorems that make the guest's WRMSR exactly the exit also take `Fair`: the bitmap's byte
  is RAM, the guest's space has no APIC-access page, and no lease is broken. Where `Fair` fails,
  the model is stuck if the byte is not RAM or is on the APIC-access page, or if a lease is
  broken and the processor checks the leases. Otherwise it still decides from the bitmap and
  goes on: `launch_write_decision` and `resume_write_decision` take no `Fair` and give that
  decision, but of the theorems about the whole instruction only `launch_wrmsr_quiet` and
  `resume_wrmsr_quiet` (no MSR written) cover that case.
- **The exit's details.** That the builders of exit details that ExitFrame covers are all of
  them, and that its copies of five literal lists match the source, rests on reading the model's
  sources (see "The exit" above).
- **From the walk to the exit.** The EPT theorems stop at the walk. That a guest access to an
  unmapped address reaches that walk (through the guest's TLB, see "The guest's run"), and that
  the not-present fault becomes an EPT-violation exit, comes from reading the model.
- **The instances.** The satisfiability instances use a processor that the model would not count
  as a real chip (see section 2).
- **The concrete launch** (`ConcreteLaunch`) is not connected to the general theorems.
- **The RIP's width.** ratvisor checks a skipped RIP against the processor's linear-address
  width. The model checks it against the guest's CR4.LA57 and a choice of the processor's.
- **Liveness.** Nothing proves that the hypervisor starts, that the guest is entered, or that
  any loop ends. Nor that the processors' agreement ends: the bootstrap processor gives up after
  its time limit, but the others wait for its answer without one.
- **The other processors.** Every theorem speaks of one processor. That the processors start
  together or not at all is `hw_agree`'s, in the assembly layer. That a stop stops all of them is
  `stop_machine`'s, and that of `handle_exit`'s checks of `hw_stopping` at INIT and SIPI exits,
  which no contract covers (`hw_stopping`'s contract gives its answer no meaning). Nor does any
  contract cover the wait at a SIPI exit under a hypervisor: time is not part of the state that
  the contracts speak of, and `hw_wait`'s contract says nothing. Nothing proves
  that two processors' hypervisors leave each other alone, or what a processor's guest can do to
  another processor through their shared memory, their local APICs or their caches.
- **A clone of a running machine.** `copied_whole` (`crates/rv_shell/proofs/Clones.antt`) follows a clone's job from its first step to its end. It takes as given
  that nothing else changes the job between two steps, but for a cancel, and that the copy's network ring is not reset before the copy runs. That
  a processor really took the registers that it was handed is its own word in shared memory, which no contract covers. Nor is it proved that
  the copy's processors, devices and clock go on as the first machine's would, or what the program in the guest does that gives the copy its new
  identity. `tools/vm-clone.py` tests these, with both machines looked at from the inside and on the wire: in QEMU only, and `check-all.sh` does not run it.
- **A machine that is saved and brought back.** The theorems over all the steps of a save, a resume and a restore (`saved_whole` in `crates/rv_shell/proofs/Saved.antt`, `entered_whole` in `Turns.antt`) take as given that nothing else changes the job between two steps, that the drive has
  what it was given, and that an image stays as it is while it is read. A discard is proved step by step only. That the saved registers are the processor's, and that a processor took them, is trusted as for a clone;
  and the clock's words in an image are checked for their form only. `tools/vm-suspend.py` tests the rest, with QEMU started anew in between, and killed in every phase of a job that can be hit (some are over in one step); it runs in QEMU only, and not in `check-all.sh`.
- **A machine that starts again as it asked.** It is proved that this makes no machine run that did not, and nothing while there is a job (`start_again`). That only
  the reset's byte asks for it, and that the machine comes up again, is tested (`tools/vm-reboot.py`, `tools/test-regress.sh`).
- **The CD drive and the firmware.** Proved is that what `serve_cd` puts in the drives' buffer for a machine is what the volume in its CD drive holds, at the sectors that were given,
  that nothing of the area is changed by that, and that no more than the buffer's place goes to the machine and to nobody else. Not proved, but tested (`tools/vm-iso.py`): that
  these are the sectors that the machine asked for, what the device says of itself, that a machine starts with the firmware when it should, and that a volume in
  a CD drive is not written, deleted or attached meanwhile. That the CD drive of a suspended machine stays as it is, is proved (`change_cd`). Nothing is said of the firmware itself: it is a guest.
- **INIT and SIPI.** That `waiting` and `started` are what INIT and a SIPI would do to a
  processor rests on reading the SDM and the model's `Regs-afterInit`. No theorem ties them to
  the model's delivery of INIT and SIPI. The model's checks of the guest's state at the
  VMRESUME that follows them, or that follows `halted`, are not shown to pass either (see
  "Later entries, guest side").

### Limits

- Devices are confined only by an IOMMU that ratvisor can use: with four-level tables and pages of
  2 MiB and 1 GiB, at most four units with their registers in the same 2 MiB below 4 GiB, and not in
  use by the firmware already. Otherwise a guest's devices reach any memory by DMA, the hypervisor's
  included. Interrupts are not remapped, so a device can send any interrupt to any processor. The
  guest itself has no IOMMU to use.
- Volumes: on NVMe or USB only, at most 128 of up to 16 GiB, in one partition of which up to 1 TiB is used. While a volume's
  sectors are read or written the shell and the machines' network wait. If the drive does not answer a command, that is 30 s and
  the time that the drive then takes to stop. A machine's request can take many commands, and each one that is answered in time starts the 30 s
  anew, so there is no such limit for a request or for a command of the shell. On a USB disk the 30 s are for a command with its data, its
  answer, and the question why it was refused, and up to 5 s follow in which the controller lets go of the disk; and before it up to 30 s
  for what a machine asked of the same disk. If the controller does not let go, ratvisor stops it, with all that is
  plugged into it, until the next start. A USB disk that neither flushes nor says that it has nothing to flush cannot
  have volumes. Machines' own partitions on USB disks are known again by their place and size only, not by a name. After
  a failure the volumes are loaded again before the next
  request, which can wait as long.
- An NVMe drive that neither answers nor stops is not used again until it has stopped. The machines are told that their requests
  failed, those that it had and each new one, but the buffers that it had are kept from any other use, as it may still reach for
  them. Volumes on it cannot be used meanwhile. ratvisor looks again and again whether it has stopped, and then sets it up anew.
  Proved is that after each look at the drives no request in the table waits for a drive that the table has as hung. Not proved is that a drive
  that does not stop is written down there, which is tested; that it is looked at again; that each request ends; or that a drive that says it has stopped has.
- With the shell, ratvisor keeps 18 MiB more of memory for itself, for the volumes, also without any.
- Screen: `rv_screen` shows one console row per `rv_serial::put_text` call and cuts any line longer
  than the screen's columns rather than wrapping it. What appears
  on the screen is outside the proofs (which cover only that `hw_put_dots` stays inside the frame
  buffer and that every `put_text` call sends a text that ends in CRLF); `tools/test-screen.py`
  checks decoded QEMU framebuffers.
- Screen mode: `ratvisor-shell.efi` sets the UEFI graphics mode (`choose_mode` in `boot/efi_stub.S`,
  which is assembly, so not proved): the largest of the panel's shape, at most the panel's own size and
  3840×2160; without one of that shape, the largest that fits; and if the firmware publishes no EDID, or
  only a damaged one, the largest of at most 1920×1080, or its own mode if that has more pixels. The cap of
  3840×2160 holds for the firmware's own mode too: firmware that starts in 4096×2160 and publishes no EDID
  gets 1920×1080. If the mode is refused, or is not as the firmware said, the firmware's own is set again; if
  that fails too, ratvisor uses no screen, only the serial port. The EDID is that of the first
  display that the firmware names: with a second display it may be another's than the one that shows
  the shell. That the mini PC's firmware publishes its panel's EDID and has a 3840×2160 mode has yet to be
  confirmed there: only QEMU was tried. From 1400 rows of pixels on,
  characters are doubled, so a 4K screen has 240 columns and 67 rows, as 1920×1080 has. It gives the
  firmware its own mode back when the shell closes. ratvisor is not told the shape of that one, so if it is another than the shell's,
  ratvisor draws nothing more from `system boot` on: why it stops the machine, if it does, is then only on
  the serial port. If the mode was never changed it goes on drawing, but a system that sets a mode of its
  own later makes that wrong, as it does under `ratvisor.efi`. `ratvisor.efi` leaves the mode alone: the boot loader that starts it
  goes on drawing in it. How fast a 4K screen scrolls on a real machine was not measured: its frame buffer is
  mapped uncached.
- A screen that was unplugged: nothing notices that it is back. Ctrl-L has the firmware's graphics driver
  set another mode and then the shell's again (`renew_screen`), and ratvisor draws the screen from what it
  keeps, once the stub has checked that the mode, the frame buffer and its shape are what they were. Before the
  firmware is asked, ratvisor waits until no processor is in the middle of a character (`screen_off`): that
  rests on the order of the shared counters, which is neither proved nor tested under a race, only that the
  request waits as long as a character is not finished. That is
  tested in QEMU, where the mode is lost but there is no link to a panel. That a real machine's driver
  starts the link again after its plug was out has yet to be confirmed on hardware, and another monitor
  than at the start was not tried.
- Shell Tab completion does not complete volume names (which would require drive reads), numeric slots, new
  names (`NAME`/`NEW`), sizes, sectors, ports, or free text, and does not provide mid-line cursor editing,
  candidate cycling, double-Tab state, or completion inside a guest console (where Tab is sent to the guest).
- Virtual machines:
  - one disk each. The small Ubuntu has no systemd, and what `vm create` puts on a root drive is that one, not the cloud image;
  - at most 64, on every processor but the bootstrap processor, with at most 16 virtual
    processors on each;
  - network cards other than the Intel ones above, and disks that are on neither NVMe nor USB, go through the firmware's drivers, one request
    at a time, which is slower. A disk or card that the firmware has no driver for is not there for
    them. Of NVMe drives ratvisor takes four at most, and the firmware has no use of them until
    `system boot`;
  - no machine can reach another but through a [switch](#switches-vlans-routing-and-bridging), which has limits of its own;
  - by IPv6, the network outside has to advertise a /64 in which hosts make their addresses: there
    is no DHCPv6. ratvisor does not ask first if another host has its address. Packets with
    extension headers, fragments with them, are dropped;
  - starting a machine clears its memory first, on one processor, whose other virtual processors
    wait meanwhile;
  - the clock of the day is the firmware's at the start of ratvisor, taken as UTC if the firmware
    does not say its time zone.
- S3 suspend ends the hypervisor: the firmware resumes the OS natively.
- The EPT's memory types are the MTRRs' as the firmware left them when ratvisor started, and
  the EPT combines them with the guest's PAT (its ignore-PAT bit is clear). The guest's later
  writes to the MTRRs go to the processor, where under EPT they change nothing. A piece of 2 MiB
  (or 1 GiB from the fifth gigabyte up) with more than one type is uncacheable, which is correct
  but slow for the memory in it that could be cached; so are the first 2 MiB while the fixed
  ranges are on. Where variable ranges overlap with types that the SDM leaves undefined, ratvisor
  takes uncacheable. The theorem of the model's answer covers write-back memory only.
- Nothing is mapped above 512 GiB, device memory included. A guest that touches memory there,
  such as a 64-bit PCI BAR that the firmware placed high or the memory of a large NUMA machine,
  stops the machine. Every run so far was on a processor with 39 physical-address bits, where
  512 GiB is the whole space.
- The processors:
  - Where ratvisor runs under a hypervisor, a processor other than the bootstrap processor that
    halts with interrupts off is parked in the wait-for-SIPI state (see "What it does"). Unlike a
    halted processor, it ignores NMIs and SMIs, and a SIPI with no INIT before it starts it:
    - Linux sends NMIs by the all-but-self shorthand also while processors are offline (to stop
      the others for kdump or kgdb). It ignores an NMI on an offline processor, so it loses
      nothing.
    - SMM firmware that waits for every processor at each SMI (EDK2's traditional
      synchronization, its default) waits out its time limits, about 2 s with EDK2's defaults,
      on every SMI while a processor is parked. OVMF's SMM build does not wait (it uses relaxed
      synchronization), and the tested OVMF has no SMM.
    - On Intel processors EDK2 sends a second SIPI 200 µs after the first. A processor that
      parked again before it came would start a second time, at the firmware's wakeup page,
      whose old contents the firmware may have put back by then. Under KVM a processor that
      OVMF starts at ExitBootServices halts again 2.1 to 20 ms later, and while the host's disk
      was busy the second SIPI came 12 to 21 ms after the first (measured, see "Runs"). Three
      of seven processors started twice, never parked again, and one of them then missed
      Linux's SIPI. Since then a processor waits 2^27 time-stamp-counter cycles in the
      hypervisor at a SIPI exit, and the host drops a SIPI that comes meanwhile (see "What it
      does"). A second SIPI later than that wait would still start a processor twice. The wait
      also delays every start of a parked processor, by 113 ms on the test machine.

    Where ratvisor runs on the processor itself it parks no processor and does not wait, and
    none of these apply.
  - Only HLT parks a processor. A processor that the guest leaves in MWAIT is started by INIT
    and SIPIs as the guest sends them, and under nested virtualization a SIPI can then be lost
    as described above. QEMU/KVM gives the guest no MWAIT unless asked to (`-overcommit
    cpu-pm=on`).
  - With `-overcommit cpu-pm=on`, a multi-processor guest does not boot under ratvisor: the
    processors that the firmware starts stay halted. The QEMU/KVM host does not take the guest's
    activity state from ratvisor's VMCS where its processor halted on its own. Boots with one
    processor work.
  - INIT does not reset the local APIC as it would without the hypervisor: in VMX non-root
    operation INIT only causes an exit. The firmware and Linux program the local APIC again when
    they start a processor.
  - INIT to the bootstrap processor resets the machine. Without the hypervisor it would run the
    firmware again from its start. Linux does not send it: a kdump kernel that starts on another
    processor is told to leave the bootstrap processor alone (`disable_cpu_apicid`), since on
    hardware that INIT resets or hangs the machine.
  - CPU hot-plug is not supported, and not detected: a processor added after the start would run
    outside VMX, with all of memory, the hypervisor's included, open to it.
  - The hypervisor's memory is one region at 0x10000000, on whichever NUMA node holds that
    address. Every processor's VMCS, tables and stack are there, however far from its node.
  - A processor that stops the machine before the processors agreed to start (code 0x105:
    VMCLEAR or VMXOFF refused) halts alone, in VMX operation. The others halt on their way back
    to the firmware, unless they are back there already. Where the bootstrap processor is, the
    stub waits for ever for the halted processor (which INIT cannot start while it is in VMX
    operation), saying every ten seconds that it still waits: the firmware never goes on.
  - The stub waits for every other processor to come back from the hypervisor, as a guest or
    not, for as long as it takes, and says every ten seconds that it still waits. A processor
    that never comes back holds up the boot there.
  - The stub starts the other processors with `StartupAllAPs` without waiting for them. The PI
    specification lets firmware refuse that after the ready-to-boot event, which precedes every
    boot option. OVMF does not refuse it; firmware that does boots on without the hypervisor.
  - The agreement waits for 10^10 ticks of the time-stamp counter; on a processor whose counter
    runs at 1 GHz or less that is 10 s or more.
- Other exits stop the machine or fault in the guest:
  - RDMSR and WRMSR of MSRs outside 0-0x1FFF and 0xC0000000-0xC0001FFF raise #GP, even where the
    processor has the MSR;
  - task switches and TDCALL stop the machine.
- The guest cannot load microcode. IA32_BIOS_UPDT_TRIG (0x79) is not in the bitmap, and in VMX
  non-root operation the processor ignores a WRMSR to it, with no exit and no fault. ratvisor itself
  can load one at each boot, on Intel's processors, from the file `\EFI\ratvisor\microcode.bin`; without it the machine
  keeps the firmware's microcode. No microcode comes with ratvisor. [docs/MICROCODE.md](docs/MICROCODE.md) says how to get the
  file, install it and check that it was loaded; it has not been tried on a real processor yet.
- A few values differ from bare metal:
  - CPUID hides the features that the table lists, and leaf 0xD's sizes follow XCR0 | 7;
  - CR0.NE is fixed to 1, and clearing it raises #GP;
  - the VMX capability MSRs can still be read, although CPUID shows no VMX.
- The firmware must not be in x2APIC mode, and ratvisor does not check this. On such firmware it
  starts anyway: the guest finds x2APIC hidden but on, and cannot turn it off, since writes to
  IA32_APIC_BASE get #GP.
- The guest can stop the machine on purpose, for example by reaching for the hypervisor's
  memory. It can also slow the machine through the MSRs that the bitmap leaves to it, which stay
  in effect while the hypervisor runs: for example the MTRRs, SPEC_CTRL, and the P-state and
  clock-modulation controls.
- An NMI that arrives while the hypervisor runs is dropped. Until the first exit the hypervisor
  runs on the firmware's page tables, GDT and IDT.
- A reset goes through port 0xCF9, then the keyboard controller. If both fail, the machine
  stops (code 0x103): INIT, which VMX root operation blocks, cannot reset it.
- rv_serial stops waiting after a million polls of the port and sends the byte anyway. The
  assembly layer's own output (the stub's messages, and the host's fault and stop messages)
  waits for the port without a bound.
- What the proofs do not promise, each shown by a mutant that `tools/mutants.sh` expects to
  survive:
  - that anything ends: the proofs give partial correctness only, so a wait on the serial port
    that never ends would meet every contract;
  - that the hypervisor ever starts. The primitives let the processor refuse any VMX
    instruction, or find the guest's state invalid at the first entry. The contracts say only
    that ratvisor goes back to the firmware exactly when it ends with VMX off. They do not say
    that it tries to leave VMX: a `leave_vmx` that gives up at once and stops the machine meets
    them;
  - that a handled exit lets the guest go on. A handler that stops after every CPUID, or at every
    HLT, meets the contracts. In the code, besides the stops that the table gives INIT to the
    bootstrap processor (GUEST_RESET, 0x103) and INIT or a SIPI while another processor stops the
    machine (MACHINE_STOPPING, 0x109), the handler stops in two cases:
    - the processor refuses a VMREAD or VMWRITE;
    - after CPUID, XSETBV, INVD or a HLT that halts, the guest's next instruction would be at
      an address the processor does not take (BAD_GUEST_RIP, 0x107).

    After an MSR access or a load of CR4, the contracts fix the stop code at VMCS_FAILED
    (0x106), but not its cause;
  - that the processors start. A processor that says it is not ready when it is keeps all of
    them from starting, and meets the contracts. So does one that counts the variable MTRRs
    wrongly, as 256 or more, and refuses itself. So does one that skips the check of the
    activity states (IA32_VMX_MISC bits 6 and 8) and then fails at the entry after its first
    HLT or INIT;
  - that a stop stops every processor. A processor's INIT and SIPI exits do not see the other
    processors, so the contracts cannot say that it stops when another stops the machine (two
    mutants);
  - that a SIPI exit under a hypervisor waits before it starts the processor. Time is not part
    of the contracts' state, so a SIPI exit that does not wait meets them (one mutant);
  - what the serial port prints (including `render_report` printing `free_mib` where `allocated_mib` belongs,
    and `list_candidates` listing Tab-completion candidates with one space instead of two);
  - that the rings of a machine that starts begin anew. `start` leaves word of it as it clears the
    machine's shared words, and what it writes there is not part of its contract (one mutant);
  - that the shell's processor takes nothing out of the shared words but whether a ring begins anew. Its
    contracts say it for each look at a ring (`TookAnew`), and of its whole work on the disks and the
    network only that it may take something out;
  - that a guest's reset resets the machine. Devices are not part of the state that the
    contracts speak of, so the contracts can bound which ports `reset_machine` writes, but not
    that it writes them or what it writes (two mutants show it).

## License

ratvisor is free software: you can redistribute it and/or modify it under the terms of the GNU
General Public License, version 3, as published by the Free Software Foundation (`LICENSE`). It
is distributed in the hope that it will be useful, but without any warranty; without even the
implied warranty of merchantability or fitness for a particular purpose. See the license for
more details.

It is built with the Rattle toolchain and proved against the x86 model of the Rattle repository,
which are under the Apache License 2.0 and are not part of this repository.
