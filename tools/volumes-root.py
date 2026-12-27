#!/usr/bin/env python3
"""Runs ratvisor's shell in QEMU/KVM on a scratch file, and makes virtual machines whose Ubuntu boots from a root
drive in the volumes: `create` makes the drive, and the first start puts Ubuntu there.

usage: volumes-root.py RUN_DIR [--stop | --other]

Without an option it does what was reported in issue 9, where the second start waited for a root device that was not
there:

    stor format, stor create extra 4096, vm create main 4096 2, vm start main, vm console main, vm stop main, stor attach extra main, vm start main, vm console main

and then looks whether each drive kept what was written to it. With --stop, a machine is stopped while Ubuntu is
being put on its drive, and started again, which leaves the drive as it is until someone types that Ubuntu is to be put there;
and a machine is cloned, and one is made without a disk. With --other, volumes that have something else on them are a machine's
disk, one after the other: none may be written, not one byte, and the machine starts all the same.

It needs what tools/fetch-guest.sh gets, and 1 GB for the scratch file. RUN_DIR gets the same files as from
tools/volumes-demo.py, whose environment it takes too: with USB=1 the drive is a USB disk. No drive of this computer is
used. The exit status is 0 if all is as it should be."""
import importlib.util, os, re, shutil, subprocess, sys, time, zlib

