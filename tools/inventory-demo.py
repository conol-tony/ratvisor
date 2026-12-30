#!/usr/bin/env python3
"""Shows in QEMU/KVM what ratvisor's shell does with an inventory on a drive, and what a loss of power leaves of it. It is what
`tools/inventory.py demo RUN_DIR [--usb] [PART...]` runs. Needs tools/build.sh and tools/fetch-guest.sh, and no root.

The drive is a scratch file, and QEMU logs each write and flush that comes to it (blklogwrites). So no moment has to be hit: **each** prefix of
the log is a drive whose power went there, and tools/inventory.py, which shares no code with ratvisor, reads every one. Between two flushes a
drive may keep any of the writes, so mixes of those are read too. ratvisor itself is started on some.

  replay    machines, switches, ports and forwards are the same after `system reboot`, and after QEMU was killed
  cuts      each cut of what `replay` typed: the inventory of before or after a change, never a mix, and no volume of it is missing
  recover   cuts in the middle of a cold clone and of a deletion: ratvisor says so, changes nothing else, and `stor recover` ends it
  upgrade   an area of 0.1: `stor upgrade` writes sectors 1 and 0 and nothing else; each cut is a good area of either; it can be done again
  damage    header, selector or bank damaged: nothing is used and nothing is written; nor is what somebody else has there, without `anyway`
  late      with --usb: a disk that was not there at the start is left alone; one that is pulled out and put back is as it was; another one in its
            place, with an inventory of its own, is not used
  clone     cold clones of machines that run, without a disk and with one: nothing of the source changes, and each clone starts, runs and is kept
  bare      cold clones of a machine without a disk where nothing is kept: the drive is not formatted, or there is none. Each has its own card and
            the other's port, no disk and no forward, and starts
  limits    64 machines, 128 volumes and 64 forwards, and one more of each, which is refused; all are there after QEMU was killed
  last      the last generations and the last IDs: what does not fit any more is refused before anything is written, and nothing is ever left pending
            that could not be ended: also not by a clone that is taken back since the drive went away, or that a loss of power cut
  stall     how long each change took

RUN_DIR gets demo.txt and each run's console. The exit status is 0 if all is as it should be. SEED may name the mixes (1)."""
import hashlib, importlib.util, os, random, re, shutil, struct, subprocess, sys, tempfile, time
from contextlib import contextmanager

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import inventory, volumes


def module(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), f"{HERE}/{name}.py")
    it = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(it)
    return it


demo, uplink = module("shell-demo"), module("net-uplink")
AGAIN = "stor recover"
PLACED = re.compile(r"memory (at MiB \d+|not placed)")    # where a machine's memory is, is kept nowhere
CHANGES = ("stor format", "vm create web 256 1 64", "vm create db 256 1 0", "net switch lan", "net plug web lan 10", "net forward 2201 db 22",
           "stor create data 64", "stor attach data db", "vm clone web web2 cold", "vm delete web2", "stor detach db", "stor delete data",
           "stor create more 32", "net unforward 2201", "net forward 2202 db 80")


