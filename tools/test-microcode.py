#!/usr/bin/env python3
"""Tests how ratvisor chooses and loads a processor's microcode, with made-up updates only. No microcode of a real processor is
in it, and none is ever loaded into this computer's: the first part runs ratvisor's compiled Rattle code in this process, where it only
reads memory; in the second, QEMU's KVM ignores the load; and in the third the MSRs are made up as well.

usage: test-microcode.py --local [--elf FILE] [--rounds N] [--real FILE_OR_DIRECTORY]
       test-microcode.py OUT --qemu [--jobs N]
       test-microcode.py OUT --model [--jobs N]
       test-microcode.py --make FILE SIGNATURE REVISION [damaged]

--local   (no KVM) files with one fault each, and made-up ones by chance, against a second implementation in this script; then what is said.
          With --real, also Intel's own files: each is only read, for each processor that it names.
--qemu    ratvisor.efi and ratvisor-shell.efi with such files on their disk. KVM keeps its own revision whatever is written, so an update that is chosen is
          one that "the processor did not take".
--model   ratvisor.efi with a made-up microcode MSR for each core, in the place of the four instructions of `microcode` in hv.S that touch the real ones: loads
          that work, that fail on one core, processors that refuse or do not come; and the same with the turns taken out, which has to show.
--make    writes a made-up update, to try the way from the file to ratvisor's words on a virtual machine.

OUT is a directory that is not there yet. Run tools/build.sh first. The exit status is 0 if all is as it should be."""
import ctypes, os, random, re, shutil, struct, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
M32 = 0xFFFFFFFF
bad = checks = 0


def expect(what, good, more=""):
    global bad, checks
    checks += 1
    bad += not good
    if not good or not what.startswith("."):
        print(f"  [{'ok' if good else 'WRONG'}] {what}{'' if good or not more else ': ' + more}", flush=True)


# ---- Updates, by Intel's SDM, Vol. 3A, "Microcode Update Facilities".
def add(words):
    return sum(words) & M32


def update(signature, revision, flags=0xFF, blocks=1, table=(), date=0x12302026, zero_sizes=False, seed=1):
    """An update of `blocks` KiB, as words; `table` is of (signature, flags)."""
    rng = random.Random(seed)
    if zero_sizes:
        body, total = 512, 512
    else:
        total = 256 * blocks
        body = total - (5 + 3 * len(table) if table else 0)
    words = [1, revision, date, signature, 0, 1, flags, 0 if zero_sizes else (body - 12) * 4, 0 if zero_sizes else total * 4, 0, 0, 0]
    words += [rng.getrandbits(32) for _ in range(body - 12)]
    words[4] = -add(words) & M32
    if table:
        own = add((signature, flags, words[4]))
        rows = [x for s, f in table for x in (s, f, (own - s - f) & M32)]
        head = [len(table), 0, 0, 0, 0]
        head[1] = -add(head + rows) & M32
        words += head + rows
    assert len(words) == total
    return words


def seal(words):
    """The same with its checksum put right."""
    out = list(words)
    out[4] = 0
    size = 12 + out[7] // 4 if out[7] else 512
    out[4] = -add(out[:size]) & M32
    return out


def signed(r):
    return r - (1 << 32) if r >> 31 else r


