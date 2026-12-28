#!/usr/bin/env python3
"""Suspends, resumes and restores machines in QEMU/KVM, over a QEMU that is started anew in between: the release gate of `vm suspend`, `vm resume`,
`vm restore`, `stor images`, `stor image` and `stor discard` (job kinds 1, 2, 3 and 6).

usage: vm-suspend.py OUT [--tree DIR] [--usb] [--part PART]... [--vcpus N] [--smp N] [--mib N] [--flush] [--sector] [--cuts N]

DIR is a built tree of ratvisor whose LIVE_SAVE is true (default: this one). OUT must not be there yet; it gets report.txt and each run's console. Needs
tools/build.sh and tools/fetch-guest.sh there, and no root. Drives are scratch files, which are removed. The exit status is 0 if all is as it should be.

  examples  the three overnight examples of the design: resume; restore under the same name on another disk, and discard; and with the old disk deleted
  branch    several branches of one image, one after the other, that have nothing of each other; which machine `vm resume` takes; machines without a disk
  limits    a switch that was deleted and made again, or a VLAN that is gone; no room, no name, no place; and what is refused of a sealed machine
  damage    an image whose header, profile, processors, devices or memory have one bit flipped
  clocks    a computer whose processor or clock is another
  cancel    a cancel at many moments of a save, a resume and a restore: the machine goes on, or the image stays
  cut-suspend, cut-resume, cut-restore
            QEMU killed at --cuts moments of one of them, and started again: what was before, or what is after, and `stor recover` twice
  blocked   the drive goes away in the middle: the machine stays held, `vm stop` ends it for good, and what the drive says when it is back
  timing    how long a save and a resume take

A flush of the drive's file is not waited for on the host unless `--flush` says so: a QEMU that is killed loses nothing by that. The drive says that it writes
128 KiB whole when its power goes, unless `--sector` says otherwise: then ratvisor gives it one sector with each command, which is much slower."""
import argparse, contextlib, importlib.util, json, os, random, re, shutil, socket, stat, struct, subprocess, sys, tempfile, threading, time, traceback
from contextlib import contextmanager

HERE = os.path.dirname(os.path.realpath(__file__))
sys.dont_write_bytecode = True


def module(tree, name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), f"{tree}/tools/{name}.py")
    it = importlib.util.module_from_spec(spec); spec.loader.exec_module(it)
    return it


clone = module(os.path.dirname(HERE), "vm-clone")
volumes = module(os.path.dirname(HERE), "volumes")


RATE = """#include <stdio.h>
#include <time.h>
#include <x86intrin.h>
int main(void) { struct timespec a, b; unsigned c; clock_gettime(CLOCK_MONOTONIC_RAW, &a); unsigned long long t = __rdtscp(&c);
  struct timespec w = {1, 0}; nanosleep(&w, 0); clock_gettime(CLOCK_MONOTONIC_RAW, &b); unsigned long long u = __rdtscp(&c);
  printf("%.0f\\n", (u - t) / ((b.tv_sec - a.tv_sec) * 1e3 + (b.tv_nsec - a.tv_nsec) / 1e6)); return 0; }"""


def host_khz(out):
    """The rate of this computer's time-stamp counter, over a second of its clock."""
    open(f"{out}/rate.c", "w").write(RATE)
    subprocess.run(["gcc", "-O1", "-o", f"{out}/rate", f"{out}/rate.c"], check=True)
    got = sorted(int(subprocess.run([f"{out}/rate"], capture_output=True, text=True, check=True).stdout) for _ in range(3))
    return got[1]


# The disk itself, as the small Ubuntu runs from memory and a file in it says nothing of the disk. 512 blocks of 64 KiB again and again, each with its number and
# the round in all of its words; after each fourth the disk is to keep them. So there are always some that only the machine's memory has.
WRITE = r"""perl -e 'use strict; use IO::Handle; open(my $d, "+<", "/dev/vda") or die; open(my $o, ">", "/run/wrote"); $o->autoflush(1); sysread($d, my $b, 8); my $round = (unpack("Q", $b) >> 32) + 1;
while (1) { sysseek($d, 0, 0); for my $n (0 .. 511) { (syswrite($d, pack("Q", $round << 32 | $n) x 8192) // 0) == 65536 or print $o "BAD write\n"; $n % 4 != 3 or $d->sync or print $o "BAD sync\n"; print $o "$n\n";
select(undef, undef, undef, 0.02) } $round++ }' > /dev/null 2>&1 &"""
# Reads them as the drive has them: `bad` has something that never was in that block, `torn` is of two rounds, and `late` is of a round before that of the one behind it.
READ = r"""echo 3 > /proc/sys/vm/drop_caches; perl -e 'open(my $d, "<", "/dev/vda") or die; my ($all, $bad, $torn, $late, $last) = (0) x 5; for my $n (reverse 0 .. 511) { sysseek($d, $n * 65536, 0);
sysread($d, my $b, 65536) == 65536 or $bad++; my @w = unpack("Q*", $b); my ($most) = sort { $b <=> $a } @w; $all++ if $most; $bad++ if grep { $_ && ($_ & 0xffffffff) != $n } @w; $torn++ if grep { $_ != $w[0] } @w;
$late++ if ($most >> 32) < $last; $last = $most >> 32 } print "$all blocks, $bad bad, $torn torn, $late late\n"'"""


