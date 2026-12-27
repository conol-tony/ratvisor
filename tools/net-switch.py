#!/usr/bin/env python3
"""Runs ratvisor's switches, as they are compiled, between machines, and checks who gets each frame and every byte of it.

usage: net-switch.py OUT --local [--tree DIR] [--rounds N] [--seed N]      (run tools/build.sh first)

OUT must not be there yet. It gets `report.txt`, `result.json` and, for each scenario, a capture of each port in both directions
(`SCENARIO/vmN.pcap`), which any reader of pcap files opens.

The shell has no commands for switches yet, so this runs `net_run_switched` in an ordinary Linux program, as
tools/test-regress.sh does: the machines' memory is at 4 GiB, and this script is their drivers, through the rings of virtio 0.9.5.
There is no network card in it. What is right is worked out here once more, from the frame and the ports alone, by code that
shares nothing with the crates (`expected`).

While `rv_vm` still ties a machine's virtual card to a real one (`hw_net_mac`), the program is made with a copy of that crate
in which `take_frame` does not. `standin.patch` in OUT has the difference, and the report says so. The copy is not made any more
once that crate does without.
"""
import argparse
import json
import os
import random
import shutil
import struct
import subprocess
import sys
from pathlib import Path

CRATES = ("rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_volumes rv_state rv_switch rv_nvme rv_usb rv_area rv_nic "
          "rv_vm rv_net rv_term rv_shell ratvisor").split()
AGAIN = "rv_vm rv_net rv_term rv_shell ratvisor".split()        # those that use the copy
TIED = "    if hw_net_mac(hw) == 0 || get(hw, vm, VM_STATE) != RUNS || !vm_fits(layout, base, size) {\n        return 0;"
FREE = TIED.replace("hw_net_mac(hw) == 0 || ", "")

PRIVATE, UNPLUGGED, ACCESS, TRUNK = range(4)
SHUT, FRESH, OPEN = range(3)
ROUTER = bytes.fromhex("027261747601")
MANY = b"\xff" * 6

# ---------------------------------------------------------------------------------------------------------------------------
# The program: what the script asks for, one request after the other. Numbers are 8 bytes.
# ---------------------------------------------------------------------------------------------------------------------------

RT = r"""
use rv_hw::{Hw, Layout, hw_word_put};
use rv_net::{Lease, NO_TALK, NO_TALK_SIX, Talk, TalkSix, Ways, Wires, admit, leave, net_run_switched, no_lease, no_ways, no_wires, settle, stage_of};
use rv_switch::{add_switch, graph_check, inherit, plug, unplug};
use rv_vm::{Turns, new_turns, owner_at};

unsafe extern "C" {
    safe fn script(hw: &mut Hw, layout: &Layout, turns: &mut Turns, lease: &mut Lease, ways: &mut Ways, fours: &mut [Talk; 4096], sixes: &mut [TalkSix; 4096], wires: &mut Wires);
}

#[unsafe(no_mangle)]
pub extern "C" fn t_run(hw: &mut Hw, layout: &Layout)
{
    let mut turns = new_turns();
    let mut lease = no_lease();
    let mut ways = no_ways();
    let mut fours = [NO_TALK; 4096];
    let mut sixes = [NO_TALK_SIX; 4096];
    let mut wires = no_wires();
    script(hw, layout, &mut turns, &mut lease, &mut ways, &mut fours, &mut sixes, &mut wires);
}

/// The length of what goes outside, and from bit 32 on whether there was anything to do.
#[unsafe(no_mangle)]
pub extern "C" fn t_net(hw: &mut Hw, layout: &Layout, turns: &mut Turns, lease: &mut Lease, ways: &mut Ways, fours: &mut [Talk; 4096], sixes: &mut [TalkSix; 4096], wires: &mut Wires) -> u64
{
    let frame = net_run_switched(hw, layout, turns, lease, ways, fours, sixes, wires, 0);
    frame.len % 0x1_0000_0000 + if frame.busy { 0x1_0000_0000 } else { 0 }
}

#[unsafe(no_mangle)]
pub extern "C" fn t_do(hw: &mut Hw, lease: &mut Lease, ways: &mut Ways, fours: &mut [Talk; 4096], sixes: &mut [TalkSix; 4096], wires: &mut Wires, what: u64, vm: u64, a: u64, b: u64, vlans: &[u64; 8]) -> u64
{
    if what == 1 {
        return add_switch(&mut wires.graph, a, b, 0) as u64;
    }
    if what == 2 {
        // `a` is the mode and the count, 256 times that.
        return plug(&mut wires.graph, vm, true, a % 256, b, a / 256, vlans) as u64;
    }
    if what == 3 {
        wires.graph.ports[(vm % 64) as usize].mac = a;
        return graph_check(&wires.graph) as u64;
    }
    if what == 4 {
        admit(hw, wires, vm, a != 0);
        return 1;
    }
    if what == 5 {
        return settle(hw, wires, vm) as u64;
    }
    if what == 6 {
        leave(hw, wires, ways, lease, fours, sixes, vm);
        return 1;
    }
    if what == 7 {
        hw_word_put(hw, owner_at(vm, a), b);
        return 1;
    }
    if what == 8 {
        return stage_of(hw, wires, vm);
    }
    if what == 9 {
        return wires.drops[(a % 128) as usize];
    }
    if what == 10 {
        return unplug(&mut wires.graph, vm) as u64;
    }
    if what == 11 {
        return inherit(&mut wires.graph, a, vm, b) as u64;
    }
    if what == 12 {
        wires.graph.uplink.mode = a;
        wires.graph.uplink.switch = b;
        wires.graph.uplink.count = 1;
        wires.graph.uplink.vlans = *vlans;
        return graph_check(&wires.graph) as u64;
    }
    0
}
"""

