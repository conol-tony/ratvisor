# Volumes

How ratvisor keeps the disks of virtual machines as volumes: how to use them, what is in the partition, and
what belongs to this and is done or not. What is proved is in the
[README](../README.md#volumes-that-can-be-cloned-at-once).

## Use

Volumes are in a GPT partition of their own, on an NVMe drive or a USB disk (bulk-only, as most sticks are) with sectors of 512 bytes. The partition is known by its
**unique partition GUID**, `72617476-6973-6f72-8000-000000000040`. (The machines' own partitions have the
same GUID with 00 to 3f at the end.) ratvisor never makes or moves a partition: without one with that GUID it
touches no drive for volumes, and it reads and writes nothing outside of it. It needs 64.5 MiB besides the
volumes' content.

> **ratvisor takes the whole drive from the firmware** until `system boot`, like any NVMe drive with a machine's disk.
> For a USB disk that is the whole controller, with all that is plugged into it: ratvisor drives the disks and the keyboards there,
> and nothing else on it works meanwhile. If ratvisor does not find all of the disks there that it is to use within 15 s, the firmware gets
> the controller back, and volumes cannot be used until the next start.
> Try it on a scratch drive or in QEMU first. **Of all this only `stor format`, `vm create` and `stor attach` (under their earlier flat spellings) were reported to work on a real stick yet (issue 9).**

If both an NVMe drive and a USB disk have such a partition, the one on NVMe is used. Of more than one USB disk it is the first
that the firmware lists: ratvisor's own driver knows it by the port, and the ports of the hubs before it, where the firmware found it. If the firmware does not say where that is, or the disk there does not say what its volumes are when it is asked three times, volumes cannot
be used until the next start, and **no other disk is used instead**. The disk must be plugged in when ratvisor starts. ratvisor takes one USB
controller, so if machines' disks are on USB too, the volumes' disk has to be on the same one.

What is other on a USB disk:
- It may be unplugged. A request for volumes then fails at once, and does not wait for the disk. Once it is plugged in again, the volumes
  are looked at anew: a request that needed what was known before fails once, and the next one works. **Another disk is not
  taken for it**, even if its partition is at the same place and as large: `stor format` gives the area a name, a number that it makes up, and
  ratvisor uses a disk that is plugged in only if its area has the name that it knows. Else the commands say that it is another disk. To use
  that one, start ratvisor again. If a `stor format` fails, the disk is known by the new name and by the one that it had, as either may be
  what it holds; and before another `stor format` writes, it reads which of them that is. If it cannot, it writes nothing. A copy made byte by byte has the same name and would do, but not while the first disk is there.
  Do not change the volumes on another computer while ratvisor runs: it cannot see that.
- A disk that says of its data that some is missing, though it is all there, cannot be used: ratvisor believes it, and takes only what is whole.
- An area without a name (one that is not formatted yet, or was formatted before there were names) is used as it is found when ratvisor
  starts, but is not known again once its disk was unplugged, or reset after a failure, until ratvisor starts again.
- USB disks do not say how much they write whole when their power goes. ratvisor writes up to 64 KiB with one command, and counts on each sector
  alone being old or new after that, in any mix. What makes a change of the volumes real is a command of one sector; only `stor format` clears the old records with longer ones first. **A cheap stick may be slow**: one that was tried
  for machines' partitions wrote small pieces at 0.05 MB/s, and hung.
- While the disk does what it is asked, what is typed on a USB keyboard is noted (up to 15 keys), and shown before the next request of a machine is
  begun. So a key typed at the prompt waits for the one request that is under way, of up to 128 KiB, with a copy of 256 KiB for each chunk of it that is shared; if the disk itself stops for a
  while, as cheap ones do to tidy up, the key is shown after that. **What is typed while a command of the shell uses the disk (`vm create`, `stor clone`, `stor format`) is shown
  when that is done**, and the machines wait for it too. Machines with volumes take turns, a request each, also while keys are typed or one is held: then the machine
  whose turn it is gets one request between keys, and the others wait. Keys typed at the firmware's own keyboard or serial port are not noted so.
- A disk that is unplugged and plugged in again within milliseconds, while ratvisor still looks at it, may not be found again until it is unplugged once
  more: in QEMU that was so for 4 of 20 times without a wait, and for none of 19 with 3 s between. Volumes cannot be used meanwhile.
- Each flush is sent to the disk, whether or not it says that it keeps what is written for a while. A disk that does not know the
  command, and says just that, is trusted to keep what it wrote only if it also said, when it was asked for that (MODE SENSE), that it does not keep what is written for a while. If it says that it does, or said so once since ratvisor started, or does not say, or gives an answer to that which is anything but this one page, whole (such as one that ends early, or has more after the page, which could say something else; how much came is what the controller says, and if the disk says that less did, that is no answer either), or gives any other reason, the flush failed, and volumes cannot be used on that disk. **So some cheap sticks cannot be used: those that neither flush nor say that they have nothing to flush.**
- The shell's processor waits up to 30 s for each command to the disk, with its data and its answer. Then the controller has to stop what it does for the disk and
  let go of it, within 5 s, and the disk is reset. If the controller does not, ratvisor stops it, with all that is plugged into it, until the
  next start. If it does not even say that it stopped, it is not reset either, as that may be done only then; it gets nothing more but to be told again to stop, and ratvisor uses the buffers of the requests that its disks had for nothing else until it says so. At `system boot` or `system reboot` the firmware gets it as it is. Before a command it waits up to 30 s for what a machine asked of the same disk. Machines' requests for the disk wait meanwhile.

    stor format                   makes the partition ready, if its start is all zeros
    vm create web 2048 2          machine 0 web, with volume 0 web as its root drive: 8 GiB, that take room as they are written
    vm start web                  the first start puts Ubuntu there
    vm clone web web2             machine 1 web2, whose disk is volume 1 web2 (a clone of volume web)
    vm start web2

`vm create web 2048 2 16384` makes a larger root drive, and `vm create web 2048 2 0` a machine without one. If a
volume named `web` already exists, `vm create web 2048 2` refuses before making anything and suggests creating the
machine with `0` and attaching the volume with `stor attach web web`. A volume can also be made by itself and
be given to a machine that is stopped, in place of the disk that it had:

    stor create data 4096         volume 2 data, of 4 GiB, all zeros
    vm stop web
    stor attach data web          volume data is the disk of machine web; volume web stays, and is no machine's
    vm start web                  Ubuntu is put on volume data, as it has only zeros

After a reset there are no machines (machine names live in shell memory only), but the volumes and their names
are still on disk. `vm create web 2048 2 0` and `stor attach web web` give a machine its drive again.
`vm delete web` frees the machine name and leaves volume `web` intact; `stor delete web` removes it.

**Names, nameless volumes, and duplicates.** Every volume or machine name is 1 to 15 bytes matching
`[a-z][a-z0-9-]*`, in separate namespaces. `stor create NAME MIB` and `stor clone VOL NEW` assign the lowest
free volume number and require a new name (digit-first words in `NAME`/`NEW` are refused; there is no rename in
0.1.0). Everywhere an existing volume (`VOL`) or machine (`VM`) is accepted, either its name or its decimal
number works. Nameless volumes (from older areas or `tools/volumes.py import` without a name) are reachable by
number only, and list without a name (`volume 3: 64 MiB`), while `stor info 3` notes `(no name)`. If an outside
tool left two volumes with the same name, name lookup resolves to the lowest-numbered matching volume and higher
duplicates remain reachable by number.

**What the first start does.** The small Ubuntu, which `vm start` puts in the machine's memory, looks at the disk (`guest/root`). If
the disk has nothing but zeros, all of which it reads first, it makes an ext4 file system there, copies itself to it (about 80 MiB), and
goes on from there. In QEMU that took 28 s for 8 GiB, 17 s of them for the reading. Nothing that a disk says of itself has it written over: only that every byte of it was read, and is
zero. A disk that has anything else, or that cannot be read, is left as it is, and this Ubuntu then runs from memory, says so, and forgets everything when it
stops. That is so too if the machine was stopped while Ubuntu was being put there. To put it there all the same, **and lose all that the disk has**, log in as
`root` (the password is `ubuntu`) and type `ratvisor-root install /dev/vda`, and stop and start the machine.

A disk counts as a root drive if its file system has the label `ratvisor-root`, an `/init`, which is a file that can be run and no link, and a file `/.ratvisor-root` that has the file system's own UUID and a newline and not one byte
else, and is written last. That is looked at with the disk made read-only, and its journal left alone. Then the system checks and mounts it, and from then on it is the
machine's to write. So a disk that someone made to look just like a root drive is written as one.

`vm start` reads a volume's table of partitions first. It takes a volume for Ubuntu's cloud image if that is a GPT that Linux would take, with the right sums and 128
entries, whose first entry is in use and in its bounds, and has an ext4 file system that fits in it, with the label
`cloudimg-rootfs`. That it starts in the image's own way; with any other volume the small Ubuntu starts, which looks at the disk as
above. If the drive does not say what is there, the machine does not start, nor does it with a volume of no sectors.
What the file system has beyond its label is not looked at, so one that is damaged may still not come up. A machine's own partition is not looked at: it is always started as the cloud image
(`tools/make-disk.sh`), and if it has something else Linux waits for a root device that is not there.

| Command | What it does |
|---|---|
| `stor` (or `help stor`) | lists these commands |
| `stor list` | the volumes (number and name), whose disk each is by machine name, and the room that is left |
| `stor format` | makes the partition ready. Refused unless its first 192 sectors, all that this writes, are zeros |
| `stor format anyway` | the same whatever is there. **All volumes are lost**, and whatever else the partition held |
| `stor upgrade` | makes an area of 0.1 one with an inventory. There is no way back, and 0.1 can't use it then: **back it up first** |
| `stor recover` | reads the inventory again after the drive failed, and finishes the one change that was cut off |
| `stor create NAME MIB` | a new volume at the lowest free number named `NAME`, of 1 to 16384 MiB, all zeros |
| `stor clone VOL NEW` | a new volume at the lowest free number named `NEW`, with the same content as `VOL` |
| `stor delete VOL` | removes one that is no machine's disk |
| `stor info VOL` | its number, name (or `(no name)`), size, and whose disk it is |
| `stor read VOL SECTOR` | shows 512 bytes |
| `stor write VOL SECTOR TEXT` | writes a text there, and zeros up to 512 bytes; not if a running machine has the volume |
| `stor attach VOL VM` | the volume is that stopped machine's disk, in place of its partition if it has one |
| `stor detach VM` | the machine has no volume any more; the volume stays |
| `stor attach VOL VM cd` | the volume is in the CD drive of that stopped machine, which only reads it, and starts by UEFI firmware then ([the README](../README.md#a-system-from-an-iso-image)). While it is there it is not written, deleted or a machine's disk. The drive is empty again after ratvisor restarts |
| `stor detach VM cd` | the CD drive is empty |
| `vm clone VM NEW [cold]` | a new machine named `NEW`, which runs on from where `VM` is if that runs (below), with as much memory and as many processors, and a clone of the volume also named `NEW`; of a machine without a disk, one without a disk. It has the other's port with its own card, and no forwards. The disk of a machine that is a partition is not copied |
| `vm suspend VM [IMAGE]` | saves a machine that runs, with its memory, as an image (named `VM` if nothing is typed), and stops it; [below](#machines-that-are-saved-with-their-memory) |
| `vm resume [VM]` | the suspended machine goes on from there, on its own disk, and the image is used up |
| `vm restore IMAGE NEW [ROOT]` | a machine goes on from the image, on a new volume named `ROOT` (or `NEW`); the image stays |
| `stor images`, `stor image IMAGE` | the images; and what one of them needs |
| `stor discard IMAGE` | removes one for good |

**A machine that is stopped** is copied as its settings and its disk, and the new one is stopped too. At its first start `ratvisor-clone-id` (below) gives it a host name
and a machine ID of its own; without that program they are the first machine's. The SSH host keys are the same in both.

**A machine that runs** is forked: the new one gets a copy of its memory too, and goes on from the same moment, as a machine of its own. It is a job, which `vm job` shows;
the first machine stands still while its memory is copied, and then goes on. What that needs, and what comes of it:

- The volumes' area has an inventory. `stor format` of 0.2 makes one, and `stor upgrade` gives one to an area of 0.1 (there is no way back: make a backup first). Without one the clone is refused.
- As much memory in one piece as the machine has, and places for its processors, are free. All of its processors are of the shell's kind. On a computer with P and E cores `vm start` sees to that
  while the P cores have places ([which processors a machine gets](../README.md#how-it-runs-on-p-and-e-cores)); a machine that is on both is refused.
- `ratvisor-clone-id` runs in the machine. The small Ubuntu of `tools/make-guest.sh` has it, and so has the cloud image with the `user-data` of this version. **An Ubuntu that was put on its drive by an older ratvisor
  does not have it**, and the answer is `not cloned: network identity handoff unavailable`. So it is for a few seconds more after a machine's network comes up.
- That program gives the copy its own card address, host name, machine ID, random numbers and IP addresses, and only then may the copy use the network. If it cannot within 25 s, the copy is stopped, and stays with its disk. On a VLAN
  it listens for 7 s whether anybody has the new address. **SSH host keys, and what else programs keep in memory or on the disk, are the same in both.**
- `vm cancel` gives it up only until the drive is told of the new machine, which comes after the memory is copied. Until then what was made is taken back, and the first machine goes on. After that the answer is
  `too late to cancel`, and the clone is finished; `vm stop NEW`, `vm delete NEW` and `stor delete NEW` remove it then.
- **If the drive goes away meanwhile the job is blocked** until that very drive is back: the copy does not run, and the first machine may stand still so long. If the drive was not yet being told of the new machine, the clone is taken back then; else what the drive
  has decides, and the clone may be finished and run. `vm stop VM` ends the wait, but cuts the first machine's power. **So look at `vm job` and, once the drive is back, at `vm list` and `stor list` before you take the new name or its volume for free.**
- Forwarded ports still lead to the first machine alone. Connections that were open at that moment go on in the first machine only.

`vm clone VM NEW cold` copies the settings and the disk only, also while the machine runs. The new one is stopped, and starts from what the disk held at that
moment, as after a loss of power: the memory is not copied, and what Linux had not written yet is missing. Its names and keys are as those of a copy of a stopped machine.

If `vm clone` says that it is not done, there is no new machine, but for the copy of one that runs which was stopped as above. If the drive failed or the power went during it, that is known only once the area was read again: with an inventory
`stor recover` finishes or takes back what was begun, and `vm list` and `stor list` show what there is. Without an inventory a new volume may be left: `vm clone` says so, `stor list` shows it, and `stor delete` removes it. What was written to the volumes and not flushed can
be lost then, as after any request that the drive failed.

Volumes survive a reset. With an inventory the machines' definitions do too, with their disks and ports; all of them are stopped then, and what was in their memory is gone. Without one the machines are gone, and so is which volume a machine had: attach them again.

### Machines that are saved with their memory

    vm suspend web                saves machine web as image web, and stops it; its memory is free then
    vm resume web                 also after a restart of the computer: web goes on where it was, and the image is gone
    vm restore web web2           or: another machine goes on from there, on a disk of its own; the image stays, and can be used again

These are jobs, as a clone of a machine that runs is: `vm job` shows them, and `vm cancel` gives one up until the drive is told of the outcome.

- **What a save needs.** An area with an inventory; a machine whose disk is a volume, or that has none, not a partition; at most 15 GiB of memory; processors all of the shell's kind (not P and E cores
  mixed; `vm start` sees to that while there is room); two free volume numbers, or one for a machine without a disk; and as much room on the drive as the machine has memory, and 1 MiB more. Zeros are written too. What is missing is said, and the machine runs on.
- **While it is suspended** it does not run, its disk is sealed, its connections to the outside end, and no forwarded port leads to it. The ports lead to it again when it goes on.
- **`vm resume` needs the same kind of processor**, a clock of the same rate, and the switches and VLANs that the machine was plugged into. Else it says `unsupported CPU or ABI` or `saved network unavailable`, and the image stays. Where the processor does not
  say its clock's rate, ratvisor measures it at the start; if the computer is very busy just then the measure is wrong and the answer is the same. Start ratvisor again.
- **`vm restore` under the machine's own name** brings it back as itself. If its old disk is still there it stays, as a volume that no machine has, and keeps its name; so a new name for the disk has to be typed then: `vm restore web web web-next`. Once the old disk was deleted `vm restore web web` is enough. **Under any other name** it is another
  machine, and gets an identity of its own by `ratvisor-clone-id`, as a clone does; what is said there of SSH host keys is so here too.
- If the power goes during any of these, the drive has afterwards what was before or what was to be, whole; `stor recover` finishes or takes back what was begun. What is only in memory is lost: once a resume was told to the drive its image is used up, and if the power
  goes after that the machine is an ordinary one that is stopped, with its disk as it is, as after any loss of power.
- `stor discard` of a suspended machine's image loses what was in its memory: the machine is an ordinary one that is stopped, as after a loss of power.
- **An image holds all that was in the machine's memory, also keys and passwords, and it is not encrypted.** What was removed can still be on the drive until it is written over.

### New commands for a machine from before

The small Ubuntu is copied to a machine's drive at its first start, and stays as it was then. One that was made before `shutdown` was there, and before `reboot` started a machine again, gets both
like this, typed at its console as root:

    cat > /usr/sbin/reboot << 'END'
    #!/bin/sh
    sync; printf '\006' | dd of=/dev/port bs=1 seek=3321 2> /dev/null; sleep 5; exec /usr/sbin/halt
    END
    printf '#!/bin/sh\ncase " $* " in *" -r "*) exec /usr/sbin/reboot;; esac\nexec /usr/sbin/poweroff\n' > /usr/sbin/shutdown
    chmod 755 /usr/sbin/reboot /usr/sbin/shutdown

From outside, `tools/volumes.py` makes a file with such a partition for QEMU, puts a raw image in it as a
(optionally named) volume, checks it, looks up names (`name`, `find`), and reads volumes by number or name
(covered by host-side regression tests in `tools/test-volumes.py`). Thirty runs in QEMU, each on scratch files, with what they said in `tools/observed/`:

| Run | What it does | What it said |
|---|---|---|
| `tools/volumes-demo.py DIR` | the commands, a reset, and the file read from outside | [volumes.txt](../tools/observed/volumes.txt) |
| `tools/volumes-demo.py DIR --linux` | Ubuntu on a volume, cloned while it runs, and both at once | [volumes-linux.txt](../tools/observed/volumes-linux.txt) |
| `UNIT=256 tools/volumes-demo.py DIR --linux` | the same, on a drive that says that it writes 128 KiB whole when its power goes | [volumes-linux-unit.txt](../tools/observed/volumes-linux-unit.txt) |
| `UNIT=256 MDTS=1 tools/volumes-demo.py DIR` | the commands on a drive that writes 128 KiB whole but takes only 8 KiB at once, and fails what is longer | [volumes-short.txt](../tools/observed/volumes-short.txt) |
| `tools/volumes-beside.py DIR` | volumes used while a machine uses its partition of the same drive | [volumes-beside.txt](../tools/observed/volumes-beside.txt) |
| `tools/volumes-root.py DIR` | machines that boot from a root drive: `stor format`, `stor create extra 4096`, `vm create main 4096 2`, `vm start main`, `vm stop main`, `stor attach extra main`, `vm start main`. Ubuntu is put on each of the two drives once, and each keeps what is written to it | [volumes-root.txt](../tools/observed/volumes-root.txt) |
| `USB=1 tools/volumes-root.py DIR` | the same on a USB disk | [volumes-root-usb.txt](../tools/observed/volumes-root-usb.txt) |
| `tools/volumes-root.py DIR --stop` | a machine that is stopped while Ubuntu is put on its drive, and started again, which leaves the drive as it is until `ratvisor-root install` is typed; its clone; and a machine without a disk | [volumes-root-stop.txt](../tools/observed/volumes-root-stop.txt) |
| `tools/volumes-root.py DIR --other` | 23 volumes that are neither empty and large enough nor a system: text, file systems that look like a root drive but for one thing, tables of partitions that Linux would not take or that lead to no cloud image, and 1 to 35 sectors of zeros; and one that is looked at while a command fails: each is byte by byte what it was, and the machine starts from memory | [volumes-root-other.txt](../tools/observed/volumes-root-other.txt) |
| `USB=1 tools/volumes-demo.py DIR` | the commands, a reset, and the file read from outside, on a USB disk | [volumes-usb.txt](../tools/observed/volumes-usb.txt) |
| `USB=1 tools/volumes-demo.py DIR --linux` | Ubuntu on a volume on a USB disk, cloned while it runs, and both at once | [volumes-usb-linux.txt](../tools/observed/volumes-usb-linux.txt) |
| `USB=1 tools/volumes-beside.py DIR` | volumes used while a machine uses its partition of the same USB disk | [volumes-usb-beside.txt](../tools/observed/volumes-usb-beside.txt) |
| `tools/volumes-usb.py DIR` | a USB disk that is unplugged and plugged in again, fails a write and a read, and does not answer for 35 s; fails a read while `vm create` checks whether a volume name exists, while `stor create` looks for a free number, on named and numeric `stor attach`, and on the first sector of the volume of a machine that is started: no failed command is done, and each says why; and in its place another disk with the same partition table, with volumes of its own and without, while a machine has a volume: it is not used and not changed, and the first one works again. All outside of the area stays as it is | [volumes-usb-fails.txt](../tools/observed/volumes-usb-fails.txt) |
| `tools/usb-io.py DIR` | how fast volumes are on a USB disk that QEMU makes slow, and whether each key typed on a USB keyboard is shown, and how soon, while a machine writes, makes files, and reads; that two machines take turns then; and with `--control`, that it sees work which ended at once. Before issue 15: [usb-io-before.txt](../tools/observed/usb-io-before.txt) | [usb-io.txt](../tools/observed/usb-io.txt) |
| `tools/volumes-usb.py DIR --both` | with an area on NVMe and one on USB, the one on NVMe is used | [volumes-usb-both.txt](../tools/observed/volumes-usb-both.txt) |
| `tools/volumes-odd.py DIR` | a USB disk that is the script itself, and answers as none should: for another command, for less than all, with an error, with each reason for a refused flush that must not be believed and the one that may be, with a stall where the reason should come, and with data after 20 s and no answer after that, which ratvisor gives up 30 s after it gave the command. Sector 5, written before, stays; sector 7, whose write fails, has what it had or all of the new text, and which of them is said | [volumes-usb-odd.txt](../tools/observed/volumes-usb-odd.txt) |
| `tools/volumes-odd.py DIR --cache` | that disk loses what it was not told to flush, says so at first, and after a reset does not answer that question, nor knows how to flush: no write counts as done, and none is lost that did | [volumes-usb-cache.txt](../tools/observed/volumes-usb-cache.txt) |
| `tools/volumes-odd.py DIR --silent` | the same with a disk that never answers that question | [volumes-usb-silent.txt](../tools/observed/volumes-usb-silent.txt) |
| `tools/volumes-odd.py DIR --empty-page` | the same with one whose answer has the page on caching with a length of 0 | [volumes-usb-empty-page.txt](../tools/observed/volumes-usb-empty-page.txt) |
| `tools/volumes-odd.py DIR --sub-page` | the same with a page of the other form, in which other bytes say how long it is | [volumes-usb-sub-page.txt](../tools/observed/volumes-usb-sub-page.txt) |
| `tools/volumes-odd.py DIR --cut-page` | the same with an answer that ends before it says that it does | [volumes-usb-cut-page.txt](../tools/observed/volumes-usb-cut-page.txt) |
| `tools/volumes-odd.py DIR --two-pages` | the same with an answer that has the page twice: the first says that nothing is kept for a while, the second that it is | [volumes-usb-two-pages.txt](../tools/observed/volumes-usb-two-pages.txt) |
| `tools/volumes-odd.py DIR --cut-tail` | the same, but the answer ends within the second | [volumes-usb-cut-tail.txt](../tools/observed/volumes-usb-cut-tail.txt) |
| `tools/volumes-odd.py DIR --hidden-page` | the same with both pages whole, but the answer says that it ends after the first, and the disk that no more than that came | [volumes-usb-hidden-page.txt](../tools/observed/volumes-usb-hidden-page.txt) |
| `tools/volumes-odd.py DIR --shown-page` | the same, but the disk says how much came | [volumes-usb-shown-page.txt](../tools/observed/volumes-usb-shown-page.txt) |
| `tools/volumes-odd.py DIR --short` | the area's first sector comes as no bytes at all when ratvisor first looks, and the disk says that this went well: it is read again, and the disk is known by its name when it is found anew | [volumes-usb-short.txt](../tools/observed/volumes-usb-short.txt) |
| `tools/volumes-odd.py DIR --twice` | two `stor format` fail, one after the new name was written and one before that; then one that cannot read the name; the disk is known all the while. And the area's first sector cannot be read: the drive failed then, and nobody is told that there are no volumes | [volumes-usb-twice.txt](../tools/observed/volumes-usb-twice.txt) |
| `tools/volumes-odd.py DIR --two` | two disks with the same partition table and volumes of their own. The first never says what its area has: the second is not used, and neither is changed | [volumes-usb-two.txt](../tools/observed/volumes-usb-two.txt) |
| `tools/volumes-odd.py DIR --two-once` | the same, but the first says it when it is asked again, and is used | [volumes-usb-two-once.txt](../tools/observed/volumes-usb-two-once.txt) |
| `tools/volumes-odd.py DIR --hub` | QEMU's own USB disk behind two hubs is found there | [volumes-usb-hub.txt](../tools/observed/volumes-usb-hub.txt) |

A controller that does not let go of a disk was tried only with a ratvisor that was changed to give its commands wrong: it stopped the controller, and
the shell went on without volumes. QEMU's always stops. For one that does not, `tools/usb-dead.py` runs the driver's compiled code by itself, outside of a machine, against
memory in the place of a controller that answers nothing ([what it said](../tools/observed/usb-dead.txt)): the controller is not reset, none of its registers is written after it was told to stop, no disk gets another request,
and the buffer of the one that was under way is not used again until the controller says that it stopped. Port 64 of a controller was not tried: QEMU's has fewer.

## Format

Numbers are 64-bit little-endian words, and sectors have 512 bytes, counted from the partition's start.

| Sector | What |
|---|---|
| 0 | the bytes `rvolumes`, then *n*, how many chunks there are, then the area's name: a number that `stor format` makes up, or 0 for none |
| 64 + *v* | volume *v*, 0 to 127: record sector (magic `rvvolume`, size in sectors, and optional name; see table below) |
| 1024 + 1024 *v* | its map: 65536 words, one for each 512 sectors of the volume: 0 for zeros, or *p* + 1 for chunk *p* |
| 132096 + 512 *p* | chunk *p*, 0 to *n* - 1 |

Volume record sector (sector 64 + *v*):

| Word | Bytes | Field | Encoding |
|---|---|---|---|
| 0 | 0–7 | magic | the ASCII bytes `rvvolume` (`0x656d756c6f767672` little-endian) if the volume is there; any other value means no volume |
| 1 | 8–15 | size | size in 512-byte sectors, 64-bit little-endian, at most 33554432 |
| 2–3 | 16–31 | name | 16 bytes, stored zero-padded as two 64-bit little-endian words (bytes 0–7 in word 2, bytes 8–15 in word 3). All-zero means nameless. A valid name is 1–15 bytes of lowercase ASCII: first byte `a`–`z` (`0x61`–`0x7a`), remaining bytes `a`–`z`, `0`–`9` (`0x30`–`0x39`), or `-` (`0x2d`), followed by zero bytes through byte 15 (byte 15 is always `0x00`) |
| 4–63 | 32–511 | reserved | zero-filled when written; unused |

- The sector layout and the area's identity in sector 0 are unchanged. The old format left words 2–63 of a record sector unspecified, and previous ratvisor writers zero-filled them, so existing records load as nameless.
- A record whose name field is invalid (neither all zeros nor a valid 1–15 byte zero-padded name) is still loaded: it is reachable by volume number only and never matches a name lookup.
- Multiple nameless volumes are allowed. Creating or cloning a volume refuses a malformed name or a non-empty name already used by another present volume, and a clone writes its own name rather than copying its source's. Duplicate names can still exist on disk (for example from an older ratvisor cloning a named volume by copying its whole record sector); lookup by name scans volumes 0 to 127 in order and returns the lowest volume carrying that name.
- A volume's name is published atomically in `create` or `clone`'s single-sector record commit. There is no rename operation in 0.1.0.
- The map of a volume that is not there means nothing, and neither do words 4–63 of a record's sector.
- A chunk that several places in the maps lead to is shared, and is not written. How many lead to each is
  counted at the start and is not in the partition. A chunk that none leads to is free.
- What makes a change of a record or a map real is one sector, written after a flush of what it leads to, and flushed itself. `stor format` clears all records before that with longer
  writes, and a new volume's map is written with such before its record.
- There is no version number and no checksum. Another format would have another first word.

### An area with an inventory (0.2)

0.2 gives the area an inventory: which machines, switches, images and public volumes there are, and what is under way. Every byte
of it is in [INVENTORY.md](INVENTORY.md). The first word is `rvarea02` then; records, maps and chunks stay as above.
`rv_volumes` and `rv_area` have what follows, proved but for what the drive holds, and the shell uses it. `stor format` makes an area with an
inventory; `stor upgrade` makes one of an area of 0.1. **ratvisor 0.1 can't use either, and there is no way back.** On an area of 0.1 all works as in 0.1,
and what an inventory would keep is told as `volatile, inventory not saved`.

- **Mounting** (`select`) looks at all of it and writes nothing: the header, the selector in sector 1, the one bank that this names, each
  volume's record and map, and that the bank and the volumes agree. If anything is not as it should be, the area is closed, and
  why is told (`closed`). The other bank is never taken instead, nor an empty inventory. An operation that is found pending is told, and not finished.
- **While it is mounted, no request that names a volume by its number alone does anything**: `make`, `copy`, `remove`, `store`, `fetch`,
  a machine's requests, and `renew` with or without `anyway`. `renew` also refuses an area whose header is damaged and that has a selector.
- **A change** is a draft of the whole next inventory. `publish` refuses it, without a write, unless it is of this area and the next generation; no two
  places in it have the same ID or volume; it can come after the one that is selected (IDs are never given again, a pending operation only ends, or
  is given up); each volume that a row refers to is there with just the record that the row says; and each volume that was to
  be removed is gone. A crash at any point leaves the old inventory or the new one, as a whole, and every volume.
- **Volumes** are made (`make_target`, `branch_target`) only as targets of a pending BUILD, and removed (`clean_target`) only as targets of a pending
  CLEAN, with the record that the inventory says. A target that is there with another record is not removed: the area is closed.
- **A saved machine** has a volume for its state and, if it has a disk, one more: the image's root, a clone of the machine's volume. Nobody reaches either by its number or
  its name. The state is written while its BUILD is pending (`put_state`, up to 128 KiB at a time), and gets its header last, when the drive keeps the rest (`end_saving`).
  While the machine is suspended it has no disk at all, whatever it asks for: not its volume, which must stay as it was when the memory was saved, nor the partition for its number.
  `get_header` gives a header only if it is the very one that the inventory was published with. All this is done and proved in `rv_area`. The shell's jobs use it (docs/INTERFACES.md, "One job"); `LIVE_SAVE` in `rv_shell` has them on.
- **After the drive failed a request**, the area is closed until `select` read it again. It takes only the same generation of the same area, or,
  after a publication that failed, that one. Else the answer is that it is another disk, or an older state of this one.
- **`recover`** gives up what is pending, when that is asked for. It can be cut off anywhere and asked for again.
- **`upgrade`** makes an area of 0.1 one of 0.2. There is no way back, so **make a backup first**. No machine may have a volume. It writes sector 1, flushes, writes
  sector 0, flushes, and nothing else: until the last write it is an area of 0.1, and the upgrade can be done again. It is refused if a record or the header has something in the words that
  0.1 left free, or if sector 1 has anything but zeros or the empty selector of such an upgrade. `stor format` of 0.1 does not write sector 1, so on a partition that had something else there
  before `stor format anyway`, the upgrade is refused.
- It relies on what 0.1 relies on: a sector of 512 bytes is written as a whole or not at all, and what was flushed stays.

A publication is 1 write of 128 KiB, 1 of 512 bytes, and 3 flushes, after reading the 128 records. The shell's processor waits for all of it.

`tools/volumes-images.py OUT` and `tools/volumes-state.py OUT` run the compiled code of `rv_volumes` and `rv_area` as ordinary programs over an area in a file: they save,
resume, restore and discard machines, cut the power after each write and flush, have each request of a save's end fail in turn, and have `tools/inventory.py` judge what is left.

`tools/volumes.py format FILE --v2` makes an area with an empty inventory, for tests. `tools/inventory.py check FILE` and `list FILE` read one, and
`repair FILE BACKUP NEW` writes a new file from a damaged one and a backup of the same area and generation. It refuses if the damaged file no longer says which area and generation it
is, if a later generation may have been selected, or if the volumes are not what the backup's inventory says.

## What belongs to this

What "a copy-on-write store for the machines' disks" takes, and where each part is.

| Part | State |
|---|---|
| The store: create, clone, delete, read, write, crashes | done, proved (`rv_volumes`) |
| A `Store` over a real drive | done for NVMe and USB (`rv_area`, over `rv_nvme` or `rv_usb`): proved, but for what the drive holds, which small foreign functions state on trust |
| The inventory of 0.2 | done and proved in `rv_volumes` and `rv_area`, with tools to check and repair it from outside. The shell uses it |
| Saved machines on it | the volumes, the windows and the publications are done and proved in `rv_volumes` and `rv_area`; the shell's commands for them are there (`LIVE_SAVE` in `rv_shell`; tested in QEMU only) |
| The queue that it shares with the machines' partitions | done: a slot of its own, and what ends meanwhile is kept for its machine (`OVER`) |
| Where the area is, and finding it again | done: the partition's GUID, the first sector's word, and `load`'s checks at the shell's start |
| Bounds of the drive | done: `rv_nvme`'s proof that a command stays in its partition holds for this one too |
| Not destroying other data | done: only a partition made for this; `stor format` looks first; `stor delete` and `stor format` spare machines' disks |
| Memory for the counts | done: 18 MiB more of ratvisor's own memory with the shell, for up to 1 TiB of chunks |
| Shell commands, and a machine's disk on a volume | done. Proved from the typed line to what is told: `vm create`, `vm clone`, `vm delete` (`delete_keeps`), `vm start` (`Probed`), and `stor format`, `stor list`, `stor info`, `stor create`, `stor clone`, `stor delete`, `stor attach`, `stor detach`, `stor write`, `stor read` (`VolumeCommands`), plus refusal and drive-failure preservation (`refused_state`, `UnchangedOrFailed`). Not proved: what text is printed to the screen (including `stor list` and `stor info` output formatting and owner text) or that a command that could succeed does not fail |
| A root drive for each new machine | done: `vm create` makes it, and the small Ubuntu puts itself there at the first start. That `vm start` reads the first sector of that machine's volume, and does not go on if it cannot, is proved (`Probed`); what it makes of that, and what the guest does, is not |
| More than one disk for a machine; the cloud image on a drive that `vm create` makes | not done: `stor attach` replaces the machine's disk, and `tools/volumes.py import` puts the cloud image in a volume from outside |
| The clone of a machine | done: `vm clone VM NEW`, stopped or as it runs (`LIVE_FORK` in `rv_shell`; tested in QEMU only). If the drive fails in it, `stor recover` finishes it or takes it back; without an inventory there is no new machine, but a new volume may be left, which no machine has; and what was written to any volume and not flushed may be lost, as after any failure |
| A drive that writes less than a command whole when its power goes | done: writes to the area are at most what the drive states for that (NAWUPF), or one sector if it states nothing, and never more than it takes at once (MDTS). USB disks state nothing, and get up to 64 KiB in one command: each sector alone is trusted to be old or new |
| Flushes: the machines' own, and before `system boot` and `system reboot` | done |
| After the drive failed a request | done: the volumes are loaded again before the next one |
| A drive that neither answers nor stops | done: its requests fail and their buffers are not used again until it has stopped. The shell waits 30 s for each command that is not answered, not for each request |
| Reading and writing the format from outside | done (`tools/volumes.py`), and thirty scripted runs in QEMU |
| USB disks | done for the bulk-only kind with 512-byte sectors: one command at a time, of up to 64 KiB, and no waiting for a disk that is not there. Proved like NVMe, but for how the disk is found and what else uses it (see the README) |
| Disks that the firmware drives (SATA) | not done: such a request is an answer to the firmware's side, so ratvisor cannot wait for it within a command |
| Which volume a machine has, after a reset | done with an inventory, which keeps the machines' definitions too; without one neither is kept |
| Speed | not done: each request reads the record and a sector of the map again; one request at a time, for all machines, while the shell's processor waits; and where an NVMe drive does not state its power-fail unit each write is one command per 512 bytes, which gave 4.7 MB/s for one `dd` in QEMU |
| Giving room back (TRIM), growing a volume, areas over 1 TiB, more than one area | not done |
| Another host name for a clone | not done: that is the guest's own data |
| A run on a real drive | **not done but for what issue 9 reports**: `stor format`, `vm create` and `stor attach` (under their earlier flat spellings) on a stick. Root drives ran in QEMU only |
