#!/usr/bin/env python3
"""Runs ratvisor's shell in QEMU/KVM on a scratch file, and shows what its volumes do: one is made and
written, cloned, and the clone is written; the source is what it was; and all of it is still there after a
reset, for ratvisor and for tools/volumes.py, which reads the file by itself.

usage: volumes-demo.py RUN_DIR [--linux]

With --linux, a virtual machine runs Ubuntu from a volume instead, and is cloned; both then run at once. That
needs what tools/fetch-guest.sh --image gets, and 10 GB for the scratch files.

RUN_DIR gets the scratch file, disk.raw, which is made anew, the console (serial.log), and demo.txt: what
was typed, what came of it, and whether that is what it should be. No drive of this computer is used. The
environment may set SMP (4), MEM (8192 MiB) and UNIT: how many sectors the drive says that it writes whole when its power
goes, which needs a QEMU whose nvme-ns has `atomic.nawupf`; and MDTS: the most that the drive takes in one command, as 4 KiB doubled so many times (NVMe's MDTS; QEMU
says 7). Without UNIT the drive says nothing of whole writes. `UNIT=256 MDTS=1` is a drive that writes 128 KiB whole
but takes 8 KiB at once, and fails what is longer. With USB=1 the file is a USB disk on an xHCI controller instead of an
NVMe drive. The exit status is 0 if all is as it should be."""
import os, re, select, shutil, socket, subprocess, sys, time

HERE = os.path.dirname(os.path.realpath(__file__))
PROMPT = "ratvisor> "
ANSI = re.compile(r"\x1b\[[0-9;?=]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][0-9A-Za-z]|\x1b[=>78c]")


class Shell:
    def __init__(self, path):
        self.raw, self.said, self.count = "", "", 0
        deadline = time.time() + 60
        while True:
            try:
                self.io = socket.socket(socket.AF_UNIX)
                self.io.connect(path)
                return
            except OSError:
                self.io.close()
                if time.time() > deadline:
                    sys.exit("volumes-demo.py: QEMU does not start")
                time.sleep(0.2)

    def until(self, wanted, seconds):
        """What the console says, up to the first match of `wanted`. What came after it is kept."""
        deadline = time.time() + seconds
        while not (found := re.search(wanted, self.said)):
            if not self.hear(max(0.01, deadline - time.time())):
                sys.exit(f"volumes-demo.py: no {wanted!r} came, but {self.said[-600:]!r}")
        said, self.said = self.said[:found.end()], self.said[found.end():]
        return said

    def hear(self, seconds):
        """Takes what the console says next, and says whether anything came in that time."""
        if not select.select([self.io], [], [], seconds)[0]:
            return False
        part = self.io.recv(65536)
        if not part:
            sys.exit("volumes-demo.py: QEMU has ended")
        self.raw = ANSI.sub("", self.raw + part.decode("latin-1"))
        whole = self.raw.rfind("\x1b") if "\x1b" in self.raw[-32:] else len(self.raw)
        self.said, self.raw = self.said + self.raw[:whole], self.raw[whole:]
        return True

    def type(self, line):
        for key in line + "\r":             # as a person types: the firmware's port has a short queue
            self.io.sendall(key.encode())
            if key == "\r":
                break
            time.sleep(0.012)
            while self.hear(0):             # or ratvisor would wait for its port, and not take the next key
                pass

    def ask(self, line, seconds=120):
        """Types a command, and gives what it answers and the seconds that this took."""
        self.type(line)
        start = time.time()
        self.until(re.escape(PROMPT + line) + r"\r*\n", 20)
        said = self.until(r"\n\r?" + PROMPT, seconds) if line != "system reboot" else ""
        answer = [part.strip() for part in re.split(r"[\r\n]+", said)]
        return "\n".join(a for a in answer if a and a != PROMPT.strip()), time.time() - start


class Report:
    def __init__(self, name):
        self.file, self.good = open(name, "w"), True

    def say(self, text):
        print(text, flush=True)
        print(text, file=self.file, flush=True)

    def expect(self, what, fits):
        self.good = self.good and bool(fits)
        self.say(f"  [{'ok' if fits else 'WRONG'}] {what}")


def tool(*args):
    done = subprocess.run([sys.executable, f"{HERE}/volumes.py", *args], capture_output=True)
    return (done.stdout + done.stderr).decode("latin-1").strip()


SEED = {
    "meta-data": "instance-id: ratvisor-volumes\nlocal-hostname: volumes\n",
    "user-data": "#cloud-config\npassword: ubuntu\nchpasswd: {expire: false}\n",
    "network-config": "version: 2\nethernets: {}\n",
}


