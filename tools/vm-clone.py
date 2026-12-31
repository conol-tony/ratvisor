#!/usr/bin/env python3
"""Clones machines that run, in QEMU/KVM, and looks at both from the inside and at the wire: the release gate of `vm clone VM NEW` (job kind 4).

usage: vm-clone.py OUT [--tree DIR] [--part PART]... [--vcpus N] [--smp N] [--mib N] [--usb] [--rounds N] [--old-initrd FILE]

DIR is a built tree of ratvisor whose LIVE_FORK is true (default: this one). OUT must not be there yet; it gets report.txt, each run's console, and the
frames on the wire. Needs tools/build.sh and tools/fetch-guest.sh there, and no root. Drives are scratch files. The exit status is 0 if all is as it should be.

  private   a machine in its private network, with a program that counts and one that writes its disk: both go on from where they were, neither knows of the
            other, each has its own card, name, addresses and disk, and both reach the outside at once
  access    the same at a port of one VLAN, with a third machine there: all three talk to each other at once
  trunk     the same at a port of two VLANs, which are on the wire too
  bridge    the same with that VLAN on the wire: what is seen there of each
  cold      machines that are stopped, have no disk, or are cloned `cold`, as before
  fail      no helper, one that never ends, an address that is taken, and a cancel at many moments
  taken     --rounds clones, one after the other, while another machine has the address that each is to have: none may run, and one does as soon as that is free
  phases    a cancel in each phase that a clone has: before the publication it is taken back, and after it that is too late
  flood     a machine that sends all the time, with frames in its ring that nobody has taken yet: the clone sends none of them, and its own all the same
  numbers   the last machine number is taken: a clone without a disk is refused before the machine stands still
  odd       what a machine can be in the middle of: a processor that is off, input that nobody read, a card whose driver goes and comes
  unplugged a machine whose port is unplugged, and its clone gets a port after that
  drive     the drive is pulled out while the memory is copied, and put back; and once the machine's power is cut before it is put back
  killed    QEMU ends in each phase of a clone, --rounds times in all. After the restart there is all of the clone or nothing, if need be by `stor recover`
  old       (only with --old-initrd) a machine whose initrd has no helper

How it is known that no frame of the clone leaves with the first machine's address: a program there numbers its frames, and goes on in both. Each number may
be seen once from that address. Twice would be the clone's."""
import argparse, importlib.util, os, re, shutil, struct, subprocess, sys, tempfile, threading, time, traceback
from contextlib import contextmanager

HERE = os.path.dirname(os.path.realpath(__file__))
sys.dont_write_bytecode = True

# Counts every 20 ms, with its own memory as the only place where the number is, and notes the machine's clock with it.
COUNT = r"""perl -e 'use strict; my $n = 0; my @keep = map { $_ * 7 } 0 .. 99999; open(my $f, ">", "/run/count"); select($f); $| = 1;
while (1) { $n++; my $t = "\0" x 16; syscall(228, 1, $t); my ($s, $u) = unpack("qq", $t); my $i = $n * 97 %% 100000;
print "$n $s.", sprintf("%%09d", $u), " ", ($keep[$i] == $i * 7 ? "good" : "BAD"), "\n"; select(undef, undef, undef, 0.02) }' &"""
# Writes its disk, a block at a time with the block's number and the round in it, and says each that is written; each fourth time it has the disk keep all of them.
# So there are blocks at any moment that only the machine's memory has. It ends between two blocks, as Linux cuts a write short in a process that a signal ends. The disk itself: `/` is in memory here, and a file there would say nothing of the disk.
WRITE = r"""perl -e 'use strict; use IO::Handle; $SIG{TERM} = sub { exit }; open(my $f, "+<", "/dev/vda") or die; open(my $o, ">", "/run/work"); $o->autoflush(1); sysread($f, my $b, 8); my ($n, $p) = (0, (unpack("Q", $b) >> 32) + 1);
sysseek($f, 0, 0); while (1) { $b = pack("Q", $n | $p << 32) x 8192; (syswrite($f, $b) // 0) == 65536 or print $o "BAD write\n"; $n %% 4 == 3 and !$f->sync and print $o "BAD sync\n"; print $o "$n\n";
$n = 0, $p++, sysseek($f, 0, 0) if ++$n == 512; select(undef, undef, undef, 0.03) }' > /dev/null 2>&1 &"""
# Reads all that as the drive has it. A block is bad if anything in it is another's, torn if it is of two rounds, or in part not written yet; and one is late if an
# earlier one is of a round before it: a write is lost there.
LOOK = r"""echo 3 > /proc/sys/vm/drop_caches; perl -e 'open(my $f, "<", "/dev/vda") or die; my ($all, $bad, $torn, $late, $last) = (0, 0, 0, 0, -1);
for my $k (0 .. 511) { last if sysread($f, my $b, 65536) != 65536; my @w = unpack("Q*", $b); my $p = 0; for (@w) { $p = $_ >> 32 if $_ >> 32 > $p } $all++ if $p;
if (grep { $_ && ($_ & 0xffffffff) != $k } @w) { $bad++ } elsif (grep { $_ != $w[0] } @w) { $torn++ } $late++ if $last >= 0 && $p > $last; $last = $p } print "$all blocks, $bad bad, $torn torn, $late late\n"'"""
# After a loss of power: what the disk was not yet told to keep, which is four blocks at most, may be there or not, or in part.
KEPT = re.compile(r"[1-9]\d* blocks, 0 bad, [0-4] torn, [0-4] late$")
# A word far behind them, to the disk and back.
MARKS = "printf '%-512s' {} | dd of=/dev/vda bs=512 seek=120000 conv=notrunc,fsync 2> /dev/null"
MARKED = r"echo 3 > /proc/sys/vm/drop_caches; dd if=/dev/vda bs=512 skip=120000 count=1 2> /dev/null | tr -d ' \0'; echo"
# Numbered frames of a kind of their own to everybody, from the address that the card has now: or its last VLAN's link, as a trunk takes no frame without a tag.
TELL = r"""perl -e 'use strict; my $c = (sort map { s{.*/}{}r } glob "/sys/class/net/e*")[-1]; my $n = 0; while (1) { $n++;
my $m = do { open(my $f, "<", "/sys/class/net/$c/address"); <$f> }; chomp $m; $m =~ s/://g; open(my $i, "<", "/sys/class/net/$c/ifindex"); my $x = <$i> + 0;
if (socket(my $s, 17, 3, 0)) { send($s, pack("H12 H12 n", "ffffffffffff", $m || "0" x 12, 0x88b6) . pack("N a4", $n, "TELL") . "\0" x 46, 0, pack("S n i x12", 17, 0x88b6, $x)); close $s }
select(undef, undef, undef, 0.02) } ' > /dev/null 2>&1 &"""
# Its card, name and machine ID, and which process counts since when: that is the same one in both. (Its boot ID is made anew by the helper.)
SELF = r"""cat $(ls -d /sys/class/net/e* | head -1)/address; hostname; cat /etc/machine-id; perl -e 'for (glob "/proc/[0-9]*/stat") { open(F, $_) or next; my @s = split " ", <F>; open(C, "/proc/$s[0]/cmdline"); print "$s[0]/$s[21]\n" if <C> =~ m{/run/count} && $s[0] != $$ }' | head -1"""


class Bench:
    def __init__(self, a):
        self.out, self.tree, self.a, self.wrong, self.right = a.out, a.tree, a, 0, 0
        self.text = open(f"{a.out}/report.txt", "w")
        spec = importlib.util.spec_from_file_location("net_uplink", f"{a.tree}/tools/net-uplink.py")
        self.net = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.net)
        self.demo = self.net.demo()

    def say(self, line):
        print(line, flush=True); print(line, file=self.text, flush=True)

    def ok(self, what, good, note=""):
        self.right, self.wrong = self.right + bool(good), self.wrong + (not good)
        self.say(f"  [{'ok' if good else 'WRONG'}] {what}" + (f": {note}" if note != "" and note is not True else ""))
        return bool(good)

    @contextmanager
    def runs(self, name, disk=None, disk_mib=4096, smp=None, args=(), seconds=600, usb=False):
        """ratvisor's shell with a drive of its own, or the file `disk`, and a wire with a router on it. QEMU is killed at the end."""
        there = f"{self.out}/{name}"; os.makedirs(there, exist_ok=True)
        peer = self.net.Peer(there, f"{there}/wire.pcap")
        outside = self.net.Outside(peer)
        outside.start()
        console = open(f"{there}/console.txt", "a")
        nodes = ["-blockdev", f"driver=raw,node-name=stick,file.driver=file,file.filename={disk}"] if disk else []
        if disk:
            nodes += ["-device", "qemu-xhci,id=xhci", "-device", "usb-storage,bus=xhci.0,drive=stick,id=stick"] if usb else ["-device", "nvme,serial=rv,drive=stick"]
        tmp = tempfile.mkdtemp(prefix="rv-qmp-")   # a socket's path has to be short
        nodes += ["-qmp", f"unix:{tmp}/qmp,server=on,wait=off"]
        try:
            with self.demo.launch_shell(there, disk_mib=0 if disk else disk_mib, nic=False, smp=smp or self.a.smp, mem=6144,
                                        extra_qemu_args=[*peer.args(), *nodes, *args], qemu_timeout=seconds) as (sh, hello):
                run = Run(self, sh, hello, outside, peer, console); run.qmp = self.net.Qmp(f"{tmp}/qmp")
                yield run
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            outside.over.set(); outside.join(); peer.close(); console.close()