class Served:
    """A file as a drive over NBD, whose answers the test has in its hand: `well`; `fails`, each request with an error at once; or `silent`, with an error too, but only
    after 40 s, when ratvisor has given it up. Not for ever: QEMU stands still as a whole when a controller is stopped that has a request, until that is answered."""
    def __init__(self, path, file):
        self.path, self.how, self.failed = path, "well", 0
        self.file = os.open(file, os.O_RDWR); self.size = os.fstat(self.file).st_size
        self.door = socket.socket(socket.AF_UNIX); self.door.bind(path); self.door.listen(1)
        threading.Thread(target=self.runs, daemon=True).start()

    def runs(self):
        try:
            line = self.door.accept()[0]
            def get(n):
                got = b""
                while len(got) < n:
                    more = line.recv(n - len(got))
                    if not more: raise EOFError
                    got += more
                return got
            line.sendall(b"NBDMAGICIHAVEOPT" + struct.pack(">H", 3)); get(4)
            while True:
                option, long = struct.unpack(">8xII", get(16)); get(long)
                def says(kind, data=b""): line.sendall(struct.pack(">QIII", 0x3e889045565a9, option, kind, len(data)) + data)
                if option in (6, 7): says(3, struct.pack(">HQH", 0, self.size, 5)); says(1)
                else: says(1 if option == 2 else 0x80000001)
                if option == 7: break
                if option == 2: return
            while True:
                _, _, kind, name, at, long = struct.unpack(">IHHQQI", get(28))
                data = get(long) if kind == 1 else b""
                if kind == 2: return
                how, came = self.how, time.monotonic()
                if how != "well":
                    self.failed += 1
                    if how == "silent": time.sleep(max(0, came + 40 - time.monotonic()))
                    line.sendall(struct.pack(">IIQ", 0x67446698, 5, name)); continue
                if kind == 1: os.pwrite(self.file, data, at)
                line.sendall(struct.pack(">IIQ", 0x67446698, 0, name) + (os.pread(self.file, long, at) if kind == 0 else b""))
        except (EOFError, OSError):
            pass

    def ends(self):
        self.door.close(); os.unlink(self.path)


class Bench(clone.Bench):
    """That of vm-clone.py, with one drive that outlives each QEMU."""
    @contextmanager
    def timed(self, name, there, khz, again, **more):
        """A run whose boot measured its counter well. The stub takes 50 ms of the firmware's clock for that, and on a busy host QEMU may not get the
        processor back in time: then all that was saved elsewhere is refused, as it should be (docs/STATE.md, "The rate"). Such a boot is said and not used."""
        for n in range(again):
            for old in os.listdir(there):
                if stat.S_ISSOCK(os.lstat(f"{there}/{old}").st_mode): os.unlink(f"{there}/{old}")
            run = self.runs(name, **more); it = run.__enter__()
            try:
                it.qmp = self.net.Qmp(f"{there}/qmp")
                image = dict(re.findall(r"#define (\w+) (\w+)", open(f"{self.tree}/build/image.h").read()))
                it.qmp("pmemsave", val=int(image["IMAGE_RV_FILES"], 16) + 32, size=8, filename=f"{there}/khz")
                got = struct.unpack("<Q", open(f"{there}/khz", "rb").read())[0]
                off = (got - khz) * 1e6 / khz
                if abs(off) > 400 and n + 1 < again:
                    self.say(f"  ({name}: this boot measured the counter {off:+.0f} ppm off, load {os.getloadavg()[0]:.0f}; booted again)")
                    run.__exit__(None, None, None); run = None
                    continue
                yield it
            except BaseException:
                if run is not None:
                    its, run = run, None
                    if not its.__exit__(*sys.exc_info()): raise
            finally:
                if run is not None: run.__exit__(None, None, None)
            return

    def drive(self, name="drive", mib=4096):
        disk = f"{self.out}/{name}.raw"
        volumes.make(disk, mib)
        self.disks = getattr(self, "disks", []) + [disk]
        return disk

    def copy(self, disk, name):
        to = f"{self.out}/{name}.raw"
        subprocess.run(["cp", "--sparse=always", "--reflink=auto", disk, to], check=True)
        self.disks.append(to)
        return to

    def gone(self, *disks):
        for disk in disks:
            os.path.exists(disk) and os.unlink(disk)

    @contextmanager
    def on(self, name, disk, seconds=170, args=(), smp=None, khz=None, served=None):
        """ratvisor's shell with that file as its drive, which it writes. At the end QEMU is killed."""
        there = f"{self.out}/{name}"; os.makedirs(there, exist_ok=True)
        soon = {} if self.a.flush else {"cache": {"no-flush": True}}
        file = {"driver": "nbd", "server": {"type": "unix", "path": served}} if served else {"driver": "file", "filename": disk}
        nodes = ["-blockdev", json.dumps({"driver": "raw", "node-name": "stick", **soon, "file": {**file, **soon}}), "-qmp", f"unix:{there}/qmp,server=on,wait=off"]
        if self.a.usb:
            nodes += ["-device", "qemu-xhci,id=xhci", "-device", "usb-storage,bus=xhci.0,drive=stick,id=stick"]
        else:
            nodes += ["-device", "nvme,id=nvme,serial=rv", "-device", "nvme-ns,bus=nvme,drive=stick" + ("" if self.a.sector else ",atomic.nawupf=255")]
        self.khz = getattr(self, "khz", None) or host_khz(self.out)
        with self.timed(name, there, khz or self.khz, 12, disk_mib=0, seconds=seconds, smp=smp, args=[*nodes, *args]) as run:
            run.disk = disk
            for _ in range(200):
                if "not ready" not in run.ask("stor images"):
                    break
                time.sleep(0.1)
            yield run

    def need(self, what, good, note=""):
        if not self.ok(what, good, note):
            raise Exception(f"cannot go on without: {what}")


