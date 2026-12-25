#!/usr/bin/env python3
"""Runs ratvisor's shell in QEMU/KVM on a scratch file that is a USB disk with a partition for volumes between two others,
and has things go wrong: the disk is unplugged and plugged in again, fails a write and a read, and does not answer for a
while; and other disks are plugged in. The volumes have to be there after each, and all that the file has outside of the
area has to stay as it is.

usage: volumes-usb.py RUN_DIR [--both]

With --both an NVMe drive has a partition for volumes too, which is then the one to be used, and nothing goes wrong.
RUN_DIR gets the same files as from tools/volumes-demo.py. No drive of this computer is used. The environment may set
SMP (4) and MEM (4096 MiB). The exit status is 0 if all is as it should be."""
import hashlib, importlib.util, json, os, re, signal, socket, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.realpath(__file__))
spec = importlib.util.spec_from_file_location("demo", f"{HERE}/volumes-demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
PROMPT = demo.PROMPT
GUID = "72617476-6973-6f72-8000-000000000040"
BESIDE, START, LONG = 4096, 2048 + 4096, 512 * 2048     # sectors: each other partition, and the area
END = START + LONG + BESIDE + 2048
DATA = 132096
FAILS_WRITE, FAILS_READ = START + 64 + 2, START + DATA + 512 + 7    # volume 2's record; sector 7 of the second chunk


def make(disk):
    with open(disk, "xb") as file:
        file.truncate(END * 512)
        for at in (2048, START + LONG):
            file.seek(at * 512)
            file.write(os.urandom(BESIDE * 512))
    table = (f"label: gpt\nstart=2048, size={BESIDE}, type=linux\nstart={START}, size={LONG}, type=linux, uuid={GUID}\n"
             f"start={START + LONG}, size={BESIDE}, type=linux\n")
    subprocess.run(["sfdisk", "-q", disk], input=table, text=True, check=True)


def outside(disk):
    """What the file has before the area and after it."""
    with open(disk, "rb") as file:
        before = file.read(START * 512)
        file.seek((START + LONG) * 512)
        return hashlib.sha256(before + file.read()).hexdigest()


class Monitor:
    def __init__(self, path):
        self.io = socket.socket(socket.AF_UNIX)
        self.io.connect(path)
        self.file = self.io.makefile("r")
        self.file.readline()
        self.do("qmp_capabilities")

    def do(self, what, until=None, **arguments):
        ask = json.dumps({"execute": what, "arguments": arguments}).encode() + b"\n"
        self.io.sendall(ask)
        returned, came, end = False, until is None, time.time() + 10
        while not (returned and came):
            said = json.loads(self.file.readline())
            if "error" in said:
                # QEMU says that a disk is gone a moment before it lets go of the file.
                if what == "blockdev-del" and "is in use" in said["error"]["desc"] and time.time() < end:
                    time.sleep(0.1)
                    self.io.sendall(ask)
                    continue
                sys.exit(f"volumes-usb.py: QEMU says {said['error']}")
            returned = returned or "return" in said
            came = came or said.get("event") == until         # which may be before the answer

def node(served, *fails, name="vms"):
    """What qemu-nbd serves at that socket, as QEMU's drive, which fails once at each of the sectors given."""
    made = {"driver": "blkdebug", "node-name": name,
            "image": {"driver": "raw", "file": {"driver": "nbd", "server": {"type": "unix", "path": served}}}}
    if fails:
        made["inject-error"] = [{"event": "none", "iotype": kind, "errno": 5, "sector": at, "once": True} for kind, at in fails]
    return made


def raw(name, path):
    return {"driver": "raw", "node-name": name, "file": {"driver": "file", "filename": path}}


def whole(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def report_omits_chunks(output):
    """Returns True iff `system report` output contains no chunk allocation line (even after stripping)."""
    return re.search(r"^\s*chunks:", output, re.M) is None


def use(shell, monitor, report, log, server, served, disk, other, copy, twins):
    def ask(line, what=None, fits=""):
        said, took = shell.ask(line)
        report.say(f"\n{PROMPT}{line}    ({took * 1000:.0f} ms)\n{said}")
        if what:
            report.expect(what, re.search(fits, said, re.M))
        return said

    def again(line, fits, what):
        """The same until the disk is back, for ten seconds."""
        start = time.time()
        while not re.search(fits, shell.ask(line)[0], re.M) and time.time() < start + 10:
            time.sleep(0.3)
        return ask(line, what, fits)

    shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
    ask("stor format", "the area is made ready", r"chunks of")
    ask("stor create alpha 64", "a volume is made", r"^created volume 0 alpha$")
    ask("stor write alpha 5 before all that", "written", r"^written$")
    ask("stor clone alpha beta", "cloned", r"^cloned volume 1 beta$")
    ask("stor write beta 7 on the clone", "written, to the second chunk", r"^written$")

    report.say("\n== The disk is unplugged ==")
    monitor.do("device_del", until="DEVICE_DELETED", id="stick")
    again("system report", r"^volume store: USB not ready$", "system report says USB not ready before any failed volume command")
    unplugged_rpt = ask("system report", "unplugged report has no chunk allocation figures", r"^volume store: USB not ready$")
    report.expect("unplugged report omits chunk figures", report_omits_chunks(unplugged_rpt))
    ask("stor read alpha 5", "a request fails, and the shell goes on", r"the drive failed")
    ask("stor create gamma 64", "and the next says that the disk is not there", r"is not plugged in")
    report.say("\n== Another disk is plugged in, with random bytes and no such partition ==")
    monitor.do("blockdev-add", **raw("other", other))
    monitor.do("device_add", driver="usb-storage", bus="usb.0", drive="other", id="second")
    time.sleep(4)
    ask("stor format anyway", "it is not taken for the disk", r"^the drive failed")
    ask("stor list", "nor for this", r"is not plugged in")
    report.say("\n== It is plugged in again ==")
    monitor.do("device_add", driver="usb-storage", bus="usb.0", drive="vms", id="stick")
    again("stor list", r"^volume 1 beta: 64 MiB", "the volumes are found again")
    ask("stor read alpha 5", "with what they had", r"before all that")

    report.say("\n== Another disk is plugged in for it, which has a partition for volumes just like that, and volumes ==")
    ask("vm create box 256 1 0", "a machine is made", r"^created vm 0 box")
    ask("stor attach alpha box", "it has volume alpha", r"^attached$")
    monitor.do("device_del", until="DEVICE_DELETED", id="stick")
    ask("stor read alpha 5", "the request fails", r"the drive failed")
    for name, twin in twins:
        apart = whole(twin)
        monitor.do("blockdev-add", **raw("twin", twin))
        monitor.do("device_add", driver="usb-storage", bus="usb.0", drive="twin", id="stick")
        again("stor list", r"this is not the USB disk", f"{name}: it is not taken for the first")
        other_rpt = ask("system report", f"{name}: system report says different USB disk", r"^volume store: different USB disk$")
        report.expect(f"{name}: different-disk report omits chunk figures", report_omits_chunks(other_rpt))
        ask("stor create nope 64", "so no volume is made there", r"this is not the USB disk")
        ask("stor format anyway", "nor the partition written, while a machine has a volume", r"^no: ")
        monitor.do("device_del", until="DEVICE_DELETED", id="stick")
        monitor.do("blockdev-del", **{"node-name": "twin"})
        report.expect("that disk is what it was", whole(twin) == apart)
    monitor.do("device_add", driver="usb-storage", bus="usb.0", drive="vms", id="stick")
    again("stor list", r"^volume 0 alpha: 64 MiB, the disk of vm box", "the first is taken again, and machine box has its volume")
    ask("stor read alpha 5", "which holds what it held", r"before all that")
    ask("stor detach box", "the machine has no volume any more", r"^detached$")

    report.say("\n== It is unplugged and plugged in again before anything is asked of it ==")
    monitor.do("device_del", until="DEVICE_DELETED", id="stick")
    monitor.do("blockdev-del", **{"node-name": "vms"})
    monitor.do("blockdev-add", **node(served, ("write", FAILS_WRITE), ("read", FAILS_READ)))     # for what comes after this
    time.sleep(3)
    monitor.do("device_add", driver="usb-storage", bus="usb.0", drive="vms", id="stick")
    time.sleep(5)
    replug_rpt = ask("system report", "replugged-before-reload report says not loaded", r"^volume store: not loaded$")
    report.expect("replugged-before-reload report omits chunk figures", report_omits_chunks(replug_rpt))
    ask("stor read alpha 5", "the first request fails, so that the volumes are looked at again", r"the drive failed")
    ask("stor read alpha 5", "and the next does not", r"before all that")

    report.say("\n== A copy of the disk is plugged in too, and then the first is unplugged ==")
    subprocess.run(["cp", "--sparse=always", disk, copy], check=True)
    was = whole(copy)
    monitor.do("device_del", until="DEVICE_DELETED", id="second")
    monitor.do("blockdev-add", **raw("copy", copy))
    monitor.do("device_add", driver="usb-storage", bus="usb.0", drive="copy", id="second")
    time.sleep(4)
    ask("stor write alpha 6 on the first", "written", r"^written$")
    monitor.do("device_del", until="DEVICE_DELETED", id="stick")
    ask("stor write alpha 6 not on the copy", "the copy does not take the first one's place", r"the drive failed")
    ask("stor list", "the volumes are not there", r"is not plugged in")
    monitor.do("device_del", until="DEVICE_DELETED", id="second")
    monitor.do("blockdev-del", **{"node-name": "copy"})
    report.expect("the copy is what it was", whole(copy) == was)
    monitor.do("device_add", driver="usb-storage", bus="usb.0", drive="vms", id="stick")
    again("stor read alpha 6", r"on the first", "the first is back, with what it had")

    report.say("\n== The disk does not answer for 35 seconds ==")
    os.kill(server.pid, signal.SIGSTOP)
    threading.Timer(35, os.kill, (server.pid, signal.SIGCONT)).start()      # QEMU waits for that when it resets the disk
    said, took = shell.ask("stor create stuck 64")
    report.say(f"\n{PROMPT}stor create stuck 64    ({took:.0f} s)\n{said}")
    report.expect("the request fails after 30 seconds", "the drive did not say which volumes there are" in said and 29 < took < 45)
    again("stor list", r"^volume 1 beta: 64 MiB", "the disk is reset, and the volumes are found again")
    ms = re.findall(r"so many ms after it was asked ([0-9a-f]{16})", open(log, errors="replace").read())
    report.expect(f"ratvisor gave the disk up after {int(ms[-1], 16) if ms else 'no'} ms", ms and 30000 <= int(ms[-1], 16) < 31000)
    ask("stor read alpha 6", "with what they had", r"on the first")
    ask("stor delete stuck")                       # in case it was made before the disk stopped

    report.say("\n== The disk fails a write, of volume 2's record ==")
    ask("stor create gamma 64", "the volume is not made", r"the drive failed")
    again("stor list", r"^volume 0 alpha: 64 MiB\nvolume 1 beta: 64 MiB\nfree", "the others are there, and it is not")
    ask("stor read alpha 5", "with what they had", r"before all that")
    ask("stor create gamma 64", "it is made the next time", r"^created volume 2 gamma$")

    report.say("\n== The disk fails a read, of the clone's sector 7 ==")
    ask("stor read beta 7", "the request fails", r"the drive failed")
    again("stor read beta 7", r"on the clone", "the sector is read the next time")
    ask("stor list", "all three are there", r"^volume 0 alpha: 64 MiB\nvolume 1 beta: 64 MiB\nvolume 2 gamma: 64 MiB")

    monitor.do("device_del", until="DEVICE_DELETED", id="stick")
    monitor.do("blockdev-del", **{"node-name": "vms"})
    monitor.do("blockdev-add", **node(served, name="good"))
    monitor.do("blockdev-add", **{"driver": "raw", "node-name": "vms", "file": "good"})
    time.sleep(3)
    monitor.do("device_add", driver="usb-storage", bus="usb.0", drive="vms", id="stick")
    again("stor list", r"^volume 0 alpha: 64 MiB", "the disk was plugged in anew, and the volumes are there")

    def fail(name, at):
        """From now on the disk fails the next read of that sector, once."""
        monitor.do("blockdev-add", **node(served, ("read", at), name=name))
        monitor.do("blockdev-reopen", options=[{"driver": "raw", "node-name": "vms", "file": name}])

    report.say("\n== The disk fails a read, of volume 0's record, while `vm create` checks whether volume name extra exists ==")
    fail("record-find", START + 64)
    ask("vm create extra 256 1 64", "no machine is made, and it is not told that the name is taken", r"^not created: the drive did not say which volumes there are$")
    ask("vm list", "only the machine from before is there", r"^vm 0 box: stopped, 256 MiB.*(?!\nvm)$")
    ask("stor list", "and no new volume", r"^volume 0 alpha: 64 MiB\nvolume 1 beta: 64 MiB\nvolume 2 gamma: 64 MiB\nfree")

    report.say("\n== The disk fails a read, of volume 0's record, while `stor create` looks for a free number ==")
    fail("record-unused", START + 64)
    ask("stor create delta 64", "no volume is made, and it is not told that every number is taken", r"^not created: the drive did not say which volumes there are$")
    ask("stor list", "and still no new volume", r"^volume 0 alpha: 64 MiB\nvolume 1 beta: 64 MiB\nvolume 2 gamma: 64 MiB\nfree")

    report.say("\n== The disk fails a read on `stor attach` by name and by number ==")
    fail("attach-name", START + 64)
    ask("stor attach alpha box", "nor is a volume attached by name after such a failure", r"the drive failed")
    ask("stor attach alpha box", "it is attached by name the next time", r"^attached$")
    ask("stor detach box", "detached for numeric attach failure test", r"^detached$")
    fail("attach-num", START + 64)
    ask("stor attach 0 box", "nor is a volume attached by number after such a failure", r"the drive failed")
    ask("stor attach 0 box", "it is attached by number the next time", r"^attached$")

    report.say("\n== The disk fails a read, of the first sector of volume 0, when machine box starts ==")
    fail("first", START + DATA)
    ask("vm start box", "it does not start", r"^not started: the drive did not say what is on its volume$")
    ask("vm list", "the machine is stopped", r"^vm 0 box: stopped")
    ask("vm start box", "the next time the volume is read, and only then is Linux looked for, which this stick has not", r"^not started: the firmware found no disk with")


def main():
    both = sys.argv[2:] == ["--both"]
    if len(sys.argv) != 2 and not both:
        sys.exit(__doc__)
    run = os.path.realpath(sys.argv[1])
    os.makedirs(run, exist_ok=True)
    disk, sock, qmp, served = (f"{run}/{name}" for name in ("disk.raw", "serial.sock", "qmp.sock", "nbd.sock"))
    other, copy = f"{run}/other.raw", f"{run}/copy.raw"
    for old in (disk, other, copy, sock, qmp, served):
        if os.path.exists(old):
            os.remove(old)
    make(disk)
    was = outside(disk)
    twins = []
    for name, which, ready in (("with volumes", f"{run}/twin.raw", True), ("with zeros", f"{run}/zeros.raw", False)):
        if os.path.exists(which):
            os.remove(which)
        make(which)
        if ready:
            demo.tool("format", which)
        twins.append((name, which))
    with open(other, "xb") as file:
        file.write(os.urandom(1 << 20))
        file.truncate(END * 512)
    apart = whole(other)
    server = subprocess.Popen(["qemu-nbd", "-t", "-e", "8", "-f", "raw", "-k", served, disk])
    while not os.path.exists(served):
        time.sleep(0.1)
    nvme, fast, all_was = [], f"{run}/nvme.raw", whole(disk)
    if both:
        if os.path.exists(fast):
            os.remove(fast)
        make(fast)
        nvme = ["-drive", f"if=none,id=fast,file={fast},format=raw", "-device", "nvme,drive=fast,serial=scratch"]
    env = {"SMP": "4", "MEM": "4096", **os.environ, "EFI": "ratvisor-shell.efi", "REBOOT": "1"}
    qemu = subprocess.Popen(
        [f"{HERE}/run-qemu.sh", run, "--socket", "--timeout", "300", "--", "-qmp", f"unix:{qmp},server=on,wait=off",
         "-blockdev", json.dumps(node(served)), "-device", "qemu-xhci,id=usb", "-device", "usb-storage,bus=usb.0,drive=vms,id=stick",
         "-device", "intel-iommu,intremap=off,aw-bits=48", "-nic", "none", *nvme], env=env)
    report = demo.Report(f"{run}/demo.txt")
    report.say("== A USB disk of 520 MiB: a partition with random bytes, one for volumes, and another with random bytes ==")
    try:
        shell = demo.Shell(sock)
        if both:
            shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
            for line, fits in (("stor format", "chunks of"), ("stor create nvmevol 64", "^created volume 0 nvmevol$")):
                said, _ = shell.ask(line)
                report.say(f"\n{PROMPT}{line}\n{said}")
                report.expect("done", re.search(fits, said, re.M))
        else:
            use(shell, Monitor(qmp), report, f"{run}/serial.log", server, served, disk, other, copy, twins)
    finally:
        qemu.terminate()
        qemu.wait()
        server.send_signal(signal.SIGCONT)
        server.terminate()
        server.wait()
    report.say("\n== QEMU has ended; the file is read from outside ==")
    said = demo.tool("check", fast if both else disk)
    report.say(said)
    if both:
        report.expect("the volume is on the NVMe drive", re.search(r"^volume 0 \(nvmevol\): ", said, re.M))
        report.expect("the USB disk is what it was", whole(disk) == all_was)
        report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
        sys.exit(0 if report.good else 1)
    report.expect("the area is in order, with three volumes", len(re.findall(r"^volume \d+ \([a-z]+\): 131072 sectors", said, re.M)) == 3)
    report.expect("the other disk is what it was", whole(other) == apart)
    report.expect("all that is outside of the area is what it was", outside(disk) == was)
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


if __name__ == "__main__":
    main()
