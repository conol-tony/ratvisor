#!/usr/bin/env python3
"""Tests of what tools/net-uplink.py says of a machine's frames (`Inside`, `whereabouts`), on memory that is made up here: a machine's driver and
ratvisor go on between any two reads of it, one step at a time, as they do in QEMU. Each frame has to be there once, taken if it was taken, and to be what
it was or not known; and where packets were lost is said only if that is certain. Then the same with the tool as it must not be, which has to be seen.
Needs no KVM, no build and no root.

usage: test-net-uplink.py [--tool FILE]      with FILE only the tests, of that tool

Exit status: 0 if all is as it should be."""
import argparse, os, random, struct, sys, types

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
        for word, value in ((41, 4), (25 + 32, RINGS >> 12)):                   # the driver is ready; where its ring for sending is
            struct.pack_into("<Q", self.mem, WORDS + 8 * (24576 + word), value)
        self.free, self.memory, self.out = list(range(127, -1, -1)), [BUFFERS + 256 * i for i in range(64)], []
        self.put = self.used = self.back = 0
        self.sending, self.stands = None, False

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
        frame = b"\x02" * 12 + b"\x88\xb5" + struct.pack(">Q", n) * 7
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
            self.begin() if hasattr(self, "begin") else self.__dict__.update(over=None, log=[], seen={}, marks=[], failed=None, lock=u.threading.Lock())

        def at(self, where, n):
            between()
            got = bytes(world.mem[where:where + n])
            between()
            return got
    return Seen()


def between_reads(u, pace, seeds):
    """Any order: what is wrong and how often; in how many worlds a hole was said to be there; and how many of the frames were known."""
    wrong, holes, known, all_ = {}, 0, 0, 0
    for seed in range(seeds):
        r = random.Random(seed)
        world = World(r, 200, pace)
        inside = looking(u, world, world.step)
        for _ in range(4000):
            inside.look()
            while world.sending is not None:                                    # a driver is some µs at a frame, and the next look comes after some ms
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
                          ("a frame is said to be another", any(e["frame"] not in (b"", world.truth[e["n"]][:64]) for e in got if e["n"] < len(world.truth)))):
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


def told(u):
    """What `whereabouts` says of each case: (the case, whether it is right, what was said)."""
    ip = b"\x02" * 12 + b"\x08\x00" + bytes(9) + b"\x11" + bytes(6) + u.Outside.IP + struct.pack(">HH", 5001, 7) + bytes(26)
    refused, once = "-101,-101,-101,-101,-101", "1452"

    def ask(sent, wire, frames=(), gaps=None, failed=None, moves=True):
        class Fixed(u.Inside):
            looks = property(lambda self: self.__dict__.__setitem__("n", self.__dict__.get("n", 0) + moves) or self.n, lambda self, v: None)

            def __init__(self):
                self.begin() if hasattr(self, "begin") else self.__dict__.update(log=[], lock=u.threading.Lock())
                self.log, self.gaps, self.failed = [dict(vm=1, which=self.FROM, n=n, put=1.0, taken=t, frame=f) for n, (f, t) in enumerate(frames)], gaps or {}, failed
        return u.whereabouts(Fixed(), 1, 5001, sent, wire)
    other = b"\x02" * 12 + b"\x86\xdd" + bytes(50)
    cases = [
        ("one was taken by send and by ratvisor, and what it was is not known", ask(once, 0, [(b"", 2.0)]), "WHERE they were lost is not known"),
        ("the look inside ended", ask(once, 0, failed="OSError()"), "WHERE they were lost is not known"),
        ("it ended, and the last that it saw was one that waits", ask(once, 0, [(ip, None)], failed="OSError()"), "WHERE they were lost is not known"),
        ("it stands still", ask(once, 0, moves=False), "WHERE they were lost is not known"),
        ("the ring has a hole", ask(once, 0, [(other, 2.0)], gaps={1: "a hole"}), "WHERE they were lost is not known"),
        ("the ring was never seen", u.whereabouts(None, 1, 5001, once, 0), "WHERE they were lost is not known"),
        ("send took none, and the ring has one", ask(refused, 0, [(ip, 2.0)]), "WHERE they were lost is not known"),
        ("each send was refused", ask(refused, 0, [(other, 2.0)]), "LOST in the machine: it refused each send"),
        ("each send was refused, and one frame is not known", ask(refused, 0, [(b"", 2.0)]), "LOST in the machine: it refused each send"),
        ("each send was refused, and the ring was never seen", u.whereabouts(None, 1, 5001, refused, 0), "LOST in the machine: it refused each send"),
        ("send was never called", ask("", 0, [(other, 2.0)]), "LOST in the machine: it never called send"),
        ("send took a part of one, and what is in the ring is not known", ask("1000", 0, [(b"", 2.0)]), "WHERE they were lost is not known"),
        ("send took one, and all in the ring is known, and other", ask(once, 0, [(other, 2.0)]), "LOST in the machine: send took them"),
        ("it waits in the ring", ask(once, 0, [(other, 2.0), (ip, None)]), "LOST in the ring: ratvisor has taken none by now"),
        ("ratvisor took it", ask(once, 0, [(ip, 2.0)]), "LOST after ratvisor took them"),
        ("ratvisor took one of two", ask("1452,1452", 0, [(ip, 2.0), (ip, None)]), "LOST in part in the ring, and 1 after"),
        ("it is on the wire", ask(once, 1, [(ip, 2.0)]), ""),
        ("it is on the wire, and what it was in the ring is not known", ask(once, 1, [(b"", 2.0)]), ""),
    ]
    return [(name, want in said and (("LOST" in said) + ("WHERE" in said) == (want != "")), said) for name, said, want in cases]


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
        row(f"{seeds} worlds of 203 frames, {name}, in any order: each is there once, taken if it was, and what it was or not known", not wrong, wrong or f"{known:.0%} known, {holes} with a hole")
        if name == "slow":
            row("and no hole is said to be there, and most are known", not holes and known > 0.8)
    for name, good, said in told(u):
        row(name, good, "" if good else said)
    return ok


# What the tool must not be: (its name, the text, what is there instead).
CONTROLS = (
    ("the counts are read the other way round, and whether they fit is not looked at", '''                used = struct.unpack("<H", self.at(rings + 4098, 2))[0]
                put = struct.unpack("<H", self.at(rings + 2050, 2))[0]
                if (put - used) % 65536 > 128:                                  # the driver began the ring anew in between: the next look has both
''', '''                put = struct.unpack("<H", self.at(rings + 2050, 2))[0]
                used = struct.unpack("<H", self.at(rings + 4098, 2))[0]
                if False:
'''),
    ("the next look does not count", "for e, has in self.fresh.get(vm, []):", "for e, has in []:"),
    ("a frame whose place was used again is what is there then", "if (e, has) in maybe and any(", "if False and any("),
    ("what is not known does not count", "        elif unsure:\n", "        elif False:\n"),
)


def main():
    a = argparse.ArgumentParser(usage=__doc__)
    a.add_argument("--tool")
    a = a.parse_args()
    text = open(a.tool or TOOL).read()
    print("== What net-uplink.py says of a machine's frames ==")
    ok = check(tool(text))
    for name, old, new in () if a.tool else CONTROLS:
        assert text.count(old) == 1, name
        said = []
        seen = not check(tool(text.replace(old, new)), said.append, 8)
        ok = ok and seen
        print(("  [ok]      " if seen else "  [WRONG]   ") + f"seen, if {name}: {sum('WRONG' in s for s in said)} wrong")
    print("test-net-uplink.py: " + ("all as it should be" if ok else "something is WRONG"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
