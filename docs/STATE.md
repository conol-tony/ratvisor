# A saved machine: the form, version 1

What `crates/rv_state` writes and reads. The intervals and the header's place are frozen in [INTERFACES.md](INTERFACES.md); this
file freezes every field in them. `tools/test-state.py` compares the tables here with the compiled code, byte by byte.

All of it is words of 64 bits, the lowest byte first. "Word" counts from the start of its part. What is not named is 0, and a
reader refuses the state if it is not. No version but 1 is read. **The form is frozen**: a change of any line here is a new version.

| Bytes | Part | Words |
|---|---|---|
| 0–4095 | the header | 512 |
| 4096–8191 | the profile | 512 |
| 8192–532479 | 64 records, one for each processor, 8192 bytes each | 64 × 1024 |
| 532480–1048575 | the devices | 64512 |
| 1048576– | the memory, all of it, in order | |

## The header

| Word | What |
|---|---|
| 0 | `rvstate1` |
| 1 | version, 1 |
| 2 | flags, 0 |
| 3 | the area's ID |
| 4 | the image's ID |
| 5 | the hidden volume of the state, 0–127 |
| 6 | the hidden volume of the root, 0–127 and not that of the state; or 128 for a machine without a disk |
| 7, 8 | the image's name |
| 9, 10 | the name of the machine that it was made of |
| 11 | and its slot, 0–63 |
| 12 | memory in MiB, 1–15360 |
| 13 | how many processors, 1–64 |
| 14 | the root's sectors, 1–33554432; or 0 if and only if word 6 is 128 |
| 15 | the machine's time-stamp counter at the cut, one for all of its processors |
| 16 | who said the rate: 1 CPUID's leaf 0x15, 2 the stub's measure |
| 17 | the ratio: EAX of that leaf, and EBX from bit 32 on, neither 0; for source 2 it is 0 |
| 18 | the crystal: its ECX, 1000 or more; for source 2 it is 0 |
| 19 | the rate that the machine was told when it was made, in kHz, 32 bits and not 0; for source 1 it is ECX · EBX / EAX / 1000, each division rounded down. The machine keeps this one through every image |
| 20, 21, 22 | bytes of the records (524288), of the devices (516096), and of the memory |
| 23, 24, 25, 26 | CRC of the profile, the records, the devices, the memory |
| 27 | CRC of the header, for which this word counts as 0 |

A CRC is CRC32C (Castagnoli) in the low 32 bits, over all bytes of its part, those that are 0 and those behind the last thing that says something too.
It finds accidents. It does not stop anybody who writes the drive.

**A machine without a disk** has one form only: word 6 is 128 and word 14 is 0, as in the image's row of the inventory. The words of the disk among
the devices are then as `rv_vm::start` leaves them, since nobody can change them; they say nothing.

## The profile

What the processors offer, as the machine's guest sees it. It has to be the same, to the last word, on every processor that the
machine is given to, and each of those processors compares it with what it says itself. On a hybrid processor the P and the E cores
say different things (leaves 4, 0x14, 0x16, 0x18, 0x1c and 0x8000_0006 on the one that was tried), so a machine that has both cannot be saved. What differs from one processor to the next (APIC IDs, which core) is written as for the
machine's first processor, and the core's row in the hardware feedback table (leaf 6, EDX from bit 16 on), which no machine sees, as 0.

| Word | What |
|---|---|
| 0 | version of the machine's devices, 1 |
| 1 | the bits that XCR0 can have |
| 2 | the bits that IA32_SPEC_CTRL can have, 0 without that register |
| 3 | the bits that CR4 can have in the VMCS, VMXE too |
| 4 | bits of a physical address, 32–52 |
| 5 | bytes of the vector state with all of XCR0 on, 576–4096 |
| 6 | the secondary controls of the VMCS |
| 7 | how many leaves are listed, 0–146 |
| 8–71 | the parts of the vector state, 0–63: bytes, and where it starts from bit 32 on; 0 for one that is not there, and for 0 and 1 |
| 72–509 | the leaves of CPUID, three words each: leaf and subleaf, EAX and EBX, ECX and EDX, the first lowest, and 0 behind the last. 0 for what is not the same on every processor or at every time: the APIC ID in leaf 1, EDX of leaves 0xb and 0x1f, and EBX of leaf 0xd |