def has(run, line, word, what=None, seconds=170):
    """Types a command, and hears that what comes of it says `word`."""
    start = time.monotonic(); said = run.ask(line, timeout=seconds)
    return run.b.ok(what or f"{line}: {word}", word in said, f"{time.monotonic() - start:.1f} s" if word in said else said)


def patient(run, line, seconds=600):
    """Asks while the drive may answer nothing: ratvisor waits 30 s for a request before it takes the drive for lost, and its shell with it."""
    sh = run.sh; sh._sync_stale_prompt(); sh._typed = ""
    sh.send_keys(line, wait_redraw=True, timeout=seconds)
    said = sh.enter(timeout=seconds)[1]; run.note(f"{time.monotonic():.2f} ratvisor> {line}\n{said}")
    return said


def stops(run, name):
    """Stops a machine. On a busy host a processor may be too late for ratvisor's limit; then it says so, and is asked again."""
    for n in range(6):
        said = run.ask(f"vm stop {name}", timeout=60)
        if "does not stop" not in said: return said
        print(f"  ({name} did not stop in time, load {os.getloadavg()[0]:.0f}; asked again)", flush=True)
    return said


def must(run, line, word, seconds=170):
    if not has(run, line, word, seconds=seconds):
        raise Exception(f"cannot go on without: {line}")


def busy(run, name, disk=True):
    """Has it count, and write its disk."""
    for text in (clone.COUNT.replace("%%", "%"), *([WRITE] if disk else [])):
        run.g.at(name, "(" + " ".join(text.split("\n")) + ")")
    time.sleep(1)


def mark(run, name, text):
    """Notes something in its memory, and on its disk far behind what its program writes."""
    run.g.at(name, f"echo {text} > /run/mark; printf '%-512s' {text} | dd of=/dev/vda bs=512 seek=120000 conv=notrunc,fsync 2> /dev/null")


def marks(run, name): return run.g.at(name, "echo 3 > /proc/sys/vm/drop_caches; cat /run/mark; dd if=/dev/vda bs=512 skip=120000 count=1 2> /dev/null | tr -d ' \\0'; echo").split()


def web(b, disk, name="made", net=(), works=True, vcpus=None, mib=None, root=64, seconds=170, served=None):
    """A run in which machine web was made, and does something."""
    run = b.on(name, disk, seconds, served=served)
    it = run.__enter__()
    try:
        it.ask("stor format")
        it.makes("web", disk=root, net=net, vcpus=vcpus, mib=mib)
        if works:
            busy(it, "web")
    except BaseException:
        run.__exit__(*sys.exc_info())
        raise
    return run, it


def goes_on(run, name, was, before, own=True):
    """What has to be so of a machine that came back: the same process counts on, and lost no number; and it is who it was, or somebody else."""
    ok, g = run.b.ok, run.g
    name in g.names or g.names.append(name)
    now, count = run.who(name), run.counts(name)
    ok(f"{name}: the same process counts on, and lost no number", now["boot"] == was["boot"] and count[1] == 0 and count[0] >= before[0], (before, count))
    if own:
        ok(f"{name} is who it was, at the same address", now == was, (was, now))
    else:
        ok(f"{name} is somebody else: card, name and machine ID", all(now[k] != was[k] for k in ("mac", "host", "machine")), (was, now))
    time.sleep(0.6)
    ok(f"{name} still counts", run.counts(name)[0] > count[0])
    return now, count


def whole(run, name, power=False):
    """All that its program wrote is on its disk, and its kernel says nothing of it. After a loss of power what the disk was not told to keep yet may be missing."""
    g, ok = run.g, run.b.ok
    failed = "" if power else g.at(name, "pkill -f '[/]run/wrote'; sleep 0.3; sync; grep -c BAD /run/wrote")
    start = time.monotonic(); said = g.at(name, READ, timeout=240); took = time.monotonic() - start
    if took > 20: run.b.say(f"  ({name} took {took:.0f} s to read its disk, load {os.getloadavg()[0]:.0f})")
    got = re.search(r"^([1-9]\d*) blocks, 0 bad, (\d+) torn, (\d+) late$", said, re.M)
    ok(f"{name}'s disk has what it wrote" + (", but for what was not to be kept yet" if power else ", all of it"), got is not None and max(int(got[2]), int(got[3])) <= (4 if power else 0) and failed in ("", "0"), (said, failed) if failed not in ("", "0") else said)
    bad = g.at(name, "dmesg | grep -v 'Correctable Errors collector' | grep -iE 'error|corrupt|BUG:|hung|stall|call trace' | head -5")
    ok(f"{name}'s kernel says nothing of its disk or memory", not bad, bad)


