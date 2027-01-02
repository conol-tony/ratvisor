# Changelog

## 0.2.0 (unreleased)

Still a research preview: do not use it in production. This entry has the network, clones of running machines, saved machines and the microcode updates so far.

### Switches, VLANs, routing and bridging

New, and described in the [README](README.md#switches-vlans-routing-and-bridging):

- **Machines can have each other.** `net switch` makes a virtual switch, `net plug` puts a machine in one of its VLANs, and `net trunk` in up to
  eight with 802.1Q tags. `net unplug` pulls the cable of a running machine. There are up to 8 switches. A new machine is `private` as before: NAT, and no other machine.
- **ratvisor can be a VLAN's router.** `net gateway SW VID CIDR local|route|nat|both` gives a VLAN a DHCP server and a gateway, which leads to
  other VLANs of that switch, outside by NAT, to both or to neither. There are up to 16. Forwards lead to such machines too.
- **A switch can have the network card.** `net uplink SW access VID` or `trunk VIDS` bridges its VLANs to the network outside, where the machines are
  then seen with their own card addresses. NAT and forwards are not possible beside it. Only an Intel 82576 (QEMU's `igb`) can do it: the I220 to I226 cannot yet.
- **It is kept.** On an area with an inventory, switches, ports, gateways, forwards and the uplink are as they were after a restart. On an area of 0.1, or with
  none, they work until ratvisor ends, and each command says so; there is no uplink then.
- `net ports`, `net switches` and `net status` show it. `net status` also says why an uplink is shut, and how many frames were refused from the wire or lost on
  the way to it; and of the network card its role as it is set and as it is now, its device and vendor, and its link. `system report` has the same, and a new section `switches:`.

What changes for those who have 0.1:

- **A forwarded port refuses more.** A connection from outside to a forwarded port keeps its place in the table until 120 s after its last packet, so that nobody can take over
  another's. If all 16 places that a new connection could have are held in this way, it is refused.
- The commands `net switch`, `net unswitch`, `net switches`, `net ports`, `net private`, `net plug`, `net trunk`, `net unplug`, `net gateway`, `net ungateway`, `net uplink` and `net unuplink` are new.

Limits that matter most:

- **A VLAN is one domain of trust.** ratvisor holds a machine to its card's address and its VLANs, not to its IP address towards others in the same VLAN, and does
  not stop false DHCP, ARP or IPv6 router messages there.
- There is no spanning tree: a VLAN that also meets another by a second way outside makes a loop.
- Machine *N*'s card has the same address on every ratvisor, so two of them must not be bridged into one VLAN with machines of the same number.
- Routed networks have IPv4 only. There are no rules for single ports or addresses between them.
- Tested in QEMU, with the other end of the cable in a test. No real card and no real switch has been tried.

What is proved is in the README, with what is only tested. The network has three crates for it now, `rv_switch`, `rv_nic` and `rv_net`. All nineteen
crates meet their contracts, which assume 169 primitives in assembly.

### Clones of running machines

- **`vm clone VM NEW` of a machine that runs forks it**: the new machine has a copy of its memory and its disk, and goes on from the same moment with a card address, a name, a
  machine ID and IP addresses of its own. In 0.1 only the disk was copied; that is `vm clone VM NEW cold` now, and `NEW` is stopped then.
- It needs an area with an inventory (`stor upgrade` for one of 0.1), as much free memory as the machine has, processors of one kind, and `ratvisor-clone-id` in the machine. **An Ubuntu that an
  older ratvisor put on its drive does not have that program**, and such a machine is refused. SSH host keys are the same in both. See [docs/VOLUMES.md](docs/VOLUMES.md).
- **On P and E cores** (Intel's 12th generation and later) `vm start` now uses the P cores first, so that a machine can be cloned and saved. The E cores are idle until each P core processor has 16 virtual ones, so
  machines share P cores sooner than before. Before this almost any machine could be refused there (`its processors are not all of one kind`), also one on P cores alone.
- **An image that was saved before this** goes on if the core that had the shell then has row 0 in the hardware feedback table (CPUID leaf 6, EDX from bit 16 on), as the first core of an i5-13420H has. One that was saved
  with another row there is refused with `unsupported CPU or ABI`, and is kept.
- Tested in QEMU, which has one kind of processor, and P and E cores in a compiled test; not on a real computer yet.

### Machines that are saved with their memory

- **`vm suspend VM` saves a machine that runs, with its memory, and `vm resume` has it go on from there**, also after a restart of the computer. `vm restore IMAGE NEW` makes a machine that goes on from an image and keeps
  the image, so that it can be used again. `stor images`, `stor image` and `stor discard` show and remove images; `vm job` and `vm cancel` are for these as for clones.
- It needs an area with an inventory, a disk that is a volume or none, at most 15 GiB of memory and as much room on the drive, and processors of one kind. It goes on only on the same kind of processor. See [docs/VOLUMES.md](docs/VOLUMES.md#machines-that-are-saved-with-their-memory).
- **An image holds what was in the machine's memory, and is not encrypted.**
- Tested in QEMU only, with the power cut in every phase that can be hit; not on a real computer yet.

### Reboot and shutdown in machines

- **`reboot` in the small Ubuntu starts the machine again.** It only halted before. `shutdown` is there too, and an ordinary user is told that only root can do these.
- A machine asks for it at port `0xcf9`, as a PC is reset, and ratvisor starts it then. One that crashes or halts stays stopped. In the cloud image `reboot` still ends in a halt.
- An Ubuntu that is on a drive already keeps its old commands: [docs/VOLUMES.md](docs/VOLUMES.md#new-commands-for-a-machine-from-before) says how to add the new ones.

### Systems from an ISO image

New, and described in the [README](README.md#a-system-from-an-iso-image):

- **A machine has a CD drive.** `stor attach VOL VM cd` puts a volume with an ISO image in it, and `stor detach VM cd` takes it out. It needs an area with an inventory.
- **A machine can start by UEFI firmware**, which is EDK2 with a few drivers for ratvisor: with a CD in the drive, or if its disk has a system of its own. Ubuntu's server installer
  runs from its ISO on the machine's console, and the installed system starts from its volume. The file `uefi` has to be made (`tools/make-firmware.sh`) and be beside `vmlinuz`.
- **What changes:** a volume with a GPT that is not the cloud image's started the small Ubuntu from memory before. It starts by the firmware now, if `uefi` is there.
- A disk image for a USB stick has to be made anew, with an `initrd` that `tools/make-guest.sh` made from this version: an older one lacks the `reboot` and `shutdown` below.
- Such a machine cannot be suspended or cloned as it runs yet. Tested in QEMU only.

### Contracts that say more

Nothing that a user sees is different.

- **What ratvisor has written down of each NVMe drive is in the proofs now**: not used yet, works, did not start, or hung, which is told to stop and did not. It was in a shared word, of which the
  proofs know nothing, and is in the table of the requests now (`Slots`). Proved is that `drive_hung` says yes exactly if the table has the drive as hung; that each step which gives a drive a command, takes an answer
  or waits for the volumes' area leaves a hung drive hung; and that after each look at the drives no request waits for one. **Not proved** is that a drive that does not stop is written down as hung,
  which a compiled test shows for one such drive; that a hung one is looked at again; and that a drive that says it has stopped has.
- **The address outside is the lease's.** `outside_address` only promised a number below 2³², so one that was always 0 would have passed
  ([#2](https://github.com/conol-tony/ratvisor/issues/2)). For IPv6, `outside_six` is given the time, and is the link's address, or 0 exactly if its time or the router's is over then. That the
  time that it is given is the time now is not proved, as the contracts have no clock.

### Microcode

- **Microcode updates at boot, on Intel's processors.** If `\EFI\ratvisor\microcode.bin` is there, each processor loads the newest update of it that is meant
  for it, before any guest runs, and ratvisor says which revision runs then. Which one is chosen is proved; the load itself is assembly, and trusted. If there is no
  usable newer update, ratvisor goes on with the firmware's microcode and says so. It says if the file is damaged, and still loads a whole and valid update that
  it found before the damage. No microcode comes with ratvisor, and AMD's processors, on which it does not run, are only recognized. Not tried on real hardware
  yet. See [docs/MICROCODE.md](docs/MICROCODE.md).

## 0.1.0 (unreleased)

The first release. **It is a research preview: do not use it in production.** It can hang the machine or lose
data, and it takes over devices of the machine that it runs on.

### What it does

- Runs up to 64 virtual machines on a bare Intel PC, with no operating system under it, each with 1 to 64 virtual
  processors, its own memory, a disk, and a network (NAT for IPv4 and IPv6, with forwarded ports).
- Has a shell on the screen and the serial port, with a console for each machine. Its commands are in the groups `vm`, `stor`,
  `net` and `system`; machines and volumes have names, and Tab completes them. `system report` sums up the state.
- Keeps the machines' disks as copy-on-write volumes on an NVMe drive or a USB disk, so that a machine is cloned
  without copying its disk.
- Drives NVMe drives, USB disks and keyboards, and Intel I220 to I226 network cards by itself; the firmware's drivers serve for others.
- Chooses the screen's mode, up to 3840×2160, and sets it again on Ctrl-L after a screen was unplugged.
- Can also run under one system that is already there (`ratvisor.efi`).

### What is proved

- All sixteen Rattle crates (about 22,900 lines) meet their contracts, as partial correctness. The proofs assume the
  contracts of 165 primitives in assembly, and no proof lists an axiom, a hole or an assumed declaration.
- There are 1490 mutants: small bugs put into the code on purpose, and controls. 1371 are to be refused by the proofs, and 119 to
  survive: 101 are outside what the proofs claim, 2 are no bugs, and 16 only change a comment. All were run, and each did what the list says.

### The fifth round of proofs

Bugs that it found, now fixed:

- A disk read could copy more to a machine than the machine had asked for, if it changed its request meanwhile: what another
  machine's request had left in the buffer. What is copied is now at most what was asked for and at most 128 KiB, on
  the drives' path, the volumes' path and the firmware's path. A request to a drive that hangs copies nothing to the machine
  but its status.
- A read's data, and the status, could go to memory that the machine's driver had given only to be read. Now each part has
  to be marked for the device to write, or the request is refused.
- A driver's reset of a disk or network ring could be lost if it came while the ring was being served. It is now handed over in one step.
- The end of a request that was under way when its driver reset the ring went into the ring that came after, whose first place it
  used up. Each request now has the number of its ring, and one of an earlier ring is dropped. A reset also waits until
  ratvisor is done with the ring that was, and only then clears its interrupt: the next driver could find one that was not its own.
- A request whose last descriptor has no room, not even for the status, got a byte there. It is now refused.
- The connections of a deleted machine stayed, so that the next machine with its number got what still came for them.
- One failed write on NVMe reached the machine as an error at once. A failed request is now given again, three times at most.
- The DHCP client could read an option past the message's end, and took answers from another server than the one it had asked. A
  neighbour's IPv4 card address could be one that is for many.

What is proved in addition:

- what a machine is told of a request's end, and that a request ends once;
- which connection a packet from outside is for, and the headers of what goes out;
- that a machine's memory is cleared before it starts, and that the pool goes back only once no machine has memory;
- which processors an interrupt reaches, that the most urgent goes first, and what a virtual processor goes on with;
- that a typed line is obeyed, and why a command failed;
- that a request to a volume is done on the volume of the machine that asked, for as many bytes as its descriptors have, read or written, and what became of it is what the
  machine is told;
- that a USB disk's command is written where that disk has its own, and nothing of another disk's memory changes with it;
- that a step of the network leaves the notes of all earlier copies as they were.

What was given up when the round was merged with the volumes, the USB work and the shell of the main branch, as not all that both sides had was
kept:

- **More is trusted.** The round assumed 100 primitives and the main branch 156; together it is 165. Of the nine that the main branch did not have, seven came
  with the round's contracts or join the two (`hw_buffer_fill64`, `hw_slot_keep`, `hw_vm_ask16`, `hw_vm_put64`, `hw_vm_say`, `hw_word_take`,
  `hw_word_tell`), and two keep the record of the USB controller's memory (`board_new`, `board_put`).
- **What is written for the drives is recorded in another way.** The round's model of the machine had each word that was written to an NVMe queue and
  to the USB controller's memory (`Queued`, `Says`, `WordsOnlyIn`). For NVMe the main branch's contracts of the drive's line are used
  instead (`Proper`, `Gave`, and `nvme_poll`'s `failed`): the primitive that gives a drive a command requires that it is a proper one, and that it writes just that
  one is assumed of it, not proved. For USB there is a record again (`Board`), of what `rv_usb`'s own code writes. It does not have what the controller
  itself writes, nor what the primitives of the volumes' area write there (`stick_send` and the like), whose own contracts say that.

Each processor now takes 512 KiB of memory instead of 256 KiB.

### Known limits

- It is not proved that machines are isolated from each other from end to end. The assembly layer, the linked binary, the
  processor and the devices are trusted; so is what devices reach by DMA.
- Not proved: that anything ever starts, ends or goes on, how long it takes, what the screen and the serial port show, and
  that the rings of a machine that starts begin anew.
- Mostly tested in QEMU/KVM. One mini PC (i5-13420H) ran earlier builds. On hardware it has yet to be confirmed that the shell
  comes up in 4K, that Ctrl-L brings a screen back that was unplugged, and how fast volumes on a real USB stick are.
- The images are not signed, so Secure Boot has to be off. The processor needs VT-x, AVX2, BMI1 and BMI2.
- When `vm create` with a root drive fails, the proof says only that there was no room or that the drive was involved, not which.

The README has [all that is trusted](README.md#what-is-trusted) and [not proved](README.md#what-is-not-proved), and the
[limits](README.md#limits).
