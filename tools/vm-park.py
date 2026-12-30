#!/usr/bin/env python3
"""Parks a running machine, and has it go on, in QEMU: the release gate of rv_vm's parking (docs/STATE.md).

The shell has no command for this yet, so this builds a private copy of ratvisor under RUN_DIR/tree, with three keys for the test
in the crate `ratvisor` (HOOK below), and nothing else changed. That copy is not proved, and nothing of it is for use.

  Ctrl-P  parks machine 0, makes the cut, waits, and releases it
  Ctrl-N  parks it, makes the cut, takes its processors, devices and memory out, stops and wipes it, and puts all of that in again
  Ctrl-T  parks it, and gives that up before a cut

In the machine a program (GUEST below) keeps every processor busy and looks at itself: vector registers, the time-stamp counter over all
processors, timers, wakeups from one processor to another, and blocks on its disk. It says once a second what it found.

The copy also notes, at each entry of machine 0, the offset that its VMCS has for the time-stamp counter, and the guest's time then (PROBE).
So each job checks that all processors have the clock that the cut is made by, that no guest time before the cut is after it, and that the
first guest time after the release is not before it. The two that start new machines, and how long the host let QEMU wait, are told too:
a second machine's memory is cleared and its Linux loaded by the processor that the first one shares, which takes seconds on a busy host.

usage: vm-park.py RUN_DIR --vcpus N [--rounds N] [--first cut|cancel] [--mib MIB] [--keep-tree] [--control NAME]

With --control the private copy also has a defect in `import` (CONTROLS below), and only the job that puts processors in again is done, once. Then the
run passes only if that job ends at the very check that the defect is for: a test that does not see it fails.

RUN_DIR gets result.txt, serial.log, and the tree. The exit status is 0 only if every check passed. Disks are scratch files.
"""
import argparse, importlib.util, os, re, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)