def examples(b):
    disk = b.drive()
    made, run = web(b, disk)
    was, before = run.who("web"), run.counts("web")
    mark(run, "web", "first")
    has(run, "net forward 2222 web 22", "")
    must(run, "vm suspend web", "suspended vm web as image web")
    has(run, "vm list", "web: suspended"); has(run, "stor images", "image web: ready")
    has(run, "vm start web", "use vm resume"); has(run, "stor write 0 0 x", "sealed by suspended VM")
    made.__exit__(None, None, None)
    second, third = b.copy(disk, "second"), b.copy(disk, "third")
    with b.on("resumed", disk) as run:
        b.say("one: suspend, start anew, resume on the disk that it had")
        must(run, "vm resume", "resumed vm web")
        goes_on(run, "web", was, before); whole(run, "web")
        got = marks(run, "web")
        b.ok("its memory and its disk have what they had", got == ["first"] * 2, got)
        has(run, "stor images", "no images", "the image is used up"); has(run, "vm resume", "no suspended machine")
        has(run, "net list", "2222", "and the port outside leads to it again")
        clone.outwards(run, ["web"])
    b.gone(disk)
    with b.on("kept", second) as run:
        b.say("two: restore under the same name on another disk; the old one and the image stay until they are not wanted any more")
        has(run, "vm restore web web web", "root name exists, supply ROOT")
        must(run, "vm restore web web web-next", "restored image web as vm web with volume web-next")
        goes_on(run, "web", was, before); mark(run, "web", "second")
        said = run.ask("stor list"); b.ok("both disks are there", "web-next" in said and re.search(r" web:", said) is not None, said)
        has(run, "stor images", "image web: ready", "and so is the image")
        must(run, "stor discard web", "discarded image web"); has(run, "stor images", "no images")
        whole(run, "web")
        got = marks(run, "web"); b.ok("web runs on what it wrote since", got == ["second"] * 2, got)
        has(run, "vm stop web", "stopped"); has(run, "stor delete web", "deleted", "the old disk can go")
    b.gone(second)
    with b.on("reused", third) as run:
        b.say("three: the old disk is deleted first, and its name is used again")
        has(run, "stor image web", "ready")
        must(run, "stor delete web", "for branches of its image only"); has(run, "vm resume", "no suspended machine"); has(run, "vm resume web", "its disk is gone")
        has(run, "stor discard web", "not discarded", "its only image stays"); has(run, "vm start web", "not started")
        must(run, "vm restore web web", "restored image web as vm web with volume web")
        goes_on(run, "web", was, before); whole(run, "web")
        got = marks(run, "web"); b.ok("its memory and its disk have what they had", got == ["first"] * 2, got)
    b.gone(third)



def idle(run, seconds=120):
    """Waits until there is no job; says what `vm job` said last."""
    end = time.monotonic() + seconds
    while "no job" not in (at := run.ask("vm job")) and time.monotonic() < end:
        time.sleep(0.1)
    return at


def saved(b, disk, name="made", **more):
    """A drive with machine web on it, suspended; who it was, and how far it had counted."""
    made, run = web(b, disk, name, **more)
    try:
        mark(run, "web", "first")
        was, before = run.who("web"), run.counts("web")
        must(run, "vm suspend web", "suspended vm web as image web")
    finally:
        made.__exit__(None, None, None)
    return was, before


def branch(b):
    disk = b.drive(); was, before = saved(b, disk)
    with b.on("branches", disk, 400) as run:
        ok, g = b.ok, run.g
        for n in ("w2", "w3"):
            must(run, f"vm restore web {n} {n}", f"restored image web as vm {n} with volume {n}")
            goes_on(run, n, was, before, own=False)
            ok(f"{n} has what web had when it was suspended", marks(run, n) == ["first"] * 2)
            mark(run, n, n)
        must(run, "vm resume web", "resumed vm web"); goes_on(run, "web", was, before)
        got = {n: marks(run, n) for n in ("web", "w2", "w3")}
        ok("each has its own, and nothing of the others", got == {"web": ["first"] * 2, "w2": ["w2"] * 2, "w3": ["w3"] * 2}, got)
        who = {n: run.who(n) for n in got}
        ok("no two have a card, a name, a machine ID or an address in common", all(len({w[k] for w in who.values()}) == 3 for k in ("mac", "host", "machine", "address")), who)
        clone.outwards(run, list(got))
        for n in got: whole(run, n)
        has(run, "vm suspend w2", "suspended vm w2 as image w2"); has(run, "vm suspend web again", "suspended vm web as image again")
        has(run, "vm resume", "name a suspended VM", "of two suspended ones none is taken"); has(run, "vm resume w3", "not suspended")
        must(run, "vm resume w2", "resumed vm w2"); must(run, "vm resume", "resumed vm web")
        for n in ("w2", "web"):
            c = run.counts(n); time.sleep(0.6); d = run.counts(n); ok(f"{n} counts on after a second time", c[1] == d[1] == 0 and d[0] > c[0], (c, d))
        for n in ("w2", "w3"): has(run, f"vm stop {n}", "")
        run.makes("bare", mib=256, vcpus=1, disk=0); busy(run, "bare", False); bare, counted = run.who("bare"), run.counts("bare")
        must(run, "vm suspend bare", "suspended vm bare as image bare"); has(run, "vm restore bare b2 root", "no root on this image")
        must(run, "vm restore bare b2", "restored image bare as vm b2"); goes_on(run, "b2", bare, counted, own=False)
        must(run, "vm resume bare", "resumed vm bare"); goes_on(run, "bare", bare, counted)
    b.gone(disk)


