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

extern u64 shared_words[], given_words[], vm_ranges[], rv_sectors[], rv_mac[], rv_buffer[], area_memory[], rv_files[], cpu_count[], taken_words[], rv_nvme[], rv_disk_at[];
extern void (*__init_array_start[])(void), (*__init_array_end[])(void);
void t_run(void *hw, u64 *layout);
u64 t_net_take(void *hw, u64 *layout, void *turns, u64 vm, u64 to);
u64 t_net_give(void *hw, u64 *layout, void *turns, u64 vm, u64 from, u64 len);
u64 t_net_take_wide(void *hw, u64 *layout, void *turns, u64 vm, u64 to);
u64 t_net_give_wide(void *hw, u64 *layout, void *turns, u64 vm, u64 from, u64 len);
u64 t_cpuid(void *hw, u64 *regs, u64 *config);
u64 t_firmware_cpuid(u32 leaf, u32 subleaf, u64 n);
u64 t_vm_cpuid(void *hw, u64 *regs, u64 *config, u64 vm);
u64 t_own(void *hw, u64 what, u64 vm, u64 status, u64 challenge, u64 *words) __asm__("t_owner");
#define t_owner(hw, what, vm, status, challenge) t_own(hw, what, vm, status, challenge, 0)
u64 t_new_place(void *hw, u64 *layout, u64 cpu, u64 slot, u64 word);
void __real_hw_word_put(void *hw, u64 index, u64 value);
static u64 writes, last_written;
void __wrap_hw_word_put(void *hw, u64 index, u64 value) { writes++; last_written = index; __real_hw_word_put(hw, index, value); }
u64 t_nic_profile(void *hw);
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
u64 t_drive(void *disks, u64 what, u64 drive);
void t_cd_set(void *hw, void *disks, u64 vm, u64 sectors);
u64 t_job(void *shell, u64 which);
void t_again(void *hw, u64 *layout, void *shell, void *disks);
u64 t_admit(void *shell, u64 kind, u64 source, u64 target, u64 all);
u64 t_report(void *shell, u64 generation, u64 what, u64 bytes);
u64 t_job_step(void *hw, u64 *config, u64 *layout, void *shell, void *disks, void *turns, u64 *fours, u64 *sixes);
static u64 step_config[128]; static void *step_turns;                 /* for the kinds that need a machine to stand still */
#define t_job_step(hw, layout, shell, disks, fours, sixes) t_job_step(hw, step_config, layout, shell, disks, step_turns, fours, sixes)
u64 t_hold(void *shell, u64 what, u64 vm);
void t_pending(void *shell, u8 yes);
u64 t_vm(void *shell, u64 vm, u64 which);
void t_vm_set(void *shell, u64 vm, u64 what);
void t_area(void *disks, u64 what, u64 at, u64 value);
void t_owner_set(void *shell, u64 vm, u64 owner);
void t_slot(void *shell, u64 slot);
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
#define CD 44ull
#define OLD 0x10000ull                              /* the ring before the reset */
#define NEW 0x20000ull                              /* and the one after it */
#define DATA 0x40000ull
static u8 *const mem = (u8 *)BASE;
static u64 *at(u64 word) { return word < 64 ? &shared_words[24576 + VM * 64 + word] : &shared_words[2048 + VM * 18 + word - 64]; }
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
    u64 dev = ring == DISK || ring == CD ? ring : NET;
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
 * on, 3 its reads and writes of memory, which go on, and 4 its reset, which does not end. `runs`: it was started, as a switch's card
 * is; `link`: it has a link. */
static struct { u32 takes, sends, control; u64 deaf; int runs, link; } card;
u64 __wrap_hw_nic_get(void *h, u64 at) {
    if (at == 0xc028) return card.takes;
    if (at == 0xe028) return card.sends;
    if (at == 0) return card.control;
    if (at == 8) return (card.deaf == 3 || !(card.control & 4) ? 1 << 19 : 0) | (card.link ? 2 : 0);
    if (at == 0x100) return card.runs ? 0x0400801a : 0;
    if (at == 0x400) return card.runs ? 2 : 0;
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
static u64 called_to;                               /* the APIC ID that was called last */
void __wrap_hw_ipi(void *h, u64 to, u64 c) { called_to = to; if (called) called(); }
static u64 vmcs[0x8000];
/* The first processor comes from the firmware when it is called, and only then says of what kind it is. */
static u64 other_kind;
static void comes_other(void) { shared_words[1536] = other_kind; shared_words[512] = 1; }
/* The VMCS that a record is tried with: how often one was begun, and whether the processor takes none. The tables' pages are the processor's own. */
static int begun, takes_none;
u64 __wrap_hw_vmclear(void *h, u64 region) { begun++; return takes_none; }
u64 __wrap_hw_vmptrld(void *h, u64 region) { return 0; }
void __wrap_hw_store_page(void *h, u64 page, u64 *entries) {}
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
            u64 r = STEP(); if (r == none && ring == SENT) r = STEP();   /* a frame for the machine is not lost over that */
            is("the next frame", r, did); is("ends in the ring that is, then", used(NEW), 1); is("whose", used_head(NEW, 0), 7);
        }
    }
}