CALL = "        *typed = input(hw, regs.rcx);\n"
HOOK = r'''
/// Words that nothing of ratvisor uses (docs/INTERFACES.md, 2048 to 3999).
const WORDS: u64 = 2100;
/// ONLY FOR tools/vm-park.py: a job for machine 0, in free shared words, 20 to 23 from WORDS on (step, generation, when, kind).
fn park_word(hw: &Hw, at: u64) -> u64 { hw_word_get(hw, WORDS + at) }
fn park_set(hw: &Hw, at: u64, value: u64) { hw_word_put(hw, WORDS + at, value); }
/// How many of the processors have another clock than the one that the cut is made by, or, once there is a cut, a last time after
/// it or a first time before it. `first` says whether the first times count.
fn park_clocks(hw: &Hw, first: bool) -> u64 {
    let count = hw_word_get(hw, 24576 + 2);
    let ahead = hw_word_get(hw, owner_at(0, 48));
    let time = cut_time(hw, 0);
    let mut wrong: u64 = 0;
    let mut k: u64 = 0;
    while k < count && k < 4 {
        if park_word(hw, 24 + k) != ahead { wrong += 1; }
        if time != 0 && park_word(hw, 28 + k) > time && !first { wrong += 0x100; }
        if first && park_word(hw, 32 + k) < time { wrong += 0x1_0000; }
        k += 1;
    }
    wrong
}
/// Whether each of them had a turn since the cut.
fn park_entered(hw: &Hw) -> bool {
    let count = hw_word_get(hw, 24576 + 2);
    let mut k: u64 = 0;
    while k < count && k < 4 {
        if park_word(hw, 32 + k) == 0 { return false; }
        k += 1;
    }
    true
}
/// In microseconds, the longest that one of the words from `at` on says, less `from`.
fn park_most(hw: &Hw, at: u64, from: u64) -> u64 {
    let mut most: u64 = 0;
    let mut k: u64 = 0;
    while k < 4 {
        let v = park_word(hw, at + k);
        if v > from && v - from > most { most = v - from; }
        k += 1;
    }
    most / (hw_tsc_khz(hw) / 1000 + 1)
}
fn park_end(hw: &mut Hw, good: bool, step: u64) {
    say(hw, if good { b"PARKTEST good" } else { b"PARKTEST BAD" }, step);
    park_set(hw, 20, 0);
}
fn park_test(hw: &mut Hw, config: &Config, layout: &Layout, turns: &mut Turns, disks: &mut Disks, key: u64) -> bool {
    let char = key % 0x1_0000;
    let step = park_word(hw, 20);
    let generation = park_word(hw, 21);
    if step == 0 {
        if char != 16 && char != 14 && char != 20 { return false; }
        // One after each earlier one, and never 0.
        let next = generation + 1;
        park_set(hw, 21, next);
        park_set(hw, 22, hw_tsc(hw));
        park_set(hw, 23, char);
        // Before anything is asked, the first time of all with the clock of a machine that never stood still.
        say(hw, b"PARKTEST clocks before", park_clocks(hw, false) % 0x100);
        say(hw, b"PARKTEST longest start us", park_most(hw, 40, 0));
        say(hw, b"PARKTEST longest between turns us", park_most(hw, 36, 0));
        let mut k: u64 = 0;
        while k < 8 { park_set(hw, 36 + k, 0); k += 1; }
        // A wrong job may do nothing.
        release(hw, 0, next);
        if parked(hw, 0, next) || cut(hw, turns, &disks.slots, 0, next) { park_end(hw, false, 100); return true; }
        if !park(hw, 0, next) { park_end(hw, false, 101); return true; }
        if park(hw, 0, next + 1000) { park_end(hw, false, 102); return true; }
        say(hw, b"PARKTEST asked", next);
        park_set(hw, 20, 1);
        return true;
    }
    let kind = park_word(hw, 23);
    let since = hw_tsc(hw).wrapping_sub(park_word(hw, 22)) / (hw_tsc_khz(hw) + 1);
    if since > 60000 { park_end(hw, false, 200 + step); return true; }
    if step == 1 {
        if kind == 20 {
            if !parked(hw, 0, generation) { return false; }
            release(hw, 0, generation);
            park_set(hw, 20, 3);
            return false;
        }
        if !cut(hw, turns, &disks.slots, 0, generation) { return false; }
        say(hw, b"PARKTEST cut after ms", since);
        say(hw, b"PARKTEST clocks at the cut", park_clocks(hw, false));
        let mut k: u64 = 0;
        while k < 4 { park_set(hw, 32 + k, 0); park_set(hw, 44 + k, 0); k += 1; }
        // The wrong job neither exports nor releases.
        release(hw, 0, generation + 1);
        if !parked(hw, 0, generation) || released(hw, 0, generation) { park_end(hw, false, 103); return true; }
        park_set(hw, 20, 2);
        return false;
    }
    if step == 2 {
        if kind == 16 { park_set(hw, 20, 4); return false; }
        let bad = park_round(hw, config, layout, turns, generation);
        if bad != 0 { park_end(hw, false, 300 + bad); return true; }
        say(hw, b"PARKTEST in again after ms", hw_tsc(hw).wrapping_sub(park_word(hw, 22)) / (hw_tsc_khz(hw) + 1));
        park_set(hw, 20, 4);
        return false;
    }
    if step == 4 {
        // Long enough that a counter that was not set back is seen: more than any wait that a busy computer makes.
        if since < 6500 { return false; }
        release(hw, 0, generation);
        park_set(hw, 20, 3);
        return false;
    }
    if !released(hw, 0, generation) || kind != 20 && !park_entered(hw) { return false; }
    if kind != 20 {
        say(hw, b"PARKTEST clocks after", park_clocks(hw, true));
        say(hw, b"PARKTEST first turn after us", park_most(hw, 32, cut_time(hw, 0)));
    }
    if park(hw, 0, 0) || export_none(hw, config, generation) { park_end(hw, false, 104); return true; }
    park_end(hw, true, kind);
    true
}
fn export_none(hw: &mut Hw, config: &Config, generation: u64) -> bool {
    let mut p: Profile = [0; 512];
    let mut r: Record = [0; 1024];
    profile(hw, config, &mut p);
    // It is released: what the mailbox has is no processor's any more.
    export(hw, &p, 0, 0, generation, &mut r)
}
fn park_copy(hw: &mut Hw, layout: &Layout, from: u64, from_base: u64, to: u64, to_base: u64, size: u64) -> u64 {
    let mut words = [0u64; 4096];
    let mut sum = CRC_START;
    let mut at: u64 = 0;
    while at < size {
        hw_vm_window(hw, layout, from, from_base, size, at, &mut words, 4096, false);
        let mut i: usize = 0;
        while i < 4096 { sum = sum.wrapping_mul(0x100_0000_01b3) ^ words[i]; i += 1; }
        hw_vm_window(hw, layout, to, to_base, size, at, &mut words, 4096, true);
        at += 32768;
    }
    sum
}
// The shell's processor has little stack left below `run`, so the devices are only there as a whole while they are taken out or put in:
// with what was typed, as far as it fits in 256 words.
fn park_devices(hw: &mut Hw, turns: &mut Turns, out: bool, few: &mut [u64; 256]) -> bool {
    let mut d = [0u64; 4224];
    let mut i: usize = 0;
    if !out {
        while i < 256 { d[i] = few[i]; i += 1; }
        return device_in(hw, turns, 0, &d);
    }
    device_out(hw, turns, 0, &mut d);
    if !devices_check(&d) { return false; }
    while i < 4224 {
        if i < 256 { few[i] = d[i]; } else if d[i] != 0 { return false; }
        i += 1;
    }
    true
}
// The records wait in the memory of a machine that never runs, as 32 KiB more in `park_round` do not fit on the stack.
fn park_record(hw: &mut Hw, layout: &Layout, base: u64, k: u64, r: &mut Record, keep: bool) {
    let mut words = [0u64; 4096];
    let mut i: usize = 0;
    if keep { while i < 1024 { words[i] = r[i]; i += 1; } }
    hw_vm_window(hw, layout, 62, base, 0x20_0000, k * 8192, &mut words, 1024, keep);
    if !keep { while i < 1024 { r[i] = words[i]; i += 1; } }
}
// `import` reads from a step whose processor it is, which one and for which job, and counts it there just if it said yes. What it says and what it counts
// are looked at one by one against what is right for this record (`takes`), so that neither can hide the other: 0 if both are right, and else 1 for a wrong
// answer and 2 for a wrong count, with 10 for each `case` more.
fn park_import(hw: &mut Hw, p: &Profile, k: u64, generation: u64, r: &Record, takes: bool, case: u64) -> u64 {
    let mut step = Fork { job: generation, from: 0, to: 0, count: 0, from_base: 0, to_base: 0, size: 0, at: k + 1 };
    let took = import(hw, p, &mut step, r);
    let wrong = (took != takes) as u64 + 2 * (step.at != k + 1 + takes as u64) as u64;
    if wrong == 0 { 0 } else { case * 10 + wrong }
}
fn park_round(hw: &mut Hw, config: &Config, layout: &Layout, turns: &mut Turns, generation: u64) -> u64 {
    let base = hw_vm_at(hw, 0);
    let size = hw_vm_long(hw, 0);
    // The end of what ratvisor has for machines, which has their memory from its start on.
    let aside = layout.pool_end * 0x4000_0000 - size;
    let mut p: Profile = [0; 512];
    profile(hw, config, &mut p);
    if !profile_check(&p) { return 1; }
    // And 2 MiB below that, for the records.
    let kept = aside - 0x20_0000;
    if kept < base + size || kept < hw_vm_at(hw, 1) + hw_vm_long(hw, 1) { return 2; }
    hw_settle(hw, 62, kept, 0x20_0000);
    let mut r: Record = [0; 1024];
    let mut count: u64 = 0;
    while count < 4 && export(hw, &p, 0, count, generation, &mut r) {
        park_record(hw, layout, kept, count, &mut r, true);
        say(hw, b"PARKTEST flags", r[1]);
        count += 1;
    }
    if count == 0 { return 2; }
    let mut few = [0u64; 256];
    if !park_devices(hw, turns, true, &mut few) { return 3; }
    let time = cut_time(hw, 0);
    // The memory goes to a machine that never runs, and the first one is gone, with all that it had.
    hw_settle(hw, 63, aside, size);
    let sum = park_copy(hw, layout, 0, base, 63, aside, size);
    if !stop(hw, 0) { return 4; }
    wipe(hw, layout, 0);
    if parked(hw, 0, generation) { return 5; }
    // The same generation is no other job's here, as `stop` made the places forget it.
    let made = reserve(hw, layout, &p, 0, base, size, count, generation);
    if made != 0 { return 10 + made; }
    if park_copy(hw, layout, 63, aside, 0, base, size) != sum { return 6; }
    if park_copy(hw, layout, 0, base, 63, aside, size) != sum { return 7; }
    wipe(hw, layout, 63);
    if !park_devices(hw, turns, false, &mut few) { return 8; }
    let mut bad: u64 = 0;
    let mut k: u64 = 0;
    while k < count {
        if !adopt(hw, 0, k, generation) || adopt(hw, 0, k, generation) { return 26; }
        k += 1;
    }
    k = 0;
    while k < count {
        park_record(hw, layout, kept, k, &mut r, false);
        if k == 0 {
            // What would fault here, or is another processor's, is refused.
            let was = r[576];
            r[576] = was | 0x8000_0000_0000_0000;
            bad = park_import(hw, &p, 0, generation, &r, false, 10);
            if bad != 0 { return bad; }
            r[576] = was;
            let star = r[95];
            r[95] = 0x8000_0000_0000;
            bad = park_import(hw, &p, 0, generation, &r, false, 11);
            if bad != 0 { return bad; }
            r[95] = star;
            r[70] = 0x8000_0020;
            bad = park_import(hw, &p, 0, generation, &r, false, 12);
            if bad != 0 { return bad; }
            r[70] = 0;
            if count > 1 { bad = park_import(hw, &p, 1, generation, &r, false, 13); }
            if bad != 0 { return bad; }
            // Not another processor's profile either, which only the processor itself can see.
            let secondary = p[6];
            p[6] = secondary ^ 0x1000;
            bad = park_import(hw, &p, 0, generation, &r, false, 14);
            if bad != 0 { return bad; }
            p[6] = secondary;
        }
        if parked(hw, 0, generation) { return 25; }
        bad = park_import(hw, &p, k, generation, &r, true, 20 + k);
        if bad != 0 { return bad; }
        k += 1;
    }
    wipe(hw, layout, 62);
    set_cut(hw, 0, generation, time);
    if !parked(hw, 0, generation) { return 9; }
    0
}
'''
USES = """use rv_hw::{hw_settle, hw_tsc, hw_tsc_khz, hw_vm_at, hw_vm_long, hw_vm_window, hw_word_get, hw_word_put};
use rv_state::{CRC_START, Profile, Record, devices_check, profile_check};
use rv_vm::{Fork, adopt, cut, cut_time, device_in, device_out, export, import, owner_at, park, parked, profile, release, reserve, released, set_cut, stop, wipe};
"""

