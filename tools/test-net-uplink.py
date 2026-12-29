#!/usr/bin/env python3
"""Tests of what tools/net-uplink.py says of a machine's frames (`Inside`, `whereabouts`), on memory that is made up here: a machine's driver and
ratvisor go on between any two reads of it, one step at a time, as they do in QEMU. Each frame has to be there once, taken if it was taken, and to be what
it was or not known; and where packets were lost is said only if that is certain. Then the same with the tool as it must not be, which has to be seen.
Needs no KVM, no build and no root.

usage: test-net-uplink.py [--tool FILE] [--seeds N]      with FILE only the tests, of that tool; N made-up worlds of each kind and not 30

Exit status: 0 if all is as it should be."""
import argparse, concurrent.futures, os, random, struct, sys, threading, types

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
TOOL = f"{HERE}/net-uplink.py"
BASE, SIZE, RANGES, WORDS, RINGS, BUFFERS = 0x100000, 0x100000, 0x1000, 0x10000, 0x4000, 0x20000


def tool(text):
    module = types.ModuleType("net_uplink")
    module.__file__ = TOOL
    exec(compile(text, TOOL, "exec"), module.__dict__)
    return module


class World:
    """One machine: its driver, which uses first what it got back last, and ratvisor, which takes frames in turn."""
    def __init__(self, r, frames, pace=1.0):
        """`pace` is how often something is done between two reads."""
        self.r, self.mem, self.left, self.truth, self.pace = r, bytearray(BASE + SIZE), frames, [], pace
        struct.pack_into("<QQ", self.mem, RANGES, BASE, SIZE)
        self.free, self.memory, self.out = list(range(127, -1, -1)), [BUFFERS + 256 * i for i in range(64)], []
        self.put = self.used = self.back = 0
        self.sending, self.stands = None, False
        self.what = lambda n: b"\x02" * 12 + b"\x88\xb5" + struct.pack(">Q", n) * 7
        self.there(True)

    def there(self, yes):
        """The driver is ready and says where its ring for sending is; or its card was reset."""
        for word, value in ((41, 4), (25 + 32, RINGS >> 12)):
            struct.pack_into("<Q", self.mem, WORDS + 8 * (24576 + word), value if yes else 0)

    def anew(self):
        """Another driver, with a ring where the last one was. What was in that is not there any more."""
        self.mem[BASE + RINGS:BASE + RINGS + 8192] = bytes(8192)
        self.free, self.memory, self.out = list(range(127, -1, -1)), [BUFFERS + 256 * i for i in range(64)], []
        self.put = self.used = self.back = 0
        self.sending = None
        self.there(True)

    def u16(self, at, v):
        struct.pack_into("<H", self.mem, BASE + RINGS + at, v % 65536)

    def send(self):
        """The steps of one frame: what was taken is the driver's again, then the frame, its descriptors, its place, and the count."""
        while self.back != self.used:
            head, second, where = self.out[self.back]
            self.free += [second, head]
            self.memory.append(where)
            self.back += 1
        yield
        n, where = len(self.truth), self.memory.pop()
        frame = self.what(n)
        self.mem[BASE + where:BASE + where + 80] = bytes(10) + frame
        yield
        head, second = self.free.pop(), self.free.pop()
        struct.pack_into("<QIHH", self.mem, BASE + RINGS + 16 * head, where, 10, 1, second)
        yield
        struct.pack_into("<QIHH", self.mem, BASE + RINGS + 16 * second, where + 10, 70, 0, 0)
        yield
        self.u16(2052 + self.put % 128 * 2, head)
        yield
        self.truth.append(frame)
        self.out.append((head, second, where))
        self.put += 1
        self.u16(2050, self.put)

    def drive(self):
        if self.sending is None and self.left and self.put - self.used < 50:
            self.left -= 1
            self.sending = self.send()
        if self.sending is not None and next(self.sending, self) is self:
            self.sending = None

    def take(self):
        if self.used < self.put and not self.stands:
            self.used += 1
            self.u16(4098, self.used)

    def step(self):
        if self.r.random() < self.pace:
            for _ in range(self.r.choice((1, 1, 2, 6))):
                self.r.choice((self.drive, self.take))()