class Run:
    def __init__(self, bench, sh, hello, outside, peer, console):
        self.b, self.sh, self.hello, self.outside, self.peer, self.console = bench, sh, hello, outside, peer, console
        self.g = bench.net.Guests(sh, [], self.note); self.jobs = 0
        self.note(hello)

    def note(self, text):
        self.console.write(text if text.endswith("\n") else text + "\n"); self.console.flush()

    def ask(self, line, **more):
        got = self.sh.ask(line, **more)[0]
        self.note(f"{time.monotonic():.2f} ratvisor> {line}\n{got}")
        return got.strip()

    def makes(self, name, mib=None, vcpus=None, disk=64, start=True, net=(), given=True):
        said = self.ask(f"vm create {name} {mib or self.b.a.mib} {vcpus or self.b.a.vcpus} {disk}")
        self.b.ok(f"{name} is made", "created vm" in said, said if "created vm" not in said else "")
        self.g.names.append(name)
        for line in net:
            said = self.ask(line); self.b.ok(line, not said, said)
        if start:
            self.ask(f"vm start {name}", timeout=60); self.g.login(name)
            if given:
                self.b.ok(f"{name} has an address", re.match(r"\d", self.g.where(name)[0]) is not None)

    def begins(self, line, seconds=15.0):
        """Types a command that begins a job, and does not wait for more than what it says at once. The shell has to give an echo within `seconds`."""
        self.sh._sync_stale_prompt(); self.sh._typed = ""
        self.sh.send_keys(line, wait_redraw=True, timeout=seconds)
        got = self.sh.enter(timeout=20)[1]
        self.note(f"{time.monotonic():.2f} ratvisor> {line}\n{got}")
        return got

    def over(self, seconds=60):
        """Waits until there is no job. The result is what `vm job` says last."""
        end = time.monotonic() + seconds
        while "no job" not in (said := self.ask("vm job")) and time.monotonic() < end:
            time.sleep(0.2)
        return said

    def ends(self, line, seconds=120):
        """Types a command that begins a job, and hears how that ends."""
        self.note(f"{time.monotonic():.2f} ratvisor> {line}")
        start = time.monotonic(); said = self.ask(line)
        if "has begun" not in said:
            return said, 0.0
        while time.monotonic() - start < seconds:
            got = self.sh.ask("", timeout=20)[0]
            state = self.ask("vm job")
            if "no job" in state:
                return said + "\n" + got + "\n" + state, time.monotonic() - start
            time.sleep(0.2)
        return said + "\nNOT OVER: " + self.ask("vm job"), time.monotonic() - start

    def job(self):
        """The job as the other processors are told of it (`post_job`): its number, kind and phase, all 0 while that changes. `pmemsave` reads QEMU's memory and
        touches no processor: evidence/F0/status.md has that it does ratvisor no harm, other than HMP `xp`, which is not to be used."""
        if not hasattr(self, "words"):
            said = subprocess.run(["nm", f"{self.b.tree}/build/hv.image"], capture_output=True, text=True, check=True).stdout
            self.words = int(re.search(r"^(\w+) \w shared_words$", said, re.M)[1], 16) + 8 * 104776       # `job_at` in rv_vm
            self.seen = tempfile.mktemp(prefix="rv-job-")
        self.qmp("pmemsave", val=self.words, size=24, filename=self.seen)
        with open(self.seen, "rb") as f: got = struct.unpack("<3Q", f.read())
        os.unlink(self.seen)
        return got

    def kinds(self, count):
        """Of what kind each processor says that it is (`CPU_KIND`), 0 for one that did not yet; read as `job` does."""
        self.job(); there = tempfile.mktemp(prefix="rv-kinds-")
        self.qmp("pmemsave", val=self.words - 8 * 104776 + 8 * 1536, size=8 * count, filename=there)
        with open(there, "rb") as f: got = struct.unpack(f"<{count}Q", f.read())
        os.unlink(there)
        return got

    def catches(self, phase, phases, more=0.0):
        """As `freezes`, also for a phase that is shorter than a look: from the phase before it on QEMU goes on for a moment at a time, and stands still for each look. The phase
        after the copy needs none of that, as it writes to the drive."""
        before = phases[phases.index(phase) - 1] if phase in phases[1:] else 5
        if before == 5: return self.freezes(phase, more=more)
        at = self.freezes(before)
        end = time.monotonic() + 5
        while 0 < at < phase and time.monotonic() < end:
            self.qmp("cont"); self.qmp("stop"); number, kind, now = self.job()
            if number: at = now if kind else 0      # or it was being written
        if 0 < at < phase or more:
            self.qmp("cont"); at = self.freezes(phase, more=more)
        return at

    def freezes(self, phase, seconds=60, more=0.0):
        """Has QEMU stand still as a job is in that phase, `more` seconds after it came to it, or in a later one if it was shorter than a look (0.7 ms). The result is the
        phase that it is in then: 0 if there is no job any more."""
        end = time.monotonic() + seconds
        begun = None
        while time.monotonic() < end:
            self.sh.drain_nowait()                  # QEMU holds the shell up when nobody reads what it says
            number, kind, at = self.job()
            if number and kind: begun = number
            if number and (kind and phase and at >= phase or begun and not kind):
                if more: time.sleep(more)
                self.qmp("stop"); number, kind, at = self.job()
                if number: return at if kind else 0
                self.qmp("cont")                    # it was being written
        raise Exception(f"no job came to phase {phase}")

    def passes(self, line, seconds=30):
        """Has that command begin, with QEMU going on for a moment at a time from its last key on, until its job is over. The result is the phases that it was seen in."""
        self.sh._sync_stale_prompt(); self.sh._typed = ""; self.sh.io.sendall(line.encode()); time.sleep(0.3); self.sh.drain_nowait()
        last = self.job()[0]; self.qmp("stop"); self.sh.io.sendall(b"\r"); seen, end = set(), time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                self.qmp("cont"); self.qmp("stop"); self.sh.drain_nowait(); number, kind, at = self.job()
                if number and kind: seen.add(at)
                elif number and number != last: return seen
            raise Exception(f"no job of {line} was over")
        finally: self.qmp("cont"); self.answers()

    def answers(self, seconds=20):
        """After keys that were not typed one by one: waits until the shell says nothing any more, and has its line empty."""
        time.sleep(0.3); self.sh.drain_nowait(); self.sh._typed = None; self.sh.read_and_clear_line(timeout=seconds)

    def cancels(self, line, phase, phases):
        """Has a job begin, and `vm cancel` typed so that only its last key is missing; and that comes as the job is in `phase`. The result is the phase that it was in."""
        self.sh._sync_stale_prompt(); self.sh._typed = ""
        self.sh.io.sendall(line.encode() + b"\rvm cancel")
        at = self.catches(phase, phases)
        self.sh.io.sendall(b"\r"); self.qmp("cont"); self.over(); self.answers()
        self.note(f"{time.monotonic():.2f} (cancelled in phase {at}: {line})")
        return at

    def works(self, name, tells=False):
        """Has the programs run in it."""
        for text in (COUNT, WRITE) + ((TELL,) if tells else ()):
            self.g.at(name, "(" + " ".join(text.replace("%%", "%").split("\n")) + ")")
        time.sleep(1)

    def counts(self, name):
        """What its counting program noted: the last number, whether each came after the one before, and the longest step of its clock, in ms."""
        said = self.g.at(name, r"""perl -e 'open F, "/run/count"; my ($l, $p, $bad, $most) = (0, 0, 0, 0); while (<F>) { my ($n, $t, $g) = split; $bad++ if $n != $l + 1 || $g ne "good" || $t < $p; $most = $t - $p if $p && $t - $p > $most; ($l, $p) = ($n, $t) } printf "%d %d %d\n", $l, $bad, $most * 1000'""")
        return [int(x) for x in said.split()[-3:]]

    def who(self, name):
        said = self.g.at(name, SELF).split()
        where = self.g.at(name, self.b.net.WHERE).split(" ")
        return dict(zip(("mac", "host", "machine", "boot"), said), address=where[0], router=where[1])