C = r"""
#include "layout.h"
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef unsigned long long u64;
extern u64 shared_words[], vm_ranges[], rv_mac[], rv_buffer[], area_memory[];
extern void (*__init_array_start[])(void), (*__init_array_end[])(void);
void t_run(void *hw, u64 *layout);
u64 t_net(void *, u64 *, void *, void *, void *, void *, void *, void *);
u64 t_do(void *, void *, void *, void *, void *, void *, u64, u64, u64, u64, u64 *);
static long sys(long n, long a, long b, long c, long d, long e, long f) {
    register long r10 asm("r10") = d, r8 asm("r8") = e, r9 asm("r9") = f; long r;
    asm volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c), "r"(r10), "r"(r8), "r"(r9) : "rcx", "r11", "memory");
    return r;
}
static void end(int code) { for (;;) sys(231, code, 0, 0, 0, 0, 0); }
static void say(const void *p, u64 n) { while (n) { long k = sys(1, 1, (long)p, n, 0, 0, 0); if (k <= 0) end(4); p = (const u8 *)p + k; n -= k; } }
static int hear(void *p, u64 n) { while (n) { long k = sys(0, 0, (long)p, n, 0, 0, 0); if (k <= 0) return 0; p = (u8 *)p + k; n -= k; } return 1; }

/* Machine N's 2 MiB are at 4 GiB + N * 2 MiB. Its rings have 128 places: what it gets at 0x10000, and what it sends at 0x20000. */
#define BASE 0x100000000ull
#define SIZE 0x200000ull
#define GOT 0x10000ull
#define SENT 0x20000ull
#define GOT_DATA 0x80000ull
#define SENT_DATA 0x100000ull
static u8 *memory(u64 vm) { return (u8 *)(BASE + vm * SIZE); }
static u64 *at(u64 vm, u64 word) { return &shared_words[24576 + vm * 64 + word]; }
#define R16(m, a) (*(volatile u16 *)((m) + (a)))
#define R32(m, a) (*(volatile u32 *)((m) + (a)))
#define R64(m, a) (*(volatile u64 *)((m) + (a)))
static u16 seen[64][2];
static void start(u64 vm) {
    u8 *m = memory(vm);
    for (u64 i = 0; i < SIZE; i += 8) R64(m, i) = 0;
    vm_ranges[vm * 2] = BASE + vm * SIZE; vm_ranges[vm * 2 + 1] = SIZE;
    for (int i = 1; i < 62; i++) *at(vm, i) = 0;
    *at(vm, 3) = 1; *at(vm, 41) = 4;
    *at(vm, 52) = GOT / 4096; *at(vm, 53) = 0xffff; *at(vm, 57) = SENT / 4096; *at(vm, 58) = 0xffff;
    R16(m, GOT + 2048) = R16(m, SENT + 2048) = 1;
    seen[vm][0] = seen[vm][1] = 0;
}
static void offer(u8 *m, u64 ring, u64 to, u64 len, u64 flags) {
    u64 idx = R16(m, ring + 2050), n = idx % 128;
    R64(m, ring + n * 16) = to + n * 2048; R32(m, ring + n * 16 + 8) = len; R16(m, ring + n * 16 + 12) = flags; R16(m, ring + n * 16 + 14) = 0;
    R16(m, ring + 2052 + n * 2) = n; R16(m, ring + 2050) = idx + 1;
}
u8 __wrap_hw_in8(void *h, u16 port) { return port == 0x3fd ? 0x20 : 0; }
void __wrap_hw_out8(void *h, u16 port, u8 v) {}
u64 __wrap_hw_rdmsr(void *h, u32 i) { return 0; }
void __wrap_hw_wrmsr(void *h, u32 i, u64 v) {}
void __wrap_hw_ipi(void *h, u64 to, u64 c) {}
u64 __wrap_hw_vmread(void *h, u64 field, u64 *out) { *out = 0; return 0; }
u64 __wrap_hw_vmwrite(void *h, u64 field, u64 value) { return 0; }

void script(void *hw, u64 *layout, void *turns, void *lease, void *ways, void *fours, void *sixes, void *wires) {
    static u8 data[4096];
    u64 q[13], r;
    while (hear(q, sizeof q)) {                         /* what, vm, a, b, and eight numbers more; and the bytes' length */
        u64 vm = q[1] % 64; u8 *m = memory(vm);
        if (q[12] > sizeof data || !hear(data, q[12])) end(5);
        r = 0;
        if (q[0] < 100) r = t_do(hw, lease, ways, fours, sixes, wires, q[0], vm, q[2], q[3], q + 4);
        else if (q[0] == 100) start(vm);
        else if (q[0] == 101) {                         /* sends: ten bytes that nobody is to see, and the frame */
            u64 n = R16(m, SENT + 2050) % 128; u8 *to = m + SENT_DATA + n * 2048;
            for (int i = 0; i < 10; i++) to[i] = 0xa5;
            for (u64 i = 0; i < q[12]; i++) to[10 + i] = data[i];
            offer(m, SENT, SENT_DATA, 10 + q[12], 0);
        } else if (q[0] == 102) {                       /* has room for `a` more */
            for (u64 i = 0; i < q[2]; i++) {
                u64 n = R16(m, GOT + 2050) % 128;
                for (u64 k = 0; k < 2048; k++) m[GOT_DATA + n * 2048 + k] = 0xee;
                offer(m, GOT, GOT_DATA, 2048, 2);
            }
        } else if (q[0] == 103) {                       /* what it got: how many, and each one's length and 2048 bytes */
            u16 now = R16(m, GOT + 4098); r = (u16)(now - seen[vm][0]);
            say(&r, 8);
            while (seen[vm][0] != now) {
                u64 k = seen[vm][0]++ % 128, n = R32(m, GOT + 4100 + k * 8) % 128, len = R32(m, GOT + 4104 + k * 8);
                say(&len, 8); say(m + GOT_DATA + n * 2048, 2048);
            }
            continue;
        } else if (q[0] == 104) r = R16(m, SENT + 4098);                        /* how many were taken from it */
        else if (q[0] == 105) r = t_net(hw, layout, turns, lease, ways, fours, sixes, wires);
        else if (q[0] == 106) rv_mac[0] = q[2];
        else end(6);
        say(&r, 8);
    }
}
static u64 layout[11]; static u8 *block;
static void fault(int signal, void *info, u64 *context) {
    static char t[] = "fault at 0x0000000000000000\n"; u64 a = context[21];
    for (int i = 26; i > 10; i--, a /= 16) t[i] = "0123456789abcdef"[a % 16];
    sys(1, 2, (long)t, sizeof t - 1, 0, 0, 0); end(3);
}
void t_main(void) {
    u64 action[4] = {(u64)fault, 0x04000004, (u64)fault, 0};
    sys(13, 4, (long)action, 0, 8, 0, 0); sys(13, 11, (long)action, 0, 8, 0, 0); sys(13, 7, (long)action, 0, 8, 0, 0);
    if (sys(9, BASE, 0x40000000, 3, 0x4022 | 0x100000, -1, 0) != (long)BASE) end(2);
    rv_buffer[0] = sys(9, 0, 0x800000, 3, 0x4022, -1, 0);
    area_memory[0] = sys(9, 0, RV_WORK, 3, 0x4022, -1, 0);
    layout[0] = RV_BASE; layout[1] = RV_IMAGE_MAX; layout[7] = 4; layout[8] = 5;
    for (void (**f)(void) = __init_array_start; f < __init_array_end; f++) (*f)();
    t_run(block, layout);
    end(0);
}
void t_begin(void) {
    block = (u8 *)((sys(9, 0, 2 * RV_CPU_BLOCK, 3, 0x4022, -1, 0) + RV_CPU_BLOCK - 1) & ~(RV_CPU_BLOCK - 1ll));
    u64 top = (u64)block + RV_CPU_BLOCK - 8, *record = (u64 *)(block + CPU_DATA + 0x80);
    *(u64 *)top = (u64)block + CPU_STACK_LIMIT; record[1] = record[4] = top;
    asm volatile("mov %0, %%rsp; call t_main" : : "r"(top - 8));
}
asm(".globl t_start\nt_start: and $-16, %rsp\n call t_begin\n hlt");
"""


