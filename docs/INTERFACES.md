# Interfaces of 0.2.0

What the parts of 0.2.0 (suspend and restore, running clones, switches and bridging) have to agree on. It fixes
numbers, names and owners before the parts are written. "Reserved" means that the number is taken and nothing uses it
yet: nothing in this file says that a feature works.

A number here changes only together with everything that uses it, in one change that says so. Two files hold what this
one leaves open:

* `docs/INVENTORY.md` (D1) fixes every byte of the area's header, selector and banks. Where it and this file differ
  about a field *inside* a sector, it wins.
* `docs/STATE.md` (C1) fixes every byte of a saved machine, once the rate of the time-stamp counter has been measured
  in at least ten cold starts of QEMU. Until then its field offsets are open.

All numbers on a drive are little-endian words of 64 bits unless something else is said. A name is 16 bytes: 1–15 of
`a-z 0-9 -`, the first a letter, and then zeros. A sector has 512 bytes. CRC means CRC32C,
in the low 32 bits of a word whose other bits are zero, computed with that word taken as zero.

## Limits

| What | Most | Constant |
|---|---|---|
| Machines, defined | 64 | `rv_vm::MACHINES` |
| Processors of a machine | 64 | `rv_vm::MOST_CPUS`, `rv_state::STATE_CPUS` |
| Places for them on one processor | 16 | `rv_vm::SLOTS` |
| Volumes, hidden ones too | 128 | `rv_volumes::VOLUMES` |
| Sectors of a volume | 33,554,432 (16 GiB) | `rv_volumes::VOLUME_SECTORS` |
| Memory of a saved machine | 15,360 MiB | `rv_state::STATE_MIB` |
| Disks and network cards of a machine | 1 each | |
| Switches | 8 | `rv_switch::SWITCHES` |
| Ports | 64, one for each machine | `rv_switch::PORTS` |
| Gateways, all switches together | 16 | `rv_switch::GATEWAYS` |
| VLANs of a trunk | 8 | `rv_switch::TRUNK_VLANS` |
| VLAN numbers | 1–4094 | `rv_switch::FIRST_VLAN`, `LAST_VLAN` |
| Ports forwarded from outside | 64 | `rv_net::MOST_WAYS` |
| Frame without a tag, and with one | 1514, 1518 bytes, check sequence not counted | `rv_switch::UNTAGGED`, `TAGGED` |
| Uplinks | 1 | |
| Jobs at a time | 1 | |

## Identities

There are four kinds of number for a machine. They must not be mixed.

| Name | What it is | Lives |
|---|---|---|
| slot | 0–63: what the shell shows, and the index of every table | as long as the definition |
| stable ID | from the area's next ID, never used again, never 0 | on the drive |
| binding generation | grows when the machine's port changes | on the drive |
| owner generation | grows whenever other execution comes to the slot: start, stop, end, delete, import | until power goes |

* Stable IDs number machines, switches, public volumes that something refers to, images and jobs' reservations, all from
  one counter. The first is 1. A graph publication that reserves an ID comes before any object that has it.
* With no area, or an area of 0.1, there are no stable IDs: 0 means "none" everywhere, and never equals another 0.
* A slot alone is no permission. Whoever keeps a slot across a turn of the loop keeps the owner generation too, and
  compares it before acting.
* A counter that would wrap refuses the operation. None starts again from 0. An operation that takes several generations is refused before its first if
  not all of them are left (`docs/INVENTORY.md`).

## One job

The shell's processor (the BSP) owns at most one job. Everything that changes definitions, volumes or the graph is refused while there is one,
except as the table says.

| Number | Kind | Phases, in order |
|---|---|---|
| 0 | none | 0 |
| 1 | suspend | 1 reserve, 2 park, 3 sync, 4 stage, 5 copy, 6 publish, 7 retire, 8 clean |
| 2 | resume | 1 reserve, 4 stage, 5 copy, 6 publish, 8 clean, 9 release |
| 3 | restore | 1 reserve, 4 stage, 5 copy, 6 publish, 8 clean, 9 release |
| 4 | fork | 1 reserve, 2 park, 3 sync, 4 stage, 5 copy, 6 publish, 9 release, 10 identity |
| 5 | cold copy | 1 reserve, 3 sync, 4 stage, 6 publish, 8 clean |
| 6 | discard | 4 check, 6 publish, 8 clean |
| 7 | recover | 6 publish, 8 clean |
| 8 | upgrade | 4 stage, 6 publish |

* The job's generation grows by one at each admission and at each cancel that is accepted. An acknowledgment with any
  other generation is not one.
* Cancel is accepted before phase 6 and only asks: the job goes to 11, undoing. From phase 6 on the answer is
  `too late to cancel`.
* 12 is blocked: a drive or a processor does not answer. What the job holds stays held. No timeout releases anything.
* One turn does one step: at most 128 KiB, not across a chunk's boundary. Then the loop goes on with `AT_ONCE`.
* **A turn's order**: the key, one step of the job (`job_step`), the places and gates (`settle_places`), the uplink, the disks, the frames. So a
  machine that came of the job has its place's words, and its gate is right, before any frame moves; and a job never holds up a key.

### What the kinds of this revision do

