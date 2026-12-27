/* Runs ratvisor's compiled code (every crate, and the assembly layer's own primitives) as an ordinary Linux program, with a
 * machine's memory at 4 GiB, and does to it what no demo can do on purpose: a driver resets its ring just while ratvisor is at
 * a request of that ring. It also looks, at each touch of the ring's memory, whether ratvisor had said that it is there
 * (VM_HELD), which is what a reset waits for; has a second processor, which is a thread, do ratvisor's own reset while the first
 * is at a request; deletes a machine that has connections, by the shell's own command; and looks which disk a machine has,
 * everywhere that ratvisor goes by it.
 *
 * It gives and takes frames of each length around the two bounds, and asks what a machine's CPUID says of who it is.
 *
 * It types commands while there is a job, which nothing in this build can do any phase of, and says for its parts what they
 * would: that a phase is done, too early, for a job that is over, or for a machine that is another one by then.
 *
 * What touches hardware is replaced (ld --wrap): the ports, MSRs, the VMCS and interrupts to other processors. */
#include "layout.h"
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef unsigned long long u64;

extern u64 shared_words[], given_words[], vm_ranges[], rv_sectors[], rv_mac[], rv_buffer[], area_memory[];
extern void (*__init_array_start[])(void), (*__init_array_end[])(void);
void t_run(void *hw, u64 *layout);
u64 t_net_take(void *hw, u64 *layout, void *turns, u64 vm, u64 to);
u64 t_net_give(void *hw, u64 *layout, void *turns, u64 vm, u64 from, u64 len);
u64 t_net_take_wide(void *hw, u64 *layout, void *turns, u64 vm, u64 to);
u64 t_net_give_wide(void *hw, u64 *layout, void *turns, u64 vm, u64 from, u64 len);
u64 t_cpuid(void *hw, u64 *regs, u64 *config);
u64 t_firmware_cpuid(u32 leaf, u32 subleaf, u64 n);
u64 t_vm_cpuid(void *hw, u64 *regs, u64 *config, u64 vm);
u64 t_owner(void *hw, u64 what, u64 vm, u64 status, u64 challenge);
u64 t_nic_profile(void *hw);
u64 t_new_place(void *hw, u64 *layout, u64 cpu, u64 slot, u64 word);
extern u64 rv_nic[], rv_nic_kind[];
u64 t_place(u64 which, u64 of, u64 word);
u64 t_disk_step(void *hw, u64 *layout, void *turns, void *disks, u64 answer);
u64 t_key(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes, u64 key);

void t_talk(void *fours, void *sixes, u64 i, u64 what);
u64 t_what(void *fours, void *sixes, u64 i, u8 six);
void t_virtio_write(void *hw, u64 vm, u64 dev, u64 place, u64 value);
u64 t_virtio_read(void *hw, u64 vm, u64 dev, u64 place);
u64 t_disk_of(void *hw, void *disks, u64 vm, u64 which);
void t_disk_set(void *hw, void *disks, u64 vm, u64 what);
u64 t_job(void *shell, u64 which);
u64 t_admit(void *shell, u64 kind, u64 source, u64 target, u64 all);
u64 t_report(void *shell, u64 generation, u64 what, u64 bytes);
u64 t_job_step(void *hw, void *shell);
void t_pending(void *shell, u8 yes);
u64 t_vm(void *shell, u64 vm, u64 which);
void t_vm_set(void *shell, u64 vm, u64 what);
void t_area(void *disks, u64 what, u64 at, u64 value);
void t_owner_set(void *shell, u64 vm, u64 owner);
void t_send(void *hw, u64 vm, u8 byte);
u8 t_graph(void *hw, void *shell, void *disks, u64 at, u64 count);
u64 t_handle(void *hw, u64 *layout, void *turns, void *disks, void *shell, u64 *fours, u64 *sixes, u64 *regs, u64 *config, u64 *owed);

/* ---- Linux. */
static long sys(long n, long a, long b, long c, long d, long e, long f) {
    register long r10 asm("r10") = d, r8 asm("r8") = e, r9 asm("r9") = f; long r;
    asm volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c), "r"(r10), "r"(r8), "r"(r9) : "rcx", "r11", "memory");
    return r;
}
static u64 length(const char *s) { u64 n = 0; while (s[n]) n++; return n; }
static void put(const char *s) { sys(1, 1, (long)s, length(s), 0, 0, 0); }
static void number(u64 v) { char b[21]; int i = 20; b[20] = 0; do b[--i] = '0' + v % 10; while (v /= 10); put(b + i); }
static int wrong, checks;
static void is(const char *what, u64 got, u64 want) {
    checks++;
    if (got == want) return;
    wrong++; put("    WRONG: "); put(what); put(": "); number(got); put(", not "); number(want); put("\n");
}

/* ---- The machine. Its memory is where a machine's may be; each ring takes two pages, laid out as virtio 0.9.5 says. */
#define VM 3ull
#define BASE 0x100000000ull
#define SIZE 0x200000ull
#define DISK 0ull
#define NET 20ull
#define SENT 25ull
#define OLD 0x10000ull                              /* the ring before the reset */
#define NEW 0x20000ull                              /* and the one after it */
#define DATA 0x40000ull
static u8 *const mem = (u8 *)BASE;
static u64 *at(u64 word) { return &shared_words[24576 + VM * 64 + word]; }
#define R16(a) (*(volatile u16 *)(mem + (a)))
#define R32(a) (*(volatile u32 *)(mem + (a)))
#define R64(a) (*(volatile u64 *)(mem + (a)))
static void part(u64 ring, u64 n, u64 to, u64 len, u64 flags, u64 next) {
    R64(ring + n * 16) = to; R32(ring + n * 16 + 8) = len; R16(ring + n * 16 + 12) = flags; R16(ring + n * 16 + 14) = next;
}
static void offer(u64 ring, u64 head) {
    u64 idx = R16(ring + 2050);
    R16(ring + 2052 + idx % 128 * 2) = head; R16(ring + 2050) = idx + 1;
}
static u64 used(u64 ring) { return R16(ring + 4098); }
static u64 used_head(u64 ring, u64 n) { return R32(ring + 4100 + n * 8); }
static void clear(void) { for (u64 i = 0; i < SIZE / 8; i++) ((volatile u64 *)mem)[i] = 0; R16(OLD + 2048) = 1; R16(NEW + 2048) = 1; }
/* Where the driver says that a ring is, and that it is ready. */
static void place(u64 ring, u64 to) {
    u64 dev = ring == DISK ? DISK : NET;
    *at(dev + 21) = 4; *at(ring + 32) = to / 4096; *at(ring + 33) = 0xffff;
}
/* What a driver's reset leaves, and its ring after that, elsewhere. */
static void reset(u64 ring) { shared_words[45568 + VM * 512 + ring * 8 + 7] = 1; place(ring, NEW); }

static u64 due = ~0ull;                             /* the ring to reset at the next touch of that kind */
static int due_say, unheld, touches;
/* ---- The second processor. When the first is about to touch `gate`, it has the second begin the reset of `gate_dev`, as the
 * driver's write to the device's status does; and goes on once that has left its word, and has had time to end if it does not
 * wait. */
static u64 gate = ~0ull, gate_dev;
static int go, over, early, met;                    /* `early`: the reset ended while the first was still there */
static u64 look(int *p) { return __atomic_load_n(p, __ATOMIC_SEQ_CST); }
static void rest(void) { u64 t[2] = {0, 100000}; sys(35, (long)t, 0, 0, 0, 0, 0); }
static void at_gate(u64 where) {
    if (where != gate) return;
    gate = ~0ull; met++;
    __atomic_store_n(&go, 1, __ATOMIC_SEQ_CST);
    while (__atomic_load_n(&shared_words[45568 + VM * 512 + gate_dev * 8 + 7], __ATOMIC_SEQ_CST) != 1 && !look(&over)) rest();
    for (int i = 0; i < 500 && !look(&over); i++) rest();
    early = look(&over);
}

static void touch(u64 where) {
    if (where < 0x10000 || where >= 0x80000) return;
    touches++;
    if (*at(63) != 1) unheld++;
}
static void now(void) { if (due != ~0ull) { u64 ring = due; due = ~0ull; reset(ring); } }

u64 __real_hw_vm_ask16(void *, u64 *, u64, u64, u64);
u64 __wrap_hw_vm_ask16(void *h, u64 *l, u64 b, u64 s, u64 a) { touch(a); return __real_hw_vm_ask16(h, l, b, s, a); }
void __real_hw_vm_put16(void *, u64 *, u64, u64, u64, u64);
void __wrap_hw_vm_put16(void *h, u64 *l, u64 b, u64 s, u64 a, u64 v) { touch(a); at_gate(a); __real_hw_vm_put16(h, l, b, s, a, v); }
u64 __real_hw_vm_get16(void *, u64 *, u64, u64, u64);
u64 __wrap_hw_vm_get16(void *h, u64 *l, u64 b, u64 s, u64 a) { touch(a); at_gate(a); return __real_hw_vm_get16(h, l, b, s, a); }
void __real_hw_vm_put64(void *, u64 *, u64, u64, u64, u64);
void __wrap_hw_vm_put64(void *h, u64 *l, u64 b, u64 s, u64 a, u64 v) { touch(a); __real_hw_vm_put64(h, l, b, s, a, v); }
void __real_hw_vm_say(void *, u64 *, u64, u64, u64, u64);
void __wrap_hw_vm_say(void *h, u64 *l, u64 b, u64 s, u64 a, u64 v) { touch(a); if (due_say) now(); __real_hw_vm_say(h, l, b, s, a, v); }
void __real_hw_vm_buffer(void *, u64 *, u64, u64, u64, u64, u64, u64);
void __wrap_hw_vm_buffer(void *h, u64 *l, u64 b, u64 s, u64 a, u64 f, u64 n, u64 to) {
    touch(a); __real_hw_vm_buffer(h, l, b, s, a, f, n, to & 0xff); if (!due_say) now();
}

/* ---- The hardware that there is none of. The serial port is standard output, if it is to be seen. */
static int loud;
static u8 last[65536]; static u64 lasts;
void __wrap_hw_out8(void *h, u16 port, u8 v) {
    if (port == 0x3f8) { if (lasts < sizeof last) last[lasts++] = v; if (loud) sys(1, 1, (long)&v, 1, 0, 0, 0); }
}
u8 __wrap_hw_in8(void *h, u16 port) { return port == 0x3fd ? 0x20 : 0; }
u64 __wrap_hw_rdmsr(void *h, u32 i) { return 0; }
/* A network card that works until it is told to stop, and does what it is told but for `deaf`: 1 and 2 are its two rings, which stay
 * on, 3 its reads and writes of memory, which go on, and 4 its reset, which does not end. */
