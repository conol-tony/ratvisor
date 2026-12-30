# The inventory on the drive

This file fixes every byte of what 0.2 adds to the volumes' area: its header, its selector, the two banks of the
inventory and the records of hidden volumes. `docs/VOLUMES.md` has the volumes themselves, and `docs/INTERFACES.md` who
does what with this. Where another file differs about a field inside a sector, this one holds.

**Status.** The format is frozen. `rv_volumes` and `rv_area` read and write it, and the shell keeps machines, public volumes, forwards, switches, gateways and the uplink
in it. `stor format` makes such an area at once, never one of 0.1 in between, and `stor upgrade` makes one of an area of 0.1. The shell
writes images and suspended machines too (`LIVE_SAVE` in `rv_shell` has that on; a build without it lists or counts those that are there, and leaves them alone).
Cuts of the power were shown on QEMU for `net uplink` (`tools/net-uplink.py`), and for clones, saves, resumes and restores (`tools/vm-clone.py`, `tools/vm-suspend.py`); for the rest there are the theorems of `rv_area` and `rv_volumes`.

## How to read it

* A sector has 512 bytes, a word 8. Words are little-endian and counted from 0. "Word 5" of a sector is its bytes 40–47.
* A magic is eight letters, the first in the lowest byte: `rvarea02` is the bytes `72 76 61 72 65 61 30 32`.
* A name is two words, 16 bytes: 1–15 of `a-z 0-9 -`, the first a letter, then zeros. Two zero words are no name.
* **CRC** is CRC32C (Castagnoli): reflected, polynomial `0x82f63b78`, start and final XOR `0xffffffff`. The CRC of the nine
  bytes `123456789` is `0xe3069283`. It is in the low 32 bits of its word; the high 32 are zero. The CRC of a sector is over all
  its 512 bytes, with word 63 taken as zero. The CRC of a bank is over all its 131,072 bytes, the padding too, as they are.
* What is said to be zero has to be zero. Whoever reads refuses anything else: an unknown bit is not ignored.
* Reading writes nothing.

## The area

| Sectors | What | Written by |
|---|---|---|
| 0 | header | formatting and the upgrade |
| 1 | selector | formatting, the upgrade, each publication |
| 2–63 | unused | nobody |
| 64–191 | the volumes' records | as in 0.1 |
| 192–447 | bank A | publications with an odd generation |
| 448–703 | bank B | publications with an even generation |
| 704–1023 | unused | nobody |
| 1024–132095 | the volumes' maps | as in 0.1 |
| 132096– | chunks of 512 sectors | as in 0.1 |

### Sector 0, the header

| Word | What |
|---|---|
| 0 | `rvarea02`, `0x3230_6165_7261_7672` |
| 1 | how many chunks, at most 16,777,216 |
| 2 | area ID, not 0 |
| 3 | level, 2 |
| 4–62 | zero |
| 63 | CRC |

An area of 0.1 has `rvolumes` in word 0, its chunks in 1, its ID in 2 (0 if it has none), and zeros after that. ratvisor 0.1
does not know `rvarea02` and leaves such an area alone.

### Sector 1, the selector

| Word | Empty | Published |
|---|---|---|
| 0 | `rvsel001`, `0x3130_306c_6573_7672` | the same |
| 1 | 1, the selector's version | 1 |
| 2 | area ID, as in the header | the same |
| 3 | 0 | generation, 1 or more |
| 4 | 0 | bank: 1 is A, 2 is B |
| 5 | 0 | 256, the bank's sectors |
| 6 | 0 | the bank's CRC |
| 7 | 0 | flags, 0 |
| 8 | chunks, as in the header | the same |
| 9–62 | zero | zero |
| 63 | CRC | CRC |

* The first generation is 1, in A. Each next one is one more, in the other bank. So odd ones are in A and even ones in B, and
  a selector that says anything else is damaged.
* Generation `0xffff_ffff_ffff_ffff` is the last. Nothing is published after it.
* **It alone says which bank holds.** Only its empty form means an empty inventory. A sector of zeros is damage.
* If it, or the bank that it names, is not as it should be, the area stays closed. Nobody takes the other bank, the larger
  generation or an empty inventory instead: what the other bank refers to may be long gone.

## A bank

| Sectors of the bank | What | Size of a row |
|---|---|---|
| 0 | head | |
| 1–64 | machines, machine `s` in sector `1 + s` | 64 words |
| 65–72 | switches | 64 words |
| 73–88 | gateways | 64 words |
| 89–96 | forwards | 8 words |
| 97 | uplink | 64 words |
| 98–113 | public volumes that something refers to (bindings) | 8 words |
| 114–241 | images | 64 words |
| 242–255 | zero | |

