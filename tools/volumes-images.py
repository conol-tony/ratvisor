#!/usr/bin/env python3
"""What saving, resuming, restoring and discarding a machine do to the inventory and its volumes: rv_volumes' own code, compiled and run as an
ordinary program over an area in a file. Each write and flush is written down, and after each of them the power is cut: whatever of the writes since the last
flush the drive kept, tools/inventory.py, which shares no code with ratvisor, has to find the graph from before or the one after, with the disks as they were.

usage: volumes-images.py OUT        (OUT: a new directory. Needs no KVM and no root.)"""
import functools
import hashlib
import multiprocessing
import os
import random
import struct
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import inventory

RATTLE = Path(os.environ.get("RATTLE_HOME", Path.home() / ".rattle"))
CHUNKS, AREA = 80, 0x1122334455667788
SECTORS = 132096 + CHUNKS * 512

HARNESS = r"""
use rv_volumes::*;

unsafe extern "C" {
    safe fn d_read(at: u64, to: &mut [u64]) -> u64;
    safe fn d_write(order: &Order<'_>) -> u64;
    safe fn d_flush() -> u64;
    safe fn script(graph: &mut Bank, draft: &mut Bank, buffer: &mut Buffer, refs: &mut [u32; 80], words: &mut [u64; 512], a: &mut [u64; 8]);
}

#[repr(C)]
#[derive(Drop)]
pub struct File {
    there: u64,
}

impl Store for File {
    ghost disk = { λ it. it };
    ghost promise = { λ _ _. it };

    fn sectors(&self) -> u64 {
        173056
    }

    fn read(&mut self, at: u64, to: &mut [u64]) -> bool {
        d_read(at, to) != 0
    }

    fn write(&mut self, order: &Order<'_>) -> bool {
        d_write(order) != 0
    }

    fn flush(&mut self) -> bool {
        d_flush() != 0
    }
}

fn change(what: Change) -> u64 {
    match what {
        Change::Made => 0,
        Change::Pending => 1,
        Change::Absent => 2,
        Change::Sealed => 3,
        Change::Partition => 4,
        Change::Large => 5,
        Change::Named => 6,
        Change::Room => 7,
        Change::Drive => 8,
    }
}

fn outcome(what: Outcome) -> u64 {
    match what {
        Outcome::Done => 0,
        Outcome::Refused => 1,
        Outcome::Full => 2,
        Outcome::Failed => 3,
    }
}

fn creation(what: Creation) -> u64 {
    match what {
        Creation::Created => 0,
        Creation::DriveFailed => 3,
        _ => 1,
    }
}

/// As rv_area's `publish` does it: checked in itself, against the one before and against the drive.
fn put(file: &mut File, seal: &mut Seal, graph: &mut Bank, draft: &Bank) -> u64 {
    if !good(draft, seal.area, seal.generation + 1) {
        return 10;
    }
    if !follows(graph, draft) {
        return 11;
    }
    if !matches!(settles(file, graph, draft), Fit::Right) {
        return 12;
    }
    if !matches!(fits(file, draft), Fit::Right) {
        return 13;
    }
    let did = outcome(publish(file, seal, draft));
    if did == 0 {
        let mut i: usize = 0;
        while i < 16384 {
            graph[i] = draft[i];
            i += 1;
        }
    }
    did
}

#[unsafe(no_mangle)]
pub extern "C" fn s_run(graph: &mut Bank, draft: &mut Bank, buffer: &mut Buffer, refs: &mut [u32; 80])
{
    let mut words = [0u64; 512];
    let mut a = [0u64; 8];
    script(graph, draft, buffer, refs, &mut words, &mut a);
}

#[unsafe(no_mangle)]
pub extern "C" fn s_do(op: u64, graph: &mut Bank, draft: &mut Bank, buffer: &mut Buffer, refs: &mut [u32; 80], words: &mut [u64; 512], a: &mut [u64; 8]) -> u64
{
    let mut file = File { there: 1 };
    let mut seal = Seal { area: 0, chunks: 0, generation: 0, sum: 0 };
    if op == 0 {
        // The drive is read again, as after a start: what holds, and how many maps lead to each chunk.
        let what = select(&mut file, &mut seal, graph);
        if matches!(what, Choice::Empty) {
            first_bank(graph, seal.area);
        } else if !matches!(what, Choice::Found) {
            return 20;
        }
        if !matches!(load(&mut file, refs, buffer), Outcome::Done) {
            return 21;
        }
        if !good(graph, seal.area, seal.generation) && seal.generation != 0 {
            return 22;
        }
        let mut i: usize = 0;
        while i < 16384 {
            draft[i] = graph[i];
            i += 1;
        }
        draft[3] = seal.generation + 1;
        a[0] = count_free(refs);
        return 0;
    }
    if op == 1 {
        draft[(a[0] % 16384) as usize] = a[1];
        return 0;
    }
    if op == 2 {
        return change(begin_save(draft, a[0], a[1], a[2], a[3], a[4], 1));
    }
    if op == 3 {
        return change(end_save(draft, a[0], a[1], a[2]));
    }
    if op == 4 {
        return change(consume(draft, a[0], 2));
    }
    if op == 5 {
        return change(discard(draft, a[0], 6));
    }
    if op == 6 {
        return change(begin_restore(draft, a[0], a[1], a[2], a[3], a[4], 3));
    }
    if op == 7 {
        let mut row = [0u64; 64];
        let mut i: usize = 0;
        while i < 64 {
            row[i] = words[i];
            i += 1;
        }
        return change(end_restore(draft, a[0], &row));
    }
    if op == 8 {
        return change(drop_root(draft, a[0], 6));
    }
    if op == 9 {
        let _ = select(&mut file, &mut seal, graph);
        return put(&mut file, &mut seal, graph, draft);
    }
    if op == 10 {
        // As rv_area's `build`: the volume of target a[0] of the BUILD that holds, with zeros or as a clone of a[1].
        let vol = refers(graph, 384 + a[0] % 4) - 1;
        let record = record_for(graph, 384 + a[0] % 4);
        if a[1] >= 128 {
            return if record[4] == 0 { creation(create(&mut file, vol, record[1], record[2], record[3], buffer)) } else { outcome(create_as(&mut file, vol, &record, buffer)) };
        }
        return if record[4] == 0 { creation(clone(&mut file, refs, a[1], vol, record[2], record[3], buffer)) } else { outcome(clone_as(&mut file, refs, a[1], vol, &record, buffer)) };
    }
    if op == 11 {
        return outcome(write(&mut file, refs, a[0], a[1], &words[..(a[2] % 9 * 64) as usize], buffer));
    }
    if op == 12 {
        return outcome(read(&mut file, a[0], a[1], &mut words[..(a[2] % 9 * 64) as usize]));
    }
    if op == 13 {
        return outcome(keep(&mut file));
    }
    if op == 14 {
        return outcome(delete(&mut file, refs, a[0], buffer));
    }
    if op == 15 {
        return good(draft, draft[2], draft[3]) as u64;
    }
    // The draft's word, for the test to look at.
    a[1] = draft[(a[0] % 16384) as usize];
    0
}
"""