def both(run, parent, child, given=True):
    """What has to be so of a machine and its clone, whatever they are plugged into. ratvisor gives no address on a VLAN of the wire: the clone has none then."""
    ok, g = run.b.ok, run.g
    a, b = run.who(parent), run.who(child)
    run.b.say(f"  {parent}: {a}\n  {child}: {b}")
    ok("each has a card of its own", a["mac"] != b["mac"] and a["mac"] and b["mac"])
    ok("a name", (a["host"], b["host"]) == (parent, child) or a["host"] != b["host"], (a["host"], b["host"]))
    ok("and a machine ID", a["machine"] != b["machine"])
    ok("the same process runs in both", a["boot"] == b["boot"] and "/" in a["boot"], a["boot"])
    ok("each has addresses of its own", b["address"][:1].isdigit() == given and not {x for x in a["address"].split(",") if x[:1].isdigit()} & set(b["address"].split(",")), (a["address"], b["address"]))
    one, two = run.counts(parent), run.counts(child)
    ok("both count on, and lost no number", one[1] == two[1] == 0 and one[0] > 0 and two[0] > 0, (one, two))
    ok("neither's clock jumped", max(one[2], two[2]) < 2500, f"longest step {one[2]} and {two[2]} ms")
    time.sleep(1)
    ok("both go on still", run.counts(parent)[0] > one[0] and run.counts(child)[0] > two[0])
    # Their memory and their disks are two from here on.
    for n in (parent, child):
        g.at(n, f"echo {n} > /run/whose; " + MARKS.format(n))
    got = [g.at(n, "cat /run/whose; " + MARKED).split() for n in (parent, child)]
    ok("what one writes in memory and on its disk the other does not see", got == [[parent] * 2, [child] * 2], got)
    for n in (parent, child):
        g.at(n, "pkill -f '[/]run/work'; while pkill -0 -f '[/]run/work'; do sleep 0.05; done; sync")
        said = g.at(n, "grep -c BAD /run/work; " + LOOK)
        ok(f"{n} wrote its disk without a failure, and all of it is there", re.search(r"^0\n[1-9]\d* blocks, 0 bad, 0 torn, 0 late$", said) is not None, said)
        ok(f"{n}'s kernel says nothing of its disk or memory", not (bad := g.at(n, "dmesg | grep -v 'Correctable Errors collector' | grep -iE 'error|corrupt|BUG:|hung|stall|call trace' | head -5")), bad)
    return a, b


def outwards(run, names, whole=True):
    """All of them ask the program outside, each with its own mark, at once."""
    for n in names:
        run.g.at(n, "(" + run.b.net.WORD.replace("MARK", n[:4].ljust(4, "_")) + " > /run/word 2>&1 &)")
    got = {}
    end = time.monotonic() + 20
    while time.monotonic() < end and len(got) < len(names):
        for n in names:
            said = run.g.at(n, "cat /run/word").split()
            if said:
                got[n] = said[-1]
    run.b.ok(f"{', '.join(names)} reach the outside at once" if whole else "nobody reaches the outside", got == {n: "whole" if whole else "nothing" for n in names}, got)


def private(b):
    with b.runs("private") as run:
        run.ask("stor format")
        run.makes("web")
        run.works("web")
        kinds = run.kinds(b.a.smp)
        b.ok("the shell's processor said of what kind it is, and those that were called said the same", kinds[0] != 0 and set(kinds[1:]) <= {0, kinds[0]} and any(kinds[1:]), kinds)
        outwards(run, ["web"])
        said = run.ask("net forward 2222 web 22"); before = run.ask("net list")
        b.ok("a port outside leads to web", "2222" in before, (said, before))
        said, took = run.ends("vm clone web web2")
        b.say(f"  {took:.1f} s: {said}")
        if not b.ok("web is cloned", "it runs" in said):
            return
        run.g.names.append("web2")
        both(run, "web", "web2")
        outwards(run, ["web", "web2"])
        after = run.ask("net list")
        ways = [[l for l in x.splitlines() if "2222" in l] for x in (before, after)]
        b.ok("and it leads to web alone still", ways[0] == ways[1] and len(ways[0]) == 1 and "web2" not in ways[1][0], ways)
        listed = run.ask("vm list")
        b.ok("both run", listed.count("running") == 2, listed)


def told(run, macs):
    """Of the numbered frames on the wire: how many came from each address, and which numbers came twice from one."""
    seen, twice = {m: set() for m in macs}, []
    for f in list(run.outside.frames):
        at = 16 if f[12:14] == b"\x81\x00" else 12
        if f[at:at + 2] == b"\x88\xb6" and f[at + 6:at + 10] == b"TELL":
            n, vlan = int.from_bytes(f[at + 2:at + 6], "big"), f[14:16].hex() if at == 16 else ""
            had = seen.setdefault(f[6:12], set())
            twice += [(f[6:12].hex(), n)] if (vlan, n) in had else []
            had.add((vlan, n))
    return {m.hex(): len(v) for m, v in seen.items()}, twice


def heard_in(run, name, macs):
    """The same as a machine at the same switch saw it, in the order in which it came. The list is told as runs of numbers one after the other: all of it can be
    more than the 32 KiB that ratvisor keeps of a console, and a machine that writes faster than the console is shown then has lines lost, or shown twice."""
    said = run.g.at(name, r"""perl -ne 'my ($a, $n) = split; if (defined $l{$a} && $n == $l{$a} + 1) { $l{$a} = $n } else { print "$a $f{$a}-$l{$a}\n" if defined $l{$a}; $f{$a} = $l{$a} = $n } END { print "$_ $f{$_}-$l{$_}\n" for keys %l; print "$. all\n" }' /run/heard""")
    got = {m.hex(): [n for a, i, k in re.findall(r"^(\w{12}) (\d+)-(\d+)\s*$", said, re.M) if a == m.hex() for n in range(int(i), int(k) + 1)] for m in macs}
    whole = sum(int(k) - int(i) + 1 for i, k in re.findall(r"^\w{12} (\d+)-(\d+)\s*$", said, re.M)); every = re.search(r"^(\d+) all\s*$", said, re.M)
    if len(said) > 30000 or not every or whole != int(every[1]): raise Exception(f"what {name} heard was not told whole: {whole} of {every and every[1]}, {len(said)} bytes")
    return got


# Notes the numbered frames that come: from whom, and which.
HEAR = r"""perl -e 'use strict; socket(my $s, 17, 3, unpack("S", pack("n", 0x88b6))) or die; open(my $o, ">", "/run/heard"); select($o); $| = 1;
while (recv($s, my $b, 2000, 0)) { print unpack("H12", substr($b, 6, 6)), " ", unpack("N", substr($b, 14, 4)), "\n" if substr($b, 18, 4) eq "TELL" }' > /dev/null 2>&1 &"""


# A million bytes to a machine, or from whoever sends them. (net-uplink.py's makes them in a way that needs more memory than these machines have.)
STREAM = r"""use strict; use Socket; $| = 1; my $data = pack("N*", 0 .. 24999) x 10; socket(my $s, AF_INET, SOCK_STREAM, 0); setsockopt($s, SOL_SOCKET, SO_REUSEADDR, 1);
if ($ARGV[0] eq "serve") { bind($s, pack_sockaddr_in(7000, INADDR_ANY)) or die "bind: $!"; listen($s, 5); print "ready\n";
while (my $peer = accept(my $a, $s)) { my ($all, $part) = ("", ""); $all .= $part while sysread($a, $part, 65536); my (undef, $who) = unpack_sockaddr_in($peer);
print inet_ntoa($who), " ", length($all), " ", $all eq $data ? "same" : "other", "\n" } }
$SIG{ALRM} = sub { print "no answer\n"; exit }; alarm(20); connect($s, pack_sockaddr_in(7000, inet_aton($ARGV[1]))) or do { print "no answer: $!\n"; exit };
my $at = 0; $at += syswrite($s, $data, 65536, $at) while $at < length $data; print "sent $at\n";
"""