`vm clone VM NEW cold` (also without `cold` if the machine is stopped), `stor recover` and `stor upgrade` are jobs of kinds 5, 7 and 8. The command looks at
all that can be known at once, says why not, or `job N has begun: vm job shows it`; what became of it is said above the prompt when it is over, and
not in the middle of a machine's console. **No command says that something was made before the drive has it.** Kind 4 is `vm clone VM NEW` of a machine that
runs. `LIVE_FORK` in `rv_shell` has it on; it needs an inventory, and without one the command is refused. The kinds 1, 2, 3 and 6
are `vm suspend`, `vm resume`, `vm restore` and `stor discard`. `LIVE_SAVE` in `rv_shell` has them on; they need an inventory too, and without one the commands say
`there is no inventory that could have images`.

| Kind | Phase | Done |
|---|---|---|
| 5 | 1 | the inventory says that a volume is being made (BUILD), with the source's binding and two new IDs. Without a disk: nothing |
| 5 | 3, 4 | what was written to the volumes is flushed; the volume is made; the whole change is checked, so that phase 6 can fail by the drive only |
| 5 | 6, 8 | the new machine, stopped and with a binding of its own, is published, and BUILD with it is over |
| 4 | 1 | the copy has its slot, its memory and a place for each processor (`fork_reserve`), all of it closed and nothing of it running; then BUILD as for kind 5; then the machine's guest is asked whether it can take another identity (status 2) |
| 4 | 2 | the machine is parked, what it asked of the drives is ended, and it is cut (`fork_hold`) |
| 4 | 3, 4 | as for kind 5, with the disk as it is at the cut |
| 4 | 5 | each processor's record is taken out once, to see that it can be; then the memory, 128 KiB a step (`fork_copy`) |
| 4 | 6 | as for kind 5, but the machine's definition says that it is there and stopped; then it gets its port and its disk |
| 4 | 9 | the devices, then processor by processor its record (`fork_fill`); the copy gets a new owner's words, is asked with status 3, and its gate is `FRESH`; the copy goes on, and then the machine (`fork_go`) |
| 4 | 10 | the copy's guest said for this challenge and this owner that it is done: its gate opens |
| 1 | 1 | all of its processors are of the shell's kind; BUILD names two volumes, for the state and for the root. The machine still runs |
| 1 | 2, 3 | as for kind 4: parked, its requests ended, cut; then what was written is flushed |
| 1 | 4 | the state's volume, all zeros, and a clone of the disk as it is at the cut |
| 1 | 5 | the profile, the processors' records and the devices, each with its checksum; then the memory, 128 KiB a step, all of it: a window of zeros is written as any other |
| 1 | 6 | the header, and in the same generation that the image is ready and that the machine is suspended by it |
| 1 | 7, 8 | the drive is asked once more whether it has the machine as suspended by this image; then the machine is stopped, its memory is cleared, and its place in memory is free. Without the drive the job is blocked here |
| 2, 3 | 1 | the header, the clock's rate, the profile, the devices and the network are compared with what is here; then the machine has its memory and a place for each processor; for kind 3 with a disk, BUILD of a branch |
| 2, 3 | 4, 5 | the branch is made; the memory is read, and its checksum compared; the records twice: once for their checksum, once to give each to its processor; the devices; the cut that the clock goes on from |
| 2 | 6 | in one generation the machine is an ordinary one again, **its image is gone**, and the image's volumes are to be removed |
| 3 | 6 | the machine is there, on the branch; the image stays as it is |
| 2, 3 | 8, 9 | nothing is pending; the place's words, the gate and the processors, in this order. For another machine than the one that was saved there is the question of kind 4's phase 10, in phase 9. Before its first step phase 9 looks at the drive's inventory, and is blocked without it |
| 6 | 4 | for a suspended machine's own disk: **all of its image is read**, 128 KiB a step, and each of its checksums compared. One that nobody could go on from stays, and so does the disk. For an image: nothing |
| 6 | 6, 8 | the image is gone from the inventory, or a suspended machine's own disk is; then the volumes are |
| 7 | 6, 8 | BUILD becomes CLEAN; the volume is taken away and nothing is pending |
| 8 | 4, 6 | the volumes are flushed; sectors 1 and 0 are written |

* A job waits (12) only for a drive that does not answer. If the drive's inventory **refuses** the publication of phase 6, nothing was written, and that is
  known: the job goes on to phase 8, which takes back what BUILD names, and it is told as `not cloned`. If that fails too, `stor recover` is to end it.
* A cold copy of a machine that runs has what its disk had when phase 4 began, as after a loss of power. Another owner of the *source's* place in the meantime
  does not end it, since it needs nothing of that machine any more; the destination's place has to be the one that it was admitted for.
* A drive that does not answer blocks the job (12). It is looked for once a second, and has to be the same one. If the job was before phase 6, it is
  taken back then, since nobody knows how far it came; from phase 6 on the inventory is read, and the phase is done again only if the change is not there.
* If it cannot be taken back the inventory still says BUILD or CLEAN, the machines go on, and `stor recover` ends it later, after a restart too.
* **The order for a copy of a machine that runs**: its room (slot, memory, places) before anything stands still; then `park`; and a mailbox only when the machine's
  processor has given its record out of it. So one that has no room is refused while everything runs, and no import is asked for while an export is not answered.
  Phase 9 does that for one processor in one step: out, `set_aside`, `adopt`, in. The record is not kept from turn to turn: nothing of a parked processor
  changes, so it is taken out again where it is put in.
