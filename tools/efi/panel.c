/* A UEFI application for tools/test-screen.py. QEMU's firmware does not say what its panel is, as
 * a real machine's does: this one publishes the EDID of a panel of PANEL_W by PANEL_H, starts the
 * ratvisor-shell.efi that it carries, and says on the first serial port in which mode the screen
 * was before that and is afterwards. PANEL_KIND is the protocol that has the EDID: 0 for the one in
 * use, 1 for the one that was read, with an empty one in use, 2 for the one in use, but damaged, and
 * 3 for the one that was read, with a damaged one in use.
 *
 * It can also stand in for a firmware whose SetMode goes wrong, as TROUBLE says (below). That is
 * with every mode but the one that it started in, or if TROUBLE_AT is not 0, with that call only. */
typedef unsigned long long u64;
typedef unsigned int u32;
typedef unsigned short u16;
typedef unsigned char u8;
#define EFI __attribute__((ms_abi))
#define AT(type, table, offset) (*(type *)((u8 *)(table) + (offset)))

typedef struct { u32 a; u16 b, c; u8 d[8]; } Guid;
typedef struct { u32 size; u8 *bytes; } Edid;

static Guid graphics = {0x9042a9de, 0x23dc, 0x4a38, {0x96, 0xfb, 0x7a, 0xde, 0xd0, 0x80, 0x51, 0x6a}};
static Guid active = {0xbd8c1056, 0x9f36, 0x44ec, {0x92, 0xa8, 0xa6, 0x33, 0x7f, 0x81, 0x79, 0x86}};
static Guid discovered = {0x1c0c34f6, 0xd380, 0x41fa, {0xa0, 0x49, 0x8a, 0xd0, 0x6c, 0x1a, 0x66, 0xaa}};
static Guid loaded_image = {0x5b1b31a1, 0x9562, 0x11d2, {0x8e, 0x3f, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b}};

/* The header, and the first detailed timing: a pixel clock, and the active columns and rows. */
static u8 bytes[128] = {
    [1] = 255, 255, 255, 255, 255, 255,
    [54] = 1, 1,
    [56] = PANEL_W & 255, [58] = (PANEL_W >> 8) << 4,
    [59] = PANEL_H & 255, [61] = (PANEL_H >> 8) << 4,
};
static u8 damaged[128];
static Edid none, panel = {128, 0}, broken = {128, 0};

enum { FINE, REFUSED, SHORT, NARROW, WRAPS, SMALL_INFO, MOVED, OTHER_MODE, STUCK, GONE };
static EFI u64 (*set_mode)(void *, u32);                /* the firmware's */
static u32 first_mode, calls;

static EFI u64 troubled_set_mode(void *gop, u32 mode)
{
    void *now = AT(void *, gop, 0x18);
    int trouble = ++calls == TROUBLE_AT || (!TROUBLE_AT && mode != first_mode) ? TROUBLE : FINE;
    if (trouble == REFUSED) return 0x8000000000000007ull;       /* EFI_DEVICE_ERROR */
    u64 status = set_mode(gop, trouble == OTHER_MODE ? first_mode : mode);
    AT(u64, now, 0x10) = trouble == SMALL_INFO ? 20 : 36;
    if (trouble == SHORT) AT(u64, now, 0x20) = 4096;
    if (trouble == NARROW) AT(u32, AT(void *, now, 0x08), 0x20) = 800;
    if (trouble == WRAPS) AT(u64, now, 0x18) = 0xfffffffffffff000ull;
    if (trouble == MOVED) AT(u64, now, 0x18) += 4096;
    return status;
}

/* STUCK and GONE: every call fails, and with GONE also takes away what the mode is. The firmware's own
 * text needs that, so this is a protocol of its own, which LocateProtocol gives in place of the other. */
static u64 stand_in[4];                                 /* QueryMode, SetMode, Blt, Mode */
static void *real_gop;
static EFI u64 (*real_locate)(Guid *, void *, void **);

static EFI u64 stand_in_query(void *gop, u32 mode, u64 *size, void **info)
{
    (void)gop;
    EFI u64 (*query)(void *, u32, u64 *, void **) = AT(void *, real_gop, 0x00);
    return query(real_gop, mode, size, info);
}