def looking(u, world, between=lambda: None):
    """The tool's `Inside` on that world, without its thread."""
    class Seen(u.Inside):
        def __init__(self):
            self.words, self.ranges, self.low = WORDS, RANGES, 1 << 31
            self.begin() if hasattr(self, "begin") else self.__dict__.update(over=u.threading.Event(), log=[], seen={}, marks=[], failed=None, lock=u.threading.Lock())

        def at(self, where, n):
            between()
            got = bytes(world.mem[where:where + n])
            between()
            return got
    return Seen()


# Worlds at the fastest pace in which a frame reads as one that came much later: the place that it had was used, and used again, before the next look.
LATER = (123, 331, 343, 352)


def between_reads(u, pace, seeds, whole=True):
    """Any order: what is wrong and how often; in how many worlds a hole was said to be there; and how many of the frames were certain. If not `whole`,
    the driver may also stand in the middle of a frame for any number of looks, with its memory written and nothing said of it."""
    wrong, holes, known, all_ = {}, 0, 0, 0
    for seed in (*range(seeds), *(LATER if pace == 1 else ())):
        r = random.Random(seed)
        world = World(r, 200, pace)
        inside = looking(u, world, world.step)
        for _ in range(4000):
            inside.look()
            while whole and world.sending is not None:                          # a driver is some µs at a frame, and the next look comes after some ms
                world.drive()
            if r.random() < 0.05:
                world.stands = not world.stands
            if not world.left and world.put == world.used:
                break
        # At the end some are in the ring, and ratvisor stands still.
        world.stands, world.left = True, 3
        for _ in range(100):
            world.drive()
        inside.look()
        inside.look()
        got, hole = inside.sent(0), bool(getattr(inside, "gaps", None))
        for name, bad in (("a frame is missing, or there twice, and no hole is said to be there", [e["n"] for e in got] != list(range(len(world.truth))) and not hole),
                          ("a taken frame is said to wait, or one that waits to be taken", any((e["taken"] is not None) != (e["n"] < world.used) for e in got)),
                          ("a frame is said to be another", any(e["frame"] not in (b"", world.truth[e["n"]][:64]) for e in got if e["n"] < len(world.truth))),
                          ("a frame reads as another", whole and pace < 1 and any(e.get("read") not in (None, b"", world.truth[e["n"]][:64]) for e in got if e["n"] < len(world.truth)))):
            wrong[name] = wrong.get(name, 0) + bad
        holes, known, all_ = holes + hole, known + sum(bool(e["frame"]) for e in got), all_ + len(got)
    return {name: n for name, n in wrong.items() if n}, holes, known / max(all_, 1)


def between_counts(u):
    """The review's case: at the second look one frame is put in and taken after the first of the ring's two counts was read. When it was taken, at the end."""
    world, reads = World(random.Random(1), 1), []

    def one():
        while world.left or world.sending is not None:
            world.drive()
        world.take()
    inside = looking(u, world)
    plain = inside.at

    def at(where, n):
        got = plain(where, n)
        if n == 2 and where - BASE - RINGS in (2050, 4098):
            reads.append(where)
            if len(reads) == 3:
                one()
        return got
    inside.at = at
    for _ in range(4):
        inside.look()
    return [e["taken"] is not None for e in inside.sent(0)]


def right(said, want):
    """Whether it says `want`, and nothing else of where packets were lost: nothing at all if that is empty, and both what is lost where and what is not
    known only if `want` has both."""
    return want in said and ("LOST" in said, "WHERE" in said) == ("LOST" in want, "WHERE" in want)


def reused(u):
    """The third review's cases: ratvisor took the first frame before it was read, and the driver has written the second in its memory by then, but says so
    only some looks later. Whichever of the two is the packet, the other must not be taken for it, nor it for the other. As `told`."""
    udp, other, cases = packet(u, 0), b"\x02" * 12 + b"\x86\xdd" + bytes(56), []
    for name, order, wire, seen in (("the packet, and then another", (udp, other), 0, False), ("another, and then the packet, which is on the wire", (other, udp), 1, False),
                                    ("the packet, which was read while it waited, and then another", (udp, other), 0, True)):
        for idle in range(4):
            world = World(random.Random(1), 2)
            world.what = lambda n: order[n]
            inside = looking(u, world)
            inside.look()
            while world.put < 1:
                world.drive()
            if seen:
                inside.look()
            world.take()
            world.drive()                                                       # the memory is the driver's again
            world.drive()                                                       # and has the next frame, of which nothing is said yet
            assert world.put == world.used == 1 == world.back
            for _ in range(1 + idle):
                inside.look()
            while world.put < 2:
                world.drive()
            world.take()
            inside.look()
            inside.look()
            said = watched(u, inside, 0, 5000, "1452", wire)
            true = all(e["frame"] == order[e["n"]][:64] for e in inside.sent(0) if e["frame"])
            want = "" if wire else "LOST after ratvisor took them" if seen else "WHERE they were lost is not known"
            cases.append((f"{name}, {idle} looks between: nothing false is certain", true and right(said, want), said))
    return cases