def make(tree, out):
    """Compiles the program. The result is its path, and whether the copy of `rv_vm` was needed."""
    home = Path(os.environ.get("RATTLE_HOME", Path.home() / ".rattle"))
    rattle, library = home / "bin/rattle", home / "toolchain/root/bazel-out/k8-fastbuild/bin/library"
    core = library / "core"
    out.mkdir(parents=True)

    def run(*args, **more):
        subprocess.run([str(a) for a in args], check=True, cwd=tree, **more)

    source = (tree / "crates/rv_vm/src/lib.rt").read_text()
    tied = source.count(TIED)
    if tied > 1:
        sys.exit("net-switch.py: more than one `take_frame` in rv_vm")
    if not tied and "hw_net_mac(hw) == 0" in source.split("fn take_frame(")[1].split("\n}\n")[0]:
        sys.exit("net-switch.py: rv_vm's `take_frame` is not the one that this script knows")
    again = AGAIN if tied else []
    for crate in again:
        shutil.copytree(tree / "crates" / crate / "src", out / "src" / crate)
    if tied:
        (out / "src/rv_vm/lib.rt").write_text(source.replace(TIED, FREE))
        diff = subprocess.run(["diff", "-u", tree / "crates/rv_vm/src/lib.rt", out / "src/rv_vm/lib.rt"], stdout=subprocess.PIPE)
        (out.parent / "standin.patch").write_bytes(diff.stdout)
    interfaces = ["--interface", core / "core.rti", "--codegen-interface", core / "core.rtc"]
    bodies, objects = [core / "core.rtg"], []

    def compile_crate(name, root):
        run(rattle, "interface", "--crate-name", name, "--output", out / f"{name}.rti", "--codegen-output", out / f"{name}.rtc", *interfaces, root)
        run(rattle, "bodies", "--crate-name", name, "--output", out / f"{name}.rtb", "--export-output", out / f"{name}.rtg", *interfaces, root)
        run(rattle, "object", "--crate-name", name, "--output", out / f"{name}.rts", out / f"{name}.rtb", *bodies)

    for crate in CRATES:
        built = tree / "build"
        if crate in again:
            built = out
            compile_crate(crate, out / "src" / crate / "lib.rt")
        interfaces += ["--interface", built / f"{crate}.rti", "--codegen-interface", built / f"{crate}.rtc"]
        bodies.append(built / f"{crate}.rtg")
        objects.append(built / f"{crate}.rts")
    (out / "netswitch.rt").write_text(RT)
    (out / "netswitch.c").write_text(C)
    compile_crate("netswitch", out / "netswitch.rt")
    objects.append(out / "netswitch.rts")
    run(rattle, "imports", "--crate-name", "netswitch", "--output", out / "imports.o", *objects, core / "core.rts")
    run("gcc", "-c", "-O1", "-ffreestanding", "-fno-stack-protector", "-fno-pic", "-mno-red-zone", "-mgeneral-regs-only", "-Iboot",
        "-o", out / "netswitch.o", out / "netswitch.c")
    names = "shared_words vm_ranges rv_mac rv_buffer area_memory".split()
    run("objcopy", *[f"--globalize-symbol={n}" for n in names], "build/hv.o", out / "hv.o")
    wraps = [f"--wrap={n}" for n in "hw_out8 hw_in8 hw_rdmsr hw_wrmsr hw_ipi hw_vmread hw_vmwrite".split()]
    run("ld", "-m", "elf_x86_64", "-static", "-nostdlib", "-z", "noexecstack", "-T", "boot/hv.ld", "-e", "t_start", *wraps,
        "-o", out / "netswitch.image", out / "hv.o", out / "netswitch.o", out / "imports.o")
    run(rattle, "link", "--unproved", "--crate-name", "netswitch", "--table-space", "65536", "--output", out / "netswitch",
        "--image", out / "netswitch.image", *objects, core / "core.rts")
    (out / "netswitch").chmod(0o755)
    return out / "netswitch", bool(tied)