* **Who holds a place**: the places of both machines of a job of kinds 1–4 are the job's as long as it is there (`stands`). `settle_places` neither lets go of
  their gates nor opens them. After the job a held place is let go as any other: once the machine in it does not run.
* **A clone that is given up**: before phase 6 the copy is stopped first and then the machine goes on, and what was made is taken back. From phase 6 on
  the copy stays, stopped, with its definition and its disk, and the machine goes on. If a processor does not answer, the job is blocked and both stay as they are. The one command that can
  change that is `vm stop` of the machine that was to be copied, with nothing typed after its name: that is a cut of its power, and it never goes on from where it was.
* **`vm stop` of a blocked job's machine ends the job if the drive is away.** For kinds 1 and 4 that is the machine that is saved or copied; for kinds 2 and 3 it is the one that is to come back, which does not
  run yet. An open request of the machine, or of the copy, is looked for first: then the answer is `not stopped: source not quiet`, and nothing was changed. After that the copy is stopped, and then the machine. If a processor does not leave one
  of them, the answer is the same, but the copy has no place for its processors any more: the job is given up, and takes back what it made. Only when both are stopped *and* the drive is away is the copy's memory cleared, and that of a machine
  that was saved or was to come back too, as it may be in an image by now; a start gives it memory again. A machine that was copied keeps its place in memory, stopped. Then there is no job any more: other commands are taken at once, but none that
  the inventory has to keep until that very drive is there again. `stor recover` settles then what the drive has of it. If the drive is there, the machine is stopped, its memory stays, and the job goes on to its end by itself;
  for kinds 2 and 3 nothing is stopped then, and the answer is `job busy`. A restore under a new name whose machine has no place yet has no name to type here: it holds nothing, and can only be waited for.
* **`stor recover` while a job is blocked and its drive is away** has that looked for at once. The job goes on then, and nothing is recovered beside it. If the drive is there, or the job is not blocked, it says `job busy`, as every other
  command does but the ones that only ask (`vm list`, `vm job`, `net status`, `net list`, `system usb`, `system report` and the help), `vm console` of a machine that the job does not have, and `vm cancel`.
* **What a job read or wrote is in the work buffer** (`Volumes.work`), and is wiped before the job is over, also when it is taken back. After a power cut that ends a job without its drive it is not: it stays in
  ratvisor's own memory, which no machine sees, until something else is read or written by way of it.
* **What a copy has in its ring to send is not its own.** Its memory is the other one's as that was at the cut, and that one sends what it had put in. So as many of the copy's descriptors as were waiting then go back to its driver unsent
  (`send_from_here`), and the first that leaves is one that it put in itself. A reset of the ring ends that. The same holds for a machine that a restore makes, but not for a resume, nor for a restore that brings back the very machine that
  was saved (`own`), which sends them itself. The count is in no image: it is made anew from the memory that was read.
* **A save that is given up** before phase 6 lets the machine go on from the cut, and what was made is taken back. From phase 6 on it is suspended, whatever comes, and what is left of it in
  memory only goes away. **A resume or a restore that is given up** before phase 6 stops what there is of the machine; the image is as it was. After phase 6 a machine that did not
  go on is there, stopped, with its disk as it was at the cut; old memory is never put on a disk that went on.
* **A save that is given up although the drive has it** ends as a save: the inventory is what counts. If the machine's power was cut in between, it is stopped, its memory was cleared then, and phase 7 has nothing left to do.
* **A drive that is gone while a machine is saved**: the machine stands still and the job is blocked. The drive comes back, and `stor recover` has it looked for at once: the job ends as the inventory says.
  Or `vm stop` of that one machine, which is a cut of its power and the end of the job. It is done only when no processor is in it, no request of it is open, and nothing of it is offered to anybody, else
  the answer is `source not quiet`; and the machine never goes on from the cut after it. Whether there is an image is what the drive says when it is back.
* **A drive that is there and is silent** holds the shell for 30 s with each request, as before. After each look at it a blocked job leaves it alone for as long as the look took, so that commands are taken.
* **The rate of the clock** is compared to 1000 ppm. Where the processor does not say it (CPUID leaf 0x15), the boot stub measures it for 50 ms. In QEMU on a busy host that measure was seen 2000 to
  70000 ppm off, and then a resume says `unsupported CPU or ABI`; it is right to, as it cannot know. Start ratvisor again.
* **Limits in time** end only a question to a guest: 5 s for `ready`, 25 s for `done`. The first refuses the clone, the second stops the copy.

## Shared words

`shared_words` in `boot/hv.S`, an array of 64-bit words, zero at the start. `rv_hw` bounds every access. The declared bound and
the `.fill` are one number, changed together.