def talks(run, own):
    """Each sends a million bytes to each of the others, all at once."""
    for n in own:
        run.g.at(n, "pkill -f '[r]un/talk serve'; cat > /run/talk << 'END'\n" + STREAM + "END\nrm -f /run/to.*; (perl /run/talk serve > /run/served 2>&1 &)")
    ready = {}
    end = time.monotonic() + 15
    while time.monotonic() < end and not all(ready.get(n) == "ready" for n in own):
        ready = {n: run.g.at(n, "cat /run/served") for n in own}
    if not run.b.ok("each listens", all(v == "ready" for v in ready.values()), "" if all(v == "ready" for v in ready.values()) else ready):
        return
    pairs = [(a, b) for a in own for b in own if a != b]
    for a in own:
        run.g.at(a, "; ".join(f"(perl /run/talk send {own[b]} > /run/to.{b} 2>&1 &)" for b in own if b != a))
    end, got = time.monotonic() + 30, {}
    while time.monotonic() < end and not all(got.get(p) for p in pairs):
        for a, b in pairs:
            got[a, b] = (run.g.at(a, f"cat /run/to.{b}").splitlines() or [""])[-1]
    time.sleep(0.5)
    good = all(v == "sent 1000000" for v in got.values())
    run.b.ok(f"{', '.join(own)} talk to each other at once", good, "" if good else got)
    served = {n: sorted(run.g.at(n, "cat /run/served").split("\n")) for n in own}
    want = {n: sorted(["ready"] + [f"{own[m]} 1000000 same" for m in own if m != n]) for n in own}
    run.b.ok("and each had it from the sender's own address", served == want, "" if served == want else served)


# An address and its mask for the link number WHICH: the card, or the VLANs' links in their order.
GIVE = r"""perl -MSocket -e 'my @c = sort map { s{.*/}{}r } grep { !m{/lo$} } glob "/sys/class/net/*"; my @v = grep { /[.]/ } @c; my $c = (@v ? @v : @c)[WHICH]; socket(S, 2, 2, 0); ioctl(S, 0x8916, pack("a16 a16 x8", $c, pack_sockaddr_in(0, inet_aton("ADDR")))) && ioctl(S, 0x891c, pack("a16 a16 x8", $c, pack_sockaddr_in(0, inet_aton("255.255.255.0")))) or die "$c: $!"; print "$c has it\n"'"""


def typed(run, name, nets, number):
    """Gives a machine its addresses, as somebody types them there."""
    for n, net in enumerate(nets):
        said = run.g.at(name, GIVE.replace("WHICH", str(n)).replace("ADDR", f"{net}{number}"))
        run.b.ok(f"{name} is given {net}{number}", "has it" in said, said)


def switched(b, name, plug, lines, nets=("10.40.10.",), wire=False):
    """A machine and a third one at a switch; the first is cloned while all send numbered frames."""
    with b.runs(name) as run:
        for line in ("stor format", "net switch lab", *lines):
            run.ask(line)
        run.makes("web", net=(plug.format("web"),), given=not wire)
        run.makes("third", mib=256, vcpus=1, disk=0, net=(plug.format("third"),), given=not wire)
        if wire:
            for n, name in enumerate(("web", "third")):
                typed(run, name, nets, 100 + n)
        run.g.at("third", "(" + " ".join(HEAR.split("\n")) + ")")
        run.works("web", tells=True)
        time.sleep(1)
        said, took = run.ends("vm clone web web2")
        b.say(f"  {took:.1f} s: {said}")
        if not b.ok("web is cloned", "it runs" in said):
            return
        run.g.names.append("web2")
        one, two = both(run, "web", "web2", given=not wire)
        if wire:
            typed(run, "web2", nets, 102)
            two = run.who("web2")
        third = run.who("third")
        time.sleep(1)
        macs = [bytes.fromhex(x["mac"].replace(":", "")) for x in (one, two)]
        got = heard_in(run, "third", macs)
        twice = {m: len(v) - len(set(v)) for m, v in got.items()}
        b.ok("the third machine heard both, each from its own address", all(len(v) > 20 for v in got.values()), {m: len(v) for m, v in got.items()})
        b.ok("and no number twice from one address", not any(twice.values()), twice)
        if wire:
            counts, again = told(run, macs)
            b.ok("both are seen on the wire", all(counts[m.hex()] > 20 for m in macs), counts)
            b.ok("and no number twice from one address there", not again, again[:5])
            strange = {f[6:12].hex() for f in run.outside.frames} - {m.hex() for m in macs} - {third["mac"].replace(":", "")}
            b.ok("nobody else is on the wire but ratvisor", len(strange) <= 1, strange)
        first = lambda who, net: next((x for x in who["address"].split(",") if x.startswith(net)), "none")
        for net in nets:
            talks(run, {"web": first(one, net), "web2": first(two, net), "third": first(third, net)})
        listed = run.ask("vm list")
        b.ok("all three run", listed.count("running") == 3, listed)


GATES = ("net gateway lab 10 10.40.10.1/24 both",)
def access(b): switched(b, "access", "net plug {} lab 10", GATES)
def trunk(b): switched(b, "trunk", "net trunk {} lab 10,20", ("net uplink lab trunk 10,20",), ("192.0.2.", "198.51.100."), wire=True)
def bridge(b): switched(b, "bridge", "net plug {} lab 10", ("net uplink lab access 10",), ("192.0.2.",), wire=True)


HELPER = "/usr/sbin/ratvisor-clone-id"
# The machine's init starts it again whenever it ends: so another program is put in its place, in memory only.
GONE = f"printf '#!/bin/sh\\nexit 1\\n' > /run/none; chmod 755 /run/none; mount --bind /run/none {HELPER}; pkill -f {HELPER}; sleep 1.5; pgrep -c -f 'perl {HELPER}'"
# The same program, but it never ends taking a new identity on.
NEVER = f"sed 's/^sub take_on {{.*/sub take_on {{ sleep 1000;/' {HELPER} > /run/never; chmod 755 /run/never; grep -c 'sleep 1000' /run/never; mount --bind /run/never {HELPER}; pkill -f {HELPER}; sleep 2; pgrep -c -f 'perl {HELPER}'"
AGAIN = f"umount -l {HELPER}; pkill -f {HELPER}; sleep 2; pgrep -c -f 'perl {HELPER}'"
# Another address for the card beside the one that it has.
TAKES = r"""perl -MSocket -e 'my ($c) = map { s{.*/}{}r } grep { !m{/lo$} } glob "/sys/class/net/e*"; socket(S, 2, 2, 0); my $n = "$c:1"; ioctl(S, 0x8916, pack("a16 a16 x8", $n, pack_sockaddr_in(0, inet_aton("ADDR")))) or die "$!"; print "has it\n"'"""


def away(run, name="web2"):
    """Whatever is there of the clone, with its volume, which stays when a machine is deleted."""
    if name in run.ask("vm list"):
        run.ask(f"vm stop {name}"); run.ask(f"vm delete {name}")
    if name in run.ask("stor list"):
        run.ask(f"stor delete {name}")
    if name in run.g.names: run.g.names.remove(name)
    left = run.ask("vm list") + run.ask("stor list")
    if name in left: run.b.ok(f"{name} can be taken away", False, left)


def as_before(run, what, name="web", others=()):
    """After a clone that did not come to be: the machine goes on, and there is nothing else, neither a machine nor a volume nor something unfinished."""
    a = run.counts(name); time.sleep(0.5); c = run.counts(name)
    run.b.ok(f"{what}: {name} goes on, and lost nothing", a[1] == c[1] == 0 and c[0] > a[0] and c[2] < 4000, (a, c))
    listed, kept, status = run.ask("vm list"), run.ask("stor list"), run.ask("vm job")
    run.b.ok(f"{what}: there is nothing of the clone", "web2" not in listed + kept and "no job" in status and "recover" not in kept, (listed, kept) if "web2" in listed + kept else "")


