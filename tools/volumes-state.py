#!/usr/bin/env python3
"""How a saved machine's state gets to the drive and back: rv_area's own code, with rv_volumes and the assembly layer's primitives, compiled and run as an
ordinary program over an area in a file. Only what a drive does with a request (`ask`) is this test's own. It writes the state in windows and its header last,
reads it back, looks at each request that the drive got, has each of them fail in turn, cuts the power after each, and looks at what a machine that is
suspended can reach. tools/inventory.py, which shares no code with ratvisor, says what is on the drive.

usage: volumes-state.py OUT        (OUT: a new directory; run tools/build.sh first. Needs no KVM and no root.)"""
import hashlib
import importlib.util
import multiprocessing
import os
import random
import re
import struct
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import inventory
spec = importlib.util.spec_from_file_location("volumes_images", ROOT / "tools/volumes-images.py")
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)
from inventory import crc
Sectors, words, pack, name2, view, expect, cut_everywhere = (getattr(images, n) for n in "Sectors words pack name2 view expect cut_everywhere".split())
CHUNKS, SECTORS, SIZE, ROOT_SECTORS = images.CHUNKS, images.SECTORS, images.SIZE, images.ROOT_SECTORS
ALL = (SIZE + 1) * 2048       # the sectors of a state
READ, WRITE, FLUSH = 2, 1, 0
MADE, PENDING, ABSENT, SEALED, PARTITION, LARGE, NAMED, ROOM, DRIVE = range(9)
DONE, REFUSED, FULL, FAILED = range(4)

# In the copy of rv_area, what a drive is asked goes to this program.
ASK = r"""
unsafe extern "C" {
    safe fn d_ask(kind: u64, at: u64, bytes: u64) -> u64;
}

fn ask(hw: &Hw, slots: &mut Slots, kind: u64, at: u64, bytes: u64) -> bool {
    d_ask(kind, at, bytes) != 0
}

fn works(hw: &Hw, line: &mut Line) -> bool {
    true
}
"""

HARNESS = r"""
use rv_area::*;
use rv_hw::Hw;
use rv_volumes::{Change, Outcome};

unsafe extern "C" {
    safe fn script(hw: &Hw, disks: &mut Disks);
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

#[unsafe(no_mangle)]
pub extern "C" fn s_run(hw: &Hw)
{
    let mut disks = new_disks(hw);
    script(hw, &mut disks);
}

#[unsafe(no_mangle)]
pub extern "C" fn s_words(disks: &mut Disks, io: &mut [u64; 16384], out: bool)
{
    let mut i: usize = 0;
    while i < 16384 {
        if out {
            io[i] = disks.volumes.work.words[i];
        } else {
            disks.volumes.work.words[i] = io[i];
        }
        i += 1;
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn s_do(op: u64, hw: &Hw, disks: &mut Disks, io: &[u64; 16384], a: &mut [u64; 8]) -> u64
{
    if op == 0 {
        let found = find_inventory(disks, hw);
        a[0] = disks.volumes.closed;
        a[1] = if found { free_chunks(&disks.volumes) } else { 0 };
        return found as u64;
    }
    if op == 1 {
        return take_up(disks, hw) as u64;
    }
    if op == 2 {
        return put_state(disks, hw, a[0], a[1]) as u64;
    }
    if op == 3 {
        return change(end_saving(disks, hw, a[0], a[1]));
    }
    if op == 4 {
        return get_state(disks, hw, a[0], a[1], a[2]) as u64;
    }
    if op == 5 {
        return get_header(disks, hw, a[0]) as u64;
    }
    if op == 6 {
        return change(draft_save(disks, hw, a[0], a[1], a[2], a[3]));
    }
    if op == 7 {
        return outcome(publish_draft(disks, hw));
    }
    if op == 8 {
        return outcome(build(disks, hw, a[0], a[1]));
    }
    if op == 9 {
        return outcome(finish(disks, hw));
    }
    if op == 10 {
        return change(draft_branch(disks, hw, a[0], a[1], a[2], a[3], a[4]));
    }
    if op == 11 {
        let mut row = [0u64; 64];
        let mut i: usize = 0;
        while i < 64 {
            row[i] = io[i];
            i += 1;
        }
        return change(draft_branched(disks, a[0], &row));
    }
    if op == 12 {
        return change(draft_resume(disks, a[0], a[1]));
    }
    if op == 13 {
        return change(draft_discard(disks, a[0], a[1]));
    }
    if op == 14 {
        return change(draft_unrooted(disks, a[0], a[1]));
    }
    if op == 15 {
        return sealed_by(&disks.volumes.work.graph, a[0]);
    }
    if op == 16 {
        if a[1] == 1 {
            take_in(disks, hw, a[3], a[4]);
        }
        return serve(disks, hw, a[0] % 64, a[1], a[2], a[3], a[4]) as u64;
    }
    if op == 17 {
        let vm = a[0] % 64;
        a[1] = disks.of[vm as usize];
        a[2] = disk_sectors(hw, vm);
        a[3] = has_partition(disks, hw, vm) as u64;
        a[4] = bound(&disks.volumes.work.graph, vm);
        return 0;
    }
    if op == 18 {
        return is_hidden(&disks.volumes.work.graph, a[0]) as u64;
    }
    if op == 19 {
        return disks.volumes.work.graph[(a[0] % 16384) as usize];
    }
    if op == 20 {
        return disks.volumes.mounted as u64;
    }
    if op == 21 {
        return state_chunks(a[0] % 15361);
    }
    99
}
"""