def cut(raw, root):
    """Copies the first partition of a raw image to a file. Gives its first sector, and how many there are."""
    table = subprocess.run(["sfdisk", "-d", raw], capture_output=True, text=True, check=True).stdout
    start, size = map(int, re.search(r"raw1 : start=\s*(\d+), size=\s*(\d+)", table).groups())
    subprocess.run(["dd", "bs=1M", "status=none", "conv=sparse", "iflag=skip_bytes,count_bytes", f"if={raw}", f"of={root}",
                    f"skip={start * 512}", f"count={size * 512}"], check=True)
    os.truncate(root, size * 512)
    return start, size


def whole(run, disk, vol):
    """Whether the file system on a volume is in order, after its journal as after any loss of power."""
    raw, root = f"{run}/vol{vol}.raw", f"{run}/vol{vol}.ext4"
    with open(raw, "wb") as file:
        subprocess.run(f"{sys.executable} {HERE}/volumes.py read {disk} {vol} | dd bs=1M conv=sparse status=none",
                       shell=True, stdout=file, check=True)
    os.truncate(raw, 7340032 * 512)
    cut(raw, root)
    subprocess.run(["e2fsck", "-p", "-E", "journal_only", root], capture_output=True)
    done = subprocess.run(["e2fsck", "-f", "-n", root], capture_output=True, text=True)
    os.remove(raw)
    os.remove(root)
    return done.returncode == 0, done.stdout.strip().splitlines()[-1]


def ubuntu(run):
    """The cloud image as a raw file, with a password for its user, put there without mounting it."""
    raw, root = f"{run}/ubuntu.raw", f"{run}/root.ext4"
    image = os.environ.get("UBUNTU_IMAGE", f"{HERE}/../images/ubuntu/noble-server-cloudimg-amd64.img")
    subprocess.run(["qemu-img", "convert", "-O", "raw", image, raw], check=True)
    start, size = cut(raw, root)
    orders = ["cd /var/lib", "mkdir cloud", "cd cloud", "mkdir seed", "cd seed", "mkdir nocloud", "cd nocloud"]
    for name, text in SEED.items():
        with open(f"{run}/{name}", "w") as file:
            file.write(text)
        orders.append(f"write {run}/{name} {name}")
    subprocess.run(["debugfs", "-w", "-f", "/dev/stdin", root], input="\n".join(orders), text=True, check=True,
                   capture_output=True)
    said = subprocess.run(["debugfs", "-R", "cat /var/lib/cloud/seed/nocloud/user-data", root], capture_output=True, text=True).stdout
    if said != SEED["user-data"]:
        sys.exit("volumes-demo.py: debugfs did not write the password")
    subprocess.run(["dd", "bs=1M", "status=none", "conv=notrunc", "oflag=seek_bytes", f"if={root}", f"of={raw}", f"seek={start * 512}"], check=True)
    os.remove(root)
    return raw