def reference(f, signature, platform, revision):
    """What rv_microcode_choose is to say of a file, given as bytes or as words: (the data's place or 0, the revision, the date, any, damaged).
    Written after the SDM, not after the crate. Bytes at the end that are no whole word are damage, and nothing else counts them."""
    if isinstance(f, bytes):
        got = reference(struct.unpack(f"<{len(f) // 4}I", f[:len(f) // 4 * 4]), signature, platform, revision)
        return got if len(f) % 4 == 0 else (*got[:4], 1)
    at, best, damaged = 0, None, 0
    while at < len(f):
        h = f[at:at + 12]
        if len(h) < 12 or h[0] != 1 or h[5] != 1:
            return finish(best, 1, revision)
        data, total = (h[7], h[8]) if h[7] else (2000, 2048)
        if data % 4 or total % 1024 or data + 48 > total or at * 4 + total > len(f) * 4:
            return finish(best, 1, revision)
        body, extra = f[at:at + (48 + data) // 4], f[at + (48 + data) // 4:at + total // 4]
        good_table = len(extra) >= 5 and len(extra) == 5 + 3 * extra[0]
        rows = [extra[i:i + 3] for i in range(5, len(extra), 3)] if good_table else []
        its = h[3] == signature and h[6] >> platform & 1 or any(
            s == signature and p >> platform & 1 and add((s, p, c)) == add((h[3], h[6], h[4])) for s, p, c in rows)
        if its:
            if add(body) or extra and not (good_table and add(extra) == 0):
                damaged = 1
            elif best is None or signed(h[1]) > signed(best[1]):
                best = (at * 4 + 48, h[1], h[2])
        at += total // 4
    return finish(best, damaged, revision)


def finish(best, damaged, revision):
    if best is None:
        return 0, 0, 0, 0, damaged
    return best[0] if signed(best[1]) > signed(revision) else 0, best[1], best[2], 1, damaged


# ---- The compiled code, in this process.
class Code:
    def __init__(self, elf):
        libc = self.libc = ctypes.CDLL(None, use_errno=True)
        libc.mmap.restype = ctypes.c_void_p
        libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
        data = open(elf, "rb").read()
        first, size, count = struct.unpack_from("<Q", data, 32)[0], *struct.unpack_from("<HH", data, 54)
        parts = [p for p in (struct.unpack_from("<IIQQQQQQ", data, first + i * size) for i in range(count)) if p[0] == 1]
        low, high = min(p[3] for p in parts), max(p[3] + p[6] for p in parts)
        self.memory((high - low + 4095) // 4096 * 4096, low)
        for _, _, offset, where, _, there, _, _ in parts:
            ctypes.memmove(where, data[offset:offset + there], there)
        self.names = {}
        for line in subprocess.run(["nm", elf], capture_output=True, text=True, check=True).stdout.splitlines():
            if line[0] != " ":
                where, _, name = line.split(" ", 2)
                self.names[name] = max(int(where, 16), self.names.get(name, 0))    # of a primitive: the linker's way to it, not itself
        self.stubs, self.used, self.made, self.keep, self.said = self.memory(65536), 0, {}, [], bytearray()
        self.hw = self.memory(4096)
        # A file ends where its memory does, so that a read after it would end this process.
        self.room = 1 << 26
        self.file = self.memory(self.room + 4096)
        assert libc.mprotect(ctypes.c_void_p(self.file + self.room), 4096, 0) == 0
        self.lead("hw_out8", lambda hw, port, value: self.said.append(value & 255) or 0 if port & 0xFFFF == 0x3F8 else 0)
        self.lead("hw_in8", lambda hw, port, _: 0x20)
        # These find the processor's block by the stack pointer, and here that is Python's stack: what they would read may not even be mapped.
        for name in ("hw_index", "hw_hold_serial", "hw_free_serial"):
            self.lead(name, lambda hw, _, __: 0)

    def memory(self, size, where=None):
        got = self.libc.mmap(where, size, 7, 0x22 | (0x100000 if where else 0), -1, 0)
        if got in (None, ctypes.c_void_p(-1).value) or where and got != where:
            sys.exit(f"test-microcode.py: no memory at {where}: {os.strerror(ctypes.get_errno())}")
        return got

    def lead(self, name, function):
        back = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64)(function)
        self.keep.append(back)
        assert all(name == n or not 0 <= at - self.names[name] < 12 for n, at in self.names.items()), f"{name} has no room"
        ctypes.memmove(self.names[name], b"\x48\xb8" + struct.pack("<Q", ctypes.cast(back, ctypes.c_void_p).value) + b"\xff\xe0", 12)

    def call(self, name, *args):
        """One of its functions past the runtime's way in, with r14 and r15 as 0: there is no bound for its stack."""
        if name not in self.made:
            code = bytes.fromhex("55 4889e5 53 4154 4155 4156 4157 4883ec08")    # keeps what C keeps; rsp is a multiple of 16
            for i in range(len(args) - 1, 5, -1):                                 # the arguments on the stack again
                code += b"\xff\x75" + bytes([16 + 8 * (i - 6)])
            assert len(args) <= 6 or len(args) % 2 == 0
            code += bytes.fromhex("4d31f6 4d31ff 48b8") + struct.pack("<Q", self.names[name]) + bytes.fromhex("ffd0 488d65d8 415f 415e 415d 415c 5b 5d c3")
            ctypes.memmove(self.stubs + self.used, code, len(code))
            self.made[name] = ctypes.CFUNCTYPE(ctypes.c_uint64, *[ctypes.c_uint64] * len(args))(self.stubs + self.used)
            self.used += 128
        return self.made[name](*args)

    INTEL = (0x756E6547, 0x49656E69, 0x6C65746E)

    def choose(self, words, signature, platform, revision, vendor=INTEL, longs=None):
        """`longs` is how many the assembly layer says there are, if that is not what it does say: the whole ones. What is after the file is 0, as it may be
        in the firmware's memory."""
        raw = words if isinstance(words, bytes) else struct.pack(f"<{len(words)}I", *words)
        at = self.file + self.room - (len(raw) + 3) // 4 * 4
        ctypes.memset(self.file + self.room - 4, 0, 4)
        ctypes.memmove(at, raw, len(raw))
        seen = (ctypes.c_uint32 * 6)(*vendor, signature, platform, revision)
        found = (ctypes.c_uint32 * 4)(*[0xEEEEEEEE] * 4)
        got = self.call("rv_microcode::rv_microcode_choose", at, len(raw) // 4 if longs is None else longs, len(raw), ctypes.addressof(seen), ctypes.addressof(found))
        return (got, *found)

    def report(self, size, came, signature, before, found, now, revisions, vendor=INTEL, refused=0):
        seen = (ctypes.c_uint32 * 6)(*vendor, signature, 0, before)
        found = (ctypes.c_uint32 * 4)(*found)
        all_ = (ctypes.c_uint32 * 512)(*revisions)
        self.said.clear()
        self.call("rv_microcode::rv_microcode_report", self.hw, size, came, ctypes.addressof(seen), ctypes.addressof(found), now, ctypes.addressof(all_), len(revisions), refused, 0)    # and one for a multiple of 16
        return self.said.decode()


SIG, OTHER = 0x000B06A2, 0x000906A3


def with_(words, at, value, sealed=True):
    out = list(words)
    out[at] = value
    return seal(out) if sealed else out


def local(elf, rounds, real):
    code = Code(elf)
    u = lambda revision, **k: update(SIG, revision, **k)
    table = lambda revision, rows, **k: update(OTHER, revision, table=rows, **k)

    def row(name, words, want, platform=0, revision=0x4100, vendor=Code.INTEL):
        got = code.choose(words, SIG, platform, revision, vendor)
        expect(f"{name}: {want}", got == want and (vendor != Code.INTEL or reference(words, SIG, platform, revision) == want), str(got))

    D = 0x12302026
    print("one file each, for signature 0xb06a2, platform 0, which runs revision 0x4100: (place of the data, revision, date, any, damaged)")
    row("a matching update that is newer", u(0x4200), (48, 0x4200, D, 1, 0))
    row("the same revision", u(0x4100), (0, 0x4100, D, 1, 0))
    row("an older one", u(0x4000), (0, 0x4000, D, 1, 0))
    row("sizes that are 0: 2048 bytes", u(0x4200, zero_sizes=True), (48, 0x4200, D, 1, 0))
    row("no file", [], (0, 0, 0, 0, 0))
    row("another processor's", update(OTHER, 0x9000), (0, 0, 0, 0, 0))
    row("another platform's", u(0x4200, flags=0xFE), (0, 0, 0, 0, 0))
    row("platform 7", u(0x4200, flags=0x80), (48, 0x4200, D, 1, 0), platform=7)
    row("flags 0, which name no platform", u(0x4200, flags=0), (0, 0, 0, 0, 0))
    row("a platform that there is not", u(0x4200), (0, 0, 0, 0, 0), platform=8, vendor=(1, 2, 3))
    row("AMD's processor", u(0x4200), (0, 0, 0, 0, 0), vendor=(0x68747541, 0x69746E65, 0x444D4163))
    row("AMD's container", [0x00414D44, 0, 32] + [0] * 1000, (0, 0, 0, 0, 1))
    row("the newest is the first of three", u(0x4300) + u(0x4200) + update(OTHER, 0x9000), (48, 0x4300, D, 1, 0))
    row("the newest is the second, of 3 KiB, after another's of 2", update(OTHER, 1, blocks=2) + u(0x4300, blocks=3) + u(0x4200), (2096, 0x4300, D, 1, 0))
    row("two of one revision: the first", u(0x4300) + u(0x4300, date=1), (48, 0x4300, D, 1, 0))
    row("a revision with bit 31 is older than any without", u(0x80004200) + u(0x4000), (0, 0x4000, D, 1, 0))
    row("and newer than a lower one of its kind", u(0x80004201), (48, 0x80004201, D, 1, 0), revision=0x80004200)
    row("one bit of the data is wrong", with_(u(0x4200), 100, u(0x4200)[100] ^ 1, False), (0, 0, 0, 0, 1))
    row("one bit of the revision", with_(u(0x4200), 1, 0x4201, False), (0, 0, 0, 0, 1))
    row("and an older good one is there", with_(u(0x4300), 100, 0, False) + u(0x4200), (1072, 0x4200, D, 1, 1))
    row("another processor's is damaged, which is no matter", with_(update(OTHER, 1), 100, 0, False) + u(0x4200), (1072, 0x4200, D, 1, 0))
    row("the last long is missing", u(0x4200)[:-1], (0, 0, 0, 0, 1))
    row("a header is cut off", u(0x4200) + u(0x4300)[:11], (48, 0x4200, D, 1, 1))
    z = seal(u(0x4300)[:-1] + [0])
    row("a file that ends in a long of zeros", z, (48, 0x4300, D, 1, 0))
    raw = struct.pack("<256I", *z)
    for n in (1, 2, 3, 4):
        row(f"and its last {n} bytes are missing", raw[:-n], (0, 0, 0, 0, 1))
        row("the same after one that is whole", struct.pack("<256I", *u(0x4200)) + raw[:-n], (48, 0x4200, D, 1, 1))
        row(f"{n} zeros too many", raw + bytes(n), (48, 0x4300, D, 1, 1))
        row(f"a file of {n} bytes", raw[:n], (0, 0, 0, 0, 1))
    for longs, its in ((255, raw + bytes(4)), (256, raw[:-1])):
        got = code.choose(its, SIG, 0, 0x4100, longs=longs)
        expect(f"{longs} longs are given of a file of {len(its)} bytes: nothing is chosen", got == (0, 0, 0, 0, 1), str(got))
    row("one long too many", u(0x4200) + [0], (48, 0x4200, D, 1, 1))
    row("the header's version is 2", with_(u(0x4200), 0, 2), (0, 0, 0, 0, 1))
    row("the loader's version is 2", with_(u(0x4200), 5, 2), (0, 0, 0, 0, 1))
    row("total size no multiple of 1024", with_(u(0x4200, blocks=2), 8, 2044), (0, 0, 0, 0, 1))
    row("total size 0", with_(u(0x4200), 8, 0), (0, 0, 0, 0, 1))
    row("total size of nearly 4 GiB", with_(u(0x4200), 8, 0xFFFFFC00), (0, 0, 0, 0, 1))
    row("data size no multiple of 4", with_(u(0x4200), 7, 975, False), (0, 0, 0, 0, 1))
    row("data larger than the whole", with_(u(0x4200) + u(1), 7, 1024 - 44, False), (0, 0, 0, 0, 1))
    row("data size of nearly 4 GiB", with_(u(0x4200), 7, 0xFFFFFFFC, False), (0, 0, 0, 0, 1))
    row("junk", [random.Random(5).getrandbits(32) for _ in range(5000)], (0, 0, 0, 0, 1))
    row("in the table: the second of three", table(0x4200, [(1, 255), (SIG, 1), (3, 255)]), (48, 0x4200, D, 1, 0))
    row("in the table, for another platform", table(0x4200, [(SIG, 0xFE)]), (0, 0, 0, 0, 0))
    t = table(0x4200, [(1, 255), (SIG, 1)])
    row("an entry's checksum is wrong", (lambda w: with_(with_(w, 255, w[255] ^ 1, False), 246, (w[246] - ((w[255] ^ 1) - w[255])) & M32, False))(t), (0, 0, 0, 0, 0))
    row("the table's checksum is wrong", with_(t, 246, t[246] ^ 1, False), (0, 0, 0, 0, 1))
    row("the table's count is one more than there is room for", with_(t, 245, 3, False), (0, 0, 0, 0, 0))
    row("the count is 0xffffffff", with_(t, 245, M32, False), (0, 0, 0, 0, 0))
    w = u(0x4200, table=[(OTHER, 1)])
    row("the header is right, but the table's count is not", with_(w, 248, 9, False), (0, 0, 0, 0, 1))
    row("a rest that is too short for a table", seal(with_(u(0x4200), 7, 1024 - 48 - 16, False)[:252]) + [0] * 4, (0, 0, 0, 0, 1))

    print(f"files made up by chance, {rounds} of them, against this script's own reading of the SDM")
    rng, wrong, kinds, last = random.Random(17), 0, {}, None
    for n in range(rounds):
        words = []
        for _ in range(rng.randrange(1, 6)):
            rows = [(rng.choice([SIG, OTHER, 7]), rng.choice([1, 2, 255, 0])) for _ in range(rng.choice([0, 0, 1, 2, 5]))]
            one = update(rng.choice([SIG, SIG, OTHER]), rng.choice([0x4000, 0x4100, 0x4101, 0x4200, 0x80000005, 0x7FFFFFFF, rng.getrandbits(32)]),
                         flags=rng.choice([1, 2, 255, 3]), blocks=rng.randrange(1, 4), table=rows, date=rng.getrandbits(32), zero_sizes=not rows and rng.random() < .1, seed=n)
            if rng.random() < .3:
                body = 12 + one[7] // 4 if one[7] else 512
                k = rng.choice([0, 1, 3, 4, 5, 6, 7, 8, rng.randrange(len(one)), min(body, len(one) - 1), min(body + 1, len(one) - 1), len(one) - 1])
                one = with_(one, k, rng.choice([one[k] ^ 1 << rng.randrange(32), 0, one[k] + 4 & M32, M32]), rng.random() < .5 and k < body and k not in (7, 4))
            words += one
        if rng.random() < .1:
            words = words[:rng.randrange(len(words))]
        words = struct.pack(f"<{len(words)}I", *words)
        if rng.random() < .15:
            words = words[:len(words) - rng.randrange(1, 4)] if rng.random() < .5 else words + bytes(rng.randrange(1, 4))
        platform, revision = rng.choice([0, 0, 1, 7]), rng.choice([0, 0x4100, 0x4200, 0x80000000, 0x7FFFFFFF])
        want, got = reference(words, SIG, platform, revision), code.choose(words, SIG, platform, revision)
        kinds[(want[0] != 0, want[3], want[4])] = kinds.get((want[0] != 0, want[3], want[4]), 0) + 1
        if got != want:
            wrong, last = wrong + 1, (n, got, want)
    expect(f"all the same ({', '.join(f'chosen {int(a)} any {b} damaged {c}: {k}' for (a, b, c), k in sorted(kinds.items()))})", wrong == 0, f"{wrong} differ, the last {last}")
    expect("each kind of answer came at least 20 times", len(kinds) == 6 and min(kinds.values()) >= 20, str(kinds))

    print("what the bootstrap processor says")
    f, same = (0x4200, D, 1, 0), lambda r: [r] * 4
    for name, args, there, not_there in [
        ("no file", (0, 1, SIG, 0x4100, (0, 0, 0, 0), 0, same(0)), ["processor signature 00000000000b06a2", "microcode revision 0000000000004100", "no microcode file"], ["updated to"]),
        ("another vendor", (9, 1, SIG, 0, (0, 0, 0, 0), 0, same(0), (1, 2, 3)), ["only updated on Intel's"], ["microcode revision"]),
        ("called off", (9, 0, SIG, 0x4100, (0, 0, 0, 0), 0, same(0)), ["not every processor came"], ["updated to", "damaged"]),
        ("nothing for it", (9, 1, SIG, 0x4100, (0, 0, 0, 0), 0x4100, same(0x4100)), ["no good microcode for this processor"], ["damaged", "another microcode"]),
        ("and damaged", (9, 1, SIG, 0x4100, (0, 0, 0, 1), 0x4100, same(0x4100)), ["no good microcode for this processor", "file is damaged"], []),
        ("nothing newer", (9, 1, SIG, 0x4200, f, 0x4200, same(0x4200)), ["the file has only 0000000000004200"], ["updated to"]),
        ("loaded", (9, 1, SIG, 0x4100, f, 0x4200, same(0x4200)), ["microcode revision 0000000000004100", "microcode updated to 0000000000004200"], ["did not take", "another microcode"]),
        ("loaded, and something else is damaged", (9, 1, SIG, 0x4100, (0x4200, D, 1, 1), 0x4200, same(0x4200)), ["file is damaged", "updated to 0000000000004200"], ["no good"]),
        ("not taken", (9, 1, SIG, 0x4100, f, 0x4100, same(0x4100)), ["did not take microcode 0000000000004200"], ["updated to"]),
        ("not taken, by three", (9, 1, SIG, 0x4100, f, 0x4100, same(0x4100), Code.INTEL, 3), ["did not take microcode 0000000000004200", "loads that were not taken 0000000000000003"], ["updated to"]),
        ("taken by the core's other processor, later", (9, 1, SIG, 0x4100, f, 0x4200, same(0x4200), Code.INTEL, 1), ["updated to 0000000000004200", "loads that were not taken 0000000000000001"], ["did not take", "another microcode"]),
        ("a file of 1 byte", (1, 1, SIG, 0x4100, (0, 0, 0, 1), 0x4100, same(0x4100)), ["file is damaged", "no good microcode"], ["no microcode file", "loads that"]),
        ("one processor of four differs", (9, 1, SIG, 0x4100, f, 0x4200, [0x4200, 0x4200, 0x4100, 0x4200]), ["updated to", "processors with another microcode 0000000000000001"], [])]:
        said = code.report(*args)
        expect(f"{name}: {' / '.join(there)}", all(t in said for t in there) and not any(t in said for t in not_there), said)

    if real:
        paths = [real] if os.path.isfile(real) else sorted(os.path.join(d, n) for d, _, ns in os.walk(real) for n in ns if re.fullmatch(r"[0-9a-f]{2}-[0-9a-f]{2}-[0-9a-f]{2}(_\w+)?", n))
        print(f"Intel's own files, only read: {len(paths)}")
        whole, asked, count = b"", 0, 0
        for path in paths:
            raw = open(path, "rb").read()
            words = struct.unpack(f"<{len(raw) // 4}I", raw)
            its, at, good = set(), 0, len(raw) % 1024 == 0
            while at < len(words):
                data, total = (words[at + 7], words[at + 8]) if words[at + 7] else (2000, 2048)
                rows = words[at + (48 + data) // 4:at + total // 4]
                its |= {(words[at + 3], words[at + 6])} | {rows[i:i + 2] for i in range(5, len(rows), 3)}
                at, count = at + total // 4, count + 1
            for signature, flags in its:
                for platform in range(8):
                    want = reference(words, signature, platform, 0)
                    good &= code.choose(raw, signature, platform, 0) == want and want[4] == 0 and want[3] == flags_of(its, signature) >> platform & 1
                    asked += 1
            whole += raw
            expect(f".{path}", good)
        expect(f"{count} updates, {asked} questions: each is found by the processors that it names, by no other platform, and none is damaged", True)
        if len(whole) <= code.room and len(paths) > 1:
            last = struct.unpack_from("<I", raw, 12)[0]
            start = time.monotonic()
            got = code.choose(whole, last, max(p for p in range(8) if flags_of(its, last) >> p & 1), 0)
            spent = time.monotonic() - start
            expect(f"all of them in one file of {len(whole)} bytes: revision {got[1]:#x} for {last:#x}, in {spent * 1000:.1f} ms", got[0] != 0 and got[4] == 0 and spent < 1)


def flags_of(its, signature):
    flags = 0
    for s, f in its:
        flags |= f if s == signature else 0
    return flags


# ---- QEMU.
def boot(out, name, tree=ROOT, efi="ratvisor.efi", file=None, smp="1", cpu="host", until=None, seconds=90):
    """Boots until one of the texts is there, and 1 s more; gives back what the serial port said."""
    run = f"{out}/{name}"
    os.makedirs(f"{run}/esp/EFI/ratvisor")
    if file == "directory":
        os.makedirs(f"{run}/esp/EFI/ratvisor/microcode.bin/x")
    elif file is not None:
        with open(f"{run}/esp/EFI/ratvisor/microcode.bin", "wb") as f:
            f.write(file if isinstance(file, bytes) else struct.pack(f"<{len(file)}I", *file))
    env = dict(os.environ, SMP=smp, CPU=cpu, EFI=efi, MEM="4096" if "shell" in efi else "1024")
    until = until or ["handing over to the next boot option", "booting without it", "ratvisor> "]
    q = subprocess.Popen([f"{tree}/tools/run-qemu.sh", run, "--timeout", str(seconds)], env=env, stdout=open(f"{run}/qemu.log", "w"), stderr=subprocess.STDOUT)
    said, end = "", time.monotonic() + seconds
    while time.monotonic() < end and q.poll() is None:
        time.sleep(.3)
        said = open(f"{run}/serial.log", errors="replace", newline="").read() if os.path.exists(f"{run}/serial.log") else ""
        if any(t in said for t in until):
            time.sleep(1)
            break
    q.terminate()
    q.wait()
    said = open(f"{run}/serial.log", errors="replace", newline="").read() if os.path.exists(f"{run}/serial.log") else ""
    shutil.rmtree(f"{run}/esp")
    os.unlink(f"{run}/vars.fd")
    return said


def cases(out, jobs, rows):
    """rows: (name, options of boot, texts that have to be there, texts that may not)."""
    with ThreadPoolExecutor(jobs) as pool:
        said = [pool.submit(boot, out, name, **options) for name, options, _, _ in rows]
        for (name, _, there, never), future in zip(rows, said):
            text = future.result()
            missing, wrong = [t for t in there if not re.search(t, text)], [t for t in never if re.search(t, text)]
            expect(f"{name}: {' / '.join(there)}", not missing and not wrong, f"missing {missing}, but there {wrong}; see {out}/{name}/serial.log")


STARTED, WITHOUT = "the firmware now runs as the guest", "not started|did not start"


def host():
    """The signature that the virtual processors have, which is this computer's."""
    text = open("/proc/cpuinfo").read()
    family, model, stepping = (int(re.search(rf"^{k}\s*: (\d+)$", text, re.M)[1]) for k in ("cpu family", "model", "stepping"))
    return (family - 15 << 20 if family > 15 else 0) | model >> 4 << 16 | min(family, 15) << 8 | (model & 15) << 4 | stepping


def short(words, missing):
    """An update whose last word is 0, without its last bytes: what is missing is no more than zeros."""
    words = seal(words[:-1] + [0])
    return struct.pack(f"<{len(words)}I", *words)[:len(words) * 4 - missing]


def qemu(out, jobs):
    sig = host()
    mine = lambda revision, **k: update(sig, revision, **k)
    keep, high = "host,ucode-rev=0x410000000000", 0x5000
    first = [rf"processor signature {sig:016x}\r", r"microcode revision 0000000000004100\r"]
    never = ["microcode updated to", WITHOUT]
    broken = with_(mine(high), 100, 0, False)
    rows = []
    for tag, more in (("1", dict(smp="1")), ("4", dict(smp="4"))):
        for name, file, there, but in [
            ("none", None, ["no microcode file, going on with the firmware's"], ["damaged"]),
            ("other", update(OTHER, high), ["no good microcode for this processor in the file"], ["damaged"]),
            ("damaged", broken, ["the microcode file is damaged", "no good microcode for this processor in the file"], []),
            ("older", mine(0x4000), ["not updated, the file has only 0000000000004000"], ["damaged"]),
            ("taken-not", update(OTHER, 1) + mine(high), ["the processor did not take microcode 0000000000005000", rf"loads that were not taken 000000000000000{tag}\r"], ["damaged", "another microcode"])]:
            rows.append((f"{name}-{tag}", dict(file=file, cpu=keep, **more), first + there + [STARTED], never + but))
    rows += [
        ("empty", dict(file=b"", cpu=keep), first + ["microcode.bin is there, but it is empty", "no microcode file", STARTED], never),
        ("one-byte", dict(file=b"\x01", cpu=keep), first + ["file is damaged", "no good microcode", STARTED], never + ["cannot be read"]),
        ("three-bytes", dict(file=b"\x01\0\0", cpu=keep), first + ["file is damaged", "no good microcode", STARTED], never + ["cannot be read"]),
        ("directory", dict(file="directory", cpu=keep), first + ["empty, too large, or cannot be read", "no microcode file", STARTED], never),
        ("short", dict(file=short(mine(high), 1), cpu=keep), first + ["file is damaged", "no good microcode for this processor in the file", STARTED], never + ["did not take"]),
        ("junk-tail", dict(file=struct.pack("<256I", *mine(high)) + b"xyz", cpu=keep), first + ["file is damaged", "did not take microcode 0000000000005000", STARTED], never),
        ("large", dict(file=update(OTHER, 1, blocks=1024) * 16 + mine(high), cpu=keep), first + ["did not take microcode 0000000000005000", STARTED], never + ["damaged"]),
        ("too-large", dict(file=bytes(65 << 20), cpu=keep), first + ["empty, too large", "no microcode file", STARTED], never),
        ("amd", dict(file=mine(high), cpu="EPYC-Rome,vendor=AuthenticAMD", smp="2"), ["only updated on Intel's processors", WITHOUT], ["microcode revision", "updated to", STARTED]),
        ("shell-none", dict(efi="ratvisor-shell.efi", cpu=keep), first + ["no microcode file", "ratvisor> "], never),
        ("shell-4", dict(efi="ratvisor-shell.efi", file=mine(high), smp="4", cpu=keep), first + ["did not take microcode 0000000000005000", "ratvisor> "], never)]
    cases(out, jobs, rows)


# ---- The same with made-up MSRs.
MODEL = """
/* Made up by tools/test-microcode.py, for the four instructions of `microcode`: a revision for each core, of which each two processors
 * by their APIC ID are, 0x4100 at the start. A load takes the revision of the update's header, and some time. It says ~ on the serial port, or ! if
 * another one of the same core is under way. The first MODEL_FIRST loads are not taken, by whichever core. */
model_wrmsr:
    cmp $0x79, %ecx
    jne 9f
    push %rbx
    push %rdi
    shl $32, %rdx
    lea (%rax,%rdx), %rdi
    mov $1, %eax
    cpuid
    shr $25, %ebx
    lea model_busy(%rip), %rcx
    mov $1, %eax
    xchg %eax, (%rcx,%rbx,4)
    test %eax, %eax
    mov $0x7e, %al
    mov $0x21, %ecx
    cmovnz %ecx, %eax
    push %rax
1:  mov $0x3fd, %edx
    in %dx, %al
    test $0x20, %al
    jz 1b
    pop %rax
    mov $0x3f8, %edx
    out %al, %dx
    rdtsc
    shl $32, %rdx
    lea 300000000(%rax,%rdx), %rcx
2:  pause
    rdtsc
    shl $32, %rdx
    or %rdx, %rax
    cmp %rcx, %rax
    jb 2b
    lea model_revision(%rip), %rcx
    mov -44(%rdi), %eax
    cmp $MODEL_REFUSES, %ebx
    je 3f
    cmpl $0, model_first(%rip)
    je 4f
    lock decl model_first(%rip)
    jmp 3f
4:  mov %eax, (%rcx,%rbx,4)
3:  lea model_busy(%rip), %rcx
    movl $0, (%rcx,%rbx,4)
    pop %rdi
    pop %rbx
9:  ret
model_rdmsr:
    xor %eax, %eax
    xor %edx, %edx
    cmp $0x8b, %ecx
    jne 9f
    push %rbx
    mov $1, %eax
    cpuid
    shr $25, %ebx
    lea model_revision(%rip), %rcx
    mov (%rcx,%rbx,4), %edx
    pop %rbx
9:  ret
model_revision:
    .fill 128, 4, 0x4100
model_busy:
    .fill 128, 4, 0
model_first:
    .long MODEL_FIRST
"""


def model_tree(out, name, refuses=99, first=0, edits=(), stub=()):
    """A copy of what is built, with another assembly layer, in which each of `edits` is made, and those of `stub` in the stub. Only these two are
    assembled again."""
    tree = f"{out}/tree-{name}"
    os.makedirs(f"{tree}/build")
    shutil.copytree(f"{ROOT}/boot", f"{tree}/boot")
    shutil.copytree(f"{ROOT}/tools", f"{tree}/tools")
    text = open(f"{tree}/boot/hv.S").read()
    head, rest = text.split('    .section .microcode, "awx"\n')
    part, tail = rest.split("    .text\n", 1)
    for op in ("wrmsr", "rdmsr"):
        assert part.count(f"\n    {op}\n") == 2 and len(re.findall(rf"\b{op}\b", re.sub(r"/\*.*?\*/", "", part, flags=re.S))) == 2
        part = part.replace(f"\n    {op}\n", f"\n    call model_{op}\n")
    # The made-up memory is in the image, so the layout is this copy's own; its size does not matter here.
    text = head + '    .section .microcode, "awx"\n' + part + MODEL.replace("MODEL_REFUSES", str(refuses)).replace(".long MODEL_FIRST", f".long {first}") + "    .text\n" + tail
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    open(f"{tree}/boot/hv.S", "w").write(text)
    loader = open(f"{tree}/boot/efi_stub.S").read()
    for old, new in stub:
        assert loader.count(old) == 1, old
        loader = loader.replace(old, new)
    open(f"{tree}/boot/efi_stub.S", "w").write(loader)
    build = open(f"{ROOT}/tools/build.sh").read()
    first, second = build.index("for crate in \"${crates[@]}\"; do"), build.index("# The stubs through which")
    objects = 'for crate in "${crates[@]}"; do objects+=($out/$crate.rts); done\n'
    open(f"{tree}/tools/build.sh", "w").write(build[:first] + objects + build[second:])
    for n in os.listdir(f"{ROOT}/build"):
        if n.endswith(".rts"):
            shutil.copy(f"{ROOT}/build/{n}", f"{tree}/build/{n}")
    subprocess.run(["bash", f"{tree}/tools/build.sh"], check=True, stdout=open(f"{tree}/build.log", "w"), stderr=subprocess.STDOUT)
    return tree


def model(out, jobs):
    sig = host()
    os.makedirs(out, exist_ok=True)
    at_entry = "    mov %rsp, D_FW_RSP(%r12)\n"
    refuse = at_entry + "    cmp $1, %rdi\n    mov $RV_NO_VECTORS, %eax\n    je refused_early\n"
    absent = at_entry + "    cmp $1, %rdi\n    mov $RV_BAD_INDEX, %eax\n    je back_to_firmware\n"
    last_look = "10: lea D_UCODE_NOW(%r12), %rdi\n    call see_microcode\n"
    opened = "    movabs $0x800000000000000e, %rax            /* EFI_NOT_FOUND */\n"
    read, told = "    mov %rsi, %rcx                              /* file->Read(file, &size, at) */\n", "    mov %rdi, 8(%rdx)\n    jmp 6f\n"
    trees = {
        "works": model_tree(out, "works"),
        "second-try": model_tree(out, "second-try", first=1),
        "open-error": model_tree(out, "open-error", stub=[(opened, "    movabs $0x8000000000000007, %rsi\n" + opened)]),
        "no-last-look": model_tree(out, "no-last-look", first=1, edits=[(last_look, "10:\n")]),
        "rounded-up": model_tree(out, "rounded-up", stub=[
            (read, "    lea -1(%rdi), %rdx\n    and $~3, %rdx\n    movl $0, (%rax,%rdx)\n" + read),
            (told, "    add $3, %rdi\n    and $~3, %rdi\n" + told)]),
        "core-1-fails": model_tree(out, "core-1-fails", refuses=1),
        "one-refuses": model_tree(out, "one-refuses", edits=[(at_entry, refuse)]),
        "one-absent": model_tree(out, "one-absent", edits=[(at_entry, absent)]),
        "no-turns": model_tree(out, "no-turns", edits=[("    cmp %ebp, %eax\n    je 4f\n    pause\n", "    jmp 4f\n    pause\n")]),
        "no-second-look": model_tree(out, "no-second-look", edits=[(
            "4:  lea D_UCODE_NOW(%r12), %rdi                 /* its core's other processor may have loaded it */\n    call see_microcode\n",
            "4:  mov D_UCODE(%r12), %rax\n    mov %rax, D_UCODE_NOW(%r12)\n    mov (D_UCODE + 8)(%r12), %rax\n    mov %rax, (D_UCODE_NOW + 8)(%r12)\n"
            "    mov (D_UCODE + 16)(%r12), %rax\n    mov %rax, (D_UCODE_NOW + 16)(%r12)\n")])}
    file = update(OTHER, 0x7000) + update(sig, 0x4200) + update(sig, 0x4300, blocks=2) + with_(update(sig, 0x4400), 50, 1, False)
    was, now = "microcode revision 0000000000004100\r", "microcode updated to 0000000000004300\r"
    threads = lambda n: f"{n},sockets=1,cores={n // 2},threads=2"

    pair, good = "2,sockets=1,cores=1,threads=2", struct.pack("<256I", *update(sig, 0x4300))

    def marks(text):
        return text.count("~"), text.count("!")

    rows = [
        ("one", "works", "1", [was, now, STARTED], ["another microcode"], (1, 0)),
        ("two-by-two", "works", threads(4), [was, now, "file is damaged", STARTED], ["another microcode"], (2, 0)),
        ("four-by-two", "works", threads(8), [was, now, STARTED], ["another microcode"], (4, 0)),
        ("core-1-fails", "core-1-fails", threads(4), [was, now, "loads that were not taken 0000000000000002\r", "processors with another microcode 0000000000000002\r", STARTED], [], (3, 0)),
        ("second-try", "second-try", pair, [was, now, "loads that were not taken 0000000000000001\r", STARTED], ["did not take", "another microcode"], (2, 0)),
        ("open-error", "open-error", "1", [was, "whether there is a microcode.bin cannot be found out", "no microcode file", STARTED], ["updated to", "damaged"], (0, 0)),
        ("ends-in-zeros", "works", "1", [was, now, STARTED], ["damaged"], (1, 0), short(update(sig, 0x4300), 0)),
        *[(f"short-{n}", "works", "1", [was, "file is damaged", "no good microcode", STARTED], ["updated to", "did not take"], (0, 0), short(update(sig, 0x4300), n)) for n in (1, 2, 3, 4)],
        ("short-after-good", "works", "1", [was, "file is damaged", now, STARTED], ["did not take"], (1, 0), good + short(update(sig, 0x4400), 1)),
        ("one-refuses", "one-refuses", threads(4), [was, "not updated: not every processor came", WITHOUT], ["updated to", STARTED], (0, 0)),
        ("one-absent", "one-absent", threads(4), [was, "not updated: not every processor came", WITHOUT], ["updated to", STARTED], (0, 0))]
    rows = [r if len(r) == 7 else (*r, file) for r in rows]
    controls = [
        ("control-no-last-look", "no-last-look", pair, lambda t: marks(t) == (2, 0) and "did not take microcode" in t and "another microcode 0000000000000001" in t,
         "without the last look the revisions that are said are old", file),
        ("control-rounded-up", "rounded-up", "1", lambda t: marks(t) == (1, 0) and "damaged" not in t, "with the size rounded up and zeros put in, a file that is cut off is loaded", short(update(sig, 0x4300), 1)),
        ("control-no-turns", "no-turns", threads(4), lambda t: marks(t)[1] > 0, "without the turns two of a core load at once", file),
        ("control-no-second-look", "no-second-look", threads(4), lambda t: marks(t)[0] == 4, "without the second look each core is loaded twice", file)]
    with ThreadPoolExecutor(jobs) as pool:
        go = lambda name, tree, smp, file: pool.submit(boot, out, name, tree=trees[tree], file=file, smp=smp, until=None if "control" not in name else ["updated to", "did not start"])
        first = [go(name, tree, smp, its) for name, tree, smp, *_, its in rows]
        second = [go(name, tree, smp, its) for name, tree, smp, *_, its in controls]
        for (name, _, _, there, never, count, _), future in zip(rows, first):
            text = future.result()
            missing, wrong = [t for t in there if not re.search(t, text)], [t for t in never if re.search(t, text)]
            expect(f"{name}: {' / '.join(t.strip(chr(92) + 'r') for t in there)}; {count[0]} loads",
                   not missing and not wrong and marks(text) == count, f"missing {missing}, but there {wrong}, loads and clashes {marks(text)}; see {out}/{name}/serial.log")
        for (name, _, _, shows, what, _), future in zip(controls, second):
            text = future.result()
            expect(f"{name}: {what}", shows(text), f"loads and clashes {marks(text)}")
    for tree in trees.values():
        shutil.rmtree(tree)


def main():
    a = sys.argv[1:]

    def option(name, default):
        if name not in a:
            return default
        i = a.index(name)
        value = a[i + 1]
        del a[i:i + 2]
        return value
    if a[:1] == ["--make"] and len(a) in (4, 5):
        words = update(int(a[2], 0), int(a[3], 0))
        if a[4:]:
            words = with_(words, 100, words[100] ^ 1, False)
        with open(a[1], "xb") as f:
            f.write(struct.pack(f"<{len(words)}I", *words))
        return
    elf, rounds, real, jobs = option("--elf", f"{ROOT}/build/hv.elf"), int(option("--rounds", "3000")), option("--real", None), int(option("--jobs", "4"))
    if a == ["--local"]:
        local(elf, rounds, real)
    elif len(a) == 2 and a[1] in ("--qemu", "--model") and not os.path.exists(a[0]):
        os.makedirs(a[0])
        {"--qemu": qemu, "--model": model}[a[1]](os.path.abspath(a[0]), jobs)
    else:
        sys.exit(__doc__)
    print(f"test-microcode.py: {checks - bad} ok, {bad} wrong")
    sys.exit(bad != 0)


main()