START = r"""
typedef unsigned long u64;
typedef unsigned int u32;
extern void (*__init_array_start[])(void), (*__init_array_end[])(void);
void s_run(u64 *graph, u64 *draft, u64 *buffer, u32 *refs);
u64 s_do(u64 op, u64 *graph, u64 *draft, u64 *buffer, u32 *refs, u64 *words, u64 *a);
static long sys(long n, long a, long b, long c, long d) {
    register long r10 asm("r10") = d;
    long r; asm volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c), "r"(r10) : "rcx", "r11", "memory"); return r;
}
static int all(int out, void *at, u64 n) {
    for (u64 i = 0; i < n;) { long r = sys(out, out, (long)((char *)at + i), n - i, 0); if (r <= 0) return 0; i += r; }
    return 1;
}
void *memcpy(void *a, const void *b, u64 n) { void *r = a; asm volatile("rep movsb" : "+D"(a), "+S"(b), "+c"(n) :: "memory"); return r; }
void *memset(void *a, int c, u64 n) { void *r = a; asm volatile("rep stosb" : "+D"(a), "+c"(n) : "a"(c) : "memory"); return r; }
void exit(int n) { sys(60, n, 0, 0, 0); for (;;) {} }
#define NEVER(name) void name(void) { exit(97); }
NEVER(mprotect) NEVER(pthread_create) NEVER(pthread_detach) NEVER(pthread_self) NEVER(pthread_setspecific)
static char stack[0x100000] __attribute__((aligned(4096)));
static u64 thread[6];
int pthread_key_create(unsigned *key) { *key = 0; return 0; }
void *pthread_getspecific(void) { return thread; }
/* The area is descriptor 3, and what was done to it goes to 4: where from, how many sectors, and what; or -1 for a flush. */
#define DRIVE 173056
static int note(void *at, u64 n) { return sys(1, 4, (long)at, n, 0) == (long)n; }
struct order { u64 at; u64 *words; u64 n; };
u64 d_read(u64 at, u64 *to, u64 n) {
    if (n % 64 || at + n / 64 > DRIVE) exit(98);
    return sys(17, 3, (long)to, n * 8, at * 512) == (long)(n * 8);
}
u64 d_write(struct order *o) {
    u64 head[2] = {o->at, o->n / 64};
    if (o->n % 64 || !o->n || o->at + o->n / 64 > DRIVE) exit(98);
    if (!note(head, 16) || !note(o->words, o->n * 8)) exit(96);
    return sys(18, 3, (long)o->words, o->n * 8, o->at * 512) == (long)(o->n * 8);
}
u64 d_flush(void) { u64 head[2] = {-1ul, 0}; if (!note(head, 16)) exit(96); return 1; }
void script(u64 *graph, u64 *draft, u64 *buffer, u32 *refs, u64 *words, u64 *a) {
    u64 op, answer;
    while (all(0, &op, 8) && all(0, words, 4096) && all(0, a, 64)) {
        answer = s_do(op, graph, draft, buffer, refs, words, a);
        if (!all(1, &answer, 8) || !all(1, words, 4096) || !all(1, a, 64)) break;
    }
}
static u64 graph[16384], draft[16384], buffer[4096]; static u32 refs[80];
void t_main(void) {
    for (void (**f)(void) = __init_array_start; f < __init_array_end; f++) (*f)();
    s_run(graph, draft, buffer, refs); exit(0);
}
void t_begin(void) {
    u64 top = (u64)(stack + sizeof stack - 8);
    *(u64 *)top = (u64)stack + 4096;
    thread[1] = thread[4] = top;
    asm volatile("mov %0, %%rsp; call t_main" : : "r"(top - 8));
}
asm(".globl t_start\nt_start: and $-16, %rsp\n call t_begin\n hlt");
"""


