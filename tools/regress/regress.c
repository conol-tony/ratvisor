/* Runs ratvisor's compiled code (every crate, and the assembly layer's own primitives) as an ordinary Linux program, with a
 * machine's memory at 4 GiB, and does to it what no demo can do on purpose: a driver resets its ring just while ratvisor is at
 * a request of that ring. It also looks, at each touch of the ring's memory, whether ratvisor had said that it is there
 * (VM_HELD), which is what a reset waits for; and deletes a machine that has connections, by the shell's own command.
 *
 * What touches hardware is replaced (ld --wrap): the ports, MSRs and interrupts to other processors. */
#include "layout.h"
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef unsigned long long u64;

extern u64 shared_words[], vm_ranges[], rv_sectors[], rv_mac[], rv_buffer[], area_memory[];
extern void (*__init_array_start[])(void), (*__init_array_end[])(void);
void t_run(void *hw, u64 *layout);
u64 t_net_take(void *hw, u64 *layout, void *turns, u64 vm, u64 to);
u64 t_net_give(void *hw, u64 *layout, void *turns, u64 vm, u64 from, u64 len);
u64 t_disk_step(void *hw, u64 *layout, void *turns, void *disks, u64 answer);
u64 t_key(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes, u64 key);

void t_talk(void *fours, void *sixes, u64 i, u64 what);
u64 t_what(void *fours, void *sixes, u64 i, u8 six);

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
static void touch(u64 where) {
    if (where < 0x10000 || where >= 0x80000) return;
    touches++;
    if (*at(63) != 1) unheld++;
}
static void now(void) { if (due != ~0ull) { u64 ring = due; due = ~0ull; reset(ring); } }

u64 __real_hw_vm_ask16(void *, u64 *, u64, u64, u64);
u64 __wrap_hw_vm_ask16(void *h, u64 *l, u64 b, u64 s, u64 a) { touch(a); return __real_hw_vm_ask16(h, l, b, s, a); }
void __real_hw_vm_put16(void *, u64 *, u64, u64, u64, u64);
void __wrap_hw_vm_put16(void *h, u64 *l, u64 b, u64 s, u64 a, u64 v) { touch(a); __real_hw_vm_put16(h, l, b, s, a, v); }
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
void __wrap_hw_wrmsr(void *h, u32 i, u64 v) {}
void __wrap_hw_ipi(void *h, u64 to, u64 c) {}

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

static void net(void *hw, u64 *layout, void *turns, u64 ring) {
    for (int k = 0; k < 2; k++) {
        put(ring == SENT ? "the ring for frames sent" : "the ring for frames got"); put(k ? ", reset while one is copied\n" : ", not reset\n");
        fresh(ring); reset(ring); place(ring, OLD);
        u64 none = ring == SENT ? 0 : 64;
        #define STEP() (ring == SENT ? t_net_take(hw, layout, turns, VM, 0) : t_net_give(hw, layout, turns, VM, 0, 60))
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
/* Whether the shell has said this since the last time. */
static u64 said(const char *what) {
    u64 n = length(what), found = 0;
    for (u64 i = 0; i + n <= lasts && !found; i++) { u64 k = 0; while (k < n && last[i + k] == what[k]) k++; found = k == n; }
    lasts = 0;
    return found;
}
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

void script(void *hw, u64 *layout, void *turns, void *disks, void *shell, u64 *fours, u64 *sixes) {
    vm_ranges[VM * 2] = BASE; vm_ranges[VM * 2 + 1] = SIZE;
    rv_mac[0] = 0x020000000001ull; rv_sectors[VM] = 1000;
    disk(hw, layout, turns, disks);
    net(hw, layout, turns, SENT);
    net(hw, layout, turns, NET);
    put("each touch of a ring's memory\n");
    is("is there any", touches > 100, 1); is("while a reset would not wait", unheld, 0); is("still held", *at(63), 0);
    vm_ranges[VM * 2] = vm_ranges[VM * 2 + 1] = 0; *at(3) = 0;
    connections(hw, layout, shell, disks, fours, sixes);
}

/* A processor's block, as rv_entry makes it: its stack, whose top has the limit, and the runtime's record. */
static u8 *block;                                   /* it lies at a multiple of its size */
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
    t_run(block, layout);
    put(wrong ? "WRONG: " : "all as it should be: "); number(wrong ? wrong : checks); put(" checks\n");
    sys(231, wrong != 0, 0, 0, 0, 0, 0);
}
void t_begin(void) {
    block = (u8 *)((sys(9, 0, 2 * RV_CPU_BLOCK, 3, 0x4022, -1, 0) + RV_CPU_BLOCK - 1) & ~(RV_CPU_BLOCK - 1ll));
    u64 top = (u64)block + RV_CPU_BLOCK - 8, *record = (u64 *)(block + CPU_DATA + 0x80);
    *(u64 *)top = (u64)block + CPU_STACK_LIMIT; record[1] = record[4] = top;
    asm volatile("mov %0, %%rsp; call t_main" : : "r"(top - 8));
}
asm(".globl t_start\nt_start: and $-16, %rsp\n call t_begin\n hlt");