static struct { u32 takes, sends, control; u64 deaf; } card;
u64 __wrap_hw_nic_get(void *h, u64 at) {
    if (at == 0xc028) return card.takes;
    if (at == 0xe028) return card.sends;
    if (at == 0) return card.control;
    if (at == 8) return card.deaf == 3 || !(card.control & 4) ? 1 << 19 : 0;
    return at == 0x10 ? 1 << 9 : 0;
}
void __wrap_hw_nic_put(void *h, u64 at, u64 v) {
    if (at == 0xc028 && card.deaf != 1) card.takes = v;
    if (at == 0xe028 && card.deaf != 2) card.sends = v;
    if (at == 0) card.control = card.deaf == 4 ? v : v & ~(1u << 26);
}
/* A USB controller that ratvisor cannot drive, while there is one. */
static int usb_on;
u8 __wrap_hw_usb_there(void *h) { return usb_on; }
u64 __wrap_hw_usb_get(void *h, u64 at) { return 0; }
void __wrap_hw_usb_put(void *h, u64 at, u64 v) {}
void __wrap_hw_wrmsr(void *h, u32 i, u64 v) {}
/* A processor that is called may answer, or take what it was offered and say nothing. `starts` looks from here on what is published by then. */
static int answers; static void (*called)(void);
void __wrap_hw_ipi(void *h, u64 to, u64 c) { if (called) called(); }
static u64 vmcs[0x8000];
u64 __wrap_hw_vmread(void *h, u64 field, u64 *out) { *out = vmcs[field % 0x8000]; return 0; }
u64 __wrap_hw_vmwrite(void *h, u64 field, u64 value) { vmcs[field % 0x8000] = value; return 0; }

/* ---- The scripts. */
static void fresh(u64 ring) { clear(); for (int i = 1; i < 62; i++) *at(i) = 0; *at(3) = 1; place(ring, OLD); }
static void read_request(u64 ring, u64 head, u64 sector) {   /* 512 bytes of the disk, by descriptors head, +1 and +2 */
    u64 to = DATA + head * 0x1000;
    R32(to) = 0; R64(to + 8) = sector; mem[to + 0x800] = 0xaa;
    part(ring, head, to, 16, 1, head + 1); part(ring, head + 1, to + 0x200, 512, 3, head + 2); part(ring, head + 2, to + 0x800, 1, 2, 0);
    offer(ring, head);
}

static void disk(void *hw, u64 *layout, void *turns, void *disks) {
    static const char *when[] = {"none", "before the answer", "while the status is written"};
    for (int k = 0; k < 3; k++) {
        put("a disk's ring, reset: "); put(when[k]); put("\n");
        fresh(DISK); reset(DISK); place(DISK, OLD); t_disk_step(hw, layout, turns, disks, 0);   /* begins anew, as after a boot */
        read_request(OLD, 0, 1);
        read_request(NEW, 7, 2);
        is("the request that is taken", t_disk_step(hw, layout, turns, disks, 0), 1);
        for (int i = 0; i < 512; i++) ((u8 *)rv_buffer[0])[i] = 0x5a;
        if (k == 1) reset(DISK);
        if (k == 2) { due = DISK; due_say = 1; }
        u64 next = t_disk_step(hw, layout, turns, disks, 1);
        is("ends in the ring that was", used(OLD), k != 1);
        if (k == 1) { is("bytes of the old request", mem[DATA + 0x200], 0); is("its status", mem[DATA + 0x800], 0xaa); }
        else { is("bytes of the request", mem[DATA + 0x200], 0x5a); is("its status", mem[DATA + 0x800], 0); }
        if (k) {
            is("ends in the ring that is", used(NEW), 0);
            if (!next) next = t_disk_step(hw, layout, turns, disks, 0);
            is("the next request that is taken", next, 1 + 7 * 256);
            t_disk_step(hw, layout, turns, disks, 1);
            is("ends in the ring that is, then", used(NEW), 1); is("whose", used_head(NEW, 0), 7);
        } else is("whose", used_head(OLD, 0), 0);
        due = ~0ull; due_say = 0;
    }
    put("a status descriptor of no bytes\n");
    fresh(DISK); reset(DISK); place(DISK, OLD); t_disk_step(hw, layout, turns, disks, 0);
    read_request(OLD, 0, 1); R32(OLD + 2 * 16 + 8) = 0;
    is("is taken", t_disk_step(hw, layout, turns, disks, 0), 0);
    is("ends", used(OLD), 1); is("the byte that is not for the status", mem[DATA + 0x800], 0xaa);
}

#define STEP() (ring == SENT ? t_net_take(hw, layout, turns, VM, 0) : t_net_give(hw, layout, turns, VM, 0, 60))
static void net(void *hw, u64 *layout, void *turns, u64 ring) {
    for (int k = 0; k < 2; k++) {
        put(ring == SENT ? "the ring for frames sent" : "the ring for frames got"); put(k ? ", reset while one is copied\n" : ", not reset\n");
        fresh(ring); reset(ring); place(ring, OLD);
        u64 none = ring == SENT ? 0 : 64;
        is("a frame, of a ring that just began", STEP(), none);
        part(OLD, 0, DATA, 70, ring == SENT ? 0 : 2, 0); offer(OLD, 0);
        part(NEW, 7, DATA + 0x1000, 70, ring == SENT ? 0 : 2, 0); offer(NEW, 7);
        if (k) due = ring;
        u64 did = ring == SENT ? 60 : VM;
        is("a frame", STEP(), k ? none : did);
        is("ends in the ring that was", used(OLD), !k);
        is("ends in the ring that is", used(NEW), 0);
        if (k) {
            u64 r = STEP(); if (r == none) r = STEP();
            is("the next frame", r, did); is("ends in the ring that is, then", used(NEW), 1); is("whose", used_head(NEW, 0), 7);
        }
    }
}

/* The reset itself, by the second processor, at three moments: just before the request's end is written, after which ratvisor
 * says that there was an interrupt; at the look into the MSI-X table for that interrupt, after which it waits, as it is masked;
 * and at the same look for one that waited since before. What the ring was leaves nothing to the next one. */
#define TABLE 0x60000ull
static void set(void *hw, u64 dev, u64 where, u64 value) { t_virtio_write(hw, VM, dev, where, value); }
static void meet(void *hw, u64 *layout, void *turns, void *disks, u64 ring) {
    static const char *when[] = {"before the request's end is written", "when its interrupt is to wait", "when one that waited is looked at"};
    u64 dev = ring == DISK ? DISK : NET, did = ring == DISK ? 1 : ring == SENT ? 60 : VM;
    #define TURN(answer) (ring == DISK ? t_disk_step(hw, layout, turns, disks, answer) : STEP())
    for (int k = 0; k < 3; k++) {
        put(ring == DISK ? "the disk" : ring == SENT ? "the card, at a frame sent" : "the card, at a frame got");
        put(" is reset by another processor "); put(when[k]); put("\n");
        fresh(ring); reset(ring); place(ring, OLD); TURN(0);
        if (ring == DISK) { read_request(OLD, 0, 1); is("the request that is taken", TURN(0), 1); }
        else { part(OLD, 0, DATA, 70, ring == SENT ? 0 : 2, 0); offer(OLD, 0); }
        if (k) {                                    /* MSI-X is on, and entry 1, which is the ring's, is masked */
            *at(dev + 28) = 2; *at(dev + 26) = TABLE; *at(ring + 33) = 1; R32(TABLE + 16 + 12) = 1; R16(OLD + 2048) = 0;
        }
        if (k == 2) *at(ring + 36) = 1;
        gate_dev = dev; met = early = go = over = 0; gate = k ? TABLE + 16 + 12 : OLD + 4098;
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
        u64 r = k == 2 ? t_disk_step(hw, layout, turns, disks, 0) : TURN(1);
        if (k != 2 && ring != DISK) is("the frame that was under way", r, did);
        is("they met", met, 1);
        if (!met) { gate = ~0ull; continue; }
        while (!look(&over)) rest();
        is("the reset was over while the ring was in use", early, 0);
        is("an interrupt that the driver finds after it", *at(dev + 22), 0);
        is("an interrupt that waits after it", *at(ring + 36), 0);
        is("where the ring is", *at(ring + 32), 0); is("its vector", *at(ring + 33), 0xffff);
        /* The next driver, by the same writes as a driver's. */
        u64 was = used(OLD);
        *at(dev + 28) = 0;
        set(hw, dev, 14, ring == SENT); set(hw, dev, 8, NEW / 4096); set(hw, dev, 18, 4);
        is("where the next ring is", *at(ring + 32), NEW / 4096);
        TURN(0);                                    /* it finds the word that the reset left */
        if (ring == DISK) { read_request(NEW, 7, 2); is("the next request", TURN(0), 1 + 7 * 256); TURN(1); }
        else { part(NEW, 7, DATA + 0x1000, 70, ring == SENT ? 0 : 2, 0); offer(NEW, 7); is("the next frame", TURN(0), did); }
        is("ends in the ring that is", used(NEW), 1); is("whose", used_head(NEW, 0), 7);
        is("ends in the ring that was, since", used(OLD), was);
        is("its interrupt", *at(dev + 22), 1);
    }
}

/* Frames of each length around the bounds: 1514 bytes for those without a tag and 1518 for the switches. The memory behind what
 * may be copied has to stay as it was, on the side that gets it. */