/* The first frame for a machine whose driver just began its ring anew, and one for a ring that is not there yet. */
static void first_frame(void *hw, u64 *layout, void *turns) {
    for (int wide = 0; wide < 2; wide++) {
        #define FIRST() (wide ? t_net_give_wide : t_net_give)(hw, layout, turns, VM, 0, 60)
        put(wide ? "the first frame from a switch after a driver's reset\n" : "the first frame after a driver's reset\n");
        fresh(NET); reset(NET); *at(NET + 32) = 0; is("while there is no ring", FIRST(), 64);
        reset(NET); part(NEW, 7, DATA, 70, 2, 0); offer(NEW, 7); is("who gets it", FIRST(), VM);
        is("ends in the ring that is", used(NEW), 1); is("whose", used_head(NEW, 0), 7); is("ends in the ring that was", used(OLD), 0);
        part(NEW, 8, DATA, 70, 2, 0); offer(NEW, 8); is("the second", FIRST(), VM); is("its end is the second", used(NEW), 2);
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
/* A machine whose memory is a copy of another's. The frames that the other one had put in its ring to be sent, and that nobody had taken yet, are the other
 * one's: not one of them leaves here, and the first that the new one puts there itself does. A driver's reset of the ring ends that. `before` frames went before. */
void t_send_from_here(void *hw, u64 *layout, void *turns, u64 vm);
/* None of the new machine's processors runs yet, so there is no reset that would have to wait: these touches are not counted. */
static void late_unheld(void *hw, u64 *layout, void *turns) { int was = unheld; t_send_from_here(hw, layout, turns, VM); unheld = was; }
#define TAKE1() t_net_take(hw, layout, turns, VM, 0)
static void inherited(void *hw, u64 *layout, void *turns) {
    static const u64 waits[] = {0, 1, 5, 127};
    for (int wide = 0; wide < 2; wide++) for (int k = 0; k < 4; k++) for (int over = 0; over < 2; over++) {
        #define TAKE() (wide ? t_net_take_wide : t_net_take)(hw, layout, turns, VM, 0)
        const u64 before = over ? 65533 : 3;                      /* the second time the ring's count goes over its end meanwhile */
        put(wide ? "to a switch, " : "outside, "); number(waits[k]); put(" frames that another machine had still to send"); put(over ? ", and the count begins again\n" : "\n");
        fresh(SENT); reset(SENT); place(SENT, OLD); is("a ring that just began", TAKE(), 0);
        part(OLD, 0, DATA, 70, 0, 0); part(OLD, 1, DATA + 0x1000, 71, 0, 0); part(OLD, 2, DATA + 0x2000, 72, 0, 0);
        u64 sent = 0, others = 0;
        for (u64 i = 0; i < before; i++) { offer(OLD, 0); sent += TAKE() == 60; }
        is("what went before", sent, before);
        for (u64 i = 0; i < waits[k]; i++) offer(OLD, 1);
        late_unheld(hw, layout, turns);
        for (int i = 0; i < 140; i++) others += TAKE() != 0;
        is("frames of the other one that left", others, 0); is("the driver has them back", used(OLD), (before + waits[k]) % 65536);
        offer(OLD, 2); is("the first of its own leaves", TAKE(), 62); is("as that one", used_head(OLD, (before + waits[k]) % 128), 2);
        offer(OLD, 0); is("and the next", TAKE(), 60);
        #undef TAKE
    }
    put("the ring is begun anew with some of these left\n");
    fresh(SENT); reset(SENT); place(SENT, OLD); TAKE1();
    part(OLD, 1, DATA, 71, 0, 0); for (int i = 0; i < 5; i++) offer(OLD, 1);
    late_unheld(hw, layout, turns); TAKE1(); TAKE1();
    reset(SENT); part(NEW, 7, DATA + 0x1000, 72, 0, 0); offer(NEW, 7);
    u64 r = TAKE1(); if (!r) r = TAKE1();
    is("the first frame of the new ring leaves", r, 62); is("and nothing of the old one", used(NEW), 1);
}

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
    static u64 words[48]; const u64 last = ~0ull;
    is("no owner yet", t_owner(hw, 0, VM, 0, 0), 0);
    for (u64 i = 0; i < 48; i++) words[i] = 0x100 + i;
    for (u64 i = 1; i < 64; i++) *owner(VM, i) = ~0ull;
    writes = 0; is("not while a job has the place", t_own(hw, 1, VM, 0, 0, words), 0); is("nothing is written", writes, 0);
    *owner(VM, 49) = 0; writes = 0; is("the first", t_own(hw, 1, VM, 0, 0, words), 1); is("is there", t_owner(hw, 0, VM, 0, 0), 1);
    is("its number is written last", last_written == t_place(0, VM, 0), 1); is("and once, with each word once and the status twice", writes, 49);
    u64 wrong = 0; for (u64 i = 1; i < 48; i++) wrong += *owner(VM, i) != (i >= 3 && i <= 5 ? 0 : 0x100 + i);
    is("words that are not what was given, or that ask", wrong, 0);
    wrong = 0; for (u64 i = 48; i < 64; i++) wrong += *owner(VM, i) != (i == 49 ? 0 : last); is("words of the parking that were touched", wrong, 0);
    *owner(VM, 0) = 0xffffffffull; is("the next", t_own(hw, 1, VM, 0, 0, words), 0x100000000ull);
    *owner(other, 0) = last - 1; is("the last number", t_own(hw, 1, other, 0, 0, words), last); *owner(other, 2) = 7;
    writes = 0; is("after which there is none", t_own(hw, 1, other, 0, 0, words), 0); is("nor is anything written", writes, 0);
    is("nor begun again", *owner(other, 0) == last && *owner(other, 2) == 7, 1);
    for (u64 i = 0; i < 64; i++) *owner(other, i) = *owner(VM, i) = 0;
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
    is("nothing yet", t_owner(hw, 2, VM, 0, 0x1234567), 0);
    ANSWER(VM, 0x11234566, 0); ANSWER(VM, 0x10000000, 0); ANSWER(VM, 0x21234567, 0); ANSWER(VM, 0x01234567, 0); ANSWER(VM, 0x91234567, 0); ANSWER(other, 0x11234567, 0);
    is("still nothing", t_owner(hw, 2, VM, 0, 0x1234567), 0); is("nothing is kept of it", *owner(VM, 5), 0);
    ANSWER(VM, 0x11234567, 1); is("ready", t_owner(hw, 2, VM, 0, 0x1234567), 1); is("not another's", t_owner(hw, 2, other, 0, 0x1234567), 0);
    is("nor is it taken for another's", t_owner(hw, 4, other, VM, 0x1234567), 0); is("nor for one to another question", t_owner(hw, 2, VM, 0, 0x1234566), 0);
    t_owner(hw, 3, VM, 3, 0x7654321); is("the next question has no answer yet", t_owner(hw, 2, VM, 0, 0x7654321), 0);
    ANSWER(VM, 0x11234567, 0); ANSWER(VM, 0x17654321, 0); ANSWER(VM, 0x57654321, 0);
    *owner(VM, 5) = 0x21234567; is("a late answer to the one before", t_owner(hw, 2, VM, 0, 0x7654321), 0);
    for (u64 k = 2; k <= 4; k++) { ANSWER(VM, k * 0x10000000 + 0x7654321, 1); is("what became of it", t_owner(hw, 2, VM, 0, 0x7654321), k); }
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
extern u64 t_port(void *shell, u64 vm, u64 which);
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
    *given = order; is("nor one whose processor did not say that it has it", P(ASK, 5), 0); is("whose order stays", *given, order); is("and nothing is asked", mail[0], 0);
    *cpu = 512 + CPU; is("job 0 is none", P(ASK, 0), 0); is("the order is still there", *given, order);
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
/* The parts of a record, between the shell's processor, which is this program, and one that serves machines, which it is too: while the first waits
 * (`hw_wait`), the second has its turn, or is as slow as the test wants. What the assembly keeps for a place is in `kept`. */
u64 t_ap(void *hw, u64 *config, u64 *layout, void *ap, u64 cpu, u64 what, u64 a, u64 b);
u64 t_record(void *hw, u64 *layout, u64 what, u64 *p, u64 *r, u64 vm, u64 k, u64 job);
u64 t_fork_fill(void *hw, u64 *config, u64 *layout, void *turns, u64 *words, const u64 *pair, u64 job, u64 count, u64 at);
static int core_is = -1;
static u64 kept[16][525], me_is, waits, slow, only, *ap_config, *ap_layout; static void *ap_is;
u64 __real_hw_index(void *);
u64 __real_hw_cpus(void *);
u64 __wrap_hw_cpus(void *h) { return me_is && core_is < 0 ? 1 : __real_hw_cpus(h); }
u64 __wrap_hw_index(void *h) { return me_is ? me_is : __real_hw_index(h); }
/* CPUID as a hybrid processor has it, where `core_is` says which of its processors asks: the numbers are those of an i5-13420H, whose first
 * eight are two for each of four P cores, and the last four are E cores. */
static const u32 rows[12] = {0, 0, 1, 1, 2, 2, 3, 3, 5, 5, 5, 5};
void __real_hw_cpuid(void *, u32, u32, u32 *);
void __wrap_hw_cpuid(void *h, u32 leaf, u32 subleaf, u32 *out) {
    __real_hw_cpuid(h, leaf, subleaf, out);
    if (core_is < 0) return;
    int e = core_is >= 8;
    if (leaf == 6) { out[0] = 0xdf8ff7; out[1] = 2; out[2] = 0x409; out[3] = rows[core_is] << 16 | 3; }
    if (leaf == 4 && subleaf == 0) { out[0] = 0x7c004121; out[1] = e ? 0x01c0003f : 0x02c0003f; out[2] = 0x3f; out[3] = 0; }
    if (leaf == 0x80000006) { out[0] = out[1] = out[3] = 0; out[2] = e ? 0x08008040 : 0x05007040; }
}
void __real_hw_wait(void *, u64);
#define AP(what, a, b) t_ap(hw, ap_config, ap_layout, ap_is, 0, what, a, b)
void __wrap_hw_wait(void *hw, u64 n) {
    if (!ap_is) { __real_hw_wait(hw, n); return; }
    if (++waits > slow && AP(4, 0, 0)) AP(only ? 8 : 0, 0, 0);          /* with `only`, whatever its orders are by now */
}
void __real_hw_fresh(void *);
void __wrap_hw_fresh(void *h) { if (!ap_is) __real_hw_fresh(h); }
void __real_hw_slot_save(void *, u64);
void __wrap_hw_slot_save(void *h, u64 slot) { if (ap_is) for (int i = 0; i < 525; i++) kept[slot][i] = 0; else __real_hw_slot_save(h, slot); }
void __real_hw_slot_out(void *, u64, u64 *);
void __wrap_hw_slot_out(void *h, u64 slot, u64 *w) { if (ap_is) for (int i = 0; i < 525; i++) w[i] = kept[slot][i]; else __real_hw_slot_out(h, slot, w); }
void __real_hw_slot_in(void *, u64 *, u64, u64, u64 *);
void __wrap_hw_slot_in(void *h, u64 *c, u64 slot, u64 on, u64 *w) { if (ap_is) for (int i = 0; i < 525; i++) kept[slot][i] = w[i]; else __real_hw_slot_in(h, c, slot, on, w); }
static void kinds(void *hw);
void calls(void *hw, u64 *layout, void *ap, void *turns, void *disks) {
    enum { ASK, IS, CUT, GO, GOES, FIRST = 3, SECOND = 4, OUT = 0, IN = 1, STOP = 2, ROOM = 3, WHEN = 4, NEVER = 1ull << 40 };
    static u64 config[128], p[512], other_p[512], r[1024], again[1024]; const u64 vm = 9, other = 10;
    u64 *own = &shared_words[24576 + vm * 64], *mail = &shared_words[t_place(2, 0, 0)], *mail1 = &shared_words[t_place(2, 1, 0)], *cpus = &shared_words[45568 + vm * 512];
    u64 order[2] = { 1 + vm + 512 * 256 * 1ull, 1 + vm + 256 * (1 + 512ull) }, bad;
    order[0] = 1 + vm + 256 * (0 + 256 * 2ull); order[1] = 1 + vm + 256 * (1 + 256 * 2ull);
    #define R(what, k, job) t_record(hw, layout, what, p, r, vm, k, job)
    #define PK(what, job) t_park(hw, turns, disks, what, vm, job)
    #define WORD(slot, word) AP(1, (slot) * 32 + (word), 0)
    #define SET(slot, word, v) AP(2, (slot) * 32 + (word), v)
    #define NOTHING(what, m) do { bad = 0; for (int i = 16; i < 256; i++) bad += (m)[i] != 0; is(what, bad, 0); } while (0)
    put("a processor's record goes out and in by parts\n");
    config[15] = 0x207; config[16] = 46; config[17] = 48; ap_config = config; ap_layout = layout; ap_is = ap; me_is = 5; slow = 0; shared_words[512] = 1;
    unsigned a, b, c, d; __asm__ volatile("cpuid" : "=a"(a), "=b"(b), "=c"(c), "=d"(d) : "a"(7), "c"(0));
    u64 ones = 0xfffe07f0 + (c >> 24 & 1 ? 0 : 0x800) + (b >> 11 & 1 ? 0 : 0x10000);
    /* Two virtual processors that wait for a SIPI, each with something that is its own: what `began` puts in the first place of this processor. */
    #define BEGAN(job) do { \
        for (int k = 0; k < 2; k++) { u64 s = FIRST + k; \
            for (int i = 0; i < 32; i++) SET(s, i, 0); \
            for (int i = 6; i < 12; i++) SET(s, i, 0x10000); \
            SET(s, 0, order[k]); SET(s, 5, (1ull << 62) + k); SET(s, 13, 0x20 + k); SET(s, 14, 0xff); taken_words[s] = given_words[s] = order[k]; cpus[k * 8 + 6] = 512; \
            for (int i = 0; i < 525; i++) kept[s][i] = 0; \
            kept[s][0] = 0x1111 * (k + 1); kept[s][5] = ones; kept[s][13 + 3] = 0xffff00001f80ull; kept[s][13 + 40] = 0x5ec7e7 + k; } \
        own[2] = 2; own[3] = 1; is("it is asked", PK(ASK, job), 1); AP(0, 0, 0); is("and stands still", PK(IS, job), 1); is("the cut", PK(CUT, job), 1); } while (0)
    for (int i = 0; i < 512; i++) other_p[i] = p[i] = AP(5, i, 0);
    AP(10, 0, 0);                                                     /* it says of what kind it is */
    BEGAN(5);
    cpus[8] = 0; cpus[9] = 1ull << 7;                                 /* an interrupt that was posted just before the cut */
    is("no part comes before the profile", (mail1[9] = 1, mail1[7]++, mail[14] = 1 + 65536, AP(0, 0, 0), mail1[10]), 2); is("which is answered", mail1[8], mail1[7]);
    is("the second one", R(OUT, 1, 5), 1); is("its number", r[0], 1); is("it waits", r[1], 1); is("its deadline", r[71], (1ull << 62) + 1); is("its CR2", r[88], 0x2222);
    is("what was posted is in it", r[85], 1ull << 7); is("and is not there any more", cpus[9], 0);
    is("what another program left in its registers is not", r[512 + 40], 0); is("nor the mask beside MXCSR", r[512 + 3], 0x1f80);
    NOTHING("nothing is left in the mailbox", mail1); is("nor on the stage", AP(3, 0, 0), 0);
    is("the first, which nobody could start, is refused", R(OUT, 0, 5), 0); NOTHING("and nothing of it was shown", mail); is("nor is it on the stage", AP(3, 0, 0), 0);
    u64 word = p[3]; p[3] ^= 1ull << 20; is("by another profile, of one bit", R(OUT, 1, 5), 0); p[3] = word; is("nothing is staged", AP(3, 0, 0), 0);
    AP(9, SECOND, 0x80000b0e); is("in the middle of a page fault", R(OUT, 1, 5), 0); is("which it says", WORD(SECOND, 26), 0x80000b0e);
    AP(9, SECOND, 0x800000ec); is("in the middle of an interrupt, which waits again", R(OUT, 1, 5), 1);
    SET(SECOND, 24, 4); is("one that is parked for another job", R(OUT, 1, 5), 0); SET(SECOND, 24, 0); is("one that is not parked", R(OUT, 1, 5), 0); SET(SECOND, 24, 5);
    SET(SECOND, 25, order[0]); is("another one's place", R(OUT, 1, 5), 0); SET(SECOND, 25, order[1]);
    taken_words[SECOND] = 7; is("a place that holds a machine", R(OUT, 1, 5), 0); taken_words[SECOND] = 0;
    is("it is still there", R(OUT, 1, 5), 1);
    put("a processor that is late, or silent\n");
    slow = NEVER; cpus[9] = 1ull << 9; is("it does not come", R(OUT, 1, 5), 0); u64 call = mail1[7]; is("the call stays", mail1[7] - mail1[8], 1);
    waits = 0; is("no other call is made, of nobody", R(OUT, 0, 5), 0); is("nor waited for", waits, 0); is("the call is the same", mail[14] == 1 + 65536 && mail1[7] == call, 1);
    PK(GO, 5); is("nor does the machine go on", given_words[FIRST] || given_words[SECOND], 0);
    is("nor does it stop", R(STOP, 0, 0), 0); is("it stays closed", shared_words[t_place(0, vm, 49)], 5); is("and counts as running", own[3], 1); is("no part is ordered any more", mail1[1], 4);
    shared_words[24576 + other * 64 + 2] = 1; shared_words[24576 + other * 64 + 3] = 1; given_words[8] = 1 + other + 65536; shared_words[45568 + other * 512 + 6] = 512;
    is("nor does another job begin", t_park(hw, turns, disks, ASK, other, 6), 0); is("or a machine come", t_record(hw, layout, ROOM, p, r, 11, 0, 6), 3); given_words[8] = 0;
    AP(0, 0, 0); is("the late answer says no", mail1[10], 2); is("and is to that call", mail1[8], call); is("it took nothing that was posted", cpus[9], 1ull << 9); bad = 0; for (int i = 0; i < 240; i++) bad += mail1[16 + i] != p[i]; is("and there is only the profile", bad, 0);
    is("what it keeps is still there", kept[SECOND][0], 0x2222); is("the job is not forgotten yet", t_park(hw, turns, disks, ASK, other, 6), 0);
    slow = 0; is("now it stops", R(STOP, 0, 0), 1); is("the place has nothing of the job", WORD(FIRST, 24) || WORD(SECOND, 24) || WORD(SECOND, 25) || WORD(SECOND, 5), 0);
    bad = 0; for (int s = FIRST; s <= SECOND; s++) for (int i = 0; i < 525; i++) bad += kept[s][i] != 0; is("nor of its registers", bad, 0);
    bad = 0; for (int i = 0; i < 256; i++) bad += i != 7 && i != 8 && (mail[i] || mail1[i]); is("nor the mailboxes", bad, 0); is("the place is open", shared_words[t_place(0, vm, 49)], 0);
    given_words[8] = 1 + other + 65536; is("another job begins", t_park(hw, turns, disks, ASK, other, 6), 1);
    given_words[8] = 0; for (int i = 0; i < 256; i++) if (i != 7 && i != 8) mail[i] = 0;
    for (int i = 0; i < 64; i++) shared_words[24576 + other * 64 + i] = shared_words[t_place(0, other, i)] = 0; shared_words[45568 + other * 512 + 6] = 0;
    put("a last part that comes after its job\n");
    /* Everything but the answer to the last part of an import: the processor is stuck in it, and the job is given up. */
    BEGAN(7); is("out", R(OUT, 1, 7), 1);
    /* Only the last one is asked, so that nobody after it finds its call still open. */
    mail[2] = 0; slow = NEVER; is("a job is not over while its processor is silent", R(STOP, 0, 0), 0); mail[2] = vm + 1; is("and stays closed", shared_words[t_place(0, vm, 49)], 7);
    slow = 0; AP(0, 0, 0); SET(SECOND, 24, 4); kept[SECOND][0] = 0x2222; is("gone", R(STOP, 0, 0), 1);
    is("but not what is parked for another job", WORD(SECOND, 24), 4); is("nor its registers", kept[SECOND][0], 0x2222);
    for (int i = 0; i < 32; i++) SET(SECOND, i, 0);
    for (int i = 0; i < 525; i++) kept[SECOND][i] = 0;
    shared_words[t_place(0, vm, 48)] = 77;
    for (int i = 0; i < 18; i++) shared_words[2048 + vm * 18 + i] = 0x1234;
    is("room", R(ROOM, 0, 8), 0); for (int i = 0; i < 18; i++) is("nothing of a CD drive that was in this place", shared_words[2048 + vm * 18 + i], 0);
    is("no clock of the one before", shared_words[t_place(0, vm, 48)], 0); u64 slot = mail1[6] - 1;
    u64 seen = mail1[7]; slow = NEVER;
    is("no part of it is taken", R(IN, 1, 8), 0); is("the call", mail1[7], seen + 1); is("it does not stop", R(STOP, 0, 0), 0);
    is("nor does the next job begin", R(ROOM, 0, 9), 3); AP(0, 0, 0); is("the part is refused", mail1[10], 2); is("nobody is parked", WORD(slot, 24), 0); is("nothing is staged", AP(3, 0, 0), 0);
    slow = 0; is("it stops", R(STOP, 0, 0), 1);
    put("and in\n");
    is("room for the next job", R(ROOM, 0, 9), 0); slot = mail1[6] - 1; u64 slot0 = mail[6] - 1;
    is("the places are apart", slot != slot0, 1);
    for (int i = 0; i < 1024; i++) again[i] = r[i];
    only = 1; SET(slot, 0, 3); is("not where a machine is", R(IN, 1, 9), 0); SET(slot, 0, 0); given_words[slot] = 3; is("nor where one is to be", R(IN, 1, 9), 0); given_words[slot] = 0;
    SET(slot, 24, 4); is("nor where one is parked", R(IN, 1, 9), 0); SET(slot, 24, 0);
    only = 0; p[3] ^= 1; is("nor by another profile", R(IN, 1, 9), 0); p[3] ^= 1; is("nor for another job", R(IN, 1, 8), 0);
    r[93] = ones | 1ull << 12; is("a DR6 that this processor would change", R(IN, 1, 9), 0); r[93] = again[93]; is("nothing was put in", WORD(slot, 24) || kept[slot][0], 0);
    is("it goes in", R(IN, 1, 9), 1); is("for the job", WORD(slot, 24), 9); is("as that one", WORD(slot, 25), order[1]); is("a second time it does not", R(IN, 1, 9), 0);
    is("nothing is staged", AP(3, 0, 0), 0); NOTHING("nor in the mailbox", mail1);
    is("not all are there", PK(IS, 9), 0); mail[4] = 9; mail[5] = 1; is("now they are", PK(IS, 9), 1);
    /* What the place has now is the record, word for word: its own words by where they are in the record, and what the assembly keeps. */
    bad = WORD(slot, 1) || WORD(slot, 2) || WORD(slot, 3) || WORD(slot, 4) || WORD(slot, 26);
    for (int i = 71; i < 78; i++) bad += WORD(slot, i - 66) != again[i];
    bad += WORD(slot, 13) != again[78]; bad += WORD(slot, 14) != again[79];
    for (int i = 80; i < 88; i++) bad += WORD(slot, i - 64) != again[i];
    for (int i = 0; i < 16; i++) bad += AP(6, slot, i) != again[2 + i];
    for (int i = 0; i < 51; i++) bad += AP(7, slot, i) != again[18 + i];
    for (int i = 0; i < 525; i++) bad += kept[slot][i] != again[i < 13 ? i + 88 : i + 499];
    is("words that are not the record's", bad, 0);
    PK(GO, 9); is("without a cut it does not go on", given_words[slot], 0); R(WHEN, 123456, 8); PK(GO, 9); is("nor by another job's", given_words[slot], 0);
    R(WHEN, 123456, 9); mail[4] = 9; mail[5] = 1; PK(GO, 9); is("then it does", given_words[slot], order[1]); cpus[14] = 0; AP(0, 0, 0);
    is("the processor has it", WORD(slot, 0), order[1]); is("and says so", mail1[5], 4); is("to all", cpus[14], 512);
    is("its counter is the one of the cut", WORD(slot, 12), shared_words[t_place(0, vm, 48)]);
    given_words[slot0] = given_words[slot] = taken_words[slot0] = taken_words[slot] = 0; for (int i = 0; i < 32; i++) { SET(slot, i, 0); SET(slot0, i, 0); }
    is("it stops", R(STOP, 0, 0), 1); is("nothing is asked any more", mail[1] || mail1[1] || mail1[0], 0);
    for (int i = 0; i < 64; i++) own[i] = shared_words[t_place(0, vm, i)] = 0; for (int i = 0; i < 512; i++) cpus[i] = 0;
    for (int i = 0; i < 256; i++) mail[i] = mail1[i] = 0; shared_words[0] = shared_words[512] = 0; vm_ranges[vm * 2] = vm_ranges[vm * 2 + 1] = 0;
    for (int k = 0; k < 2; k++) for (int i = 0; i < 32; i++) SET(FIRST + k, i, 0);

    put("a copy has its room before the machine stands still\n");
    u64 *own2 = &shared_words[24576 + other * 64], *cpus2 = &shared_words[45568 + other * 512], *held = &shared_words[t_place(1, 0, 11)], kind = shared_words[1536];
    #define R2(what, k, job) t_record(hw, layout, what, p, r, other, k, job)
    enum { ONLY_ROOM = 5, WAIT = 6, ASIDE = 7 };
    is("the processor said of what kind it is", kind != 0, 1);
    shared_words[512] = 1;                                            /* and that it is here */
    shared_words[1536] = kind + 1; is("places on another kind are none", R2(ONLY_ROOM, 2, 5), 5); is("which stop ends", R2(STOP, 0, 0), 1); is("nothing is held", held[0] || held[1] || held[5], 0);
    shared_words[512] = shared_words[1536] = 0; other_kind = kind + 1; called = comes_other; is("nor on one that comes from the firmware and is of another", R2(ONLY_ROOM, 1, 5), 5); called = 0; is("it came", shared_words[512] == 1 && shared_words[1536] == kind + 1, 1); is("stopped too", R2(STOP, 0, 0), 1);
    shared_words[1536] = kind; for (int i = 0; i < 15; i++) given_words[i] = 77; is("one place is too few", R2(ONLY_ROOM, 2, 5), 2); is("stopped", R2(STOP, 0, 0), 1); for (int i = 0; i < 16; i++) given_words[i] = 0;
    for (int k = 0; k < 2; k++) given_words[FIRST + k] = order[k];
    is("room", R2(ONLY_ROOM, 2, 5), 0); is("for this job", held[0], 5); is("for this one", held[1], other + 1); is("it is closed", shared_words[t_place(0, other, 49)], 5);
    u64 at0 = held[5] % 65536 - 1, at1 = held[5] / 65536 % 65536 - 1; is("the places are apart, and nobody's", at0 != at1 && at0 < 16 && at1 < 16 && !given_words[at0] && !given_words[at1], 1);
    is("no mailbox has a word of it", mail[0] || mail1[0], 0); is("nothing else has room", t_record(hw, layout, ONLY_ROOM, p, r, 11, 1, 6), 3); given_words[FIRST] = given_words[SECOND] = 0;
    BEGAN(5); is("no other job parks", t_park(hw, turns, disks, ASK, other, 6), 0);
    is("nobody waits for a record while its mailbox is the machine's", R2(WAIT, 1, 5), 0); is("whose job it is", mail1[0] == 5 && mail1[2] == vm + 1 && mail1[1] == 1, 1);
    is("not before the cut's job", R(ASIDE, 1, 6), 0); is("nor another machine's", R2(ASIDE, 1, 5), 0);
    is("out", R(OUT, 1, 5), 1); for (int i = 0; i < 1024; i++) again[i] = r[i];
    is("and the same again", R(OUT, 1, 5), 1); bad = 0; for (int i = 0; i < 1024; i++) bad += r[i] != again[i]; is("words that differ", bad, 0);
    slow = NEVER; is("one that is silent", R(OUT, 1, 5), 0); is("is not set aside", R(ASIDE, 1, 5), 0); is("nor is a place told to wait", R2(WAIT, 1, 5), 0); { u64 was = mail[0]; mail[0] = 0; is("not even in a mailbox that is free", R2(WAIT, 0, 5), 0); mail[0] = was; } slow = 0; AP(0, 0, 0);
    is("set aside", R(ASIDE, 1, 5), 1); is("where it is parked", held[21] / 65536 % 65536, SECOND + 1); is("whose", held[3], vm + 1); is("once", R(ASIDE, 1, 5), 0);
    is("its mailbox is the copy's", R2(WAIT, 1, 5), 1);
    for (int i = 0; i < 1024; i++) r[i] = again[i];                   /* as it was given before the silence */
    begun = 0; takes_none = 1; is("one that no VMCS can be built of here is refused", R2(IN, 1, 5), 0); is("it was tried", begun, 1); takes_none = 0;
    is("nothing of it stays", WORD(at1, 24) || WORD(at1, 0) || kept[at1][0], 0); is("the machine is where it was", WORD(SECOND, 24) == 5 && kept[SECOND][0] == 0x2222, 1);
    begun = 0; is("in", R2(IN, 1, 5), 1); is("built before that was said", begun, 1); is("parked where it was held", WORD(at1, 24), 5); is("the machine still is", WORD(SECOND, 24), 5);
    PK(GO, 5); is("which does not go on before the copy", given_words[SECOND], 0);
    R2(WHEN, t_park(hw, turns, disks, 6, vm, 0), 5); t_park(hw, turns, disks, GO, other, 5); is("nor the copy without all of its processors", given_words[at1], 0);
    /* What happens when it is given up here: the copy first, and then the machine goes on from where it is noted. */
    is("the copy is stopped", R2(STOP, 0, 0), 1); is("its place is scrubbed", WORD(at1, 24) || kept[at1][0], 0); is("nothing is held", held[0] || held[1] || held[5], 0); is("the machine is still noted", held[3], vm + 1);
    is("nobody else has room", t_record(hw, layout, ONLY_ROOM, p, r, 11, 1, 6), 3);
    PK(GO, 5); is("both go on where they were", given_words[FIRST] == order[0] && given_words[SECOND] == order[1], 1); AP(0, 0, 0); is("which they say", PK(GOES, 5), 1);
    is("with what they had", kept[SECOND][0], 0x2222); is("nothing is noted", held[2] || held[3] || held[21], 0);
    is("the first has the clock that the other has", WORD(FIRST, 12) == WORD(SECOND, 12) && WORD(FIRST, 12) == shared_words[t_place(0, vm, 48)], 1);
    /* A later job in the same boot, as a second restore is: the mailboxes still say with what the machine went on. */
    is("the mailboxes are as it left them", mail[0] == 5 && mail1[0] == 5 && mail[5] == 4 && mail1[5] == 4, 1);
    is("room for the same job once more", R2(ONLY_ROOM, 2, 5), 0); is("but none of the mailboxes that it had", R2(WAIT, 0, 5) || R2(WAIT, 1, 5), 0); is("stopped", R2(STOP, 0, 0), 1);
    is("room for a later job", R2(ONLY_ROOM, 2, 6), 0); mail1[5] = 1; is("one in which somebody still waits is not taken", R2(WAIT, 1, 6) || mail1[0] != 5 || mail1[5] != 1, 0);
    mail1[5] = 4; mail1[4] = 0; is("nor one that did not say that it went on", R2(WAIT, 1, 6) || mail1[0] != 5 || mail1[5] != 4, 0); mail1[4] = 5;
    mail1[20] = 77; mail1[9] = 3; is("a mailbox that a machine went on with is nobody's", R2(WAIT, 0, 6) && R2(WAIT, 1, 6), 1);
    is("it is the later job's", mail1[0] == 6 && mail1[1] == 2 && mail1[2] == other + 1 && mail1[4] == 0, 1); is("and has nothing of the one before", mail1[20] || mail1[9], 0);
    is("nobody takes it from that one", R2(WAIT, 1, 6), 0); is("nor another job", t_record(hw, layout, WAIT, p, r, other, 1, 7), 0);
    is("the later one stops", R2(STOP, 0, 0), 1); is("nothing is held", held[0] || held[1] || held[5], 0);
    for (int k = 0; k < 2; k++) taken_words[FIRST + k] = given_words[FIRST + k] = 0;
    is("it stops", R(STOP, 0, 0), 1); for (int k = 0; k < 2; k++) for (int i = 0; i < 32; i++) SET(FIRST + k, i, 0);

    put("a processor of a copy is counted only when it was handed over\n");
    static u64 words[16384]; const u64 pair[2] = { vm, other };
    #define FILL(at, job) t_fork_fill(hw, ap_config, layout, turns, words, pair, job, 2, at)
    #define CAME(what, at) ((what) + 256 * (at))
    enum { ALL = 0, MORE = 1, BETWEEN = 4 };
    is("the last one, with no mailbox of the job", FILL(2, 77), CAME(BETWEEN, 2)); is("nor is the first counted", FILL(1, 77), CAME(BETWEEN, 1));
    for (int k = 0; k < 2; k++) given_words[FIRST + k] = order[k]; is("room", R2(ONLY_ROOM, 2, 8), 0); BEGAN(8); cpus[8] = 0;
    is("for another job", FILL(2, 9), CAME(BETWEEN, 2)); is("the first, which nobody could start", FILL(1, 8), CAME(BETWEEN, 1));
    slow = NEVER; is("one that is silent", FILL(2, 8), CAME(BETWEEN, 2)); slow = 0; AP(0, 0, 0);
    begun = 0; takes_none = 1; is("one that went out, and that no VMCS can be built of here", FILL(2, 8), CAME(BETWEEN, 2)); is("it was tried", begun, 1); takes_none = 0;
    is("nor when it is tried again", FILL(2, 8), CAME(BETWEEN, 2));
    is("the copy is stopped", R2(STOP, 0, 0), 1); is("and the machine", R(STOP, 0, 0), 1); for (int k = 0; k < 2; k++) for (int i = 0; i < 32; i++) SET(FIRST + k, i, 0);
    for (int k = 0; k < 2; k++) given_words[FIRST + k] = order[k]; is("room", R2(ONLY_ROOM, 2, 9), 0); BEGAN(9); cpus[8] = 0; at1 = held[5] / 65536 % 65536 - 1;
    is("one that went out and in is counted", FILL(2, 9), CAME(MORE, 3)); is("it is parked in its place", WORD(at1, 24), 9); is("its record is there", words[4096] == 1 && words[4096 + 88] == 0x2222, 1);
    is("a second time it is not", FILL(2, 9), CAME(BETWEEN, 2)); is("and with all of them it is over", FILL(3, 9), CAME(ALL, 3));
    is("the copy is stopped", R2(STOP, 0, 0), 1); is("and the machine", R(STOP, 0, 0), 1); for (int k = 0; k < 2; k++) for (int i = 0; i < 32; i++) SET(FIRST + k, i, 0);

    put("a machine that is stopped while it is noted\n");
    for (int k = 0; k < 2; k++) given_words[FIRST + k] = order[k]; is("room", R2(ONLY_ROOM, 2, 7), 0); BEGAN(7); cpus[8] = 0;
    is("out", R(OUT, 1, 7), 1); is("aside", R(ASIDE, 1, 7), 1); is("its mailbox is the copy's", R2(WAIT, 1, 7), 1);
    is("it does not stop while another has its mailbox", R(STOP, 0, 0), 0); is("and is closed", shared_words[t_place(0, vm, 49)], 7); is("with what it kept", WORD(SECOND, 24), 7);
    is("the copy goes", R2(STOP, 0, 0), 1); PK(GO, 7); is("but the machine, whose power went, does not go on", given_words[FIRST] || given_words[SECOND], 0);
    is("and the machine", R(STOP, 0, 0), 1); is("the place is scrubbed", WORD(SECOND, 24) || kept[SECOND][0], 0); is("nothing is noted", held[2] || held[3] || held[21], 0);
    PK(GO, 7); is("it never goes on", given_words[FIRST] || given_words[SECOND], 0);
    for (int k = 0; k < 2; k++) for (int i = 0; i < 32; i++) SET(FIRST + k, i, 0);
    for (int i = 0; i < 64; i++) own[i] = own2[i] = shared_words[t_place(0, vm, i)] = shared_words[t_place(0, other, i)] = 0; for (int i = 0; i < 512; i++) cpus[i] = cpus2[i] = 0;
    for (int i = 0; i < 256; i++) mail[i] = mail1[i] = 0; shared_words[0] = shared_words[512] = shared_words[1536] = 0; vm_ranges[vm * 2] = vm_ranges[vm * 2 + 1] = vm_ranges[other * 2] = vm_ranges[other * 2 + 1] = 0;
    ap_is = 0; me_is = 0;
    kinds(hw);
}
/* Which processors a machine is given to where they are of two kinds: `t_kinds` starts one (0), stops it (1), has a processor say of what kind it is (2),
 * and says whether all that have the machine are of the kind of the one that asks (3), and word `b` of what that one offers (4). */
u64 t_kinds(void *hw, u64 *config, u64 *layout, u64 what, u64 a, u64 b);
static u64 called_were; static int silent = -1; static void *kinds_hw;
static void comes_out(void) {
    u64 cpu = called_to - 0x100; int was = core_is;
    if (cpu >= 12 || (int)cpu == silent || shared_words[512 + cpu]) return;
    called_were |= 1ull << cpu; core_is = cpu; t_kinds(kinds_hw, ap_config, ap_layout, 2, cpu, 0); core_is = was; shared_words[512 + cpu] = 1;
}
/* The processors that have machine `vm`, a bit for each; and how many virtual ones it has on the P cores. */
static u64 has_it(u64 vm, u64 *on_p) {
    u64 on = 0; *on_p = 0;
    for (u64 i = 0; i < 12 * 16; i++) if (given_words[i] && (given_words[i] - 1) % 256 == vm) { on |= 1ull << i / 16; *on_p += i / 16 < 8; }
    return on;
}
static void kinds(void *hw) {
    static u64 words[121224], given[12 * 16], ranges[128]; u64 count = cpu_count[0], file = rv_files[1], on_p, bad;
    for (u64 i = 0; i < 121224; i++) words[i] = shared_words[i];
    for (u64 i = 0; i < 12 * 16; i++) { given[i] = given_words[i]; given_words[i] = 0; }
    for (u64 i = 0; i < 128; i++) ranges[i] = vm_ranges[i];
    #define K(what, a, b) t_kinds(hw, ap_config, ap_layout, what, a, b)
    #define ANEW(me) do { for (int i = 0; i < 12; i++) { shared_words[i] = shared_words[512 + i] = shared_words[1536 + i] = 0; shared_words[1024 + i] = 0x100 + i; } \
        called_were = 0; core_is = me; me_is = me; shared_words[512 + me] = 1; K(2, me, 0); } while (0)
    put("processors of two kinds\n");
    kinds_hw = hw; called = comes_out; cpu_count[0] = 12; rv_files[1] = 4096;
    /* What a processor offers is the same for all of a kind, though each core has its own row in leaf 6. */
    static u64 first[512]; core_is = 0; for (int i = 0; i < 512; i++) first[i] = K(4, 0, i);
    is("leaf 6 of the first, as it always was", first[72 + 36] == 6 && first[72 + 37] == (0xdf8ff7ull & ~0x880000ull | 2ull << 32) && first[72 + 38] == (0x409 | 3ull << 32), 1);
    for (core_is = 1; core_is < 12; core_is++) { bad = 0; for (int i = 0; i < 512; i++) bad += K(4, 0, i) != first[i]; is(core_is < 8 ? "words that another P core offers otherwise" : "words that an E core does", bad, core_is < 8 ? 0 : 2); }
    ANEW(0); for (int i = 1; i < 12; i++) { core_is = i; K(2, i, 0); } core_is = 0;
    bad = 0; for (int i = 0; i < 12; i++) bad += (shared_words[1536 + i] == shared_words[1536]) != (i < 8); is("processors that say another kind than theirs", bad, 0);
    ANEW(0);
    is("a machine of 4 starts", K(0, 20, 4), 0); is("on four P cores' processors", has_it(20, &on_p), 0x1e); is("nobody else was called", called_were, 0x1e); is("it can be cloned", K(3, 20, 0), 1);
    is("another starts", K(0, 21, 4), 0); is("on those that are left, and one more on the first, but on no E core", has_it(21, &on_p), 0xe2); is("each has said of what kind it is", called_were, 0xffe); is("it can be cloned", K(3, 21, 0), 1);
    is("one of 64", K(0, 22, 64), 0); has_it(22, &on_p); is("is on P cores", on_p, 64); is("it can be cloned", K(3, 22, 0), 1);
    is("one of 39", K(0, 23, 39), 0); has_it(23, &on_p); is("is, too", on_p, 39); is("it can be cloned", K(3, 23, 0), 1);
    is("one of 3, with one place left there", K(0, 24, 3), 0); is("has that and two on E cores", (has_it(24, &on_p) & 0xf00) == 0x300 && on_p == 1, 1); is("and cannot be cloned", K(3, 24, 0), 0);
    is("with none left", K(0, 25, 4), 0); is("one is on the E cores, evenly", has_it(25, &on_p), 0xf00); is("and cannot be cloned", K(3, 25, 0), 0);
    is("when a P core has room again", K(1, 20, 0), 1); is("the next", K(0, 26, 4), 0); has_it(26, &on_p); is("is there", on_p, 4);
    is("one of 58 takes the rest", K(0, 27, 58), 0); is("and then nothing has room", K(0, 28, 1), 2);
    bad = 0; for (u64 vm = 21; vm < 29; vm++) bad += K(1, vm, 0) != 1; for (int i = 0; i < 12 * 16; i++) bad += given_words[i] != 0; is("all of them stop", bad, 0);
    ANEW(8); is("with the shell on an E core", K(0, 20, 3), 0); is("a machine is on the others of these", has_it(20, &on_p), 0xe00); is("and can be cloned", K(3, 20, 0), 1); K(1, 20, 0);
    ANEW(0); silent = 2; is("a processor that does not answer", K(0, 20, 4), 3); is("has nothing", has_it(20, &on_p), 0); silent = -1;
    called = 0; core_is = -1; me_is = 0; cpu_count[0] = count; rv_files[1] = file;
    for (u64 i = 0; i < 121224; i++) shared_words[i] = words[i];
    for (u64 i = 0; i < 12 * 16; i++) given_words[i] = given[i];
    for (u64 i = 0; i < 128; i++) vm_ranges[i] = ranges[i];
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
/* The CD drive, without a drive under the volumes: what it says of itself, and each kind of request that it does not do. */
static void cd_drive(void *hw, u64 *layout, void *turns, void *disks) {
    static const struct { const char *what; u32 kind; u64 sector; u32 len; u8 status; } ask[] = {
        {"a write", 1, 0, 512, 1}, {"a flush", 4, 0, 512, 2}, {"one that there is not", 9, 0, 512, 2}, {"a read past the end", 0, 100, 512, 1}, {"one that begins before the end", 0, 99, 1024, 1},
        {"one of no whole sector", 0, 1, 100, 1}, {"one that is longer than the drive says that it takes, whose status is not found, as with the disk", 0, 1, 0x40000, 0xaa}, {"a read, which the drive fails", 0, 1, 512, 1}};
    put("a CD drive\n");
    t_cd_set(hw, disks, VM, 100);
    is("the disk can be written", t_virtio_read(hw, VM, DISK, 0) & 32, 0); is("the CD cannot", t_virtio_read(hw, VM, CD, 0) & 32, 32);
    is("nor is it told to flush", t_virtio_read(hw, VM, CD, 0) & 512, 0); is("its sectors", t_virtio_read(hw, VM, CD, 20) % 0x10000, 100);
    for (int k = 0; k < 8; k++) {
        put(ask[k].what); put("\n");
        fresh(CD); reset(CD); place(CD, OLD); t_disk_step(hw, layout, turns, disks, 0);
        read_request(OLD, 0, ask[k].sector); R32(DATA) = ask[k].kind; R32(OLD + 16 + 8) = ask[k].len; mem[DATA + 0x200] = 0x77;
        if (ask[k].len > 0x600) part(OLD, 1, 0x100000, ask[k].len, 3, 2);
        is("the firmware is asked for nothing", t_disk_step(hw, layout, turns, disks, 0) % 256, 0);
        is("ends", used(OLD), 1); is("its status", mem[DATA + 0x800], ask[k].status); is("the machine's memory is as it was", mem[DATA + 0x200], 0x77);
    }
    put("a CD's request whose header lies past the memory\n");
    fresh(CD); reset(CD); place(CD, OLD); t_disk_step(hw, layout, turns, disks, 0);
    read_request(OLD, 0, 1); R64(OLD) = SIZE - 8; t_disk_step(hw, layout, turns, disks, 0);
    is("ends", used(OLD), 1); is("its status", mem[DATA + 0x800], 1);
    put("a machine without a CD drive\n");
    t_cd_set(hw, disks, VM, 0); fresh(CD); reset(CD); place(CD, OLD); read_request(OLD, 0, 1); t_disk_step(hw, layout, turns, disks, 0);
    is("nothing ends", used(OLD), 0);
}

/* An NVMe drive whose registers are plain memory. It starts and stops as it is told, and says yes to each command of its set-up. What
 * machines ask it to do it leaves, until `says_done`. While it is `stuck` it does not stop. */
static volatile u32 registers[4096]; static int stuck;
void __real_hw_nvme_put(void *, u64, u64, u64, u8);
void __wrap_hw_nvme_put(void *h, u64 drive, u64 field, u64 v, u8 wide) {
    __real_hw_nvme_put(h, drive, field, v, wide);
    if (field == 0x14 && !stuck) registers[7] = v & 1;
}
#define QUEUE(at) ((volatile u64 *)(rv_buffer[0] + (at)))
void __real_line_setup(void *, void *, u64, u64, u64 *);
void __wrap_line_setup(void *l, void *h, u64 drive, u64 n, u64 *words) {
    __real_line_setup(l, h, drive, n, words); QUEUE(0x22000 + drive * 0x4000)[n * 2 + 1] = 1ull << 48 | n << 32;
}
static void says_done(u64 drive, u64 n) {             /* its command number n since it was set up */
    u64 slot = QUEUE(0x31000 + drive * 0x2000)[n * 8] >> 16 & 0xffff; QUEUE(0x32000 + drive * 0x2000)[n * 2 + 1] = 1ull << 48 | slot << 32;
}
static void hung_drive(void *hw, u64 *layout, void *turns, void *disks) {
    enum { STATE, HUNG_IS, BUSY }; enum { NOT_USED, WORKS, DEAD, HUNG };
    #define STEPS() t_disk_step(hw, layout, turns, disks, 0)
    #define STATUS(head) mem[DATA + (head) * 0x1000 + 0x800]
    u64 *where = &rv_disk_at[64 + VM], had = *where, drive = rv_nvme[1], khz = rv_files[4];
    put("an NVMe drive that works, then neither answers nor stops\n");
    t_disk_set(hw, disks, VM, 0);
    for (u64 d = 0; d < 4; d++) { is("no drive was used yet", t_drive(disks, STATE, d), NOT_USED); is("so none is hung", t_drive(disks, HUNG_IS, d), 0); }
    rv_nvme[1] = (u64)registers; *where = 2; rv_files[4] = 0xffffffff;   /* 30 s are 43 of a processor of 3 GHz */
    fresh(DISK); reset(DISK); place(DISK, OLD); STEPS();
    read_request(OLD, 0, 1); mem[DATA + 0x200] = 0x77;
    is("the firmware is asked for nothing", STEPS() % 256, 0);
    is("the drive is set up, and works", t_drive(disks, STATE, 1), WORKS); is("it has the request, a read", QUEUE(0x33000)[0] & 0xff, 2);
    is("in one slot", t_drive(disks, BUSY, 0), 1);
    STEPS(); is("before the 30 s are over it still works", t_drive(disks, STATE, 1), WORKS); is("and the machine waits", used(OLD), 0);
    stuck = 1; rv_files[4] = 1; rest(); STEPS();          /* now 30 s are 30000 steps of the counter, which have passed */
    is("after them it is told to stop", registers[5] & 1, 0); is("and as it does not it is hung", t_drive(disks, STATE, 1), HUNG);
    for (u64 d = 0; d < 6; d++) is("only that one is", t_drive(disks, HUNG_IS, d), d == 1);
    is("its request ends", used(OLD), 1); is("as failed", STATUS(0), 1); is("with nothing copied", mem[DATA + 0x200], 0x77); is("and no slot waits", t_drive(disks, BUSY, 0), 0);
    read_request(OLD, 7, 2); STEPS();
    is("a new request ends at once", used(OLD), 2); is("as failed, too", STATUS(7), 1); is("without a slot", t_drive(disks, BUSY, 0), 0);
    is("the drive is still hung", t_drive(disks, STATE, 1), HUNG);
    registers[7] = 0; stuck = 0; rv_files[4] = 0xffffffff; STEPS();
    is("once it has stopped it is as new", t_drive(disks, STATE, 1), NOT_USED); is("and not hung", t_drive(disks, HUNG_IS, 1), 0);
    read_request(OLD, 14, 3); STEPS(); is("the next request has it set up anew", t_drive(disks, STATE, 1), WORKS); is("and waits for it", used(OLD), 2);
    says_done(1, 0); STEPS(); is("it is done", used(OLD), 3); is("and went well", STATUS(14), 0);
    put("one that does not answer, but stops\n");
    read_request(OLD, 21, 4); STEPS(); is("its request waits", used(OLD), 3);
    rv_files[4] = 1; rest(); STEPS();
    is("after 30 s it is as new", t_drive(disks, STATE, 1), NOT_USED); is("its request ends", used(OLD), 4); is("as failed", STATUS(21), 1);
    rv_nvme[1] = drive; *where = had; rv_files[4] = khz;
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
    is("a step does nothing", t_job_step(hw, layout, shell, disks, fours, sixes), 0); posted_is(0, 0, 0);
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
    t_job_step(hw, layout, shell, disks, fours, sixes); job_is(shell, 5, 0, 0); posted_is(5, 0, 0);
    is("the next job", t_admit(shell, UPGRADE, 2, 0, 0), 1); t_report(shell, 6, DONE_IT, 0); job_is(shell, 6, UPGRADE, 6); t_owner_set(shell, 1, owner + 2);
    is("it is not over for that machine", t_report(shell, 6, DONE_IT, 0), 0);
    t_job_step(hw, layout, shell, disks, fours, sixes); job_is(shell, 6, UPGRADE, 12); is("what it was at", t_job(shell, 5), 6); posted_is(6, UPGRADE, 12);
    TYPE("vm cancel"); is("then it is too late", said("too late to cancel"), 1);
    is("it answers again", t_report(shell, 6, AGAIN, 0), 1); job_is(shell, 6, UPGRADE, 6);
    is("but it still is not over for that machine", t_report(shell, 6, DONE_IT, 0), 0);
    t_owner_set(shell, 1, owner + 1);
    for (int i = 0; i < 5 && t_job(shell, 1); i++) is("it is, for the one that it was admitted for", t_report(shell, 6, DONE_IT, 0), 1);
    job_is(shell, 6, 0, 0); t_job_step(hw, layout, shell, disks, fours, sixes); posted_is(6, 0, 0);
}
/* While there is a job that waits for an answer, which here is each one after its first step. */
static void job_holds(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    put("what may be typed while a job is blocked\n");
    static const char *const waits[] = {"vm create four 256 1 0", "vm delete three", "vm start three", "vm stop three", "vm clone three four", "vm clone three four cold",
        "vm suspend two", "vm resume two", "vm console two", "stor list", "stor create four 1", "stor format", "stor recover now", "vm stop two", "net forward 80 two 80", "net unforward 80",
        "net switch lan", "system boot", "system reboot"};
    u64 generation = t_job(shell, 0);
    u64 before[4] = {t_vm(shell, 0, 0), t_vm(shell, 1, 0), t_vm(shell, 0, 3), t_vm(shell, 1, 3)};
    is("a clone of the second", t_admit(shell, FORK, 2, 0, 0), 1); generation++;
    is("the first step of this build", t_job_step(hw, layout, shell, disks, fours, sixes), 0); job_is(shell, generation, FORK, 12); posted_is(generation, FORK, 12);
    is("another step", t_job_step(hw, layout, shell, disks, fours, sixes), 0); job_is(shell, generation, FORK, 12);
    lasts = 0;
    for (u64 i = 0; i < sizeof waits / sizeof *waits; i++) {
        TYPE(waits[i]);
        if (!heard("job busy")) { put("    "); put(waits[i]); put("\n"); }
        is("it is told to wait", said("job busy: vm job says what it does"), 1); is("what the shell says of it", t_job(shell, 6), 4);
    }
    /* What looks for the drive at once may be typed, and it is the job that goes on then. */
    TYPE("stor recover"); is("the job's drive is looked for", said("the job's drive is looked for now"), 1); is("what the shell says of it", t_job(shell, 6), 4); job_is(shell, generation, FORK, 12);
    is("the two are as they were", t_vm(shell, 0, 0) == before[0] && t_vm(shell, 1, 0) == before[1] && t_vm(shell, 0, 3) == before[2] && t_vm(shell, 1, 3) == before[3], 1);
    TYPE("vm list"); is("the machines are listed", heard("three") && said("two"), 1);
    TYPE("net list"); is("so is what net list says", said("job busy"), 0); TYPE("system report"); is("and the report", said("machines: "), 1);
    TYPE("nonsense"); is("what is no command", said("unknown command"), 1); TYPE("vm nonsense"); is("nor a verb", said("job busy"), 0);
    TYPE("help vm"); is("the help", said("vm cancel"), 1);
    TYPE("vm console three"); is("another machine's console", said("job busy"), 0);
    t_send(hw, 0, 'Q'); t_send(hw, 0, 'Z'); t_key(hw, layout, shell, disks, fours, sixes, 0); is("shows what it sends", said("QZ"), 1);
    t_job_step(hw, layout, shell, disks, fours, sixes); job_is(shell, generation, FORK, 12);
    t_key(hw, layout, shell, disks, fours, sixes, 29); is("Ctrl-] leaves it", said("ratvisor> "), 1);
    TYPE("vm console three"); lasts = 0; t_key(hw, layout, shell, disks, fours, sixes, 0x160000);   /* F12 */
    is("and so does F12", said("ratvisor> "), 1);
    TYPE("vm job"); is("vm job says that it waits", heard("clone of two: blocked while reserving") && said("does not answer"), 1);
    TYPE("vm cancel"); is("it is to go back", said("the job goes back"), 1); generation++; job_is(shell, generation, FORK, 12);
    t_job_step(hw, layout, shell, disks, fours, sixes); job_is(shell, generation, FORK, 12);
    TYPE("system boot"); is("and still holds what it has", said("job busy"), 1);
    is("a word from before the cancel", t_report(shell, generation - 1, AGAIN, 0), 0);
    is("it answers again", t_report(shell, generation, AGAIN, 0), 1); job_is(shell, generation, FORK, 11);
    t_job_step(hw, layout, shell, disks, fours, sixes); job_is(shell, generation, 0, 0); posted_is(generation, 0, 0);
    TYPE("vm create four 256 1 0"); is("then a machine is made again", said("created vm 3 four"), 1); TYPE("vm delete four"); is("and deleted", said("deleted"), 1);
}
static u64 meets(void *shell);
/* The one stop that can be while a job is blocked: of the machine that a clone or a save has, with nothing typed after it. Without the drive the job is over by it. */
static void cuts(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    static const u64 kinds[] = {FORK, SUSPEND, COLD};
    static const char *const not_these[] = {"vm stop two now", "vm stop three", "vm stop", "vm start two", "vm stop twos"};
    for (int k = 0; k < 3; k++) for (int there = 0; there < 2; there++) {
        put(kinds[k] == FORK ? "a clone" : kinds[k] == SUSPEND ? "a save" : "a cold clone"); put(there ? " is blocked, with its drive there\n" : " is blocked, and its drive is away\n");
        t_vm_set(shell, 1, 2); u64 owner = t_vm(shell, 1, 3); lasts = 0;
        is("the job", t_admit(shell, kinds[k], 2, 0, 0), 1); u64 generation = t_job(shell, 0);
        is("it is blocked", t_report(shell, generation, NO_ANSWER, 0), 1); job_is(shell, generation, kinds[k], 12);
        for (u64 i = 0; i < sizeof not_these / sizeof *not_these; i++) { TYPE(not_these[i]); is("that is not it", said("job busy"), 1); is("so it runs", t_vm(shell, 1, 0), 2); job_is(shell, generation, kinds[k], 12); }
        t_area(disks, there ? 0 : 1, 0, 0); TYPE("vm stop two"); t_area(disks, 2, 0, 0);
        if (kinds[k] == COLD) { is("a cold clone holds no machine that runs", said("job busy"), 1); is("so it runs", t_vm(shell, 1, 0), 2); }
        else {
            is("its power is cut", heard("stopped, as if its power went"), 1); is("it is stopped", t_vm(shell, 1, 0), 1); is("what was for it while it ran is not for it now", t_vm(shell, 1, 3) != owner, 1);
            is("what is not known is said", heard("outcome unknown until original medium returns"), !there); is("and that the job is over", said("the job is over"), !there);
        }
        if (there || kinds[k] == COLD) {
            job_is(shell, generation, kinds[k], 12);
            if (kinds[k] != COLD) { TYPE("vm stop two"); is("it is stopped once", said("job busy"), 1); }
            TYPE("vm cancel"); t_report(shell, t_job(shell, 0), AGAIN, 0); is("the job goes back", t_report(shell, t_job(shell, 0), ALL_UNDONE, 0), 1);
        } else {
            job_is(shell, generation, 0, 0); TYPE("vm job"); is("vm job says so", said("no job"), 1);
            is("nothing is there to go on", t_job_step(hw, layout, shell, disks, fours, sixes), 0); is("it stays stopped", t_vm(shell, 1, 0), 1);
            is("nobody is told of it any more", job_word(1), 0);
            /* What was saved may be in an image by now, so what is in memory is no machine's; the one that was copied is there as after any loss of power. */
            is("whose memory it is", t_vm(shell, 1, 1) != 0, kinds[k] == FORK);
            if (kinds[k] == SUSPEND) { TYPE("vm start two"); is("a start gives it a place again", said("no disk with") && t_vm(shell, 1, 1) != 0 && meets(shell) == 0, 1); lasts = 0; }
            TYPE("vm create four 256 1 0"); is("the shell takes other commands", said("created vm 3 four"), 1); TYPE("vm delete four"); is("and these", said("deleted"), 1);
            is("and another job", t_admit(shell, COLD, 1, 0, 0), 1); TYPE("vm cancel"); is("which can end", t_report(shell, t_job(shell, 0), ALL_UNDONE, 0), 1);
        }
        t_vm_set(shell, 1, 1);
    }
    /* A resume or a restore holds a machine that is stopped. While its drive is there the job goes on by itself. */
    static const u64 loads[] = {2, 3};
    for (int k = 0; k < 2; k++) for (int there = 0; there < 2; there++) {
        put(k ? "a restore" : "a resume"); put(there ? " is blocked, with its drive there\n" : " is blocked, and its drive is away\n"); lasts = 0;
        is("the job", t_admit(shell, loads[k], 0, 2, 0), 1); u64 generation = t_job(shell, 0);
        is("it is blocked", t_report(shell, generation, NO_ANSWER, 0), 1); job_is(shell, generation, loads[k], 12);
        TYPE("vm stop three"); is("that is not it", said("job busy"), 1); job_is(shell, generation, loads[k], 12);
        t_area(disks, there ? 0 : 1, 0, 0); TYPE("vm stop two"); t_area(disks, 2, 0, 0);
        is("it is told to wait, or the job is over", said(there ? "job busy" : "the job is over"), 1); is("it does not run", t_vm(shell, 1, 0), 1);
        if (there) { job_is(shell, generation, loads[k], 12); TYPE("vm cancel"); t_report(shell, t_job(shell, 0), AGAIN, 0); is("the job goes back", t_report(shell, t_job(shell, 0), ALL_UNDONE, 0), 1); }
        else {
            job_is(shell, generation, 0, 0); is("its memory is no machine's", t_vm(shell, 1, 1), 0); is("nobody is told of it any more", job_word(1), 0);
            TYPE("vm start two"); is("a start gives it a place again", said("no disk with") && t_vm(shell, 1, 1) != 0 && meets(shell) == 0, 1);
        }
    }
}
/* The copy of a blocked clone is stopped before its memory is cleared, also as far as the processors go that have its places: `stop` clears what is noted for them in the shared words. */
static void cut_copy(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    put("a clone whose copy has its places is blocked, and its drive is away\n");
    TYPE("vm create four 256 1 0"); is("the copy", said("created vm 3 four"), 1); t_vm_set(shell, 1, 2); u64 base = t_vm(shell, 3, 1); is("it has memory", base != 0, 1);
    is("the job", t_admit(shell, FORK, 2, 4, 0), 1); t_slot(shell, 3); is("it is blocked", t_report(shell, t_job(shell, 0), NO_ANSWER, 0), 1);
    u64 *state = &shared_words[24576 + 3 * 64 + 3], *gate = &shared_words[t_place(0, 3, 49)]; *state = 77; *gate = 1;
    t_area(disks, 1, 0, 0); TYPE("vm stop two"); t_area(disks, 2, 0, 0); is("its power is cut", heard("stopped, as if its power went"), 1); is("the job is over", t_job(shell, 1), 0);
    is("the copy's processors are told that it is stopped", *state != 77, 1); is("and its gate is nobody's", *gate, 0); is("its memory is no machine's", t_vm(shell, 3, 1), 0);
    TYPE("vm delete four"); is("it is deleted", said("deleted"), 1); t_vm_set(shell, 1, 1); lasts = 0;
}
/* What a publication that is refused leaves: the machine that was to be suspended runs on, with its memory, and the one that was to be resumed, or was copied,
 * never runs. The same if nothing was refused, but the inventory has it otherwise. And if the inventory has it, the one is stopped, and the other runs. No drive answers here, so the inventory is only in memory, and what the shell asks before it writes is what refuses. */
u64 t_publish(void *shell, u64 kind, u64 vm, u64 phase, u64 why);
static void refused(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    enum { RESUME = 2, ROW = 64 + 64 };                          /* `two` is machine 1 */
    static const u64 phases[] = {6, 7, 9, 10};
    enum { REFUSED, OTHERWISE, ANOTHER, TAKEN };                 /* ANOTHER: it has another image of the one, and still has the image of the other */
    for (int way = REFUSED; way <= TAKEN; way++) for (u64 kind = SUSPEND; kind <= FORK; kind++) for (int p = 0; p < 4; p++) {
        if (way != REFUSED && !(kind == SUSPEND && p == 1) && !(kind == RESUME && p == 2)) continue;
        if (kind == 3 || (kind == SUSPEND && p > 1) || (kind == RESUME && p == 3)) continue;
        put(kind == SUSPEND ? "a suspend" : kind == RESUME ? "a resume" : "a clone");
        put(way == TAKEN ? " that the inventory has, at phase " : way == OTHERWISE ? " that the inventory has not, at phase " : way == ANOTHER ? " whose image is not as it has to be, at phase " : p ? " whose publication was refused, at phase " : " whose publication is refused, at phase ");
        number(phases[p]); put("\n");
        const u64 vm = 1, runs = kind == SUSPEND ? 2 : 1;
        t_area(disks, 0, 0, 0); t_vm_set(shell, vm, runs); u64 base = t_vm(shell, vm, 1), owner = t_vm(shell, vm, 3);
        /* As the drive has it after all: what is looked at is that nothing was refused before, too. */
        t_area(disks, 3, ROW, p ? 9 : 4); t_area(disks, 3, ROW + 6, (p ? kind == SUSPEND : kind == RESUME) ^ (way == OTHERWISE)); t_area(disks, 3, ROW + 7, way == ANOTHER && kind == SUSPEND ? 6 : p || kind == RESUME ? 5 : 0);
        t_area(disks, 3, 7296, way == ANOTHER && kind == RESUME ? 5 : 0);
        const u64 why = way == REFUSED && p ? 5 : 0; is("the job is there", t_publish(shell, kind, vm, phases[p], why), why);
        u64 ran = 0, stopped = 0, moved = 0;
        for (int i = 0; i < 12 && t_job(shell, 1); i++) {
            t_job_step(hw, layout, shell, disks, fours, sixes);
            if (i == 0 && !p) is("it is noted that the inventory did not take it", t_publish(shell, 0, 0, 0, 0) != 0, 1);
            ran += t_vm(shell, vm, 0) == 2; if (way == TAKEN && kind == RESUME && ran) break;
            stopped += t_vm(shell, vm, 0) == 1; moved += t_vm(shell, vm, 1) != base;
        }
        if (way == TAKEN) { is(kind == SUSPEND ? "it is stopped" : "it runs", kind == SUSPEND ? stopped != 0 : ran != 0, 1); if (kind == SUSPEND) is("and its memory is given up", moved != 0, 1); }
        else if (kind == SUSPEND) { is("moments at which it was stopped", stopped, 0); is("or its memory was given up", moved, 0); is("it is the same machine", t_vm(shell, vm, 3), owner); }
        else is("moments at which it ran", ran, 0);
        t_area(disks, 1, 0, 0); if (t_job(shell, 1)) { t_job_step(hw, layout, shell, disks, fours, sixes); }
        t_area(disks, 3, ROW, 0); t_area(disks, 3, ROW + 6, 0); t_area(disks, 3, ROW + 7, 0); t_area(disks, 3, 7296, 0);
        if (way == TAKEN && t_job(shell, 1)) is("which phase it is in", t_job(shell, 2), phases[p]), is("the last phase is over", t_report(shell, t_job(shell, 0), DONE_IT, 0), 1);
        if (t_job(shell, 1)) { t_report(shell, t_job(shell, 0), AGAIN, 0); TYPE("vm cancel"); t_report(shell, t_job(shell, 0), ALL_UNDONE, 0); }
        is("no job is left", t_job(shell, 1), 0); t_area(disks, 2, 0, 0); t_vm_set(shell, vm, 1); t_vm_set(shell, vm, base); lasts = 0;
    }
    /* A save that the drive has needs nothing more of its machine: one that has gone meanwhile, whose place is another's, does not make it one that failed. */
    put("a suspend that the inventory has, whose machine is gone\n");
    t_area(disks, 0, 0, 0); t_vm_set(shell, 1, 1); u64 base = t_vm(shell, 1, 1), owner = t_vm(shell, 1, 3);
    t_area(disks, 3, ROW, 9); t_area(disks, 3, ROW + 6, 1); t_area(disks, 3, ROW + 7, 5);
    is("the job is there", t_publish(shell, SUSPEND, 1, 7, 0), 0); t_owner_set(shell, 1, owner + 100);
    t_job_step(hw, layout, shell, disks, fours, sixes); is("nothing went wrong", t_publish(shell, 0, 0, 0, 0), 0); is("the job goes on", t_job(shell, 1), 1);
    t_area(disks, 3, ROW, 0); t_area(disks, 3, ROW + 6, 0); t_area(disks, 3, ROW + 7, 0); t_report(shell, t_job(shell, 0), DONE_IT, 0);
    if (t_job(shell, 1)) { t_report(shell, t_job(shell, 0), AGAIN, 0); TYPE("vm cancel"); t_report(shell, t_job(shell, 0), ALL_UNDONE, 0); }
    is("no job is left", t_job(shell, 1), 0); t_area(disks, 2, 0, 0); t_owner_set(shell, 1, owner); t_vm_set(shell, 1, 1); t_vm_set(shell, 1, base); lasts = 0;
}
/* Tab in the name of an image: the names are the inventory's. */
static void image_names(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    static const char *const names[] = {"web", "webcam", "data", "zz9"};
    static const struct { const char *typed, *then; } cases[] = {
        {"stor image d", "stor image data "}, {"stor discard da", "stor discard data "}, {"vm restore z", "vm restore zz9 "}, {"stor image w", "stor image web"},
        {"stor image webc", "stor image webcam "}, {"stor image data", "stor image data "}, {"stor image x", "stor image x"}, {"stor image web", "stor image web"},
        {"  stor   image  d", "  stor   image  data "}, {"vm restore data w", "vm restore data w"}, {"stor images d", "stor images d"}, {"stor image", "stor image"},
        {"vm resume w", "vm resume w"}, {"stor image d x", "stor image d x"}};
    put("Tab in the name of an image\n");
    for (int there = 1; there >= 0; there--) {
        for (int n = 0; n < 4; n++) {
            u64 word = 0; for (int i = 0; names[n][i]; i++) word |= (u64)names[n][i] << 8 * i;
            t_area(disks, 3, 7296 + (n * 37 + 16) * 64, 50 + n); t_area(disks, 3, 7296 + (n * 37 + 16) * 64 + 1, word);
        }
        for (u64 c = 0; c < sizeof cases / sizeof *cases; c++) {
            t_area(disks, there ? 0 : 1, 0, 0);
            for (const char *s = cases[c].typed; *s; s++) t_key(hw, layout, shell, disks, fours, sixes, *s);
            lasts = 0; t_key(hw, layout, shell, disks, fours, sixes, 9);
            /* The line is shown again after each key, so it is at the end of what was sent. */
            const char *want = there ? cases[c].then : cases[c].typed; if (c == 11) want = there ? "stor image" : "stor image";
            char line[200] = "ratvisor> "; u64 n = 10; for (const char *s = want; *s; s++) line[n++] = *s; line[n] = 0;
            is(cases[c].typed, heard(line), 1);
            if (there && c == 7) is("both are shown", heard("web  webcam"), 1);
            if (c != 7) is("no list", heard("web  webcam"), 0);
            lasts = 0; t_key(hw, layout, shell, disks, fours, sixes, 'Q'); line[n++] = 'Q'; line[n] = 0; is("and what is typed goes on there", heard(line), 1);
            t_key(hw, layout, shell, disks, fours, sixes, 21); t_area(disks, 2, 0, 0);
        }
    }
    for (int n = 0; n < 4; n++) for (int i = 0; i < 2; i++) t_area(disks, 3, 7296 + (n * 37 + 16) * 64 + i, 0);
    lasts = 0;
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
/* A machine that ended says why in its words. One that asked for a reset is started again, before the shell could only say that it ended; no other is. There is no
   Linux here, so what comes of a start is that it says so. */
static void asks_reset(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    u64 *own = &shared_words[24576 + 1 * 64], was = t_vm(shell, 1, 0), state = own[3], why = own[18];
    #define ENDS(w) (t_vm_set(shell, 1, 2), own[3] = 2, own[18] = (w), lasts = 0, t_again(hw, layout, shell, disks))
    put("machines that end by themselves, and one that asks for a reset\n");
    ENDS(1); is("one that halted is left alone", lasts, 0); is("until the next key", t_vm(shell, 1, 0), 2); t_key(hw, layout, shell, disks, fours, sixes, 0);
    is("then that is said", said("has halted"), 1); is("it is stopped", t_vm(shell, 1, 0), 1);
    ENDS(4); is("one that crashed is left alone", lasts, 0); t_key(hw, layout, shell, disks, fours, sixes, 0); is("then that is said", said("has reset itself, and is stopped"), 1); is("it is stopped", t_vm(shell, 1, 0), 1);
    u64 owner = t_vm(shell, 1, 3); ENDS(6); is("one that asked is started", said("not started: the firmware found no disk with EFI/ratvisor/vmlinuz"), 1);
    is("it was stopped before that", t_vm(shell, 1, 0), 1); is("so it is another owner's", t_vm(shell, 1, 3) != owner, 1);
    lasts = 0; t_again(hw, layout, shell, disks); is("only once", lasts, 0); t_key(hw, layout, shell, disks, fours, sixes, 0); is("and nothing more is said of it", said("has reset"), 0);
    t_vm_set(shell, 1, 2); own[3] = 1; own[18] = 6; lasts = 0; t_again(hw, layout, shell, disks); is("one that runs is left alone, whatever the one before it asked", lasts, 0); is("and runs on", t_vm(shell, 1, 0), 2);
    is("while there is a job", t_admit(shell, COLD, 1, 0, 0), 1); ENDS(6); is("one that asked waits", lasts, 0); is("and nothing touches it", t_vm(shell, 1, 0), 2);
    t_key(hw, layout, shell, disks, fours, sixes, 0); is("nor does a key", t_vm(shell, 1, 0), 2); is("which says nothing", said("has reset"), 0);
    t_report(shell, t_job(shell, 0), DONE_IT, 0); TYPE("vm cancel"); is("the job is given up", t_report(shell, t_job(shell, 0), ALL_UNDONE, 0), 1); is("and over", t_job(shell, 1), 0);
    lasts = 0; t_again(hw, layout, shell, disks); is("then it is started", said("not started: the firmware found no disk"), 1);
    put("two that ask at the same time, and one that asks when the others were looked for already\n");
    u64 *other = &shared_words[24576], owas = t_vm(shell, 0, 0), ostate = other[3], owhy = other[18];
    t_vm_set(shell, 0, 2); other[3] = 2; other[18] = 6; ENDS(6); is("one of them is started with this turn", said("not started: the firmware found no disk"), 1);
    is("the first", t_vm(shell, 0, 0), 1); t_key(hw, layout, shell, disks, fours, sixes, 0);
    is("the key takes nothing from the second", t_vm(shell, 1, 0), 2); is("and says nothing of it", lasts, 0); is("what it asked is there still", own[18], 6);
    t_again(hw, layout, shell, disks); is("it is started with the next", said("not started: the firmware found no disk"), 1); is("and not left ended", t_vm(shell, 1, 0), 1);
    lasts = 0; t_again(hw, layout, shell, disks); t_vm_set(shell, 1, 2); own[3] = 2; own[18] = 6; t_key(hw, layout, shell, disks, fours, sixes, 0);
    is("one that asks between the look and the key waits too", t_vm(shell, 1, 0), 2); is("without a word", lasts, 0); t_again(hw, layout, shell, disks); is("and is started", said("not started: the firmware found no disk"), 1);
    other[3] = ostate; other[18] = owhy; t_vm_set(shell, 0, owas);
    own[3] = state; own[18] = why; t_vm_set(shell, 1, was); lasts = 0;
}
/* A machine that runs is to be forked, with its memory. Without an inventory that cannot be. */
static void forks(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    put("what cannot be done without an inventory\n");
    t_vm_set(shell, 1, 2); lasts = 0;
    TYPE("vm clone two four"); is("a machine that runs is not cloned by its disk alone", said("forking one that runs needs an inventory"), 1); is("and that is no success", t_job(shell, 6), 1);
    TYPE("vm clone two four warm"); is("a word that is not cold", heard("not its arguments") && said("vm clone VM NEW cold"), 1);
    TYPE("vm create part 256 1"); is("a machine whose disk is its partition", said("whose disk is its partition"), 1);
    TYPE("vm clone part four cold"); is("of that there is no copy", said("not cloned: partition disk unsupported"), 1); is("and that is no success", t_job(shell, 6), 1);
    is("no machine is made", t_vm(shell, 4, 0), 0); TYPE("vm delete part"); lasts = 0;
    put("a cold clone of a machine without a disk, where nothing is kept\n");
    u64 asked = lasts;
    TYPE("net unplug two"); TYPE("vm clone two four cold"); is("it is made at once", said("created vm 3 four"), 1); is("and that is a success", t_job(shell, 6), 0);
    is("it is stopped", t_vm(shell, 3, 0), 1); is("and the other one runs", t_vm(shell, 1, 0), 2);
    is("its number has a partition", rv_sectors[3], 1000); is("which it does not have", t_disk_of(hw, disks, 3, 3), 0); is("nor sectors", t_disk_of(hw, disks, 3, 4), 0);
    is("its port is without a cable too", t_port(shell, 3, 0), t_port(shell, 1, 0)); is("that is so", t_port(shell, 3, 0), 1); is("with its own card", t_port(shell, 3, 1) != t_port(shell, 1, 1), 1);
    is("the drive was not asked", lasts, asked);
    TYPE("vm clone two four cold"); is("a name that is there", said("already exists"), 1); is("makes nothing", t_vm(shell, 4, 0), 0);
    TYPE("vm delete four"); is("it goes again", t_vm(shell, 3, 0), 0); lasts = 0;
    t_port(shell, 3, 2); TYPE("vm clone two five cold"); is("a port that cannot be the other's", said("cannot have the other's port"), 1); is("is no success", t_job(shell, 6), 2);
    is("and no machine is made", t_vm(shell, 3, 0), 0); t_port(shell, 3, 3); t_port(shell, 1, 4);
    t_vm_set(shell, 1, 1);
    static const char *const missing[] = {"vm suspend two", "vm resume two", "vm restore image four", "stor discard image"};
    for (u64 i = 0; i < sizeof missing / sizeof *missing; i++) {
        TYPE(missing[i]);
        if (!heard("no inventory that could have images")) { put("    "); put(missing[i]); put("\n"); }
        is("it says what is missing", said("there is no inventory that could have images: stor list says what there is"), 1); is("and that is no success", t_job(shell, 6), 1);
    }
    static const char *const looks[] = {"stor images", "stor image image"};
    for (u64 i = 0; i < sizeof looks / sizeof *looks; i++) {
        TYPE(looks[i]); is("without an inventory there are no images, in any build", said("there is no inventory that could have images: stor list says what there is"), 1);
        is("and that is no success either", t_job(shell, 6), 1);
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

/* What `net status` and `system report` say of the network card: who drives it, its role as it was set and as it is, its kind and its link,
 * and the frames of the uplink. The words are written out here, so that both commands cannot be wrong in the same way unseen. */
u64 t_nic(void *hw, u64 what, u64 role);
void t_uplink(void *shell, u64 mode, u64 stage, u64 mac, u64 profile, u64 refused, u64 lost);
static void network(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    enum { NAT, ACCESS = 2, TRUNK = 3, SHUT = 0, WAITS = 2, OPEN = 3, DOUBT = 4, KIND = 0x10c98086, OTHER = 0x125b8086 };
    enum { DRIVES, STOPPED, UNUSED, FAILED, FIRMWARE, NONE_THERE };
    enum { NO_LINE, ACCESS_OPEN, ACCESS_WAITS, ACCESS_SHUT, TRUNK_OPEN, TRUNK_WAITS, TRUNK_SHUT };
    static const char *const heads[] = {"ratvisor drives the network card\r\n", "ratvisor stopped the network card, and nothing goes through it\r\n",
        "ratvisor does not use the network card\r\n", "the network card did not start, or does not run any more\r\n",
        "the firmware drives the network card\r\n", "the machines have no network outside: no card with a link that ratvisor or the firmware drives\r\n"};
    static const char *const kinds[] = {"its device and vendor 0000000010c98086\r\n", "its device and vendor 00000000125b8086\r\n"};
    static const char *const lines[] = {"\nuplink: ", "\nuplink:  access : open\r\n", "\nuplink:  access : waits for a link\r\n", "\nuplink:  access : unavailable\r\n",
        "\nuplink:  trunk : open\r\n", "\nuplink:  trunk : waits for a link\r\n", "\nuplink:  trunk : unavailable\r\n"};
    #define ROLE(set, now) "\n  its role: set to " set "; now " now "\r\n"
    /* `state`: what the card does (1 it works, 2 it did not stop, 3 ratvisor stopped it, 4 it did not start), 256 for a switch's access port and 512 for a trunk, and its
     * generation from bit 16 on. `mac`: whether the uplink is for this very card. */
    static const struct { const char *name; u64 mode, stage, state, kind; int there, runs, link, mine, head, line; const char *role, *also; } cases[] = {
        {"NAT", NAT, SHUT, 0x10001, KIND, 1, 1, 1, 0, DRIVES, NO_LINE, ROLE("NAT", "NAT"), "\n  its link: up\r\n"},
        {"NAT, and no cable", NAT, SHUT, 0x10001, OTHER, 1, 1, 0, 0, DRIVES, NO_LINE, ROLE("NAT", "NAT"), "\n  its link: down\r\n"},
        {"an access port", ACCESS, OPEN, 0x20101, KIND, 1, 1, 1, 1, DRIVES, ACCESS_OPEN, ROLE("bridge, access", "bridge, access"), "\n  its link: up\r\n"},
        {"a trunk", TRUNK, OPEN, 0x20201, OTHER, 1, 1, 1, 1, DRIVES, TRUNK_OPEN, ROLE("bridge, trunk", "bridge, trunk"), "\n  its link: up\r\n"},
        {"a trunk that waits for its link", TRUNK, WAITS, 0x20201, KIND, 1, 1, 0, 1, DRIVES, TRUNK_WAITS, ROLE("bridge, trunk", "bridge, trunk"), "\n  its link: down\r\n"},
        {"a trunk, and the card still has NAT", TRUNK, SHUT, 0x10001, KIND, 1, 1, 1, 1, DRIVES, TRUNK_SHUT, ROLE("bridge, trunk", "NAT"), "\nuplink unavailable: another card, or one that does not answer\r\n"},
        {"stopped, for the drive is in doubt", TRUNK, DOUBT, 0x30003, KIND, 1, 0, 1, 1, STOPPED, TRUNK_SHUT, ROLE("bridge, trunk", "stopped"), "\n  something was in doubt: it is looked at again every few seconds\r\n"},
        {"stopped, with NAT", NAT, SHUT, 0x30003, KIND, 1, 0, 1, 0, STOPPED, NO_LINE, ROLE("NAT", "stopped"), "\n  its link: up\r\n"},
        {"an uplink for another card", ACCESS, SHUT, 0, KIND, 1, 0, 1, 0, UNUSED, ACCESS_SHUT, ROLE("bridge, access", "not used"), "\nuplink unavailable: another card, or one that does not answer\r\n"},
        {"one that did not start", TRUNK, SHUT, 0x30004, KIND, 1, 0, 1, 1, FAILED, TRUNK_SHUT, ROLE("bridge, trunk", "failed"), "\nuplink unavailable: another card, or one that does not answer\r\n"},
        {"one that did not start, and the drive is in doubt", ACCESS, DOUBT, 0x30004, KIND, 1, 0, 0, 1, FAILED, ACCESS_SHUT, ROLE("bridge, access", "failed"), "\n  something was in doubt: it is looked at again every few seconds\r\n"},
        {"one that did not start, with NAT", NAT, SHUT, 0x10004, KIND, 1, 0, 1, 0, FAILED, NO_LINE, ROLE("NAT", "failed"), "\n  its link: up\r\n"},
        {"one that did not stop", TRUNK, SHUT, 0x30002, KIND, 1, 0, 1, 1, FAILED, TRUNK_SHUT, ROLE("bridge, trunk", "failed"), "\nuplink unavailable: another card, or one that does not answer\r\n"},
        {"one that something else stopped", ACCESS, SHUT, 0x20101, KIND, 1, 0, 1, 1, FAILED, ACCESS_SHUT, ROLE("bridge, access", "failed"), "\nuplink unavailable: another card, or one that does not answer\r\n"},
        {"the firmware's, with NAT", NAT, SHUT, 0, 0, 0, 0, 0, 0, FIRMWARE, NO_LINE, ROLE("NAT", "NAT"), "\n  its device and its link: only the firmware knows them\r\n"},
        {"the firmware's, with an uplink", TRUNK, SHUT, 0, 0, 0, 0, 0, 0, FIRMWARE, TRUNK_SHUT, ROLE("bridge, trunk", "not used"), "\nbridge requires a supported direct NIC\r\n"},
        {"no card", NAT, SHUT, 0, 0, 0, 0, 0, 0, NONE_THERE, NO_LINE, ROLE("NAT", "no card"), "its role"},
    };
    u64 *state = &shared_words[78976], before = *state, mac = rv_mac[0];
    put("what is said of the network card\n");
    for (u64 i = 0; i < sizeof cases / sizeof *cases; i++) {
        const u64 most = ~0ull; int uplink = cases[i].mode != NAT, big = i % 2;
        put("    "); put(cases[i].name); put("\n");
        *state = cases[i].state; rv_nic[0] = cases[i].there; rv_nic_kind[0] = cases[i].kind; rv_mac[0] = cases[i].head == NONE_THERE ? 0 : mac;
        card.takes = card.sends = cases[i].runs ? 1 << 25 : 0; card.control = 0; card.deaf = 0; card.runs = cases[i].runs; card.link = cases[i].link;
        t_uplink(shell, cases[i].mode, cases[i].stage, cases[i].mine ? mac : mac + 1, cases[i].mine ? cases[i].kind : 0x15218086, big ? most : 1207, big ? most - 1 : 34);
        for (int report = 0; report < 2; report++) {
            lasts = 0; if (report) TYPE("system report"); else TYPE("net status");
            is("it is said at all", heard(report ? "machines: " : "its role: "), 1);
            for (int h = 0; h < 6; h++) is(heads[h], heard(heads[h]), h == cases[i].head);
            is("its role", heard(cases[i].role), 1); is(cases[i].also, heard(cases[i].also), 1);
            is("the uplink, only if there is one", heard(report ? "network:\r\nuplink: " : lines[0]), uplink); for (int l = 1; l < 7; l++) is(lines[l], heard(lines[l]), l == cases[i].line);
            is("its link up", heard("\n  its link: up\r\n"), cases[i].there && cases[i].link); is("or down", heard("\n  its link: down\r\n"), cases[i].there && !cases[i].link);
            for (int k = 0; k < 2; k++) is(kinds[k], heard(kinds[k]), cases[i].kind == (k ? OTHER : KIND));
            is("that a router was asked, only with NAT", heard("\n  the router has given no address yet\r\n"), !uplink && (cases[i].head == DRIVES || cases[i].head == FIRMWARE));
            is("the frames refused, whole", heard(big ? "\n  frames refused from the wire since the start: 18446744073709551615\r\n" : "\n  frames refused from the wire since the start: 1207\r\n"), uplink);
            is("and those lost", heard(big ? "\n  frames lost on the way to the wire since the start: 18446744073709551614\r\n" : "\n  frames lost on the way to the wire since the start: 34\r\n"), uplink);
        }
    }
    /* And with what the driver itself makes of a card: the states are its own here. `deaf` 1: the ring to receive never comes on. Without
     * `runs` the card takes no frames for any address, so it cannot be a switch's. */
    #define SAYS(head, role) for (int report = 0; report < 2; report++) { \
        lasts = 0; if (report) TYPE("system report"); else TYPE("net status"); \
        for (int h = 0; h < 6; h++) is(heads[h], heard(heads[h]), h == head); is(role, heard(role), 1); }
    #define FRESH() (*state = 0, card.takes = card.sends = 0, card.control = 0, card.deaf = 0, card.runs = card.link = 1)
    rv_mac[0] = mac; rv_nic[0] = 1; rv_nic_kind[0] = KIND; t_uplink(shell, NAT, 0, 0, 0, 0, 0);
    put("    the driver starts one for NAT, and its ring does not come on\n");
    FRESH(); card.deaf = 1; is("it does not work", t_nic(hw, 0, 0), 0); is("it failed", t_nic(hw, 3, 0), 1); is("which is its state", *state % 256, 4); SAYS(FAILED, ROLE("NAT", "failed"));
    is("a stop finds it still", t_nic(hw, 1, 0), 1); is("and it is still one that failed", *state % 256, 4); SAYS(FAILED, ROLE("NAT", "failed"));
    card.deaf = 0; is("sound again, it starts", t_nic(hw, 2, 0), 1); is("and did not fail", t_nic(hw, 3, 0), 0); SAYS(DRIVES, ROLE("NAT", "NAT"));
    put("    it stops one that works\n");
    is("it stopped", t_nic(hw, 1, 0), 1); is("it did not fail", t_nic(hw, 3, 0), 0); SAYS(STOPPED, ROLE("NAT", "stopped"));
    put("    which then does not start as an access port, nor for NAT again\n");
    card.deaf = 1; is("no access port", t_nic(hw, 2, 1), 0); is("nor NAT", t_nic(hw, 2, 0), 0); is("it failed", t_nic(hw, 3, 0), 1); SAYS(FAILED, ROLE("NAT", "failed"));
    put("    a trunk is wanted, and the card takes no frames for any address; then all is in doubt, and it is stopped\n");
    FRESH(); is("it works for NAT", t_nic(hw, 0, 0), 1); card.runs = 0; is("it stopped", t_nic(hw, 1, 0), 1); is("it is no trunk", t_nic(hw, 2, 2), 0); is("nothing to stop", t_nic(hw, 1, 0), 1);
    t_uplink(shell, TRUNK, DOUBT, mac, KIND, 0, 0); SAYS(FAILED, ROLE("bridge, trunk", "failed"));
    card.runs = 1; is("once it does, it is one", t_nic(hw, 2, 2), 1); t_uplink(shell, TRUNK, OPEN, mac, KIND, 0, 0); SAYS(DRIVES, ROLE("bridge, trunk", "bridge, trunk"));
    put("    its reset does not end\n");
    card.deaf = 4; is("it does not stop", t_nic(hw, 1, 0), 0); SAYS(FAILED, ROLE("bridge, trunk", "failed")); card.deaf = 0;
    is("it stops after all", t_nic(hw, 1, 0), 1); is("but gets no role again", *state % 256, 2); is("nor does it start", t_nic(hw, 2, 2), 0); SAYS(FAILED, ROLE("bridge, trunk", "failed"));
    t_uplink(shell, 0, 0, 0, 0, 0, 0); *state = before; rv_nic[0] = rv_nic_kind[0] = 0; rv_mac[0] = mac; card.takes = card.sends = 0; card.runs = card.link = 0; lasts = 0;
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
u64 t_gate(void *hw, void *shell, u64 vm, u64 which);
u64 t_way(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes, u64 stage);
void t_settle(void *hw, void *shell, void *disks, u64 *fours, u64 *sixes);
static struct { void *hw, *shell; u64 vm, times, stage, owner, status, name; } seen;
static void sees(void) {
    /* One that says nothing may take what it is offered at any call: `vm start` calls it before that too, to hear of what kind it is. */
    if (!answers) for (int slot = 0; slot < 16; slot++) if (given_words[16 + slot]) taken_words[16 + slot] = given_words[16 + slot];
    if (seen.times++) return;
    seen.stage = t_gate(seen.hw, seen.shell, seen.vm, 0); seen.owner = *owner(seen.vm, 0); seen.status = *owner(seen.vm, 3); seen.name = *owner(seen.vm, 8);
    if (answers) shared_words[512 + 1] = 1;                            /* CPU_AT: idle, and no more the firmware's */
}
/* What the parking has of a place is not the shell's to write, nor a held place its to let go while a job has the machine there. */
static void kept_places(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    const u64 vm = 1; u64 bad = 0;
    #define SETTLE() t_settle(hw, shell, disks, fours, sixes)
    put("a place that a job has\n");
    is("two is stopped", t_vm(shell, vm, 0), 1); SETTLE();
    for (int i = 1; i < 64; i++) *owner(vm, i) = 0xabc000 + i;
    *owner(vm, 0) = 0; t_owner_set(shell, vm, t_vm(shell, vm, 3) + 1); SETTLE(); /* another owner, as far as what is noted of the place goes */
    for (int i = 48; i < 64; i++) bad += *owner(vm, i) != (u64)(0xabc000 + i);
    is("words of the parking that a new owner's took", bad, 0); is("the number is the new one's", *owner(vm, 0), t_vm(shell, vm, 3));
    bad = 0; for (int i = 14; i < 16; i++) bad += *owner(vm, i) != 0; bad += *owner(vm, 3) != 0 || *owner(vm, 10) != 0;
    is("words of the one before that are left", bad, 0);
    for (int i = 48; i < 64; i++) *owner(vm, i) = 0;
    t_hold(shell, 2, vm); is("held", t_hold(shell, 0, vm), 1); is("a job of a kind that has it", t_admit(shell, FORK, 0, vm + 1, 0), 1);
    for (int i = 0; i < 3; i++) SETTLE();
    is("it stays held, though nothing runs there", t_hold(shell, 0, vm), 1); is("and shut", t_gate(hw, shell, vm, 0), 0);
    t_vm_set(shell, vm, 2); for (int i = 0; i < 3; i++) SETTLE();         /* the table says that it runs */
    is("nor is it opened when it counts as running", t_hold(shell, 0, vm) == 1 && t_gate(hw, shell, vm, 0) == 0, 1);
    t_hold(shell, 3, vm); SETTLE(); is("not even when it was let go", t_gate(hw, shell, vm, 0), 0); t_vm_set(shell, vm, 1); t_hold(shell, 2, vm);
    t_hold(shell, 2, 2); SETTLE(); is("another place is let go", t_hold(shell, 0, 2), 0);
    t_report(shell, t_job(shell, 0), NO_ANSWER, 0); is("it is blocked", t_job(shell, 2), 12); SETTLE(); is("and still held", t_hold(shell, 0, vm), 1);
    t_report(shell, t_job(shell, 0), AGAIN, 0); lasts = 0; TYPE("vm cancel"); is("it goes back", said("the job goes back"), 1); SETTLE(); is("held until that is over", t_hold(shell, 0, vm), 1);
    is("all is undone", t_report(shell, t_job(shell, 0), ALL_UNDONE, 0), 1); is("no job", t_job(shell, 1), 0);
    SETTLE(); is("then it is let go", t_hold(shell, 0, vm), 0);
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

    put("a start that fails\n");
    rv_files[1] = 0; TYPE("vm start two"); is("there is no Linux", said("no disk with EFI/ratvisor/vmlinuz"), 1); is("it does not run", t_vm(shell, vm, 0), 1);
    is("the gate that was opened for it is shut", t_gate(hw, shell, vm, 3), 0); rv_files[1] = 4096;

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

/* A cold clone is a job, and the drive here keeps nothing: it can be taken back until it is published, and is never told as done. */
static void clones(void *hw, u64 *layout, void *shell, void *disks, u64 *fours, u64 *sixes) {
    const u64 vm = 1, row = 64 + vm * 64; u64 files = rv_files[1];
    static const u64 bank[][2] = {{0, 0x3168706172677672}, {1, 1}, {2, 0x1122334455667788}, {3, 1}, {4, 100}, {5, 1}, {6, 1}};
    static const u64 machine[][2] = {{0, 50}, {1, vm}, {2, 256}, {3, 1}, {4, 0x6f7774}, {24, vm}, {25, 1}};
    #define JOB_STEP() t_job_step(hw, layout, shell, disks, fours, sixes)
    #define KEPT() do { for (u64 i = 0; i < 16384; i++) WORD(i, 0); for (u64 i = 0; i < sizeof bank / sizeof *bank; i++) WORD(bank[i][0], bank[i][1]); \
        for (u64 i = 0; i < sizeof machine / sizeof *machine; i++) WORD(row + machine[i][0], machine[i][1]); t_area(disks, 0, 0, 0); } while (0)
    rv_files[1] = 4096; KEPT(); lasts = 0;
    put("a cold clone that is cancelled\n");
    TYPE("vm clone two copy cold"); is("it is a job", said("has begun: vm job shows it"), 1); is("a cold clone, at its start", t_job(shell, 1) == COLD && t_job(shell, 2) == 1, 1);
    is("there is no such machine yet", t_vm(shell, 3, 0), 0);
    is("a step has more to do", JOB_STEP(), 1); is("the next phase", t_job(shell, 2), 3);
    TYPE("vm job"); is("vm job says of whom", heard("cold clone of two: writing its disk's cache") && said("vm cancel undoes it"), 1);
    TYPE("vm create four 256 1 0"); is("another change waits", said("job busy"), 1);
    TYPE("vm cancel"); is("it goes back", said("the job goes back"), 1); is("it is undoing", t_job(shell, 2), 11);
    for (int i = 0; i < 4 && t_job(shell, 1); i++) JOB_STEP();
    is("then there is no job", t_job(shell, 1), 0); is("nor such a machine", t_vm(shell, 3, 0), 0);
    TYPE("vm console two"); lasts = 0; JOB_STEP(); is("nothing is said in a machine's console", lasts, 0);
    t_key(hw, layout, shell, disks, fours, sixes, 29); lasts = 0; JOB_STEP(); is("but when it is left", said("inventory unavailable"), 1);
    lasts = 0; JOB_STEP(); is("and once", lasts, 0);
    put("a cold clone whose publication the drive does not answer\n");
    KEPT(); lasts = 0; TYPE("vm clone two copy cold"); is("it is a job", said("has begun"), 1);
    for (int i = 0; i < 6 && t_job(shell, 2) != 12; i++) JOB_STEP();
    is("it is blocked", t_job(shell, 2), 12); is("at its publication", t_job(shell, 5), 6); is("there is no such machine", t_vm(shell, 3, 0), 0);
    is("nothing is done at once", JOB_STEP(), 0); is("and it stays so", t_job(shell, 2), 12);
    lasts = 0; TYPE("vm cancel"); is("it is too late to cancel", said("too late to cancel"), 1); is("it was not told as made", said("created vm"), 0);
    is("what the job stands at is what all read", job_word(1) == COLD && job_word(2) == 12, 1);
    is("the way over an uplink is shut, though the job waits", t_way(hw, layout, shell, disks, fours, sixes, 3), 4);
    is("one that waits for its link too", t_way(hw, layout, shell, disks, fours, sixes, 2), 4); is("and one whose card was only looked at", t_way(hw, layout, shell, disks, fours, sixes, 1), 4);
    is("one that is shut stays so", t_way(hw, layout, shell, disks, fours, sixes, 0), 0); is("also right before the frames", t_way(hw, layout, shell, disks, fours, sixes, 64 + 3), 4);
    put("the drive is there again, without it\n");
    KEPT(); is("what was shut is not opened while the job is there", t_way(hw, layout, shell, disks, fours, sixes, 4), 4);
    is("what is open stays so, once it is known", t_way(hw, layout, shell, disks, fours, sixes, 64 + 3), 3);
    JOB_STEP(); for (int i = 0; i < 3 && t_job(shell, 2) == 6; i++) JOB_STEP();
    is("it is asked once more, and is blocked once more", t_job(shell, 2) == 12 && t_job(shell, 5) == 6, 1);
    t_report(shell, t_job(shell, 0), AGAIN, 0); t_report(shell, t_job(shell, 0), DONE_IT, 0); t_report(shell, t_job(shell, 0), DONE_IT, 0);
    is("the job is over", t_job(shell, 1), 0); JOB_STEP();
    put("a cold clone that made something, and is cancelled\n");
    KEPT(); lasts = 0; TYPE("vm clone two copy cold"); JOB_STEP(); WORD(12, 1); TYPE("vm cancel"); is("it goes back", said("the job goes back"), 1);
    /* What is pending here is no change that the drive's inventory could have, so it cannot be undone, and that is what is said. */
    for (int i = 0; i < 3 && t_job(shell, 1); i++) JOB_STEP();
    lasts = 0; JOB_STEP(); is("what it made is not told as taken back", said("the change is not finished: reconnect original media and run stor recover"), 1); t_pending(shell, 0);
    put("the drive is away while a clone is made\n");
    KEPT(); lasts = 0; TYPE("vm clone two copy cold"); JOB_STEP(); is("it has begun", t_job(shell, 2), 3);
    t_area(disks, 1, 0, 0); is("nothing is done at once", JOB_STEP(), 0); is("it is blocked", t_job(shell, 2) == 12 && t_job(shell, 5) == 3, 1);
    KEPT(); JOB_STEP(); is("the drive is there again, and it goes back", t_job(shell, 2) == 11 && t_job(shell, 3) == 1, 1);
    for (int i = 0; i < 3 && t_job(shell, 1); i++) JOB_STEP();
    is("then it is over", t_job(shell, 1), 0); is("and there is no such machine", t_vm(shell, 3, 0), 0); JOB_STEP();
    put("a way in to a machine that is suspended\n");
    KEPT(); t_pending(shell, 0); WORD(row + 6, 1); lasts = 0;
    WORD(5696, 2200); WORD(5697, 50); WORD(5698, 1); WORD(5699, 22);
    STEP("net unforward 2200"); t_area(disks, 0, 0, 0); is("nor a way to it taken away", said("not done: it is suspended, or only for branches"), 1);
    STEP("net forward 2201 two 22"); t_area(disks, 0, 0, 0); is("nor one made", said("not done: it is suspended, or only for branches"), 1);
    t_area(disks, 2, 0, 0); rv_files[1] = files; lasts = 0;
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
    first_frame(hw, layout, turns);
    inherited(hw, layout, turns);
    lengths(hw, layout, turns);
    put("each touch of a ring's memory\n");
    is("is there any", touches > 100, 1); is("while a reset would not wait", unheld, 0); is("still held", *at(63), 0);
    hung_drive(hw, layout, turns, disks); selects(hw, layout, turns, disks);
    cd_drive(hw, layout, turns, disks);
    vm_ranges[VM * 2] = vm_ranges[VM * 2 + 1] = 0; *at(3) = 0;
    connections(hw, layout, shell, disks, fours, sixes);
    selects_typed(hw, layout, shell, disks, fours, sixes);
    identity(hw);
    owners(hw);
    places(); new_place(hw, layout); parking(hw, turns, disks);
    step_turns = turns; one_job(hw, layout, shell, disks, fours, sixes);
    kept_places(hw, layout, shell, disks, fours, sixes);
    job_holds(hw, layout, shell, disks, fours, sixes);
    cuts(hw, layout, shell, disks, fours, sixes);
    cut_copy(hw, layout, shell, disks, fours, sixes);
    image_names(hw, layout, shell, disks, fours, sixes);
    unsettled(hw, layout, shell, disks, fours, sixes);
    placed(hw, layout, shell, disks, fours, sixes);
    histories(hw, layout, shell, disks, fours, sixes);
    forks(hw, layout, shell, disks, fours, sixes);
    asks_reset(hw, layout, shell, disks, fours, sixes);
    starts(hw, layout, shell, disks, fours, sixes);
    keeps(hw, layout, shell, disks, fours, sixes);
    clones(hw, layout, shell, disks, fours, sixes);
    /* After it the shell has seen an inventory that is none, so this is near the end. */
    refused(hw, layout, shell, disks, fours, sixes);
    judges(hw, shell, disks);
    network(hw, layout, shell, disks, fours, sixes);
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