static EFI u64 stand_in_set(void *gop, u32 mode)
{
    (void)mode;
    if (TROUBLE == GONE) {
        AT(void *, gop, 0x18) = 0;
        /* The firmware maps address 0, so who reads the mode there would go on with rubbish: a breakpoint
         * on the first 8 bytes makes that an exception, with which the firmware stops. */
        __asm__ volatile("mov %0, %%dr0\n mov %1, %%dr7" : : "r"(0ull), "r"(0xb0002ull | 0x400));
    }
    return 0x8000000000000007ull;
}

static EFI u64 stand_in_locate(Guid *guid, void *registration, void **out)
{
    if (guid->a != graphics.a) return real_locate(guid, registration, out);
    *out = stand_in;
    return 0;
}

__asm__(".section .data\n.balign 16\nshell:\n.incbin \"" SHELL "\"\nshell_end:\n.text\n");
extern u8 shell[] __attribute__((visibility("hidden"))), shell_end[] __attribute__((visibility("hidden")));

static void put(char c)
{
    u8 status;
    do __asm__ volatile("inb %1, %0" : "=a"(status) : "Nd"((u16)0x3fd)); while (!(status & 0x20));
    __asm__ volatile("outb %0, %1" : : "a"(c), "Nd"((u16)0x3f8));
}

static void text(const char *s) { while (*s) put(*s++); }

static void number(u32 n)
{
    if (n >= 10) number(n / 10);
    put('0' + n % 10);
}

static void say_mode(const char *when, void *gop)
{
    void *info = AT(void *, AT(void *, gop, 0x18), 0x08);
    text("\r\npanel: ");
    text(when);
    number(AT(u32, info, 0x04));
    put('x');
    number(AT(u32, info, 0x08));
    text("\r\n");
}

EFI u64 efi_main(void *image, void *table)
{
    void *boot = AT(void *, table, 0x60);
    EFI u64 (*locate)(Guid *, void *, void **) = AT(void *, boot, 0x140);
    EFI u64 (*install)(void **, Guid *, u32, void *) = AT(void *, boot, 0x80);
    EFI u64 (*handle_protocol)(void *, Guid *, void **) = AT(void *, boot, 0x98);
    EFI u64 (*load)(u8, void *, void *, void *, u64, void **) = AT(void *, boot, 0xc8);
    EFI u64 (*start)(void *, u64 *, u16 **) = AT(void *, boot, 0xd0);
    void *gop = 0, *handle = 0, *child = 0, *ours = 0, *its = 0;

    panel.bytes = bytes;                                /* nothing here is relocated */
    broken.bytes = damaged;
    for (int i = 0; i < 127; i++) bytes[127] -= bytes[i];       /* they add up to 0 */
    for (int i = 0; i < 128; i++) damaged[i] = bytes[i];
    damaged[56] = 0x20, damaged[58] = 0x30, damaged[59] = 0x58, damaged[61] = 0x20;    /* 800 by 600 */
    if (locate(&graphics, 0, &gop)) { text("\r\npanel: no screen\r\n"); return 1; }
    if (install(&handle, &active, 0, PANEL_KIND == 0 ? &panel : PANEL_KIND == 1 ? &none : &broken)
        || (PANEL_KIND % 2 == 1 && install(&handle, &discovered, 0, &panel))
        || load(0, image, 0, shell, shell_end - shell, &child)
        || handle_protocol(image, &loaded_image, &ours)
        || handle_protocol(child, &loaded_image, &its)) {
        text("\r\npanel: failed\r\n");
        return 1;
    }
    AT(void *, its, 0x18) = AT(void *, ours, 0x18);     /* DeviceHandle: where its files are */
    say_mode("the firmware's mode ", gop);
    if (TROUBLE == STUCK || TROUBLE == GONE) {
        real_gop = gop, real_locate = locate;
        stand_in[0] = (u64)stand_in_query, stand_in[1] = (u64)stand_in_set, stand_in[3] = AT(u64, gop, 0x18);
        AT(void *, boot, 0x140) = stand_in_locate;
    } else if (TROUBLE) {
        first_mode = AT(u32, AT(void *, gop, 0x18), 0x04);
        set_mode = AT(void *, gop, 0x08);
        AT(void *, gop, 0x08) = troubled_set_mode;
    }
    start(child, 0, 0);
    if (TROUBLE == GONE) __asm__ volatile("mov %0, %%dr7" : : "r"(0x400ull));
    if (TROUBLE == STUCK || TROUBLE == GONE) AT(void *, boot, 0x140) = real_locate;
    else if (TROUBLE) AT(void *, gop, 0x08) = set_mode;
    say_mode("afterwards ", gop);
    return 0x800000000000000eull;                       /* as ratvisor: the next boot option */
}