## A processor's record

Record `k` is processor `k`'s. Those past the last processor are zeros.

| Word | What | What it may be |
|---|---|---|
| 0 | `k` | |
| 1 | how it is: 1 it is there, 2 started, 4 halted, 8 with interrupts on when it halted | bit 0 is on; without bit 1, 1. Processor 0 is started, as nobody could start it |
| 2–16 | RAX, RCX, RDX, RBX, RBP, RSI, RDI, R8–R15 | any |
| 17 | XCR0 | bits of the profile, in the combinations that XSETBV takes |
| 18–68 | the guest's fields of the VMCS, below | |
| 69 | long mode: 0x200, or 0 | as EFER and CR0 say |
| 70 | the event that is under way | 0, see "What is put back" |
| 71 | APIC: the timer's deadline by the machine's time-stamp counter, 0 for none | any |
| 72–77 | APIC: **all six** entries of the vector table: the timer's, and 0x833–0x837 (thermal, performance, LINT0, LINT1, error) | 19 bits |
| 78 | APIC: the task priority | 8 bits |
| 79 | APIC: the **spurious-vector register**, 0x80f, with the APIC's switch in bit 8 | 16 bits |
| 80–83 | APIC: the interrupts in service, a bit for each vector | none below 32 |
| 84–87 | APIC: the interrupts that wait | none below 32 |
| 88 | CR2 | any |
| 89–92 | DR0–DR3 | any |
| 93 | DR6 | 32 bits, and as the register reads on the processor that loads it: bits that are always 1 there are 1 (0xfffe07f0; 0x800 without bus-lock traps; 0x10000 without RTM), and bit 12 is 0. Only that processor looks at the latter |
| 94 | STAR | any |
| 95, 96 | LSTAR, CSTAR | canonical |
| 97 | SFMASK | 32 bits |
| 98 | KERNEL_GS_BASE | canonical |
| 99 | TSC_AUX | 32 bits |
| 100 | IA32_SPEC_CTRL | bits of the profile |
| 101–511 | | 0 |
| 512–1023 | the vector state, below | |

The APIC's ID is `k`, and the processor's place in the machine's topology follows from it, so neither is written.

One that is not started waits for its SIPI: words 2–16 and 18–70 are 0 and XCR0 is 1. Its APIC and words 88–100 are kept.

### The fields of the VMCS

| Word | Field | | Word | Field |
|---|---|---|---|---|
| 18 | CR0, 0x6800 | | 57 | GDTR's base, 0x6816 |
| 19 | CR3, 0x6802 | | 58 | IDTR's base, 0x6818 |
| 20 | CR4, 0x6804 | | 59 | GDTR's limit, 0x4810 |
| 21 | DR7, 0x681a | | 60 | IDTR's limit, 0x4812 |
| 22 | RSP, 0x681c | | 61 | DEBUGCTL, 0x2802 |
| 23 | RIP, 0x681e | | 62 | PAT, 0x2804 |
| 24 | RFLAGS, 0x6820 | | 63 | EFER, 0x2806 |
| 25–32 | selectors of ES, CS, SS, DS, FS, GS, LDTR, TR, 0x800–0x80e | | 64 | interruptibility, 0x4824 |
| 33–40 | their bases, 0x6806–0x6814 | | 65 | SYSENTER_CS, 0x482a |
| 41–48 | their limits, 0x4800–0x480e | | 66 | pending debug exceptions, 0x6822 |
| 49–56 | their rights, 0x4814–0x4822 | | 67, 68 | SYSENTER_ESP and SYSENTER_EIP, 0x6824, 0x6826 |

