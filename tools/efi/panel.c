/* A UEFI application for tools/test-screen.py. QEMU's firmware does not say what its panel is, as
 * a real machine's does: this one publishes the EDID of a panel of PANEL_W by PANEL_H, starts the
 * ratvisor-shell.efi that it carries, and says on the first serial port in which mode the screen
 * was before that and is afterwards. PANEL_KIND is the protocol that has the EDID: 0 for the one in
 * use, 1 for the one that was read, with an empty one in use. */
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
static Edid none, panel = {128, 0};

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
    if (locate(&graphics, 0, &gop)) { text("\r\npanel: no screen\r\n"); return 1; }
    if (install(&handle, &active, 0, PANEL_KIND ? &none : &panel)
        || (PANEL_KIND && install(&handle, &discovered, 0, &panel))
        || load(0, image, 0, shell, shell_end - shell, &child)
        || handle_protocol(image, &loaded_image, &ours)
        || handle_protocol(child, &loaded_image, &its)) {
        text("\r\npanel: failed\r\n");
        return 1;
    }
    AT(void *, its, 0x18) = AT(void *, ours, 0x18);     /* DeviceHandle: where its files are */
    say_mode("the firmware's mode ", gop);
    start(child, 0, 0);
    say_mode("afterwards ", gop);
    return 0x800000000000000eull;                       /* as ratvisor: the next boot option */
}