# ---------------------------------------------------------------------------------------------------------------------------
# What is right, by the ports alone.
# ---------------------------------------------------------------------------------------------------------------------------

TAGS = {0x8100, 0x88a8, 0x9100, 0x9200, 0x9300}


def take_in(port, frame):
    """The VLAN and the frame without its tag, or None if it may not come in at the port."""
    if port["mode"] not in (ACCESS, TRUNK) or not 14 <= len(frame) <= 1518:
        return None
    source, kind = frame[6:12], int.from_bytes(frame[12:14], "big")
    if source != port["mac"] or frame[0:5] == b"\x01\x80\xc2\x00\x00" and frame[5] < 16:
        return None
    if port["mode"] == ACCESS:
        return None if kind in TAGS or len(frame) > 1514 else (port["vlans"][0], frame)
    if kind != 0x8100 or len(frame) < 18 or int.from_bytes(frame[16:18], "big") in TAGS:
        return None
    vlan = int.from_bytes(frame[14:16], "big") & 0xfff
    return (vlan, frame[:12] + frame[16:]) if vlan in port["vlans"] else None


def expected(ports, sender, frame):
    """What each machine is to get: {machine: bytes}."""
    came = take_in(ports[sender], frame)
    if came is None:
        return {}
    vlan, plain = came
    gets = {}
    for vm, port in ports.items():
        if vm == sender or port["mode"] not in (ACCESS, TRUNK) or port["switch"] != ports[sender]["switch"] or vlan not in port["vlans"]:
            continue
        if plain[0] & 1 or plain[:6] == port["mac"]:
            gets[vm] = plain if port["mode"] == ACCESS else plain[:12] + b"\x81\x00" + vlan.to_bytes(2, "big") + plain[12:]
    return gets


# ---------------------------------------------------------------------------------------------------------------------------
# The machines' side.
# ---------------------------------------------------------------------------------------------------------------------------

class Wrong(Exception):
    pass