def gone(u, seeds):
    """In how many worlds no hole was said to be there, though the driver's card was reset at any moment and the ring was gone for one whole look."""
    missed = 0
    for seed in range(seeds):
        r = random.Random(seed)
        world, when, reads = World(r, 200, 0.2), r.randrange(20, 600), 0

        def between():
            nonlocal reads
            reads += 1
            if reads == when:
                world.there(False)
            if reads < when:
                world.step()
        inside = looking(u, world, between)
        inside.look()
        while reads < when:
            inside.look()
        inside.look()
        world.left = r.choice((0, 1, 3))
        world.anew()
        for _ in range(60):
            world.drive()
            world.take()
        inside.look()
        missed += not getattr(inside, "gaps", None)
    return missed


def packet(u, vm):
    return b"\x02" * 12 + b"\x08\x00" + bytes(9) + b"\x11" + bytes(6) + u.Outside.IP + struct.pack(">HH", 5000 + vm, 7) + bytes(32)


def watched(u, inside, *more):
    """`whereabouts` while the look goes on in its own thread, as in a run."""
    t = threading.Thread(target=inside.watch, daemon=True)
    t.start()
    try:
        return u.whereabouts(inside, *more)
    finally:
        inside.over.set()
        t.join()


def sight(u):
    """The second review's cases, and some like them: `send` took one, which ratvisor took too, none is on the wire, and the look goes on. As `told`."""
    def case(what):
        world = World(random.Random(1), 1)
        world.what = lambda n: packet(u, 0)
        inside = looking(u, world)
        if what == "never":
            world.there(False)
        else:
            inside.look()
        while world.left or world.sending is not None:
            world.drive()
        if what in ("waits", "misfit, another"):
            inside.look()
        if what == "misfit, another":                                           # the packet waited, and then the card was reset: what is taken is another's
            world.u16(2050, 65535)
            inside.look()
            world.anew()
            world.what, world.left = lambda n: b"\x02" * 12 + b"\x86\xdd" + bytes(56), 1
            while world.left or world.sending is not None:
                world.drive()
        world.take()
        if what == "unseen":                                                    # all between two looks
            world.anew()
        if what in ("gone", "anew"):
            world.there(False)
        if what == "anew":                                                      # at the next look it is gone, and then it is there with the counts of before
            inside.look()
            world.anew()
        if what == "misfit":
            world.u16(2050, 0)
        if what == "misfit once":
            world.u16(2050, 0)
            inside.look()
            world.anew()
        if what == "read before":                                               # it is gone, and was read well before that
            inside.look()
            inside.look()
            world.there(False)
        return watched(u, inside, 0, 5000, "1452", 0)
    lost = "WHERE they were lost is not known"
    return [(name, right(said, want), said) for name, said, want in (
        ("the ring stays, and ratvisor took it after it was read", case("waits"), "LOST after ratvisor took them"),
        ("the ring stays, and ratvisor took it before it was read", case("stays"), lost),
        ("the card was reset between two looks, and nothing shows it", case("unseen"), lost),
        ("the card was reset before it was seen, and the ring is gone", case("gone"), lost),
        ("the same, and a new ring has the counts that the old one had when it was seen", case("anew"), lost),
        ("the machine's ring was never there when it was looked at", case("never"), lost),
        ("the ring's counts never fit", case("misfit"), lost),
        ("they did not fit once, and then are what they were before", case("misfit once"), lost),
        ("they did not fit once, while the packet waited, and then another is taken in its place", case("misfit, another"), lost),
        ("it was seen, and then the ring is gone", case("read before"), lost))]