class Run:
    def __init__(self, out, usb):
        self.out, self.usb, self.wrong, self.right, self.times = out, usb, 0, 0, []
        self.text = open(f"{out}/demo.txt", "w")

    def say(self, line):
        print(line, flush=True)
        print(line, file=self.text, flush=True)

    def ok(self, what, good, note=""):
        self.right, self.wrong = self.right + bool(good), self.wrong + (not good)
        self.say(f"  [{'ok' if good else 'WRONG'}] {what}" + ("" if good else f": {note}"))
        return good

    @contextmanager
    def started(self, name, disk, log=None, plugged=True):
        """ratvisor's shell with that file as its drive, which it writes, or without one. At the end QEMU is killed."""
        tmp = tempfile.mkdtemp(prefix="qmp-", dir=self.out)
        nodes = ["-blockdev", f"driver=file,filename={disk},node-name=file"] if disk else []
        if isinstance(disk, uplink.Drive):
            nodes = ["-blockdev", f"driver=nbd,server.type=unix,server.path={disk.at},node-name=file"]
        node = "file"
        if log:
            open(log, "wb").close()
            nodes += ["-blockdev", f"driver=file,filename={log},node-name=log",
                      "-blockdev", "driver=blklogwrites,node-name=logged,file=file,log=log,log-sector-size=512"]
            node = "logged"
        nodes += ["-qmp", f"unix:{tmp}/qmp,server=on,wait=off"]
        if not disk:
            pass
        elif self.usb:
            nodes += ["-device", "qemu-xhci,id=xhci"] + (["-device", f"usb-storage,bus=xhci.0,drive={node},id=stick"] if plugged else [])
        else:
            nodes += ["-device", f"nvme,drive={node},serial=scratch"]
        try:
            with demo.launch_shell(f"{self.out}/{name}", disk_mib=0, nic=False, smp=4, mem=6144, extra_qemu_args=nodes, qemu_timeout=280) as (sh, hello):
                sh.qmp, sh.hello = uplink.Qmp(f"{tmp}/qmp"), hello
                self.say(f"== {name}")
                def ask(line, timeout=90):
                    said, took = sh.ask(line, timeout=timeout)
                    self.say(f"ratvisor> {line}    ({took * 1000:.0f} ms)\n{said}")
                    self.times.append((took, line))
                    return said
                sh.asked = ask
                yield sh
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def entries(log):
    """What came to the drive, in order: (first sector, bytes), or None for a flush."""
    raw = open(log, "rb").read()
    magic, version, count, size = struct.unpack_from("<QQQI", raw)
    if magic != 0x6A736677736872 or version != 1:
        raise SystemExit("inventory-demo.py: that is no log of QEMU's")
    at, found = size, []
    for _ in range(count):
        sector, sectors, flags, _ = struct.unpack_from("<QQQQ", raw, at)
        at += size
        data = b""
        if sectors and not flags & 4:
            data = raw[at:at + sectors * size]
            at += sectors * size
        elif sectors:
            data = bytes(sectors * size)
        if flags & 1 and data == b"" or flags & 3 == 1:
            found.append(None)
        if data:
            found.append((sector, data))
        if flags & 2:
            found.append(None)
    return found


def write(file, entry):
    os.pwrite(file, entry[1], entry[0] * 512)


class Noted(volumes.Area):
    """An area that notes which sectors of the drive were read: what is written elsewhere cannot change what was found."""

    def __init__(self, name):
        super().__init__(name)
        self.noted = set(range(self.start))             # the partition table, too

    def read(self, sector, count):
        self.noted.update(range(self.start + sector, self.start + sector + count))
        return super().read(sector, count)


def read(disk, area=None):
    """(generation, all that the inventory says), or what is wrong with it."""
    try:
        it = inventory.Inventory(area or volumes.Area(disk))
    except inventory.Damaged as why:
        return None, str(why)
    g = it.graph
    if not g:
        return 0, ("nothing", None)
    # The volumes' own records may be ahead of the inventory only where a pending operation says so; the reader checks that.
    says = repr((sorted(g.machines.items()), sorted(g.switches.items()), sorted(g.bindings.items()), g.counts))
    return it.generation, (says, g.pending and g.pending["kind"])


def is_new(area):
    return area.read(0, 1)[:8] == inventory.HEADER