| Words | Of | What |
|---|---|---|
| 0–511, 512–1023, 1024–1535 | `rv_vm` | each processor's order, where it is, its APIC ID |
| 1536–2047 | `rv_vm` | of what kind each processor is, as a number from its CPUID (`kind_of`): the shell's says it before the shell runs, any other when it serves machines first, and is 0 until then |
| 2048–3199 | `rv_vm` | 18 for each machine: its CD drive, which are words 64 to 81 of the machine to `at`. The last is how many sectors the CD has, 0 for no drive (`CD_SECTORS`) |
| 3200–3999 | | free |
| 4000, 4002 | `rv_screen` | hidden, dark |
| 4004, 4005 | `rv_vm` | whose volume is next, keys that came first |
| 4108 | `rv_net` | whose turn it is to send |
| 8192–12287 | `rv_net` | when each IPv4 connection was used |
| 24576–28671 | `rv_vm` | 64 for each machine. **The stride stays 64, and all are taken**: 62 is `VM_CLOUD` (what it starts with: 0 the small Ubuntu, 1 the cloud image, 2 the UEFI firmware), 63 `VM_HELD` |
| 45056–45567 | `rv_vm` | whether a processor was called |
| 45568–78335 | `rv_vm` | 512 for each machine, 8 for each of its processors |
| 78336–78399 | | free. `rv_nvme` had each drive's state here; it is in `Slots` now, which the proofs know |
| 78912–78975 | `rv_nvme` | one count for each machine |
| 78976–78980 | `rv_nic` | the card's state |
| 78984–79111, 79112–83207 | `rv_net` | IPv6, and when each IPv6 connection was used |
| 99592–100615 | `rv_usb` | the USB driver |
| 100616–100679 | `rv_area` | each machine's disk, see "Which disk" |
| **100680–104775** | `rv_vm` | **owners**: 64 for each slot |
| **104776–104839** | `rv_vm` | **the job** |
| **104840–121223** | `rv_vm` | **mailboxes**: 256 for each virtual processor of the job's machine |

The bound is **121224**. The gaps in the old part are not free for new use without a change to this table.

The last three are the bank of 0.2.0. Its places are `rv_vm::owner_at(slot, word)`, `job_at(word)` and `mail_at(k, word)`,
which are proved to stay in their own part, and to give different places for different arguments. No other code may
compute them.

### Owners, `owner_at(slot, word)`

Only the BSP writes these, except word 5.

| Word | Name | What |
|---|---|---|
| 0 | `OWNER_GENERATION` | owner generation, 0 before the first |
| 1 | `OWNER_LINK` | 0 as in 0.1 (private network, up), 1 up, 2 down |
| 2 | `OWNER_ID` | stable ID or 0 |
| 3 | `OWNER_STATUS` | what subleaf 0 of the identity leaf says |
| 4 | `OWNER_CHALLENGE` | the challenge, 28 bits, or 0 |
| 5 | `OWNER_ANSWER` | the guest's last answer, as the processor that took the exit wrote it: operation in bits 28–31, the rest in 0–27 |
| 6 | `OWNER_MAC` | the card's address, in 48 bits, or 0 for the slot's own |
| 7 | `OWNER_PORT` | port mode in bits 0–7, how many VLANs in 8–15 |
| 8, 9 | `OWNER_NAME` | name |
| 10, 11 | `OWNER_GUEST` | the guest's fresh identifier of 128 bits |
| 12 | `OWNER_NET` | MTU in bits 0–31, IPv4 address of the name server in 32–63 |
| 13 | `OWNER_BINDING` | binding generation |
| 14 | `OWNER_RATE` | the rate in kHz that the machine's counter was told to have, if it came from an image, or 0 for this boot's own. The shell keeps it for the next save |
| 15 | | reserved, zero |
| 16–47 | `OWNER_VLANS` | four for each of up to eight VLANs, a register of 32 bits each: subleaves 8–15 |
| 48 | `OWNER_CLOCK` | what the machine's counter is ahead of the processor's by, the cold one if it never stood still |
| 49 | `OWNER_GATE` | the generation of the job that the machine stands still for, or 0 |
| 50 | `OWNER_CUT` | the machine's counter at the cut |
| 51 | `OWNER_CUT_OF` | the job whose cut that is, or 0 |
| 52–63 | | reserved for the parking, zero |

**Words 48–63 are the parking's** (`park`, `cut`, `reserve`, `set_cut`, `release`, `stop`): the shell never writes them, so a new occupant's words, 1–47, take nothing away of what a job noted there.

A new occupant's words are written in full before its generation, and its generation before anything lets it run.
The shell does that (`put_place`), from `Vms.owner`: `rv_vm::owner_begin` (below) is the same rule for a job's destination, and the shell does not call it. The machine's gate opens after its words and before `rv_vm::start`;
if the start fails or does not end, it is shut again. **Why before:** the same processor starts a machine and moves the frames, and moves none in between, so no frame can use
the gate before `start` has said how it went; the words and the generation are written, and the connections of whoever had the place are ended, before the first
instruction; and a `start` that never comes back leaves no machine running behind a gate that nobody had looked at. A gate that is held (`held`: a processor did not say that it stopped) is
not opened by a start, nor by `settle_places`: only `rv_net::release` ends that, once the machine in the place does not run and no job has the place. A machine that did not start as it should, and may run, keeps its words, and its gate stays shut until
it is stopped. A place whose generation is one of the last four gets no new machine and starts none until ratvisor is started again, so none is given out twice.
A start that fails takes its generation back, although the words had it for that time; no machine ran with it.
`rv_vm::owner_begin(hw, vm, words)` does the first two: it takes words 1–47 at once, writes them, and then the generation. It
returns 0 and writes nothing if the last generation was used, or while a job holds the place (word 49 is not 0). It asks
for a proof that no processor has anything of the machine. The guest is asked by `identity_ask`, after that.

### The job, `job_at(word)`