def told(u):
    """What `whereabouts` says of each case: (the case, whether it is right, what was said)."""
    ip = packet(u, 1)
    refused, once = "-101,-101,-101,-101,-101", "1452"

    def ask(sent, wire, frames=(), gaps=None, failed=None, moves=True):
        class Fixed(u.Inside):
            def __init__(self):
                self.begin() if hasattr(self, "begin") else self.__dict__.update(over=u.threading.Event(), log=[], lock=u.threading.Lock())
                self.good, self.looks = {}, 0
                self.log, self.gaps, self.failed = [dict(vm=1, which=self.FROM, n=n, put=1.0, taken=t, frame=b"" if more and hasattr(self, "gaps") else f, read=f) for n, (f, t, *more) in enumerate(frames)], gaps or {}, failed

            def look(self):
                if moves and not failed:
                    self.good[1], self.looks = self.good.get(1, 0) + 1, self.looks + 1
        return watched(u, Fixed(), 1, 5001, sent, wire)
    other = b"\x02" * 12 + b"\x86\xdd" + bytes(50)
    cases = [
        ("one was taken by send and by ratvisor, and what it was is not known", ask(once, 0, [(b"", 2.0)]), "WHERE they were lost is not known"),
        ("the look inside ended", ask(once, 0, failed="OSError()"), "WHERE they were lost is not known"),
        ("it ended, and the last that it saw was one that waits", ask(once, 0, [(ip, None)], failed="OSError()"), "WHERE they were lost is not known"),
        ("it stands still", ask(once, 0, moves=False), "WHERE they were lost is not known"),
        ("it stands still, and the last that it saw was one that waits", ask(once, 0, [(ip, None)], moves=False), "WHERE they were lost is not known"),
        ("the ring has a hole", ask(once, 0, [(other, 2.0)], gaps={1: "a hole"}), "WHERE they were lost is not known"),
        ("there is no look inside", u.whereabouts(None, 1, 5001, once, 0), "WHERE they were lost is not known"),
        ("send took none, and the ring has one", ask(refused, 0, [(ip, 2.0)]), "WHERE they were lost is not known"),
        ("each send was refused", ask(refused, 0, [(other, 2.0)]), "LOST in the machine: it refused each send"),
        ("each send was refused, and one frame is not known", ask(refused, 0, [(b"", 2.0)]), "LOST in the machine: it refused each send"),
        ("each send was refused, and there is no look inside", u.whereabouts(None, 1, 5001, refused, 0), "LOST in the machine: it refused each send"),
        ("send was never called", ask("", 0, [(other, 2.0)]), "LOST in the machine: it never called send"),
        ("send took a part of one, and what is in the ring is not known", ask("1000", 0, [(b"", 2.0)]), "WHERE they were lost is not known"),
        ("send took one, and all that was seen in the ring is certain, and other", ask(once, 0, [(other, 2.0)]), "WHERE they were lost is not known"),
        ("send took one, and one that is not certain reads as it", ask(once, 0, [(ip, 2.0, "not certain")]), "WHERE they were lost is not known"),
        ("send took two, and one of them is certain", ask("1452,1452", 0, [(ip, 2.0), (ip, 2.0, "not certain")]), "LOST in part: 1 after ratvisor took them, 0 in the ring; WHERE the other 1 of 2 were lost is not known"),
        ("send took five, and four of them are certain, of which one waits", ask(",".join([once] * 5), 0, [(b"", 2.0)] + [(ip, 2.0)] * 3 + [(ip, 2.0, "not certain"), (ip, None)]), "LOST in part: 3 after ratvisor took them, 1 in the ring; WHERE the other 1 of 5 were lost is not known"),
        ("the same, and the ring has a hole", ask(",".join([once] * 5), 0, [(ip, 2.0)] * 4, gaps={1: "a hole"}), "WHERE they were lost is not known"),
        ("send took one, which is certain, and another is not", ask(once, 0, [(b"", 2.0), (ip, 2.0)]), "LOST after ratvisor took them"),
        ("send took five, which are certain, and what came at the machine's start is not", ask(",".join([once] * 5), 0, [(b"", 2.0), (other, 2.0, "not certain")] + [(ip, 2.0)] * 5), "LOST after ratvisor took them"),
        ("send took one, which is certain, and the ring has a hole", ask(once, 0, [(b"", 2.0), (ip, 2.0)], gaps={1: "a hole"}), "WHERE they were lost is not known"),
        ("send took one, and two are certain", ask(once, 0, [(ip, 2.0), (ip, 2.0)]), "WHERE they were lost is not known"),
        ("nobody knows what send gave", ask(None, 0, [(ip, 2.0)]), "WHERE they were lost is not known"),
        ("it waits in the ring", ask(once, 0, [(other, 2.0), (ip, None)]), "LOST in the ring: ratvisor has taken none by now"),
        ("ratvisor took it", ask(once, 0, [(ip, 2.0)]), "LOST after ratvisor took them"),
        ("ratvisor took one of two", ask("1452,1452", 0, [(ip, 2.0), (ip, None)]), "LOST in part in the ring, and 1 after"),
        ("it is on the wire", ask(once, 1, [(ip, 2.0)]), ""),
        ("it is on the wire, and what it was in the ring is not known", ask(once, 1, [(b"", 2.0)]), ""),
    ]
    return [(name, right(said, want), said) for name, said, want in cases]