START = r"""
#include "layout.h"
typedef unsigned char u8;
typedef unsigned long u64;
extern void (*__init_array_start[])(void), (*__init_array_end[])(void);
extern u64 rv_buffer[], area_memory[], rv_area[], rv_sectors[];
void s_run(void *hw);
void s_words(void *disks, u64 *io, u8 out);
u64 s_do(u64 op, void *hw, void *disks, u64 *io, u64 *a);
static long sys(long n, long a, long b, long c, long d, long e, long f) {
    register long r10 asm("r10") = d, r8 asm("r8") = e, r9 asm("r9") = f; long r;
    asm volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c), "r"(r10), "r"(r8), "r"(r9) : "rcx", "r11", "memory"); return r;
}
static void end(int n) { sys(231, n, 0, 0, 0, 0, 0); for (;;) {} }
static int all(int out, void *at, u64 n) {
    for (u64 i = 0; i < n;) { long r = sys(out, out, (long)((char *)at + i), n - i, 0, 0, 0); if (r <= 0) return 0; i += r; }
    return 1;
}
/* What else the assembly layer calls: nothing here gets there. */
void rv_main(void) { end(97); }
void rv_stopped(void) { end(97); }
/* The drive. The area is descriptor 3, and what was done to it goes to 4: where from, how many sectors, and what; or -1 for a flush. */
#define DRIVE SECTORS_HERE
#define SLOT (0x61000 + 31 * 0x20000)
static u64 asked, fail_at, fail_how;                /* the request that fails, from 1 on; a write that does may have done its first half */
static u64 *slot(void) { return (u64 *)((u8 *)rv_buffer[0] + SLOT); }
u64 d_ask(u64 kind, u64 at, u64 bytes) {
    u64 n = bytes / 512, head[2] = {at, n};
    int bad = ++asked == fail_at;
    if (kind == 0) {
        head[0] = -1ul; head[1] = 0;
        if (!bad && sys(1, 4, (long)head, 16, 0, 0, 0) != 16) end(96);
        return !bad;
    }
    if (!n || bytes % 512 || bytes > 0x20000 || at + n > DRIVE) end(98);
    if (kind == 2) return !bad && sys(17, 3, (long)slot(), bytes, at * 512, 0, 0) == (long)bytes;
    if (kind != 1) end(98);
    if (bad && !(n = fail_how ? (n + 1) / 2 : 0)) return 0;
    head[1] = n;
    if (sys(1, 4, (long)head, 16, 0, 0, 0) != 16 || sys(1, 4, (long)slot(), n * 512, 0, 0, 0) != (long)(n * 512)) end(96);
    return sys(18, 3, (long)slot(), n * 512, at * 512, 0, 0) == (long)(n * 512) && !bad;
}
static u64 io[16384], hw[8];
/* A machine's buffer, in which its requests' words are: that of the first slot after the shell's own. */
#define ITS 397312
void script(void *hw, void *disks) {
    u64 op, a[8], answer;
    while (all(0, &op, 8) && all(0, a, 64) && all(0, io, sizeof io)) {
        u64 *its = (u64 *)((u8 *)rv_buffer[0] + ITS);
        if (op == 100) { asked = 0; fail_at = a[0]; fail_how = a[1]; answer = 0; }
        else if (op == 101) answer = asked;
        else {
            for (int i = 0; op == 16 && i < 16384; i++) its[i] = io[i];
            s_words(disks, io, 0);
            answer = s_do(op, hw, disks, io, a);
            s_words(disks, io, 1);
            for (int i = 0; op == 16 && i < 16384; i++) io[i] = its[i];
        }
        if (!all(1, &answer, 8) || !all(1, a, 64) || !all(1, io, sizeof io)) break;
    }
}
static void fault(int signal, void *info, u64 *context) {
    static const char say[] = "a fault in the code\n"; sys(1, 2, (long)say, sizeof say - 1, 0, 0, 0); end(95);
}
static u8 *block;
void t_main(void) {
    u64 action[4] = {(u64)fault, 0x04000004, (u64)fault, 0};
    sys(13, 4, (long)action, 0, 8, 0, 0); sys(13, 11, (long)action, 0, 8, 0, 0); sys(13, 7, (long)action, 0, 8, 0, 0);
    rv_buffer[0] = sys(9, 0, 0x800000, 3, 0x4022, -1, 0);
    area_memory[0] = sys(9, 0, RV_WORK, 3, 0x4022, -1, 0);
    rv_area[0] = DRIVE;
    for (int vm = 1; vm < 64; vm++) rv_sectors[vm] = 4096;       /* the drive has a partition for each */
    for (void (**f)(void) = __init_array_start; f < __init_array_end; f++) (*f)();
    s_run(hw); end(0);
}
void t_begin(void) {
    u8 *b = (u8 *)((sys(9, 0, 2 * RV_CPU_BLOCK, 3, 0x4022, -1, 0) + RV_CPU_BLOCK - 1) & ~(RV_CPU_BLOCK - 1l));
    u64 top = (u64)b + RV_CPU_BLOCK - 8, *record = (u64 *)(b + CPU_DATA + 0x80);
    *(u64 *)top = (u64)b + CPU_STACK_LIMIT; record[1] = record[4] = top; block = b;
    asm volatile("mov %0, %%rsp; call t_main" : : "r"(top - 8));
}
asm(".globl t_start\nt_start: and $-16, %rsp\n call t_begin\n hlt");
"""
BELOW = "rv_hw rv_screen rv_serial rv_tables rv_setup rv_microcode rv_exit rv_volumes rv_state rv_switch rv_nvme rv_usb".split()