static u8 byte_of(u64 i) { return (i * 7 + i / 251 + 1) % 256; }
static void lengths(void *hw, u64 *layout, void *turns) {
    static const u64 longs[] = {14, 1513, 1514, 1515, 1518, 1519, 1520, 2038};
    u8 *buffer = (u8 *)rv_buffer[0] + 133120;
    for (int wide = 0; wide < 2; wide++) for (int k = 0; k < 8; k++) for (int parts = 1; parts < 3; parts++) {
        u64 len = longs[k], most = wide ? 1518 : 1514;
        put(wide ? "a switch's frame of " : "a frame of "); number(len); put(parts == 1 ? " bytes\n" : " bytes, in two parts\n");
        /* What the machine sends: the ring's head first, and then the frame, which can begin in the same part. */
        fresh(SENT); reset(SENT); place(SENT, OLD);
        #define TAKE() (wide ? t_net_take_wide : t_net_take)(hw, layout, turns, VM, 133120)
        is("none yet", TAKE(), 0);
        for (u64 i = 0; i < 2048; i++) buffer[i] = 0xee;
        for (u64 i = 0; i < len; i++) mem[DATA + 10 + i] = byte_of(i);
        u64 first = parts == 1 ? 10 + len : 10 + len / 2;
        part(OLD, 0, DATA, first, parts - 1, 1); part(OLD, 1, DATA + first, 10 + len - first, 0, 0); offer(OLD, 0);
        /* A longer one is cut without a tag, as it always was, and dropped by the switches; either way the ring has it back. */
        u64 want = len <= most ? len : wide ? 0 : most;
        is("bytes that come", TAKE(), want); is("ends in the ring", used(OLD), 1); is("no more of it", TAKE(), 0);
        u64 bad = 0, past = 0;
        for (u64 i = 0; i < want; i++) bad += buffer[10 + i] != byte_of(i);
        for (u64 i = 10 + most + wide; i < 2048; i++) past += buffer[i] != 0xee;
        is("bytes that differ", bad, 0); is("bytes behind them that changed", past, 0);
        /* What the machine gets. */
        fresh(NET); reset(NET); place(NET, OLD);
        #define GIVE() (wide ? t_net_give_wide : t_net_give)(hw, layout, turns, VM, 133120, len)
        is("no room yet", GIVE(), 64);
        for (u64 i = 0; i < 2048; i++) { mem[DATA + i] = 0xee; if (i >= 10) buffer[i] = byte_of(i - 10); }
        first = parts == 1 ? 2048 : 600;
        part(OLD, 0, DATA, first, parts == 1 ? 2 : 3, 1); part(OLD, 1, DATA + first, 2048 - first, 2, 0); offer(OLD, 0);
        u64 goes = len <= most;
        is("who gets it", GIVE(), goes ? VM : 64); is("ends in the ring", used(OLD), goes);
        if (goes) is("bytes that the ring says", R32(OLD + 4104), 10 + len);
        for (bad = past = 0, first = goes ? 10 + len : 0; first < 2048; first++) past += mem[DATA + first] != 0xee;
        for (u64 i = 0; goes && i < 10 + len; i++) bad += mem[DATA + i] != (i < 10 ? 0 : byte_of(i - 10));
        is("bytes that differ", bad, 0); is("bytes behind them that changed", past, 0);
    }
}

/* What the shell's machines are told of the hypervisor and of who they are: that nothing can be said yet. */
static void cpuid_is(void *hw, u32 leaf, u32 subleaf, u64 a, u64 b, u64 c, u64 d) {
    static u64 config[128]; u64 regs[16] = {0};
    config[17] = 48;                                /* a linear address has 48 bits */
    vmcs[0x681e] = 0x1000; vmcs[0x440c] = 2;        /* where the guest is, and its instruction's length */
    regs[0] = 0xabcd00000000ull | leaf; regs[1] = 0x123400000000ull | subleaf;
    is("the exit is served", t_cpuid(hw, regs, config), 0); is("the guest goes on behind it", vmcs[0x681e], 0x1002);
    is("EAX", regs[0], a); is("EBX", regs[3], b); is("ECX", regs[1], c); is("EDX", regs[2], d);
}
static void identity(void *hw) {
    static const u32 answers[] = {1, 2, 7, 8, 15, 16, 0x10000000, 0x20000000, 0x1abcdef0, 0x2abcdef0, 0xffffffff};
    static u64 before[64];
    put("what a machine's CPUID says of who it is\n");
    cpuid_is(hw, 0x40000000, 0, 0x40000002, 0x6c69614a, 0x73756f68, 0x65);
    cpuid_is(hw, 0x40000001, 0, 0, 0, 0, 0);
    for (u64 i = 0; i < 64; i++) before[i] = shared_words[t_place(0, VM, i)];
    cpuid_is(hw, 0x40000002, 0, 0x64697672, 1, 0, 0);
    for (int i = 0; i < 11; i++) cpuid_is(hw, 0x40000002, answers[i], 0, 0, 0, 0);
    cpuid_is(hw, 0x40000002, 0, 0x64697672, 1, 0, 0);
    u64 changed = 0;
    for (u64 i = 0; i < 64; i++) changed += before[i] != shared_words[t_place(0, VM, i)];
    is("words that a question changed", changed, 0);
    cpuid_is(hw, 0x40000003, 0, 0, 0, 0, 0); cpuid_is(hw, 0x400000ff, 5, 0, 0, 0, 0); cpuid_is(hw, 0x4fffffff, 0, 0, 0, 0, 0);
    put("what the firmware's guest is told, as before\n");
    is("its highest leaf", t_firmware_cpuid(0x40000000, 0, 0), 0x40000000); is("its name", t_firmware_cpuid(0x40000000, 0, 1), 0x76746172);
    for (u64 n = 0; n < 4; n++) { is("leaf 0x40000001", t_firmware_cpuid(0x40000001, 0, n), 0); is("leaf 0x40000002", t_firmware_cpuid(0x40000002, 0, n), 0); }
}
/* The same once there is something to know: C1. */
static void told_is(void *hw, u64 vm, u32 subleaf, u64 a, u64 b, u64 c, u64 d) {
    static u64 config[128]; u64 regs[16] = {0};
    config[17] = 48; vmcs[0x681e] = 0x1000; vmcs[0x440c] = 2;
    regs[0] = 0xabcd00000000ull | 0x40000002; regs[1] = 0x123400000000ull | subleaf; regs[5] = 0x5555;
    is("the exit is served", t_vm_cpuid(hw, regs, config, vm), 0); is("the guest goes on behind it", vmcs[0x681e], 0x1002);
    is("EAX", regs[0], a); is("EBX", regs[3], b); is("ECX", regs[1], c); is("EDX", regs[2], d); is("another register", regs[5], 0x5555);
}
static u64 *owner(u64 vm, u64 word) { return &shared_words[t_place(0, vm, word)]; }
static void owners(void *hw) {
    const u64 other = VM + 1;
    put("who a machine's guest is, once it is asked\n");
    is("no owner yet", t_owner(hw, 0, VM, 0, 0), 0);
    for (u64 i = 1; i < 64; i++) *owner(VM, i) = ~0ull;
    is("the first", t_owner(hw, 1, VM, 0, 0), 1); is("is there", t_owner(hw, 0, VM, 0, 0), 1);
    u64 left = 0; for (u64 i = 1; i < 64; i++) left += *owner(VM, i) != 0;
    is("words that are left of the one before", left, 0);
    *owner(VM, 0) = 0xffffffffull; is("the next", t_owner(hw, 1, VM, 0, 0), 0x100000000ull);
    *owner(other, 0) = ~0ull; is("a number is never 0", t_owner(hw, 1, other, 0, 0), 1); *owner(other, 0) = 0;
    *owner(VM, 0) = 0x1122334455667788ull; *owner(VM, 2) = 0x99aabbccddeeff00ull; *owner(VM, 7) = 0xffffffffffff0203ull;
    *owner(VM, 8) = 0x4847464544434241ull; *owner(VM, 9) = 0x5049; *owner(VM, 10) = 0x0706050403020100ull; *owner(VM, 11) = 0x0f0e0d0c0b0a0908ull;
    *owner(VM, 12) = 0xc0a80001000005dcull;
    for (u64 i = 16; i < 48; i++) *owner(VM, i) = 0xffffffff00000000ull + i;
    told_is(hw, VM, 0, 0x64697672, 1, 0, 0); told_is(hw, VM, 1, 0, 0, 0, 0); told_is(hw, VM, 0x10000005, 0, 0, 0, 0);
    t_owner(hw, 3, VM, 2, 0xf1234567);
    told_is(hw, VM, 0, 0x64697672, 1, 2, 0x1234567);
    told_is(hw, VM, 1, 0x55667788, 0x11223344, VM, 0x0203);
    told_is(hw, VM, 2, 0x74617202, 0x3376 + 0, 0xddeeff00, 0x99aabbcc);
    *owner(VM, 6) = 0x060504030201ull; told_is(hw, VM, 2, 0x04030201, 0x0605, 0xddeeff00, 0x99aabbcc);
    told_is(hw, VM, 3, 0x44434241, 0x48474645, 0x5049, 0);
    told_is(hw, VM, 4, 0x03020100, 0x07060504, 0x0b0a0908, 0x0f0e0d0c);
    told_is(hw, VM, 5, 1500, 0xc0a80001, 0, 0);
    told_is(hw, VM, 6, 0, 0, 0, 0); told_is(hw, VM, 7, 0, 0, 0, 0); told_is(hw, VM, 16, 0, 0, 0, 0); told_is(hw, VM, 0xffff, 0, 0, 0, 0);
    for (u64 s = 8; s < 16; s++) told_is(hw, VM, s, s * 4 - 16, s * 4 - 15, s * 4 - 14, s * 4 - 13);
    put("and what it answers\n");
    #define ANSWER(vm, a, taken) told_is(hw, vm, a, taken, 0, 0, 0)
    is("nothing yet", t_owner(hw, 2, VM, 0, 0), 0);
    ANSWER(VM, 0x11234566, 0); ANSWER(VM, 0x10000000, 0); ANSWER(VM, 0x21234567, 0); ANSWER(VM, 0x01234567, 0); ANSWER(VM, 0x91234567, 0); ANSWER(other, 0x11234567, 0);
    is("still nothing", t_owner(hw, 2, VM, 0, 0), 0); is("nothing is kept of it", *owner(VM, 5), 0);
    ANSWER(VM, 0x11234567, 1); is("ready", t_owner(hw, 2, VM, 0, 0), 1); is("not another's", t_owner(hw, 2, other, 0, 0), 0);
    t_owner(hw, 3, VM, 3, 0x7654321); is("the next question has no answer yet", t_owner(hw, 2, VM, 0, 0), 0);
    ANSWER(VM, 0x11234567, 0); ANSWER(VM, 0x17654321, 0); ANSWER(VM, 0x57654321, 0);
    *owner(VM, 5) = 0x21234567; is("a late answer to the one before", t_owner(hw, 2, VM, 0, 0), 0);
    for (u64 k = 2; k <= 4; k++) { ANSWER(VM, k * 0x10000000 + 0x7654321, 1); is("what became of it", t_owner(hw, 2, VM, 0, 0), k); }
    t_owner(hw, 3, VM, 3, 0); ANSWER(VM, 0x20000000, 0); is("no challenge, no answer", t_owner(hw, 2, VM, 0, 0), 0);
    t_owner(hw, 3, VM, 1, 0x7654321); told_is(hw, VM, 0, 0x64697672, 1, 1, 0x7654321); ANSWER(VM, 0x17654321, 0); ANSWER(VM, 0x27654321, 0);
    t_owner(hw, 3, VM, 0, 0x7654321); told_is(hw, VM, 0, 0x64697672, 1, 0, 0); told_is(hw, VM, 3, 0, 0, 0, 0); ANSWER(VM, 0x17654321, 0);
    for (u64 i = 0; i < 64; i++) *owner(VM, i) = *owner(other, i) = 0;
    put("which network card ratvisor drives\n");
    is("none", t_nic_profile(hw), 0); rv_nic_kind[0] = 0x10c98086; is("still none, without its registers", t_nic_profile(hw), 0);
    rv_nic[0] = 1; is("an 82576", t_nic_profile(hw), 0x10c98086); rv_nic_kind[0] = 0; is("one of no kind", t_nic_profile(hw), 0); rv_nic[0] = 0;
}
/* A machine with one virtual processor, in place 3 of processor 1, is asked to stand still. This program answers as that
 * processor does, or as it must not. */