# In rv_vm: what each entry of machine 0 has, in words 24 to 47 from WORDS on: the VMCS's offset, the guest's time at the last entry and at the
# first since the cut, and the longest between two; and the longest that a processor took over new places.
PROBE = r'''
const WORDS: u64 = 2100;
fn park_probe(hw: &mut Hw, slot: u64)
    requires { specs.ready ≤ hw.old.mode }
{
    let order = hw_held(hw, slot % 16);
    let k = order / 0x100 % 64;
    if order == 0 || (order - 1) % 64 != 0 || k >= 4 { return; }
    let mut ahead = 0u64;
    if hw_vmread(hw, TSC_OFFSET, &mut ahead) != 0 { ahead = 0xbad; }
    let raw = hw_tsc(hw);
    let time = raw.wrapping_add(ahead);
    hw_word_put(hw, (WORDS + 24 + k), ahead);
    hw_word_put(hw, (WORDS + 28 + k), time);
    if hw_word_get(hw, (WORDS + 32 + k)) == 0 { hw_word_put(hw, (WORDS + 32 + k), time); }
    let before = hw_word_get(hw, (WORDS + 44 + k));
    if before != 0 && raw > before && raw - before > hw_word_get(hw, (WORDS + 36 + k)) { hw_word_put(hw, (WORDS + 36 + k), raw - before); }
    hw_word_put(hw, (WORDS + 44 + k), raw);
}
'''
READY = "    if !ready(hw, local, slot, cycles) {\n        return VMCS_FAILED;\n    }\n"
TAKES = "            take_over_and_answer(hw, &mut local, &mut saved, config, layout, &mut stage, cpu);\n"
TAKES_TIMED = "            let began = hw_tsc(hw);\n" + TAKES + """            let took = hw_tsc(hw).wrapping_sub(began);
            if took > hw_word_get(hw, WORDS + 40 + cpu % 4) { hw_word_put(hw, WORDS + 40 + cpu % 4, took); }
"""