def build(out):
    rattle, lib = str(RATTLE / "bin/rattle"), RATTLE / "toolchain/root/bazel-out/k8-fastbuild/bin/library/core"
    (out / "harness.rt").write_text(HARNESS)
    (out / "start.c").write_text(START)
    interfaces, bodies, objects = ["--interface", f"{lib}/core.rti", "--codegen-interface", f"{lib}/core.rtc"], [f"{lib}/core.rtg"], []
    run = lambda *a: subprocess.run([str(x) for x in a], check=True)
    for name, source in (("rv_volumes", ROOT / "crates/rv_volumes/src/lib.rt"), ("harness", out / "harness.rt")):
        at = out / name
        run(rattle, "interface", "--crate-name", name, "--output", f"{at}.rti", "--codegen-output", f"{at}.rtc", *interfaces, source)
        run(rattle, "bodies", "--crate-name", name, "--output", f"{at}.rtb", "--export-output", f"{at}.rtg", *interfaces, source)
        run(rattle, "object", "--crate-name", name, "--output", f"{at}.rts", f"{at}.rtb", *bodies)
        interfaces += ["--interface", f"{at}.rti", "--codegen-interface", f"{at}.rtc"]
        bodies.append(f"{at}.rtg")
        objects.append(f"{at}.rts")
    run(rattle, "imports", "--crate-name", "harness", "--output", out / "imports.o", *objects, f"{lib}/core.rts")
    run("gcc", "-c", "-O1", "-ffreestanding", "-fno-stack-protector", "-fno-pic", "-mno-red-zone", "-mgeneral-regs-only", "-o", out / "start.o", out / "start.c")
    run("ld", "-m", "elf_x86_64", "-static", "-nostdlib", "-z", "noexecstack", "-T", ROOT / "boot/hv.ld", "-e", "t_start", "-o", out / "images.image", out / "start.o", out / "imports.o")
    run(rattle, "link", "--unproved", "--crate-name", "harness", "--table-space", "65536", "--output", out / "images", "--image", out / "images.image", *objects, f"{lib}/core.rts")
    (out / "images").chmod(0o755)



# ---- The area, as a drive may have it after a cut: only the sectors that are not all zeros ----

ZERO = bytes(512)