extern u64 t_park(void *hw, void *turns, void *disks, u64 what, u64 vm, u64 job);
static u64 ticks(void) { unsigned a, d; __asm__ volatile("lfence\nrdtsc" : "=a"(a), "=d"(d)); return (u64)d << 32 | a; }
/* What a processor has of a place that is new: six masked entries, and next to them a clock like the one that the cut is made by. */
static void new_place(void *hw, u64 *layout) {
    put("a place that had another machine is new\n");
    vmcs[0x2010] = 0x5a5a;
    for (u64 w = 6; w < 12; w++) is("an entry of its APIC is masked", t_new_place(hw, layout, 1, 3, w), 0x10000);
    is("its clock is the processor's", t_new_place(hw, layout, 1, 3, 12), 0); is("and so in the VMCS", vmcs[0x2010], 0);
    is("its task priority", t_new_place(hw, layout, 1, 3, 13), 0); is("its spurious vector", t_new_place(hw, layout, 1, 3, 14), 0xff);
    is("its deadline", t_new_place(hw, layout, 1, 3, 5), 0); is("nor is it parked", t_new_place(hw, layout, 1, 3, 24), 0);
    is("another place is left alone", t_new_place(hw, layout, 1, 3, 32 + 12), 0x5a5a5a5a5a5aull);
}
static void parking(void *hw, void *turns, void *disks) {
    enum { ASK, IS, CUT, GO, GOES, CANNOT, WHEN, WORK, REST, CPU = 1, PLACE = 3 };
    u64 vm = 9, other = 10, *own = &shared_words[24576 + vm * 64], *mail = &shared_words[t_place(2, 0, 0)], *given = &given_words[CPU * 16 + PLACE];
    u64 order = 1 + vm + 256 * 256, *cpu = &shared_words[45568 + vm * 512 + 6];
    #define P(what, job) t_park(hw, turns, disks, what, vm, job)
    put("a machine is asked to stand still\n");
    is("one that does not run is not", P(ASK, 5), 0);
    own[2] = 1; own[3] = 1; *cpu = CPU;
    is("nor one whose place is not found", P(ASK, 5), 0); is("and nothing was asked", mail[0], 0);
    *given = order; is("job 0 is none", P(ASK, 0), 0); is("the order is still there", *given, order);
    mail[4] = 5; mail[5] = 1; is("asked", P(ASK, 5), 1); is("what was answered before is gone", mail[4] || mail[5], 0); is("the order is taken back", *given, 0);
    is("the job", mail[0], 5); is("what", mail[1], 1); is("for the machine", mail[2], vm + 1); is("the processor", mail[3], CPU + 1); is("and the place", mail[6], PLACE + 1);
    is("no other machine meanwhile", t_park(hw, turns, disks, ASK, other, 6), 0);
    is("nobody has answered", P(IS, 5), 0); is("so there is no cut", P(CUT, 5), 0);
    P(GO, 5); is("nor does it go on", *given, 0);
    mail[5] = 1; mail[4] = 4; is("an answer to the job before is none", P(IS, 5), 0); is("nor is there a cut", P(CUT, 5), 0);
    mail[4] = 5; mail[2] = other + 1; is("nor is one for another machine", P(IS, 5), 0); mail[2] = vm + 1;
    mail[5] = 2; is("it cannot", P(IS, 5), 0); is("which is seen", P(CANNOT, 5), 1); is("but not for another job", P(CANNOT, 4), 0);
    mail[5] = 1; is("it stands still", P(IS, 5), 1); is("but not for another job", P(IS, 6), 0); is("nor for none", P(IS, 0), 0);
    is("the cut of another job", P(CUT, 6), 0);
    P(WORK, 0); is("no cut while the disk has something of it", P(CUT, 5), 0); t_park(hw, turns, disks, WORK, other, 0);
    u64 before = ticks(); is("the cut, whatever others wait for", P(CUT, 5), 1); u64 when = P(WHEN, 0), after = ticks();
    t_park(hw, turns, disks, REST, 0, 0);
    is("its time is now", before <= when && when <= after, 1); is("by the clock of a machine that started", shared_words[t_place(0, vm, 48)], vmcs[0x2010]);
    while (ticks() - after < 50000000); is("once made it stays", P(CUT, 5) && P(WHEN, 0) == when, 1);
    P(GO, 6); is("another job lets nothing go on", *given, 0);
    before = ticks(); P(GO, 5); after = ticks(); is("it gets the same order", *given, order); is("to go on", mail[1], 3); is("for the same job", mail[0], 5);
    u64 clock = shared_words[t_place(0, vm, 48)];
    is("its counter goes on from the cut", before + clock <= when && when <= after + clock, 1);
    is("the old answer is none to this", P(GOES, 5), 0); mail[5] = 4; mail[4] = 4; is("nor one to the job before", P(GOES, 5), 0);
    mail[4] = 5; is("it goes on", P(GOES, 5), 1); is("but not for another job", P(GOES, 6), 0);
    for (u64 i = 0; i < 256; i++) mail[i] = 0;
    for (u64 i = 0; i < 64; i++) own[i] = shared_words[t_place(0, vm, i)] = 0;
    *given = *cpu = 0; shared_words[45568 + vm * 512 + 7] = shared_words[45568 + vm * 512 + 15] = shared_words[45568 + vm * 512 + 23] = 0;
}
/* The shared words have room for as many as the code may use, and no two of the new places are the same. */
static void places(void) {
    put("the shared words' new part\n");
    is("how many words there are", given_words - shared_words, 121224);
    u64 n = 100680, bad = 0;
    for (u64 vm = 0; vm < 64; vm++) for (u64 w = 0; w < 64; w++) bad += t_place(0, vm, w) != n++;
    for (u64 w = 0; w < 64; w++) bad += t_place(1, 0, w) != n++;
    for (u64 k = 0; k < 64; k++) for (u64 w = 0; w < 256; w++) bad += t_place(2, k, w) != n++;
    is("places that are not one after the other", bad, 0); is("and they end where the words do", n, 121224);
    is("a number that is too large stays inside", t_place(0, ~0ull, ~0ull) < 104776 && t_place(1, 0, ~0ull) < 104840 && t_place(2, ~0ull, ~0ull) < 121224, 1);
    for (n = 100680; n < 121224; n++) bad += shared_words[n] != 0;
    is("words there that anything used", bad, 0);
}

static void type(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes, const char *s) {
    for (; *s; s++) t_key(hw, layout, shell, disks, fours, sixes, *s);
    t_key(hw, layout, shell, disks, fours, sixes, 13);
}
/* How many connections a machine has: what one says has the machine from bit 10 on. */
static u64 whose(void *fours, void *sixes, u8 six, u64 vm) {
    u64 n = 0;
    for (u64 i = 0; i < 4096; i++) { u64 what = t_what(fours, sixes, i, six); n += what && what / 0x400 % 64 == vm; }
    return n;
}
/* Whether the shell has said this since the last time that `said` was asked. */
static u64 heard(const char *what) {
    u64 n = length(what), found = 0;
    for (u64 i = 0; i + n <= lasts && !found; i++) { u64 k = 0; while (k < n && last[i + k] == what[k]) k++; found = k == n; }
    return found;
}
static u64 said(const char *what) { u64 found = heard(what); lasts = 0; return found; }
static void connections(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    put("a machine that has connections is deleted, and another gets its number\n");
    #define TYPE(s) type(hw, layout, shell, disks, fours, sixes, s)
    t_key(hw, layout, shell, disks, fours, sixes, 0);
    TYPE(""); lasts = 0;
    TYPE("vm create one 256 1 0"); is("the first is made, with number 0", said("vm 0 one"), 1);
    TYPE("vm create two 256 1 0"); is("the second, with number 1", said("vm 1 two"), 1);
    for (u64 i = 0; i < 4096; i += 5) {
        u64 what = 1 + i % 4 * 0x100 + i / 5 % 2 * 0x400 + 0x10000 * (i + 1);
        t_talk(fours, sixes, i, what);
    }
    u64 four = whose(fours, sixes, 0, 1), six = whose(fours, sixes, 1, 1);
    is("it has some", whose(fours, sixes, 0, 0) > 100 && whose(fours, sixes, 1, 0) > 100, 1);
    TYPE("vm delete three"); is("there is none of that name", said("there is no virtual machine with that name"), 1);
    is("over IPv4, when none was deleted", whose(fours, sixes, 0, 0) > 100, 1);
    TYPE("vm delete one"); is("the first is deleted", said("deleted"), 1);
    is("its connections over IPv4", whose(fours, sixes, 0, 0), 0); is("its connections over IPv6", whose(fours, sixes, 1, 0), 0);
    is("the other's over IPv4", whose(fours, sixes, 0, 1), four); is("the other's over IPv6", whose(fours, sixes, 1, 1), six);
    TYPE("vm create three 256 1 0"); is("the next has its number", said("vm 0 three"), 1);
    is("the next one's over IPv4", whose(fours, sixes, 0, 0), 0); is("the next one's over IPv6", whose(fours, sixes, 1, 0), 0);
}

/* Which disk a machine has. Each number has a partition of 1000 sectors here, which only a machine that was made without a
 * size may have. */