def build(out):
    rattle, lib = str(images.RATTLE / "bin/rattle"), images.RATTLE / "toolchain/root/bazel-out/k8-fastbuild/bin/library/core"
    made = ROOT / "build"
    source = (ROOT / "crates/rv_area/src/lib.rt").read_text()
    for name in ("ask", "works"):
        source, n = re.subn(rf"^fn {name}\(", f"fn {name}_a_drive(", source, flags=re.M)
        if n != 1:
            sys.exit(f"volumes-state.py: rv_area has no {name} of its own")
    (out / "area").mkdir()
    (out / "area/lib.rt").write_text(source + ASK)
    (out / "harness.rt").write_text(HARNESS)
    (out / "start.c").write_text(START.replace("SECTORS_HERE", str(SECTORS)))
    interfaces, bodies = ["--interface", f"{lib}/core.rti", "--codegen-interface", f"{lib}/core.rtc"], [f"{lib}/core.rtg"]
    for name in BELOW:
        interfaces += ["--interface", f"{made}/{name}.rti", "--codegen-interface", f"{made}/{name}.rtc"]
        bodies.append(f"{made}/{name}.rtg")
    objects = [f"{made}/{name}.rts" for name in BELOW]
    run = lambda *a: subprocess.run([str(x) for x in a], check=True)
    for name, source in (("rv_area", out / "area/lib.rt"), ("harness", out / "harness.rt")):
        at = out / name
        run(rattle, "interface", "--crate-name", name, "--output", f"{at}.rti", "--codegen-output", f"{at}.rtc", *interfaces, source)
        run(rattle, "bodies", "--crate-name", name, "--output", f"{at}.rtb", "--export-output", f"{at}.rtg", *interfaces, source)
        run(rattle, "object", "--crate-name", name, "--output", f"{at}.rts", f"{at}.rtb", *bodies)
        interfaces += ["--interface", f"{at}.rti", "--codegen-interface", f"{at}.rtc"]
        bodies.append(f"{at}.rtg")
        objects.append(f"{at}.rts")
    run(rattle, "imports", "--crate-name", "harness", "--output", out / "imports.o", *objects, f"{lib}/core.rts")
    run("gcc", "-c", "-O1", "-ffreestanding", "-fno-stack-protector", "-fno-pic", "-mno-red-zone", "-mgeneral-regs-only", f"-I{ROOT}/boot", "-o", out / "start.o", out / "start.c")
    run("objcopy", *(f"--globalize-symbol={n}" for n in ("rv_buffer", "area_memory", "rv_area", "rv_sectors")), made / "hv.o", out / "hv.o")
    run("ld", "-m", "elf_x86_64", "-static", "-nostdlib", "-z", "noexecstack", "--no-warn-rwx-segments", "-T", ROOT / "boot/hv.ld", "-e", "t_start", "-o", out / "state.image", out / "hv.o", out / "start.o", out / "imports.o")
    run(rattle, "link", "--unproved", "--crate-name", "harness", "--table-space", "65536", "--output", out / "state", "--image", out / "state.image", *objects, f"{lib}/core.rts")
    (out / "state").chmod(0o755)