class Sectors(dict):
    sectors = SECTORS

    def __missing__(self, at):
        return ZERO

    def read(self, at, count):
        return b"".join(self[at + i] for i in range(count))

    def put(self, at, data):
        for i in range(0, len(data), 512):
            self.sector(at + i // 512, data[i:i + 512])

    def sector(self, at, data):
        if data == ZERO:
            self.pop(at, None)
        else:
            self[at] = data


def words(data):
    return struct.unpack("<%dQ" % (len(data) // 8), data)


def pack(size, fields, seal=False):
    b = bytearray(size)
    for at, v in fields.items():
        b[at * 8:at * 8 + 8] = v if isinstance(v, bytes) else struct.pack("<Q", v)
    if seal:
        b[size - 8:] = struct.pack("<Q", inventory.crc(bytes(b)))
    return bytes(b)


def name2(text):
    raw = text.encode().ljust(16, b"\0")
    return struct.unpack("<QQ", raw)


def content(area, v):
    """What volume `v` holds: a digest, by its map alone."""
    h = hashlib.sha256()
    for n, entry in enumerate(words(area.read(1024 + v * 1024, 8))):
        chunk = [area[132096 + (entry - 1) * 512 + i] for i in range(512)] if entry else []
        for i, s in enumerate(chunk):
            if s != ZERO:
                h.update(struct.pack("<Q", n * 512 + i) + s)
    return h.hexdigest()[:16]


# The same bytes have the same CRC, and an area with the same sectors before its chunks is the same inventory: each is worked out once.
inventory.crc = functools.lru_cache(maxsize=4096)(inventory.crc)
known = {}


def read_inventory(area):
    key = frozenset((s, d) for s, d in area.items() if s < 132096)
    if key not in known:
        try:
            known[key] = inventory.Inventory(area)
        except inventory.Damaged as why:
            known[key] = why
    if isinstance(known[key], inventory.Damaged):
        raise known[key]
    return known[key]


def view(area):
    """What a start finds: the machines, images and volumes that one may name, and what each disk holds. It fails on anything malformed."""
    it = read_inventory(area)
    g = it.graph
    machines = {m["name"]: (m["slot"], n, m["mode"], content(area, g.bindings[m["volume"]]["number"]) if m["volume"] else m["disk"],
                            g.images[m["image"]]["name"] if m["image"] else None) for n, m in g.machines.items()}
    images = {i["name"]: (n, content(area, i["state"]), content(area, i["root"]) if i["root"] != 128 else None, i["seals"]) for n, i in g.images.items()}
    public = {r["name"]: content(area, v) for v, r in it.public().items()}
    return {"machines": machines, "images": images, "volumes": public}, g.pending


checks = failed = cuts = 0


def expect(what, got, want):
    global checks, failed
    checks += 1
    if got != want:
        failed += 1
        print(f"  no: {what}\n    got  {got}\n    want {want}")


class Code:
    """The compiled code with its drive, and the same drive as this program follows it, by what was written down."""

    def __init__(self, out, area):
        self.file, self.at = out / "area.img", 0
        with open(self.file, "wb") as f:
            f.truncate(SECTORS * 512)
            for s, data in area.items():
                f.seek(s * 512)
                f.write(data)
        self.kept, self.log = area, out / "log"
        # Descriptors 3 and 4 are what the program has them for.
        self.p = subprocess.Popen(["sh", "-c", 'exec 3<>"$1" 4>"$2"; exec "$0"', str(out.parent / "images"), str(self.file), str(self.log)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        expect("the area is taken", self(0), 0)

    def __call__(self, op, *a, data=b""):
        self.p.stdin.write(struct.pack("<Q", op) + data.ljust(4096, b"\0") + struct.pack("<8Q", *a, *[0] * (8 - len(a))))
        self.p.stdin.flush()
        got = self.p.stdout.read(8 + 4096 + 64)
        if len(got) != 4168:
            sys.exit(f"volumes-images.py: the code ended at operation {op} {a}, with status {self.p.wait()}")
        self.words, self.a = got[8:4104], struct.unpack("<8Q", got[4104:])
        return struct.unpack("<Q", got[:8])[0]

    def done(self):
        """What was written since this was last asked."""
        with open(self.log, "rb") as f:
            f.seek(self.at)
            raw = f.read()
        self.at += len(raw)
        i, found = 0, []
        while i < len(raw):
            at, n = struct.unpack_from("<QQ", raw, i)
            found.append(None if at == 2 ** 64 - 1 else (at, raw[i + 16:i + 16 + n * 512]))
            i += 16 + n * 512
        return found


def cut_everywhere(what, kept, log, old, new, rng):
    """After each write and flush of `log`: the drive has all that was flushed, and of what was written since any sectors, each as it was at one of the
    writes. Each such area is one from before the change or one from after it. Gives the area at the end."""
    global cuts
    seen, loose, now = {}, [], Sectors(kept)

    def one(area):
        global cuts
        key = frozenset(area.items())
        if key in seen:
            return
        cuts += 1
        try:
            found = view(area)[0]
        except inventory.Damaged as why:
            found = f"damaged: {why}"
        seen[key] = found
        if found not in (old, new):
            expect(f"{what}, cut {cuts}: the graph from before or after", found, "either")

    one(kept)
    for entry in log + [None]:
        if entry is None:
            kept, loose = Sectors(now), []
            one(kept)
            continue
        at, data = entry
        now.put(at, data)
        loose += [(at + i, data[i * 512:i * 512 + 512]) for i in range(len(data) // 512)]
        # All of it; the last write in part; and what was written since the flush in some other order.
        one(Sectors(now))
        long = len(data) // 512
        for some in [loose[:-long] + loose[len(loose) - long:][:long // 2], loose[-long:], loose[len(loose) - long // 2:] if long > 1 else []] \
                + [[s for s in loose if rng.random() < 0.5] for _ in range(3)]:
            area = Sectors(kept)
            for s, d in some:
                area.sector(s, d)
            one(area)
    global checks
    checks += 1
    expect(f"{what}: the end is the new graph", view(now)[0], new)
    return now


# ---- The start: a machine with a disk, one without, one with its partition and one that a switch has ----

ID = AREA
SIZE, ROOT_SECTORS, STATE = 2, 1536, (2 + 1) * 2048
PART = 0x6f72697372617476     # the first half of a slot's partition's GUID


def machine(slot, ident, name, disk=0, volume=0, sectors=0, **more):
    at = 64 + slot * 64
    return {at: ident, at + 1: slot, at + 2: SIZE, at + 3: 2, at + 4: name2(name)[0], at + 5: name2(name)[1], at + 8: disk, at + 9: volume, at + 10: sectors,
            at + 24: slot, at + 25: 1, **{at + int(k[1:]): v for k, v in more.items()}}


def begin(out):
    rows = {**machine(2, 1, "web", 2, 2, ROOT_SECTORS), **machine(3, 4, "bare"), **machine(4, 5, "part", 1, 0, 4096, w11=1, w26=PART, w27=4 << 56 | 0x80),
            **machine(5, 6, "big", w2=16384), **machine(6, 7, "net", w12=2, w13=3, w14=1, w15=10),
            4160: 3, 4161: name2("lan")[0], 6272: 2, 6273: 5, 6274: ROOT_SECTORS, 6275: name2("web")[0], 6276: name2("web")[1]}
    graph = pack(131072, {0: b"rvgraph1", 1: 1, 2: ID, 3: 1, 4: 8, 5: 5, 6: 1, 9: 1, **rows})
    area = Sectors()
    area.put(0, pack(512, {0: b"rvarea02", 1: CHUNKS, 2: ID, 3: 2}, True))
    area.put(1, pack(512, {0: b"rvsel001", 1: 1, 2: ID, 3: 1, 4: 1, 5: 256, 6: inventory.crc(graph), 8: CHUNKS}, True))
    area.put(192, graph)
    area.put(64 + 5, pack(512, {0: b"rvvolume", 1: ROOT_SECTORS, 2: name2("web")[0], 3: name2("web")[1]}))
    area.put(64 + 9, pack(512, {0: b"rvvolume", 1: 512, 2: name2("other")[0], 3: name2("other")[1]}))
    for v, chunk in ((5, 3), (9, 7)):
        area.put(1024 + v * 1024, pack(512, {0: chunk + 1}))
        area.put(132096 + chunk * 512, bytes([v]) * 4096)
    return Sectors({s: d for s, d in area.items() if d != ZERO})


MADE, PENDING, ABSENT, SEALED, PARTITION, LARGE, NAMED, ROOM = range(8)


class Machines:
    """What a user does, each as the shell is to do it, and what it has to leave, worked out from what was there."""

    def __init__(self, out):
        self.rng, self.area = random.Random(7), begin(out)
        self.code = Code(out, Sectors(self.area))
        self.now = view(self.area)[0]

    def step(self, what, new, *parts):
        """Each part is an operation of the code and has to say 0."""
        for op, *a in parts:
            data = b""
            if a and isinstance(a[-1], bytes):
                data = a.pop()
            expect(f"{what}: operation {op} {a}", self.code(op, *a, data=data), 0)
        self.area = cut_everywhere(what, self.area, self.code.done(), self.now, new, self.rng)
        self.now = new
        self.area = Sectors({s: d for s, d in self.area.items() if d != ZERO})
        # And a start takes it: the same graph, the same counts.
        expect(f"{what}: a start takes it", self.code(0), 0)
        used = len(inventory.Inventory(self.area).refs)
        expect(f"{what}: so many chunks are free", self.code.a[0], CHUNKS - used)

    def no(self, what, answer, op, *a, data=b""):
        """Refused, and the draft is as it was."""
        expect(f"{what}: operation {op} {a}", self.code(op, *a, data=data), answer)
        expect(f"{what}: nothing was written", [e for e in self.code.done() if e], [])
        before = self.bank()
        expect(f"{what}: the draft is as it was", [at for at in (4, 5, 9, 10, 12, 20, 24) if (self.code(16, at), self.code.a[1])[1] != words(before)[at]], [])

    def clean(self, *volumes):
        """CLEAN is ended: the volumes go, then no operation is pending."""
        return [(14, v) for v in volumes] + [(13,), (0,)] + [(1, at, 0) for at in range(12, 56)] + [(9,)]

    def write(self, name, volume, sector, fill):
        """A guest writes to its disk: that is no change of the graph, and what a cut leaves is either."""
        data = bytes([fill]) * 512
        expect(f"{name} writes", self.code(11, volume, sector, 1, data=data), 0)
        expect(f"{name} flushes", self.code(13), 0)
        for entry in self.code.done():
            if entry:
                self.area.put(*entry)
        self.area = Sectors({s: d for s, d in self.area.items() if d != ZERO})
        self.now = view(self.area)[0]

    def save(self, name, image, state, root, seed):
        slot, ident, mode, disk, _ = self.now["machines"][name]
        lo, hi = name2(image)
        next_id = struct.unpack("<Q", self.bank()[32:40])[0]
        body = [(11, state, s, 1, bytes([seed]) * 511 + bytes([s % 251])) for s in range(8, STATE, 509)]
        head = (11, state, 0, 8, bytes([seed + 1]) * 4096)
        # What the state is to hold, worked out here.
        want = Sectors()
        for _, _, s, n, data in body + [head]:
            want.put(s, data)
        h = hashlib.sha256()
        for s in sorted(want):
            h.update(struct.pack("<Q", s) + want[s])
        bare = root == 128
        new = {"machines": self.now["machines"] | {name: (slot, ident, "suspended", disk, image)},
               "images": self.now["images"] | {image: (next_id, h.hexdigest()[:16], None if bare else disk, ident)}, "volumes": self.now["volumes"]}
        self.step(f"save {name} as {image}", new, (2, slot, state, root, lo, hi), (9,), (0,), (10, 0, 128), *([] if bare else [(10, 1, self.number(name))]),
                  *body, (13,), head, (13,), (3, lo, hi, 0x12345678), (9,))
        image_row = next(at for at in range(7296, 15488, 64) if words(self.bank())[at] == next_id)
        expect(f"{image}: the CRC of the state's header", words(self.bank())[image_row + 15], 0x12345678)

    def bank(self):
        generation = struct.unpack("<Q", self.area[1][24:32])[0]
        return self.area.read(192 if generation % 2 else 448, 256)

    def number(self, name):
        g = inventory.Inventory(self.area).graph
        return next(g.bindings[m["volume"]]["number"] for m in g.machines.values() if m["name"] == name)

    def pair(self, image):
        return next([v for v in (i["state"], i["root"]) if v != 128] for i in inventory.Inventory(self.area).graph.images.values() if i["name"] == image)

    def without(self, image, **machines):
        return {"machines": self.now["machines"] | machines, "images": {k: v for k, v in self.now["images"].items() if k != image}, "volumes": self.now["volumes"]}

    def resume(self, name):
        slot, ident, mode, disk, image = self.now["machines"][name]
        pair = self.pair(image)
        self.step(f"resume {name}", self.without(image, **{name: (slot, ident, "ordinary", disk, None)}), (4, slot), (9,), *self.clean(*pair))

    def discard(self, image):
        ident, _, _, seals = self.now["images"][image]
        pair = self.pair(image)
        its = {n: (m[0], m[1], "ordinary", m[3], None) for n, m in self.now["machines"].items() if m[1] == seals}
        self.step(f"discard {image}", self.without(image, **its), (5, ident), (9,), *self.clean(*pair))

    def drop_root(self, name, volume):
        slot, ident, mode, disk, image = self.now["machines"][name]
        number = self.number(name)
        new = {"machines": self.now["machines"] | {name: (slot, ident, "branch only", "none", image)}, "images": self.now["images"],
               "volumes": {k: v for k, v in self.now["volumes"].items() if k != volume}}
        self.step(f"delete the sealed disk of {name}", new, (8, slot), (9,), *self.clean(number))

    def restore(self, image, name, volume, number, slot=None):
        """Onto the image's own machine, or with `slot` onto a new one there."""
        ident, _, root, seals = self.now["images"][image]
        lo, hi = name2(volume)
        g = inventory.Inventory(self.area).graph
        first = struct.unpack("<Q", self.bank()[32:40])[0]
        if slot is None:
            at, its = next((m["slot"], n) for n, m in g.machines.items() if n == seals)
            row = {0: its, 1: at}
            images = self.now["images"] | {image: self.now["images"][image][:3] + (0,)}
        else:
            at, its = slot, first + 1
            row = {k - 64 - slot * 64: v for k, v in machine(slot, its, name).items()}
            images = self.now["images"]
        begins = [] if root is None else [(6, ident, number, lo, hi, 64 if slot is None else slot), (9,), (0,), (10, 0, self.pair(image)[1])]
        if root is None and slot is not None:
            begins = [(1, 4, first + 2)]
        new = {"machines": self.now["machines"] | {name: (at, its, "ordinary", root or "none", None)}, "images": images,
               "volumes": self.now["volumes"] | ({volume: root} if root else {})}
        before = words(self.bank())[64 + at * 64:128 + at * 64]
        self.step(f"restore {image} as {name}", new, *begins, (0,) if root else (16, 0), (7, ident, pack(4096, row)), (9,))
        if slot is None:
            # What was given for the image's own machine is not taken: it has its ID, its port and its addresses still.
            after = words(self.bank())[64 + at * 64:128 + at * 64]
            expect(f"{name}: the same machine on the same port", [after[i] for i in (0, 1, 4, 5, *range(12, 26))], [before[i] for i in (0, 1, 4, 5, *range(12, 26))])


def refused(it):
    name = name2("saved")
    # What can't be saved, and why.
    it.no("no such machine", ABSENT, 2, 9, 20, 21, *name)
    it.no("no such place", ABSENT, 2, 64, 20, 21, *name)
    it.no("a partition", PARTITION, 2, 4, 20, 128, *name)
    it.no("too much memory", LARGE, 2, 5, 20, 128, *name)
    it.no("no name", NAMED, 2, 2, 20, 21, 0, 0)
    it.no("a bad name", NAMED, 2, 2, 20, 21, 0x41, 0)
    it.no("the state where a volume is", ROOM, 2, 2, 5, 21, *name)
    it.no("the root where a volume is", ROOM, 2, 2, 20, 5, *name)
    it.no("both in one", ROOM, 2, 2, 20, 20, *name)
    it.no("no root for a disk", ROOM, 2, 2, 20, 128, *name)
    it.no("a root without a disk", ROOM, 2, 3, 20, 21, *name)
    it.no("no such volume", ROOM, 2, 2, 128, 21, *name)
    it.no("nothing to end", PENDING, 3, *name, 1)
    # The machine that was being saved is not there any more: another has its place.
    expect("a save begins", it.code(2, 2, 20, 21, *name), 0)
    expect("for another machine", it.code(1, 15, 99), 0)
    expect("its end is refused", it.code(3, *name, 1), ABSENT)
    expect("the draft is loaded again", it.code(0), 0)
    expect("and nothing was written", [e for e in it.code.done() if e], [])
    it.no("a resume of one that is not suspended", SEALED, 4, 2)
    it.no("a resume of none", ABSENT, 4, 9)
    it.no("no such image", ABSENT, 5, 77)
    it.no("the ID 0 is no image's", ABSENT, 5, 0)
    it.no("a branch of none", ABSENT, 6, 77, 20, *name, 64)
    it.no("the disk of one that is not suspended", SEALED, 8, 2)


def in_place(it):
    """The first of the three overnight examples: it goes on in place, on its own disk."""
    name = name2("saved")
    it.save("web", "web", 20, 21, 0x31)
    ident = it.now["images"]["web"][0]
    it.no("saved twice", SEALED, 2, 2, 22, 23, *name)
    it.no("the same name", NAMED, 2, 3, 22, 128, *name2("web"))
    it.no("a new machine where one is", SEALED, 6, ident, 22, *name, 2)
    it.no("a branch into a volume that is there", ROOM, 6, ident, 5, *name, 64)
    it.no("a branch into the image's root", ROOM, 6, ident, 21, *name, 64)
    it.no("a branch with a name that is taken", NAMED, 6, ident, 22, *name2("web"), 64)
    it.no("a machine put where one is", SEALED, 7, ident, data=pack(4096, {0: 9, 1: 3}))
    it.no("a branch that was not begun", PENDING, 7, ident, data=pack(4096, {0: 9, 1: 9}))
    it.resume("web")
    it.write("web", it.number("web"), 3, 0x44)
    # Without a disk; and what one that is pending refuses.
    it.save("bare", "empty", 20, 128, 0x35)
    it.no("no disk to give up", ABSENT, 8, 3)
    it.resume("bare")


def beside(it):
    """The second: a branch beside it, twice, and both have what the image has, whatever the other does."""
    name = name2("saved")
    it.save("web", "web", 21, 20, 0x41)
    it.restore("web", "copy", "web-next", 23, slot=10)
    it.write("copy", it.number("copy"), 0, 0x55)
    it.restore("web", "again", "web-more", 24, slot=11)
    it.write("again", it.number("again"), 0, 0x56)
    expect("the image's root is as it was", it.now["images"]["web"][2], it.now["machines"]["web"][3])
    expect("the branches went their own ways", len({it.now["machines"][n][3] for n in ("web", "copy", "again")}), 3)
    # Its own machine on a new disk: the old one is nobody's, and the image is still there.
    it.restore("web", "web", "web-new", 25)
    expect("the old disk is still there", it.now["volumes"]["web"] == it.now["images"]["web"][2], True)
    it.no("its own machine again, which is not sealed any more", SEALED, 6, it.now["images"]["web"][0], 26, *name, 64)
    it.save("web", "second", 26, 27, 0x51)
    it.discard("second")
    it.discard("web")


def deleted(it):
    """The third: the disk is deleted, and its name used again."""
    name = name2("saved")
    it.save("web", "web", 20, 21, 0x61)
    it.drop_root("web", "web")
    ident = it.now["images"]["web"][0]
    it.no("the only image of a machine for branches", SEALED, 5, ident)
    it.no("a resume without its disk", SEALED, 4, 2)
    it.no("a save of what does not run", SEALED, 2, 2, 22, 23, *name)
    it.no("no disk to give up any more", SEALED, 8, 2)
    it.restore("web", "web", "web", 25)
    it.discard("web")


def diskless(it):
    """A machine without a disk: restored in place, and as another."""
    it.save("bare", "empty", 20, 128, 0x71)
    it.restore("empty", "bare-too", "", 0, slot=12)
    it.restore("empty", "bare", "", 0)
    it.discard("empty")


def broken(it):
    """What no save, resume or restore leaves: neither ratvisor nor inventory.py takes it, whichever single thing is wrong."""
    it.save("web", "web", 20, 21, 0x81)
    it.save("bare", "empty", 22, 128, 0x82)
    bank = words(it.bank())
    a, b = (next(at for at in range(7296, 15488, 64) if bank[at] == it.now["images"][n][0]) for n in ("web", "empty"))
    m, n = 64 + 2 * 64, 64 + 3 * 64
    cases = {
        "as it is": {}, "its name is another": {a + 1: name2("webs")[0]},
        "the image is not ready": {a + 16: 0}, "a state of another format": {a + 14: 2}, "a state that is too short": {a + 10: STATE - 1},
        "more memory than its state": {a + 12: SIZE + 1, m + 2: SIZE + 1}, "no processor": {a + 13: 0, m + 3: 0}, "too many processors": {a + 13: 65, m + 3: 65},
        "it seals nobody": {a + 17: 0, m + 6: 0, m + 7: 0}, "a root of nobody's disk, and it seals nobody": {a + 17: 0, m + 6: 0, m + 7: 0, a + 9: 0},
        "a root of nobody's disk": {a + 9: 0}, "a disk without a root": {a + 8: 128}, "a root without a size": {a + 11: 0},
        "made of another disk": {a + 9: 77}, "made of another machine": {a + 3: 77}, "made of a larger disk": {a + 11: ROOT_SECTORS + 1},
        "made with other memory": {a + 12: SIZE + 1, a + 10: STATE + 2048}, "made with other processors": {a + 13: 1},
        "it seals nobody, and the machine says that it is sealed": {a + 17: 0}, "it seals one that is not there": {a + 17: 77},
        "it seals one that is an ordinary one": {m + 6: 0, m + 7: 0}, "the machine names no image": {m + 7: 77}, "the machine names another's image": {m + 7: bank[b]},
        "for branches only, and there is no root": {n + 6: 2}, "for branches only, with a disk": {m + 6: 2}, "a third way to be": {n + 6: 3},
    }
    for what, edits in cases.items():
        right = 1 if what in ("as it is", "its name is another", "it seals nobody") else 0
        for at, v in edits.items():
            it.code(1, at, v)
        generation = bank[3]
        it.code(1, 3, generation)
        expect(f"{what}: ratvisor takes it", (it.code(15), it.code.a[0])[0], right)
        for at in edits:
            it.code(1, at, bank[at])
        graph = pack(131072, {i: v for i, v in enumerate(bank) if v} | edits)
        area = Sectors(it.area)
        area.put(192 if generation % 2 else 448, graph)
        area.put(1, pack(512, {i: v for i, v in enumerate(words(it.area[1])[:63]) if v} | {6: inventory.crc(graph)}, True))
        if right and edits:
            continue        # its volumes' records are not what is asked here
        try:
            view(area)
            took = 1
        except inventory.Damaged:
            took = 0
        expect(f"{what}: inventory.py takes it", took, right)


def scene(what):
    out, name = what
    out.mkdir()
    it = Machines(out)
    globals()[name](it)
    return name, checks, failed, cuts


def main(out):
    build(out)
    with multiprocessing.get_context("fork").Pool(4, maxtasksperchild=1) as pool:
        told = pool.map(scene, [(out / name, name) for name in ("refused", "in_place", "beside", "deleted", "diskless", "broken")], chunksize=1)
    for name, n, bad, places in told:
        print(f"  {name}: {n} checks, {bad} failed, {places} areas after a cut")
    print(f"volumes-images.py: {sum(e[1] for e in told)} checks, {sum(e[2] for e in told)} failed; {sum(e[3] for e in told)} areas after a cut")
    sys.exit(1 if any(e[2] for e in told) else 0)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    OUT = Path(sys.argv[1]).resolve()
    OUT.mkdir(parents=True)
    main(OUT)