#define NONE 0xffffffffffffffffull
static u64 word_of(u64 vm) { return shared_words[100616 + vm]; }
static void disk_is(void *hw, void *disks, u64 vm, u64 of, u64 bare, u64 word) {
    u64 sectors = word == 0 ? 1000 : word == NONE ? 0 : word;
    is("its volume", t_disk_of(hw, disks, vm, 0), of); is("no disk without one", t_disk_of(hw, disks, vm, 1), bare);
    is("the word that is kept", t_disk_of(hw, disks, vm, 2), word); is("the word that all processors read", word_of(vm), word);
    is("its disk is its partition", t_disk_of(hw, disks, vm, 3), word == 0); is("its sectors", t_disk_of(hw, disks, vm, 4), sectors);
    is("it sees a disk", t_disk_of(hw, disks, vm, 5), sectors != 0);
    is("the size that its register says", t_virtio_read(hw, vm, DISK, 20) % 0x10000, sectors % 0x10000);
}
static void selects(void *hw, u64 *layout, void *turns, void *disks) {
    static const char *what[] = {"its partition", "none, though it has a partition", "a volume", "none again, without the volume", "its partition again"};
    static const u64 set[] = {0, 1, 5000, 2, 0}, word[] = {0, NONE, 5000, NONE, 0};
    for (int k = 0; k < 5; k++) {
        put("a machine's disk is "); put(what[k]); put("\n");
        t_disk_set(hw, disks, VM, set[k]);
        disk_is(hw, disks, VM, k == 2 ? VM + 1 : 0, k == 1 || k == 2 || k == 3, word[k]);
        fresh(DISK); reset(DISK); place(DISK, OLD); t_disk_step(hw, layout, turns, disks, 0);
        read_request(OLD, 0, 1);
        is("the firmware is asked to read its partition", t_disk_step(hw, layout, turns, disks, 0), word[k] == 0);
        is("a request ends at once", used(OLD), k == 2);
        if (k == 2) is("that one failed, as there is no drive", mem[DATA + 0x800], 1); else is("no status yet", mem[DATA + 0x800], 0xaa);
        if (word[k] == 0) t_disk_step(hw, layout, turns, disks, 1);
    }
    /* A volume's going leaves the partition to a machine that was made without a size. */
    t_disk_set(hw, disks, VM, 33554432); disk_is(hw, disks, VM, VM + 1, 0, 33554432);
    t_disk_set(hw, disks, VM, 1); disk_is(hw, disks, VM, VM + 1, 1, 33554432);
    t_disk_set(hw, disks, VM, 0); disk_is(hw, disks, VM, VM + 1, 0, 33554432);
    t_disk_set(hw, disks, VM, 2); disk_is(hw, disks, VM, 0, 0, 0);
}
static void selects_typed(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    put("the disk that a machine is made with, and what is left for the next with its number\n");
    rv_sectors[2] = 1000; lasts = 0;
    TYPE("vm create bare 256 1 0"); is("with a typed 0 it has none", said("vm 2 bare, which has no disk: it runs from memory"), 1);
    disk_is(hw, disks, 2, 0, 1, NONE);
    t_disk_set(hw, disks, 2, 5000); disk_is(hw, disks, 2, 3, 1, 5000);
    TYPE("stor detach bare"); is("nor after its volume is taken away, which says no more", heard("partition now"), 0); is("than that", said("detached"), 1); disk_is(hw, disks, 2, 0, 1, NONE);
    TYPE("vm delete bare"); is("it is deleted", said("deleted"), 1); disk_is(hw, disks, 2, 0, 0, 0);
    TYPE("vm create part 256 1"); is("without a size it has the partition", said("vm 2 part, whose disk is its partition"), 1);
    disk_is(hw, disks, 2, 0, 0, 0);
    TYPE("stor detach part"); is("there is no volume to take away", said("and a volume"), 1); disk_is(hw, disks, 2, 0, 0, 0);
    t_disk_set(hw, disks, 2, 5000); TYPE("stor detach part");
    is("it has the partition after its volume is taken away", said("its disk is its partition now"), 1); disk_is(hw, disks, 2, 0, 0, 0);
    TYPE("vm create part 256 1 0"); is("a refused command", said("already exists"), 1); disk_is(hw, disks, 2, 0, 0, 0);
    t_disk_set(hw, disks, 2, 5000); TYPE("vm delete part"); is("it is deleted with a volume", said("deleted"), 1); disk_is(hw, disks, 2, 0, 0, 0);
    TYPE("vm create last 256 1 0"); is("the next with a typed 0", said("vm 2 last, which has no disk"), 1); disk_is(hw, disks, 2, 0, 1, NONE);
}