def every_cut(run, base, log, disk, what, old_good=None):
    """Reads each prefix of the log, and mixes of what was written since the last flush. Gives the prefixes with a pending operation."""
    all_, chance = entries(log), random.Random(int(os.environ.get("SEED", "1")))
    shutil.copyfile(base, disk)
    file, mixed = os.open(disk, os.O_RDWR), f"{disk}.mix"
    seen, pending, bad, cuts, mixes, last, open_ = {}, {}, [], 0, 0, -1, []

    def judge(name, where, order):
        nonlocal last
        area = Noted(name)
        if order:
            looked.clear()
        if not is_new(area):
            if old_good and not old_good(name):
                bad.append(f"{where}: neither an area of 0.1 nor of 0.2")
            elif last >= 0 and order:
                bad.append(f"{where}: no inventory any more")
            return
        generation, says = read(name, area)
        if order:
            looked.update(area.noted)
        if generation is None:
            bad.append(f"{where}: {says}")
        elif order:
            if generation < last or seen.setdefault(generation, says) != says:
                bad.append(f"{where}: generation {generation} is not what it was, or comes after {last}")
            if says[1] and generation != last:
                pending.setdefault(says[1], []).append((where, generation))
            last = generation
        else:
            mix.append((generation, says, where))

    mix, looked = [], set()
    try:
        judge(disk, 0, True)
        for i, entry in enumerate(all_, 1):
            if entry is None:
                # What a drive may have kept of the writes since the flush before: any of them.
                if len(open_) > 1:
                    for _ in range(3):
                        subprocess.run(["cp", "--reflink=auto", "--sparse=always", f"{disk}.flushed", mixed], check=True)
                        kept = [e for e in open_ if chance.random() < 0.5]
                        with open(mixed, "r+b") as other:
                            for e in kept:
                                write(other.fileno(), e)
                        judge(mixed, f"a mix before {i}", False)
                        mixes += 1
                open_ = []
                continue
            if not open_:
                subprocess.run(["cp", "--reflink=auto", "--sparse=always", disk, f"{disk}.flushed"], check=True)
            open_.append(entry)
            write(file, entry)
            if not looked or any(entry[0] + n in looked for n in range(len(entry[1]) // 512)):
                judge(disk, i, True)
            cuts += 1
        for generation, says, where in mix:
            if seen.get(generation) != says:
                bad.append(f"{where}: generation {generation} is a mix")
    finally:
        os.close(file)
        for name in (mixed, f"{disk}.flushed"):
            if os.path.exists(name):
                os.unlink(name)
    run.ok(f"{what}: each of {cuts} cuts and {mixes} mixes is the inventory of before or of after a change ({len(seen)} generations)", not bad and cuts, bad[:6])
    return all_, pending


def at(base, all_, i, disk):
    """The drive as it was after the first `i` of the log."""
    subprocess.run(["cp", "--reflink=auto", "--sparse=always", base, disk], check=True)
    with open(disk, "r+b") as file:
        for entry in all_[:i]:
            if entry:
                write(file.fileno(), entry)


def aged(base, disk, generation, next_id=None):
    """`disk` gets what `base` has, but as that generation of the inventory, and with that ID as the next."""
    shutil.copyfile(base, disk)
    it = inventory.Inventory(volumes.Area(base))
    first, bank = volumes.Area(base).start, bytearray(volumes.Area(base).read(inventory.bank_start(it.generation), inventory.BANK))
    struct.pack_into("<Q", bank, 24, generation)
    if next_id:
        struct.pack_into("<Q", bank, 32, next_id)
    with open(disk, "r+b") as file:
        file.seek((first + inventory.bank_start(generation)) * 512)
        file.write(bank)
        file.seek((first + 1) * 512)
        file.write(inventory.sealed({0: inventory.SELECTOR, 1: 1, 2: it.area, 3: generation, 4: 2 - generation % 2, 5: inventory.BANK, 6: inventory.crc(bank), 8: it.chunks}))


def digest(disk):
    return hashlib.sha256(open(disk, "rb").read()).hexdigest()


def state(sh):
    return [sh.asked(line) for line in ("vm list", "stor list", "net switches", "net list")]


def tool(name, *args):
    return subprocess.run([sys.executable, f"{HERE}/{name}.py", *args], capture_output=True, text=True)


def main(args):
    usb = "--usb" in args
    args = [a for a in args if a != "--usb"]
    parts = ("replay", "cuts", "recover", "upgrade", "damage", "late", "clone", "bare", "limits", "last", "stall")
    if not args or set(args[1:]) - set(parts):
        sys.exit(__doc__)
    out, want = os.path.realpath(args[0]), set(args[1:] or parts)
    os.makedirs(out)
    run = Run(out, usb)
    base, disk, log, after = (f"{out}/{n}.raw" for n in ("base", "disk", "log", "cut"))
    tool("volumes", "make", base, "96").check_returncode()
    all_, pending = [], {}

    if want & {"replay", "cuts", "recover", "damage", "stall"}:
        shutil.copyfile(base, disk)
        with run.started("typed", disk, log) as sh:
            for line in CHANGES:
                said = sh.asked(line)
                run.ok(f"{line}: done, and kept", "volatile" not in said and not re.search(r"\bnot (done|made|cloned|created)\b|refused|unknown|usage", said), said)
            took = list(run.times)
            before = state(sh)
            if "replay" in want:
                sh.send_keys("system reboot")          # QEMU ends then, and is started again
                sh.io.sendall(b"\r")
        if "stall" in want:
            for seconds, line in sorted(took, reverse=True)[:5]:
                run.say(f"  {seconds * 1000:.0f} ms: {line}")
            run.ok("no change took 5 s", max(t for t, _ in took) < 5, took)
        if "replay" in want:
            with run.started("rebooted", disk) as sh:
                run.ok("after `system reboot` all of it is there", state(sh) == before, before)
            with run.started("killed", disk) as sh:
                run.ok("and after QEMU was killed", state(sh) == before, before)
    if want & {"cuts", "recover"}:
        all_, pending = every_cut(run, base, log, after, "what was typed")
        run.ok("a cold clone and a deletion are among them", {"BUILD", "CLEAN"} <= set(pending), pending)
    if "recover" in want:
        for kind, where in sorted(pending.items()):
            # The first time that it is pending, and a write later than that.
            for i in sorted({where[0][0], where[-1][0] + 1}):
                at(base, all_, i, after)
                was = read(after)
                with run.started(f"{kind.lower()}-{i}", after) as sh:
                    said = sh.asked("vm create other 256 1 0")
                    run.ok(f"{kind} cut after {i} writes and flushes: another change has to wait", AGAIN in said, said)
                    run.ok("nothing was done by itself", read(after) == was, read(after))
                    if "'name': 'db'" in was[1][0]:        # else there is no other machine yet
                        said = sh.asked("vm start db")
                        run.ok("a machine that it is not about starts", "started vm db" in said, said)
                        sh.asked("vm stop db")
                    first, one = sh.asked(AGAIN), read(after)
                    run.ok("`stor recover` ends it", one[0] is not None and one[1][1] is None and one[0] > was[0], (first, one))
                    second = sh.asked(AGAIN)
                    run.ok("and once more changes nothing", read(after) == one, second)
                    said = sh.asked("vm create other 256 1 0")
                    run.ok("then changes are taken again", "created" in said, said)
    if "damage" in want:
        area = volumes.Area(disk)
        first = area.start
        _, start, _ = inventory.read_selector(area.read(1, 1), *inventory.read_header(area.read(0, 1)))
        for what, sector in (("header", 0), ("selector", 1), ("bank", start + 1)):
            shutil.copyfile(disk, after)
            with open(after, "r+b") as file:
                file.seek((first + sector) * 512 + 20)
                byte = file.read(1)
                file.seek(-1, 1)
                file.write(bytes([byte[0] ^ 0x10]))
            was = digest(after)
            with run.started(f"damaged-{what}", after) as sh:
                said = [sh.asked(line) for line in ("stor list", "vm list", "vm create other 256 1 0", "stor read 0 0", "stor recover", "stor format")]
                run.ok(f"{what} damaged: none of its machines is there", "web" not in said[1], said[1])
                run.ok("nothing is made, and no volume is read", "created" not in said[2] and "web" not in said[0] and "00 00" not in said[3], said)
            run.ok("and nothing is written", digest(after) == was)
        # Somebody else's data, not at the very start: only `anyway` may write over it.
        shutil.copyfile(base, after)
        with open(after, "r+b") as file:
            file.seek((volumes.Area(base).start + 100) * 512)
            file.write(b"somebody's letters")
        was = digest(after)
        with run.started("foreign", after) as sh:
            said = [sh.asked(line) for line in ("stor format", "stor format any", "stor recover")]
            run.ok("a partition with something on it is not formatted without `anyway`, nor with another word", digest(after) == was and "not empty" in said[0], said)
            said = sh.asked("stor format anyway")
            run.ok("and with it, it is", "free for what" in said and read(after)[0] == 0, (said, read(after)))
    if "clone" in want:
        def runs(sh, vm):
            """It starts, and Linux in it comes to its login, or without one (a volume without a system) to the shell of its initrd."""
            said = sh.asked(f"vm start {vm}")
            sh.console_attach(vm)
            try:
                heard = sh.until(r"login: |\(initramfs\)|~ # |Kernel panic", 90)
            except demo.ShellTimeout as why:
                heard = str(why)
            sh.console_detach()
            return run.ok(f"{vm} starts, and Linux runs in it", "started vm" in said and re.search(r"Linux version|login: |initramfs|~ # ", heard) and "panic" not in heard, (said, heard[-600:]))

        def of(name):
            it = inventory.Inventory(volumes.Area(disk)).graph
            row = next(m for m in it.machines.values() if m["name"] == name)
            return row, repr(sorted(it.machines.items()))
        shutil.copyfile(base, disk)
        with run.started("clone", disk) as sh:
            for line in ("stor format", "net switch lan", "vm create box 512 1 0", "net plug box lan 10", "vm create disky 512 1 32", "stor write disky 7 source has this"):
                sh.asked(line)
            runs(sh, "box")
            was = of("box")[0]
            for source, new in (("box", "twin"), ("disky", "copy")):
                said = sh.asked(f"vm clone {source} {new} cold")
                run.ok(f"a cold clone of {source}: a job, and then made", "has begun" in said and f"created vm" in said and new in said, said)
            listed = sh.asked("vm list")
            run.ok("the source still runs, and the clones are stopped", re.search(r"box: running", listed) and re.search(r"twin: stopped", listed) and re.search(r"copy: stopped", listed), listed)
            run.ok("the source's row is what it was", of("box")[0] == was, (was, of("box")[0]))
            run.ok("the copy of the volume has what the source had", "source has this" in sh.asked("stor read copy 7"))
            sh.asked("stor write copy 7 other")
            run.ok("and is its own", "source has this" in sh.asked("stor read disky 7"))
            runs(sh, "twin")
            listed = sh.asked("vm list")
            run.ok("source and clone run beside each other", re.search(r"box: running", listed) and re.search(r"twin: running", listed), listed)
            for vm in ("twin", "box"):
                sh.asked(f"vm stop {vm}")
            before = PLACED.sub("", repr(state(sh)))
        with run.started("cloned", disk) as sh:
            run.ok("after QEMU was killed they are there", PLACED.sub("", repr(state(sh))) == before, before)
            runs(sh, "twin")
    if "bare" in want:
        for what, there in (("an unformatted drive", True), ("no drive", False)):
            shutil.copyfile(base, disk)
            was = digest(disk)
            with run.started("bare-" + ("unformatted" if there else "none"), disk if there else None) as sh:
                for line in ("net switch lan", "net gateway lan 10 10.40.10.1/24 nat", "vm create box 512 1 0", "net plug box lan 10", "net forward 2201 box 22"):
                    sh.asked(line)
                g = uplink.Guests(sh, ["box", "twin"], run.say)
                sh.asked("vm start box", timeout=60)
                before = sh.asked("net list")
                said = sh.asked("vm clone box twin cold")
                run.ok(f"{what}: a cold clone of a machine without a disk that runs", "created vm 1 twin" in said, said)
                listed = sh.asked("vm list")
                one, other = (re.search(rf"^vm \d+ {name}: (.*(?:\n  .*)*)", listed, re.M) for name in ("box", "twin"))
                run.ok(f"{what}: it is stopped, as large, and at the same port", one and other and "running, 512 MiB, 1 vcpus" in one[1] and "stopped, 512 MiB, 1 vcpus" in other[1]
                       and [x[1].count("its port is lan access 10") for x in (one, other)] == [1, 1], listed)
                run.ok(f"{what}: it has no disk", other and "disk" not in other[1], listed)
                run.ok(f"{what}: nothing from outside leads to it, and what led to the other still does", sh.asked("net list") == before and "2201" in before, before)
                run.ok(f"{what}: a name that is there is not taken again", "already exists" in sh.asked("vm clone box twin cold"))
                sh.asked("vm start twin", timeout=60)
                for vm in ("box", "twin"):
                    g.login(vm)
                card = {vm: g.at(vm, "cat /sys/class/net/eth0/address") for vm in ("box", "twin")}
                run.ok(f"{what}: each has its own card", all(card[vm] == g.mac[vm].hex(":") for vm in card) and len(set(card.values())) == 2, card)
                run.ok(f"{what}: Linux in it sees no disk either", g.at("twin", "ls /sys/block | grep -c '^[vsn][dv]'") == "0", g.at("twin", "ls /sys/block"))
                g.listen("box", 100)
                uplink.warm(g, ("box", "twin"))
                g.sends("twin", g.mac["box"], None, 700, 1)
                got = g.heard("box")
                run.ok(f"{what}: and they are in one VLAN", uplink.noted(g.mac["box"], g.mac["twin"], None, 700, 1) in got, got)
            run.ok(f"{what}: nothing is written", digest(disk) == was)
    if "limits" in want:
        shutil.copyfile(base, disk)
        with run.started("limits", disk) as sh:
            sh.asked("stor format")
            for what, most, line, fits in (("machines", 64, "vm create m{0} 256 1 0", "created"), ("volumes", 128, "stor create v{0} 1", "created"), ("forwards", 64, "net forward {1} m0 {1}", None)):
                bad = []
                for i in range(most):
                    said = sh.asked(line.format(i, 2000 + i))
                    if not (fits in said if fits else f"port {2000 + i} leads" in said):
                        bad.append((i, said[-200:]))
                run.ok(f"{most} {what}", not bad, bad[:3])
                was = read(disk)
                said = sh.asked(line.format("x", 3000))
                run.ok("and no more: that is refused, and the drive stays as it is", not (fits or "port 3000 leads") in said and read(disk) == was, said)
            before = PLACED.sub("", repr(state(sh)))
        with run.started("limits-again", disk) as sh:
            run.ok("after QEMU was killed they are all there", PLACED.sub("", repr(state(sh))) == before)
            run.ok("one goes, and another comes in its place", "deleted" in sh.asked("vm delete m63") and "created vm 63 last" in sh.asked("vm create last 256 1 0"))
    if "last" in want:
        first, last = f"{out}/first.raw", 2 ** 64 - 1
        shutil.copyfile(base, first)
        with run.started("last-made", first) as sh:
            for line in ("stor format", "vm create disky 256 1 8", "vm create box 256 1 0", "vm create other 256 1 0", "stor create spare 4"):
                sh.asked(line)
        def left(disk):
            """How many generations are left, and whether something is pending."""
            it = read(disk)
            return (last - it[0], it[1][1] is not None) if it[0] is not None else it
        # What takes how many generations: a clone of a volume 2, and one more has to be there so that it could be taken back.
        steps = (("vm clone disky copy cold", 3, 2), ("vm create new 256 1 8", 3, 2), ("stor delete spare", 2, 2), ("vm clone box copy cold", 1, 1), ("vm create new 256 1 0", 1, 1), ("net forward 2201 box 22", 1, 1), ("vm delete disky", 1, 1), ("vm delete box", 1, 1))
        for n in range(4):
            for line, needs, takes in steps if n < 3 else steps[:3]:
                aged(first, disk, last - n)
                was = digest(disk)
                if (n, line) == (0, steps[0][0]):
                    run.ok("a drive that says so is a good one", tool("inventory", "check", disk).returncode == 0 and left(disk) == (0, False), left(disk))
                with run.started(f"last-{n}-{line.replace(' ', '-')}", disk) as sh:
                    said, job, listed = sh.asked(line), sh.asked("vm job"), sh.asked("vm list")
                    what = f"{n} generations left: {line}"
                    if n >= needs:
                        run.ok(f"{what}: done", re.search("created|deleted|leads to", said) and left(disk) == (n - takes, False), (said, left(disk)))
                    else:
                        run.ok(f"{what}: refused, and nothing is written", re.search(r"not (done|cloned|created|deleted)", said) and digest(disk) == was, (said, left(disk)))
                    run.ok("no job waits, and the machines are there", "no job" in job and all(vm in listed for vm in ("disky", "box", "other") if n < needs or line != f"vm delete {vm}"), (job, listed))
                    if n < needs and n:
                        said = sh.asked("vm create more 256 1 0")
                        run.ok("and what fits is still done", "created" in said and left(disk) == (n - 1, False), (said, left(disk)))
        # A clone that is taken back at the last moment that one can begin: by the drive that was away, and after a loss of power.
        for cut in (False, True):
            aged(first, disk, last - 3)
            tmp = tempfile.mkdtemp(prefix="nbd-", dir=out)
            drive = uplink.Drive(f"{tmp}/s", disk, volumes.Area(disk).start + 1)
            with run.started(f"last-back-{'cut' if cut else 'away'}", drive) as sh:
                drive.arm(1, True)
                sh.send_keys("vm clone disky copy cold", wait_redraw=True)
                sh.enter()
                for _ in range(20):
                    if "blocked" in (job := sh.asked("vm job")):
                        break
                    time.sleep(0.5)
                run.ok("the drive goes away as it takes that a volume is being made: the job waits", "blocked" in job and left(disk) == (2, True), (job, left(disk)))
                if not cut:
                    drive.heal()
                    for _ in range(40):
                        if "no job" in (job := sh.asked("vm job")):
                            break
                        time.sleep(0.5)
                    run.ok("it is there again: the clone is taken back, with the last generation, and nothing is pending", "no job" in job and left(disk) == (0, False), (job, left(disk)))
            if cut:
                with run.started("last-back-again", disk) as sh:
                    said = sh.asked(AGAIN)
                    run.ok("after a loss of power `stor recover` takes it back, with the last generation", left(disk) == (0, False), (said, left(disk)))
            run.ok("and the drive is in order", tool("inventory", "check", disk).returncode == 0, tool("inventory", "check", disk).stdout)
            shutil.rmtree(tmp, ignore_errors=True)
        # The last ID that ratvisor gives is 2^64 - 17.
        for n, line, good in ((0, "vm create new 256 1 0", False), (0, "vm clone box copy cold", False), (1, "vm create new 256 1 0", True), (1, "vm clone disky copy cold", False), (2, "vm clone disky copy cold", True)):
            aged(first, disk, 100, 2 ** 64 - 16 - n)
            was = digest(disk)
            with run.started(f"last-id-{n}-{line.replace(' ', '-')}", disk) as sh:
                said, job = sh.asked(line), sh.asked("vm job")
                run.ok(f"{n} IDs left: {line}: " + ("done" if good else "refused, and nothing is written"), ("created" in said if good else "not " in said and digest(disk) == was) and "no job" in job and not left(disk)[1], (said, job, left(disk)))
            run.ok("and the drive is in order", tool("inventory", "check", disk).returncode == 0, tool("inventory", "check", disk).stdout)
    if "upgrade" in want:
        old = f"{out}/old.raw"
        shutil.copyfile(base, old)
        tool("volumes", "format", old).check_returncode()
        shutil.copyfile(old, disk)
        with run.started("upgrade", disk, log) as sh:
            said = sh.asked("stor upgrade")
            run.ok("an area of 0.1 is upgraded, with a warning", "back" in said and "upgraded" in said, said)
            run.ok("and keeps a machine then", "created" in sh.asked("vm create web 256 1 0"))
        area = volumes.Area(old)
        first = area.start
        writes = [e for e in entries(log) if e]
        run.ok("it wrote sector 1, then sector 0, and else nothing before the first machine",
               [(e[0] - first, len(e[1])) for e in writes[:2]] == [(1, 512), (0, 512)] and all(e[0] - first > 1 for e in writes[2:3]), [(e[0] - first, len(e[1])) for e in writes[:4]])
        all_, _ = every_cut(run, old, log, after, "the upgrade", lambda name: tool("volumes", "check", name).returncode == 0)
        at(old, all_, next(i for i, e in enumerate(all_, 1) if e), after)
        with run.started("upgrade-cut", after) as sh:
            said = sh.asked("stor upgrade")
            run.ok("one that was cut between them is done again", "upgraded" in said, said)
    if "late" in want and usb:
        shutil.copyfile(base, disk)
        with run.started("late-made", disk) as sh:
            sh.asked("stor format")
            sh.asked("vm create web 256 1 0")
        was = digest(disk)
        with run.started("late", disk, plugged=False) as sh:
            run.ok("a machine that is kept nowhere", "created" in sh.asked("vm create here 256 1 0"))
            sh.qmp("device_add", driver="usb-storage", bus="xhci.0", drive="file", id="stick")
            time.sleep(3)
            said, listed = sh.asked("stor list"), sh.asked("vm list")
            run.ok("a disk that was not there at the start is not used", "has a partition" in said and "here" in listed and "web" not in listed, (said, listed))
            run.ok("and nothing is written", digest(disk) == was)
        with run.started("pulled", disk) as sh:
            before = state(sh)
            sh.qmp("device_del", id="stick")
            time.sleep(2)
            said = sh.asked("vm create more 256 1 0")
            run.ok("the disk is pulled out: a change is not told as done", "created" not in said, said)
            sh.qmp("device_add", driver="usb-storage", bus="xhci.0", drive="file", id="stick")
            time.sleep(4)
            said, now = sh.asked(AGAIN), state(sh)
            run.ok("it is put back: all is as before", now == before, (said, now))
            run.ok("and changes are kept again", "created" in sh.asked("vm create more 256 1 0") and "more" in repr(read(disk)))
        # Another disk with an inventory of its own, in the same port.
        other = f"{out}/other.raw"
        shutil.copyfile(base, other)
        with run.started("late-other", other) as sh:
            sh.asked("stor format")
            sh.asked("vm create theirs 256 1 0")
        was, mine = digest(other), digest(disk)
        with run.started("replaced", disk) as sh:
            before = state(sh)
            sh.qmp("blockdev-add", **{"driver": "file", "filename": other, "node-name": "other"})
            sh.qmp("device_del", id="stick")
            time.sleep(2)
            sh.qmp("device_add", driver="usb-storage", bus="xhci.0", drive="other", id="theirs")
            time.sleep(4)
            said = [sh.asked(line) for line in ("vm create more2 256 1 0", AGAIN, "stor list", "vm list", "stor format", "stor format anyway")]
            run.ok("another disk with an inventory in its place: nothing of it is used, and no change is told as done",
                   "created" not in said[0] and "recovered" not in said[1] and "theirs" not in repr(said) and "free for what" not in said[4] + said[5], said)
            run.ok("and nothing is written to it", digest(other) == was)
            sh.qmp("device_del", id="theirs")
            time.sleep(2)
            sh.qmp("device_add", driver="usb-storage", bus="xhci.0", drive="file", id="stick")
            time.sleep(4)
            said, now = sh.asked(AGAIN), state(sh)
            run.ok("the first one again: all is as before", now == before, (said, now))
            run.ok("and nothing was written to it either", digest(disk) == mine)
        os.unlink(other)
    for name in (base, disk, log, after, f"{out}/old.raw"):
        if os.path.exists(name) and not run.wrong:
            os.unlink(name)
    run.say(f"{run.right} ok, {run.wrong} wrong")
    sys.exit(1 if run.wrong else 0)


if __name__ == "__main__":
    main(sys.argv[1:])