def fail(b):
    with b.runs("fail") as run:
        for line in ("stor format", "net switch lab", *GATES):
            run.ask(line)
        run.makes("web", net=("net plug web lab 10",))
        run.makes("third", mib=256, vcpus=1, disk=0, net=("net plug third lab 10",))
        run.works("web")
        said = run.g.at("web", GONE); b.ok("the helper is taken away", said == "0", said)
        said, took = run.ends("vm clone web web2")
        b.ok("no helper: refused, and said why", "network identity handoff unavailable" in said and took < 12, f"{took:.1f} s: {said}")
        as_before(run, "no helper")
        away(run)
        said = run.g.at("web", AGAIN); b.ok("the helper is back", said == "1", said)
        # At each phase that can be hit from outside, and at many moments.
        hit = {}
        for n in range(a_few(b, 14)):
            run.begins("vm clone web web2")
            time.sleep((0.2, 0, 0.35, 1.5, 0.05, 0.1, 0.15, 0.25, 0.3, 0.4, 0.45, 0.5, 0.6, 0.8)[n % 14])
            at = run.ask("vm job"); word = (re.search(r": ([a-z' ]+)", at) or [0, "no job"])[1]
            said = run.ask("vm cancel")
            end = time.monotonic() + 60
            while "no job" not in run.ask("vm job") and time.monotonic() < end:
                time.sleep(0.2)
            listed = run.ask("vm list")
            if "goes back" in said:
                hit[word] = hit.get(word, 0) + 1
                as_before(run, f"cancelled while {word}")
            elif "web2" in listed:
                hit["too late"] = hit.get("too late", 0) + 1
                away(run)
        # While the machine is asked whether it could take another identity: its helper stands still, so that this lasts.
        run.g.at("web", f"pkill -STOP -f 'perl {HELPER}'"); run.begins("vm clone web web2"); time.sleep(1)
        at = run.ask("vm job"); said = run.ask("vm cancel"); b.ok("cancelled while it is asked", "goes back" in said and "copying" not in at, (at, said))
        end = time.monotonic() + 20
        while "no job" not in run.ask("vm job") and time.monotonic() < end: time.sleep(0.2)
        as_before(run, "cancelled while it is asked"); run.g.at("web", f"pkill -CONT -f 'perl {HELPER}'")
        b.ok("cancelled while its memory is copied", hit.get("copying", 0) > 0, hit)
        # And once it is published: that is too late, and the clone comes up.
        run.begins("vm clone web web2"); end = time.monotonic() + 30
        while "identity" not in (at := run.ask("vm job")) and "no job" not in at and time.monotonic() < end: pass
        said = run.ask("vm cancel"); run.over(); listed = run.ask("vm list")
        b.ok("a cancel after the publication is too late, and the clone runs", "identity" in at and "too late" in said and re.search(r"web2: running", listed) is not None, (at, said, listed))
        away(run)
        # An address that somebody has.
        said = run.g.at("third", TAKES.replace("ADDR", "10.40.10.4")); b.ok("the third machine takes the address that the clone is to have", "has it" in said, said)
        said, took = run.ends("vm clone web web2")
        listed = run.ask("vm list")
        b.ok("an address that is taken: the clone is stopped, and that is said", "clone network activation failed, child stopped" in said, f"{took:.1f} s: {said}")
        b.ok("the clone is there, stopped, and the machine runs", re.search(r"web2\b.*stopped", listed) is not None and listed.count("running") == 2, listed)
        a = run.counts("web"); b.ok("web goes on, and lost nothing", a[1] == 0, a)
        away(run)
        said = run.g.at("web", NEVER).split(); b.ok("another helper is there, which never ends", said == ["1", "1"], said)
        said, took = run.ends("vm clone web web2")
        b.ok("a helper that never ends: the clone is stopped after the limit", "clone network activation failed, child stopped" in said and 15 < took < 45, f"{took:.1f} s: {said}")
        a = run.counts("web"); time.sleep(0.5); c = run.counts("web")
        b.ok("web goes on, and lost nothing", a[1] == c[1] == 0 and c[0] > a[0], (a, c))
        # What was kept is a machine like any other: its disk is as after a loss of power at the cut.
        run.g.at("web", AGAIN); run.ask("vm start web2", timeout=60); run.g.names.append("web2"); run.g.login("web2")
        a, c = run.who("web"), run.who("web2")
        said = run.g.at("web2", LOOK); b.ok("its disk is as after a loss of power at the cut", KEPT.match(said) is not None, said)
        b.ok("started, it is a machine of its own", a["mac"] != c["mac"] and a["address"] != c["address"] and a["machine"] != c["machine"], (a, c))
        said = run.ask("vm clone web web2"); b.ok("a name that is there is refused at once", "begun" not in said, said)


BEFORE, AFTER = (1, 2, 3, 4, 5), (6, 9, 10)


LEAVES = TAKES.replace('inet_aton("ADDR")', 'inet_aton("0.0.0.0")').replace("has it", "left it")


def taken(b):
    """ratvisor gives a place's address whoever has it, so the copy is offered the same one again after each time that it declines it. The other machine may answer late or not at all
    on a busy host: once is enough to find it out, and what was found out has to stay so."""
    with b.runs("taken", seconds=1800) as run:
        for line in ("stor format", "net switch lab", *GATES): run.ask(line)
        run.makes("web", net=("net plug web lab 10",)); run.makes("third", mib=256, vcpus=1, disk=0, net=("net plug third lab 10",)); run.works("web")
        said = run.g.at("third", TAKES.replace("ADDR", "10.40.10.4")); b.ok("the third machine takes the address that each clone is to have", "has it" in said, said)
        for n in range(1, b.a.rounds + 1):
            said, took = run.ends("vm clone web web2"); listed = run.ask("vm list"); ran = "it runs" in said or re.search(r"web2: running", listed) is not None
            b.ok(f"clone {n} is stopped, and that is said", not ran and "clone network activation failed, child stopped" in said and re.search(r"web2\b.*stopped", listed) is not None, f"{took:.1f} s, load {os.getloadavg()[0]:.0f}: {said}")
            if ran:
                run.g.names.append("web2") if "web2" not in run.g.names else None
                b.say("  what its helper did: " + run.g.at("web2", "tail -n 40 /run/ratvisor-clone-id.log"))
            away(run)
        a = run.counts("web"); time.sleep(0.5); c = run.counts("web"); b.ok("web goes on after all that, and lost nothing", a[1] == c[1] == 0 and c[0] > a[0], (a, c))
        said = run.g.at("third", LEAVES); b.ok("the third machine gives it up", "left it" in said, said)
        said, took = run.ends("vm clone web web2"); b.ok("then a clone runs", "it runs" in said, f"{took:.1f} s: {said}")
        if "it runs" in said:
            run.g.names.append("web2") if "web2" not in run.g.names else None
            b.ok("with that address", run.g.where("web2")[0].startswith("10.40.10.4"), run.g.where("web2"))


def phases(b):
    """A cancel in each phase, each tried for until it was hit. On a busy host the copy's guest may hear nothing from its router in the 0.75 s that its helper waits: then the
    copy is there, stopped, as the shell says, and that phase is tried again."""
    with b.runs("phases", seconds=1800) as run:
        run.ask("stor format"); run.makes("web"); run.works("web")
        hit = {}
        for phase in BEFORE + AFTER:
            for n in range(20):
                at = run.cancels("vm clone web web2", phase, BEFORE + AFTER); hit[at] = hit.get(at, 0) + 1
                listed = run.ask("vm list")
                if at in BEFORE: as_before(run, f"cancelled in phase {at}")
                else:
                    # At the publication the word can still be in time: then the inventory did not have it.
                    up = re.search(r"web2: running", listed) is not None
                    if at == 6 and not up: as_before(run, "cancelled in phase 6, before the drive had it")
                    elif at > 6 and not up and "web2: stopped" in listed:
                        b.say(f"  (after a cancel in phase {at} the copy's network was not there in time, load {os.getloadavg()[0]:.0f}: it stays, stopped)"); away(run); at = -at
                    else: b.ok(f"a cancel in phase {at} is too late, and the clone runs", up, listed); away(run)
                if at == phase: break
            b.ok(f"there was a cancel in phase {phase}", at == phase, hit)
        c = run.counts("web"); time.sleep(0.5); d = run.counts("web"); b.ok("web goes on after all that, and lost nothing", c[1] == d[1] == 0 and d[0] > c[0], (c, d))
        b.say(f"  cancels by phase: {hit}")


# Numbered frames as fast as they go, from three processes: so there are always some in the ring that nobody has taken.
FLOOD = TELL.replace("select(undef, undef, undef, 0.02)", "$n % 64 or select(undef, undef, undef, 0.001)")