def linux(shell, report, ask):
    """Ubuntu on volume 0 as machine 0, and its clone as machine 1."""
    def login(vm):
        shell.type(f"vm console {vm}")
        shell.until("login: ", 240)
        for text, then in (("ubuntu", "Password: "), ("ubuntu", r"\$ ")):
            shell.type(text)
            shell.until(then, 60)
        shell.type("stty -echo; PS1=; bind 'set enable-bracketed-paste off'; cloud-init status --wait > /dev/null; sleep 2; echo READ''Y")
        shell.until(r"READY\s", 240)

    def there(vm, line, what=None, fits=None, seconds=180):
        shell.count += 1                    # the console begins with what the machine said before
        shell.type(line + f'; echo "EN""D-{shell.count}-$?"')
        said = shell.until(rf"END-{shell.count}-\d+", seconds)
        said = re.sub(r"[\s\S]*END-\d+-\d+\s(?=[\s\S])", "", said).replace(f"END-{shell.count}-", "exit status ")
        said = "\n".join(l.strip() for l in said.splitlines() if l.strip())
        report.say(f"\nubuntu@vm{vm}$ {line}\n{said}")
        if what:
            report.expect(what, re.search(fits, said, re.M))

    def leave():
        shell.io.sendall(b"\x1d")
        shell.until(PROMPT, 20)

    ask("vm create 2048 2 0", "a machine is made, without a root drive of its own", r"^created vm 0, which has no disk")
    ask("stor attach 0 0", "it has the volume as its disk", r"^attached$")
    ask("vm start 0", "it starts", r"^started vm 0")
    login(0)
    there(0, "lsblk -o NAME,SIZE,MOUNTPOINT /dev/vda", "Ubuntu runs from the volume", r"vda1 .* /\n")
    there(0, "echo written before the clone | sudo tee /mark; sync")
    there(0, "sudo sha256sum /boot/vmlinuz*", None)
    leave()
    ask("stor delete 0", "a machine's disk is not deleted", r"^not deleted")
    ask("vm clone 0", "the machine is cloned while it runs", r"^created vm 1 with volume 1$")
    ask("stor list", "each has its own", r"volume 0: .*vm 0\nvolume 1: .*vm 1")
    ask("vm start 1", "the clone starts", r"^started vm 1")
    login(1)
    there(1, "cat /mark", "it has what the first had", r"written before the clone")
    there(1, "sudo sha256sum /boot/vmlinuz*", None)
    there(1, "echo written by the clone | sudo tee /mark; sync; dd if=/dev/urandom of=/home/ubuntu/file bs=1M count=100 conv=fsync 2>&1 | tail -1",
          "the clone writes", r"exit status 0")
    there(1, "sudo dd if=/dev/vda of=/dev/null bs=1M count=1000 iflag=direct 2>&1 | tail -1")
    leave()
    shell.type("vm console 0")
    there(0, "cat /mark; ls /home/ubuntu | wc -l", "the first machine, which ran all the time, still has its own",
          r"^written before the clone\n0\n")
    there(0, "sudo dmesg | grep -c -i 'I/O error\\|EXT4-fs error'", "with no disk error", r"^0\n")
    leave()
    shell.type("vm console 1")
    there(1, "sudo dmesg | grep -c -i 'I/O error\\|EXT4-fs error'", "nor has the clone", r"^0\n")
    leave()
    ask("vm stop 0", "stopped", r"^stopped$")
    ask("vm stop 1", "stopped", r"^stopped$")
    ask("stor list")

    report.say("\n== Machine 0 is deleted, and its number goes to one that starts in the other way, and then to one like the first ==")
    def starts(what, wanted, never):
        ask("vm start 0", "it starts", r"^started vm 0")
        shell.type("vm console 0")
        said = shell.until("login: ", 240)
        report.expect(what, wanted in said and never not in said)
        leave()
        ask("vm stop 0", "stopped", r"^stopped$")
        ask("vm delete 0", "deleted", r"^deleted")
    ask("vm delete 0", "deleted", r"^deleted\nvolume 0 was its disk")
    ask("vm create 2048 2 1024", "a machine with an empty root drive has the number now", r"^created vm 0 with volume 2 as its root drive")
    starts("the small Ubuntu starts, and puts itself there", "ratvisor-root: done", "cloudimg-rootfs")
    ask("vm create 2048 2 0", "another has the number", r"^created vm 0, which has no disk")
    ask("stor attach 0 0", "with the cloud image as its disk", r"^attached$")
    starts("the cloud image starts", "root=LABEL=cloudimg-rootfs", "ratvisor-root")


def volumes(shell, report, ask, greet):
    """The commands on volumes, without a machine."""
    report.say("== A scratch file of 1 GiB, whose partition for volumes is all zeros ==")
    greet()
    ask("stor format", "it is made ready", r"3834 chunks of 3834")
    ask("stor create 0 1024", "a volume larger than the free room is made", r"^created$")
    ask("stor read 0 5", "it reads as zeros", r"^the sector is all zeros$")
    ask("stor write 0 5 written to the source", "written", r"^written$")
    ask("stor write 0 9 not touched by the clone", "written", r"^written$")
    source = ask("stor read 0 5", "it reads as written", r"written to the s\n.*ource\.")
    ask("stor clone 0 1", "cloned", r"^cloned$")
    ask("stor list", "the clone took no room", r"3833 chunks of 3834")
    report.expect("the clone has the same content", ask("stor read 1 5") == source)
    ask("stor write 1 5 this is on the clone", "the clone is written", r"^written$")
    clone = ask("stor read 1 5", "the clone has the new content", r"this is on the c")
    report.expect("the source is what it was", ask("stor read 0 5") == source)
    ask("stor read 1 9", "the rest of the clone is still the source's", r"not touched by t")
    ask("stor create 1 64", "a number that is taken is refused", r"^not created")
    ask("stor write 0 2097152 past the end", "a sector past the end is refused", r"no such sector")
    ask("stor format", "volumes are not lost by `stor format`", r"^no: the partition is not empty")
    before = ask("stor list", "both are there, and only what the clone wrote took room", r"volume 0: 1024 MiB\nvolume 1: 1024 MiB\n.*3832 chunks of 3834")
    report.say("\n== The machine is reset ==")
    ask("system reboot")
    report.expect("ratvisor finds the volumes by itself", "volume 1: 1024 MiB" in greet())
    report.expect("the same volumes, and as much room", ask("stor list") == before)
    report.expect("the source is what it was", ask("stor read 0 5") == source)
    report.expect("the clone is what it was", ask("stor read 1 5") == clone)
    ask("stor delete 0", "the source is deleted", r"^deleted$")
    ask("stor read 1 9", "the clone still has what they shared", r"not touched by t")


