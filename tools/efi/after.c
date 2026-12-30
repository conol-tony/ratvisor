/* A UEFI application for tools/net-switch.py: the system that comes after ratvisor. It looks at the
 * network card (an igb), starts the ratvisor-shell.efi that it carries, and when `system boot` has left
 * that, it looks again, says on the first serial port what it finds, and uses the card as a driver would
 * that finds it stopped: a ring of its own, and one frame. QEMU's firmware has no driver for that card. */
typedef unsigned long long u64;
typedef unsigned int u32;
typedef unsigned short u16;
typedef unsigned char u8;
#define EFI __attribute__((ms_abi))
#define AT(type, table, offset) (*(type *)((u8 *)(table) + (offset)))

typedef struct { u32 a; u16 b, c; u8 d[8]; } Guid;
static Guid loaded_image = {0x5b1b31a1, 0x9562, 0x11d2, {0x8e, 0x3f, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}};

__asm__(".section .data\n.balign 16\nshell:\n.incbin \"" SHELL "\"\nshell_end:\n.text\n");
extern u8 shell[] __attribute__((visibility("hidden"))), shell_end[] __attribute__((visibility("hidden")));

static volatile u64 ring[16] __attribute__((aligned(128)));
static u8 frame[64] = {0x02, 0, 0, 0, 0, 0x99, [12] = 0x88, 0xb5, 'a', 'f', 't', 'e', 'r'};

static void put(char c)
{
    u8 status;
    do __asm__ volatile("inb %1, %0" : "=a"(status) : "Nd"((u16)0x3fd)); while (!(status & 0x20));
    __asm__ volatile("outb %0, %1" : : "a"(c), "Nd"((u16)0x3f8));
}

static void text(const char *s) { while (*s) put(*s++); }

static void hex(const char *what, u32 n)
{
    text(what);
    for (int i = 28; i >= 0; i -= 4) put("0123456789abcdef"[n >> i & 15]);
}

static u32 config(u32 where)
{
    u32 got;
    __asm__ volatile("outl %0, %1" : : "a"(0x80000000u | where), "Nd"((u16)0xcf8));
    __asm__ volatile("inl %1, %0" : "=a"(got) : "Nd"((u16)0xcfc));
    return got;
}

static void config_put(u32 where, u32 what)
{
    __asm__ volatile("outl %0, %1" : : "a"(0x80000000u | where), "Nd"((u16)0xcf8));
    __asm__ volatile("outl %0, %1" : : "a"(what), "Nd"((u16)0xcfc));
}

EFI u64 efi_main(void *image, void *table)
{
    void *boot = AT(void *, table, 0x60);
    EFI u64 (*handle_protocol)(void *, Guid *, void **) = AT(void *, boot, 0x98);
    EFI u64 (*load)(u8, void *, void *, void *, u64, void **) = AT(void *, boot, 0xc8);
    EFI u64 (*start)(void *, u64 *, u16 **) = AT(void *, boot, 0xd0);
    EFI u64 (*stall)(u64) = AT(void *, boot, 0xf8);
    void *child = 0, *ours = 0, *its = 0;
    u32 at = 0;

    if (load(0, image, 0, shell, shell_end - shell, &child)
        || handle_protocol(image, &loaded_image, &ours)
        || handle_protocol(child, &loaded_image, &its)) {
        text("\r\nafter: failed\r\n");
        return 1;
    }
    AT(void *, its, 0x18) = AT(void *, ours, 0x18);     /* DeviceHandle: where its files are */
    for (u32 slot = 0; slot < 256 && !at; slot++)       /* the first bus, each device and function */
        if (config(slot << 8) == 0x10c98086) at = slot << 8 | 1;
    if (!at) { text("\r\nafter: no card\r\n"); return 0x800000000000000eull; }
    at &= ~1u;
    volatile u8 *card = (u8 *)(u64)(config(at | 0x10) & ~15u);
#define REG(offset) (*(volatile u32 *)(card + (offset)))
    u32 command = config(at | 4) & 0xffff;
    config_put(at | 4, command | 2);                    /* its registers can be read, as the firmware may not have it */
    /* Before ratvisor, after it, and 3 seconds later. Reading the counters clears them, so the last look has
     * what came in those. */
    for (int look = 0; look < 3; look++) {
        hex("\r\nafter: receives ", REG(0x100));
        hex(" sends ", REG(0x400));
        hex(" ring in ", REG(0xc028));
        hex(" at ", REG(0xc000));
        hex(" ring out ", REG(0xe028));
        hex(" at ", REG(0xe000));
        hex(" masks ", REG(0x1524) | REG(0xd0));
        hex(" owner ", REG(0x18) >> 28 & 1);
        hex(" came ", REG(0x4074));
        hex(" went ", REG(0x4080));
        text("\r\n");
        if (look == 0) {
            config_put(at | 4, command);
            start(child, 0, 0);
            config_put(at | 4, (config(at | 4) & 0xffff) | 2);
        }
        if (look == 1) stall(3000000);
    }
    config_put(at | 4, (config(at | 4) & 0xffff) | 6);  /* its memory, and that it may read ours */
    REG(0) |= 0x40;                                     /* the link up, which QEMU does not wait for */
    for (int i = 0; i < 4; i++) frame[6 + i] = REG(0x5400) >> 8 * i;
    for (int i = 0; i < 2; i++) frame[10 + i] = REG(0x5404) >> 8 * i;
    ring[0] = (u64)frame;
    ring[1] = (64ull << 14) << 32 | 1u << 29 | 1u << 27 | 1u << 25 | 1u << 24 | 3u << 20 | 64;
    REG(0xe000) = (u32)(u64)ring;
    REG(0xe004) = (u32)((u64)ring >> 32);
    REG(0xe008) = sizeof ring;
    REG(0xe010) = 0;
    REG(0xe028) = 1u << 25;
    REG(0x400) |= 2;
    REG(0xe018) = 1;
    for (int i = 0; i < 50 && !(ring[1] >> 32 & 1); i++) stall(100000);
    text(ring[1] >> 32 & 1 ? "after: sent\r\n" : "after: not sent\r\n");
    REG(0x400) &= ~2u;
    return 0x800000000000000eull;                       /* as ratvisor: the next boot option */
}