HERE = os.path.dirname(os.path.realpath(__file__))
spec = importlib.util.spec_from_file_location("demo", f"{HERE}/volumes-demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
PROMPT = demo.PROMPT


class Run:
    def __init__(self, shell, report):
        self.shell, self.report = shell, report

    def ask(self, line, what=None, fits=""):
        said, took = self.shell.ask(line)
        self.report.say(f"\n{PROMPT}{line}    ({took * 1000:.0f} ms)" + ("\n" + said if said else ""))
        if what:
            self.report.expect(what, re.search(fits, said, re.M))
        return said

    def console(self, vm, slot, wanted=None, seconds=240):
        """Shows a machine's console up to its login, or to what is wanted, and gives what the system said of its disk."""
        self.shell.type(f"vm console {vm}")
        said = self.shell.until(wanted or rf"vm{slot} login: ", seconds)
        lines = [l.strip() for l in said.splitlines() if re.match(r"ratvisor-root:|Ubuntu 24|vm\d+ login:|ALERT|Gave up", l.strip())]
        self.report.say(f"\n{PROMPT}vm console {vm}\n" + "\n".join(lines))
        return said

    def login(self, vm, user="ubuntu"):
        for text, then in ((user, "Password: "), ("ubuntu", r"[$#] ")):
            self.shell.type(text)
            self.shell.until(then, 60)
        self.shell.type("stty -echo; PS1=; bind 'set enable-bracketed-paste off'; echo READ''Y")
        self.shell.until(r"READY\s", 60)

    def there(self, vm, line, what=None, fits=""):
        self.shell.count += 1
        self.shell.type(line + f'; echo "EN""D-{self.shell.count}-$?"')
        said = self.shell.until(rf"END-{self.shell.count}-\d+", 240)
        said = "\n".join(l.strip() for l in said.splitlines() if l.strip()).replace(f"END-{self.shell.count}-", "exit status ")
        self.report.say(f"\nubuntu@vm{vm}$ {line}\n{said}")
        if what:
            self.report.expect(what, re.search(fits, said, re.M))

    def leave(self):
        self.shell.io.sendall(b"\x1d")
        self.shell.until(PROMPT, 20)


ROOT = "findmnt -n -o SOURCE,FSTYPE /"
FROM_DRIVE = r"^/dev/vda +ext4$"


def reported(run):
    """The commands of issue 9, and then what each drive has kept."""
    ask, expect = run.ask, run.report.expect
    ask("stor format", "the partition is made ready", r"chunks of")
    ask("stor create extra 4096", "a volume is made, all zeros", r"^created volume 0 extra$")
    ask("vm create main 4096 2", "a machine is made, with a root drive among the volumes", r"^created vm 0 main with volume 1 main as its root drive")
    ask("stor list", "it is there", r"^volume 1 main: 8192 MiB, the disk of vm main$")
    ask("vm start main", "it starts", r"^started vm main")
    expect("Ubuntu is put on the drive", "ratvisor-root: done" in run.console("main", 0))
    run.login(0)
    run.there(0, ROOT, "it runs from the drive, not from memory", FROM_DRIVE)
    run.there(0, "echo written to the root drive > kept; sync")
    run.leave()
    ask("vm stop main", "stopped", r"^stopped$")
    ask("stor attach extra main", "the other volume is its disk now, and the first one stays", r"^attached\nvolume 1 main was its disk, and stays")
    ask("vm start main", "it starts", r"^started vm main")
    expect("Ubuntu is put on this one too, as it is empty", "ratvisor-root: done" in run.console("main", 0))
    run.login(0)
    run.there(0, ROOT, "it boots from the volume that was attached", FROM_DRIVE)
    run.there(0, "ls kept; echo written to volume 0 > kept; sync", "which is another drive", r"cannot access 'kept'")
    run.leave()
    ask("vm stop main", "stopped", r"^stopped$")
    ask("vm start main", "it starts again", r"^started vm main")
    expect("nothing is put on the drive again", "being put" not in (said := run.console("main", 0)) and "putting" not in said)
    run.login(0)
    run.there(0, "cat kept", "what was written is there", r"^written to volume 0$")
    run.leave()
    ask("vm stop main", "stopped", r"^stopped$")
    ask("stor attach main main", "its first drive is its disk again", r"^attached\nvolume 0 extra was its disk")
    ask("vm start main", "it starts", r"^started vm main")
    run.console("main", 0)
    run.login(0)
    run.there(0, "cat kept", "that has kept what was written too", r"^written to the root drive$")
    run.leave()
    ask("vm stop main", "stopped", r"^stopped$")
    ask("vm delete main", "the machine is deleted, and its drive stays", r"^deleted\nvolume 1 main was its disk, and stays")
    ask("stor list", "both volumes are there", r"^volume 0 extra: 4096 MiB\nvolume 1 main: 8192 MiB$")


def stopped(run):
    """A stop while Ubuntu is put on the drive, a clone, and a machine without a disk."""
    ask, expect = run.ask, run.report.expect
    ask("vm create mem 1024 1", "without a volume to put it on no machine is made", r"^not created")
    ask("vm create mem 1024 1 0", "unless it is to have no disk", r"^created vm 0 mem, which has no disk: it runs from memory$")
    ask("stor format", "the partition is made ready", r"chunks of")
    ask("vm create box 256 1 1024", "a small machine is made, with a root drive of 1 GiB", r"^created vm 1 box with volume 0 box as its root drive, MiB: 1024$")
    ask("vm create big 1024 2 16385", "a root drive that is too large is refused", r"^not created")
    ask("vm start box", "it starts", r"^started vm box")
    run.console("box", 1, r"ratvisor-root: putting Ubuntu on [^\r\n]*")
    time.sleep(1)                           # it takes 4 s at least, and says how far it is only each 5 s
    run.leave()
    ask("vm stop box", "it is stopped while Ubuntu is put on the drive", r"^stopped$")
    ask("vm start box", "it starts again", r"^started vm box")
    said = run.console("box", 1)
    expect("the disk is left as it is, as it is not empty, and the system says what to type", "is left as it is" in said and "putting" not in said)
    run.login(1, "root")
    run.there(1, "ratvisor-root install /dev/vda", "Ubuntu is put there when that is typed", r"ratvisor-root: done")
    run.leave()
    ask("vm stop box", "stopped", r"^stopped$")
    ask("vm start box", "it starts again", r"^started vm box")
    expect("nothing is put on the drive again", "putting" not in run.console("box", 1))
    run.login(1)
    run.there(1, ROOT, "it runs from the drive", FROM_DRIVE)
    run.there(1, "echo written before the clone > kept; sync")
    run.leave()
    ask("vm clone box copy cold", "its disk is cloned while it runs", r"^created vm 2 copy with volume 1 copy$")
    ask("vm start copy", "the clone starts", r"^started vm copy")
    expect("nothing is put on its drive", "putting" not in run.console("copy", 2))
    run.login(2)
    run.there(2, "cat kept; hostname", "it has what the first had, and its own name", r"^written before the clone\nvm2$")
    run.leave()
    ask("vm start mem", "the machine without a disk starts", r"^started vm mem")
    run.console("mem", 0)
    run.login(0)
    run.there(0, ROOT, "it runs from memory", r"^\S+ +(rootfs|tmpfs|ramfs)$|^exit status 1$")
    run.leave()
    for vm in ("mem", "box", "copy"):
        ask(f"vm stop {vm}", "stopped", r"^stopped$")


ID = "0b8f3c52-6f0e-4e0a-9a51-3d1c7a2e9f10"
MARK = b"ratvisor: Ubuntu is being put on this disk"       # what an older version of guest/root believed


def foreign(folder):
    """Disks that have something on them, each with what the system is to say of it."""
    def file(name, mib):
        with open(path := f"{folder}/{name}.raw", "wb") as made:
            made.truncate(mib << 20)
        return path

    def put(path, at, what):
        with open(path, "r+b") as made:
            made.seek(at)
            made.write(what)

    marked = file("marked", 512)
    put(marked, 1024, b"USER-DATA")
    put(marked, (512 << 20) - 512, MARK)
    signed = file("signed", 64)
    put(signed, 510, b"\x55\xaa")
    late = file("late", 1024)
    put(late, 2000000 * 512, b"this is not to be lost")
    unlike = "the disk has the label of a root drive"

    def root(name, orders="", mib=32):
        """A file system with the label of a root drive, and what debugfs makes of it, which may use files made here."""
        path = file(name, mib)
        subprocess.run(["mke2fs", "-q", "-F", "-t", "ext4", "-L", "ratvisor-root", "-U", ID, path], check=True)
        done = subprocess.run(["debugfs", "-w", "-f", "/dev/stdin", path], text=True, check=True, capture_output=True, input=orders)
        if [l for l in done.stderr.splitlines() if not l.startswith("debugfs ")] :
            sys.exit(f"volumes-root.py: debugfs says {done.stderr}")
        return path

    def record(name, what):
        with open(path := f"{folder}/{name}.record", "wb") as made:
            made.write(what)
        return f"write {path} .ratvisor-root\n"

    right = record("right", f"{ID}\n".encode())
    init = f"write {HERE}/../guest/init init\nset_inode_field init mode 0100755\n"

    def table(name, mib=64, start=2048, long=65536, kind=None, spoil=None):
        """A disk with a table of partitions, and at the first one's place a file system with the cloud image's label."""
        path, part = file(name, mib), file(f"{name}-part", 32)
        subprocess.run(["mke2fs", "-q", "-F", "-t", "ext4", "-b", "4096", "-O", "64bit,^metadata_csum", "-L", "cloudimg-rootfs", part], check=True)
        if kind == "upper":          # as the start of a file system of 2^32 + 8192 blocks, whose lower half fits
            with open(part, "rb") as made:
                made.seek(1024)
                block = made.read(1024)
            if not block[0x60] & 0x80:
                sys.exit("volumes-root.py: mke2fs made a file system without the feature 64bit")
            put(part, 1024 + 0x150, (1).to_bytes(4, "little"))
            groups = -(-(2 ** 32 + 8192) // int.from_bytes(block[0x20:0x24], "little"))
            put(part, 1024, (groups * int.from_bytes(block[0x28:0x2c], "little")).to_bytes(4, "little"))
            if "4294975488" not in subprocess.run(["dumpe2fs", "-h", part], capture_output=True, text=True).stdout:
                sys.exit("volumes-root.py: dumpe2fs does not find that count of blocks")
        with open(part, "rb") as made:
            put(path, start * 512, made.read())
        os.remove(part)
        subprocess.run(["sfdisk", "-q", "--wipe", "never", path], input=f"label: gpt\nstart={start}, size={long}, type=linux\n", text=True, check=True)
        if kind == "unused":                                # both tables, with right sums
            last = (mib << 11) - 1
            for head, entries in ((1, 2), (last, last - 32)):
                with open(path, "r+b") as made:
                    made.seek(entries * 512)
                    all_ = bytearray(made.read(128 * 128))
                    all_[:16] = bytes(16)
                    made.seek(entries * 512)
                    made.write(all_)
                    made.seek(head * 512)
                    first = bytearray(made.read(92))
                    first[88:92] = zlib.crc32(all_).to_bytes(4, "little")
                    first[16:20] = bytes(4)
                    first[16:20] = zlib.crc32(first).to_bytes(4, "little")
                    made.seek(head * 512)
                    made.write(first)
            said = subprocess.run(["sfdisk", "--verify", path], capture_output=True, text=True)
            if said.returncode or "No errors detected" not in said.stdout:
                sys.exit(f"volumes-root.py: sfdisk says {said.stdout}{said.stderr}")
        if spoil is not None:
            with open(path, "rb") as made:
                made.seek(spoil)
                was = made.read(1)[0]
            put(path, spoil, bytes([was ^ 1]))
        return path

    else_ = "the disk has something else on it"
    made = [("text and an old mark", marked, else_),
            ("0x55 and 0xaa only", signed, else_),
            ("a text near the end", late, else_),
            ("the label of a root drive, and nothing in it", root("named"), unlike),
            ("the same with an /init, and not unmounted", root("dirty", init + "feature needs_recovery\n", 64), unlike),
            ("the same with a record that has a zero byte after the UUID", root("zero", init + record("zero", ID.encode() + b"\0\n")), unlike),
            ("the same with a record that has no newline", root("short", init + record("short", ID.encode())), unlike),
            ("the same with a record that goes on", root("long", init + record("long", f"{ID}\n\n".encode())), unlike),
            ("the right record, and a folder /init", root("folder", "mkdir init\n" + right), unlike),
            ("the right record, and a link /init", root("link", init.replace(" init", " real") + "symlink init real\n" + right), unlike),
            ("the right record, and an /init that cannot be run", root("still", init + "set_inode_field init mode 0100644\n" + right), unlike),
            ("the cloud image's label where an entry that is not in use leads", table("unused", kind="unused"), else_),
            ("the same in a partition of 2 sectors", table("two", long=2), else_),
            ("the same in a partition that is shorter than the file system", table("cut", long=32768), else_),
            ("the same with a count of blocks whose upper half is not 0", table("upper", kind="upper"), else_),
            ("the same with a header whose sum is wrong", table("sum", spoil=512 + 16), else_),
            ("the same with a table whose sum is wrong", table("sums", spoil=1024 + 128 * 60), else_)]
    empty = file("no-table", 64)
    subprocess.run(["sfdisk", "-q", empty], input="label: gpt\nstart=2048, size=65536, type=linux\n", text=True, check=True)
    made.append(("a table of partitions, without a file system", empty, else_))
    for sectors in 1, 2, 3, 34, 35:
        path = file(f"zeros{sectors}", 0)
        os.truncate(path, sectors * 512)
        made.append((f"{sectors} sectors of zeros", path, "the disk is too small for Ubuntu"))
    return made


# A `cmp` that finds everything the same. It reads what it is given in a pipe, as the real one does: otherwise it may be gone
# before `printf` writes, which then fails, and with it, under `pipefail`, the whole comparison.
CMP = "cmp() { [ $# != 3 ] || cat > /dev/null; }; export -f cmp"


def other(run):
    """Volumes with something on them that is no system: each is left as it is, byte by byte."""
    ask, expect = run.ask, run.report.expect
    zero = next(vol for vol, (name, _, _) in enumerate(run.foreign) if "zero byte" in name)
    ask(f"stor clone {zero} clone", "one is cloned, for later", r"^cloned volume \d+ clone$")
    ask("stor list", "the volumes are there, written from outside", r"^volume 5: ")
    ask("vm create host 1024 2 0", "a machine is made without a disk", r"^created vm 0 host")
    for vol, (name, _, says) in enumerate(run.foreign):
        run.report.say(f"\n== Volume {vol}: {name} ==")
        ask(f"stor attach {vol} host", "it is the machine's disk", r"^attached")
        ask("vm start host", "it starts", r"^started vm host")
        said = run.console("host", 0)
        expect("Ubuntu says that it leaves the disk as it is, and starts from memory",
               says in said and ("is left as it is" in said or "too small" in says) and "runs from memory" in said and "putting" not in said)
        if "zero byte" in name:
            failing(run, vol)
        run.leave()
        ask("vm stop host", "stopped", r"^stopped$")
    run.report.say("\n== Volume clone: the same clone with no command that fails, so that what failed is what kept the other from being written ==")
    ask("stor attach clone host", "it is the machine's disk", r"^attached")
    ask("vm start host", "it starts", r"^started vm host")
    run.console("host", 0)
    run.login(0, "root")
    run.there(0, f"{CMP}; ratvisor-root /dev/vda /mnt", "it is taken for a root drive, and mounted", r"^exit status 0$")
    run.leave()
    ask("vm stop host", "stopped", r"^stopped$")


CLONE = 100
FAILING = [("reading the label", "blkid", '[[ $* != *LABEL* ]]'), ("reading the UUID", "blkid", '[[ $* != *UUID* ]]'),
           ("making the disk read-only", "blockdev", '[ $1 != --setro ]'), ("asking whether it is", "blockdev", '[ $1 != --getro ]'),
           ("making it writable again", "blockdev", '[ $1 != --setrw ]'), ("unmounting it", "umount", "return 2")]


def failing(run, vol):
    """In the machine, whose disk is a root drive but for its record: with a `cmp` that finds the record right, each of the other
    commands does what it should, says the right thing, and then says that it failed. The disk may not be written."""
    run.login(0, "root")
    run.there(0, CMP)
    for what, name, fails in FAILING:
        run.there(0, f'{name}() {{ command {name} "$@"; {fails}; }}; export -f {name}; ratvisor-root /dev/vda /mnt; got=$?; unset -f {name}; '
                     f"umount /mnt 2> /dev/null; blockdev --setrw /dev/vda; (exit $got)", f"{what} fails: the disk is left as it is", r"is left as it is[\s\S]*^exit status 1$")


def main():
    parts = {"--stop": stopped, "--other": other}
    if len(sys.argv) not in (2, 3) or sys.argv[2:] and sys.argv[2] not in parts:
        sys.exit(__doc__)
    does = parts[sys.argv[2]] if sys.argv[2:] else reported
    folder = os.path.realpath(sys.argv[1])
    os.makedirs(f"{folder}/esp/EFI/ratvisor", exist_ok=True)
    for name in ("vmlinuz", "initrd", "initrd-disk"):
        shutil.copyfile(f"{HERE}/../images/shell/{name}", f"{folder}/esp/EFI/ratvisor/{name}")
    disk, sock = f"{folder}/disk.raw", f"{folder}/serial.sock"
    for old in (disk, sock):
        if os.path.exists(old):
            os.remove(old)
    subprocess.run([sys.executable, f"{HERE}/volumes.py", "make", disk, "8192"], check=True)
    others = foreign(folder) if does is other else []
    if len({path for _, path, _ in others}) != len(others):
        sys.exit("volumes-root.py: two volumes are made from one file")
    if others:
        demo.tool("format", disk)
    for vol, (_, path, _) in enumerate(others):
        subprocess.run([sys.executable, f"{HERE}/volumes.py", "import", disk, str(vol), path], check=True, stdout=subprocess.DEVNULL)
    env = {"SMP": "4", "MEM": "10240", **os.environ, "EFI": "ratvisor-shell.efi", "REBOOT": "1"}
    drive = ["-device", "nvme,drive=vms,serial=scratch"]
    if env.get("USB") == "1":
        drive = ["-device", "qemu-xhci,id=usb", "-device", "usb-storage,bus=usb.0,drive=vms"]
    qemu = subprocess.Popen(
        [f"{HERE}/run-qemu.sh", folder, "--socket", "--timeout", "600", "--",
         "-drive", f"if=none,id=vms,file={disk},format=raw", *drive,
         "-device", "intel-iommu,intremap=off,aw-bits=48", "-nic", "none"], env=env)
    report = demo.Report(f"{folder}/demo.txt")
    report.say(f"== A scratch file whose partition for volumes is all zeros. The drive: {' '.join(drive)} ==")
    try:
        shell = demo.Shell(sock)
        shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
        run = Run(shell, report)
        run.foreign = others
        does(run)
    finally:
        qemu.terminate()
        qemu.wait()
    report.say("\n== QEMU has ended; tools/volumes.py reads the file ==")
    report.say(demo.tool("check", disk))
    for vol, (name, path, _) in enumerate(others):
        with open(path, "rb") as was, subprocess.Popen([sys.executable, f"{HERE}/volumes.py", "read", disk, str(vol)], stdout=subprocess.PIPE) as now:
            same = all(was.read(len(part)) == part for part in iter(lambda: now.stdout.read(1 << 20), b"")) and not was.read(1)
        report.expect(f"volume {vol} is byte by byte what it was: {name}", same and now.returncode == 0)
        os.remove(path)
    for vol in {reported: (0, 1), stopped: (0, 1), other: ()}[does]:
        image = f"{folder}/vol{vol}.ext4"
        with open(image, "wb") as file:
            subprocess.run(f"{sys.executable} {HERE}/volumes.py read {disk} {vol} | dd bs=1M conv=sparse status=none",
                           shell=True, stdout=file, check=True)
        subprocess.run(["e2fsck", "-p", "-E", "journal_only", image], capture_output=True)
        done = subprocess.run(["e2fsck", "-f", "-n", image], capture_output=True, text=True)
        report.expect(f"volume {vol}'s file system is in order: {(done.stdout.strip().splitlines() or ['?'])[-1]}", done.returncode == 0)
        os.remove(image)
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


if __name__ == "__main__":
    main()