class Lab:
    def __init__(self, program, folder, report):
        folder.mkdir(parents=True)
        self.folder, self.report, self.checks, self.frames, self.ticks = folder, report, 0, 0, 0
        self.errors = open(folder / "stderr.txt", "w+b")
        self.program = subprocess.Popen([program], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors)
        self.ports, self.captures = {}, {}

    def end(self):
        self.program.stdin.close()
        code = self.program.wait(timeout=20)
        for f in self.captures.values():
            f.close()
        self.errors.close()
        return code

    def read(self, n):
        data = self.program.stdout.read(n)
        if len(data) != n:
            raise Wrong(f"the program ended ({self.program.wait(timeout=20)})")
        return data

    def ask(self, what, vm=0, a=0, b=0, more=(), data=b""):
        numbers = list(more) + [0] * (8 - len(more))
        self.program.stdin.write(struct.pack("<13Q", what, vm, a, b, *numbers, len(data)) + data)
        self.program.stdin.flush()
        return struct.unpack("<Q", self.read(8))[0]

    def is_(self, what, got, want):
        self.checks += 1
        if got != want:
            raise Wrong(f"{what}: {got!r}, not {want!r}")

    def capture(self, vm, frame):
        if vm not in self.captures:
            f = self.captures[vm] = open(self.folder / f"vm{vm}.pcap", "wb")
            f.write(struct.pack("<IHHiIII", 0xa1b2c3d4, 2, 4, 0, 0, 2048, 1))
        self.ticks += 1
        self.captures[vm].write(struct.pack("<IIII", self.ticks // 1000000, self.ticks % 1000000, len(frame), len(frame)) + frame)

    def machine(self, vm, mode=PRIVATE, switch=0, vlans=(), room=32, admit=True):
        mac = bytes([2, 0x52, 0x56, 0, 1, vm])
        self.ask(100, vm)
        self.ask(3, vm, int.from_bytes(mac, "big"))
        self.ask(7, vm, 6, int.from_bytes(mac, "little"))
        self.ports[vm] = {"mode": PRIVATE, "switch": 0, "vlans": [], "mac": mac}
        self.room(vm, room)
        if mode != PRIVATE:
            self.plug(vm, mode, switch, vlans, admit)

    def plug(self, vm, mode, switch, vlans, admit=True, works=1):
        self.is_(f"plug {vm}", self.ask(2, vm, mode + 256 * len(vlans), switch, vlans), works)
        if works:
            self.ports[vm].update(mode=mode, switch=switch, vlans=list(vlans))
            if admit:
                self.ask(4, vm)

    def room(self, vm, n):
        self.ask(102, vm, n)

    def send(self, vm, frame):
        self.frames += 1
        self.capture(vm, frame)
        self.ask(101, vm, data=frame)

    def got(self, vm):
        """The frames that a machine has got since, with what is around each looked at."""
        frames = []
        for _ in range(self.ask(103, vm)):
            size, data = struct.unpack("<Q", self.read(8))[0], self.read(2048)
            self.is_("the ten bytes before a frame", data[:10], bytes(10))
            self.is_("what is behind a frame", data[size:].strip(b"\xee"), b"")
            self.capture(vm, data[10:size])
            frames.append(data[10:size])
        return frames

    def run(self, most=200):
        """Runs the network until it has nothing to do. The result is the lengths of what went outside."""
        out = []
        for _ in range(most):
            r = self.ask(105)
            if r % 2**32:
                out.append(r % 2**32)
            if not r >> 32:
                return out
        raise Wrong("the network does not come to rest")

    def deliver(self, vm, frame, want=None):
        """Sends one frame, and looks that just those get it that should, once, and every byte is right."""
        want = expected(self.ports, vm, frame) if want is None else want
        self.send(vm, frame)
        self.run()
        for other in self.ports:
            got = self.got(other)
            self.is_(f"how many frames machine {other} gets of one from {vm}", len(got), int(other in want))
            if got:
                self.is_(f"the bytes that machine {other} gets of one from {vm}", got[0], want[other])
            self.room(other, len(got))
        return want


def frame_of(to, source, body, kind=0x0800, tag=None, tag_type=0x8100):
    head = to + source + (struct.pack(">HH", tag_type, tag) if tag is not None else b"")
    return head + kind.to_bytes(2, "big") + body


def body_of(n, seed=0):
    return bytes((i * 7 + i // 251 + seed) % 256 for i in range(n))


def dhcp(mac, tag=None):
    udp = struct.pack(">HHHH", 68, 67, 308, 0) + b"\x01\x01\x06\0" + bytes(24) + mac + bytes(202) + bytes.fromhex("63825363350101ff") + bytes(56)
    ip = struct.pack(">BBHHHBBHII", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, 0, 0xffffffff)
    return frame_of(MANY, mac, ip + udp, tag=tag)


def arp(mac, own, asks, kind=1):
    return frame_of(MANY, mac, struct.pack(">HHBBH", 1, 0x800, 6, 4, kind) + mac + own + bytes(6) + asks + bytes(18), kind=0x0806)


# ---- The scenarios. Machines 0, 1 and 2 are the three; more are there only where one says so.

def three(lab, two_vlans=False, room=32):
    """0 and 1 at access ports of VLAN 10 of switch 7, and 2 at a trunk there with 10 and 20."""
    lab.is_("a switch", lab.ask(1, 0, 7, 1), 1)
    lab.is_("another", lab.ask(1, 0, 9, 2), 1)
    lab.machine(0, ACCESS, 7, [10])
    lab.machine(1, ACCESS, 7, [20 if two_vlans else 10], room=room)
    lab.machine(2, TRUNK, 7, [10, 20])


def mac(lab, vm):
    return lab.ports[vm]["mac"]


def unicast(lab, rng, rounds):
    three(lab)
    for size in (0, 1, 46, 100, 1499, 1500):
        want = lab.deliver(0, frame_of(mac(lab, 1), mac(lab, 0), body_of(size)))
        lab.is_("only machine 1", list(want), [1])
        want = lab.deliver(1, frame_of(mac(lab, 0), mac(lab, 1), body_of(size, 3)))
        lab.is_("only machine 0", list(want), [0])
    lab.is_("nobody has that card", lab.deliver(0, frame_of(bytes.fromhex("025256000177"), mac(lab, 0), body_of(60))), {})
    lab.is_("not back to itself", lab.deliver(0, frame_of(mac(lab, 0), mac(lab, 0), body_of(60))), {})


def lengths(lab, rng, rounds):
    """1514 bytes become 1518 at the trunk, and 1514 again."""
    three(lab)
    body = body_of(1500)
    want = lab.deliver(0, frame_of(mac(lab, 2), mac(lab, 0), body))
    lab.is_("with its tag", [(k, len(v)) for k, v in want.items()], [(2, 1518)])
    want = lab.deliver(2, frame_of(mac(lab, 0), mac(lab, 2), body, tag=10))
    lab.is_("without it", [(k, len(v)) for k, v in want.items()], [(0, 1514)])
    for tag in (0xa00a, 0x100a, 0xf00a):            # what else a tag says is not the switch's, and does not go on
        lab.deliver(2, frame_of(mac(lab, 0), mac(lab, 2), body, tag=tag))
    for size in (1501, 1502, 1504, 1505, 1600):     # too long without a tag, and with one
        lab.is_("too long", lab.deliver(0, frame_of(mac(lab, 1), mac(lab, 0), body_of(size))), {})
    for size in (1501, 1502, 1600):
        lab.is_("too long with a tag", lab.deliver(2, frame_of(mac(lab, 0), mac(lab, 2), body_of(size), tag=10)), {})


def tags(lab, rng, rounds):
    three(lab, two_vlans=True)
    lab.is_("VLAN 10", list(lab.deliver(2, frame_of(MANY, mac(lab, 2), body_of(80), tag=10))), [0])
    lab.is_("VLAN 20", list(lab.deliver(2, frame_of(MANY, mac(lab, 2), body_of(80), tag=20))), [1])
    lab.is_("not between them", lab.deliver(0, frame_of(mac(lab, 1), mac(lab, 0), body_of(80))), {})
    for what, frame in {
        "a VLAN that the trunk has not": frame_of(MANY, mac(lab, 2), body_of(80), tag=30),
        "VLAN 0": frame_of(MANY, mac(lab, 2), body_of(80), tag=0),
        "VLAN 4095": frame_of(MANY, mac(lab, 2), body_of(80), tag=4095),
        "no tag at a trunk": frame_of(MANY, mac(lab, 2), body_of(80)),
        "no tag, and the VLAN where it would be": frame_of(MANY, mac(lab, 2), b"\0\x0a" + body_of(80)),
        "a provider's tag": frame_of(MANY, mac(lab, 2), body_of(80), tag=10, tag_type=0x88a8),
        "a tag in a tag": frame_of(MANY, mac(lab, 2), b"\0\x14" + body_of(80), tag=10, kind=0x8100),
        "a provider's tag in a tag": frame_of(MANY, mac(lab, 2), b"\0\x14" + body_of(80), tag=10, kind=0x88a8),
        "a tag that is cut": MANY + mac(lab, 2) + b"\x81\0\0",
        "a tag and nothing else": MANY + mac(lab, 2) + b"\x81\0\0\x0a",
    }.items():
        before = lab.ask(9, a=2 * 2)
        lab.is_(what, lab.deliver(2, frame), {})
        lab.is_(what + " is counted", lab.ask(9, a=2 * 2), before + 1)
    lab.is_("a tag at an access port", lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(80), tag=10)), {})


def same_vlan(lab, rng, rounds):
    """The same VLAN at two switches is two networks."""
    three(lab)
    lab.machine(3, ACCESS, 9, [10])
    lab.machine(4, TRUNK, 9, [10, 20])
    lab.is_("at the first", sorted(lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(60)))), [1, 2])
    lab.is_("at the second", sorted(lab.deliver(3, frame_of(MANY, mac(lab, 3), body_of(60)))), [4])
    lab.is_("not to a card of the other", lab.deliver(0, frame_of(mac(lab, 3), mac(lab, 0), body_of(60))), {})
    lab.is_("nor from there", lab.deliver(4, frame_of(mac(lab, 2), mac(lab, 4), body_of(60), tag=10)), {})


