#!/usr/bin/env python3
"""Runs rv_state's own machine code against a second description of the saved machine's form, written here from
docs/STATE.md and not from the code: fixtures in both directions, each field at both ends of what it may be, one byte
wrong or in the wrong place, the vector state's normal form, the header, the devices, the rate on both sides of its
bound, and CRC32C against RFC 3720's vectors. The assembly that takes a processor's words out of its place and puts them in
(boot/hv.S), with several sizes of vector state. Also that the tables in docs/STATE.md have the offsets used here.

usage: test-state.py [OUT]      (default OUT: build/state)

Needs the toolchain, gcc and ld; no KVM, no root, and nothing built before. Prints one line for each check that fails
and how many there were. The fixtures are left in OUT/*.bin, with their SHA-256 in OUT/fixtures.txt."""
import hashlib, os, random, re, struct, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "build/state").resolve()
RATTLE = Path(os.environ.get("RATTLE_HOME", Path.home() / ".rattle"))

HARNESS = r"""
use rv_state::*;

unsafe extern "C" {
    safe fn script(r: &mut Record, p: &mut Profile, v: &mut Values, h: &mut [u64; 512], d: &mut [u64; 4224], a: &mut [u64; 16]);
}

#[unsafe(no_mangle)]
pub extern "C" fn s_run()
{
    let mut r = [0u64; 1024];
    let mut p = [0u64; 512];
    let mut v = [0u64; 613];
    let mut h = [0u64; 512];
    let mut d = [0u64; 4224];
    let mut a = [0u64; 16];
    script(&mut r, &mut p, &mut v, &mut h, &mut d, &mut a);
}

#[unsafe(no_mangle)]
pub extern "C" fn s_do(op: u64, r: &mut Record, p: &mut Profile, v: &mut Values, h: &mut [u64; 512], d: &mut [u64; 4224], a: &mut [u64; 16]) -> u64
{
    if op == 0 {
        state_write(v, r);
        1
    } else if op == 1 {
        state_read(r, v) as u64
    } else if op == 2 {
        state_check(r, p, a[0], a[1]) as u64
    } else if op == 3 {
        profile_check(p) as u64
    } else if op == 4 {
        vectors_normal(r, p);
        1
    } else if op == 5 {
        head_seal(h);
        1
    } else if op == 6 {
        head_check(h) as u64
    } else if op == 7 {
        devices_check(d) as u64
    } else if op == 8 {
        rate_fits(a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]) as u64
    } else if op == 9 {
        crc_end(crc_more(CRC_START, &*d))
    } else if op == 10 {
        crc_end(crc_more(CRC_START, &*r))
    } else if op == 11 {
        profile_same(p, h) as u64
    } else if op == 12 {
        device_mask(a[0])
    } else if op == 13 {
        who_check(p, h) as u64
    } else if op == 14 {
        who_stays(p, h, a[0] != 0) as u64
    } else {
        // The checksum so far, with 512 words more.
        crc_more(a[0], &*h)
    }
}
"""
START = r"""
typedef unsigned long u64;
extern void (*__init_array_start[])(void), (*__init_array_end[])(void);
void s_run(void);
u64 s_do(u64 op, u64 *r, u64 *p, u64 *v, u64 *h, u64 *d, u64 *a);
static long sys(long n, long a, long b, long c) {
    long r; asm volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c) : "rcx", "r11", "memory"); return r;
}
static int all(int out, void *at, u64 n) {
    for (u64 i = 0; i < n;) { long r = sys(out, out, (long)((char *)at + i), n - i); if (r <= 0) return 0; i += r; }
    return 1;
}
void *memcpy(void *a, const void *b, u64 n) { void *r = a; asm volatile("rep movsb" : "+D"(a), "+S"(b), "+c"(n) :: "memory"); return r; }
void *memset(void *a, int c, u64 n) { void *r = a; asm volatile("rep stosb" : "+D"(a), "+c"(n) : "a"(c) : "memory"); return r; }
/* What the core library names and never calls here: it has no threads and ends by itself. */
void exit(int n) { sys(60, n, 0, 0); for (;;) {} }
#define NEVER(name) void name(void) { exit(97); }
NEVER(mprotect) NEVER(pthread_create) NEVER(pthread_detach) NEVER(pthread_self) NEVER(pthread_setspecific)
/* The one thread's stack, with its limit in the word at its top, and its record, as boot/hv.S makes them. */
static char stack[0x100000] __attribute__((aligned(4096)));
static u64 thread[6];
int pthread_key_create(unsigned *key) { *key = 0; return 0; }
void *pthread_getspecific(void) { return thread; }
/* Each question is an operation and all six buffers, and so is each answer. */
void script(u64 *r, u64 *p, u64 *v, u64 *h, u64 *d, u64 *a) {
    u64 op, answer;
    while (all(0, &op, 8) && all(0, r, 8192) && all(0, p, 4096) && all(0, v, 4904) && all(0, h, 4096) && all(0, d, 33792) && all(0, a, 128)) {
        answer = s_do(op, r, p, v, h, d, a);
        if (!all(1, &answer, 8) || !all(1, r, 8192) || !all(1, p, 4096) || !all(1, v, 4904) || !all(1, h, 4096) || !all(1, d, 33792) || !all(1, a, 128)) break;
    }
}
void t_main(void) {
    for (void (**f)(void) = __init_array_start; f < __init_array_end; f++) (*f)();
    s_run(); sys(60, 0, 0, 0);
}
void t_begin(void) {
    u64 top = (u64)(stack + sizeof stack - 8);
    *(u64 *)top = (u64)stack + 4096;
    thread[1] = thread[4] = top;
    asm volatile("mov %0, %%rsp; call t_main" : : "r"(top - 8));
}
asm(".globl t_start\nt_start: and $-16, %rsp\n call t_begin\n hlt");
"""


def build():
    OUT.mkdir(parents=True, exist_ok=True)
    rattle, lib = str(RATTLE / "bin/rattle"), RATTLE / "toolchain/root/bazel-out/k8-fastbuild/bin/library/core"
    (OUT / "harness.rt").write_text(HARNESS)
    (OUT / "start.c").write_text(START)
    interfaces = ["--interface", f"{lib}/core.rti", "--codegen-interface", f"{lib}/core.rtc"]
    bodies, objects = [f"{lib}/core.rtg"], []
    run = lambda *a: subprocess.run([str(x) for x in a], check=True)
    for name, source in (("rv_state", ROOT / "crates/rv_state/src/lib.rt"), ("harness", OUT / "harness.rt")):
        at = OUT / name
        run(rattle, "interface", "--crate-name", name, "--output", f"{at}.rti", "--codegen-output", f"{at}.rtc", *interfaces, source)
        run(rattle, "bodies", "--crate-name", name, "--output", f"{at}.rtb", "--export-output", f"{at}.rtg", *interfaces, source)
        run(rattle, "object", "--crate-name", name, "--output", f"{at}.rts", f"{at}.rtb", *bodies)
        interfaces += ["--interface", f"{at}.rti", "--codegen-interface", f"{at}.rtc"]
        bodies.append(f"{at}.rtg")
        objects.append(f"{at}.rts")
    run(rattle, "imports", "--crate-name", "harness", "--output", OUT / "imports.o", *objects, f"{lib}/core.rts")
    run("gcc", "-c", "-O1", "-ffreestanding", "-fno-stack-protector", "-fno-pic", "-mno-red-zone", "-mgeneral-regs-only", "-o", OUT / "start.o", OUT / "start.c")
    run("ld", "-m", "elf_x86_64", "-static", "-nostdlib", "-z", "noexecstack", "-T", ROOT / "boot/hv.ld", "-e", "t_start", "-o", OUT / "state.image", OUT / "start.o", OUT / "imports.o")
    run(rattle, "link", "--unproved", "--crate-name", "harness", "--table-space", "65536", "--output", OUT / "state", "--image", OUT / "state.image", *objects, f"{lib}/core.rts")
    (OUT / "state").chmod(0o755)


