# Changelog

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

- All sixteen Rattle crates (about 22,600 lines) meet their contracts, as partial correctness. The proofs assume the
  contracts of 164 primitives in assembly, and no proof lists an axiom, a hole or an assumed declaration.
- There are 1435 mutants: small bugs put into the code on purpose, and controls. 1324 are to be refused by the proofs, and 111 to
  survive: 93 are outside what the proofs claim, 2 are no bugs, and 16 only change a comment. On this code 1102 were run, all of
  14 crates, and each did what the list says. The other 333, in `rv_shell` and `rv_net`, have not been run since the merge.

### The fifth round of proofs

Bugs that it found, now fixed:

- A disk read could copy more to a machine than the machine had asked for, if it changed its request meanwhile: what another
  machine's request had left in the buffer. What is copied is now at most what was asked for and at most 128 KiB, on
  the drives' path, the volumes' path and the firmware's path. A request to a drive that hangs copies nothing to the machine
  but its status.
- A read's data, and the status, could go to memory that the machine's driver had given only to be read. Now each part has
  to be marked for the device to write, or the request is refused.
- A driver's reset of a disk or network ring could be lost if it came while the ring was being served. It is now handed over in one step.
- One failed write on NVMe reached the machine as an error at once. A failed request is now given again, three times at most.
- The DHCP client could read an option past the message's end, and took answers from another server than the one it had asked. A
  neighbour's IPv4 card address could be one that is for many.

What is proved in addition:

- what a machine is told of a request's end, and that a request ends once;
- which connection a packet from outside is for, and the headers of what goes out;
- that a machine's memory is cleared before it starts, and that the pool goes back only once no machine has memory;
- which processors an interrupt reaches, that the most urgent goes first, and what a virtual processor goes on with;
- that a typed line is obeyed, and why a command failed.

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