A row whose word 0 is 0 is no row, and is all zeros. The uplink's row can be all zeros: that is NAT. Rows may have gaps
between them. A stable ID is in at most one row of machines, switches, bindings and images together.

### Head, sector 0 of the bank

| Word | What |
|---|---|
| 0 | `rvgraph1`, `0x3168_7061_7267_7672` |
| 1 | version, 1 |
| 2 | area ID |
| 3 | generation, as in the selector |
| 4 | the next stable ID, 1 or more. Every ID in the bank is less. It never gets smaller |
| 5–10 | how many rows there are: machines, switches, gateways, forwards, bindings, images |
| 11 | flags, 0 |
| 12 | pending operation: 0 none, 1 BUILD, 2 CLEAN |
| 13 | the job that it is of, as `docs/INTERFACES.md` numbers them, or 0 |
| 14 | phase, for people to read |
| 15 | stable ID of the machine that owns it, or 0 |
| 16 | that machine's slot plus 1, or 0 |
| 17, 18 | the first ID reserved, and how many |
| 19 | slot plus 1 that is reserved for a new machine, or 0 |
| 20 | image ID, or 0 |
| 21 | how many targets, 0–4 |
| 22–23 | zero |
| 24–55 | four targets of 8 words |
| 56–63 | zero |

Words 13–55 are zero if word 12 is. There is no CRC in the head: the selector has that of the whole bank.

A target is a volume that the operation makes or removes:

| Word | What |
|---|---|
| 0 | its number plus 1 |
| 1 | 1 public, 2 an image's state, 3 an image's root |
| 2 | sectors, at least 1 |
| 3 | public: the stable ID of its binding, or 0. Hidden: image ID |
| 4–5 | public: its name. Hidden: zero |
| 6 | public: 0. Hidden: number of the other of the pair, or 128 |
| 7 | zero |

Targets come first in their places and name different volumes. **No row of the same bank refers to a target.** Under BUILD that is a
volume that is not published yet; under CLEAN one that is not published any more. Under both, it may be there or not.

### Machine, 64 words

| Word | What |
|---|---|
| 0 | stable ID |
| 1 | slot, 0–63: the row's own |
| 2 | memory, MiB |
| 3 | processors, 1–64 |
| 4–5 | name |
| 6 | 0 ordinary, 1 suspended, 2 branch only |
| 7 | image ID; 0 if and only if word 6 is 0 |
| 8 | disk: 0 none, 1 the slot's partition, 2 a volume |
| 9 | the volume's stable ID (a binding), or 0 |
| 10 | the disk's sectors, or 0 |
| 11 | what it goes back to without a volume: 0 none, 1 the partition |
| 12 | port: 0 private, 1 unplugged, 2 access, 3 trunk |
| 13 | switch ID, or 0 |
| 14 | how many VLANs, 0–8 |
| 15–22 | their numbers |
| 23 | the card's address in 48 bits, its first byte lowest, or 0 for the slot's own |
| 24 | private network's index: the slot |
| 25 | binding generation |
| 26–27 | the partition's GUID, if word 8 is 1: its 16 bytes as the partition table has them |
| 28–63 | zero |

### Switch, 64 words

0 stable ID, 1–2 name, 3–63 zero.

### Gateway, 64 words

0 switch ID, 1 VLAN number, 2 IPv4 address, 3 prefix (24), 4 mode (0 local, 1 `route`, 2 `nat`, 3 `both`), 5 policy
generation, 6–63 zero. IPv4 addresses are numbers: 10.0.0.1 is `0x0a00_0001`.

### Forward, 8 words

0 outside port, 1 the machine's stable ID, 2 its binding generation, 3 guest's port, 4–7 zero.

### Uplink, 64 words

0 role (0 NAT, 1 access, 2 trunk), 1 switch ID, 2 how many VLANs, 3–10 their numbers, 11 the card's address, its first byte lowest, 12 profile (PCI
vendor in bits 0–15, device in 16–31), 13 policy generation, 14–63 zero.

### Binding, 8 words

| Word | What |
|---|---|
| 0 | stable ID |
| 1 | the volume's number, 0–127 |
| 2 | sectors, as in the volume's record |
| 3–4 | name, as in the volume's record |
| 5–7 | zero |

A public volume has a binding once something refers to it, and at most one. A volume without one can still be there.
The binding is what tells a volume from another one that later has the same number, size and name: removing the volume removes the
binding in the same publication, and its ID never comes again. This holds as long as only ratvisor and tools that know
this format write to the area.

### Image, 64 words