def sources(lab, rng, rounds):
    three(lab)
    for source in (mac(lab, 1), ROUTER, MANY, bytes(6), bytes([2, 0x52, 0x56, 0, 1, 9]), bytes([3]) + mac(lab, 0)[1:]):
        lab.is_("not its own card", lab.deliver(0, frame_of(mac(lab, 2), source, body_of(60))), {})
    lab.is_("counted", lab.ask(9, a=0), 6)
    lab.is_("for bridges only", lab.deliver(0, frame_of(bytes.fromhex("0180c200000e"), mac(lab, 0), body_of(60))), {})


def flood(lab, rng, rounds):
    """All 64 ports, and each gets one."""
    lab.is_("a switch", lab.ask(1, 0, 7, 1), 1)
    for vm in range(64):
        lab.machine(vm, *((TRUNK, 7, [5, 10, 4094]) if vm % 3 == 2 else (ACCESS, 7, [10])))
    for vm in (0, 2, 63):
        tag = 10 if vm % 3 == 2 else None
        lab.is_("all the others", len(lab.deliver(vm, frame_of(MANY, mac(lab, vm), body_of(1500), tag=tag))), 63)
    lab.is_("the trunks", len(lab.deliver(2, frame_of(MANY, mac(lab, 2), body_of(1500), tag=4094))), 20)


def busy(lab, rng, rounds):
    """A machine without room gets nothing, holds nobody up, and gets nothing late or twice."""
    three(lab, room=0)
    lab.machine(3, ACCESS, 7, [10])                            # after the one without room, and of the same kind
    frames = [frame_of(MANY, mac(lab, 0), body_of(200, n)) for n in range(5)]
    for f in frames:
        lab.send(0, f)
    lab.run()
    lab.is_("those with room", [len(f) for f in lab.got(2)], [218] * 5)
    lab.is_("and after it", lab.got(3), frames)
    lab.is_("the one without", lab.got(1), [])
    lab.is_("counted", lab.ask(9, a=3), 5)
    lab.is_("all taken", lab.ask(104, 0), 5)
    lab.room(1, 1)
    lab.room(2, 5)
    lab.run()
    lab.is_("nothing late", lab.got(1), [])
    for f in frames[:2]:
        lab.send(0, f)
    lab.run()
    lab.is_("one, where there is room for one", lab.got(1), frames[:1])