def main():
    with_linux = sys.argv[2:] == ["--linux"]
    if len(sys.argv) != 2 and not with_linux:
        sys.exit(__doc__)
    run = os.path.realpath(sys.argv[1])
    os.makedirs(run, exist_ok=True)
    disk, sock = f"{run}/disk.raw", f"{run}/serial.sock"
    for old in (disk, sock):
        if os.path.exists(old):
            os.remove(old)
    subprocess.run([sys.executable, f"{HERE}/volumes.py", "make", disk, "8192" if with_linux else "1024"], check=True)
    if with_linux:
        raw = ubuntu(run)
        for order in (["format", disk], ["import", disk, "0", raw]):
            subprocess.run([sys.executable, f"{HERE}/volumes.py", *order], check=True)
        os.remove(raw)
        os.makedirs(f"{run}/esp/EFI/ratvisor", exist_ok=True)
        for name in ("vmlinuz", "initrd", "initrd-disk"):
            shutil.copyfile(f"{HERE}/../images/shell/{name}", f"{run}/esp/EFI/ratvisor/{name}")
    env = {"SMP": "4", "MEM": "8192", **os.environ, "EFI": "ratvisor-shell.efi", "REBOOT": "1"}
    usb = env.get("USB") == "1"
    if usb and (env.get("UNIT") or env.get("MDTS")):
        sys.exit("volumes-demo.py: UNIT and MDTS are of NVMe drives, not of USB=1")
    unit = env.get("UNIT")
    most = f",mdts={int(env['MDTS'])}" if env.get("MDTS") else ""
    drive = ["-device", f"nvme,drive=vms,serial=scratch{most}"] if not unit else [
        "-device", f"nvme,id=nvme,serial=scratch{most}",
        "-device", f"nvme-ns,bus=nvme,drive=vms,atomic.nawupf={int(unit) - 1}"]
    if usb:
        drive = ["-device", "qemu-xhci,id=usb", "-device", "usb-storage,bus=usb.0,drive=vms"]
    qemu = subprocess.Popen(
        [f"{HERE}/run-qemu.sh", run, "--socket", "--timeout", "900", "--",
         "-drive", f"if=none,id=vms,file={disk},format=raw", *drive,
         "-device", "intel-iommu,intremap=off,aw-bits=48", "-nic", "none"], env=env)
    report = Report(f"{run}/demo.txt")
    if unit or most or usb:
        report.say(f"== The drive: {' '.join(drive)} ==")
    try:
        shell = Shell(sock)
        def greet():
            said = shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
            said = said[said.rindex("ratvisor shell:"):]
            report.say("\n".join(l.strip() for l in said.splitlines() if l.strip() and l.strip() != PROMPT.strip()))
            return said
        def ask(line, what=None, fits=None, seconds=120):
            said, took = shell.ask(line, seconds)
            report.say(f"\n{PROMPT}{line}    ({took * 1000:.0f} ms)" + ("\n" + said if said else ""))
            if what:
                report.expect(what, re.search(fits, said, re.M))
            return said
        if with_linux:
            report.say("== A scratch file with Ubuntu's cloud image as volume 0 ==")
            greet()
            linux(shell, report, ask)
        else:
            volumes(shell, report, ask, greet)
    finally:
        qemu.terminate()
        qemu.wait()
    report.say("\n== QEMU has ended; tools/volumes.py reads the file ==")
    said = tool("check", disk)
    report.say(said)
    for vol in (0, 1) if with_linux else ():
        good, said = whole(run, disk, vol)
        report.expect(f"volume {vol}'s file system is in order: {said}", good)
    if not with_linux:
        report.expect("only the clone is left, with its one chunk", "volume 1: 2097152 sectors, 1 chunks, 0 of them shared" in said and "volume 0" not in said)
        report.expect("the clone's sector 5 is what was typed", tool("read", disk, "1", "5", "1").rstrip("\0") == "this is on the clone")
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


if __name__ == "__main__":
    main()