def free_mib(run):
    said = run.ask("system report"); return [int(x) for x in re.findall(r"(\d+) MiB", said)], said


def limits(b):
    disk = b.drive(); was, before = saved(b, disk, net=("net switch lab", "net gateway lab 10 10.40.10.1/24 both", "net plug web lab 10"))
    with b.on("limits", disk, 400) as run:
        for line, word in (("vm start web", "vm resume"), ("vm delete web", "not deleted"), ("vm clone web x", "not cloned"), ("net plug web lab 11", "not done"),
                           ("stor attach web none", ""), ("stor write 0 0 x", "sealed"), ("vm suspend web", "not suspended")):
            has(run, line, word, f"of a sealed machine: {line}")
        has(run, "net unswitch lab", "", "the switch of a sealed machine"); b.ok("is still there", "lab" in run.ask("net switches"))
        must(run, "vm restore web web web-b", "restored image web"); goes_on(run, "web", was, before)
        has(run, "vm suspend web", "image exists"); has(run, "vm restore web web", "already exists"); has(run, "vm restore nobody w2", "no such image")
        has(run, "vm restore web w2 web", "root name exists")
        stops(run, "web")
        for line in ("net unplug web", "net ungateway lab 10", "net unswitch lab", "net switch lab", "net gateway lab 10 10.40.10.1/24 both"):
            said = run.ask(line); b.ok(line, not said, said)
        has(run, "vm restore web w2 w2", "saved network unavailable", "a switch of the same name is another one")
        listed = run.ask("vm list") + run.ask("stor list"); b.ok("nothing is left of that", "w2" not in listed, listed)
        has(run, "stor image web", "ready", "and the image is as it was")
    b.gone(disk)
    disk = b.drive("full"); saved(b, disk, "made-full")
    with b.on("no-memory", disk, 400) as run:
        # As many as there is room for; each with less memory than the one before that had none.
        n, mib = 0, 3072
        while mib >= 64 and n < 40:
            said = run.ask(f"vm create f{n} {mib} 1 0")
            up = run.ask(f"vm start f{n}", timeout=60) if "created" in said else said
            if "running" in run.ask("vm list").split(f"f{n}")[-1].split("\n")[0]: n += 1
            else: run.ask(f"vm delete f{n}"); mib //= 2
        has(run, "vm restore web w2 w2", "no contiguous memory"); has(run, "vm resume web", "no contiguous memory")
        listed = run.ask("vm list") + run.ask("stor list"); b.ok("nothing is left of that", "w2" not in listed and "web: suspended" in listed, listed)
        for k in range(n): stops(run, f"f{k}"); run.ask(f"vm delete f{k}")
        must(run, "vm resume web", "resumed vm web")
    b.gone(disk)
    disk = b.drive("places"); saved(b, disk, "made-places")
    with b.on("no-places", disk, 400) as run:
        run.ask("vm create many 512 47 0"); run.ask("vm start many", timeout=60)
        has(run, "vm resume web", "no CPU place"); stops(run, "many")
        must(run, "vm resume web", "resumed vm web")
    b.gone(disk)
    disk = b.drive("small", 272); made, run = web(b, disk, "small")
    try:
        said = run.ask("vm suspend web", timeout=170); b.ok("a drive without room: said before anything stands still", re.search(r"need \d+ chunks?, \d+ free", said) is not None, said)
        c = run.counts("web"); time.sleep(0.6); d = run.counts("web"); b.ok("web goes on", c[1] == d[1] == 0 and d[0] > c[0], (c, d))
    finally:
        made.__exit__(None, None, None)
    b.gone(disk)