def shut(lab, rng, rounds):
    """Another generation of the owner, or of the port, has no network until it is let in; and none of what it sent before."""
    three(lab)
    hello = frame_of(MANY, mac(lab, 1), body_of(90))
    lab.is_("before", len(lab.deliver(1, hello)), 2)
    lab.ask(7, 1, 0, 5)                                        # another machine has the place
    lab.is_("stage", lab.ask(8, 1), SHUT)
    lab.is_("nothing from it", lab.deliver(1, hello, {}), {})
    lab.is_("only the other", list(lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(90)), {2: frame_of(MANY, mac(lab, 0), body_of(90), tag=10)})), [2])
    lab.is_("not settled", lab.ask(5, 1), 0)
    lab.ask(4, 1, 1)                                           # and it is let in as a clone
    lab.is_("stage", lab.ask(8, 1), FRESH)
    lab.is_("not yet", lab.deliver(1, hello, {}), {})
    ask = dhcp(mac(lab, 1))
    lab.is_("only what gives it an address", len(lab.deliver(1, ask)), 2)
    lab.is_("settled", lab.ask(5, 1), 1)
    lab.is_("once", lab.ask(5, 1), 0)
    lab.is_("then all", len(lab.deliver(1, hello)), 2)
    lab.ports[1].update(vlans=[20])                            # the port is moved, and the gate is shut by that alone
    lab.is_("moved", lab.ask(2, 1, ACCESS + 256, 7, [20]), 1)
    lab.is_("stage", lab.ask(8, 1), SHUT)
    lab.is_("nothing from it", lab.deliver(1, hello, {}), {})
    lab.ask(4, 1)
    lab.is_("the new VLAN", list(lab.deliver(1, hello)), [2])
    lab.ask(6, 1)
    lab.is_("left", lab.deliver(1, hello, {}), {})
    lab.is_("unplugged", lab.ask(10, 0), 1)
    lab.ports[0].update(mode=UNPLUGGED, switch=0, vlans=[])
    lab.ask(4, 0)
    lab.is_("nothing from it", lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(60))), {})
    lab.is_("nor to it", lab.deliver(2, frame_of(mac(lab, 0), mac(lab, 2), body_of(60), tag=10)), {})


def clone(lab, rng, rounds):
    """A clone's port is its parent's but for the card, and what still comes from the parent's card is dropped."""
    three(lab)
    lab.machine(5)
    child = bytes([2, 0x52, 0x56, 0, 9, 5])
    lab.is_("inherits", lab.ask(11, 5, 2, int.from_bytes(child, "big")), 1)
    lab.ports[5].update(mode=TRUNK, switch=7, vlans=[10, 20], mac=child)
    old, new = (frame_of(MANY, m, body_of(70), tag=20) for m in (mac(lab, 2), child))
    lab.is_("shut from the first", lab.deliver(5, old, {}), {})
    lab.ask(4, 5, 1)
    lab.is_("the parent's card", lab.deliver(5, dhcp(mac(lab, 2), tag=20)), {})
    lab.is_("its own, too soon", lab.deliver(5, new, {}), {})
    lab.is_("its own address", list(lab.deliver(5, dhcp(child, tag=20))), [2])
    lab.ask(5, 5)
    lab.is_("its own", list(lab.deliver(5, new)), [2])
    lab.is_("the parent's still", lab.deliver(5, old), {})
    lab.is_("a card that is there", lab.ask(11, 5, 2, int.from_bytes(mac(lab, 0), "big")), 0)


def private(lab, rng, rounds):
    """Machines with a private network have ratvisor and nobody else, without a card outside too."""
    lab.is_("a switch", lab.ask(1, 0, 7, 1), 1)
    lab.machine(0)
    lab.machine(1)
    lab.machine(2, ACCESS, 7, [10])
    for vm in (0, 1):
        own, router = bytes([10, 213, vm, 2]), bytes([10, 213, vm, 1])
        lab.send(vm, arp(mac(lab, vm), own, router))
        lab.send(vm, dhcp(mac(lab, vm)))
        lab.send(vm, frame_of(mac(lab, 1 - vm), mac(lab, vm), body_of(100)))
        lab.send(vm, arp(mac(lab, 2), own, router))            # not from its own card
        lab.send(vm, frame_of(ROUTER, mac(lab, vm), body_of(1501)))
        lab.send(vm, arp(mac(lab, vm), own, router).ljust(1518, b"\0"))     # too long without a tag
    lab.run()
    for vm in (0, 1):
        got = [f for f in lab.got(vm) if f[12:14] != b"\x86\xdd"]
        lab.is_("two answers", [f[12:14].hex() for f in got], ["0806", "0800"])
        lab.is_("from ratvisor to it", [(f[:6], f[6:12]) for f in got][0], (mac(lab, vm), ROUTER))
        lab.is_("its own address", got[1][58:62], bytes([10, 213, vm, 2]))
    lab.is_("not to the switch", lab.got(2), [])
    lab.is_("nor from it", lab.deliver(2, arp(mac(lab, 2), bytes([10, 213, 2, 2]), bytes([10, 213, 2, 1])), {}), {})
    lab.machine(3, ACCESS, 7, [10])
    lab.is_("the switch works beside a private machine 0", list(lab.deliver(2, frame_of(MANY, mac(lab, 2), body_of(60)))), [3])


def beside(lab, rng, rounds):
    """A private machine is served beside a machine 0 that is at a switch."""
    three(lab)
    lab.machine(5)
    lab.send(5, arp(mac(lab, 5), bytes([10, 213, 5, 2]), bytes([10, 213, 5, 1])))
    lab.run()
    lab.is_("an answer", [f[12:14].hex() for f in lab.got(5) if f[12:14] != b"\x86\xdd"], ["0806"])
    lab.is_("and nobody else hears it", [lab.got(vm) for vm in range(3)], [[], [], []])