/* The one job. Its parts are not there yet, so this says what they would. */
enum { SUSPEND = 1, FORK = 4, COLD = 5, UPGRADE = 8 };
enum { COPIED, DONE_IT, NO_ANSWER, AGAIN, ALL_UNDONE };
static u64 job_word(u64 n) { return shared_words[104776 + n]; }
static void job_is(void *shell, u64 generation, u64 kind, u64 phase) {
    is("its generation", t_job(shell, 0), generation); is("its kind", t_job(shell, 1), kind); is("its phase", t_job(shell, 2), phase);
}
static void posted_is(u64 generation, u64 kind, u64 phase) {
    is("the generation that all processors read", job_word(0), generation); is("the kind", job_word(1), kind); is("the phase", job_word(2), phase);
}
static void one_job(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    lasts = 0;
    put("without a job\n");
    TYPE("vm job"); is("vm job says so", said("no job"), 1); TYPE("vm cancel"); is("so does vm cancel", said("no job"), 1);
    is("a step does nothing", t_job_step(hw, shell), 0); posted_is(0, 0, 0);
    is("nothing is said to it", t_report(shell, 0, DONE_IT, 0), 0);
    put("which jobs are admitted\n");                /* machine 0 is `three` and 1 is `two`; a number + 1 says which */
    is("none of kind 0", t_admit(shell, 0, 1, 0, 0), 0); is("none of kind 9", t_admit(shell, 9, 1, 0, 0), 0);
    is("none from a machine to itself", t_admit(shell, FORK, 2, 2, 0), 0); is("none of number 64", t_admit(shell, FORK, 65, 0, 0), 0);
    u64 owner = t_vm(shell, 1, 3);
    is("a clone of the second", t_admit(shell, FORK, 2, 0, 3 << 20), 1); job_is(shell, 1, FORK, 1);
    is("no other while there is one", t_admit(shell, SUSPEND, 1, 0, 0), 0); job_is(shell, 1, FORK, 1);
    posted_is(0, 0, 0);                             /* nobody has heard of it before its first step */
    put("its phases, in their order\n");
    is("a word for the job before", t_report(shell, 0, DONE_IT, 0), 0); is("one for the job after", t_report(shell, 2, DONE_IT, 0), 0);
    is("bytes, before there are any to copy", t_report(shell, 1, COPIED, 512), 0); job_is(shell, 1, FORK, 1);
    for (u64 phase = 2; phase < 6; phase++) { is("a phase is done", t_report(shell, 1, DONE_IT, 0), 1); job_is(shell, 1, FORK, phase); }
    is("it is published before all is copied", t_report(shell, 1, DONE_IT, 0), 0); job_is(shell, 1, FORK, 5);
    is("more bytes than one step has", t_report(shell, 1, COPIED, 131073), 0); is("no bytes", t_report(shell, 1, COPIED, 0), 0);
    for (int i = 0; i < 23; i++) is("a step's bytes", t_report(shell, 1, COPIED, 131072), 1);
    is("it is published one step too early", t_report(shell, 1, DONE_IT, 0), 0);
    is("the last step", t_report(shell, 1, COPIED, 131072), 1); is("one more", t_report(shell, 1, COPIED, 1), 0);
    is("the bytes in all", t_job(shell, 4), 3 << 20);
    TYPE("vm job"); is("vm job says how far it is", heard("job 1, clone of two: copying") && heard("3 of 3 MiB") && said("vm cancel undoes it"), 1);
    is("now it is published", t_report(shell, 1, DONE_IT, 0), 1); job_is(shell, 1, FORK, 6);
    TYPE("vm cancel"); is("then it is too late", said("too late to cancel"), 1); job_is(shell, 1, FORK, 6);
    is("a phase is done", t_report(shell, 1, DONE_IT, 0), 1); job_is(shell, 1, FORK, 9);
    is("a phase is done", t_report(shell, 1, DONE_IT, 0), 1); job_is(shell, 1, FORK, 10);
    is("the last one", t_report(shell, 1, DONE_IT, 0), 1); job_is(shell, 1, 0, 0);
    is("nothing more is said to it", t_report(shell, 1, DONE_IT, 0), 0);
    put("a job that is cancelled\n");
    is("the next job", t_admit(shell, COLD, 1, 0, 0), 1); job_is(shell, 2, COLD, 1);
    TYPE("vm cancel"); is("it goes back", said("the job goes back"), 1); job_is(shell, 3, COLD, 11);
    is("a word for it before that", t_report(shell, 2, DONE_IT, 0), 0); is("a phase that is done does not count", t_report(shell, 3, DONE_IT, 0), 0);
    TYPE("vm cancel"); is("once is enough", said("too late to cancel"), 1); job_is(shell, 3, COLD, 11);
    is("all is undone", t_report(shell, 3, ALL_UNDONE, 0), 1); job_is(shell, 3, 0, 0);
    put("a job whose machine is another one by then\n");
    is("the next job", t_admit(shell, FORK, 2, 0, 0), 1); t_owner_set(shell, 1, owner + 1);
    is("a phase that is done does not count", t_report(shell, 4, DONE_IT, 0), 0); job_is(shell, 4, FORK, 1);
    t_job_step(hw, shell); job_is(shell, 5, 0, 0); posted_is(5, 0, 0);
    is("the next job", t_admit(shell, UPGRADE, 2, 0, 0), 1); t_report(shell, 6, DONE_IT, 0); job_is(shell, 6, UPGRADE, 6); t_owner_set(shell, 1, owner + 2);
    is("it is not over for that machine", t_report(shell, 6, DONE_IT, 0), 0);
    t_job_step(hw, shell); job_is(shell, 6, UPGRADE, 12); is("what it was at", t_job(shell, 5), 6); posted_is(6, UPGRADE, 12);
    TYPE("vm cancel"); is("then it is too late", said("too late to cancel"), 1);
    is("it answers again", t_report(shell, 6, AGAIN, 0), 1); job_is(shell, 6, UPGRADE, 6);
    is("but it still is not over for that machine", t_report(shell, 6, DONE_IT, 0), 0);
    t_owner_set(shell, 1, owner + 1);
    for (int i = 0; i < 5 && t_job(shell, 1); i++) is("it is, for the one that it was admitted for", t_report(shell, 6, DONE_IT, 0), 1);
    job_is(shell, 6, 0, 0); t_job_step(hw, shell); posted_is(6, 0, 0);
}
/* While there is a job that waits for an answer, which here is each one after its first step. */
static void job_holds(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    put("what may be typed while a job is blocked\n");
    static const char *const waits[] = {"vm create four 256 1 0", "vm delete three", "vm start three", "vm stop three", "vm clone three four", "vm clone three four cold",
        "vm suspend two", "vm resume two", "vm console two", "stor list", "stor create four 1", "stor format", "stor recover", "net forward 80 two 80", "net unforward 80",
        "net switch lan", "system boot", "system reboot"};
    u64 generation = t_job(shell, 0);
    u64 before[4] = {t_vm(shell, 0, 0), t_vm(shell, 1, 0), t_vm(shell, 0, 3), t_vm(shell, 1, 3)};
    is("a clone of the second", t_admit(shell, FORK, 2, 0, 0), 1); generation++;
    is("the first step of this build", t_job_step(hw, shell), 0); job_is(shell, generation, FORK, 12); posted_is(generation, FORK, 12);
    is("another step", t_job_step(hw, shell), 0); job_is(shell, generation, FORK, 12);
    lasts = 0;
    for (u64 i = 0; i < sizeof waits / sizeof *waits; i++) {
        TYPE(waits[i]);
        if (!heard("job busy")) { put("    "); put(waits[i]); put("\n"); }
        is("it is told to wait", said("job busy: vm job says what it does"), 1); is("what the shell says of it", t_job(shell, 6), 4);
    }
    TYPE("vm stop two"); is("the machine that it holds cannot be stopped", said("not stopped: source not quiet"), 1);
    is("the two are as they were", t_vm(shell, 0, 0) == before[0] && t_vm(shell, 1, 0) == before[1] && t_vm(shell, 0, 3) == before[2] && t_vm(shell, 1, 3) == before[3], 1);
    TYPE("vm list"); is("the machines are listed", heard("three") && said("two"), 1);
    TYPE("net list"); is("so is what net list says", said("job busy"), 0); TYPE("system report"); is("and the report", said("machines: "), 1);
    TYPE("nonsense"); is("what is no command", said("unknown command"), 1); TYPE("vm nonsense"); is("nor a verb", said("job busy"), 0);
    TYPE("help vm"); is("the help", said("vm cancel"), 1);
    TYPE("vm console three"); is("another machine's console", said("job busy"), 0);
    t_send(hw, 0, 'Q'); t_send(hw, 0, 'Z'); t_key(hw, layout, shell, disks, fours, sixes, 0); is("shows what it sends", said("QZ"), 1);
    t_job_step(hw, shell); job_is(shell, generation, FORK, 12);
    t_key(hw, layout, shell, disks, fours, sixes, 29); is("Ctrl-] leaves it", said("ratvisor> "), 1);
    TYPE("vm console three"); lasts = 0; t_key(hw, layout, shell, disks, fours, sixes, 0x160000);   /* F12 */
    is("and so does F12", said("ratvisor> "), 1);
    TYPE("vm job"); is("vm job says that it waits", heard("clone of two: blocked while reserving") && said("does not answer"), 1);
    TYPE("vm cancel"); is("it is to go back", said("the job goes back"), 1); generation++; job_is(shell, generation, FORK, 12);
    t_job_step(hw, shell); job_is(shell, generation, FORK, 12);
    TYPE("system boot"); is("and still holds what it has", said("job busy"), 1);
    is("a word from before the cancel", t_report(shell, generation - 1, AGAIN, 0), 0);
    is("it answers again", t_report(shell, generation, AGAIN, 0), 1); job_is(shell, generation, FORK, 11);
    t_job_step(hw, shell); job_is(shell, generation, 0, 0); posted_is(generation, 0, 0);
    TYPE("vm create four 256 1 0"); is("then a machine is made again", said("created vm 3 four"), 1); TYPE("vm delete four"); is("and deleted", said("deleted"), 1);
}
/* What may be done while what the drive keeps of an earlier change is not settled. */
static void unsettled(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    static const char *const waits[] = {"vm create four 256 1 0", "vm delete three", "vm clone three four cold", "stor create four 1", "stor delete four anyway", "stor write 0 0 1",
        "stor attach three 0", "stor detach three", "stor format", "stor upgrade", "stor discard four", "net forward 80 two 80", "net unforward 80", "net switch lan", "vm suspend two"};
    static const char *const goes[] = {"vm list", "vm start three", "vm stop three", "net list", "net status", "system usb", "system report", "stor recover", "vm job", "vm cancel"};
    put("while the drive's records are not settled\n");
    t_pending(shell, 1); lasts = 0;
    for (u64 i = 0; i < sizeof waits / sizeof *waits; i++) { TYPE(waits[i]); is("it is told to wait", said("Type stor recover"), 1); }
    for (u64 i = 0; i < sizeof goes / sizeof *goes; i++) { TYPE(goes[i]); is("it need not wait", said("Type stor recover"), 0); }
    t_pending(shell, 0);
    TYPE("vm create four 256 1 0"); is("then a machine is made again", said("created vm 3 four"), 1); TYPE("vm delete four"); is("and deleted", said("deleted"), 1);
}
/* A machine without a place gets one when it starts, and that meets no other's. */
static u64 meets(void *shell) {
    u64 n = 0;
    for (u64 a = 0; a < 64; a++) for (u64 b = 0; b < a; b++) {
        u64 x = t_vm(shell, a, 1), y = t_vm(shell, b, 1);
        if (!t_vm(shell, a, 0) || !t_vm(shell, b, 0) || !x || !y) continue;
        n += x < y + t_vm(shell, b, 2) && y < x + t_vm(shell, a, 2);
    }
    return n;
}
static void placed(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    put("a machine that has no place\n");              /* 0, 1 and 2 have 256 MiB each, of 1024 */
    lasts = 0; t_vm_set(shell, 0, 3);
    TYPE("vm list"); is("it is listed so", said("memory not placed"), 1);
    TYPE("system report"); is("its memory is free", said("512 MiB allocated, 512 MiB free"), 1);
    TYPE("vm start three"); is("it has none to start", said("no disk with EFI/ratvisor/vmlinuz"), 1);
    is("but a place", t_vm(shell, 0, 1) >= 4096 && t_vm(shell, 0, 1) + 256 <= 5120, 1); is("that is no other's", meets(shell), 0);
    t_vm_set(shell, 0, 3);
    TYPE("vm create big 512 1 0"); is("no 512 MiB are free in one piece", t_vm(shell, 3, 0), 0);
    TYPE("vm create four 256 1 0"); is("two others take the rest", said("created vm 3 four"), 1); TYPE("vm create five 256 1 0"); is("both of it", said("created vm 4 five"), 1);
    is("and no other's", meets(shell), 0);
    TYPE("vm start three"); is("there is no place for it", said("not started: no free range"), 1);
    is("so it has none", t_vm(shell, 0, 1), 0); is("and does not run", t_vm(shell, 0, 0), 1);
    u64 owner = t_vm(shell, 3, 3);
    TYPE("vm delete four"); is("one of them goes", said("deleted"), 1); is("its number is another owner's", t_vm(shell, 3, 3) != owner, 1);
    TYPE("vm start three"); is("now there is one", said("no disk with"), 1); is("that is no other's", meets(shell) == 0 && t_vm(shell, 0, 1) >= 4096, 1);
    TYPE("vm delete five"); is("the other goes", said("deleted"), 1);
}
/* What the machine before had sent is not for whoever sees the next one with its number. */
static void histories(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    put("the console of a machine with another's number\n");
    for (const char *s = "OLDSECRET"; *s; s++) t_send(hw, 0, *s);
    TYPE("vm console three"); t_key(hw, layout, shell, disks, fours, sixes, 0); is("the machine's own history", said("OLDSECRET"), 1);
    t_key(hw, layout, shell, disks, fours, sixes, 29);
    TYPE("vm delete three"); TYPE("vm create next 256 1 0"); is("the next has its number", said("vm 0 next"), 1);
    TYPE("vm console next"); t_key(hw, layout, shell, disks, fours, sixes, 0); is("it does not have its history", said("SECRET"), 0);
    for (const char *s = "OWNWORDS"; *s; s++) t_send(hw, 0, *s);
    t_key(hw, layout, shell, disks, fours, sixes, 0); is("but its own", said("OWNWORDS"), 1);
    t_key(hw, layout, shell, disks, fours, sixes, 29);
}
/* A machine that runs is to be forked, with its memory. This build cannot. */
static void forks(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    put("what this build cannot do\n");
    t_vm_set(shell, 1, 2); lasts = 0;
    TYPE("vm clone two four"); is("a machine that runs is not cloned by its disk alone", said("this build cannot fork a machine that runs"), 1); is("and that is no success", t_job(shell, 6), 1);
    TYPE("vm clone two four warm"); is("a word that is not cold", heard("not its arguments") && said("vm clone VM NEW cold"), 1);
    TYPE("vm clone two four cold"); is("with cold it is asked for its volume, and has none", said("and a volume"), 1);
    is("no machine is made", t_vm(shell, 3, 0), 0); is("it runs", t_vm(shell, 1, 0), 2);
    t_vm_set(shell, 1, 1);
    static const char *const missing[] = {"vm suspend two", "vm resume two", "vm restore image four", "stor images", "stor image image",
        "stor discard image"};
    for (u64 i = 0; i < sizeof missing / sizeof *missing; i++) {
        TYPE(missing[i]);
        if (!heard("cannot do that yet")) { put("    "); put(missing[i]); put("\n"); }
        is("it says so", said("this build cannot do that yet, and nothing was changed"), 1); is("and that is no success", t_job(shell, 6), 1);
    }
    put("switches that are kept nowhere\n");
    TYPE("net switches"); is("there are none", said("there are no switches"), 1);
    TYPE("net plug two lan"); is("nor one to plug in at", said("there is no such switch"), 1); is("and that is no success", t_job(shell, 6), 1);
    TYPE("net switch lan"); is("one is made", t_job(shell, 6), 0);
    TYPE("net switch lan"); is("but once", said("switch exists"), 1); is("and that is no success", t_job(shell, 6), 1);
    t_vm_set(shell, 1, 2); TYPE("net plug two lan"); is("no other port while it runs", said("stop VM first"), 1); t_vm_set(shell, 1, 1);
    TYPE("net plug two lan"); is("it is plugged in", t_job(shell, 6), 0);
    TYPE("net switches"); is("and there is one", said("switch lan"), 1);
    TYPE("net unswitch lan"); is("which is in use", said("switch in use"), 1);
    TYPE("net uplink lan access 10"); is("no uplink without a card for it", said("bridge requires a supported direct NIC"), 1); is("and that is no success", t_job(shell, 6), 1);
    TYPE("net private two"); is("a change is kept nowhere, and says so", said("volatile, inventory not saved"), 1);
    TYPE("net forward 2202 two 22"); is("a way in too", said("volatile, inventory not saved"), 1);
    TYPE("net forward 2202 two 22"); is("which is not made again", said("already forwarded") && !said("volatile"), 1);
    TYPE("net unforward 2202"); is("nor kept when it goes", said("volatile, inventory not saved"), 1);
    TYPE("net plug two lan");
    TYPE("net unplug two"); is("its cable is taken out", t_job(shell, 6), 0);
    TYPE("net private two"); TYPE("net unswitch lan"); is("and the switch goes", t_job(shell, 6), 0);
    TYPE("net switches"); is("so there are none again", said("there are no switches"), 1);
    TYPE("stor recover"); is("nothing to recover without an area", t_job(shell, 6), 1);
}
/* The disk is not booted while the network card may still write to memory. It is the last, since the shell closes. */
static void boots(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    static const char *const deaf[] = {"", "it still takes frames", "it still sends", "it still reaches for memory", "its reset does not end"};
    u64 *state = &shared_words[78976], before = *state, answer;
    put("the disk is booted, and the drive does not say that it keeps what was written\n");
    lasts = 0; t_area(disks, 0, 0, 0); TYPE("system boot"); is("it is not booted", said("the drive did not say that it keeps what was written"), 1); t_area(disks, 2, 0, 0);
    put("the disk is booted, and the network card does not stop\n");
    for (u64 i = 4; i < 5; i--) {
        card.takes = card.sends = 1 << 25; card.control = 0; card.deaf = i; rv_nic[0] = 1; *state = 1; lasts = 0;
        for (const char *s = "system boot"; *s; s++) t_key(hw, layout, shell, disks, fours, sixes, *s);
        answer = t_key(hw, layout, shell, disks, fours, sixes, 13); rv_nic[0] = 0;
        if (!i) break;
        put("    "); put(deaf[i]); put("\n");
        is("the disk is not booted", answer, 0); is("which is said", heard("the network card does not stop: system reboot instead"), 1);
        is("and not that the shell is left", said("leaving the shell"), 0); is("the card is written down as one that did not stop", *state % 256, 2);
        TYPE("vm list"); is("the shell goes on", said("two"), 1);
    }
    is("the disk is booted once the card stops", answer, 1); is("nothing is said against it", heard("does not stop"), 0);
    is("the shell is left", said("leaving the shell"), 1); is("the card is written down as stopped", *state % 256, 3);
    is("its rings are off", card.takes | card.sends, 0);
    *state = before;
}