SIZES = dict(r=1024, p=512, v=613, h=512, d=4224, a=16)
WRITE, READ, CHECK, PROFILE, NORMAL, SEAL, HEAD, DEVICES, RATE, CRC_D, CRC_R, SAME, MASK, WHO, STAYS, CRC_MORE = range(16)


class Code:
    def __init__(self):
        self.p = subprocess.Popen([str(OUT / "state")], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def __call__(self, op, **given):
        data = struct.pack("<Q", op)
        for name, n in SIZES.items():
            words = list(given.get(name, []))
            data += struct.pack("<%dQ" % n, *(words + [0] * (n - len(words))))
        self.p.stdin.write(data)
        self.p.stdin.flush()
        got = self.p.stdout.read(8 + 8 * sum(SIZES.values()))
        if len(got) != 8 + 8 * sum(SIZES.values()):
            sys.exit("test-state.py: the code ended, with status %s" % self.p.wait())
        words, out, at = struct.unpack("<%dQ" % (len(got) // 8), got), {}, 1
        for name, n in SIZES.items():
            out[name] = list(words[at:at + n])
            at += n
        return words[0], out


checks = failed = 0


def expect(what, got, want):
    global checks, failed
    checks += 1
    if got != want:
        failed += 1
        print("FAILED %s: %s, not %s" % (what, got, want))


# ---- The form, a second time, by bytes.

def crc32c(data):
    c = 0xFFFFFFFF
    for byte in data:
        c = TABLE[(c ^ byte) & 0xFF] ^ c >> 8
    return c ^ 0xFFFFFFFF


TABLE = []
for _n in range(256):
    _c = _n
    for _ in range(8):
        _c = _c >> 1 ^ 0x82F63B78 if _c & 1 else _c >> 1
    TABLE.append(_c)

REGS = "rax rcx rdx rbx rbp rsi rdi r8 r9 r10 r11 r12 r13 r14 r15".split()
FIELDS = "cr0 cr3 cr4 dr7 rsp rip rflags".split()
SEGMENTS = "es cs ss ds fs gs ldtr tr".split()
OFFSET = {"index": 0, "flags": 8, "xcr0": 136, "long": 552, "event": 560, "deadline": 568, "priority": 624, "spurious": 632}
OFFSET.update({n: 16 + 8 * i for i, n in enumerate(REGS)})
OFFSET.update({n: 144 + 8 * i for i, n in enumerate(FIELDS)})
for _i, _s in enumerate(SEGMENTS):
    OFFSET.update({_s: 200 + 8 * _i, _s + "_base": 264 + 8 * _i, _s + "_limit": 328 + 8 * _i, _s + "_rights": 392 + 8 * _i})
OFFSET.update(dict(gdtr_base=456, idtr_base=464, gdtr_limit=472, idtr_limit=480, debugctl=488, pat=496, efer=504, blocked=512, sysenter_cs=520,
                   pending_debug=528, sysenter_esp=536, sysenter_eip=544))
OFFSET.update({n: 576 + 8 * i for i, n in enumerate("timer thermal performance lint0 lint1 error".split())})
OFFSET.update({"served%d" % i: 640 + 8 * i for i in range(4)})
OFFSET.update({"waiting%d" % i: 672 + 8 * i for i in range(4)})
OFFSET.update({n: 704 + 8 * i for i, n in enumerate("cr2 dr0 dr1 dr2 dr3 dr6 star lstar cstar sfmask kernel_gs_base tsc_aux spec_ctrl".split())})

PARTS = {2: (256, 576), 5: (64, 1088), 6: (512, 1152), 7: (1024, 1664), 9: (8, 2688)}      # with a gap from 832 on
ALL = 2**64 - 1


def profile():
    p = [0] * 512
    p[0:8] = [1, 0x2E7, 0x5, 0x3726FF | 1 << 13, 46, 2696, 0x1010AA, 2]
    for c, (size, start) in PARTS.items():
        p[8 + c] = size | start << 32
    p[72:78] = [0, 0x20 | 0x756E6547 << 32, 0x6C65746E | 0x49656E69 << 32, 1, 0xB06A2 | 0x400800 << 32, 0x3FFA3203 | 0x178BFBFF << 32]
    return p


LONG = dict(index=0, flags=3, xcr0=0x2E7, cr0=0x80050033, cr3=0x123456000, cr4=0x3726F0, dr7=0x400, rsp=0xFFFFC90000003F00, rip=0xFFFFFFFF81000123, rflags=0x246,
            cs=0x10, ss=0x18, tr=0x40, cs_limit=0xFFFFFFFF, ss_limit=0xFFFFFFFF, tr_limit=0x4087, es_limit=0xFFFFFFFF, ds_limit=0xFFFFFFFF,
            fs_limit=0xFFFFFFFF, gs_limit=0xFFFFFFFF, ldtr_limit=0, es_rights=0x1C000, ds_rights=0x1C000, fs_rights=0x1C000, gs_rights=0x1C000,
            ldtr_rights=0x10000, cs_rights=0xA09B, ss_rights=0xC093, tr_rights=0x8B, gs_base=0xFFFF88801F000000, fs_base=0x7F0012345678, tr_base=0xFFFFFE0000003000,
            gdtr_base=0xFFFFFE0000001000, idtr_base=0xFFFFFE0000000000, gdtr_limit=0x7F, idtr_limit=0xFFF, pat=0x0407050600070106, efer=0xD01, sysenter_cs=0x10,
            sysenter_esp=0xFFFFFE0000003200, sysenter_eip=0xFFFFFFFF81800000, long=0x200, deadline=0x123456789ABC, timer=0x400EC, thermal=0x10000,
            performance=0x400, lint0=0x10700, lint1=0x400, error=0xFE, priority=0x10, spurious=0x1FF, served3=1 << 44, waiting1=1 << 33, waiting3=1 << 59,
            cr2=0x7F00DEADBEEF, dr0=1, dr1=2, dr2=3, dr3=4, dr6=0xFFFF0FF0, star=0x23001000000000, lstar=0xFFFFFFFF81800080, cstar=0xFFFFFFFF81801000,
            sfmask=0x47700, kernel_gs_base=0x0, tsc_aux=0x3, spec_ctrl=1)
LONG.update({n: 0x1111111111111111 * (i + 1) for i, n in enumerate(REGS)})
REAL = dict(LONG, flags=3, cr0=0x30, cr3=0, cr4=0x2000, rip=0x1234, rflags=2, efer=0, long=0, cs=0x9A00, cs_base=0x9A000, fs_base=0, gs_base=0)
for _s in "es cs ss ds fs gs".split():
    REAL.update({_s + "_limit": 0xFFFF, _s + "_rights": 0x9B if _s == "cs" else 0x93})
WAITS = {n: v for n, v in LONG.items() if n in ("index", "deadline", "priority", "spurious", "cr2") or 576 <= OFFSET[n] < 704 or OFFSET[n] >= 704}
WAITS["index"] = 1      # processor 0 never waits for one
WAITS.update(flags=1, xcr0=1)


def legacy_word(i):
    return 0 if i < 3 or i < 20 else 1 if i < 52 else None


def vectors(on, xcr0=None, junk=False, seed=1):
    """The 4096 bytes: in the normal form, or as a processor might leave them."""
    r = random.Random(seed)
    out = bytearray(4096)
    def fill(start, size, live):
        if live or junk:
            out[start:start + size] = bytes(r.randrange(1, 256) for _ in range(size))
    fill(0, 24, on & 1)
    struct.pack_into("<II", out, 24, 0x1FA0, 0xFFFF if junk else 0)
    fill(32, 128, on & 1)
    fill(160, 256, on & 2)
    if junk:
        fill(416, 96, True)
        fill(832, 128, True)
    struct.pack_into("<Q", out, 512, on)
    for c, (size, start) in PARTS.items():
        fill(start, size, on >> c & 1)
    return bytes(out)


def record(fields, on=7):
    b = bytearray(8192)
    for n, v in fields.items():
        struct.pack_into("<Q", b, OFFSET[n], v)
    b[4096:] = vectors(on)
    return b


def words(data):
    return list(struct.unpack("<%dQ" % (len(data) // 8), data))


def bytes_of(w):
    return struct.pack("<%dQ" % len(w), *w)


def fits(code, what, fields, want, on=7, k=0, count=4, p=None, change=None):
    b = record(fields, on)
    if change:
        change(b)
    expect(what, code(CHECK, r=words(b), p=p or profile(), a=[k, count])[0], want)


def codec(code, keep):
    r = random.Random(20)
    for n in range(8):
        values = [r.getrandbits(64) for _ in range(613)]
        want = bytes_of(values[:101]) + bytes(8 * 411) + bytes_of(values[101:])
        got = code(WRITE, v=values, r=[ALL] * 1024)[1]["r"]
        expect("record %d as written" % n, bytes_of(got) == want, True)
        ok, back = code(READ, r=words(want), v=[ALL] * 613)
        expect("record %d is read" % n, ok, 1)
        expect("record %d as read" % n, back["v"], values)
    for at in (101, 102, 300, 511):
        bad = [0] * 1024
        bad[at] = 1 << r.randrange(64)
        expect("something at word %d" % at, code(READ, r=bad)[0], 0)
        expect("the same for the check", code(CHECK, r=words(record(LONG))[:101] + bad[101:512] + words(record(LONG))[512:], p=profile(), a=[0, 4])[0], 0)
    # Each value's own place: a byte that is not where the document has it does not come back as that value.
    for name, at in OFFSET.items():
        b = bytearray(8192)
        b[at:at + 8] = b"\x08\x07\x06\x05\x04\x03\x02\x01"
        got = code(READ, r=words(b))[1]["v"]
        expect("where %s is" % name, [i for i, v in enumerate(got) if v] == [at // 8] and got[at // 8] == 0x0102030405060708, True)
        moved = code(READ, r=words(b[8:] + bytes(8)))[1]["v"]
        expect("%s one word early" % name, moved[at // 8], 0)
    for name, fields, on in (("long", LONG, 7), ("real", REAL, 3), ("waits", WAITS, 0)):
        keep[name] = bytes(record(fields, on))


def admissible(code):
    fits(code, "64-bit code", LONG, 1)
    fits(code, "64-bit code, all vectors", LONG, 1, on=0x2E7)
    fits(code, "64-bit code, no vectors", LONG, 1, on=0)
    fits(code, "real mode", REAL, 1, on=3)
    fits(code, "one that waits for its SIPI", WAITS, 1, on=0, k=1)
    fits(code, "a halted one", dict(LONG, flags=15), 1)
    fits(code, "the last one", dict(LONG, index=63), 1, k=63, count=64)
    expect("none past the last", code(CHECK, r=[], p=profile(), a=[4, 4])[0], 1)
    for at in (0, 1, 500, 1023):
        expect("something past the last, word %d" % at, code(CHECK, r=[0] * at + [1], p=profile(), a=[4, 4])[0], 0)
    expect("none that is there", code(CHECK, r=[], p=profile(), a=[0, 4])[0], 0)
    fits(code, "another one's", LONG, 0, k=1)
    fits(code, "one that waits, with a register", dict(WAITS, rax=1), 0, on=0, k=1)
    fits(code, "one that waits, with a field", dict(WAITS, cr0=0x30), 0, on=0, k=1)
    fits(code, "one that waits, with XCR0", dict(WAITS, xcr0=3), 0, on=0, k=1)
    fits(code, "one that waits, halted", dict(WAITS, flags=5), 0, on=0, k=1)
    bad_address = (0x800000000000, 0xFFFF7FFFFFFFFFFF, 1 << 63)
    good_address = (0, 0x7FFFFFFFFFFF, 0xFFFF800000000000, ALL)
    for name in "lstar cstar kernel_gs_base fs_base gs_base tr_base ldtr_base gdtr_base idtr_base sysenter_esp sysenter_eip rip".split():
        for a in bad_address:
            fits(code, "%s %#x" % (name, a), dict(LONG, **{name: a}), 0)
        for a in good_address:
            fits(code, "%s %#x" % (name, a), dict(LONG, **{name: a}), 1)
    for name in "dr6 sfmask tsc_aux dr7 sysenter_cs".split():
        fits(code, name + " of 32 bits", dict(LONG, **{name: 0xFFFFFFFF}), 1)
        fits(code, name + " of 33 bits", dict(LONG, **{name: 1 << 32}), 0)
    for name in "cr2 dr0 dr1 dr2 dr3 star rsp deadline rax r15".split():
        fits(code, name + ", which may be any", dict(LONG, **{name: ALL}), 1)
    for name in "timer thermal performance lint0 lint1 error".split():
        fits(code, name + "'s last bit", dict(LONG, **{name: 0x7FFFF}), 1)
        fits(code, name + " of 20 bits", dict(LONG, **{name: 0x80000}), 0)
    refused = [("flags", 16), ("flags", 2), ("event", 0x800000EC), ("priority", 256), ("spurious", 0x10000), ("served0", 1 << 31), ("waiting0", 1), ("spec_ctrl", 2),
               ("xcr0", 0), ("xcr0", 0x2E6), ("xcr0", 0x2E5), ("xcr0", 0x2A7), ("xcr0", 0x2EF), ("xcr0", 0x400), ("cr0", 0x80050013), ("cr0", 0x80050032), ("cr0", 0xA0050033),
               ("cr0", 1 << 32 | 0x80050033), ("cr0", 0x80050033 | 0x40), ("cr0", 0x00050033), ("cr4", 0x3706F0), ("cr4", 0x3726F0 | 1 << 14), ("cr4", 0x3726D0),
               ("cr3", 1 << 46), ("efer", 0x901), ("efer", 0xC01), ("efer", 0x1D01), ("efer", 0xD03), ("long", 0), ("long", 1), ("pat", 0x0407050600070102), ("pat", 0x0307050600070106),
               ("pat", 0x0807050600070106), ("rflags", 0x244), ("rflags", 0x246 | 1 << 17), ("rflags", 0x246 | 8), ("rflags", 1 << 22 | 0x246), ("debugctl", 1), ("blocked", 3), ("blocked", 4),
               ("blocked", 8), ("gdtr_limit", 0x10000), ("idtr_limit", 0x10000), ("pending_debug", 0x10), ("pending_debug", 1 << 16), ("cs", 0x10000), ("tr", 0x44),
               ("cs_rights", 0x1A09B), ("cs_rights", 0xE09B), ("cs_rights", 0xA08B), ("cs_rights", 0xA093), ("cs_rights", 0xA01B), ("cs_rights", 0xA19B | 0x200), ("tr_rights", 0x1008B),
               ("tr_rights", 0x89), ("tr_rights", 0x9B), ("tr_rights", 0x83), ("tr_rights", 0x0B), ("ss_limit", 0xFFFFFFFE), ("tr_limit", 0x100000), ("tr_limit", 1 << 32), ("ss_base", 1 << 32),
               ("ldtr_rights", 0x20000)]
    for name, value in refused:
        fits(code, "%s %#x" % (name, value), dict(LONG, **{name: value}), 0)
    taken = [("cr0", 0xC0050033), ("cr0", 0xE0050033), ("cr3", (1 << 46) - 1), ("rflags", 0x3D7FD7), ("blocked", 1), ("blocked", 2), ("pending_debug", 0x500F), ("cs_rights", 0xA09F),
             ("spec_ctrl", 5), ("xcr0", 7), ("xcr0", 0x207), ("event", 0), ("priority", 255), ("spurious", 0xFFFF), ("served0", 1 << 32), ("waiting0", 1 << 63)]
    for name, value in taken:
        fits(code, "%s %#x" % (name, value), dict(LONG, **{name: value}), 1)
    # What the processor's entry looks at (26.3.1.2, 26.3.1.5), one after the other: the stack, the other segments, privilege, and halting.
    user = dict(LONG, cs_rights=0xA0FB, ss_rights=0xC0F3)
    fits(code, "a program at privilege 3", user, 1)
    for name, value in (("ss_rights", 0xC091), ("ss_rights", 0xC092), ("ss_rights", 0xC09B), ("ss_rights", 0xC083), ("ss_rights", 0xC0B3), ("ds_rights", 0xC092),
                        ("es_rights", 0xC099), ("fs_rights", 0xC083), ("gs_rights", 0xC090), ("ldtr_rights", 0x92), ("ldtr_rights", 0x8B), ("cs_rights", 0xA0FB)):
        fits(code, "%s %#x at the entry" % (name, value), dict(LONG, **{name: value}), 0)
    for name, value in (("ss_rights", 0xC097), ("ss_rights", 0x10000), ("ds_rights", 0xC091), ("es_rights", 0xC09B), ("fs_rights", 0x10000), ("ldtr_rights", 0x82), ("ldtr_rights", 0x10000)):
        fits(code, "%s %#x at the entry" % (name, value), dict(LONG, **{name: value}), 1)
    fits(code, "code that conforms, below the stack's privilege", dict(user, cs_rights=0xA09F), 1)
    fits(code, "code that conforms, above it", dict(LONG, cs_rights=0xA0FF), 0)
    fits(code, "real mode with a stack of privilege 3", dict(REAL, ss_rights=0xF3), 0, on=3)
    fits(code, "halted at privilege 3", dict(user, flags=15), 0)
    fits(code, "halted and blocked by STI", dict(LONG, flags=15, blocked=1), 0)
    fits(code, "a step that waits while blocked", dict(LONG, blocked=2, rflags=0x346, pending_debug=0x4000), 1)
    fits(code, "a step that nobody asked for", dict(LONG, blocked=2, pending_debug=0x4000), 0)
    fits(code, "a step that is lost", dict(LONG, blocked=2, rflags=0x346), 0)
    fits(code, "the first one waits for a SIPI", dict(WAITS, index=0), 0, on=0)
    fits(code, "blocked by STI with interrupts off", dict(LONG, blocked=1, rflags=0x46), 0)
    fits(code, "a RIP of 33 bits in 32-bit code", dict(LONG, cs_rights=0xC09B, rip=1 << 32), 0)
    fits(code, "a RIP of 32 bits in 32-bit code", dict(LONG, cs_rights=0xC09B, rip=0xFFFFFFFF), 1)
    fits(code, "real mode with a 64-bit task", dict(REAL, tr_rights=0x89), 0, on=3)
    fits(code, "a task of 16 bits in real mode", dict(REAL, tr_rights=0x83), 1, on=3)


def vector_state(code):
    p = profile()
    for on in (0, 1, 2, 3, 7, 0x27, 0x67, 0xE7, 0x207, 0x2E7):
        raw = record(LONG)
        raw[4096:] = vectors(on, junk=True, seed=on + 2)
        got = bytes_of(code(NORMAL, r=words(raw), p=p)[1]["r"])
        want = bytearray(raw)
        for i in range(4096):
            live = (i < 24 or 32 <= i < 160) and on & 1 or 24 <= i < 26 or 160 <= i < 416 and on & 2 or 512 <= i < 520
            for c, (size, start) in PARTS.items():
                live = live or start <= i < start + size and on >> c & 1
            if not live:
                want[4096 + i] = 0
        expect("the normal form of %#x" % on, got == want, True)
        expect("it may be loaded", code(CHECK, r=words(got), p=p, a=[0, 4])[0], 1)
        expect("it stays as it is", bytes_of(code(NORMAL, r=words(got), p=p)[1]["r"]) == got, True)
        expect("what the processor left may not, %#x" % on, code(CHECK, r=words(raw), p=p, a=[0, 4])[0], 0)
    small = dict(LONG, xcr0=3)
    raw = record(small, 7)
    expect("a part that XCR0 has not", code(CHECK, r=words(raw), p=p, a=[0, 4])[0], 0)
    expect("is taken out", bytes_of(code(NORMAL, r=words(raw), p=p)[1]["r"])[4096 + 512:4096 + 832] == struct.pack("<Q", 3) + bytes(312), True)
    def poke(at, value):
        return lambda b: b.__setitem__(4096 + at, value)
    for what, at, value in (("MXCSR's bit 16", 26, 1), ("MXCSR_MASK", 28, 1), ("byte 416", 416, 1), ("byte 511", 511, 1), ("XCOMP_BV", 520, 1), ("XCOMP_BV's bit 63", 527, 0x80),
                            ("the header's end", 575, 1), ("between two parts", 832, 1), ("a part that is not on", 1088, 1), ("behind the last part", 2696, 1), ("the last byte", 4095, 1)):
        fits(code, what, LONG, 0, change=poke(at, value))
    fits(code, "a part that is on", LONG, 1, change=poke(576, 0xAA))
    fits(code, "MXCSR's bit 15", LONG, 1, change=poke(25, 0x9F))


def profiles(code):
    expect("the profile", code(PROFILE, p=profile())[0], 1)
    for at, value in ((0, 2), (1, 0x2E6), (4, 31), (4, 53), (5, 575), (5, 4097), (7, 147), (8, 8 | 576 << 32), (9, 8 | 576 << 32), (10, 8 | 568 << 32), (10, 8 | 4096 << 32), (10, 4 | 576 << 32),
                      (10, 8 | 580 << 32), (20, 576 << 32), (78, 1), (511, 1 << 63), (71, 0xFFFFFFFF | 0xFFFFFFFF << 32)):
        p = profile()
        p[at] = value
        expect("profile word %d as %#x" % (at, value), code(PROFILE, p=p)[0], 0)
    for at in (0, 1, 5, 73, 509, 511):
        p = profile()
        p[at] ^= 1 << 40
        expect("another profile, word %d" % at, code(SAME, p=p, h=profile())[0], 0)
    expect("the same profile", code(SAME, p=profile(), h=profile())[0], 1)


def head():
    h = [0] * 512
    h[3:20] = [0xA1, 7, 126, 127, 0x7465736C6F67, 0, 0x626577, 0, 63, 512, 4, 0x1000000, 0x123456789A, 2, 0, 0, 1190481]
    h[23:27] = [1, 2, 3, 4]
    return h


def sealed(h):
    """A header's 4096 bytes, from the caller's words, by the document."""
    out = bytearray(bytes_of(h))
    out[0:24] = b"rvstate1" + struct.pack("<QQ", 1, 0)
    struct.pack_into("<QQQ", out, 160, 524288, 516096, h[12] << 20)
    struct.pack_into("<Q", out, 216, 0)
    struct.pack_into("<Q", out, 216, crc32c(out))
    return bytes(out)


def heads_that_go_together(code, keep):
    """The root and its sectors, and the rate with where it is from: each alone is a number that is allowed."""
    def one(what, want, **change):
        h = head()
        for at, value in change.items():
            h[int(at[1:])] = value
        expect("a header: " + what, code(HEAD, h=words(sealed(h)))[0], want)
    one("without a root", 1, w6=128, w14=0)
    keep["head-diskless"] = sealed([128 if i == 6 else 0 if i == 14 else v for i, v in enumerate(head())])
    one("without a root, with sectors", 0, w6=128, w14=4)
    one("a root of no sectors", 0, w14=0)
    one("a root in the state's volume", 0, w6=126)
    one("a root in volume 129", 0, w6=129, w14=0)
    one("a root in volume 0", 1, w6=0)
    one("the largest root", 1, w14=0x2000000)
    one("a larger one", 0, w14=0x2000001)
    one("the stub's rate with a ratio", 0, w17=2 | 62 << 32)
    one("the stub's rate with a crystal", 0, w18=38400000)
    said = dict(w16=1, w17=2 | 62 << 32, w18=38400000, w19=1190400)
    one("the processor's rate", 1, **said)
    one("one kHz more than it said", 0, **dict(said, w19=1190401))
    one("one kHz less", 0, **dict(said, w19=1190399))
    one("the stub's number as the processor's", 0, **dict(said, w19=1190481))
    one("rounded down, twice", 1, **dict(said, w17=7 | 100 << 32, w18=24999999, w19=357142))
    one("rounded up", 0, **dict(said, w17=7 | 100 << 32, w18=24999999, w19=357143))
    one("no crystal", 0, **dict(said, w18=0))
    one("a crystal of 999 Hz", 0, **dict(said, w18=999, w19=30))
    one("a crystal of 1000 Hz", 1, **dict(said, w18=1000, w19=31))
    one("a crystal of 33 bits", 0, **dict(said, w18=1 << 32, w17=2 | 2 << 32, w19=4294967))
    one("no EAX", 0, **dict(said, w17=62 << 32))
    one("no EBX", 0, **dict(said, w17=2, w19=0))
    one("the largest product", 0, **dict(said, w17=0xFFFFFFFF << 32 | 1, w18=0xFFFFFFFF, w19=0xFFFFFFFF))


def headers(code, keep):
    given = head()
    got = code(SEAL, h=given + [])[1]["h"]
    want = bytearray(bytes_of(given))
    want[0:24] = b"rvstate1" + struct.pack("<QQ", 1, 0)
    struct.pack_into("<QQQ", want, 160, 524288, 516096, 512 << 20)
    struct.pack_into("<Q", want, 216, crc32c(want))
    expect("the header", bytes_of(got) == bytes(want), True)
    keep["head"] = bytes(want)
    expect("is one", code(HEAD, h=words(want))[0], 1)
    for i in range(0, 4096, 61):
        bad = bytearray(want)
        bad[i] ^= 1 << i % 8
        expect("the header with byte %d wrong" % i, code(HEAD, h=words(bad))[0], 0)
    for at, value in ((1, 2), (2, 1), (5, 128), (6, 128), (11, 64), (12, 0), (12, 15361), (13, 0), (13, 65), (16, 0), (16, 3), (19, 0), (19, 1 << 32), (20, 524289), (21, 0), (22, 1), (28, 1), (511, 1)):
        bad = words(want)
        bad[at] = value
        bad[27] = 0
        bad[27] = crc32c(bytes_of(bad))
        expect("a header with word %d as %d and its own checksum" % (at, value), code(HEAD, h=bad)[0], 0)
    for mib, cpus in ((1, 1), (15360, 64)):
        h = head()
        h[12], h[13] = mib, cpus
        expect("%d MiB and %d processors" % (mib, cpus), code(HEAD, h=code(SEAL, h=h)[1]["h"])[0], 1)


BITS = {5: 4, 6: 8, 7: 5, 8: 8, 9: 8, 10: 8, 11: 1, 12: 32, 13: 32, 14: 11, 15: 1, 16: 32, 17: 16, 62: 1}
for _dev in (0, 20):
    BITS.update({20 + _dev: 32, 21 + _dev: 8, 22 + _dev: 1, 23 + _dev: 16, 24 + _dev: 16, 25 + _dev: 32, 26 + _dev: 32, 27 + _dev: 11, 28 + _dev: 2})
for _ring in (0, 20, 25):
    BITS.update({32 + _ring: 32, 33 + _ring: 16, 36 + _ring: 1})


def devices(code, keep):
    def part(typed=b""):
        d = [0] * 4224
        d[0:8] = [1, len(typed), 5, 5, 65535, 65535, 0, 0]
        d[64:128] = [2 ** BITS.get(i, 0) - 1 for i in range(64)]
        padded = typed + bytes(-len(typed) % 8)
        d[128:128 + len(padded) // 8] = words(padded)
        return d
    keep["devices"] = bytes_of(part(b"reboot\n"))
    for n in (0, 1, 7, 8, 9, 32767, 32768):
        expect("devices with %d bytes" % n, code(DEVICES, d=part(b"\xff" * n))[0], 1)
    for i in range(64):
        expect("the bits of word %d" % i, code(MASK, a=[i])[0], 2 ** BITS.get(i, 0) - 1)
        d = part()
        d[64 + i] = 2 ** BITS.get(i, 0)
        expect("one bit more in word %d" % i, code(DEVICES, d=d)[0], 0)
    for at, value in ((0, 0), (0, 2), (1, 32769), (2, 65536), (7, 65536), (8, 1), (63, 1)):
        d = part()
        d[at] = value
        expect("devices with word %d as %d" % (at, value), code(DEVICES, d=d)[0], 0)
    for n, at, value in ((0, 128, 1), (1, 128, 0x100), (7, 128, 1 << 56), (8, 129, 1), (9, 4223, 1 << 63)):
        d = part(b"\0" * n)
        d[at] = value
        expect("something behind %d bytes" % n, code(DEVICES, d=d)[0], 0)


PRIVATE = dict(mode=0, mac=0x337674617202, link=1, binding=1, policy=4, how=1, router=0x0AD50301, address=0x0AD50302, id=9)
ACCESS = dict(mode=2, count=1, tags=[10], switch=3, mac=0x030000005652, link=1, binding=2, policy=5, how=2, router=0x0A090901, address=0x0A090905, gateway=3, id=9)
TRUNK = dict(mode=3, count=3, tags=[7, 4094, 1], switch=3, mac=0x0000000000FE, link=2, binding=2, policy=0, id=2**64 - 1)
WORD = dict(mode=0, count=1, switch=10, mac=11, link=12, binding=13, policy=14, how=15, address=16, router=17, gateway=18, id=19)


def who(fields, **change):
    """The 512 words of a machine `web` in slot 3, as the header of `head` with that slot."""
    w = [0] * 512
    w[20], w[21], w[22], w[23] = 0x626577, 0, 0x1122334455667788, 0x99AABBCCDDEEFF00
    for name, value in dict(fields, **change).items():
        if name == "tags":
            w[2:2 + len(value)] = value
        elif name[0] == "w" and name[1:].isdigit():
            w[int(name[1:])] = value
        else:
            w[WORD[name]] = value
    return w


def whose(code, keep):
    h = head()
    h[11] = 3
    def fits_as(what, fields, want, head=h, **change):
        expect("who it is: " + what, code(WHO, p=who(fields, **change), h=head)[0], want)
    kinds = dict(private=PRIVATE, access=ACCESS, trunk=TRUNK, plain=dict(ACCESS, how=0, router=0, address=0, gateway=0),
                 unplugged=dict(mode=1, mac=PRIVATE["mac"], link=2, binding=7, policy=1, id=1))
    for name, fields in kinds.items():
        fits_as(name, fields, 1)
        keep["who-" + name] = bytes_of(who(fields))
        for at in range(24, 512, 61):
            fits_as("%s, something in word %d" % (name, at), fields, 0, **{"w%d" % at: 1 << at % 64})
        fits_as(name + ", something in the last word", fields, 0, w511=1)
        for what, change in (("no ID", dict(id=0)), ("no name", dict(w20=0)), ("another name", dict(w20=0x626578)), ("a longer name", dict(w21=0x61)), ("no address", dict(mac=0)),
                             ("a group's address", dict(mac=0x337674617203)), ("an address from a maker", dict(mac=0x337674617200)), ("an address of 49 bits", dict(mac=1 << 48 | 2)),
                             ("no link", dict(link=0)), ("a third link", dict(link=3)), ("mode 4", dict(mode=4)), ("nine VLANs", dict(count=9)), ("a way of 3", dict(how=3))):
            fits_as("%s, %s" % (name, what), fields, 0, **change)
        for what, change in (("any binding", dict(binding=ALL)), ("any policy", dict(policy=ALL)), ("the other link", dict(link=3 - fields["link"])), ("no identifier", dict(w22=0, w23=0))):
            fits_as("%s, %s" % (name, what), fields, 1, **change)
    fits_as("private with a VLAN", PRIVATE, 0, count=1, tags=[5])
    fits_as("private on a switch", PRIVATE, 0, switch=3)
    fits_as("private without addresses", PRIVATE, 0, how=0, router=0, address=0)
    fits_as("private with another place's addresses", PRIVATE, 0, router=0x0AD50401, address=0x0AD50402)
    fits_as("private with a gateway's mode", PRIVATE, 0, gateway=1)
    fits_as("access without a VLAN", ACCESS, 0, count=0, tags=[0])
    fits_as("access with two", ACCESS, 0, count=2, tags=[10, 11])
    fits_as("access without a switch", ACCESS, 0, switch=0)
    fits_as("a number behind the last VLAN", ACCESS, 0, w3=11)
    fits_as("VLAN 0", ACCESS, 0, tags=[0])
    fits_as("VLAN 4095", ACCESS, 0, tags=[4095])
    fits_as("VLAN 4094", ACCESS, 1, tags=[4094])
    fits_as("a gateway of 4", ACCESS, 0, gateway=4)
    fits_as("a router that ends in 2", ACCESS, 0, router=0x0A090902, address=0x0A090906)
    fits_as("a router in the private networks", ACCESS, 0, router=0x0AD50901, address=0x0AD50905)
    fits_as("a router of 33 bits", ACCESS, 0, router=1 << 32 | 0x0A090901, address=1 << 32 | 0x0A090905)
    fits_as("the address of the place before", ACCESS, 0, address=0x0A090904)
    fits_as("a router that nobody has", ACCESS, 0, how=0)
    fits_as("a trunk with a gateway", TRUNK, 0, how=2, router=0x0A090901, address=0x0A090905)
    fits_as("a trunk with one VLAN twice", TRUNK, 0, tags=[7, 4094, 7])
    fits_as("a trunk with a gap", TRUNK, 0, tags=[7, 0, 1])
    fits_as("a trunk of eight", TRUNK, 1, count=8, tags=[1, 2, 3, 4, 5, 6, 7, 8])
    fits_as("a trunk with less than it says", TRUNK, 0, count=4)
    other = list(h)
    other[11] = 4
    fits_as("the header of another place", PRIVATE, 0, head=other)
    fits_as("the header of another place, for a segment", ACCESS, 0, head=other)
    fits_as("the header of another place, for a trunk", TRUNK, 1, head=other)
    # Where it goes on: `same` or as another machine.
    def stays(what, was, here, same, other):
        expect("it stays: " + what, (code(STAYS, p=was, h=here, a=[1])[0], code(STAYS, p=was, h=here, a=[0])[0]), (same, other))
    for name, fields in kinds.items():
        stays(name, who(fields), who(fields), 1, 1)
        for word in (13, 14, 18, 12, 20, 22, 23):
            stays("%s, word %d is another" % (name, word), who(fields), who(fields, **{"w%d" % word: 77}), 1, 1)
        for word in list(range(11)) + [15]:
            stays("%s, word %d is another" % (name, word), who(fields), who(fields, **{"w%d" % word: 77}), 0, 0)
        for word in (11, 16, 19):
            stays("%s, word %d is another" % (name, word), who(fields), who(fields, **{"w%d" % word: 77}), 0, 1)
        stays(name + ", another router", who(fields), who(fields, router=77), 0, 1 if name == "private" else 0)
    stays("a switch that was made again", who(ACCESS), who(ACCESS, switch=8), 0, 0)
    stays("a segment that has lost its gateway", who(ACCESS), who(kinds["plain"]), 0, 0)
    stays("a segment that has one now", who(kinds["plain"]), who(ACCESS), 0, 0)
    # The checksum is of the whole part, zeros too, in windows as whoever writes it has them.
    whole = keep["devices"] + bytes_of(who(ACCESS)) + bytes(516096 - 33792 - 4096)
    keep["devices-whole"] = whole
    for what, data in (("the devices", whole), ("the devices with the last bit on", whole[:-1] + b"\x80")):
        crc = 0xFFFFFFFF
        for at in range(0, len(data), 4096):
            crc = code(CRC_MORE, h=words(data[at:at + 4096]), a=[crc])[0]
        expect("the checksum of " + what, crc ^ 0xFFFFFFFF, crc32c(data))


def rates(code):
    crystal = 38400000
    ratio = 2 | 62 << 32
    for what, had, now, want in (
            ("the same measure", (2, 0, 0, 1190450), (2, 0, 0, 1190450), 1),
            ("the least and the most of 30 boots", (2, 0, 0, 1190450), (2, 0, 0, 1190924), 1),
            ("and the other way round", (2, 0, 0, 1190924), (2, 0, 0, 1190450), 1),
            ("1000 parts of a million more", (2, 0, 0, 1000000), (2, 0, 0, 1001000), 1),
            ("one kHz more than that", (2, 0, 0, 1000000), (2, 0, 0, 1001001), 0),
            ("1000 parts of a million less", (2, 0, 0, 1000000), (2, 0, 0, 999000), 1),
            ("one kHz less than that", (2, 0, 0, 1000000), (2, 0, 0, 998999), 0),
            ("no rate", (2, 0, 0, 0), (2, 0, 0, 0), 0), ("no rate now", (2, 0, 0, 1000), (2, 0, 0, 0), 0),
            ("a rate of 33 bits", (2, 0, 0, 1 << 32), (2, 0, 0, 1 << 32), 0), ("the largest", (2, 0, 0, 0xFFFFFFFF), (2, 0, 0, 0xFFFFFFFF), 1),
            ("the processor's own word", (1, ratio, crystal, 1190400), (1, ratio, crystal, 1190400), 1),
            ("another crystal", (1, ratio, crystal, 1190400), (1, ratio, crystal + 1, 1190400), 0),
            ("another ratio, the same rate", (1, ratio, crystal, 1190400), (1, 4 | 124 << 32, crystal, 1190400), 0),
            ("no crystal", (1, ratio, 0, 1190400), (1, ratio, 0, 1190400), 0), ("no ratio", (1, 0, crystal, 1190400), (1, 0, crystal, 1190400), 0),
            ("half a ratio", (1, 2, crystal, 1190400), (1, 2, crystal, 1190400), 0),
            ("another source", (1, ratio, crystal, 1190400), (2, 0, 0, 1190400), 0), ("the other way round", (2, 0, 0, 1190400), (1, ratio, crystal, 1190400), 0),
            ("no source", (0, 0, 0, 1190400), (0, 0, 0, 1190400), 0), ("a third source", (3, 0, 0, 1190400), (3, 0, 0, 1190400), 0)):
        expect("the rate: " + what, code(RATE, a=had + now)[0], want)


def checksums(code):
    # RFC 3720, B.4, for 32 bytes, checks the CRC here; the code gets whole buffers.
    expect("32 zeros", crc32c(bytes(32)), 0x8A9136AA)
    expect("32 ones", crc32c(b"\xff" * 32), 0x62A8AB43)
    expect("0 to 31", crc32c(bytes(range(32))), 0x46DD794E)
    r = random.Random(3)
    for n in range(4):
        d = [r.getrandbits(64) for _ in range(4224)]
        expect("4224 words", code(CRC_D, d=d)[0], crc32c(bytes_of(d)))
        expect("1024 words", code(CRC_R, r=d[:1024])[0], crc32c(bytes_of(d[:1024])))
        d[r.randrange(4224)] ^= 1 << r.randrange(64)
    expect("zeros", code(CRC_D, d=[])[0], crc32c(bytes(33792)))


PLACE_C = r"""
#include <stdio.h>
#include <string.h>
#include "layout.h"
typedef unsigned long u64;
static unsigned char block[RV_CPU_BLOCK] __attribute__((aligned(RV_CPU_BLOCK))), was[RV_CPU_BLOCK];
unsigned fake_size, fake_bits;
extern void place_call(void *stack, void *what, u64 slot, u64 on, u64 *words);
extern void hw_slot_in(void), hw_slot_out(void);
static u64 words[525], got[525], seed = 1;
static u64 next(void) { return seed = seed * 6364136223846793005ull + 1442695040888963407ull; }
/* One place, once: fills the block, puts `words` in, looks at every byte of the block, and takes them out again. */
int main(void) {
  static const unsigned sizes[] = { 576, 832, 836, 2440, 2696, 4088, 4096, 4097, 11008 };
  for (unsigned s = 0; s < sizeof sizes / sizeof *sizes; s++) for (unsigned b = 0; b < 2; b++) for (u64 slot = 0; slot < 16; slot += 5) for (int past = 0; past < 3; past++) {
    unsigned most = sizes[s] > 4096 ? 4096 : sizes[s], n = (most + 7) / 8;
    fake_size = sizes[s]; fake_bits = b << 26 | 1u << 27;
    if (past == 1 && n == 512) continue;                      /* no word is behind a full page */
    if (past == 2 && b) continue;                             /* nor is SPEC_CTRL lost where there is one */
    for (int i = 0; i < 525; i++) words[i] = i < 13 + (int)n ? next() | 1 : 0;
    words[12] = b ? 2 : 0;
    if (past == 1) words[524] = 1;
    if (past == 2) words[12] = 2;
    for (int i = 0; i < RV_CPU_BLOCK; i++) block[i] = (unsigned char)next();
    memcpy(was, block, sizeof block);
    unsigned char *stack = block + RV_CPU_BLOCK - 4096, *place = block + CPU_SLOTS + slot * CPU_SLOT_SIZE;
    place_call(stack, hw_slot_in, slot, 0x207 & ~3ul, words);
    int bad = 0;
    for (long i = 0; i < stack - 512 - block; i++) {
      long at = block + i - place, w = -1;
      u64 want = 0;
      if (at >= 0 && at < 4096) { w = 13 + at / 8; want = words[w]; }
      else if (at >= 4096 + 800 && at < 4096 + 800 + 8) { w = 0; want = 0x207; }
      else if (at >= 4096 + 808 && at < 4096 + 808 + 13 * 8) { w = (at - 4096 - 808) / 8; want = words[w]; }
      if (block[i] != (w < 0 ? was[i] : (unsigned char)(want >> at % 8 * 8))) bad++;
    }
    memset(got, 0xa5, sizeof got);
    place_call(stack, hw_slot_out, slot, (u64)got, 0);
    int differ = 0; for (int i = 0; i < 525; i++) differ += got[i] != words[i];
    printf("%u %u %lu %d %d %d\n", sizes[s], b, slot, past, bad, differ);
  }
}
"""
PLACE_S = r"""
#include "layout.h"
    .text
fake_cpuid:
    cmp $7, %eax
    jne 1f
    mov $0xb1b1b1b1, %eax; mov %eax, %ebx; mov %eax, %ecx; mov fake_bits(%rip), %edx
    ret
1:  mov $0xb1b1b1b1, %eax; mov %eax, %ebx; mov %eax, %edx; mov fake_size(%rip), %ecx
    ret
    .globl place_call
place_call:                                     /* (stack, what, slot, on or words, words): on the block's own stack */
    push %rbx; push %rbp; push %r12
    mov %rsp, %rbp
    mov %rdi, %rsp
    mov %rsi, %rax
    mov %rdx, %rsi                              /* hw_slot_out(hw, slot, words), hw_slot_in(hw, config, slot, on, words) */
    mov %rcx, %rdx
    test %r8, %r8
    jz 1f
    mov %rsi, %rdx
1:  cld
    call *%rax
    mov %rbp, %rsp
    pop %r12; pop %rbp; pop %rbx
    ret
"""


def places():
    """hw_slot_in and hw_slot_out of boot/hv.S as they are, but for CPUID: with less vector state than a page, a page, and more."""
    text = (ROOT / "boot/hv.S").read_text()
    start = text.index("slot_start: "); first = text[start:text.index(".macro save_msr", start)]
    out = text[text.index("hw_slot_out:\n"):text.index("/* hw_vm_window(hw,")]
    if first.count("    cpuid\n") != 2 or "cpuid" in out:
        sys.exit("test-state.py: hw_slot_in's part of boot/hv.S is another now")
    (OUT / "place.S").write_text(PLACE_S + "    .globl hw_slot_out, hw_slot_in\n" + first.replace("    cpuid\n", "    call fake_cpuid\n") + out)
    (OUT / "place.c").write_text(PLACE_C)
    subprocess.run(["gcc", "-O1", "-static", "-Wa,--noexecstack", "-I", str(ROOT / "boot"), "-o", str(OUT / "place"), str(OUT / "place.c"), str(OUT / "place.S")], check=True)
    lines = [tuple(map(int, l.split())) for l in subprocess.run([str(OUT / "place")], check=True, capture_output=True, text=True, timeout=60).stdout.splitlines()]
    expect("a place's words: cases", len(lines), 9 * 2 * 4 + 6 * 2 * 4 + 9 * 4)
    for size, bit, slot, past, bad, differ in lines:
        name = "a place's words, %d bytes of vector state, IA32_SPEC_CTRL %d, place %d" % (size, bit, slot)
        if past == 0:
            expect(name + ": bytes that are not as they should be", bad, 0)
            expect(name + ": words that do not come back", differ, 0)
        else:
            # What `SlotFits` in logic/rv/Rv/Machine.antt keeps out, and has to: this one word is lost.
            expect(name + (": a word behind the vector state" if past == 1 else ": a value without the register"), differ, 1)


def document():
    """The tables of docs/STATE.md have each field where it is here."""
    text = (ROOT / "docs/STATE.md").read_text()
    def row(word, what):
        expect("STATE.md has %s in word %s" % (what, word), bool(re.search(r"\| %s \| [^|\n]*%s" % (re.escape(word), re.escape(what)), text)), True)
    for name, words_, what in (("xcr0", "17", "XCR0"), ("long", "69", "long mode"), ("event", "70", "event"), ("deadline", "71", "deadline"), ("timer", "72–77", "all six"),
                               ("priority", "78", "task priority"), ("spurious", "79", "spurious-vector register"), ("served0", "80–83", "in service"), ("waiting0", "84–87", "that wait"),
                               ("cr2", "88", "CR2"), ("dr0", "89–92", "DR0"), ("dr6", "93", "DR6"), ("star", "94", "STAR"), ("lstar", "95, 96", "LSTAR"), ("sfmask", "97", "SFMASK"),
                               ("kernel_gs_base", "98", "KERNEL_GS_BASE"), ("tsc_aux", "99", "TSC_AUX"), ("spec_ctrl", "100", "SPEC_CTRL"), ("cr0", "18", "CR0"), ("cr3", "19", "CR3"),
                               ("cr4", "20", "CR4"), ("dr7", "21", "DR7"), ("rsp", "22", "RSP"), ("rip", "23", "RIP"), ("rflags", "24", "RFLAGS"), ("gdtr_base", "57", "GDTR"), ("idtr_base", "58", "IDTR"),
                               ("gdtr_limit", "59", "GDTR"), ("idtr_limit", "60", "IDTR"), ("debugctl", "61", "DEBUGCTL"), ("pat", "62", "PAT"), ("efer", "63", "EFER"),
                               ("blocked", "64", "interruptibility"), ("sysenter_cs", "65", "SYSENTER_CS"), ("pending_debug", "66", "pending debug"), ("sysenter_esp", "67, 68", "SYSENTER_ESP"),
                               ("es", "25–32", "selectors"), ("es_base", "33–40", "bases"), ("es_limit", "41–48", "limits"), ("es_rights", "49–56", "rights"), ("rax", "2–16", "RAX")):
        expect("the word of %s" % name, OFFSET[name] // 8, int(re.match(r"\d+", words_).group()))
        row(words_, what)
    part = text[text.index("### Who it is"):text.index("### What else")]
    for name, what in dict(mode="port", count="how many VLANs", switch="switch's stable ID", mac="card's address", link="link", binding="binding generation", policy="policy generation",
                           how="how it has its address", address="its IPv4 address", router="router's", gateway="what the gateway does", id="machine's stable ID").items():
        expect("STATE.md has %s in word %d of who it is" % (what, WORD[name]), bool(re.search(r"\| %d \| [^|\n]*%s" % (WORD[name], re.escape(what)), part)), True)


def main():
    build()
    code, keep = Code(), {}
    codec(code, keep)
    admissible(code)
    vector_state(code)
    profiles(code)
    headers(code, keep)
    heads_that_go_together(code, keep)
    devices(code, keep)
    whose(code, keep)
    rates(code)
    checksums(code)
    places()
    document()
    lines = []
    keep["profile"] = bytes_of(profile())
    for name in sorted(keep):
        (OUT / (name + ".bin")).write_bytes(keep[name])
        lines.append("%s  %s.bin  %d bytes\n" % (hashlib.sha256(keep[name]).hexdigest(), name, len(keep[name])))
    (OUT / "fixtures.txt").write_text("".join(lines))
    text = (ROOT / "docs/STATE.md").read_text()
    table = ["| `%s` | %d | `%08x` | `%s` |" % (n, len(keep[n]), crc32c(keep[n]), hashlib.sha256(keep[n]).hexdigest()[:16]) for n in sorted(keep)]
    (OUT / "golden.md").write_text("\n".join(["| What | Bytes | CRC of all | SHA-256 starts with |", "|---|---|---|---|"] + table) + "\n")
    for line in table:
        expect("the golden value %s of STATE.md" % line.split("`")[1], line in text, True)
    print("test-state.py: %d checks, %d failed; fixtures in %s" % (checks, failed, OUT))
    sys.exit(1 if failed else 0)


main()