def outside(lab, rng, rounds):
    """With a card and an uplink nothing of the switches goes outside: that is not there yet."""
    three(lab)
    lab.is_("an uplink", lab.ask(12, 0, ACCESS, 7, [10]), 1)
    lab.ask(106, 0, 0x010203040502)
    before = lab.run()
    lab.is_("ratvisor's own questions are short", max(before, default=0) <= 342, True)
    for vm, tag in ((0, None), (1, None), (2, 10)):
        for to in (MANY, bytes.fromhex("02aabbccddee"), ROUTER):
            lab.send(vm, frame_of(to, mac(lab, vm), body_of(1400), tag=tag))
    lab.is_("nothing goes outside", [n for n in lab.run() if n > 342], [])


def refused(lab, rng, rounds):
    """What is no graph is refused, and changes nothing."""
    three(lab)
    for mode, switch, vlans in ((ACCESS, 7, []), (ACCESS, 7, [10, 20]), (ACCESS, 8, [10]), (ACCESS, 0, [10]), (ACCESS, 7, [0]),
                                (ACCESS, 7, [4095]), (TRUNK, 7, []), (TRUNK, 7, [10, 10]), (TRUNK, 7, [10, 4095]), (4, 7, [10]),
                                (PRIVATE, 7, [])):
        lab.plug(1, mode, switch, vlans, works=0)
    lab.is_("a switch twice", lab.ask(1, 0, 7, 1), 0)
    lab.is_("as before", len(lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(60)))), 2)


def anything(lab, rng, rounds):
    """Any ports, and any frames, right and wrong."""
    lab.is_("a switch", lab.ask(1, 0, 7, 1), 1)
    lab.is_("another", lab.ask(1, 0, 9, 2), 1)
    vlans = [1, 10, 20, 4094]
    for vm in range(8):
        if rng.random() < 0.5:
            lab.machine(vm, ACCESS, rng.choice((7, 9)), [rng.choice(vlans)])
        else:
            lab.machine(vm, TRUNK, rng.choice((7, 9)), rng.sample(vlans, rng.randint(1, 4)))
    passed = 0
    for n in range(rounds):
        vm = rng.randrange(8)
        trunk = (lab.ports[vm]["mode"] == TRUNK) != (rng.random() < 0.05)
        to = MANY if rng.random() < 0.3 else mac(lab, rng.randrange(8))
        source = mac(lab, vm if rng.random() < 0.95 else rng.randrange(8))
        size = rng.choice((0, 1, 2, 46, rng.randrange(1500), 1499, 1500, 1501, 1504))
        tag = rng.choice(vlans + [2, 0]) + (rng.randrange(16) << 12) if trunk else None
        kind = rng.choice((0x0800, 0x0806, 0x86dd, 46, 0x8100 if rng.random() < 0.1 else 0x0800))
        frame = frame_of(to, source, bytes(rng.randrange(256) for _ in range(size)), kind, tag)
        if rng.random() < 0.03:
            frame = frame[:rng.randrange(20)]
        passed += bool(lab.deliver(vm, frame))
    lab.is_("some of them go on", passed > rounds // 10, True)


SCENARIOS = [unicast, lengths, tags, same_vlan, sources, flood, busy, shut, clone, private, beside, outside, refused, anything]


def main():
    ask = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ask.add_argument("out", type=Path)
    ask.add_argument("--local", action="store_true", help="the switches between machines, without a card outside")
    ask.add_argument("--tree", type=Path, default=Path(__file__).resolve().parent.parent, help="another checkout that is built")
    ask.add_argument("--rounds", type=int, default=600, help="how many frames of any kind")
    ask.add_argument("--seed", type=int, default=20)
    args = ask.parse_args()
    if not args.local:
        ask.error("only --local is there: what goes outside comes later")
    out = args.out.resolve()
    if out.exists():
        sys.exit(f"net-switch.py: {out} is there already")
    out.mkdir(parents=True)
    program, tied = make(args.tree.resolve(), out / "program")
    lines, results = [], []

    def tell(line):
        print(line, flush=True)
        lines.append(line)

    tell("a compiled program, no card outside" + ("; with a copy of rv_vm whose take_frame does not ask for one (standin.patch)" if tied else ""))
    for scenario in SCENARIOS:
        name = scenario.__name__
        lab, problem = Lab(program, out / name, tell), None
        try:
            scenario(lab, random.Random(args.seed), args.rounds)
        except (Wrong, BrokenPipeError) as e:
            problem = str(e) or type(e).__name__
        code = lab.end()
        problem = problem or (f"the program ended with {code}" if code else None)
        results.append({"scenario": name, "ok": problem is None, "problem": problem, "checks": lab.checks, "frames": lab.frames})
        tell(f"{'ok   ' if problem is None else 'WRONG'} {name}: {lab.frames} frames, {lab.checks} checks" + (f": {problem}" if problem else ""))
    good = all(r["ok"] for r in results)
    tell(f"{'all as it should be' if good else 'WRONG'}: {sum(r['checks'] for r in results)} checks in {len(results)} scenarios")
    (out / "report.txt").write_text("\n".join(lines) + "\n")
    (out / "result.json").write_text(json.dumps({"ok": good, "standin": tied, "seed": args.seed, "scenarios": results}, indent=1) + "\n")
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