/* What became of a machine's disk request is said with a call that ratvisor answers before the disks have their turn, as the USB
 * controller goes back to the firmware: they hear of it at the next call, once. */
void replies(void *hw, u64 *layout, void *turns, void *disks, void *shell, u64 *fours, u64 *sixes) {
    static u64 config[128]; u64 regs[16], owed = 0;
    #define CALL(answer) ({ for (int i = 0; i < 16; i++) regs[i] = 0; regs[2] = answer; regs[7] = 1; vmcs[0x681e] = 0x1000; vmcs[0x440c] = 3; \
        t_handle(hw, layout, turns, disks, shell, fours, sixes, regs, config, &owed); })
    put("a disk's answer that comes as the USB controller goes back\n");
    config[17] = 48; vm_ranges[VM * 2] = BASE; vm_ranges[VM * 2 + 1] = SIZE;
    fresh(DISK); reset(DISK); place(DISK, OLD); is("a call is served", CALL(0), 0);
    read_request(OLD, 0, 1);
    is("the next one", CALL(0), 0); is("asks the firmware for the disk", regs[0], 5); is("to read for that machine", regs[2], 1 + VM * 256);
    for (int i = 0; i < 512; i++) ((u8 *)rv_buffer[0])[i] = 0x5a;
    usb_on = 1; is("the one with the answer", CALL(1), 0); usb_on = 0;
    is("gives the controller back", regs[0], 6); is("the request waits", used(OLD), 0); is("its answer is kept", owed, 1);
    is("the next call", CALL(0), 0); is("ends the request", used(OLD), 1); is("with its bytes", mem[DATA + 0x200], 0x5a);
    is("and as done", mem[DATA + 0x800], 0); is("nothing is kept", owed, 0);
    CALL(0); is("it ends once", used(OLD), 1);
    vm_ranges[VM * 2] = vm_ranges[VM * 2 + 1] = 0; *at(3) = 0;
}

/* A start: the place says who it is, then its gate opens, and only then a processor is called. One that does not end as it should
 * leaves the gate shut, and keeps the words that a processor may still use, until the machine is stopped for certain. */
extern u64 rv_files[], cpu_count[], taken_words[];
u64 t_gate(void *hw, void *shell, u64 vm, u64 which);
u64 t_way(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes, u64 stage);
void t_settle(void *hw, void *shell, void *disks, u64 *fours, u64 *sixes);
static struct { void *hw, *shell; u64 vm, times, stage, owner, status, name; } seen;
static void sees(void) {
    if (seen.times++) return;
    seen.stage = t_gate(seen.hw, seen.shell, seen.vm, 0); seen.owner = *owner(seen.vm, 0); seen.status = *owner(seen.vm, 3); seen.name = *owner(seen.vm, 8);
    if (answers) shared_words[512 + 1] = 1;                            /* CPU_AT: idle, and no more the firmware's */
    else for (int slot = 0; slot < 16; slot++) taken_words[16 + slot] = given_words[16 + slot];
}
static void starts(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    const u64 vm = 1; u64 count = cpu_count[0], at = shared_words[512 + 1], was = t_vm(shell, vm, 3), gate = t_gate(hw, shell, vm, 0);
    #define STEP(line) do { TYPE(line); t_settle(hw, shell, disks, fours, sixes); } while (0)
    put("the gate of a machine that starts\n");
    rv_files[1] = 4096; cpu_count[0] = 2; called = sees; lasts = 0;
    STEP("vm list"); is("it is stopped", t_vm(shell, vm, 0), 1); is("its gate is shut", t_gate(hw, shell, vm, 0), 0); was = t_vm(shell, vm, 3);
    seen.hw = hw; seen.shell = shell; seen.vm = vm; seen.times = 0; answers = 1; shared_words[512 + 1] = 0;
    TYPE("vm start two"); is("it starts", said("started vm two"), 1);
    is("before a processor was called, it was somebody else", seen.owner, was + 1); is("with a name", seen.name != 0, 1); is("who may ask", seen.status, 1);
    is("and its gate was open", seen.stage, 2);
    is("the table says the same", t_vm(shell, vm, 3), was + 1); t_settle(hw, shell, disks, fours, sixes); is("it stays open", t_gate(hw, shell, vm, 0), 2);
    STEP("net unplug two"); is("the cable is out", t_gate(hw, shell, vm, 2) != 0, 1); is("and the gate is open for that port", t_gate(hw, shell, vm, 0), 2);
    STEP("vm stop two"); is("it stops", said("stopped"), 1); is("its gate is shut", t_gate(hw, shell, vm, 0), 0); is("for the next owner", *owner(vm, 0), was + 2);

    put("a start that does not end\n");
    seen.times = 0; answers = 0; shared_words[512 + 1] = 0; was = t_vm(shell, vm, 3);
    TYPE("vm start two"); is("a processor does not let go", said("another does not let go: stop it"), 1); is("it was called", seen.times > 0, 1);
    is("it may run", t_vm(shell, vm, 0), 2); is("its gate is shut", t_gate(hw, shell, vm, 0), 0);
    is("its place still says who it is", *owner(vm, 0), was + 1); is("and that it may ask", *owner(vm, 3), 1);
    *owner(vm, 48) = 0x5a5a; *owner(vm, 63) = 0xa5a5;                     /* the words of its clock and of its processors */
    for (int i = 0; i < 3; i++) t_settle(hw, shell, disks, fours, sixes);
    is("nobody opens its gate", t_gate(hw, shell, vm, 0), 0); is("nor writes its words", *owner(vm, 48) == 0x5a5a && *owner(vm, 63) == 0xa5a5 && *owner(vm, 3) == 1, 1);
    STEP("vm stop two"); is("it does not stop", said("does not stop"), 1); is("so it stays so", t_vm(shell, vm, 0) == 2 && t_gate(hw, shell, vm, 0) == 0 && *owner(vm, 48) == 0x5a5a, 1);
    for (int slot = 0; slot < 16; slot++) taken_words[16 + slot] = 0;    /* now it answers */
    STEP("vm stop two"); is("then it stops", said("stopped"), 1); is("its words are the next owner's", *owner(vm, 0) == was + 2 && *owner(vm, 48) == 0 && *owner(vm, 3) == 0, 1);
    is("and its gate is shut", t_gate(hw, shell, vm, 0), 0);

    put("a place that is worn out\n");
    const u64 last = ~0ull; lasts = 0;
    t_owner_set(shell, vm, last - 3); seen.times = 0;
    STEP("vm start two"); is("nothing starts there", said("as many owners as it can have"), 1); is("no processor is called", seen.times, 0); is("nor is it counted", t_vm(shell, vm, 3), last - 3);
    t_owner_set(shell, vm, last);
    STEP("vm delete two"); is("the last owner stays", said("as many owners as it can have"), 1); is("and is there", t_vm(shell, vm, 0), 1); is("with its number", t_vm(shell, vm, 3), last);
    t_owner_set(shell, vm, was + 2); t_owner_set(shell, 3, last - 3); is("the next place is free", t_vm(shell, 3, 0), 0);
    STEP("vm create four 256 1 0"); is("no machine is made there", t_vm(shell, 3, 0), 0); is("nor is it counted", t_vm(shell, 3, 3), last - 3);
    t_owner_set(shell, 3, 40); STEP("vm list");
    rv_files[1] = 0; cpu_count[0] = count; called = 0; shared_words[512 + 1] = at; (void)gate;
}

/* What the shell does while an inventory is on a drive that keeps nothing: no change is there before it is kept, and a gate that was
 * shut stays so until it is known what the drive has. */
