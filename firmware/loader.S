/* What makes EDK2's payload a file that ratvisor starts as it starts Linux: a header of Linux's boot protocol, of which only what `load_linux` looks at is true, and at 1 MiB
 * a loader. It is entered in 32-bit protected mode with flat segments, without paging, and with the boot parameters in ESI. It puts the firmware where it is linked, makes
 * tables that map the first 4 GiB as they are, and goes to the firmware's entry in 64-bit mode. FD_BASE, FD_SIZE and FD_ENTRY come from wrap.py. */
    .code32
    .section .setup, "a"
    .org 0x1f1
    .byte 1                                 /* setup_sects: one sector after this one */
    .org 0x1fe
    .word 0xaa55
    .byte 0xeb, 0x66                        /* the header ends at 0x268 */
    .ascii "HdrS"
    .word 0x20c                             /* the protocol's version */
    .org 0x211
    .byte 1                                 /* loaded high */
    .org 0x260
    .long FD_BASE + FD_SIZE - 0x100000      /* init_size: how much from where it is loaded */
    .org 1024

    .text
    .globl start
start:
    cld
    cli
    mov $0x70000, %esp
    /* The firmware, to where it is linked. The two do not overlap (wrap.py looks). */
    mov $(0x100000 + firmware - start), %esi
    mov $FD_BASE, %edi
    mov $(FD_SIZE / 4), %ecx
    rep movsl
    /* Tables: one of the fourth level, one of the third, four of the second with 2 MiB each. */
    mov $0x40000, %edi
    xor %eax, %eax
    mov $(6 * 1024), %ecx
    rep stosl
    movl $0x41003, 0x40000
    movl $0x42003, 0x41000
    movl $0x43003, 0x41008
    movl $0x44003, 0x41010
    movl $0x45003, 0x41018
    mov $0x42000, %edi
    mov $0x83, %eax
    mov $2048, %ecx
1:  mov %eax, (%edi)
    add $0x200000, %eax
    add $8, %edi
    loop 1b
    mov $0x40000, %eax
    mov %eax, %cr3
    mov %cr4, %eax
    or $0x620, %eax                         /* PAE, and SSE as the firmware uses it */
    mov %eax, %cr4
    mov $0xc0000080, %ecx
    rdmsr
    or $0x100, %eax
    wrmsr
    mov %cr0, %eax
    and $~4, %eax
    or $0x80000023, %eax
    mov %eax, %cr0
    lgdt 0x100000 + table - start
    ljmp $8, $(0x100000 + long - start)
    .code64
long:
    mov $16, %eax
    mov %eax, %ds
    mov %eax, %es
    mov %eax, %ss
    mov %eax, %fs
    mov %eax, %gs
    mov $0x6ffd0, %esp
    mov $0x10000, %ecx                      /* the boot parameters, as the first argument that UEFI's calls have */
    mov $FD_ENTRY, %eax
    call *%rax
2:  hlt
    jmp 2b
    .balign 8
gdt:
    .quad 0, 0x00af9b000000ffff, 0x00cf93000000ffff
table:
    .word table - gdt - 1
    .long 0x100000 + gdt - start
    .balign 4096
firmware:
