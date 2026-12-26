# ratvisor hardware compatibility list

Start with the [host requirements](#host-requirements) for either EFI image. If you want to run
virtual machines from the shell, also check [Ethernet](#ethernet) and
[storage and USB](#storage-and-usb). A diskless VM can run entirely from memory.

## What has run

These are the project's [physical test reports](README.md#on-a-real-machine) and
[QEMU results](README.md#4-runs). A successful boot covers the configuration tested. A PCI ID
in a driver means the driver will consider that device.

| System | Result | What was observed |
|---|---|---|
| Intel Core i5-13420H mini PC | Booted on hardware | Ubuntu ran under ratvisor on all 12 logical processors. The CPU offline and online test passed. An earlier shell build ran a diskless VM with networking. The report does not identify the NIC or driver. |
| Same mini PC with VM disks on a USB stick | Booted on hardware | Three VMs (1, 2 and 3 processors) ran on the mini PC, two of them with disks on the USB stick, using ratvisor's own USB driver. With an earlier build, a stick hung when two VMs booted from it, and as well when Linux alone made the same reads. |
| Intel Celeron N5095 | Rejected | The processor lacks AVX, AVX2, BMI1 and BMI2. Ubuntu continued without ratvisor. |
| QEMU/KVM, q35, OVMF, `-cpu host` | Tested in emulation | Runs covered 1–12 logical processors and 1–4 NUMA nodes. Enable nested VMX. Avoid `-overcommit cpu-pm=on` for multiprocessor guests. |

## Host requirements

| Component | What to check |
|---|---|
| CPU | Intel x86-64 with VT-x enabled, EPT, unrestricted guest, XSAVE state up to 16 KiB, AVX, AVX2, BMI1 and BMI2. See [Build and run](README.md#build-and-run) for the full VMX requirements. |
| Firmware | Boot in UEFI mode. The supplied images are unsigned and require Secure Boot off. Firmware must leave the local APICs in **xAPIC** mode. ratvisor does not detect an incompatible x2APIC handoff. |
| Processors | UEFI MP Services must report all logical processors enabled, at most 512, and allow nonblocking `StartupAllAPs`. Shell VMs need at least one processor besides the bootstrap processor. |
| RAM | UEFI must allow the [hypervisor reservation](boot/layout.h) at `0x10000000` (4 MiB for 1–4 logical processors, 6 MiB for 5–8, 8 MiB for 9–12, 10 MiB for 13–16). For shell VMs, plan on more than 6 GiB total. The [stub](boot/efi_stub.S#L190) needs contiguous space for a pool above 4 GiB. |
| Address space | RAM and device registers used by the guest must be below 512 GiB and within the CPU's physical address range. Check high PCI BAR placements on large systems. |
| Display and console | For screen output a [UEFI graphics mode](boot/efi_stub.S#L588) must provide a 32-bit RGB or BGR framebuffer at least 672 × 224, entirely below 512 GiB. Diagnostics also go to COM1. |

**DMA protection is a separate check.** Enable VT-d if available and read the startup message
about device confinement. ratvisor needs four-level translation, 2 MiB and 1 GiB pages, and at
most four remapping units with registers in the same 2 MiB region below 4 GiB. Firmware must
have left the units unused. Without a usable IOMMU, devices can reach hypervisor memory.
See [limits](README.md#limits) for interrupt routing, S3 suspend and CPU hot-plug.

## Ethernet

On Linux, run `lspci -nn -d 8086::0200` and match the bracketed vendor and device ID below.
For example, `[8086:125e]` is an I221-V. The [UEFI stub's PCI list](boot/efi_stub.S#L1814)
determines eligibility for [ratvisor's Ethernet driver](crates/rv_nic/src/lib.rt).
Model names follow the Linux [igc](https://github.com/torvalds/linux/blob/master/drivers/net/ethernet/intel/igc/igc_hw.h#L18-L33)
and [igb](https://github.com/torvalds/linux/blob/master/drivers/net/ethernet/intel/igb/e1000_hw.h#L16)
device definitions.

| Intel controller | PCI vendor and device ID | Test evidence |
|---|---|---|
| 82576 | `8086:10c9` | Native driver transferred traffic in QEMU |
| I220-V | `8086:15f7` | Recognized |
| I221-V | `8086:125e` | Recognized |
| I225-LM, I225-V | `8086:15f2`, `8086:15f3` | Recognized |
| I225-I, I225-IT | `8086:15f8`, `8086:0d9f` | Recognized |
| I225-K, I225-K2 | `8086:3100`, `8086:3101` | Recognized |
| I225-LMvP | `8086:5502` | Recognized |
| I226-LM, I226-V | `8086:125b`, `8086:125c` | Recognized |
| I226-IT, I226-K, I226-LMvP | `8086:125d`, `8086:3102`, `8086:5503` | Recognized |

**Recognized** means the PCI ID matches, with no successful run documented for that model.
Connect the cable before boot. The stub considers up to eight eligible cards and takes the first
with a link. Its register base must be 64 KiB aligned and below 512 GiB.

If the stub selects no native card, it looks for a linked card through UEFI Simple Network
Protocol. This may require enabling the firmware network stack. QEMU's virtio-net and e1000e
worked through this path. In the shell, `net status` shows who drives the card, frame counts for the
native driver and whether the router has supplied an address.

## Storage and USB

For a persistent VM disk, UEFI must expose a writable GPT partition with **512-byte logical
sectors** and the [unique partition GUID for that VM](README.md#the-shell-and-its-virtual-machines).
Booting the USB image alone does not exercise ratvisor's USB driver.

| Device | How the shell uses it | Evidence and limits |
|---|---|---|
| [NVMe](crates/rv_nvme/src/lib.rt) | Takes up to four eligible drives containing VM disks, including all other partitions on each drive, until `system boot`. | Tested in QEMU. The [controller checks](boot/efi_stub.S#L1196) include 64-entry queues, 4 KiB pages and doorbell spacing up to 1 KiB. Other drives stay with firmware. |
| [Volumes](docs/VOLUMES.md) on NVMe | Uses the partition whose unique GUID ends in 40, on an NVMe drive as above, which ratvisor takes until `system boot`. | QEMU's NVMe drive only, with scratch files. Not tried on a real drive. |
| [USB mass storage](crates/rv_usb/src/lib.rt) | Takes one xHCI controller with a VM disk and all devices attached to it. The driver uses USB Bulk-Only Transport and accesses only the first logical unit of each disk. | USB 3 disk tested in QEMU. If the driver cannot find all expected disks within 15 seconds, it returns the controller to firmware. |
| USB hubs and keyboards | On that controller the driver handles hubs up to five deep and boot-protocol keyboards with a US layout. | Up to 16 device slots including hubs. Run `system usb` to see the devices or confirm firmware owns the controller. |
| SATA and other firmware-managed disks | The stub uses UEFI Block I/O, one request at a time. | Availability depends on the installed firmware driver. |

For a first hardware test, follow the [USB boot guide](README.md#3-try-it-on-a-real-pc-from-a-usb-stick)
and start with a diskless VM. Prefer a USB SSD for disk-backed VMs. In Ubuntu on the project's
USB image, run `sudo ratvisor-evidence` to confirm that ratvisor actually started.

## Reporting a result

Include the ratvisor commit, EFI image, PC or board model, firmware version, CPU, RAM and
device IDs from `lspci -nn` or `lsusb`. Say whether the test ran on hardware or in QEMU,
which driver `net status` or `system usb` reported, and what worked or failed. For a boot failure, include
the last messages and stop code or a photo of the screen.