| Word | What |
|---|---|
| 0 | stable ID |
| 1–2 | name |
| 3 | stable ID of the machine that it was made of |
| 4–5 | its name |
| 6 | its slot |
| 7 | number of the hidden volume that has the state |
| 8 | number of the one that has the root, or 128 |
| 9 | stable ID of the disk that it was made from; 0 if and only if word 8 is 128 |
| 10 | the state's sectors: 2,048 for each MiB of memory, and 2,048 more |
| 11 | the root's sectors, at most 33,554,432; 0 if and only if word 8 is 128 |
| 12 | memory, MiB, 1–15,360 |
| 13 | processors, 1–64 |
| 14 | the state's version, 1 (`docs/STATE.md`) |
| 15 | CRC of the state's header: of all its 4096 bytes as they are on the volume, its own word 27 too |
| 16 | status, 1 READY |
| 17 | stable ID of the machine that it seals, or 0 |
| 18–63 | zero |

**A machine with word 6 not 0 is sealed by its image, and by that alone**: word 17 of the image is its ID, and so is word 3; and an image seals no other
machine than that. The two say the same memory and processors. A *suspended* machine (1) has the disk that it had: its words 9 and 10 are the image's 9 and
11. One *for branches only* (2) has no disk any more, and its image has a root.

## What fits together

`good` in `rv_volumes` checks the rows against each other, and the shell (`load_inventory`) what the machines and the network can
have. `tools/inventory.py` checks the same. Besides what is said above:

* A machine has 2 to 16,777,216 MiB, an even number, and whole gigabytes above 3,072.
* Without a disk, words 9 to 11 are 0. With the partition, word 11 is 1 and word 10 the partition's sectors. With a volume, word 10
  is 1 to 33,554,432.
* A private or unplugged port has no switch and no VLANs, an access port one and a trunk one to eight, all different.
* No two cards have the same address, a place without a machine or without word 23 having `02:72:61:74:76:30` plus its number in the
  last byte. An address is one card's, and given locally.
* A forward's binding generation is that of its machine's row, and its outside port is 1 to 39,999 but not 67 or 68.

## Volume records

A **public** record is the one of 0.1: `rvvolume` (`0x656d_756c_6f76_7672`), sectors, name, zeros in words 4–63, no CRC. A
**hidden** one belongs to an image:

| Word | What |
|---|---|
| 0 | `rvvolume` |
| 1 | sectors |
| 2–3 | zero |
| 4 | role: 1 state, 2 root |
| 5 | image ID |
| 6 | area ID |
| 7 | its own number |
| 8 | number of the other of the pair, or 128 |
| 9–62 | zero |
| 63 | CRC |

A place whose word 0 is anything else is free. A hidden volume is not listed, found by name, read, written, cloned, attached or deleted
by number as a public one is. Its record being there does not make an image: only a row in the selected bank does.

## Changes

**A publication** flushes, writes the bank that is not selected, flushes, writes sector 1 alone, and flushes. Until the last
write the old generation holds, and from it on the new one: a drive writes a sector as a whole or not at all, and nothing
else is assumed of it. If a write or flush fails, nobody knows which of the two holds. The area is then closed to changes until the
selector was read again from the same medium.

**BUILD**: a generation that names the targets comes before the first volume is made. The change is published by a generation
that has the new rows and no pending operation. If it is given up, the next generation has the same targets under CLEAN.

**CLEAN**: the generation that takes the rows away names their volumes as targets. Then the volumes are deleted, the drive
flushes, and the next generation has no pending operation. Only from then on can their numbers be used again.

**There are always generations left to end what is pending** (`Ends` of `rv_area`). A BUILD that is given up takes two more, a CLEAN takes one. So a BUILD is
published only as generation 2⁶⁴−3 or an earlier one, a CLEAN only up to 2⁶⁴−2, and what has nothing pending up to the last, 2⁶⁴−1; a later one is refused before
anything is written. At the last generation the inventory can still be used, but not changed.

**A pending operation that is found** when the area is opened is told, and refuses every other change. It is finished only when that
is asked for: BUILD becomes CLEAN, and CLEAN deletes the targets that are still there. A target that is there and is
not what its row says is not deleted, and the area is closed.

**Images.** What is done with one is always one publication, between what it needs and what it leaves:

| | Before | The publication | After |
|---|---|---|---|
| save | BUILD of the state and, with a disk, of the root; the root is made as a clone of the machine's volume; the state is written, its header last, and flushed | the image's row, and the machine suspended and sealed | |
| resume | every CRC of the state is right | the machine is an ordinary one on the disk that it had, no image, CLEAN of its volumes | **only now** its processors may be entered; then the volumes are removed |
| restore | BUILD of a public volume, made as a clone of the image's root | a machine on that volume. The image's own one keeps its ID and port, and is not sealed any more; its old disk is a volume that no machine has | |
| delete of a sealed disk | all of the image is read, and its checksums compared; if one is wrong nothing is changed | the machine is for branches only, without a disk; no binding; CLEAN of the volume | the volume is removed |
| discard | not of a machine's for branches only | no image, CLEAN of its volumes; a suspended machine is an ordinary one, and what its memory had is lost | the volumes are removed |