def check(u, say=print, seeds=30):
    ok = True

    def row(name, good, note=""):
        nonlocal ok
        ok = ok and good
        say(("  [ok]      " if good else "  [WRONG]   ") + name + (f": {note}" if note != "" else ""))
    got = between_counts(u)
    row("a frame that is put in and taken between the reads of the two counts is taken, once", got == [True], got)
    for name, pace in (("slow", 0.02), ("fast", 0.2), ("much too fast", 1.0)):
        wrong, holes, known = between_reads(u, pace, seeds)
        row(f"{seeds + (len(LATER) if pace == 1 else 0)} worlds of 203 frames, {name}, in any order: each is there once, taken if it was, and what it was or not known", not wrong, wrong or f"{known:.0%} known, {holes} with a hole")
        if name == "slow":
            row("and no hole is said to be there, and some are known", not holes and known > 0.2)
    wrong, holes, known = between_reads(u, 0.02, seeds, False)
    row(f"{seeds} worlds whose driver also stands in the middle of a frame: the same", not wrong and not holes and known > 0.2, wrong or f"{known:.0%} known")
    missed = gone(u, seeds)
    row(f"{seeds} worlds whose ring is gone for one look, from any moment on: a hole is said to be there", not missed, missed or "")
    for name, good, said in reused(u) + sight(u) + told(u):
        row(name, good, "" if good else said)
    return ok


# What the tool must not be: (its name, the text, what is there instead).
CONTROLS = (
    ("the counts are read the other way round, and whether they fit is not looked at", '''                used = struct.unpack("<H", self.at(rings + 4098, 2))[0]
                put = struct.unpack("<H", self.at(rings + 2050, 2))[0]
                if (put - used) % 65536 > 128:                                  # the driver began the ring anew in between, and the next look may not show it
''', '''                put = struct.unpack("<H", self.at(rings + 2050, 2))[0]
                used = struct.unpack("<H", self.at(rings + 4098, 2))[0]
                if False:
'''),
    ("the next look does not count", "for e, has in self.fresh.get(vm, []):", "for e, has in []:"),
    ("what was read of a frame whose place was used again stays", "if (e, has) in maybe and any(", "if False and any("),
    ("a ring that is gone leaves no hole", "if (vm, which) in self.seen:", "if False:"),
    ("counts that do not fit leave no hole", 'self.hole(vm, "the counts of a ring did not fit")', "pass"),
    ("a look counts for a machine whose ring it did not read", "read = lambda: self.good.get(vm, 0) >= good + 2", "read = lambda: True"),
    ("a hole does not count", "        elif why:\n", "        elif False:\n"),
    ("a frame is known though it was taken before it was read", 'e["read"] if (e["n"] - still) % 65536 < 128 else b""', 'e["read"]'),
    ("what was not seen for certain does not count", "        elif len(mine) < good:\n", "        elif False:\n"),
)


def main():
    a = argparse.ArgumentParser(usage=__doc__)
    a.add_argument("--tool")
    a.add_argument("--seeds", type=int, default=30)
    a = a.parse_args()
    text = open(a.tool or TOOL).read()
    print("== What net-uplink.py says of a machine's frames ==")
    ok = check(tool(text), seeds=a.seeds)

    def control(c):
        name, old, new = c
        assert text.count(old) == 1, name
        said = []
        return name, not check(tool(text.replace(old, new)), said.append, 8), said
    with concurrent.futures.ThreadPoolExecutor(4) as pool:                      # most of their time they wait for a look that does not come
        seen_all = list(pool.map(control, () if a.tool else CONTROLS))
    for name, seen, said in seen_all:
        ok = ok and seen
        print(("  [ok]      " if seen else "  [WRONG]   ") + f"seen, if {name}: {sum('WRONG' in s for s in said)} wrong")
    print("test-net-uplink.py: " + ("all as it should be" if ok else "something is WRONG"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