@contextlib.contextmanager
def flipped(disk, sector, byte=0, header=False):
    """One bit of the state of the first image is another one, in the drive's file. (Its header is the state's first sectors.)"""
    area = volumes.Area(disk, write=True)
    sys.path.insert(0, HERE)
    import inventory
    it = inventory.Inventory(area)
    image = next(iter(it.graph.images.values()))
    row = it.volumes[image["state"]]
    entry = row["table"][sector // volumes.CHUNK]
    if not entry: raise Exception(f"sector {sector} of the state has no chunk")
    at = volumes.DATA + (entry - 1) * volumes.CHUNK + sector % volumes.CHUNK
    was = area.read(at, 1); bad = bytearray(was); bad[byte] ^= 1
    area.write(at, bytes(bad)); area.file.flush()
    try:
        yield
    finally:
        area.write(at, was); area.file.flush(); area.file.close()


def damage(b):
    disk = b.drive(); was, before = saved(b, disk)
    # Memory that is not zeros: the first window that has a chunk of its own.
    with b.on("damage", disk, 400) as run:
        for what, sector, byte, word in (("the header", 0, 16, "bad image header"), ("the header's last word", 7, 511, "bad image header"), ("the profile", 8, 0, "bad image state"),
                                         ("the first processor", 16, 8, "bad image state"), ("the last one's place, which is zeros", 16 + 63 * 16, 0, "bad image state"),
                                         ("the devices", 1040, 0, "bad image state"), ("who it is", 1040 + 66, 8, "bad image state"),
                                         ("what is behind the devices", 1200, 9, "bad image state"), ("the memory", 2048 + 8, 100, "bad image RAM"), ("its last byte", 2048 + b.a.mib * 2048 - 1, 511, "bad image RAM")):
            try:
                with flipped(disk, sector, byte):
                    has(run, "vm resume web", word, f"one bit of {what}")
                    if byte == 100: has(run, "vm restore web w2 w2", word, "and for a branch")
            except Exception as e:
                b.say(f"  ({what}: {e})")
        listed = run.ask("vm list") + run.ask("stor list") + run.ask("stor images")
        b.ok("the image is there still, and nothing else", "web: suspended" in listed and "w2" not in listed and "image web: ready" in listed, listed)
        must(run, "vm resume web", "resumed vm web"); goes_on(run, "web", was, before)
    b.gone(disk)


def clocks(b):
    """The same computer, but a processor with less, or a counter at another rate (run-qemu.sh takes the processor from CPU)."""
    disk = b.drive(); khz = b.khz = getattr(b, "khz", None) or host_khz(b.out)
    # QEMU says that the counter is invariant when it is told its rate, and that is in the profile. So the machine is saved on such a one too: then the rate is all that differs.
    os.environ["CPU"] = f"host,tsc-frequency={khz * 1000}"
    try: was, before = saved(b, disk)
    finally: del os.environ["CPU"]
    b.say(f"  the counter here: {khz} kHz")
    def other(name, cpu, line, word, khz=None):
        os.environ["CPU"] = cpu
        try:
            with b.on(name, disk, khz=khz) as run:
                has(run, line, word, f"{name}: {line}: {word}"); has(run, "stor images", "image web: ready", "and the image is there still") if "not" in word or "unsupported" in word else goes_on(run, "web", was, before)
        finally:
            del os.environ["CPU"]
    other("less", f"host,-sha-ni,tsc-frequency={khz * 1000}", "vm resume web", "unsupported CPU or ABI")
    for name, parts, line, word in (("slower", 998000, "vm resume web", "unsupported CPU or ABI"), ("faster", 1002000, "vm restore web w2 w2", "unsupported CPU or ABI"),
                                    ("near", 1000150, "vm resume web", "resumed vm web")):
        other(name, f"host,tsc-frequency={khz * parts // 1000}", line, word, khz * parts // 1000000)
    b.gone(disk)


def cancel(b):
    disk = b.drive(); made, run = web(b, disk, "cancel", seconds=900)
    try:
        ok, hit = b.ok, {}
        was = run.who("web")
        def one(line, wait):
            run.begins(line); time.sleep(wait)
            at = run.ask("vm job"); word = (re.search(r": ([a-z' ]+)", at) or [0, "no job"])[1]
            said = run.ask("vm cancel"); idle(run)
            return word, "goes back" in said
        # On a slow host all of these may be in time; then more come that wait longer, until one of each kind was too late.
        def late(*whats): return all((what, "too late") in hit for what in whats)
        for n in range(b.a.cuts + 5):
            if n >= b.a.cuts and late("suspend"): break
            word, back = one("vm suspend web", (0, 0.1, 0.2, 0.4, 0.7, 1.0, 1.5, 2.2, 3.0)[n % 9] if n < b.a.cuts else 5 * 2 ** (n - b.a.cuts))
            hit["suspend", word if back else "too late"] = hit.get(("suspend", word if back else "too late"), 0) + 1
            if back:
                c = run.counts("web"); time.sleep(0.4); d = run.counts("web")
                left = run.ask("stor images") + run.ask("vm list")
                ok(f"suspend cancelled while {word}: web goes on, and there is no image", c[1] == d[1] == 0 and d[0] > c[0] and "no images" in left and "suspended" not in left, (c, d) if "no images" in left else left)
            else:
                must(run, "vm resume web", "resumed vm web")
        ok("it is who it was all the time", run.who("web") == was)
        before = run.counts("web"); must(run, "vm suspend web", "suspended vm web")
        for n in range(b.a.cuts + 10):
            line = ("vm resume web", "vm restore web w2 w2")[n % 2]
            if n >= b.a.cuts and late(line.split()[1]): continue
            word, back = one(line, (0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.8, 1.2, 1.6)[n // 2 % 9] if n < b.a.cuts else 5 * 2 ** ((n - b.a.cuts) // 2))
            key = line.split()[1], word if back else "too late"; hit[key] = hit.get(key, 0) + 1
            left = run.ask("vm list") + run.ask("stor list") + run.ask("stor images")
            if back:
                ok(f"{key[0]} cancelled while {word}: the image is as it was", "web: suspended" in left and "w2" not in left and "image web: ready" in left, "" if "w2" not in left else left)
            elif n % 2:
                run.ask("vm stop w2"); run.ask("vm delete w2"); run.ask("stor delete w2")
            else:
                run.ask("vm suspend web", timeout=170)
        ok("each was cancelled in time, and each once too late", all(any(k[0] == what and (k[1] == "too late") == late for k in hit) for what in ("suspend", "resume", "restore") for late in (False, True)), hit)
        must(run, "vm resume web", "resumed vm web"); goes_on(run, "web", was, before); whole(run, "web")
    finally:
        made.__exit__(None, None, None)
    b.gone(disk)


def outside(b, disk):
    """What inventory.py reads there, which checks all of it: the names of the machines with how they are, of the images and of the volumes, and what is pending."""
    sys.path.insert(0, HERE)
    import inventory
    it = inventory.Inventory(volumes.Area(disk))
    g = it.graph
    return ({m["name"]: m["mode"] for m in g.machines.values()}, sorted(i["name"] for i in g.images.values()), sorted(r["name"] for r in it.public().values()),
            g.pending and g.pending["kind"])


def cuts(b, what):
    """QEMU is killed while it saves, resumes or restores. What there was before that is one file, a copy of which is there for each cut."""
    ok, line = b.ok, {"suspend": "vm suspend web", "resume": "vm resume web", "restore": "vm restore web w2 w2"}[what]
    first = b.drive(f"first-{what}"); was, before = saved(b, first, f"made-{what}")
    start, long, seen = time.monotonic(), 0, {}
    for n in range(-1, b.a.cuts):
        disk = b.copy(first, f"cut-{what}")
        name = f"cut-{what}-{n}"
        with b.on(name, disk, 100) as run:
            if what == "suspend": must(run, "vm resume web", "resumed vm web")
            if n < 0:
                # How long all of it takes, so that the cuts are all over that.
                begun = time.monotonic(); must(run, line, {"suspend": "suspended", "resume": "resumed", "restore": "restored"}[what]); long = time.monotonic() - begun
            else:
                run.begins(line); wait = long * (n + random.random()) / b.a.cuts; time.sleep(wait)
        machines, images, names, pending = outside(b, disk)
        with b.on(name + "-after", disk, 100) as run:
            twice = [run.ask("stor recover", timeout=60) for _ in range(2)]
            machines, images, names, left = outside(b, disk)
            old = {"suspend": ({"web": "ordinary"}, [], ["web"]), "resume": ({"web": "suspended"}, ["web"], []), "restore": ({"web": "suspended"}, ["web"], [])}[what]
            new = {"suspend": ({"web": "suspended"}, ["web"], []), "resume": ({"web": "ordinary"}, [], ["web"]), "restore": ({"web": "suspended", "w2": "ordinary"}, ["web"], ["w2"])}[what]
            now = machines, images, [x for x in names if x and (x != "web" or machines.get("web") != "suspended")]
            which = "old" if now == old else "new" if now == new else "NEITHER"
            seen[which, pending] = seen.get((which, pending), 0) + 1
            ok(f"{what} cut after {'all of it' if n < 0 else f'{wait:.2f} s'}: {which}, and nothing pending after stor recover", which != "NEITHER" and left is None and (n >= 0 or which == "new"), (pending, twice, now) if which == "NEITHER" or left else pending or "")
            running = run.ask("vm list"); ok("and nothing runs by itself", "running" not in running, "" if "running" not in running else running)
            if machines.get("web") == "suspended":
                if n % 3 == 0 or what != "restore":
                    must(run, "vm resume web", "resumed vm web"); run.g.names.append("web")
                    c = run.counts("web"); ok("the image is whole: web goes on from it", c[1] == 0 and c[0] >= before[0] and run.who("web") == was, c)
                else:
                    must(run, "vm restore web w9 w9", "restored image web")
            elif n % 4 == 0:
                has(run, "vm resume web", "not suspended")
                run.ask("vm start web", timeout=60); run.g.names.append("web"); run.g.login("web"); whole(run, "web", power=True)
        if time.monotonic() - start > 3000: b.say("  no more cuts: it takes too long"); break
    b.say(f"  {what}: {long:.1f} s without a cut; {seen}")
    ok(f"there were cuts before and after the {what} was on the drive", {k[0] for k in seen} == {"old", "new"}, seen)
    b.gone(first, disk)


def blocked(b):
    disk = b.drive()
    for how in ("goes on", "stopped"):
        name = "blocked-" + how.replace(" ", "-")
        drive = None if b.a.usb else Served(tempfile.mkdtemp(prefix="rv-nbd-") + "/drive", disk); path = drive and drive.path
        made, run = web(b, disk, name, seconds=3000, served=path) if how == "goes on" else (b.on(name, disk, 3000, served=path), None)
        if run is None:
            run = made.__enter__(); run.ask("vm start web", timeout=60); run.g.names.append("web"); run.g.login("web"); busy(run, "web")
        try:
            ok = b.ok
            run.begins("vm suspend web"); time.sleep(1.2)
            at = run.ask("vm job")
            if b.a.usb: run.qmp("device_del", id="stick")
            else: drive.how = "silent" if how == "goes on" else "fails"
            start = time.monotonic(); end = start + 1200
            while "blocked" not in (at := patient(run, "vm job")) and "no job" not in at and time.monotonic() < end: time.sleep(0.3)
            if not ok("the drive is away: the job is blocked, and the machine stands still", "blocked" in at, f"after {time.monotonic() - start:.0f} s" if "blocked" in at else at): continue
            said = patient(run, "vm list"); ok("vm list says so", "blocked" in said, said); said = patient(run, "vm create other 256 1 0"); ok("nothing else is begun", "job busy" in said, said)
            if how == "stopped":
                said = patient(run, "vm stop web"); ok("vm stop ends it for good", "as if its power went" in said and "outcome unknown until original medium returns" in said, said)
            if b.a.usb: time.sleep(1); run.qmp("device_add", driver="usb-storage", bus="xhci.0", drive="stick", id="stick")
            else: b.say(f"  ({drive.failed} requests had no other answer)"); drive.how = "well"
            end = time.monotonic() + 900
            while "no job" not in (at := patient(run, "vm job")) and time.monotonic() < end: time.sleep(0.3)
            ok("the drive is back: the job comes to its end", "no job" in at, at)
            said = run.ask("stor recover", timeout=60); left = run.ask("vm list") + run.ask("stor images")
            if how == "stopped":
                ok("web does not run, and never goes on from there", "running" not in left and ("no images" in left or "suspended" in left), left)
            elif "no images" in left:
                c = run.counts("web"); time.sleep(0.6); d = run.counts("web"); ok("web goes on, and lost nothing", c[1] == d[1] == 0 and d[0] > c[0], (c, d))
            else:
                ok("web is suspended", "web: suspended" in left, left); must(run, "vm resume web", "resumed vm web"); c = run.counts("web"); ok("and goes on", c[1] == 0, c)
        finally:
            made.__exit__(None, None, None)
            if drive: drive.ends(); os.rmdir(os.path.dirname(path))
    b.gone(disk)


def timing(b):
    disk = b.drive(mib=2 * b.a.mib + 2048); made, run = web(b, disk, "timing", seconds=3000)
    try:
        # A machine that has used its memory: three quarters of it have something in them.
        run.g.at("web", f"perl -e 'my $x = \"\"; $x .= pack(\"Q*\", map {{ $_ * 2654435761 }} $n * 512 .. $n * 512 + 511) while $n++ < {b.a.mib * 170}; print length $x; open(F, \">/run/full\"); print F 1; close F; sleep 100000' > /dev/null 2>&1 &")
        end = time.monotonic() + 120
        while run.g.at("web", "cat /run/full 2>/dev/null").strip() != "1" and time.monotonic() < end: time.sleep(1)
        was, before = run.who("web"), run.counts("web")
        start = time.monotonic(); must(run, "vm suspend web", "suspended vm web", 3000); b.say(f"  {b.a.mib} MiB are saved in {time.monotonic() - start:.1f} s")
    finally:
        made.__exit__(None, None, None)
    with b.on("timed", disk, 3000) as run:
        start = time.monotonic(); must(run, "vm resume web", "resumed vm web", 3000); b.say(f"  and are back in {time.monotonic() - start:.1f} s")
        goes_on(run, "web", was, before); whole(run, "web")
    b.gone(disk)


PARTS = {"examples": examples, "branch": branch, "limits": limits, "damage": damage, "clocks": clocks, "cancel": cancel, "cut-suspend": lambda b: cuts(b, "suspend"),
         "cut-resume": lambda b: cuts(b, "resume"), "cut-restore": lambda b: cuts(b, "restore"), "blocked": blocked, "timing": timing}


def main():
    a = argparse.ArgumentParser(); a.add_argument("out"); a.add_argument("--tree", default=os.path.dirname(HERE)); a.add_argument("--part", action="append", choices=list(PARTS))
    a.add_argument("--vcpus", type=int, default=2); a.add_argument("--smp", type=int, default=4); a.add_argument("--mib", type=int, default=256)
    a.add_argument("--usb", action="store_true"); a.add_argument("--flush", action="store_true"); a.add_argument("--sector", action="store_true"); a.add_argument("--cuts", type=int, default=20);
    a = a.parse_args()
    a.out, a.tree = os.path.realpath(a.out), os.path.realpath(a.tree)
    os.makedirs(a.out)
    b = Bench(a); b.disks = []
    for part in a.part or list(PARTS):
        b.say(f"{part}: {'USB' if a.usb else 'NVMe'}, {a.vcpus} virtual processors, {a.smp - 1} real ones for machines, {a.mib} MiB, load {os.getloadavg()[0]:.1f}")
        start = time.monotonic()
        try:
            PARTS[part](b)
        except Exception as e:
            b.ok(f"{part} ran to its end", False, f"{type(e).__name__}: {str(e)[-1500:]}"); traceback.print_exc(file=b.text)
        finally:
            b.gone(*b.disks)
        b.say(f"  {part}: {time.monotonic() - start:.0f} s")
    b.say(f"{b.right} right, {b.wrong} wrong")
    return b.wrong != 0


if __name__ == "__main__":
    sys.exit(main())