0 generation, 1 kind, 2 phase, 3 source slot + 1, 4 destination slot + 1, 5 which of the source's processors the cut takes (a bit each),
6 whether cancel was asked, 7 bytes done, 8 bytes in all, 9 source's owner generation, 10 destination's.
Only the BSP writes them. A processor reads the generation first and last. `rv_shell` writes 0–10, `rv_vm` the others:

| Word | Name | What |
|---|---|---|
| 11, 12 | `HELD_JOB`, `HELD_VM` | the job that has room reserved, and for which slot + 1; or 0 |
| 13, 14 | `ASIDE_JOB`, `ASIDE_VM` | the job whose machine gave up mailboxes, and its slot + 1; or 0 |
| 16–31 | `HELD_PLACES` | where each processor of the reserved machine will be |
| 32–47 | `ASIDE_PLACES` | where each processor is parked whose mailbox was given up |
| 15, 48–63 | | reserved, zero |

A place is 16 bits, four to a word, `k % 4` from the lowest: 1 + place + 16 × processor, or 0. While word 11 or 13 is not 0 no machine starts, and no other job
parks or reserves (`job_busy`). `release` and `stop` clear them, the places first and the job last.

### Mailboxes, `mail_at(k, word)`

One for each virtual processor `k`, 0–63, not for each real one. There is one job, so one set does.

| Word | Written by | What |
|---|---|---|
| 0 | BSP | generation asked for, last of its four |
| 1 | BSP | order: 0 none, 1 export, 2 import, 3 release, 4 forget. A mailbox gets the second only from `adopt`: once nobody has it, and no call is open in any |
| 2 | BSP | slot + 1 |
| 3 | BSP | the real processor + 1 |
| 4 | that processor | generation answered, last of its two |
| 5 | that processor | how it stands: 0 not done, else one of `HOW_*` in `rv_vm` (parked, waits, has it again) |
| 6 | BSP | place of that processor + 1 |
| 7 | BSP | the number of the call: one more than the last |
| 8 | that processor | the number of the last call that it answered, last of its answer |
| 9 | BSP | which part the call is for, below |
| 10 | that processor | 1 yes, 2 no |
| 11 | BSP | the machine's counter at the cut, for an export |
| 12 | BSP | how many virtual processors the machine has, for an import |
| 13, 15 | | reserved |
| 14 | BSP | only in mailbox 0: whose call is open, the real processor + 1 + 65536 `k`, or 0 |
| 16–255 | whoever the order makes the writer | the values, 1920 bytes: registers, the VMCS's fields, what no VMCS holds, the local APIC |

A record (1024 words) goes through words 16–255 in parts, each with a call of its own. The parts of a job come in one order, each once:

| Way | Parts, in order |
|---|---|
| out | 32, 33, 34 the profile; 0 words 0–100; 1, 2, 3 the vector state |
| in | 32, 33, 34 the profile; 17, 18, 19 the vector state; 16 words 0–100, with which the place is parked |
| given up | 48: the place and what it kept are cleared |

* **There is one call at a time**, for all mailboxes. While one is open nothing else is asked, of nobody, and no job begins: the
  mailbox and the words of the call belong to the processor that was called, however late it is.
* **Each processor compares the job's profile with its own**, to the last word, before it gives or takes anything. Processors of different
  kinds (the P and E cores of a hybrid one) say different things in CPUID, so a machine on both is refused.
  **That stays so in 0.2.0**: nothing of the profile that a guest may have read is left out or made alike. (Leaf 6 is the exception that is none: from bit 16 of EDX on it has the core's own row in the
  hardware feedback table, which differs from core to core of one kind. No machine is shown it, and the profile has 0 there, which is what the first core says.) A machine that is to be saved or cloned while it runs has to be on cores of one kind.
  `rv_vm::start` gives a machine places on processors of the shell's kind, evenly, and on others only when all 16 places of each of these are taken (`choose_cpu`). One that is still with the firmware is called
  first, as only then it says of what kind it is. A machine that came to be on both gets the refusal before anything stands still (`alike`), and goes on running. `reserve` takes places on processors of
  the shell's kind only, and says `MIXED` if there would be enough but for that. Cold copies are not concerned.
* A part is taken only for the job, slot, virtual processor and place that the first part of the job named. Any other, or one out of its turn, is refused,
  and then the job has to begin again with part 32. What was staged is wiped.
* **An import is answered with yes only when the machine can be entered.** After the last part the processor builds the VMCS from the record that it staged, by the code
  that every entry uses (`builds` in `rv_vm`). If the record does not fit, or no VMCS can be built, the answer is no, what was staged is wiped, and the place
  is not parked. So whoever has all the answers of `import` has a machine that only waits for `release`.
* **A job is over when its processors say so.** `stop`, and `start` before it, ask each for part 48 and wait. If one does not answer, `stop` is false,
  `OWNER_GATE` stays shut, and no job and no machine begins. Try `stop` again later: nothing times out into being free.
* A mailbox's values are cleared once they were taken, and after a failure too, but for a call that is still open.