# Defects for `import`, each with what the hook then says: 300, and `park_import`'s number.
REFUSES = "!state_check(r, p, k, count)\n    {\n        return false;\n"
COUNTS = "    fork.at += 1;\n    true\n"
CONTROLS = {
    "taken-says-no": (COUNTS, "    fork.at += 1;\n    false\n", 300 + 201),
    "taken-not-counted": (COUNTS, "    true\n", 300 + 202),
    "refused-says-yes": (REFUSES, REFUSES.replace("false", "true"), 300 + 101),
    "refused-counted": (REFUSES, REFUSES.replace("        return", "        fork.at += 1;\n        return"), 300 + 102),
}

GUEST = r'''
#define _GNU_SOURCE
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <immintrin.h>
#include <x86intrin.h>
typedef unsigned long u64;
enum { MOST = 16 };
static atomic_ulong last_tsc, loops, badvec, badtsc, naps, badnap, pings, badping, blocks, badblock;
static int cpus, fds[MOST][2][2];
static u64 mono(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1000000000ul + t.tv_nsec; }
static void pin(int n) { cpu_set_t s; CPU_ZERO(&s); CPU_SET(n % cpus, &s); sched_setaffinity(0, sizeof s, &s); }
static int avx;
/* The registers have a value of their own for some thousand turns, with nothing else that uses them. */
__attribute__((target("avx"))) static int hold_avx(u64 seed) {
  u64 in[4] __attribute__((aligned(32))) = { seed, ~seed, seed * 3, seed ^ 0x5555 }, out[4] __attribute__((aligned(32)));
  int bad = 0;
  asm volatile("vmovdqa %1, %%ymm3\n vmovdqa %1, %%ymm15\n mov $60000, %%ecx\n1: pause\n dec %%ecx\n jnz 1b\n"
    "vpxor %%xmm3, %%xmm15, %%xmm2\n vmovdqa %%ymm15, %0" : "=m"(out) : "m"(in) : "rcx", "xmm2", "xmm3", "xmm15", "cc");
  bad |= memcmp(in, out, 32) != 0;
  return bad;
}
static int hold_sse(u64 seed) {
  u64 in[2] __attribute__((aligned(16))) = { seed, ~seed }, out[2] __attribute__((aligned(16)));
  unsigned csr = 0x1f80 | (seed % 4) << 13, now;
  double pi = 0;
  asm volatile("ldmxcsr %2\n fldpi\n movdqa %3, %%xmm9\n mov $60000, %%ecx\n1: pause\n dec %%ecx\n jnz 1b\n"
    "movdqa %%xmm9, %0\n stmxcsr %1\n fstpl %4" : "=m"(out), "=m"(now) : "m"(csr), "m"(in), "m"(pi) : "rcx", "xmm9", "cc", "memory");
  unsigned normal = 0x1f80;
  asm volatile("ldmxcsr %0" : : "m"(normal));
  return memcmp(in, out, 16) != 0 || (now & 0xffc0) != (csr & 0xffc0) || pi < 3.14159 || pi > 3.1416;
}
static void *work(void *arg) {
  int n = (long)arg; pin(n);
  for (u64 i = 1;; i++) {
    u64 seed = i * 0x9e3779b97f4a7c15ul + n;
    if (hold_sse(seed) || (avx && hold_avx(seed))) badvec++;
    /* What another processor read before is never later than what this one reads now. */
    u64 before = atomic_load(&last_tsc); _mm_lfence(); u64 now = __rdtsc();
    if (now < before) badtsc++;
    while (before < now && !atomic_compare_exchange_weak(&last_tsc, &before, now));
    loops++;
    if (i % 16 == 0) sched_yield();
  }
}
static void *nap(void *arg) {
  pin((long)arg);
  for (;;) {
    u64 a = mono(); struct timespec t = { 0, 7000000 }; nanosleep(&t, 0); u64 took = mono() - a;
    naps++;
    if (took < 7000000 || took > 4000000000ul) badnap++;
  }
}
static void *ping(void *arg) {
  int n = (long)arg / 2, side = (long)arg % 2; pin(n + side);
  for (u64 i = 0;; i++) {
    u64 v = i;
    if (side == 0) { if (write(fds[n][0][1], &v, 8) != 8 || read(fds[n][1][0], &v, 8) != 8) badping++; if (v != i + 1) badping++; pings++; usleep(500); }
    else { if (read(fds[n][0][0], &v, 8) != 8) badping++; if (v != i) badping++; v++; if (write(fds[n][1][1], &v, 8) != 8) badping++; }
  }
}
static void *disk(void *arg) {
  (void)arg;
  int f = open("/dev/vda", O_RDWR | O_DIRECT);
  if (f < 0) return 0;
  u64 *a = aligned_alloc(4096, 65536), *b = aligned_alloc(4096, 65536);
  for (u64 i = 1;; i++) {
    for (int j = 0; j < 8192; j++) a[j] = i * 1000003 + j;
    off_t at = i % 64 * 65536;
    if (pwrite(f, a, 65536, at) != 65536 || pread(f, b, 65536, at) != 65536 || memcmp(a, b, 65536)) badblock++;
    if (i % 8 == 0) fdatasync(f);
    blocks++;
  }
}
int main(void) {
  /* It is the first program of its machine. The second machine only takes processor time from the first. */
  char line[2048] = "";
  mkdir("/proc", 0755); mkdir("/dev", 0755);
  if (mount("proc", "/proc", "proc", 0, 0) || mount("dev", "/dev", "devtmpfs", 0, 0)) { puts("PARK cannot mount"); fflush(stdout); for (;;) pause(); }
  int c = open("/proc/cmdline", O_RDONLY);
  if (c < 0 || read(c, line, sizeof line - 1) <= 0) puts("PARK has no command line");
  if (!strstr(line, "ratvisor.vm=00")) for (u64 i = 1;; i++) { hold_sse(i); if (i % 50 == 1) { printf("OTHER %lu\n", i); fflush(stdout); } }
  cpus = sysconf(_SC_NPROCESSORS_ONLN); avx = __builtin_cpu_supports("avx") != 0;
  pthread_t t;
  for (long i = 0; i < cpus; i++) {
    if (pipe(fds[i][0]) || pipe(fds[i][1])) return 1;
    pthread_create(&t, 0, work, (void *)i); pthread_create(&t, 0, nap, (void *)i);
    pthread_create(&t, 0, ping, (void *)(2 * i)); pthread_create(&t, 0, ping, (void *)(2 * i + 1));
  }
  pthread_create(&t, 0, disk, 0);
  u64 prior = mono();
  for (u64 n = 1;; n++) {
    struct timespec s = { 0, 500000000 }; nanosleep(&s, 0);
    u64 now = mono(), gap = now - prior; prior = now;
    printf("BEAT %lu cpus %d avx %d vec %lu/%lu tsc %lu nap %lu/%lu ping %lu/%lu disk %lu/%lu gap %lu\n", n, cpus, avx, atomic_load(&badvec),
      atomic_load(&loops), atomic_load(&badtsc), atomic_load(&badnap), atomic_load(&naps), atomic_load(&badping), atomic_load(&pings),
      atomic_load(&badblock), atomic_load(&blocks), gap / 1000000);
    fflush(stdout);
  }
}
'''
BEAT = r"BEAT (\d+) cpus (\d+) avx (\d) vec (\d+)/(\d+) tsc (\d+) nap (\d+)/(\d+) ping (\d+)/(\d+) disk (\d+)/(\d+) gap (\d+)"