def flood(b):
    with b.runs("flood", seconds=900) as run:
        for line in ("stor format", "net switch lab", *GATES): run.ask(line)
        run.makes("web", net=("net plug web lab 10",)); run.makes("third", mib=256, vcpus=1, disk=0, net=("net plug third lab 10",))
        run.g.at("third", "(" + " ".join(HEAR.split("\n")) + ")"); run.works("web")
        run.g.at("web", "(" + " ".join(FLOOD.split("\n")) + ")"); time.sleep(1)
        for n in range(3):
            # How many frames are there at the cut is what the ring of its card says: `drop` of the clone is that.
            mac = bytes.fromhex(run.who("web")["mac"].replace(":", "")); told = max(heard_in(run, "third", [mac])[mac.hex()], default=0)
            said, took = run.ends("vm clone web web2")
            if not b.ok(f"web is cloned while it sends, {n + 1}", "it runs" in said, f"{took:.1f} s: {said}"): return
            run.g.names.append("web2") if "web2" not in run.g.names else None
            one, two = run.who("web"), run.who("web2"); time.sleep(1.5)
            run.g.at("web", "pkill -f '[T]ELL'"); run.g.at("web2", "pkill -f '[T]ELL'")
            macs = [bytes.fromhex(x["mac"].replace(":", "")) for x in (one, two)]; got = heard_in(run, "third", macs)
            twice = {m: len(v) - len(set(v)) for m, v in got.items()}
            b.ok("both were heard, each from its own address", all(len(v) > 20 for v in got.values()), {m: len(v) for m, v in got.items()})
            b.ok("and no number twice from one address", not any(twice.values()), twice)
            own = got[macs[1].hex()]
            # What was heard of web before there was a clone is not the clone's to say: it goes on behind that, with no number twice.
            b.ok("the clone's first number is one that it counted itself", told and own and min(own) > told, (told, min(own)) if own else own)
            outwards(run, ["web", "web2"]); away(run)
            run.g.at("third", "pkill -f '[r]un/heard'; (" + " ".join(HEAR.split("\n")) + ")"); run.g.at("web", "(" + " ".join(FLOOD.split("\n")) + ")"); time.sleep(1)


def last_number(b, file):
    """Has the inventory in that file say that the next machine's number is the last one."""
    sys.path.insert(0, HERE)
    import inventory
    volumes = inventory.volumes
    area = volumes.Area(file, write=True); its, chunks = inventory.read_header(area.read(0, 1))
    generation, start, _ = inventory.read_selector(area.read(1, 1), its, chunks); bank = bytearray(area.read(start, inventory.BANK)); bank[32:40] = struct.pack("<Q", 2 ** 64 - 1)
    area.write(start, bytes(bank)); w = inventory.words(area.read(1, 1))
    area.write(1, inventory.sealed({n: w[n] for n in range(63)} | {6: inventory.crc(bytes(bank))})); area.file.close()
    inventory.Inventory(volumes.Area(file))


def numbers(b):
    file = drive_file(b, "numbers")
    with b.runs("numbers-made", disk=file) as run:
        run.ask("stor format"); run.makes("bare", mib=256, vcpus=1, disk=0)
    last_number(b, file)
    with b.runs("numbers", disk=file) as run:
        run.ask("vm start bare", timeout=60); run.g.names.append("bare"); run.g.login("bare"); run.g.at("bare", "(" + " ".join(COUNT.replace("%%", "%").split("\n")) + ")"); time.sleep(1)
        seen = [run.passes("vm clone bare bare2") for _ in range(10)]      # each began and was over, though it may have been so before the first look
        said, _ = run.ends("vm clone bare bare2"); listed = run.ask("vm list")
        b.ok("without a number for it there is no clone, and that is said", "not cloned" in said and "bare2" not in listed and listed.count("running") == 1, (said, listed))
        b.ok("and the machine was never held for it", not set().union(*seen) - {1, 11}, seen)
        c = run.counts("bare"); b.ok("it goes on, and lost nothing", c[1] == 0 and c[2] < 200, c)
    if not b.wrong: os.unlink(file)