`VCPU_CPU` (word 6 of a virtual processor's 8) is the real processor, and 512 more once that processor has the machine. `park` is false before all have.

## Memory

| Where | Size | What |
|---|---|---|
| `RV_BASE` 0x1000_0000 | 2 MiB | the image, with its zeroed data. `boot/efi_stub.S` does not assemble with a larger one (`IMAGE_MEMORY_BYTES`). It takes 0x1f_e000 of the 0x20_0000 (`build/image.h` has the number of each build), so 8 KiB are left for all that is new. `RV_IMAGE_MAX` in `boot/layout.h` is what may grow then: the processors' blocks come right after it |
| then | 512 KiB for each processor | tables, records, vector state, stacks (`boot/layout.h`) |
| with the shell, then | 18 MiB | the volumes' `Work` |

A processor's stack goes from 0x25000 to the end of its 512 KiB, and Rattle code stops above 0x28000. So one processor may
use 360,448 bytes. An array of a bank (128 KiB) does not go there twice: serialize in windows.

The buffer that drives and cards reach (`rv_buffer`):

| Bytes | What |
|---|---|
| 0–131071 | the firmware's disk requests |
| 131072–133119 | a frame from outside |
| 133120–135167 | a frame from a machine, or ratvisor's own |
| 135168–397311 | the NVMe drives' queues and lists |
| 397312–4591615 | 32 slots of 128 KiB |
| 4595712–4861951 | the direct card's rings and 2 × 64 frames of 2048 |
| 4861952–6205439 | the USB controller's |

A frame starts 10 bytes into its window, behind the virtio header, and so has 2038 bytes of room. A switch that sends a
frame with another tag needs a second window: N1 renders in the one it did not read from.

## Which disk

One word of `SIZES` for each slot says what the slot's disk is (`rv_area::Disks`, in force since the fix G0a):

| Word | Disk |
|---|---|
| 0 | the partition for the slot's number, if there is one |
| 1–33,554,432 | a volume with so many sectors |
| all ones | none, whatever partitions there are |

`Disks.bare` says what a slot goes back to when its volume goes: 1 for none, 0 for the partition. Leaving out DISKMIB
gives 0. A size, an explicit 0, a clone and a restore give 1. Deleting the machine sets it back to 0. A volume of no
sectors is no disk: it cannot be attached, given or cloned with a machine. `Disks.of`, `bare` and the word always agree; that is an invariant of the type.

In the inventory, VM word 8 is 0 none, 1 the slot's partition, 2 a volume; and word 11 is `1 - bare`.

## On the drive

The volumes' area of 0.1 keeps its records (sector 64), maps (1024) and chunks (132096). 0.2 takes two sectors and two
banks that 0.1 kept free:

| Sectors | What |
|---|---|
| 0 | header: words 0–3 `rvarea02`, chunks, area ID (not 0), level 2. 4–62 zero. 63 CRC |
| 1 | selector: words 0–8 `rvsel001`, 1, area ID, generation, bank (0 none, 1 A, 2 B), length in sectors, the bank's CRC, 0, chunks. 9–62 zero. 63 CRC |
| 2–63 | unused |
| 192–447 | bank A |
| 448–703 | bank B |
| 704–1023 | unused |

* The first word of a magic is its eight letters, the first in the lowest byte.
* Sector 0 is written by formatting and by the upgrade only. Sector 1 is the only thing that says which bank holds.
* Empty: generation, bank, length and the bank's CRC are all 0, under a good CRC of the selector. A sector of zeros is damage.
* The first publication is generation 1 in A. Each next one is one more, in the other bank, always 256 sectors.
* To publish: flush what the graph refers to; write the bank; flush; write sector 1 alone; flush.
* To upgrade: write sector 1, flush, write sector 0, flush. Nothing else changes.
* Nobody guesses: a bad selector or bank closes the area. The other bank is never taken instead.

A bank, by sectors from its start:

| Sectors | What | Size of one |
|---|---|---|
| 0 | `rvgraph1`, version, area ID, generation, next ID, counts, flags, the pending operation | |
| 1–64 | machines, by slot | a sector |
| 65–72 | switches | a sector |
| 73–88 | gateways | a sector |
| 89–96 | forwards | 64 bytes |
| 97 | the uplink | |
| 98–113 | public volumes that something refers to | 64 bytes |
| 114–241 | images | a sector |
| 242–255 | zero | |

A row of zeros is no row. A machine's words: 0 ID, 1 slot, 2 MiB, 3 processors, 4–5 name, 6 mode (0 ordinary, 1 suspended,
2 branch only), 7 image ID, 8 disk, 9 volume ID, 10 sectors, 11 fallback, 12 port mode, 13 switch ID, 14 how many VLANs,
15–22 VLANs, 23 MAC, 24 private network, 25 binding generation, 26–27 partition's GUID, 28–63 zero.

The pending operation is 0 none, 1 BUILD or 2 CLEAN. One that is found at the start is finished by `stor recover` and
never by itself.

## A saved machine

A hidden volume of 1 MiB and the memory. The intervals are fixed, and `rv_state` has them as constants. The fields in them
are C1's.

| Bytes | What |
|---|---|
| 0–4095 | header, `rvstate1`, version 1 |
| 4096–8191 | what the processors have to offer |
| 8192–532479 | 64 records of 8192: 4096 of registers, 4096 of vector state |
| 532480–1048575 | devices |
| 1048576– | the memory, all of it, in order |

## Ports, switches and the uplink

Port modes (inventory word 12, `OWNER_PORT`, subleaf 1): 0 private, 1 unplugged, 2 access, 3 trunk. Private is what 0.1 has.

A segment is a switch's stable ID **and** a VLAN number. Neither alone is one.

Gateway modes: bit 0 routes between this switch's gateways, bit 1 translates to the outside. So 0 local, 1 `route`,
2 `nat`, 3 `both`.