Refused: a bit that is reserved; an address that is not canonical in 48 bits; long mode of which EFER, CR0, CR4 and word 69 say different things; a
DEBUGCTL other than 0, as no machine can set it; virtual-8086 mode; an interruptibility other than 0, "after STI" and "after a
load of SS". A machine in one of the latter is not wrong, but it cannot be saved then.

And what a VM entry would refuse, though each field may be what it is: a segment of data or stack that is usable but not marked
accessed, or not readable; a stack or a code segment whose privilege levels do not go together, or not with real mode; an LDTR that is usable
and no LDT; a halted processor that is not at level 0 or is after STI or a load of SS; and pending single-step bits that do not agree with RFLAGS and
DEBUGCTL (`EntryFits` in `rv_state`).

### The vector state

As the instruction XSAVE writes it in its standard form, then put into one form:

* XSTATE_BV (word 576) has no bit that XCR0 has not; XCOMP_BV and all else of the header are 0.
* A part that is in its first state (its bit of XSTATE_BV is 0) is zeros. So are the bytes between the parts, bytes 416–511 and MXCSR_MASK.
* MXCSR (word 515, the lower half) is kept always, as XRSTOR loads it always. Its upper 16 bits are 0.
* More than 4096 bytes are refused before anything is saved.

## The devices

| Word | What |
|---|---|
| 0 | version, 1 |
| 1 | bytes that were typed and not read yet, at most 32768 |
| 2, 3 | the disk's ring: requests taken, and given back, 16 bits each |
| 4, 5 | the ring of the frames that come |
| 6, 7 | the ring of the frames that go |
| 64–127 | the machine's 64 words in `rv_vm`, but for ratvisor's own, which are 0 |
| 128–4223 | the bytes that were typed, eight to a word |
| 4224–4735 | who the machine is and how it is plugged in, below |
| 4736–64511 | 0 |

Of the 64 words these are kept, with these bits:

| Word (64 +) | What | Bits |
|---|---|---|
| 5, 6, 7, 8, 9, 10, 11 | the serial port's IER, LCR, MCR, SCR, DLL, DLM, and whether it said that it has room | 4, 8, 5, 8, 8, 8, 1 |
| 12, 13, 14, 15, 16, 17 | PCI's address; the port's BAR, command, MSI switch, address and data | 32, 32, 11, 1, 32, 16 |
| 20–28 | the disk: features, status, ISR, selected ring, vector, BAR, table, command, MSI-X | 32, 8, 1, 16, 16, 32, 32, 11, 2 |
| 32, 33, 36 | its ring: where, its vector, and whether an interrupt waits | 32, 16, 1 |
| 40–48 | the card, as the disk | |
| 52, 53, 56 and 57, 58, 61 | its two rings | |
| 62 | whether the disk has the cloud image | 1 |

### Who it is

512 words. "Word" counts from word 4224 of the devices here, which is byte 566272 of the state.

| Word | What | What it may be |
|---|---|---|
| 0 | its port: 0 private, 1 unplugged, 2 access, 3 trunk | |
| 1 | how many VLANs | none if private or unplugged, 1 of an access port, 1–8 of a trunk |
| 2–9 | their numbers | 1–4094, none twice; 0 behind the last |
| 10 | the switch's stable ID | 0 if and only if there are no VLANs |
| 11 | the card's address as the guest reads it, its first byte lowest | 48 bits, given locally, one card's |
| 12 | the link that the guest saw at the cut: 1 up, 2 down | |
| 13 | the binding generation of the port | any |
| 14 | the network's policy generation: word 13 of the uplink's row | any |
| 15 | how it has its address: 0 not from ratvisor, 1 as given in its private network, 2 by DHCP in a segment that has a gateway | 1 if and only if private; 2 of an access port only |
| 16 | its IPv4 address, or 0 | with 1: 10.213.N.2; with 2: the router's and 1 + N. N is the slot in the header |
| 17 | the router's, or 0 | with 1: 10.213.N.1; with 2: one that ends in 1, not in 10.213 |
| 18 | what the gateway does, 0–3 as in the inventory | 0 but with 2 |
| 19 | the machine's stable ID | not 0 |
| 20, 21 | its name | words 9 and 10 of the header |
| 22, 23 | the identifier that its guest was told, 128 bits | any |
| 24–511 | | 0 |