def a_few(b, n): return n if not b.a.short else max(4, n // 3)


def cold(b):
    with b.runs("cold") as run:
        run.ask("stor format")
        run.makes("web"); run.makes("bare", mib=256, vcpus=1, disk=0)
        run.works("web")
        said, took = run.ends("vm clone bare bare2")
        b.ok("one without a disk is cloned while it runs", "it runs" in said, f"{took:.1f} s: {said}")
        if "it runs" in said:
            run.g.names.append("bare2")
            a, c = run.who("bare"), run.who("bare2")
            b.ok("each is who it is", a["mac"] != c["mac"] and a["address"] != c["address"], (a, c))
            run.ask("vm stop bare2")
        said, took = run.ends("vm clone web web2 cold")
        listed = run.ask("vm list")
        b.ok("cold: a machine that runs is cloned from its disk, and the clone is stopped", "created vm" in said and "it runs" not in said and re.search(r"web2\b.*stopped", listed) is not None, said)
        a = run.counts("web"); b.ok("web goes on, and lost nothing", a[1] == 0 and a[2] < 2000, a)
        run.ask("vm stop web")
        said, took = run.ends("vm clone web web3")
        listed = run.ask("vm list")
        b.ok("one that is stopped is cloned as before", "created vm" in said and "it runs" not in said and re.search(r"web3\b.*stopped", listed) is not None, said)
        for n in ("web", "web2", "web3"):
            run.ask(f"vm start {n}", timeout=60); run.g.names += [n] * (n not in run.g.names); run.g.login(n)
            said = run.g.at(n, LOOK); b.ok(f"{n} starts, and its disk is as after a loss of power", KEPT.match(said) is not None, said)
        a, c = run.who("web"), run.who("web3")
        b.ok("both start, and each is who it is", a["mac"] != c["mac"] and a["address"] != c["address"] and a["machine"] != c["machine"], (a, c))


# The card's driver goes and comes again and again, which resets its rings.
RESETS = r"""(while :; do for d in /sys/bus/virtio/drivers/virtio_net/virtio*; do n=${d##*/}; echo $n > /sys/bus/virtio/drivers/virtio_net/unbind; sleep 0.02; echo $n > /sys/bus/virtio/drivers/virtio_net/bind; done; sleep 0.$((RANDOM % 5))5; [ $((RANDOM % 4)) != 0 ] || sleep 6; done > /dev/null 2>&1 & echo $! > /run/resets)"""


def odd(b):
    """What a machine can be in the middle of at the cut."""
    with b.runs("odd") as run:
        run.ask("stor format")
        run.makes("web", vcpus=max(3, b.a.vcpus))
        run.works("web")
        said = run.g.at("web", "echo 0 > /sys/devices/system/cpu/cpu2/online; cat /sys/devices/system/cpu/online")
        b.ok("one of its processors is off", said.startswith("0-1"), said)
        # Input that nobody has read yet: typed while the shell there sleeps, and read after the cut by both.
        run.sh.console_attach("web"); run.sh.io.sendall(b"sleep 12; read -r x; echo $x > /run/typed\nkept across the cut\n"); time.sleep(0.5); run.sh.console_detach()
        said, took = run.ends("vm clone web web2")
        b.say(f"  {took:.1f} s: {said}")
        if not b.ok("web is cloned", "it runs" in said):
            return
        run.g.names.append("web2")
        time.sleep(12)
        got = [run.g.at(n, "cat /run/typed") for n in ("web", "web2")]
        b.ok("what was typed and not read is there in both", got == ["kept across the cut"] * 2, got)
        got = [run.g.at(n, "echo 1 > /sys/devices/system/cpu/cpu2/online; sleep 0.5; cat /sys/devices/system/cpu/online; taskset -c 2 hostname 2>&1") for n in ("web", "web2")]
        b.ok("the processor that was off comes back in each", all(g.startswith("0-2") for g in got), got)
        both(run, "web", "web2")
        away(run)
        run.g.at("web", RESETS)
        came = 0
        for n in range(24):
            if n >= a_few(b, 6) and came: break
            said, took = run.ends("vm clone web web2")
            b.say(f"  while its card's driver goes and comes, {n + 1}: {took:.1f} s: {said.splitlines()[-3:]}")
            c = run.counts("web"); b.ok("web goes on, and lost nothing", c[1] == 0, c)
            # The clone has a card at that moment, or its helper finds none and says so.
            if "it runs" in said:
                came += 1; run.g.names.append("web2"); c = run.counts("web2"); b.ok("so does the clone", c[1] == 0 and c[0] > 1, c)
            else:
                b.ok("the clone is stopped, as it has no card to be somebody with", "clone network activation failed, child stopped" in said, said)
            away(run)
        b.ok("there was a clone that came up while the driver did that", came > 0, came)
        said = run.g.at("web", "kill $(cat /run/resets) && sleep 0.5; kill -0 $(cat /run/resets) 2> /dev/null || echo over"); b.ok("the driver is left alone", said == "over", said)
        run.g.at("web", "for d in /sys/bus/virtio/devices/*; do echo ${d##*/} > /sys/bus/virtio/drivers/virtio_net/bind; done 2> /dev/null; sleep 5")
        said, took = run.ends("vm clone web web2"); b.ok("and once the driver stays, web is cloned", "it runs" in said, f"{took:.1f} s: {said}")
        if "it runs" in said:
            run.g.names.append("web2"); both(run, "web", "web2")


def unplugged(b):
    with b.runs("unplugged") as run:
        run.ask("stor format")
        run.makes("web"); said = run.ask("net unplug web"); b.ok("web's port is unplugged", not said, said)
        run.works("web"); time.sleep(3)
        said, took = run.ends("vm clone web web2")
        if not b.ok("web is cloned", "it runs" in said, f"{took:.1f} s: {said}"):
            return
        run.g.names.append("web2")
        listed = run.ask("vm list"); b.ok("both run, and both are unplugged", listed.count("running") == 2 and listed.count("unplugged") == 2, listed)
        links = [run.g.at(n, "cat $(ls -d /sys/class/net/e* | head -1)/carrier 2>&1") for n in ("web", "web2")]
        b.ok("neither card has a link", all(l != "1" for l in links), links)
        a, c = run.who("web"), run.who("web2")
        b.ok("the clone has a card and a machine ID of its own, and no address of the other's", a["mac"] != c["mac"] and a["machine"] != c["machine"]
             and not {x for x in a["address"].split(",") if x[:1].isdigit()} & set(c["address"].split(",")), (a, c))
        one, two = run.counts("web"), run.counts("web2")
        b.ok("both count on, and lost no number", one[1] == two[1] == 0 and one[0] > 0 and two[0] > 0 and max(one[2], two[2]) < 2500, (one, two))
        # A port is changed while its machine is stopped.
        for n in ("web", "web2"):
            run.ask(f"vm stop {n}"); said = run.ask(f"net private {n}"); run.ask(f"vm start {n}", timeout=60); run.g.login(n); b.ok(f"{n} gets its port", not said, said)
        a, c = run.who("web"), run.who("web2")
        b.ok("each has addresses of its own then", a["address"][:1].isdigit() and c["address"][:1].isdigit() and not set(a["address"].split(",")) & set(c["address"].split(",")), (a, c))
        outwards(run, ["web", "web2"])


def drive_file(b, name, mib=2048):
    """A drive with no inventory on it yet, in a file that stays when QEMU ends."""
    file = f"{b.out}/{name}.raw"
    subprocess.run([sys.executable, f"{b.tree}/tools/volumes.py", "make", file, str(mib)], check=True, stdout=subprocess.DEVNULL)
    return file


def drive(b):
    file = drive_file(b, "drive")
    with b.runs("drive", disk=file, usb=True) as run:
        run.ask("stor format"); run.makes("web", mib=1536); run.works("web")   # so much memory that the copy can be hit
        def pull(after):
            """A command that is under way when the drive goes has 30 s (`LATE` in rv_usb), and until then the shell gives no echo."""
            run.qmp("device_del", id="stick"); time.sleep(after); start = time.monotonic(); run.begins("vm job", 45)
            if (took := time.monotonic() - start) > 5: b.say(f"  the shell stood still for {after + took:.0f} s: a command of the drive's was under way")
        back = lambda: run.qmp("device_add", driver="usb-storage", bus="xhci.0", drive="stick", id="stick")
        def blocks(what, early):
            """Pulls the drive out: `early`, while the machine is asked, so that the job is blocked before anything is published; or while the memory
            is copied, which needs no drive, so that it is blocked at the publication. In both the machine stands still by then."""
            if early:
                # Nobody gets to the console of a machine that a job is about, so it wakes its helper by itself.
                run.g.at("web", f"pkill -STOP -f 'perl {HELPER}'; (sleep 3; pkill -CONT -f 'perl {HELPER}') > /dev/null 2>&1 &"); run.begins("vm clone web web2"); time.sleep(0.7); pull(6)
                said = run.ask("vm job"); return b.ok(what, re.search(r"blocked while (?!undoing|publishing|reserving|giving)", said) is not None, said)
            for n in range(6):
                run.begins("vm clone web web2")
                end = time.monotonic() + 30
                while "copying" not in (said := run.ask("vm job")) and "no job" not in said and time.monotonic() < end: pass
                pull(4)
                said = run.ask("vm job")
                if "blocked" in said: return b.ok(what, True)
                # It was over before. A drive that went without a job is only taken again when that is asked for.
                back(); time.sleep(4); run.over(); run.ask("stor recover"); away(run)
            return b.ok(what, False, said)
        def returns():
            back(); said = run.over(40); b.ok("the drive is back: the job is over", "no job" in said, said); time.sleep(1)
        def cut_off():
            said = run.ask("vm stop web"); b.ok("its power can be cut, and what that means is said", said.splitlines() == ["stopped, as if its power went: it does not go on from where it was held",
                "inventory and image outcome unknown until original medium returns", "the job is over: once that drive is back, type stor recover"], said)
            at = run.ask("vm job"); b.ok("the job is over at once, without the drive", "no job" in at, at)
            listed = run.ask("vm list"); b.ok("the machine is stopped, and no clone runs", "running" not in listed and "web: stopped" in listed, listed)
            # Whether the drive has the clone is not known, so its row stays in the list. Nothing starts from it before the drive has said so.
            for n in ("web", "web2"):
                said = run.ask(f"vm start {n}"); b.ok(f"{n} is not started before that drive has said what is there", "started vm" not in said and "inventory unavailable" in said, said)
            said = run.ask("system report"); b.ok("the shell takes other commands", "machines:" in said, said[-200:])
            said = run.ask("vm create other 256 1 0"); b.ok("but nothing is kept anywhere until that drive is there", "created" not in said and "job busy" not in said, said)
            back(); time.sleep(4); said = run.ask("stor recover", timeout=60); b.ok("the drive is back: `stor recover` settles it", "recovered" in said or "nothing to recover" in said, said)
            said = run.ask("stor recover", timeout=60); b.ok("and has nothing to do a second time", "nothing to recover" in said, said)
            for _ in range(5):
                time.sleep(1); listed, kept = run.ask("vm list"), run.ask("stor list")
                if "running" in listed: break
            b.ok("the machine whose power was cut stays off, and no clone runs", "running" not in listed, listed)
            return listed, kept
        def starts(*names):
            for n in names:
                run.ask(f"vm start {n}", timeout=60); run.g.login(n)
                said = run.g.at(n, LOOK); b.ok(f"{n} starts, and its disk is as after a loss of power", KEPT.match(said) is not None, said)
        if blocks("the drive is pulled out before the disk is copied: the job is blocked", True):
            listed = run.ask("vm list"); b.ok("and the clone does not run", listed.count("running") == 1, listed)
            for line, word in (("vm stop web now", "job busy"), ("vm create other 256 1 0", "job busy"), ("stor recover", "the job's drive is looked for now")):
                said = run.ask(line); b.ok(f"while it is blocked: {line}", word in said, said)
            at = run.ask("vm job"); b.ok("and it is blocked still, and says what can be done", "blocked" in at and "vm stop cuts its machine's power" in at, at)
            returns(); as_before(run, "the drive was away before the publication")
        if blocks("the drive is pulled out while the memory is copied: the job is blocked", False):
            listed = run.ask("vm list"); b.ok("and the clone does not run", listed.count("running") == 1, listed)
            returns(); listed, kept = run.ask("vm list"), run.ask("stor list")
            if b.ok("the publication is done then, and the clone runs", listed.count("running") == 2 and "web2" in kept and "recover" not in kept, (listed, kept)):
                run.g.names.append("web2"); a, c = run.who("web"), run.who("web2")
                b.ok("each is who it is", a["mac"] != c["mac"] and a["address"] != c["address"], (a, c))
                a, c = run.counts("web"), run.counts("web2"); b.ok("both go on, and lost no number", a[1] == c[1] == 0 and a[0] > 0 and c[0] > 0, (a, c))
            away(run)
        if blocks("once more, before the disk is copied, for the machine's power", True):
            listed, kept = cut_off(); b.ok("there is nothing of the clone", "web2" not in listed + kept and "recover" not in kept, (listed, kept))
            starts("web"); run.works("web")
        if blocks("and while the memory is copied", False):
            listed, kept = cut_off(); made = "web2" in listed
            b.ok("there is all of the clone or nothing", made == ("web2" in kept) and "recover" not in kept, (listed, kept))
            starts("web", *["web2"] * made); run.g.names += ["web2"] * made; away(run)
            run.works("web"); said, took = run.ends("vm clone web web2"); b.ok("web can be cloned after all that", "it runs" in said, f"{took:.1f} s: {said}")
    if not b.wrong: os.unlink(file)


def drive_has(file):
    """The generation of the drive's inventory, and what it has pending, as inventory.py reads it."""
    sys.path.insert(0, HERE)
    import inventory, volumes
    it = inventory.Inventory(volumes.Area(file)); return it.generation, it.graph.pending and it.graph.pending["kind"]


def killed(b):
    """QEMU ends in the middle of a clone. It stands still first, so that what the phase was is known, and that the drive got nothing after it."""
    file = drive_file(b, "killed"); seen, ended = {}, {}
    with b.runs("killed", disk=file, usb=b.a.usb) as run:
        run.ask("stor format"); run.makes("web"); run.works("web"); time.sleep(2)
    # Each round boots from what the round before left, looks at it, and ends in a clone: in each phase, and at more moments of the two that last.
    moments = [(p, 0) for p in BEFORE + AFTER] + [(5, 0.1), (5, 0.3), (10, 0.5), (4, 0), (5, 0.2), (10, 1.0), (6, 0), (5, 0.4), (9, 0), (3, 0), (1, 0.3)]
    moments = [moments[n % len(moments)] for n in range(b.a.rounds)] + [(0, 0)]              # and once right behind it
    at, what = 0, "at rest"; base, _ = drive_has(file)
    for n in range(len(moments) + 1):
        with b.runs(f"killed-{n}", disk=file, usb=b.a.usb) as run:
            # Two publications make a clone: the one that says what is being made, and the one that has it. `stor recover` needs two for the first, and none for the second.
            generation, open_ = drive_has(file); new = generation - base
            if n: b.ok(f"{what}: publication {new} of a clone has what it is to have pending", (new, open_) in ((0, None), (1, "BUILD"), (2, None)), (new, open_))
            # What is pending is only said when it is asked, or when it is in the way.
            said = run.ask("stor recover", timeout=60); pending = "nothing to recover" not in said
            if pending: b.ok(f"{what}: `stor recover` ends what was begun", said.splitlines()[-1] == "recovered", said)
            said = run.ask("stor recover", timeout=60); b.ok(f"{what}: and has nothing to do a second time", "nothing to recover" in said, said)
            listed, kept = run.ask("vm list"), run.ask("stor list")
            made = "web2" in listed
            if n: b.ok(f"{what}: the clone is there from its second publication on, and what was recovered is {2 * (new == 1)} generations later", made == (new == 2) and pending == (new == 1) and drive_has(file)[0] == generation + 2 * (new == 1), (new, made, generation, drive_has(file)))
            word = "taken back" if pending else "made" if made else "nothing"
            if n and inside_: seen[word] = seen.get(word, 0) + 1        # not the one right behind the job
            b.ok(f"{what}: all of the clone is there, or nothing ({word})", made == ("web2" in kept) and "running" not in listed and "recover" not in kept, (listed, kept))
            if n: b.ok(f"{what}: which of them is what the phase says", made if at in (9, 10, 0) else at == 6 or not made, (at, word))
            names = ["web"] + ["web2"] * made
            for m in names:
                run.ask(f"vm start {m}", timeout=60); run.g.login(m)
                said = run.g.at(m, LOOK); b.ok(f"{what}: {m} starts, and its disk is as after a loss of power", KEPT.match(said) is not None, said)
            if made:
                a, c = run.who("web"), run.who("web2")
                b.ok(f"{what}: each is who it is", a["mac"] != c["mac"] and a["address"] != c["address"], (a, c))
                run.g.names.append("web2"); away(run)
            if n < len(moments):
                run.works("web"); want, more = moments[n]
                for tried in range(10):
                    base, _ = drive_has(file)
                    run.sh._sync_stale_prompt(); run.sh._typed = ""; run.sh.io.sendall(b"vm clone web web2\r")
                    at = run.catches(want, BEFORE + AFTER, more * (0.5 + 0.5 * b.a.mib / 512))
                    # The phases that last less than a millisecond are tried for again.
                    if at == want or want == 0 or more and at or tried == 9: break
                    run.qmp("cont"); run.over(); run.answers(); "web2" in run.ask("vm list") and away(run)
                ended[at] = ended.get(at, 0) + 1; inside_ = at > 0; what = f"{n + 1}, ended in phase {at}"
    b.say(f"  {len(moments)} times, in phases {dict(sorted(ended.items()))}: {seen}")
    inside = sum(k for at, k in ended.items() if at > 0); b.ok(f"QEMU ended {b.a.rounds} times while the job was there, or more", inside >= b.a.rounds, ended)
    if b.a.rounds >= len(BEFORE + AFTER): b.ok("QEMU ended in each phase of a clone", set(BEFORE + AFTER) <= set(ended), ended)
    b.ok("there was one that was taken back, and one that was made", seen.get("taken back", 0) > 0 and seen.get("made", 0) > 0, seen)
    if not b.wrong: os.unlink(file)


def old(b):
    """A tree whose diskless machines start from another initrd, one without the helper."""
    tree = f"{b.out}/old-tree"; os.makedirs(f"{tree}/images/shell"); os.symlink(f"{b.tree}/build", f"{tree}/build")
    for f in ("vmlinuz", "initrd-disk"): os.symlink(f"{b.tree}/images/shell/{f}", f"{tree}/images/shell/{f}")
    os.symlink(os.path.realpath(b.a.old_initrd), f"{tree}/images/shell/initrd")
    was, b.demo.REPO = b.demo.REPO, tree
    try:
        with b.runs("old") as run:
            run.ask("stor format"); run.makes("bare", mib=256, vcpus=1, disk=0)
            said = run.g.at("bare", f"ls {HELPER} 2>&1; cut -d. -f1 /proc/uptime"); b.ok("its initrd has no helper", "No such file" in said, said)
            up = int(said.split()[-1])
            said, took = run.ends("vm clone bare bare2")
            b.ok("refused, and said why", "network identity handoff unavailable" in said and took < 12, f"{took:.1f} s: {said}")
            listed = run.ask("vm list"); b.ok("there is nothing of the clone", "bare2" not in listed and listed.count("running") == 1, listed)
            now = int(run.g.at("bare", "cut -d. -f1 /proc/uptime")); b.ok("the machine goes on", now > up, (up, now))
            outwards(run, ["bare"])
    finally:
        b.demo.REPO = was


PARTS = {"private": private, "access": access, "trunk": trunk, "bridge": bridge, "cold": cold, "fail": fail, "taken": taken, "phases": phases, "flood": flood, "numbers": numbers, "odd": odd, "unplugged": unplugged, "drive": drive, "killed": killed, "old": old}


def main():
    a = argparse.ArgumentParser(); a.add_argument("out"); a.add_argument("--tree", default=os.path.dirname(HERE)); a.add_argument("--part", action="append", choices=list(PARTS))
    a.add_argument("--vcpus", type=int, default=2); a.add_argument("--smp", type=int, default=4); a.add_argument("--mib", type=int, default=512); a.add_argument("--old-initrd"); a.add_argument("--usb", action="store_true", help="the drive of `killed` is a USB stick"); a.add_argument("--rounds", type=int, default=20); a.add_argument("--short", action="store_true", help="fewer rounds")
    a = a.parse_args()
    if "old" in (a.part or ()) and not a.old_initrd: sys.exit("vm-clone.py: --part old needs --old-initrd FILE")
    a.out, a.tree = os.path.realpath(a.out), os.path.realpath(a.tree)
    os.makedirs(a.out)
    b = Bench(a)
    for part in a.part or [p for p in PARTS if p != "old" or a.old_initrd]:
        b.say(f"{part}: {a.vcpus} virtual processors, {a.smp - 1} real ones for machines, {a.mib} MiB, load {os.getloadavg()[0]:.1f}")
        try:
            PARTS[part](b)
        except Exception as e:
            b.ok(f"{part} ran to its end", False, f"{type(e).__name__}: {str(e)[-1500:]}"); traceback.print_exc(file=b.text)
    b.say(f"{b.right} right, {b.wrong} wrong")
    return b.wrong != 0


if __name__ == "__main__":
    sys.exit(main())