The role of the network card, in sector 97: 0 NAT, 1 access, 2 trunk. The profile is the card's PCI vendor in bits 0–15 and
device in 16–31; 0 means that ratvisor does not drive the card itself. Only 8086:10c9 (Intel 82576) may bridge in 0.2.0.
Committed role, active role and "stopped for certain" are three facts: a card that did not say that it stopped has
no role, and its buffers are not used again.

## The guest's identity

CPUID leaf **0x4000_0002**, for the shell's machines only. A question is the leaf in EAX and the subleaf in ECX, and nothing
else: Linux's `/dev/cpu/N/cpuid` passes no more than that. An answer is four registers of 32 bits. No address of the
guest's memory is ever passed.

Leaf 0x4000_0000 says 0x4000_0002 in EAX, and still `Jailhouse` in the others. Leaf 0x4000_0001 says zeros, as before. What a firmware's
guest sees does not change: 0x4000_0002 is zeros there, and its own highest leaf stays 0x4000_0000.

| Subleaf | EAX | EBX | ECX | EDX |
|---|---|---|---|---|
| 0 | 0x6469_7672 (`rvid`) | version, 1 | status | challenge |
| 1 | owner generation, low | high | slot | port mode, and from bit 8 how many VLANs |
| 2 | MAC, first four bytes on the wire, first lowest | last two | stable ID, low | high |
| 3 | name | name | name | name |
| 4 | identifier | identifier | identifier | identifier |
| 5 | MTU | name server, IPv4 | 0 | 0 |
| 6, 7 | 0 | 0 | 0 | 0 |
| 8–15 | VLAN number, from bit 16 how to get addresses (0 none, 1 as given, 2 DHCP) | IPv4 address | bits of the prefix | router, IPv4 |
| others | 0 | 0 | 0 | 0 |

An IPv4 address has its first byte in the highest bits. IPv6 comes from the router's advertisements.

| Status | Meaning |
|---|---|
| 0 | unavailable: the rest says nothing, and no answer is taken. It is so for a moment while ratvisor writes what is new: a helper reads again, and takes it for no turn |
| 1 | settled: this is who you are, and nothing is asked |
| 2 | asked: is there a helper? |
| 3 | new: you are another machine now; take on what subleaves 1–15 say |

The helper answers with a subleaf too: the operation in bits 28–31, and the challenge in 0–27.

| Operation | Meaning | Taken in status |
|---|---|---|
| 1 | ready | 2 |
| 2 | done | 3 |
| 3 | an address is taken | 3 |
| 4 | it did not work | 3 |

The answer to an answer is EAX 1 if it was taken and 0 if not, and zeros in the others.

* The challenge is not 0 in status 2 and 3, and new each time. An answer with another one is not taken.
* The helper reads subleaf 0, then the others, then 0 again, and starts over if anything in it changed.
* Taking an answer opens no network. It says what the guest claims, and any program in the guest can claim it. What a
  machine may send is decided from the graph alone.
* The shell asks with status 2 before a machine is cut for a copy, and with status 3 the copy. A challenge is not the one before.
* **An address that another machine has.** ratvisor's DHCP server gives each place its address, whoever has it, and gives it again after it was declined. So the
  helper asks on the link who has it (ARP), three times and then once a second, on each VLAN by itself, and takes it only if nobody answered within 7 s from when the first question went out. Until then the address is on no link and is told to nobody.
  One that was found to be another's is not taken again until nobody answered for it for 60 s, however often it is offered. Each answer counts from when it came, also one to a later try: such a try asks three times, and listens for 7 s after the last. An owner that is silent for longer than that is not found.
  In a private network nobody else can have it: there it asks three times, and does not wait the 7 s.
  Where systemd-networkd gets the addresses (the cloud image) it puts them on the link first; the helper then looks for the same 7 s before it says that it is done.

## Commands

The numbers of today, 1–26, stay (`rv_shell::CMD_*`). New ones come after them, whatever their group:

| | | | |
|---|---|---|---|
| 27 `vm suspend` | 28 `vm resume` | 29 `vm restore` | 30 `vm job` |
| 31 `vm cancel` | 32 `stor upgrade` | 33 `stor images` | 34 `stor image` |
| 35 `stor discard` | 36 `stor recover` | 37 `net switches` | 38 `net ports` |
| 39 `net switch` | 40 `net unswitch` | 41 `net plug` | 42 `net trunk` |
| 43 `net unplug` | 44 `net private` | 45 `net gateway` | 46 `net ungateway` |
| 47 `net uplink` | 48 `net unuplink` | | |

`vm clone VM NEW` keeps its number, and `cold` is an optional third word.

## Functions between the crates

These are there now, with the contracts in the code (`crates/rv_vm/src/lib.rt`):

| Function | What it promises |
|---|---|
| `net_take(hw, layout, turns, vm, to) -> u64` | a frame of at most 1514 bytes, or 0. For NAT, the router and the firmware's card. As in 0.1, a longer one is cut |
| `net_take_wide(hw, layout, turns, vm, to) -> u64` | at most 1518, or 0. A longer one is finished with and dropped, never cut |
| `net_give(hw, layout, turns, vm, from, len) -> u64` | gives at most 1514 bytes. The slot, or 64 if it got nothing |
| `net_give_wide(hw, layout, turns, vm, from, len) -> u64` | the same, at most 1518 |
| `owner_at(slot, word)`, `job_at(word)`, `mail_at(k, word) -> u64` | a shared word's index, in its own part |