def tree(run, control=None):
    """The private copy, built; with the defect `control`, if there is one."""
    top = os.path.join(run, "tree")
    if os.path.lexists(top):
        raise SystemExit(f"{top} is there already: use a new RUN_DIR")
    for name in ("boot", "crates", "tools", "docs", "guest"):
        shutil.copytree(os.path.join(REPO, name), os.path.join(top, name), symlinks=True)
    os.symlink(os.path.join(REPO, "upstream"), os.path.join(top, "upstream"))
    path = os.path.join(top, "crates", "ratvisor", "src", "lib.rt")
    text = open(path).read()
    for old in (CALL, "/// Handles one exit, as `handle_exit` does", "use rv_vm::{GIVEN_BACK,"):
        if text.count(old) != 1:
            raise SystemExit(f"vm-park.py: the crate ratvisor does not have {old!r} once")
    text = text.replace(CALL, CALL + "        if park_test(hw, config, layout, turns, disks, *typed) {\n            *typed = 0;\n        }\n")
    text = text.replace("/// Handles one exit, as `handle_exit` does", HOOK + "\n/// Handles one exit, as `handle_exit` does")
    text = text.replace("use rv_vm::{GIVEN_BACK,", USES + "use rv_vm::{GIVEN_BACK,")
    open(path, "w").write(text)
    path = os.path.join(top, "crates", "rv_vm", "src", "lib.rt")
    text = open(path).read()
    for old in (READY, TAKES, "/// One turn of the virtual processor that is loaded"):
        if text.count(old) != 1:
            raise SystemExit(f"vm-park.py: the crate rv_vm does not have {old!r} once")
    text = text.replace(READY, READY + "    park_probe(hw, slot);\n").replace(TAKES, TAKES_TIMED)
    text = text.replace("/// One turn of the virtual processor that is loaded", PROBE + "\n/// One turn of the virtual processor that is loaded")
    if control:
        old, new, _ = CONTROLS[control]
        start = text.index("\npub fn import("); end = text.index("\n}\n", start); its = text[start:end + 3]
        if its.count(old) != 1:
            raise SystemExit(f"vm-park.py: rv_vm's import does not have {old!r} once")
        text = text[:start] + its.replace(old, new) + text[end + 3:]
    open(path, "w").write(text)
    done = subprocess.run(["bash", os.path.join(top, "tools", "build.sh")], capture_output=True, text=True)
    open(os.path.join(run, "build.log"), "w").write(done.stdout + done.stderr)
    if done.returncode != 0:
        raise SystemExit(f"the private copy does not build: see {run}/build.log")
    return top