static void some_talks(void *fours, void *sixes, u64 vm) {
    for (u64 i = 0; i < 40; i++) t_talk(fours, sixes, i, 1 + vm * 0x400 + 0x10000 * (i + 1));
}
static void keeps(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    const u64 vm = 1, row = 64 + vm * 64; u64 count = cpu_count[0], at = shared_words[512 + 1], port;
    static const u64 bank[][2] = {{0, 0x3168706172677672}, {1, 1}, {2, 0x1122334455667788}, {3, 1}, {4, 100}, {5, 1}, {6, 1}};
    static const u64 machine[][2] = {{0, 50}, {1, vm}, {2, 256}, {3, 1}, {4, 0x6f7774}, {24, vm}, {25, 1}};
    #define WORD(n, v) t_area(disks, 3, n, v)
    put("a machine that was there and is gone\n");
    rv_files[1] = 4096; cpu_count[0] = 2; called = 0; lasts = 0; answers = 1; shared_words[512 + 1] = 0;
    STEP("net switch lan"); is("a switch", t_job(shell, 6), 0);
    called = sees; seen.times = 0; TYPE("vm start two"); is("it starts", said("started vm two"), 1);
    t_settle(hw, shell, disks, fours, sixes); is("its gate is open", t_gate(hw, shell, vm, 3), 2);
    some_talks(fours, sixes, vm); is("it has connections", whose(fours, sixes, 0, vm) > 30 && whose(fours, sixes, 1, vm) > 30, 1);
    STEP("vm stop two"); is("it stops", said("stopped"), 1);
    is("the gate that was its own is shut, for whomever", t_gate(hw, shell, vm, 3), 0);
    is("and its connections are gone", whose(fours, sixes, 0, vm) + whose(fours, sixes, 1, vm), 0);

    put("a change that the drive does not keep\n");
    shared_words[512 + 1] = 0; seen.times = 0; TYPE("vm start two"); is("it starts", said("started vm two"), 1);
    t_settle(hw, shell, disks, fours, sixes); is("its gate is open", t_gate(hw, shell, vm, 0), 2);
    for (u64 i = 0; i < 16384; i++) WORD(i, 0);
    for (u64 i = 0; i < sizeof bank / sizeof *bank; i++) WORD(bank[i][0], bank[i][1]);
    for (u64 i = 0; i < sizeof machine / sizeof *machine; i++) WORD(row + machine[i][0], machine[i][1]);
    t_area(disks, 0, 0, 0); some_talks(fours, sixes, vm); port = t_gate(hw, shell, vm, 2); lasts = 0;
    TYPE("net unplug two"); is("nobody knows whether it is kept", said("outcome unknown"), 1); is("and that is no success", t_job(shell, 6), 2);
    is("the gate is shut at once", t_gate(hw, shell, vm, 3), 0);
    is("the machine has the port that it had", t_gate(hw, shell, vm, 2), port);
    for (int i = 0; i < 3; i++) t_settle(hw, shell, disks, fours, sixes);
    is("nobody opens it while that is not known", t_gate(hw, shell, vm, 3), 0);
    is("and its connections are gone", whose(fours, sixes, 0, vm) + whose(fours, sixes, 1, vm), 0);
    t_area(disks, 0, 0, 0); t_settle(hw, shell, disks, fours, sixes);
    is("it is open again once the drive is known to have the old port", t_gate(hw, shell, vm, 0), 2);
    t_area(disks, 2, 0, 0); STEP("vm stop two"); is("it stops", said("stopped"), 1);

    put("an uplink without a card for it\n");
    t_area(disks, 0, 0, 0); STEP("net uplink lan access 10");
    is("the card is asked first", said("bridge requires a supported direct NIC"), 1); is("and that is no success", t_job(shell, 6), 2);
    t_area(disks, 0, 0, 0); lasts = 0;
    WORD(6220, 0x10c98086); is("one that was made for another card is in doubt", t_way(hw, layout, shell, disks, fours, sixes, 3), 4); WORD(6220, 0);

    put("a machine that the inventory does not let start\n");
    called = sees; shared_words[512 + 1] = 0; seen.times = 0;
    WORD(row + 6, 1); STEP("vm start two"); is("one that is suspended", said("not started: it is suspended"), 1); is("does not run", t_vm(shell, vm, 0), 1);
    STEP("net plug two lan"); is("nor is its port changed", said("not done: it is suspended, or only for branches"), 1); STEP("net unplug two"); is("nor its cable taken out", said("not done: it is suspended, or only for branches"), 1); 
    TYPE("vm list"); is("it is listed so", said("two: suspended"), 1); WORD(row + 6, 2); TYPE("vm list"); is("one for branches too", said("two: for branches only"), 1);
    WORD(row + 6, 0); TYPE("vm list"); is("and else it is stopped", said("two: stopped"), 1);
    WORD(12, 1); WORD(16, vm + 1); STEP("vm start two"); is("one that a change is about", said("an unfinished change is about it"), 1); is("does not run", t_vm(shell, vm, 0), 1);
    WORD(16, 0); WORD(19, vm + 1); STEP("vm start two"); is("one that a change makes", said("an unfinished change is about it"), 1); is("does not run", t_vm(shell, vm, 0), 1);
    is("no processor was called", seen.times, 0); WORD(12, 0); WORD(19, 0);
    STEP("vm start two"); is("and with none of that it starts", said("started vm two"), 1);
    t_area(disks, 2, 0, 0); TYPE("vm stop two"); some_talks(fours, sixes, vm);
    shared_words[512 + 1] = 0; seen.times = 0; TYPE("vm start two"); is("before the last one's connections were ended", seen.times > 0, 1); is("no gate is open", seen.stage, 0);
    t_settle(hw, shell, disks, fours, sixes); is("and then it is, without them", t_gate(hw, shell, vm, 0) == 2 && whose(fours, sixes, 0, vm) == 0, 1);
    STEP("vm stop two"); STEP("net unswitch lan"); is("the switch goes", t_job(shell, 6), 0);
    rv_files[1] = 0; cpu_count[0] = count; called = 0; shared_words[512 + 1] = at; lasts = 0;
}

/* Which inventories the shell takes: those of graphs.txt, which says itself which are good. */
#include "graphs.h"
static void judges(void *hw, void *shell, void *disks) {
    put("which inventories the shell takes\n");
    for (u64 i = 0; i < sizeof graphs / sizeof *graphs; i++) {
        u64 *to = (u64 *)(rv_buffer[0] + 133120), n = 0;
        for (u64 j = 0; graph_base[j][0]; j++, n++) { to[n * 2] = graph_base[j][0]; to[n * 2 + 1] = graph_base[j][1]; }
        for (u64 j = 0; graphs[i].words[j][0]; j++, n++) { to[n * 2] = graphs[i].words[j][0]; to[n * 2 + 1] = graphs[i].words[j][1]; }
        is(graphs[i].name, t_graph(hw, shell, disks, 133120, n), graphs[i].good);
    }
}

void script(void *hw, u64 *layout, void *turns, void *disks, void *shell, u64 *fours, u64 *sixes) {
    vm_ranges[VM * 2] = BASE; vm_ranges[VM * 2 + 1] = SIZE;
    rv_mac[0] = 0x020000000001ull; rv_sectors[VM] = 1000;
    disk(hw, layout, turns, disks);
    net(hw, layout, turns, SENT);
    net(hw, layout, turns, NET);
    meet(hw, layout, turns, disks, DISK);
    meet(hw, layout, turns, disks, SENT);
    meet(hw, layout, turns, disks, NET);
    lengths(hw, layout, turns);
    put("each touch of a ring's memory\n");
    is("is there any", touches > 100, 1); is("while a reset would not wait", unheld, 0); is("still held", *at(63), 0);
    selects(hw, layout, turns, disks);
    vm_ranges[VM * 2] = vm_ranges[VM * 2 + 1] = 0; *at(3) = 0;
    connections(hw, layout, shell, disks, fours, sixes);
    selects_typed(hw, layout, shell, disks, fours, sixes);
    identity(hw);
    owners(hw);
    places(); new_place(hw, layout); parking(hw, turns, disks);
    one_job(hw, layout, shell, disks, fours, sixes);
    job_holds(hw, layout, shell, disks, fours, sixes);
    unsettled(hw, layout, shell, disks, fours, sixes);
    placed(hw, layout, shell, disks, fours, sixes);
    histories(hw, layout, shell, disks, fours, sixes);
    forks(hw, layout, shell, disks, fours, sixes);
    starts(hw, layout, shell, disks, fours, sixes);
    keeps(hw, layout, shell, disks, fours, sixes);
    judges(hw, shell, disks);
    boots(hw, layout, shell, disks, fours, sixes);
}

/* A processor's block, as rv_entry makes it: its stack, whose top has the limit, and the runtime's record. It lies at a
 * multiple of its size. The result is its top. */
static u8 *block, *second;
static u64 new_block(u8 **to) {
    u8 *b = (u8 *)((sys(9, 0, 2 * RV_CPU_BLOCK, 3, 0x4022, -1, 0) + RV_CPU_BLOCK - 1) & ~(RV_CPU_BLOCK - 1ll));
    u64 top = (u64)b + RV_CPU_BLOCK - 8, *record = (u64 *)(b + CPU_DATA + 0x80);
    *(u64 *)top = (u64)b + CPU_STACK_LIMIT; record[1] = record[4] = top;
    *to = b;
    return top;
}
/* The second processor resets a device each time that the first has it do so, and ends with the program. */
static void resets(void) {
    for (;;) {
        while (!look(&go)) rest();
        __atomic_store_n(&go, 0, __ATOMIC_SEQ_CST);
        t_virtio_write(second, VM, gate_dev, 18, 0);
        __atomic_store_n(&over, 1, __ATOMIC_SEQ_CST);
    }
}
static void begin_second(void) {
    u64 *stack = (u64 *)(new_block(&second) - 16);
    stack[0] = (u64)resets;
    long r;                                         /* clone: one address space, and the same files and signals */
    asm volatile("syscall; test %%eax, %%eax; jnz 1f; pop %%rax; call *%%rax; 1:"
        : "=a"(r) : "a"(56l), "D"(0x50f00l), "S"(stack), "d"(0l) : "rcx", "r11", "memory");
    if (r < 0) { put("no second processor\n"); sys(231, 2, 0, 0, 0, 0, 0); }
}
static u64 layout[11];
/* A fault or a trap of the code: says where, for `objdump`. */
static void fault(int signal, void *info, u64 *context) {
    put("WRONG: signal "); number(signal); put(" at "); number(context[21]); put(", stack ");
    number(context[20]); put("\ncalled from:");
    u64 *sp = (u64 *)context[20];
    for (int i = 0, n = 0; i < 4000 && n < 12 && (u64)(sp + i) % RV_CPU_BLOCK; i++)
        if (sp[i] >= RV_BASE && sp[i] < RV_BASE + RV_IMAGE_MAX) { put(" "); number(sp[i]); n++; }
    put("\n"); sys(231, 3, 0, 0, 0, 0, 0);
}
void t_main(void) {
    u64 action[4] = {(u64)fault, 0x04000004, (u64)fault, 0};
    sys(13, 4, (long)action, 0, 8, 0, 0); sys(13, 11, (long)action, 0, 8, 0, 0); sys(13, 7, (long)action, 0, 8, 0, 0);
    if (sys(9, BASE, 0x40000000, 3, 0x4022 | 0x100000, -1, 0) != (long)BASE) { put("no memory at 4 GiB\n"); sys(231, 2, 0, 0, 0, 0, 0); }
    rv_buffer[0] = sys(9, 0, 0x800000, 3, 0x4022, -1, 0);
    area_memory[0] = sys(9, 0, RV_WORK, 3, 0x4022, -1, 0);
    layout[0] = RV_BASE; layout[1] = RV_IMAGE_MAX; layout[7] = 4; layout[8] = 5;
    for (void (**f)(void) = __init_array_start; f < __init_array_end; f++) (*f)();     /* the runtime's own */
    begin_second();
    t_run(block, layout);
    put(wrong ? "WRONG: " : "all as it should be: "); number(wrong ? wrong : checks); put(" checks\n");
    sys(231, wrong != 0, 0, 0, 0, 0, 0);
}
void t_begin(void) {
    u64 top = new_block(&block);
    asm volatile("mov %0, %%rsp; call t_main" : : "r"(top - 8));
}
asm(".globl t_start\nt_start: and $-16, %rsp\n call t_begin\n hlt");