class Code(images.Code):
    """The compiled code with its drive (`done` is what was written since it was last asked)."""

    def __init__(self, out, area):
        out.mkdir(exist_ok=True)
        self.file, self.log, self.at = out / "area.img", out / "log", 0
        with open(self.file, "wb") as f:
            f.truncate(SECTORS * 512)
            for s, data in area.items():
                f.seek(s * 512)
                f.write(data)
        self.p = subprocess.Popen(["sh", "-c", 'exec 3<>"$1" 4>"$2"; exec "$0"', str(PROGRAM), str(self.file), str(self.log)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def __call__(self, op, *a, data=b""):
        self.p.stdin.write(struct.pack("<9Q", op, *a, *[0] * (8 - len(a))) + data.ljust(131072, b"\0"))
        self.p.stdin.flush()
        got = self.p.stdout.read(72 + 131072)
        if len(got) != 72 + 131072:
            sys.exit(f"volumes-state.py: the code ended at operation {op} {a}, with status {self.p.wait()}")
        self.a, self.words = struct.unpack("<8Q", got[8:72]), got[72:]
        return struct.unpack("<Q", got[:8])[0]

    def asked(self):
        """How many requests the drive got since `fail`."""
        return self(101)

    def fail(self, at=0, half=0):
        self(100, at, half)

    def end(self):
        self.p.stdin.close()
        self.p.wait()
        self.file.unlink()
        self.log.unlink()

    def sectors(self):
        """What the file holds, read by this program."""
        area = Sectors()
        with open(self.file, "rb", buffering=0) as f:
            at = 0
            while True:
                try:
                    at = os.lseek(f.fileno(), at, os.SEEK_DATA) // 512 * 512
                except OSError:
                    return area
                f.seek(at)
                area.put(at // 512, f.read(65536))
                at += 65536


def state_of(rng):
    """A state's sectors: something in each window, and in the first and last sector that it may be in."""
    data = bytearray(ALL * 512)
    for s in {8, 9, 255, 256, 263, 264, 511, 512, ALL - 257, ALL - 256, ALL - 1, *(rng.randrange(8, ALL) for _ in range(40))}:
        data[s * 512:s * 512 + 512] = rng.randbytes(512)
    data[:4096] = rng.randbytes(4096)
    return bytes(data)


def content_of(data, sectors=ALL):
    h = hashlib.sha256()
    for s in range(sectors):
        if data[s * 512:s * 512 + 512] != bytes(512):
            h.update(struct.pack("<Q", s) + data[s * 512:s * 512 + 512])
    return h.hexdigest()[:16]


def wrote(code):
    """What it wrote since that was last asked, without the flushes."""
    return [e for e in code.done() if e]


def start(out, area):
    """A start: the inventory is found and each machine gets its disk. What was written is empty then."""
    code = Code(out, area)
    expect("the area is mounted", code(0), 1)
    expect("the machines get their disks", code(1), 1)
    expect("and nothing was written", wrote(code), [])
    code.fail()
    return code


def begun(code, slot, name, number):
    """The save of the machine in that place is begun, and its two volumes are made."""
    expect("a save", (code(6, slot, *name2(name), 1), code(7)), (MADE, DONE))
    expect("its state's volume", code(8, 0, 128), DONE)
    if number is not None:
        expect("its root", code(8, 1, number), DONE)


def windows(code, data, order=None):
    for s in order or [8, *range(256, ALL, 256)]:
        n = 248 if s == 8 else 256
        expect(f"the window at sector {s}", code(2, s, n, data=data[s * 512:(s + n) * 512]), 1)


def row_of(code, ident):
    return next((at for at in range(7296, 15488, 64) if code(19, at) == ident), 0)


# ---- What is written, and when ----

def written(out):
    rng = random.Random(3)
    area = images.begin(out)
    data = state_of(rng)
    before = view(area)[0]
    code = start(out / "it", area)
    for sector, count in ((8, 1), (8, 256)):
        expect(f"no state is being made: a window at {sector}", (code(2, sector, count), code.asked()), (0, 0))
    expect("nor one ended", (code(3, *name2("night")), code.asked()), (DRIVE, 0))
    begun(code, 2, "night", 5)
    ident = 8
    made = code.done()
    old = dict(area)
    now = Sectors(area)
    for e in made:
        if e:
            now.put(*e)
    code.fail()
    # What is no window of a state's: the drive is asked for nothing.
    for sector, count in ((0, 8), (7, 2), (0, 256), (ALL, 1), (ALL - 1, 2), (ALL - 255, 256), (8, 0), (8, 257), (2 ** 63, 1), (2 ** 64 - 1, 2), (8, 2 ** 64 - 1)):
        expect(f"no window: {count} from {sector}", (code(2, sector, count, data=data[:131072]), code.asked()), (0, 0))
    expect("it is not to be read yet", (code(4, ident, 8, 8), code(5, ident), code.asked()), (0, 0, 0))
    windows(code, data)
    state = code(19, 24) - 1
    body = code.done()
    expect("the volume of the state", 0 <= state < 128, True)
    its = {(e - 1) * 512 + 132096 for e in words(now.read(1024 + state * 1024, 8)) if e}
    for e in body:
        if e:
            now.put(*e)
    its |= {(e - 1) * 512 + 132096 for e in words(now.read(1024 + state * 1024, 8)) if e}
    # Sectors 1024.. are the volumes' maps, and a state's chunks are none of another's.
    stray = [e[0] for e in body if e and not (1024 + state * 1024 <= e[0] < 2048 + state * 1024 or any(c <= e[0] and e[0] + len(e[1]) // 512 <= c + 512 for c in its))]
    expect("the windows reached just that volume", stray, [])
    expect("the header's place is empty still", now.read(min(its), 8) == bytes(4096) or images.content(now, state) == content_of(bytes(4096) + data[4096:]), True)
    code.fail()
    lo, hi = name2("night")
    expect("the end of it", code(3, lo, hi, data=data[:4096]), MADE)
    last = code.done()
    kinds = ["flush" if e is None else "bank" if 192 <= e[0] < 704 else "selector" if e[0] in (1, 2) else "state" if any(c <= e[0] < c + 512 for c in its) else e[0] for e in last]
    first_bank, chosen = kinds.index("bank"), kinds.index("selector")
    expect("first a flush, then the header, then a flush, and only then the inventory, which has a flush before it too", (kinds[:first_bank], "state" in kinds[first_bank:]), (["flush", "state", "flush", "flush"], False))
    expect("the header is one write of 8 sectors, where the state begins", (len(last[1][1]), last[1][1] == data[:4096]), (4096, True))
    expect("the bank is flushed before the selector says so, and that after it", ("flush" in kinds[first_bank:chosen], kinds[-1]), (True, "flush"))
    at = row_of(code, ident)
    expect("the row has the header's CRC", code(19, at + 15), crc(data[:4096]))
    root = before["machines"]["web"][3]
    slot, number = before["machines"]["web"][:2]
    new = {"machines": before["machines"] | {"web": (slot, number, "suspended", root, "night")},
           "images": {"night": (ident, content_of(data), root, number)}, "volumes": before["volumes"]}
    end = cut_everywhere("a save", Sectors(old), made + body + last, before, new, rng)
    expect("no other volume's sectors were touched", [s for s in old if s >= 132096 and end[s] != old[s]], [])
    code.end()
    return end, data, ident, state


# ---- And read back ----

def read(out):
    area, data, ident, state = written(out)
    code = start(out / "back", area)
    for s, n in ((0, 8), (0, 256), (8, 248), (100, 256), (ALL - 256, 256), (ALL - 1, 1), (511, 2)):
        expect(f"{n} sectors from {s}", (code(4, ident, s, n), code.words[:n * 512] == data[s * 512:(s + n) * 512]), (1, True))
    expect("the header", (code(5, ident), code.words[:4096] == data[:4096]), (1, True))
    code.fail()
    for a in ((ident, ALL, 1), (ident, ALL - 1, 2), (ident, 0, 0), (ident, 0, 257), (ident, 2 ** 64 - 1, 2), (ident + 1, 0, 8), (0, 0, 8), (1, 0, 8)):
        expect(f"nothing to read: {a}", (code(4, *a), code.asked()), (0, 0))
    for other in (ident + 1, 0, 1):
        expect(f"no header: {other}", (code(5, other), code.asked()), (0, 0))
    expect("nothing was written", wrote(code), [])
    code.fail(1)
    expect("a read that the drive fails", (code(4, ident, 0, 8), code(20)), (0, 0))
    expect("and none after it, until it was looked at again", (code(4, ident, 0, 8), code(5, ident)), (0, 0))
    expect("then it is there", (code(0), code(5, ident)), (1, 1))
    chunk = 132096 + (words(area.read(1024 + state * 1024, 8))[0] - 1) * 512
    code.end()
    # One bit of the header, wherever it is; and one of what comes after it, which the header's own CRCs are for.
    for bit in (0, 7, 4095 * 8, 2047 * 8 + 3, 2048 * 8, 20000):
        bad = Sectors(area)
        head = bytearray(bad.read(chunk, 8))
        head[bit // 8] ^= 1 << bit % 8
        bad.put(chunk, bytes(head))
        code = start(out / "bit", bad)
        expect(f"the header with bit {bit} another", code(5, ident), 0)
        expect("it is said by the header alone: its sectors are to be read", code(4, ident, 0, 8), 1)
        code.end()
    bad = Sectors(area)
    bad.put(chunk + 8, bytes(512))
    code = start(out / "bit", bad)
    expect("the header where only what follows is another", code(5, ident), 1)
    code.end()


# ---- Each request of the end fails, in turn ----

def failing(out):
    rng = random.Random(4)
    area, data = images.begin(out), state_of(rng)
    code = start(out / "it", area)
    begun(code, 2, "night", 5)
    windows(code, data)
    middle = code.sectors()
    code.end()
    before = view(middle)[0]
    lo, hi = name2("night")
    ends = set()
    for half in (0, 1):
        at = 1
        while True:
            code = start(out / f"end{half}", middle)
            code.fail(at, half)
            did = code(3, lo, hi, data=data[:4096])
            if code.asked() < at:
                expect("without a failure it is made", did, MADE)
                after = view(code.sectors())[0]
                code.end()
                break
            log = code.done()
            expect(f"request {at} fails", (did, code(20)), (DRIVE, 0))
            flushes = [i for i, e in enumerate(log) if e is None]
            told = [i for i, e in enumerate(log) if e and e[0] in (1, 2)]
            expect(f"request {at} fails: no selector before the header is kept", [i for i in told if len([f for f in flushes if f < i]) < 2], [])
            found = view(code.sectors())[0]
            ends.add("before" if found == before else "after" if found["images"] else "neither")
            # The drive works again: it is found as it is, and if it was not over, it is ended now.
            expect(f"request {at} failed: it is found again", (code(0), code(1)), (1, 1))
            if found == before:
                expect(f"request {at} failed: it is ended then", code(3, lo, hi, data=data[:4096]), MADE)
            again = view(code.sectors())[0]
            expect(f"request {at} failed: a whole image", (again["images"]["night"][1], again["machines"]["web"][2]), (content_of(data), "suspended"))
            code.end()
            at += 1
        expect("there was something to fail", at > 5, True)
    expect("it is as before the save, or after it", ends <= {"before", "after"} and "before" in ends, True)
    # A window that fails is not said to be written, wherever it does.
    for at in range(1, 12):
        code = start(out / "window", area)
        begun(code, 2, "night", 5)
        code.fail(at)
        did = code(2, 8, 248, data=data[4096:131072])
        if code.asked() < at:
            expect("a window without a failure", did, 1)
            code.end()
            break
        expect(f"a window whose request {at} fails", (did, code(20)), (0, 0))
        code.end()


# ---- What a machine that is suspended can reach ----

def sealed(out):
    area = images.begin(out)
    code = start(out / "it", area)
    ITS = 397312
    disk = lambda vm: (code(17, vm), code.a[1:5])[1]
    expect("a machine with a volume", disk(2), (6, ROOT_SECTORS, 0, 6))
    expect("one with its partition", disk(4), (0, 4096, 1, 0))
    expect("one without", disk(3), (0, 0, 0, 0))
    mark = bytes([0x5a]) * 512
    expect("it writes", code(16, 2, WRITE, 20, 512, ITS, data=mark), 1)
    expect("it reads that", (code(16, 2, READ, 20, 512, ITS), code.words[:512] == mark), (1, True))
    expect("it flushes", code(16, 2, FLUSH, 0, 0, ITS), 1)
    expect("nobody's disk is sealed", [v for v in range(128) if code(15, v) != 64], [])
    rng = random.Random(5)
    data = state_of(rng)
    begun(code, 2, "night", 5)
    # What the operation makes is nobody's from the start.
    state, root = code(19, 24) - 1, code(19, 32) - 1
    expect("its volumes are hidden while they are made", [v for v in range(128) if code(18, v)], sorted((state, root)))
    windows(code, data)
    expect("until it is over the machine has its disk", disk(2), (6, ROOT_SECTORS, 0, 6))
    expect("the end", code(3, *name2("night"), data=data[:4096]), MADE)
    expect("its volumes are hidden", [v for v in range(128) if code(18, v)], sorted((state, root)))
    expect("and its disk is sealed, no other", [(v, code(15, v)) for v in range(130) if code(15, v) != 64], [(5, 2)])
    held = code.sectors()
    for when in ("before the machines are gone through", "after it"):
        code.done()
        code.fail()
        for kind, sector, long in ((READ, 0, 512), (READ, 20, 131072), (WRITE, 0, 512), (WRITE, 20, 512), (FLUSH, 0, 0)):
            expect(f"{when}: request {kind} of a machine that is suspended", (code(16, 2, kind, sector, long, ITS, data=mark), code.asked()), (0, 0))
        expect(f"{when}: nothing was written", wrote(code), [])
        expect("the machines are gone through", code(1), 1)
        expect("it has no disk: no volume, and not the partition for its number", disk(2), (0, 0, 0, 0))
    expect("the others have what they had", (disk(4), disk(3)), ((0, 4096, 1, 0), (0, 0, 0, 0)))
    expect("its disk is as it was", code.sectors() == held, True)
    # One without a disk is suspended too: it finds no partition either. And after a start it is the same.
    expect("the pending operation is over", code(19, 12), 0)
    begun(code, 3, "bare-night", None)
    windows(code, data)
    expect("the end of that", (code(3, *name2("bare-night"), data=data[:4096]), code(1)), (MADE, 1))
    now = code.sectors()
    code.end()
    code = start(out / "again", now)
    expect("after a start", (disk(2), disk(3), disk(4)), ((0, 0, 0, 0), (0, 0, 0, 0), (0, 4096, 1, 0)))
    expect("the sealed disk after a start", code(15, 5), 2)
    code.end()


def last(out):
    """The machine in the last place has a volume, and may have its number's partition when it has none; it is suspended."""
    area = images.begin(out)
    graph = {i: v for i, v in enumerate(words(area.read(192, 256))) if v} | images.machine(63, 8, "last", 2, 9, 512, w11=1)
    graph |= {4: 10, 5: 6, 9: 2, 6280: 9, 6281: 9, 6282: 512, 6283: name2("other")[0], 6284: name2("other")[1]}
    bank = pack(131072, graph)
    area.put(192, bank)
    area.put(1, pack(512, {i: v for i, v in enumerate(words(area[1])[:63]) if v} | {6: crc(bank)}, True))
    code = start(out / "it", area)
    begun(code, 63, "night", 9)
    data = state_of(random.Random(9))
    windows(code, data)
    expect("the end", (code(3, *name2("night"), data=data[:4096]), code(1)), (MADE, 1))
    expect("its disk is sealed, no other", [(v, code(15, v)) for v in range(130) if code(15, v) != 64], [(9, 63)])
    expect("it has none, and the first has its own", (code(17, 63), code.a[1:5], code(17, 2), code.a[1:5]), (0, (0, 0, 0, 0), 0, (6, ROOT_SECTORS, 0, 6)))
    code.end()


# ---- Room ----

def room(out):
    first = images.begin(out)
    need = 4 + 4 * SIZE
    for mib, chunks in ((1, 8), (2, 12), (512, 2052), (15360, 61444)):
        code = start(out / "sum", first)
        expect(f"the chunks of a state of {mib} MiB", code(21, mib), chunks)
        code.end()
    for free in (need - 1, need, need + 1):
        area = Sectors(first)
        used = CHUNKS - free - 2
        area.put(64 + 40, pack(512, {0: b"rvvolume", 1: used * 512, 2: name2("ballast")[0], 3: name2("ballast")[1]}))
        area.put(1024 + 40 * 1024, pack(4096, {i: 10 + i + 1 for i in range(used)}))
        code = start(out / f"free{free}", area)
        code(0)
        expect("so many chunks are free", code.a[1], free)
        code.fail()
        did = code(6, 2, *name2("night"), 1)
        if free < need:
            expect("a save without room for it", (did, wrote(code)), (ROOM, []))
        else:
            expect("a save with room", did, MADE)
            expect("it is begun", (code(7), code(8, 0, 128), code(8, 1, 5)), (DONE, DONE, DONE))
            data = state_of(random.Random(6))
            data = b"".join(data[s * 512:s * 512 + 512] if any(data[s * 512:s * 512 + 512]) else bytes([1]) * 512 for s in range(ALL))
            windows(code, data)
            expect("and all of it fits, with something in each sector", code(3, *name2("night"), data=data[:4096]), MADE)
            expect("it is whole", view(code.sectors())[0]["images"]["night"][1], content_of(data))
        code.end()
    code = start(out / "why", first)
    lo, hi = name2("night")
    for what, slot, name, want in (("a partition", 4, (lo, hi), PARTITION), ("too much memory", 5, (lo, hi), LARGE), ("no machine", 9, (lo, hi), ABSENT),
                                   ("no place", 64, (lo, hi), ABSENT), ("no such place", 2 ** 64 - 1, (lo, hi), ABSENT), ("no name", 2, (0, 0), NAMED)):
        expect(what, (code(6, slot, *name, 1), wrote(code)), (want, []))
    code.end()


# ---- The rest of an image's life, as the shell is to do it ----

def life(out):
    rng = random.Random(8)
    area, data, ident, state = written(out)
    lo, hi = name2("branch")
    old = view(area)[0]
    root = old["images"]["night"][2]
    slot, number = old["machines"]["web"][:2]
    ordinary = old["machines"] | {"web": (slot, number, "ordinary", root, None)}

    def way(what, new, act):
        code = start(out / "way", area)
        act(code)
        cut_everywhere(what, Sectors(area), code.done(), old, new, rng)
        expect(f"{what}: the machines get what they have now", code(1), 1)
        now = code.sectors()
        code.end()
        again = start(out / "way", now)
        expect(f"{what}: a start finds nothing pending", again(19, 12), 0)
        again(0)
        expect(f"{what}: no chunk is lost", again.a[1], CHUNKS - len(inventory.Inventory(now).refs))
        again.end()

    def resumed(code):
        expect("a resume", (code(12, 2, 2), code(7), code(9), code(1)), (MADE, DONE, DONE, 1))
        expect("its disk is its own again", (code(17, 2), code.a[1:5])[1], (6, ROOT_SECTORS, 0, 6))
        expect("once only", (code(12, 2, 2), code(5, ident)), (SEALED, 0))
    way("a resume", {"machines": ordinary, "images": {}, "volumes": old["volumes"]}, resumed)

    def gone(code):
        expect("a discard", (code(13, ident, 6), code(7), code(9)), (MADE, DONE, DONE))
        expect("it is not there any more", (code(5, ident), code(13, ident, 6)), (0, ABSENT))
    way("a discard", {"machines": ordinary, "images": {}, "volumes": old["volumes"]}, gone)

    def unrooted(code):
        expect("its disk is deleted", (code(14, 2, 6), code(7), code(9)), (MADE, DONE, DONE))
        expect("then it can't be resumed", code(12, 2, 2), SEALED)
        expect("its image is there still", code(5, ident), 1)
    way("its disk's end", {"machines": old["machines"] | {"web": (slot, number, "branch only", "none", "night")}, "images": old["images"],
                           "volumes": {k: v for k, v in old["volumes"].items() if k != "web"}}, unrooted)

    def restored(code):
        expect("a restore", (code(10, ident, lo, hi, 64, 3), code(7), code(8, 0, code(19, row_of(code, ident) + 8))), (MADE, DONE, DONE))
        code.fail()
        expect("the branch is no state: no window of one goes there", (code(2, 8, 1, data=bytes([9]) * 512), code(2, 8, 248), code.asked()), (0, 0, 0))
        expect("nor is a save ended", (code(3, lo, hi), code.asked()), (DRIVE, 0))
        expect("the machine is sealed until it is over", (code(1), code(17, 2), code.a[1:5]), (1, 0, (0, 0, 0, 0)))
        row = {k - 64 - 128: v for k, v in images.machine(2, number, "web").items()}
        expect("its end", (code(11, ident, data=pack(512, row)), code(7), code(1)), (MADE, DONE, 1))
        its = (code(17, 2), code.a[1:5])[1]
        expect("it has the new volume", (its[0] not in (0, 6), its[1]), (True, ROOT_SECTORS))
        expect("the image is there still", code(5, ident), 1)
    way("a restore", {"machines": ordinary, "images": {"night": old["images"]["night"][:3] + (0,)}, "volumes": old["volumes"] | {"branch": root}}, restored)


def scene(what):
    out, name = what
    out.mkdir()
    globals()[name](out)
    return name, images.checks, images.failed, images.cuts


def main(out):
    global PROGRAM
    build(out)
    PROGRAM = out / "state"
    with multiprocessing.get_context("fork").Pool(4, maxtasksperchild=1) as pool:
        told = pool.map(scene, [(out / name, name) for name in ("failing", "life", "read", "sealed", "last", "room")], chunksize=1)
    for name, n, bad, places in told:
        print(f"  {name}: {n} checks, {bad} failed, {places} areas after a cut")
    print(f"volumes-state.py: {sum(e[1] for e in told)} checks, {sum(e[2] for e in told)} failed; {sum(e[3] for e in told)} areas after a cut")
    sys.exit(1 if any(e[2] for e in told) else 0)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(__doc__)
    OUT = Path(sys.argv[1]).resolve()
    OUT.mkdir(parents=True)
    main(OUT)