def cpio(*files):
    out = bytearray()
    for ino, (name, m, d, *device) in enumerate((*files, ("TRAILER!!!", 0, b"")), 1):
        n = name.encode() + b"\0"
        f = [ino, m, 0, 0, 1, 0, len(d), 0, 0, *(device or (0, 0)), len(n), 0]
        out += b"070701" + b"".join(b"%08X" % x for x in f) + n
        out += bytes(-len(out) % 4); out += d; out += bytes(-len(out) % 4)
    return bytes(out + bytes(-len(out) % 512))


def images(run, top):
    """The guest's files: Linux, and the program as all that is in the first file system, so that it runs seconds after Linux."""
    source, there = os.path.join(REPO, "images", "shell"), os.path.join(top, "images", "shell")
    os.makedirs(there)
    c = os.path.join(run, "park.c")
    open(c, "w").write(GUEST)
    subprocess.run(["gcc", "-O1", "-static", "-pthread", "-o", os.path.join(run, "park"), c], check=True)
    for name in ("vmlinuz", "initrd-disk"):
        os.symlink(os.path.realpath(os.path.join(source, name)), os.path.join(there, name))
    open(os.path.join(there, "initrd"), "wb").write(cpio(
        ("dev", 0o040755, b""), ("dev/console", 0o020600, b"", 5, 1),
        ("init", 0o100755, open(os.path.join(run, "park"), "rb").read())))