The wide ones know nothing of tags. That a frame of 1515–1518 bytes has one is for the caller to check, before
anything else is done with it (N1). `rv_net` calls them for machines on a switch.

These are agreed, and their owners write them. A name may get more contracts, but not other arguments, without a change here.

| Owner | Function | For |
|---|---|---|
| C1 | `park(hw, vm, generation) -> bool`, `parked(hw, vm, generation) -> bool`, `release(hw, vm, generation)` in `rv_vm` | G1 |
| C3 | `reserve(hw, layout, p, vm, base, long, count, generation) -> u64`: memory, and a place for each processor, for a machine that comes from values. No mailbox, so **before** `park` if there is a machine to park. 0, or why not; then `stop` ends it | D3 |
| C3 | `adopt(hw, vm, k, generation) -> bool`: the place that is reserved for processor `k` waits for its record. Only if no call is open and nobody has mailbox `k`. Then `import(hw, p, vm, k, generation, r)`; after all of them `set_cut(hw, vm, generation, time)`; then `release`: without a cut it does nothing | D3 |
| C3 | `fork_reserve`, `fork_hold`, `fork_copy`, `fork_fill`, `fork_go`, `fork_back` on a `Fork`: each does one bounded step and says `FORK_DONE`, `FORK_MORE`, `FORK_COPIED`, `FORK_WAITS`, `FORK_ENDED` or `FORK_STATE` | the shell |
| C1 | `owner_begin(hw, vm, words) -> u64`, `owner_of(hw, vm) -> u64`: next and present owner generation | G1, N1 |
| C1 | `identity_ask(hw, vm, status, challenge)`, `identity_said(hw, vm) -> u64` | G1, H1 |
| C1 | `hw_nic_profile(hw) -> u64` in `rv_hw`: the profile above | P1 |
| C1 | `state_check`, `state_write`, `state_read` in `rv_state`, on slices of words, no hardware | D2 |
| N1 | `verdict(graph, ingress, frame) -> Verdict` in `rv_switch`: 64 bits of machines and **one separate bit** for the uplink, with the tag for each | N2 |
| N1 | `graph_check(graph) -> bool` in `rv_switch` | G2 |
| P1 | `nic_role(hw, role) -> bool`: true only if the card runs in it. `nic_stop(hw) -> bool`: true only if it stopped | G1, N2 |
| D1 | `select`, `publish(volumes, hw, slots, …) -> Outcome`, `recover` in `rv_area`, on `rv_volumes`' generic banks | G2 |

## Gates, the way outside, and links

`link_down(hw, vm)`: `OWNER_LINK` is 2. `net_link(hw, layout, vm) -> bool`: the guest's driver is told to look at its link.

* A machine's gate is for one owner generation and one binding of its port. It is asked for both with **every** frame; `stage_of` says
  `SHUT` for any other. `admit` opens it and ends every connection of before; `leave` shuts it and does the same.
* The way over the uplink is for one start of the card (`nic_generation`) and one uplink (`same_port`): `WAY_SHUT` 0, `WAY_READY` 1 (looked at, not
  published), `WAY_WAITS` 2 (published, no link yet), `WAY_OPEN` 3, `WAY_DOUBT` 4 (stopped; only `uplink_verify` leads on). `net_run_switched` looks at
  the card in every turn. `net status` can say: shut / looked at / waits for the cable / open / unavailable.
* While the drive has an inventory and it is not known what that is (`unavailable`), the way is shut or `WAY_DOUBT`, whatever else goes on: a job
  that waits for the drive (`blocked`) too. `shut_in_doubt` says so before any frame moves, also after the machines' turn at the drive (`DoubtShuts`
  of `handle`). The way opens again only after the drive was read, the card looked at (`uplink_verify`, with new rings) and the job is over.
* The ways in are the inventory's forwards, row `i` as way `i`: after each publication, and when an inventory is taken up, `forwards_anew` takes all
  away and `forward_back` makes each again for the port that its machine has. Each row is there exactly once and there is no other (`WaysFollowed`), or the area is closed.
* `Ways` ends with what a turn works out from the graph and the gates (`homes`, `nets`, `out`, `plain`, `mute`); `no_ways()` makes it. Only
  `ways` is kept from turn to turn.

Connections: 4096 for IPv4 and 4096 for IPv6, as before. MTU 1480 on segments with a gateway and in private networks; 1514 bytes without a
tag and 1518 with one on switches and the wire. Segments have IPv4 only; a machine's IPv6 there stays in its VLAN.

## Who may depend on whom

`rv_state` and `rv_switch` use the core library and nothing else. `rv_vm`, `rv_term`, `rv_net`, `rv_shell` and `ratvisor` may use
`rv_state`; `rv_net`, `rv_shell` and `ratvisor` may use `rv_switch`. The build, the proofs, the mutants and the compiled test
already say so, and no script needs a change for it. `rv_vm` does not know `rv_net`, and no crate below the shell knows the
shell's commands or messages.

## Trust

This file adds no primitive: 0.1 has 165, and 0.2.0 has four more, all C1's, so 169: `hw_slot_out`,
`hw_slot_in`, `hw_vm_window` and `hw_nic_profile`.