The switch is there **by its ID**: another one that was made with the same name is another one. The card's address is the one that is in force, also if the
inventory has 0 for "the slot's own". Of the network itself, its connections, neighbours, leases and forwards nothing is kept.

**Where a machine goes on** its network has to be there still (`who_stays`), or it is refused with `saved network unavailable`: words 0–10 are the same, and so
are word 15 and, but for a private port, word 17. So the switch, the VLANs and the gateway's address are, and a segment has no gateway that had none. If it goes
on as the same machine, words 11, 16, 17 and 19 are the same too. Words 13 and 14 say only whether something was edited since, and word 18 what a
gateway leads to, which is the owner's to change: neither is a reason to refuse. Word 12 is what the link was at the cut, for whoever reads the state; no code reads it to tell the guest. What the machine's card says of its link there is the place's own (`OWNER_LINK`).

### What else

The state is taken with no request under way, so there is none in it. That a driver had reset a ring and ratvisor had not noticed
is settled before the cut. What was already shown of the console is not kept.

## What is put back

* **An interrupt that was being delivered** when the processor came out waits again (words 84–87) and is not in service.
* **Anything else that was being delivered** (an exception, a fault in the middle of another) is not kept, so word 70 is not 0 and the record is
  refused. The machine is not wrong: release it and ask again later.
* An exception that ratvisor was about to raise is not kept: RIP is still at the instruction, which raises it again.
* **Time**: one count at the cut, word 15 of the header, is every processor's. Deadlines are by the machine's own counter, so
  they are as far off as they were, and one that had passed goes off once.

## The rate

A machine that starts has the offset 0 on all of its processors, and so its first cut is made by the counter that its guest reads.
The machine's offset moves its counter and does not change how fast it goes. So the rate has to be the same where it goes on:

* The **source** has to be the same. A machine that was told what CPUID's leaf 0x15 says goes on only where that says it too.
* **Source 1**: the ratio and the crystal are the same numbers, and not 0.
* **Source 2**: the stub measures the rate at each boot, so an exact match would refuse nearly all. The rate that the machine was
  told and the one measured now may be at most **1000 parts of a million** of the former apart. Thirty boots of QEMU were within 398
  ([tools/observed/tsc-020.txt](../tools/observed/tsc-020.txt)). The profile has to be the same as well.

The machine keeps the rate that it was told, so an image of an image does not drift: each is compared with the first. A bound
on two measures of one counter says nothing of the counter's own error, which the machine has as before.

## Golden values

What `tools/test-state.py` makes from its own description of this file, and `rv_state` takes. The devices are all 516096 bytes, `who` words 4224 to 4735 of them.

| What | Bytes | CRC of all | SHA-256 starts with |
|---|---|---|---|
| `devices` | 33792 | `009b62c4` | `b7a814a40f6b3e25` |
| `devices-whole` | 516096 | `71d0190b` | `c286f31d529f75ef` |
| `head` | 4096 | `4502dc08` | `5365036b56359c2c` |
| `head-diskless` | 4096 | `87c1aebb` | `11033764c2733dee` |
| `long` | 8192 | `912297f6` | `1616e7b7c39b39e0` |
| `profile` | 4096 | `f058b9c8` | `6139bea3cd593bc5` |
| `real` | 8192 | `de043132` | `50e8d9640f3e0cae` |
| `waits` | 8192 | `b34b2b88` | `88d1245a134913ce` |
| `who-access` | 4096 | `7474f9f0` | `c21a0105a2526c53` |
| `who-plain` | 4096 | `3701e57a` | `3e1e18dcc0b21df2` |
| `who-private` | 4096 | `23b9f96a` | `2d7fcb02ffe405a1` |
| `who-trunk` | 4096 | `c6c86022` | `4e381c839c6183dc` |
| `who-unplugged` | 4096 | `cd871d55` | `a84ca7e623b9fb01` |