def main():
    a = argparse.ArgumentParser()
    a.add_argument("run"); a.add_argument("--vcpus", type=int, required=True); a.add_argument("--rounds", type=int, default=2)
    a.add_argument("--mib", type=int, default=256); a.add_argument("--keep-tree", action="store_true")
    a.add_argument("--first", choices=("cut", "cancel"), default="cut"); a.add_argument("--control", choices=CONTROLS)
    a = a.parse_args()
    if not 1 <= a.vcpus <= 4:
        raise SystemExit("--vcpus: 1 to 4")
    run = os.path.realpath(a.run)
    os.makedirs(run, exist_ok=True)
    top = tree(run, a.control)
    images(run, top)
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("shell_demo", os.path.join(top, "tools", "shell-demo.py"))
    demo = importlib.util.module_from_spec(spec); spec.loader.exec_module(demo)
    out = open(os.path.join(run, "result.txt"), "w")
    bad = 0

    def say(text):
        print(text, flush=True); print(text, file=out, flush=True)

    def waited():
        """How long the host let a thread of this QEMU wait for a processor so far, in ms: the one that waited longest."""
        most = 0
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                if run.encode() not in open(f"/proc/{pid}/cmdline", "rb").read() or "qemu" not in os.readlink(f"/proc/{pid}/exe"):
                    continue
                for t in os.listdir(f"/proc/{pid}/task"):
                    most = max(most, int(open(f"/proc/{pid}/task/{t}/schedstat").read().split()[1]) // 1000000)
            except (OSError, IndexError):
                pass
        return most

    def expect(name, good, detail=""):
        nonlocal bad
        bad += not good
        say(f"  [{'pass' if good else 'FAIL'}] {name}{': ' + detail if detail else ''}")

    # Two processors for the machines where there are four virtual ones, so that two share each; one where there is one, which it
    # then shares with a second machine.
    smp = 3 if a.vcpus > 1 else 2
    say(f"{a.vcpus} virtual processors on {smp - 1}, {a.mib} MiB")
    try:
        with demo.launch_shell(run, smp=smp, mem=4096, disk_mib=2048, nic=True, qemu_timeout=900) as (sh, _):
            for line in ("stor format", f"vm create one {a.mib} {a.vcpus} 1024", "vm create other 256 1 0", "vm start one"):
                say(f"> {line}\n{sh.ask(line, timeout=60)[0]}")
            sh.console_attach("one")
            sh.until(BEAT + r"\s", 240)
            # The other machine only now, as both at once take twice as long to start.
            sh.console_detach()
            say(f"> vm start other\n{sh.ask('vm start other', timeout=60)[0]}")
            sh.console_attach("other")
            sh.until(r"OTHER \d+\s", 240)
            sh.console_detach()
            sh.console_attach("one")

            def beats(text):
                return [[int(x) for x in b] for b in re.findall(BEAT + r"\s", text)]

            def beat(more=1, seconds=60):
                return [b for _ in range(more) for b in beats(sh.until(BEAT + r"\s", seconds))]

            def look(name, was, seen):
                """The beats `seen` since `was`: nothing was lost, all of it goes on, and the machine's clock stood still while it was
                parked, for more than six seconds."""
                n, cpus, avx, vec, loops, tsc, nap, naps, ping, pings, disk, disks, _ = now = seen[-1]
                lost = [now[i] - was[i] for i in (3, 5, 6, 8, 10)]
                expect(f"{name}: vector registers, counter, timers, wakeups and disk", lost == [0] * 5, " ".join(map(str, lost)))
                expect(f"{name}: all of it goes on", loops > was[4] and naps > was[7] and pings > was[9] and disks > was[11] and cpus == a.vcpus,
                       f"beats {was[0]}-{n}, {loops - was[4]} turns, {naps - was[7]} naps, {pings - was[9]} pings, {disks - was[11]} blocks")
                # ratvisor's own lines, of which a job has eleven at most, can stand in the middle of a beat's.
                expect(f"{name}: the beats are there", n - was[0] - len(seen) <= 11, f"{len(seen)} of {n - was[0]}")
                gap = max(b[12] for b in seen)
                expect(f"{name}: the clock did not jump", gap < 4000, f"longest beat {gap} ms")
                return now

            first = beat(4)
            while first[-1][11] == 0 and len(first) < 60:
                first += beat()
            # What the machine said while nobody looked comes at once now. It is of the time before any job, in which the other machine
            # started on a processor that this one shares: gaps and late timers in it are told, and are not the parking's.
            live = 0
            while live < 3:
                start = time.monotonic()
                first += beat()
                live = live + 1 if time.monotonic() - start > 0.25 else 0
            was = first[-1]
            lost = [was[i] for i in (3, 5, 8, 10)]
            expect("before any job: vector registers, counter, wakeups and disk", lost == [0] * 4, " ".join(map(str, lost)))
            say(f"  [note] before any job: beats {first[0][0]}-{was[0]}, longest {max(b[12] for b in first)} ms, late timers {was[6]}, "
                f"the host let QEMU wait {waited()} ms, load {os.getloadavg()[0]:.1f}")
            jobs = [(b"\x10", 0x10, "cut and release"), (b"\x14", 0x14, "given up"), (b"\x0e", 0x0e, "out, wiped, in again")]
            if a.first == "cancel":
                jobs[0], jobs[1] = jobs[1], jobs[0]
            if a.control:
                jobs, a.rounds = jobs[2:], 1
            for turn in range(a.rounds):
                for key, code, name in jobs:
                    start, host = time.monotonic(), waited()
                    sh.io.sendall(key)
                    text = sh.until(r"PARKTEST (good|BAD) [0-9a-f]{16}", 90)
                    took = time.monotonic() - start
                    notes = re.findall(r"PARKTEST [^\r\n]*", text)
                    if a.control:
                        want, ends = CONTROLS[a.control][2], re.search(r"PARKTEST (good|BAD) ([0-9a-f]{16})", text)
                        expect(f"control {a.control}: {name} ends at BAD {want}", ends[1] == "BAD" and int(ends[2], 16) == want, f"{ends[1]} {int(ends[2], 16)}; " + "; ".join(notes))
                        continue
                    expect(f"{name}, {turn + 1}", "BAD" not in text and re.search(rf"PARKTEST good (0x)?0*{code:x}\b", text) is not None,
                           f"{took:.2f} s; " + "; ".join(notes))
                    clocks = re.findall(r"PARKTEST clocks ([a-z ]+?) (?:0x)?([0-9a-f]{16})", text)
                    expect(f"{name}: every processor has the clock of the cut, and it never goes back",
                           len(clocks) == (1 if code == 0x14 else 3) and all(int(v, 16) == 0 for _, v in clocks),
                           ", ".join(f"{n} {int(v, 16):#x}" for n, v in clocks))
                    was = look(name, was, beats(text) + beat(4))
                    say(f"  [note] {name}: the host let QEMU wait {waited() - host} ms, load {os.getloadavg()[0]:.1f}")
            sh.console_detach()
            if not a.control:
                said = sh.ask("vm list")[0]
                say(said)
                expect("both machines run", said.count("running") == 2)
    except (demo.ShellError, OSError) as e:
        expect("the run", False, str(e)[:1500])
    say("every check passed" if bad == 0 else f"{bad} checks FAILED")
    if not a.keep_tree:
        shutil.rmtree(top)
    return bad != 0


if __name__ == "__main__":
    sys.exit(main())