**The state is written in windows** of up to 256 sectors, and only while the BUILD that makes it is pending: from sector 8 on, in any order (`put_state` of `rv_area`), and
at the end the header, sectors 0–7, between two flushes: `rv_area` can write it only when the drive keeps all that it wrote before (`put_header`). So a header that is there is one of a whole state, and the generation that says that the image is ready
is written only after the drive has kept the header (`end_saving`). A save needs 4 chunks and 4 for each MiB of the machine's memory; the clone of the
disk needs none before one of the two is written. If they are not there, nothing is begun.

**Nothing is written to a sealed machine's volume, nor to an image's root**: no machine that is not an ordinary one is given a volume, and nobody reaches a hidden
one. So the memory of the state and the disk go together as long as there is the image.

**The upgrade** of an area of 0.1, which is never undone, needs a backup and that nothing is attached. It checks every record's
unused words, and takes sector 1 only if that has zeros, or is the empty selector of an upgrade that was cut off, with the
same chunks and, if the area has an ID, that ID. Else it writes nothing. An area without an ID gets the one of such a selector,
or a new one. It then flushes, writes the empty selector, flushes, writes the header, flushes. **Only sectors 1 and 0 change, in this order.**
Until the header is written the area is one of 0.1.

**Repair** is done on a copy, with `tools/inventory.py`, from a backup of the same area and the same generation. There is no
way to make a damaged inventory an empty one.

**Both readers judge alike.** `tools/regress/graphs.txt` has inventories with whether each is good, by this file: ratvisor's own code and
`tools/inventory.py` are both held to it.

**What the shell adds.** A change is published first, and only then used; if the drive does not say that it has it, nothing here is changed, and the area is
closed until `stor recover`. The graph that is used is the very one that was checked, and if a forward of it can't be set up, the area is closed. Of a
machine whose state is not 0 (suspended, or for branches only) neither port nor forwards are changed, and it does not start. An uplink
is used only with a card of the profile that its row has.

## Golden values

Area ID `0x1122334455667788`, 40 chunks. Everything not named is zero.

* `bank-1`: generation 1, next ID 1, nothing else.
* `bank-2`: generation 2, next ID 4. Machine in slot 2: ID 1, 1024 MiB, 2 processors, name `web`, disk 2 with volume ID 2 and
  1024 sectors, port 2 on switch 3, one VLAN, 10, address `0x030000005652` (52:56:00:00:00:03 on the wire), private index 2, binding generation 1.
  Switch in the first row: ID 3, `lan`. Binding in the first row: ID 2, number 5, 1024 sectors, `web-disk`.
* `bank-3`: generation 3, next ID 4. The volume is being deleted: the machine's disk is 0 with no volume and no sectors, there is no
  binding, and the head has CLEAN, phase 8, one target: 6 (number 5), public, 1024 sectors, ID 2, `web-disk`.
* `hidden`: 4096 sectors, state, image 9, number 6, the other is 7.

The first CRC is of all the bytes as a file. For a bank it is what the selector has; for a sector the one that matters is in word 63.

| What | Bytes | CRC of all | Word 63 of a sector | SHA-256 starts with |
|---|---|---|---|---|
| `header` | 512 | `c38de9a1` | `899addc0` | `3f064525b1cdc33d` |
| `selector-empty` | 512 | `182b5ba7` | `2ca48998` | `dafd756d7cd82f93` |
| `bank-1` | 131072 | `89b93456` | | `75c9202c2840d08c` |
| `selector-1` | 512 | `9fc5aca5` | `36ad4132` | `f1889a79a628a5ca` |
| `bank-2` | 131072 | `567b7e67` | | `a23a03065ed499b2` |
| `selector-2` | 512 | `bcfff750` | `69273ccc` | `403685082f8c66f0` |
| `bank-3` | 131072 | `4c5da146` | | `26247cb4014b2bc8` |
| `selector-3` | 512 | `286d6a76` | `11514ef1` | `cb111b40da8fb644` |
| `hidden` | 512 | `7635b76b` | `3d5dfebb` | `14ca98282d97959b` |

The header's bytes: `7276617265613032 2800000000000000 8877665544332211 0200000000000000`, zeros, `c0dd9a8900000000`.
