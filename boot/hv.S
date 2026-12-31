/* ratvisor's assembly layer: everything the hypervisor does that Rattle cannot say.
 *
 * It has six parts. `rv_prepare` is where the UEFI stub, on the bootstrap processor, sets up what
 * all the processors share; then `rv_entry` is where it enters the image on each processor. Each
 * records the state of the firmware on its processor, which becomes that processor's guest.
 * `microcode` has each load its microcode update, if there is one, before the Rattle code starts. The
 * `hw_*` routines are the hardware primitives that the Rattle code imports: each is a privileged
 * instruction or two behind the C calling convention. The host's own tables (paging, segments,
 * interrupts) are data here. The last part is what the Rattle runtime expects of the "libc" it is
 * linked with when it is built as a library: on bare metal that is one thread a processor and
 * nothing more.
 *
 * Each processor has a block of its own (layout.h) for its VMX pages, its records, its stacks and
 * the guest's vector state. A processor finds its block from its stack pointer, or from a pointer
 * into the block, since the blocks are aligned to their size: no processor writes another's.
 * What they share is the image: its code, the host's tables, which rv_prepare writes before any
 * processor enters, and the few words below with which they agree to start and to stop.
 *
 * Nothing here decides anything. The Rattle code decides, and its contracts say what it assumes
 * of each routine.
 */
#include "layout.h"

    .code64

/* What rv_entry records of the firmware (`Launch` in the Rattle code). */
#define LS_RSP          0x00
#define LS_RIP          0x08
#define LS_RFLAGS       0x10
#define LS_CR0          0x18
#define LS_CR3          0x20
#define LS_CR4          0x28
#define LS_GDTR_BASE    0x30
#define LS_GDTR_LIMIT   0x38
#define LS_IDTR_BASE    0x40
#define LS_IDTR_LIMIT   0x48
#define LS_CS           0x50
#define LS_SS           0x58
#define LS_DS           0x60
#define LS_ES           0x68
#define LS_FS           0x70
#define LS_GS           0x78
#define LS_TR           0x80                    /* selector, base, limit, access rights */
#define LS_LDTR         0xa0                    /* the same four */
#define LS_QUADS        24

/* The guest's general registers while the host runs (`GuestRegs` in the Rattle code). The rest of
 * the guest's state is in the VMCS, but for XCR0 and the vector registers, which no VMCS holds. */
#define R_RAX           0x00
#define R_RCX           0x08
#define R_RDX           0x10
#define R_RBX           0x18
#define R_RBP           0x20
#define R_RSI           0x28
#define R_RDI           0x30
#define R_R8            0x38
#define R_R9            0x40
#define R_R10           0x48
#define R_R11           0x50
#define R_R12           0x58
#define R_R13           0x60
#define R_R14           0x68
#define R_R15           0x70
#define R_XCR0          0x78
#define R_QUADS         16

/* A processor's records, in the data page of its block. */
#define D_TSS           (CPU_DATA + 0x000)      /* its task segment: 0x68 bytes */
#define D_RECORD        (CPU_DATA + 0x080)      /* the Rattle runtime's thread record: 6 quads */
#define D_LAUNCH        (CPU_DATA + 0x100)      /* `Launch`: LS_QUADS quads */
#define D_REGS          (CPU_DATA + 0x200)      /* `GuestRegs`: R_QUADS quads */
#define D_XCR0          (CPU_DATA + 0x280)      /* the host's XCR0 */
#define D_FW_RSP        (CPU_DATA + 0x288)      /* the firmware's stack pointer, to return to it */
#define D_FW_GDTR       (CPU_DATA + 0x290)      /* scratch for SGDT: 10 bytes */
#define D_FW_IDTR       (CPU_DATA + 0x2a0)      /* scratch for SIDT: 10 bytes */
#define D_INDEX         (CPU_DATA + 0x2b0)      /* the processor's number, from the stub */
#define D_HOST_RSP      (CPU_DATA + 0x2b8)      /* the host's stack pointer last written to the VMCS */
#define D_LAYOUT        (CPU_DATA + 0x2c0)      /* `Layout`: 11 quads */

#define D_UCODE         (CPU_DATA + 0x320)      /* `Seen` in rv_microcode, as it was at the start: 6 longs */
#define D_UCODE_NOW     (CPU_DATA + 0x338)      /* the same, now */
#define D_UCODE_FOUND   (CPU_DATA + 0x350)      /* `Found` there: 4 longs */
#define SEEN_SIGNATURE  12
#define SEEN_PLATFORM   16
#define SEEN_REVISION   20

/* In a task segment: the two stacks of the interrupt table, and where its I/O map would be. */
#define TSS_IST1        0x24
#define TSS_IST2        0x2c
#define TSS_IOMAP       0x66

#define HOST_CS         0x08
#define HOST_DS         0x10
#define HOST_TR         0x18

/* How long the bootstrap processor waits for the others to say whether they are ready, in ticks
 * of the time stamp counter: some seconds at the frequencies that processors have. */
#define AGREE_TICKS     10000000000

/* The interrupt command that sends INIT to every processor but the one that sends it: delivery
 * mode INIT (5), assert, to all excluding self. */
#define INIT_OTHERS     0x000c4500

/* ------------------------------------------------------------------------------------------------
 * Set-up, once, from the UEFI stub on the bootstrap processor, before any processor enters:
 * rv_prepare(count, bsp, size), in the C calling convention. `count` processors will enter, by
 * the numbers 0 to count - 1, of which `bsp` is the bootstrap processor's, and the stub has
 * reserved `size` bytes at RV_BASE: a whole number of 2 MiB pages, as layout.h says, with RV_WORK
 * bytes more if it is to have a shell. It returns
 * 0, or 1 if the numbers do not fit, and then no processor may enter.
 * ---------------------------------------------------------------------------------------------- */
    .section .text.entry, "ax"
    .globl rv_entry, rv_prepare
rv_prepare:
    push %rbx
    test %rdi, %rdi                             /* the numbers have to fit what layout.h allows */
    jz prepare_refused
    cmp $RV_MAX_CPUS, %rdi
    ja prepare_refused
    cmp %rdi, %rsi
    jae prepare_refused
    imul $RV_CPU_BLOCK, %rdi, %rax
    add $RV_IMAGE_MAX, %rax
    cmp %rax, %rdx
    jb prepare_refused
    test $0x1fffff, %rdx
    jnz prepare_refused
    mov $(RV_SIZE_FOR(RV_MAX_CPUS) + RV_WORK), %r9d
    cmp %r9, %rdx
    ja prepare_refused
    add $RV_WORK, %rax                          /* the volumes' memory, if there is room for it */
    cmp %rax, %rdx
    jb 1f
    movabs $(RV_BASE - RV_WORK), %rax
    add %rdx, %rax
    movabs $area_memory, %r9
    mov %rax, (%r9)
1:
    movabs $cpu_count, %rax
    mov %rdi, (%rax)
    movabs $bsp_index, %rax
    mov %rsi, (%rax)
    movabs $region_size, %rax
    mov %rdx, (%rax)
    movabs $pool, %rax                          /* the memory for virtual machines, in GiB */
    mov %rcx, (%rax)
    mov %r8, 8(%rax)

    /* The host's paging maps the region to itself, in 2 MiB pages. */
    movabs $host_pd, %rdi
    mov $((RV_BASE >> 21) & 511), %ecx
    movabs $(RV_BASE + 0x83), %rax              /* present, writable, 2 MiB */
    shr $21, %rdx
1:  mov %rax, (%rdi,%rcx,8)
    add $0x200000, %rax
    inc %ecx
    dec %rdx
    jnz 1b

    /* And the page of the local APIC's registers, uncached, with which one processor stops the
     * others (stop_machine). The guest cannot move them: the bitmap of MSRs keeps it from
     * IA32_APIC_BASE. In x2APIC mode they are MSRs, and nothing is mapped. */
    mov $0x1b, %ecx
    rdmsr
    shl $32, %rdx
    or %rdx, %rax
    test $0x800, %eax                           /* the APIC is on */
    jz 3f
    test $0x400, %eax                           /* in x2APIC mode */
    jnz 3f
    movabs $0x000ffffffffff000, %rdx
    and %rdx, %rax                              /* the base */
    mov %rax, %rdx
    shr $30, %rdx                               /* its gigabyte */
    cmp $512, %rdx                              /* host_pml4 maps only the first 512 GiB */
    jae 3f
    mov %rax, %rcx
    shr $21, %rcx
    and $511, %ecx
    and $~0x1fffff, %rax
    or $0x9b, %rax                              /* present, writable, PWT, PCD, 2 MiB */
    cmp $(RV_BASE >> 30), %rdx
    jne 2f
    movabs $host_pd, %rdi                       /* the region's own gigabyte, where its pages */
    mov %rax, (%rdi,%rcx,8)                     /* are RAM, and the APIC's page is not */
    jmp 3f
2:  movabs $host_pd_apic, %rdi
    mov %rax, (%rdi,%rcx,8)
    movabs $host_pdpt, %rdi
    movabs $(host_pd_apic + 0x03), %rax
    mov %rax, (%rdi,%rdx,8)
3:

    /* And the 2 MiB with the registers of the units that translate the devices' addresses, which
     * the stub found in the fourth gigabyte, uncached, as the APIC's page, in whose table they
     * are. Without that table there are none for ratvisor to use. */
    movabs $rv_dma, %r8
    cmpq $0, 16(%r8)
    je 3f
    movabs $host_pdpt, %rdi
    movabs $(host_pd_apic + 0x03), %rax
    cmp 24(%rdi), %rax
    je 2f
    movq $0, 16(%r8)
    jmp 3f
2:  movabs $host_pd_apic, %rdi
    mov 0(%r8), %rax
    shr $9, %rax
    mov %eax, %ecx
    and $511, %ecx
    shl $21, %rax
    or $0x9b, %rax
    mov %rax, (%rdi,%rcx,8)
3:

    /* The host's interrupt table: gate n enters stub n. An NMI is taken on a stack of its own
     * (IST1), so that it leaves the stack of the code that it interrupts alone, red zone and all;
     * a double fault and a machine check on another (IST2), so that they can still be reported.
     * Each processor's task segment says where its own two stacks are. */
    movabs $host_idt, %rdi
    movabs $fault_stubs, %rax
    mov $256, %ecx
1:  mov %rax, %rdx
    mov %dx, 0(%rdi)
    movw $HOST_CS, 2(%rdi)
    movw $0x8e00, 4(%rdi)
    cmp $(256 - 2), %ecx
    jne 2f
    movw $0x8e01, 4(%rdi)
2:  cmp $(256 - 8), %ecx
    je 3f
    cmp $(256 - 18), %ecx
    jne 4f
3:  movw $0x8e02, 4(%rdi)
4:  shr $16, %rdx
    mov %dx, 6(%rdi)
    shr $16, %rdx
    mov %edx, 8(%rdi)
    movl $0, 12(%rdi)
    add $16, %rdi
    add $16, %rax
    dec %ecx
    jnz 1b

    /* The Rattle runtime's constructors, which only set its globals: before any processor runs
     * Rattle code. */
    movabs $__init_array_start, %rbx
1:  movabs $__init_array_end, %rax
    cmp %rax, %rbx
    jae 2f
    call *(%rbx)
    add $8, %rbx
    jmp 1b
2:  push %r15                                  /* the screen, for the host's page tables */
    call map_screen
    call map_pool
    call map_nvme
    pop %r15
    xor %eax, %eax
    pop %rbx
    ret
prepare_refused:
    mov $1, %eax
    pop %rbx
    ret

/* ------------------------------------------------------------------------------------------------
 * Entry from the UEFI stub, on each processor once rv_prepare has run: rv_entry(index, flags), in the C
 * calling convention, on the firmware's stack and tables, where `index` is the processor's number.
 * It returns only if the hypervisor did not start, with the reason in rax; the firmware is then
 * as it was. When the hypervisor starts, the caller instead finds itself running as the guest, as
 * if this call had returned 0. The second argument, `flags`, is 1 on the bootstrap processor if
 * the stub has the shell, or 0. The processors start together or not at all (`agree`).
 * ---------------------------------------------------------------------------------------------- */
rv_entry:
    pushfq
    cli
    push %rbx
    push %rbp
    push %r12
    push %r13
    push %r14
    push %r15
    movabs $cpu_count, %rax
    cmp (%rax), %rdi
    mov $RV_BAD_INDEX, %eax
    jae back_to_firmware
    mov %rdi, %r12
    shl $RV_CPU_SHIFT, %r12
    movabs $RV_CPU_BASE, %rax
    add %rax, %r12                              /* r12: this processor's block, from here on */
    mov %rdi, D_INDEX(%r12)
    mov %rsi, (D_REGS + R_R10)(%r12)            /* the flags, for rv_main: see WITH_SHELL there */
    mov %rsp, D_FW_RSP(%r12)

    /* The Rattle code is compiled for processors with AVX2, BMI1 and BMI2, and its runtime copies
     * memory with AVX, so the host needs them and the vector registers: refuse a processor
     * without them before any Rattle code runs, or one with more vector state than there is room
     * to keep the guest's in. */
    xor %eax, %eax
    xor %ecx, %ecx
    cpuid
    cmp $0xd, %eax                              /* the leaves asked below are there */
    mov $RV_NO_VECTORS, %eax
    jb refused_early
    mov $1, %eax
    xor %ecx, %ecx
    cpuid
    and $0x14000000, %ecx                       /* XSAVE and AVX */
    cmp $0x14000000, %ecx
    mov $RV_NO_VECTORS, %eax
    jne refused_early
    mov $7, %eax
    xor %ecx, %ecx
    cpuid
    and $0x128, %ebx                            /* BMI1, AVX2, BMI2 */
    cmp $0x128, %ebx
    mov $RV_NO_VECTORS, %eax
    jne refused_early
    mov $0xd, %eax
    xor %ecx, %ecx
    cpuid
    cmp $RV_XSAVE_BYTES, %ecx                   /* the size with every supported state on */
    mov $RV_VECTORS_TOO_BIG, %eax
    ja refused_early

    /* The guest starts where this call returns, with the registers that the caller may rely on. */
    lea D_LAUNCH(%r12), %rbx
    lea 0x40(%rsp), %rax
    mov %rax, LS_RSP(%rbx)
    mov 0x38(%rsp), %rax
    mov %rax, LS_RIP(%rbx)
    mov 0x30(%rsp), %rax
    mov %rax, LS_RFLAGS(%rbx)
    mov %cr0, %rax
    mov %rax, LS_CR0(%rbx)
    mov %cr3, %rax
    mov %rax, LS_CR3(%rbx)
    mov %cr4, %rax
    mov %rax, LS_CR4(%rbx)
    lea D_FW_GDTR(%r12), %rax
    sgdt (%rax)
    movzwl (%rax), %ecx
    mov %rcx, LS_GDTR_LIMIT(%rbx)
    mov 2(%rax), %rcx
    mov %rcx, LS_GDTR_BASE(%rbx)
    lea D_FW_IDTR(%r12), %rax
    sidt (%rax)
    movzwl (%rax), %ecx
    mov %rcx, LS_IDTR_LIMIT(%rbx)
    mov 2(%rax), %rcx
    mov %rcx, LS_IDTR_BASE(%rbx)
    xor %eax, %eax
    mov %cs, %ax
    mov %rax, LS_CS(%rbx)
    mov %ss, %ax
    mov %rax, LS_SS(%rbx)
    mov %ds, %ax
    mov %rax, LS_DS(%rbx)
    mov %es, %ax
    mov %rax, LS_ES(%rbx)
    mov %fs, %ax
    mov %rax, LS_FS(%rbx)
    mov %gs, %ax
    mov %rax, LS_GS(%rbx)
    xor %eax, %eax
    str %ax
    lea LS_TR(%rbx), %rdi
    mov $0xffff, %r8d                           /* with no task register loaded: as after reset, */
    mov $0x8b, %r9d                             /* but of the type that a 64-bit guest must have */
    call system_segment
    xor %eax, %eax
    sldt %ax
    lea LS_LDTR(%rbx), %rdi
    xor %r8d, %r8d
    mov $0x10000, %r9d                          /* with no LDT loaded: unusable */
    call system_segment

    lea D_REGS(%r12), %rdi
    mov 0x28(%rsp), %rax
    mov %rax, R_RBX(%rdi)
    mov 0x20(%rsp), %rax
    mov %rax, R_RBP(%rdi)
    mov 0x18(%rsp), %rax
    mov %rax, R_R12(%rdi)
    mov 0x10(%rsp), %rax
    mov %rax, R_R13(%rdi)
    mov 0x08(%rsp), %rax
    mov %rax, R_R14(%rdi)
    mov 0x00(%rsp), %rax
    mov %rax, R_R15(%rdi)

    /* Make the vector registers usable by the host, and put the firmware's values aside. */
    mov %cr0, %rax
    and $~0xc, %rax                             /* EM, TS */
    mov %rax, %cr0
    mov %cr4, %rax
    or $0x40200, %rax                           /* OSFXSR, OSXSAVE */
    mov %rax, %cr4
    xor %ecx, %ecx
    xgetbv
    shl $32, %rdx
    or %rdx, %rax
    mov %rax, R_XCR0(%rdi)
    call vectors_to_host

    /* This processor's stack. The word at its top holds the limit that Rattle code checks its
     * frames against. */
    lea (CPU_STACK_TOP - 8)(%r12), %rax
    lea CPU_STACK_LIMIT(%r12), %rcx
    mov %rcx, (%rax)
    lea -8(%rax), %rsp

    /* The thread's record, as the runtime's entry code lays it out: locals, stack, spare, mapped,
     * own stack, open. It is what pthread_getspecific returns. The Rattle code has no thread
     * locals (build.sh checks that no instruction addresses them), so all processors share their
     * section, at its own address: the locals' offset is 0. */
    lea D_RECORD(%r12), %rcx
    movq $0, 0(%rcx)
    mov %rax, 8(%rcx)
    movq $0, 16(%rcx)
    movq $0, 24(%rcx)
    mov %rax, 32(%rcx)
    movq $0, 40(%rcx)

    /* The task segment, of which a VM exit loads only the base: the interrupt stacks, and no I/O
     * map. The rest of it is zero, as the stub left the block. */
    lea (CPU_NMI_STACK + 4096)(%r12), %rax
    mov %rax, (D_TSS + TSS_IST1)(%r12)
    lea (CPU_FAULT_STACK + 4096)(%r12), %rax
    mov %rax, (D_TSS + TSS_IST2)(%r12)
    movw $0x68, (D_TSS + TSS_IOMAP)(%r12)

    /* `Layout`: the whole region, which every processor's EPT leaves out, and this processor's
     * pages and task segment. */
    lea D_LAYOUT(%r12), %rcx
    movabs $RV_BASE, %rax
    mov %rax, 0(%rcx)
    movabs $region_size, %rax
    mov (%rax), %rax
    mov %rax, 8(%rcx)
    mov %r12, 16(%rcx)
    movabs $host_pml4, %rax
    mov %rax, 24(%rcx)
    movabs $host_gdt, %rax
    mov %rax, 32(%rcx)
    movabs $host_idt, %rax
    mov %rax, 40(%rcx)
    lea D_TSS(%r12), %rax
    mov %rax, 48(%rcx)
    movabs $pool, %rax
    mov (%rax), %rdx
    mov %rdx, 56(%rcx)
    mov 8(%rax), %rdx
    mov %rdx, 64(%rcx)
    movabs $rv_dma, %rax                        /* the IOMMU's registers */
    mov 0(%rax), %rdx
    mov %rdx, 72(%rcx)
    mov 8(%rax), %rdx
    mov %rdx, 80(%rcx)

    call microcode                              /* before the Rattle code reads anything of the processor */

    /* rv_main(hw, layout, launch, regs). The token has no size; any address will do. */
    mov %r12, %rdi
    lea D_LAYOUT(%r12), %rsi
    lea D_LAUNCH(%r12), %rdx
    lea D_REGS(%r12), %rcx
    call rv_main

    /* It returned, so there is no guest to go back to. From 0x100 on, a guest may have run and
     * the firmware's state may be gone: stop the machine (0x105, VMCLEAR or VMXOFF refused, can
     * also come before any guest has run). Below that no guest has run, on any processor: undo
     * what this code changed, and return to the firmware, unless another processor is stopping
     * the machine. */
    cmp $0x100, %rax
    jae stopped
    mov %rax, %r13
    lea D_REGS(%r12), %rdi
    call vectors_to_guest
    lea D_LAUNCH(%r12), %rbx
    mov LS_CR4(%rbx), %rcx
    mov %rcx, %cr4
    mov LS_CR0(%rbx), %rcx
    mov %rcx, %cr0
    mov D_FW_RSP(%r12), %rsp
    mov %r13, %rax
back_to_firmware:
    movabs $stopping, %rdx                      /* another processor is stopping the machine: */
    cmpl $0, (%rdx)                             /* this one stops too, rather than go on in */
    jne hw_stop                                 /* the firmware */
    pop %r15
    pop %r14
    pop %r13
    pop %r12
    pop %rbp
    pop %rbx
    popfq
    ret

/* A refusal before any Rattle code ran: the others are told, so that none of them starts. */
refused_early:
    mov %eax, %r13d
    movabs $ucode_turn, %rdx                    /* nor do they wait for this one's microcode */
    movl $-1, (%rdx)
    xor %edi, %edi
    mov D_INDEX(%r12), %rsi
    call agree
    mov %r13d, %eax
    jmp back_to_firmware

stopped:
    mov %rax, %r13
    call stop_first
    jnz hw_stop
    lea stopped_text(%rip), %rsi
    call put_text
    mov %r13, %rdi
    call put_hex
    lea stopped_on_text(%rip), %rsi
    call put_text
    mov $1, %eax
    cpuid
    shr $24, %ebx                               /* this processor's initial APIC ID */
    mov %rbx, %rdi
    call put_hex
    lea newline_text(%rip), %rsi
    call put_text
    mov %r13, %rsi                              /* rv_stopped(hw, code, APIC ID) */
    mov %rbx, %rdx
    mov %rsp, %rdi                              /* the token has no size; any address will do */
    and $-16, %rsp
    call rv_stopped
    jmp stop_machine

/* system_segment: what the firmware's descriptor table says of the selector in eax, as the
 * selector, base, limit and access rights that a VMCS holds, to the four quads at rdi. For a null
 * selector the limit and rights are those in r8 and r9. rbx is the launch state. */
system_segment:
    mov %rax, 0(%rdi)
    test $0xfff8, %eax
    jnz 1f
    movq $0, 8(%rdi)
    mov %r8, 16(%rdi)
    mov %r9, 24(%rdi)
    ret
1:  and $0xfff8, %eax
    add LS_GDTR_BASE(%rbx), %rax
    movzwl 0(%rax), %ecx                        /* limit 15:0 */
    movzbl 6(%rax), %edx
    mov %edx, %esi
    and $0x0f, %edx
    shl $16, %edx
    or %edx, %ecx                               /* limit 19:16 */
    test $0x80, %esi
    jz 2f
    shl $12, %ecx                               /* in pages */
    or $0xfff, %ecx
2:  mov %rcx, 16(%rdi)
    movzbl 5(%rax), %edx                        /* type, S, DPL, P */
    and $0xf0, %esi
    shl $8, %esi
    or %esi, %edx                               /* AVL, L, D/B, G */
    mov %rdx, 24(%rdi)
    movzwl 2(%rax), %ecx                        /* base 15:0 */
    movzbl 4(%rax), %edx
    shl $16, %edx
    or %edx, %ecx                               /* base 23:16 */
    movzbl 7(%rax), %edx
    shl $24, %edx
    or %edx, %ecx                               /* base 31:24 */
    mov 8(%rax), %edx
    shl $32, %rdx
    or %rdx, %rcx                               /* base 63:32 */
    mov %rcx, 8(%rdi)
    ret

/* ------------------------------------------------------------------------------------------------
 * The processors' agreement. Each processor says whether it is ready to enter its guest; the
 * bootstrap processor decides, once all have come or one is not ready, or when time is up, and
 * the others wait for its decision. They go together only if every processor that the stub
 * counted came ready: otherwise none goes, and each returns to the firmware, so that no processor
 * is left running the firmware outside VMX while others run it as a guest. With one processor
 * there is no one to wait for.
 *
 * agree(ready in edi, index in rsi) -> eax: 0 not to go, 1 to go with the others, 2 to go alone.
 * Changes rax, rcx, rdx, r8 to r11.
 * ---------------------------------------------------------------------------------------------- */
    .text
agree:
    and $1, %edi
    movabs $cpu_count, %r8
    mov (%r8), %r8
    cmp $1, %r8
    jne 1f
    lea (%rdi,%rdi), %eax                       /* alone */
    ret
1:  movabs $agree_ready, %r9
    movabs $agree_failed, %r10
    movabs $agree_decision, %r11
    test %edi, %edi
    jnz 2f
    lock incl (%r10)                            /* not ready: none goes */
    movabs $bsp_index, %rax
    cmp (%rax), %rsi
    jne 9f
    jmp 7f                                      /* the bootstrap processor says so at once */
2:  lock incl (%r9)
    movabs $bsp_index, %rax
    cmp (%rax), %rsi
    jne 5f
    rdtsc
    shl $32, %rdx
    or %rdx, %rax
    mov %rax, %rcx                              /* when the wait began */
3:  cmpl $0, (%r10)
    jne 7f                                      /* one is not ready */
    cmp %r8d, (%r9)
    je 6f                                       /* all have come, ready */
    pause
    rdtsc
    shl $32, %rdx
    or %rdx, %rax
    sub %rcx, %rax
    movabs $AGREE_TICKS, %rdx
    cmp %rdx, %rax
    jb 3b
    jmp 7f                                      /* time is up */
5:  mov (%r11), %eax                            /* the others wait for the decision */
    test %eax, %eax
    jnz 8f
    pause
    jmp 5b
6:  mov $1, %eax                                /* go */
    xchg %eax, (%r11)
    mov $1, %eax
    ret
7:  mov $2, %eax                                /* do not go */
    xchg %eax, (%r11)
9:  xor %eax, %eax
    ret
8:  cmp $1, %eax
    sete %al
    movzbl %al, %eax
    ret

/* ------------------------------------------------------------------------------------------------
 * The processors' microcode, before rv_main, so that everything that the Rattle code reads of a processor
 * is of its new one. (What rv_entry asked before, whether it has XSAVE, AVX2 and the like and how much room its
 * registers need, was of the old one.) The Rattle code (rv_microcode) says which update of the file it is to load, and what
 * is said of it; this reads the MSRs and writes them. Intel's SDM (Vol. 3A, "Microcode Update
 * Facilities") asks that no two processors of a core load one at the same time, and while one loads,
 * the others had better do nothing: so all of them come together first, as many as the stub counted,
 * and each then has its turn, by its number, while the others wait here. When all have had one, each has a
 * second, in which it only reads its revision: a later turn of its core's other processor may have changed
 * it. What is said at the end is of these. The turn is 0 until all have come, and -1 if one does not come in time, or refuses
 * to start: then none loads anything. Without a file nobody waits. Once all have come, nobody waits with a limit:
 * a processor that never comes back from its load stops the start here.
 *
 * microcode: r12 is the processor's block, and rsp is aligned but for the return address. Changes
 * what a call may. It is kept behind the tables (hv.ld), where there is room: like all of the image it
 * runs from there.
 * ---------------------------------------------------------------------------------------------- */
    .section .microcode, "awx"
microcode:
    push %rbx
    push %rbp
    push %r13
    lea D_UCODE(%r12), %rdi
    call see_microcode
    movabs $ucode_turn, %rbx
    movabs $rv_ucode, %r13                      /* the file's address, and how many bytes it has */
    mov D_INDEX(%r12), %ebp
    inc %ebp                                    /* this processor's turn */
    cmpq $0, 8(%r13)
    je 6f
    lock incl 4(%rbx)                           /* here */
    movabs $bsp_index, %rax
    mov (%rax), %eax
    inc %eax
    cmp %eax, %ebp
    jne 3f
    rdtsc                                       /* the bootstrap processor waits for all of them, */
    shl $32, %rdx                               /* as long as `agree` does */
    lea (%rax,%rdx), %rcx
    movabs $cpu_count, %r8
1:  mov (%r8), %eax
    cmp %eax, 4(%rbx)
    je 2f
    cmpl $0, (%rbx)
    js 6f
    pause
    rdtsc
    shl $32, %rdx
    or %rdx, %rax
    sub %rcx, %rax
    movabs $AGREE_TICKS, %rdx
    cmp %rdx, %rax
    jb 1b
    movl $-1, (%rbx)
    jmp 6f
2:  movl $1, (%rbx)
3:  mov (%rbx), %eax
    test %eax, %eax
    js 6f
    cmp %ebp, %eax
    je 4f
    pause
    jmp 3b
4:  lea D_UCODE_NOW(%r12), %rdi                 /* its core's other processor may have loaded it */
    call see_microcode
    mov 0(%r13), %rdi                           /* rv_microcode_choose(file, its whole longs, */
    mov 8(%r13), %rdx                           /* its bytes, seen, found) */
    mov %rdx, %rsi
    shr $2, %rsi
    lea D_UCODE_NOW(%r12), %rcx
    lea D_UCODE_FOUND(%r12), %r8
    call rv_microcode_choose
    test %rax, %rax
    jz 5f
    add 0(%r13), %rax                           /* where the update's data are */
    mov %rax, %rdx
    shr $32, %rdx
    mov $0x79, %ecx                             /* IA32_BIOS_UPDT_TRIG */
    wrmsr
    lea D_UCODE_NOW(%r12), %rdi
    call see_microcode
    mov (D_UCODE_NOW + SEEN_REVISION)(%r12), %eax
    cmp D_UCODE_FOUND(%r12), %eax               /* the revision that was loaded */
    je 5f
    movabs $ucode_refused, %rcx
    lock incl (%rcx)
5:  lock incl (%rbx)                            /* the next one's turn */
    movabs $cpu_count, %rcx
    mov (%rcx), %ecx
    lea (%rcx,%rbp), %edx                       /* this processor's second turn */
9:  cmp %edx, (%rbx)
    je 10f
    pause
    jmp 9b
10: lea D_UCODE_NOW(%r12), %rdi
    call see_microcode
    mov (D_UCODE_NOW + SEEN_REVISION)(%r12), %eax
    movabs $ucode_revisions, %rcx
    mov %eax, -4(%rcx,%rbp,4)
    lock incl (%rbx)
    movabs $cpu_count, %rcx
    mov (%rcx), %ecx
    add %ecx, %ecx
7:  cmp %ecx, (%rbx)
    jg 6f
    pause
    jmp 7b
6:  movabs $bsp_index, %rax                     /* the bootstrap processor says what came of it: */
    mov (%rax), %eax
    inc %eax
    cmp %eax, %ebp
    jne 8f
    mov %r12, %rdi                              /* rv_microcode_report(hw, longs, came, seen, found, */
    mov 8(%r13), %rsi                           /* now, revisions, processors, refused) */
    xor %edx, %edx
    cmpl $0, (%rbx)
    setg %dl
    lea D_UCODE(%r12), %rcx
    lea D_UCODE_FOUND(%r12), %r8
    mov (D_UCODE_NOW + SEEN_REVISION)(%r12), %r9d
    push %rax                                   /* for a multiple of 16 */
    movabs $ucode_refused, %rax
    push (%rax)
    movabs $cpu_count, %rax
    push (%rax)
    movabs $ucode_revisions, %rax
    push %rax
    call rv_microcode_report
    add $32, %rsp
8:  pop %r13
    pop %rbp
    pop %rbx
    ret

/* see_microcode: what this processor is, to the `Seen` at rdi. MSRs 0x17, 0x8b and 0x79 as they are
 * used here are Intel's: another vendor's processor may fault, so there they are left alone, and the
 * platform and the revision are 0. Changes rax, rcx, rdx, r8. */
see_microcode:
    push %rbx
    xor %eax, %eax
    xor %ecx, %ecx
    cpuid
    mov %ebx, 0(%rdi)
    mov %edx, 4(%rdi)
    mov %ecx, 8(%rdi)
    mov %edx, %r8d
    movq $0, SEEN_PLATFORM(%rdi)
    xor $0x756e6547, %ebx                       /* "GenuineIntel" */
    xor $0x49656e69, %r8d
    or %r8d, %ebx
    xor $0x6c65746e, %ecx
    or %ecx, %ebx
    mov %ebx, %r8d
    jnz 1f
    mov $0x8b, %ecx                             /* IA32_BIOS_SIGN_ID: 0, then CPUID leaf 1 puts */
    xor %eax, %eax                              /* the revision into its upper half */
    xor %edx, %edx
    wrmsr
1:  mov $1, %eax
    xor %ecx, %ecx
    cpuid
    mov %eax, SEEN_SIGNATURE(%rdi)
    test %r8d, %r8d
    jnz 2f
    mov $0x8b, %ecx
    rdmsr
    mov %edx, SEEN_REVISION(%rdi)
    mov $0x17, %ecx                             /* IA32_PLATFORM_ID, bits 50 to 52 */
    rdmsr
    shr $18, %edx
    and $7, %edx
    mov %edx, SEEN_PLATFORM(%rdi)
2:  pop %rbx
    ret
    .text

/* ------------------------------------------------------------------------------------------------
 * Stopping the machine. The first processor to stop says why and, where the processors agreed to
 * start together, sends INIT to the others: each comes to its host at once, or at its next entry
 * (INIT waits while a processor is in VMX root operation), where the Rattle code finds the
 * machine stopping (hw_stopping) and stops too. A processor that waits for a SIPI takes no INIT
 * exit: it stops at the exit of the next SIPI instead.
 * ---------------------------------------------------------------------------------------------- */

/* stop_first: whether this processor is the first to stop: ZF set if it is. Changes rax, rdx. */
stop_first:
    movabs $stopping, %rdx
    mov $1, %eax
    xchg %eax, (%rdx)
    test %eax, %eax
    ret

/* stop_machine: sends INIT to the other processors, by the local APIC, and stops this one. Only
 * where the processors agreed to start together: otherwise none runs a guest, and INIT would
 * start a processor in the firmware again, the bootstrap processor from its reset vector. Those
 * processors stop on their way back to the firmware instead (back_to_firmware), unless they are
 * there already. */
stop_machine:
    movabs $agree_decision, %rax
    cmpl $1, (%rax)
    jne hw_stop
    mov $0x1b, %ecx
    rdmsr
    test $0x800, %eax                           /* no APIC: nothing to send by */
    jz hw_stop
    test $0x400, %eax
    jnz 1f
    shl $32, %rdx
    or %rdx, %rax
    movabs $0x000ffffffffff000, %rdx
    and %rdx, %rax
    mov %rax, %rcx                              /* only where rv_prepare mapped it */
    shr $30, %rcx
    cmp $512, %rcx
    jae hw_stop
    movl $INIT_OTHERS, 0x300(%rax)              /* the interrupt command register, low half */
    jmp hw_stop
1:  mov $0x830, %ecx                            /* x2APIC: the interrupt command register */
    mov $INIT_OTHERS, %eax
    xor %edx, %edx
    wrmsr
    jmp hw_stop

/* ------------------------------------------------------------------------------------------------
 * The vector registers. No VMCS holds them or XCR0, and the Rattle runtime's code uses them, so
 * the guest's values are put aside whenever the host runs, and the host runs with at least the
 * x87, SSE and AVX states on. Both take the guest's registers in rdi, which are in the block of
 * the processor whose they are, and change rax, rcx, rdx, r8.
 * ---------------------------------------------------------------------------------------------- */
vectors_to_host:
    mov %rdi, %r8
    and $~(RV_CPU_BLOCK - 1), %r8
    mov R_XCR0(%rdi), %rdx
    mov %rdx, %rax
    or $7, %rax
    mov %rax, D_XCR0(%r8)
    cmp %rax, %rdx
    je 1f
    mov %rax, %rdx
    shr $32, %rdx
    xor %ecx, %ecx
    xsetbv
1:  movq $0, CPU_XSAVE + 512(%r8)               /* XSAVE leaves the bits of what is off now as */
    mov $-1, %eax                               /* they were, and XRSTOR would fault for them */
    mov $-1, %edx
    xsave64 CPU_XSAVE(%r8)
    movabs $default_mxcsr, %rcx                 /* the host's floating point is the default, */
    ldmxcsr (%rcx)                              /* whatever the guest left */
    fninit
    ret

vectors_to_guest:
    mov %rdi, %r8
    and $~(RV_CPU_BLOCK - 1), %r8
    mov $-1, %eax
    mov $-1, %edx
    xrstor64 CPU_XSAVE(%r8)
    mov R_XCR0(%rdi), %rax
    cmp D_XCR0(%r8), %rax
    je 1f
    mov %rax, %rdx
    shr $32, %rdx
    xor %ecx, %ecx
    xsetbv
1:  ret

/* ------------------------------------------------------------------------------------------------
 * Hardware primitives. Each takes the hardware token first, which has no size and is not read.
 * Each runs on the stack of the processor that calls it, in its block. The VMX instructions report
 * how they ended: 0 done, 1 failed with no current VMCS (CF), 2 failed with an error number in the
 * current VMCS (ZF).
 * ---------------------------------------------------------------------------------------------- */
    .macro vmx_result
    jc 1f
    jz 2f
    xor %eax, %eax
    ret
1:  mov $1, %eax
    ret
2:  mov $2, %eax
    ret
    .endm

/* hw_out8(hw, port, value) */
    .globl hw_out8
hw_out8:
    mov %esi, %eax
    xchg %eax, %edx
    out %al, %dx
    ret

/* hw_in8(hw, port) -> value */
    .globl hw_in8
hw_in8:
    mov %esi, %edx
    xor %eax, %eax
    in %dx, %al
    ret

/* hw_stop(hw): never returns. An NMI wakes the processor, and host_fault sends it back here. */
    .globl hw_stop
hw_stop:
    cli
1:  hlt
    jmp 1b

/* hw_cpuid(hw, leaf, subleaf, out): out[0..4] = eax, ebx, ecx, edx */
    .globl hw_cpuid
hw_cpuid:
    push %rbx
    mov %rcx, %r8
    mov %esi, %eax
    mov %edx, %ecx
    cpuid
    mov %eax, 0(%r8)
    mov %ebx, 4(%r8)
    mov %ecx, 8(%r8)
    mov %edx, 12(%r8)
    pop %rbx
    ret

/* hw_rdmsr(hw, index) -> value */
    .globl hw_rdmsr
hw_rdmsr:
    mov %esi, %ecx
    rdmsr
    shl $32, %rdx
    mov %eax, %eax
    or %rdx, %rax
    ret

/* hw_wrmsr(hw, index, value) */
    .globl hw_wrmsr
hw_wrmsr:
    mov %esi, %ecx
    mov %edx, %eax
    shr $32, %rdx
    wrmsr
    ret

/* hw_read_cr0(hw), hw_read_cr4(hw), hw_read_dr7(hw) -> value */
    .globl hw_read_cr0, hw_read_cr4, hw_read_dr7
hw_read_cr0:
    mov %cr0, %rax
    ret
hw_read_cr4:
    mov %cr4, %rax
    ret
hw_read_dr7:
    mov %dr7, %rax
    ret

/* hw_write_cr0(hw, value), hw_write_cr4(hw, value) */
    .globl hw_write_cr0, hw_write_cr4
hw_write_cr0:
    mov %rsi, %cr0
    ret
hw_write_cr4:
    mov %rsi, %cr4
    ret

/* hw_store_page(hw, page, entries): the 512 entries become the page of that number in the calling
 * processor's block, which the processor reads: a VMXON region, a VMCS before it is loaded, a
 * bitmap or an EPT table. */
    .globl hw_store_page
hw_store_page:
    cmp $RV_PAGE_COUNT, %rsi
    jae 1f
    shl $12, %rsi
    mov %rsp, %rdi
    and $~(RV_CPU_BLOCK - 1), %rdi
    add %rsi, %rdi
    mov %rdx, %rsi
    mov $512, %ecx
    rep movsq
    ret
1:  ud2

/* hw_agree(hw, ready) -> 0, 1 or 2: `agree`, for the calling processor. */
    .globl hw_agree
hw_agree:
    mov %esi, %edi
    mov %rsp, %rsi
    and $~(RV_CPU_BLOCK - 1), %rsi
    mov D_INDEX(%rsi), %rsi
    jmp agree

/* hw_stopping(hw) -> 1 if a processor is stopping the machine, else 0. */
    .globl hw_stopping
hw_stopping:
    movabs $stopping, %rax
    mov (%rax), %eax
    ret

/* hw_wait(hw, cycles): returns once the time-stamp counter has counted `cycles` more. */
    .globl hw_wait
hw_wait:
    rdtsc
    shl $32, %rdx
    or %rax, %rdx
    mov %rdx, %rcx                              /* when the wait began */
1:  pause
    rdtsc
    shl $32, %rdx
    or %rax, %rdx
    sub %rcx, %rdx
    cmp %rsi, %rdx
    jb 1b
    ret

/* hw_hold_serial(hw), hw_free_serial(hw): the serial port for one processor's line at a time.
 * serial_held holds the holder's mark, its index + 1, or 0. A processor waits for the port for a
 * time, not for ever, and then takes it over: one that stopped while it held the port leaves it
 * to the others. Only the holder frees it, so a processor whose hold was taken over does not
 * free the port under the processor that took it. */
    .globl hw_hold_serial, hw_free_serial
hw_hold_serial:
    call serial_mark
    mov $100000000, %ecx
1:  xor %eax, %eax
    lock cmpxchg %r8d, (%rdx)
    jz 2f
    pause
    dec %ecx
    jnz 1b
    xchg %r8d, (%rdx)                           /* held too long: take it over */
2:  ret
hw_free_serial:
    call serial_mark
    mov %r8d, %eax
    xor %ecx, %ecx
    lock cmpxchg %ecx, (%rdx)                   /* only if this processor holds it */
    ret
/* serial_mark: this processor's mark in r8d, and serial_held's address in rdx. The stack is in
 * the processor's block. Changes rax. */
serial_mark:
    mov %rsp, %rax
    and $~(RV_CPU_BLOCK - 1), %rax
    mov D_INDEX(%rax), %r8
    inc %r8d
    movabs $serial_held, %rdx
    ret

/* hw_vmxon(hw, region), hw_vmclear(hw, region), hw_vmptrld(hw, region) -> result */
    .globl hw_vmxon, hw_vmclear, hw_vmptrld
hw_vmxon:
    push %rsi
    vmxon (%rsp)
    pop %rsi
    vmx_result
hw_vmclear:
    push %rsi
    vmclear (%rsp)
    pop %rsi
    vmx_result
hw_vmptrld:
    push %rsi
    vmptrld (%rsp)
    pop %rsi
    vmx_result

/* hw_vmxoff(hw) -> result */
    .globl hw_vmxoff
hw_vmxoff:
    vmxoff
    vmx_result

/* hw_vmwrite(hw, field, value) -> result */
    .globl hw_vmwrite
hw_vmwrite:
    vmwrite %rdx, %rsi
    vmx_result

/* hw_vmread(hw, field, out) -> result, with the field's value in *out */
    .globl hw_vmread
hw_vmread:
    xor %eax, %eax                              /* a failed read gives 0 */
    vmread %rsi, %rax
    mov %rax, (%rdx)
    vmx_result

/* hw_vmenter(hw, regs, launched) -> result
 *
 * Enters the guest with the registers of `regs`, by VMLAUNCH or, once launched, VMRESUME. It
 * returns 0 after the next VM exit, with the guest's registers back in `regs`; 1 or 2 mean that
 * the entry failed. It names itself as the host's stack and instruction pointers, so an exit
 * comes back here as if from a call: the instruction pointer once, before VMLAUNCH, and the stack
 * pointer whenever it is not the one that it wrote last (a VMWRITE takes time, and between INIT
 * and SIPI time counts). Before VMLAUNCH it also invalidates the EPT's translations of every
 * context, so that none from before VMX was on is left. */
    .globl hw_vmenter, hw_vmenter_vm
hw_vmenter:
hw_vmenter_vm:                                  /* the same, for a virtual machine */
    push %rbx
    push %rbp
    push %r12
    push %r13
    push %r14
    push %r15
    push %rsi
    mov %rdx, %rbx
    mov %rsi, %rdi
    call vectors_to_guest
    mov %rsp, %r12
    and $~(RV_CPU_BLOCK - 1), %r12              /* this processor's block */
    test %rbx, %rbx
    jnz 1f
    push $0                                     /* INVEPT's descriptor: no EPTP is needed */
    push $0
    mov $2, %eax                                /* every context */
    invept (%rsp), %rax
    lea 16(%rsp), %rsp                          /* which keeps the flags */
    jbe entry_refused
    mov $0x6c16, %eax                           /* host RIP */
    movabs $vmexit_return, %rcx
    vmwrite %rcx, %rax
    jbe entry_refused
    movq $0, D_HOST_RSP(%r12)                   /* the VMCS may be new: write it below */
1:  cmp D_HOST_RSP(%r12), %rsp
    je 2f
    mov $0x6c14, %eax                           /* host RSP */
    vmwrite %rsp, %rax
    jbe entry_refused
    mov %rsp, D_HOST_RSP(%r12)
2:  cmp $0, %rbx                                /* none of the moves below changes the flags */
    mov (%rsp), %rax
    mov R_RCX(%rax), %rcx
    mov R_RDX(%rax), %rdx
    mov R_RBX(%rax), %rbx
    mov R_RBP(%rax), %rbp
    mov R_RSI(%rax), %rsi
    mov R_RDI(%rax), %rdi
    mov R_R8(%rax), %r8
    mov R_R9(%rax), %r9
    mov R_R10(%rax), %r10
    mov R_R11(%rax), %r11
    mov R_R12(%rax), %r12
    mov R_R13(%rax), %r13
    mov R_R14(%rax), %r14
    mov R_R15(%rax), %r15
    mov R_RAX(%rax), %rax
    jne 3f
    vmlaunch
    jmp entry_refused
3:  vmresume
entry_refused:                                  /* with CF or ZF set, which the moves keep */
    mov $2, %ebx
    mov $1, %ecx
    cmovc %ecx, %ebx
    mov (%rsp), %rdi
    call vectors_to_host
    mov %ebx, %eax
    pop %rsi
    pop %r15
    pop %r14
    pop %r13
    pop %r12
    pop %rbp
    pop %rbx
    ret

vmexit_return:                                  /* the stack is as hw_vmenter left it */
    push %rax
    mov 8(%rsp), %rax
    mov %rcx, R_RCX(%rax)
    mov %rdx, R_RDX(%rax)
    mov %rbx, R_RBX(%rax)
    mov %rbp, R_RBP(%rax)
    mov %rsi, R_RSI(%rax)
    mov %rdi, R_RDI(%rax)
    mov %r8, R_R8(%rax)
    mov %r9, R_R9(%rax)
    mov %r10, R_R10(%rax)
    mov %r11, R_R11(%rax)
    mov %r12, R_R12(%rax)
    mov %r13, R_R13(%rax)
    mov %r14, R_R14(%rax)
    mov %r15, R_R15(%rax)
    pop %rcx
    mov %rcx, R_RAX(%rax)
    mov %rax, %rdi
    call vectors_to_host
    pop %rsi
    pop %r15
    pop %r14
    pop %r13
    pop %r12
    pop %rbp
    pop %rbx
    xor %eax, %eax
    ret

/* ------------------------------------------------------------------------------------------------
 * Interrupts and exceptions in the host, once the first exit has loaded its interrupt table (until
 * then the firmware's handles them). The host runs with interrupts off and expects none. An NMI
 * is dropped, and is lost to the guest; anything else is a bug in the hypervisor or a machine
 * check: say what and where, and stop the machine.
 * ---------------------------------------------------------------------------------------------- */
    .balign 16
fault_stubs:
    vector = 0
    .rept 256
    .balign 16
    pushq $vector
    jmp host_fault
    vector = vector + 1
    .endr

host_fault:
    cmpq $2, (%rsp)
    jne 1f
    add $8, %rsp
    iretq
1:  call stop_first
    jnz hw_stop                                 /* another processor is stopping the machine */
    mov (%rsp), %r13                            /* the vector, for rv_stopped */
    lea fault_text(%rip), %rsi
    call put_text
    mov $6, %ebx                                /* the vector, then what the processor pushed */
2:  pop %rdi
    call put_hex
    dec %ebx
    jnz 2b
    lea newline_text(%rip), %rsi
    call put_text
    mov $1, %eax
    cpuid
    shr $24, %ebx                               /* this processor's initial APIC ID */
    mov %rbx, %rdx
    mov %r13, %rsi
    or $0x8000, %rsi                            /* a fault's vector, not a stop code */
    mov %rsp, %rdi
    and $-16, %rsp
    call rv_stopped
    jmp stop_machine

/* map_screen: maps the first 4320 rows of the screen (rv_screen), or all of them if fewer, in the
 * host's tables, which otherwise map only the region and the APIC's page: by 2 MiB pages,
 * uncacheable, in a gigabyte's table that is there already or else in host_pd_screen, which
 * serves one gigabyte only. rv_prepare calls it, once. Afterwards rv_screen says only what is
 * mapped: its rows are at most 4320, and a screen that could not be mapped has none, and no width.
 * What it maps, it makes black, through the firmware's tables, which are still in use.
 * Changes rax, rcx, rdx, rsi, rdi, r8, r9, r10, r11, r15. */
map_screen:
    movabs $rv_screen, %r8
    mov (%r8), %r9
    mov 8(%r8), %r10
    test %r9, %r9
    jz 14f
    mov 24(%r8), %rax                           /* rows */
    mov $4320, %ecx
    cmp %rcx, %rax
    cmova %rcx, %rax
    mov %rax, 24(%r8)
    mov 16(%r8), %rcx                           /* no row is shorter than its pixels */
    shl $2, %rcx
    cmp %rcx, %r10
    jb 14f
    imul %r10, %rax
    jo 14f
    mov %rax, %r15                              /* the end of the rows mapped */
    add %r9, %r15
    jc 14f
    mov %r9, %rax
    and $~0x1fffff, %rax                        /* their first 2 MiB */
    xor %r11d, %r11d                            /* host_pd_screen not yet given a gigabyte */
10: mov %rax, %rcx
    shr $30, %rcx
    cmp $512, %rcx
    jae 14f                                     /* past what the host's tables can map */
    movabs $host_pdpt, %rdi
    mov (%rdi,%rcx,8), %rdx
    test %rdx, %rdx
    jnz 11f
    test %r11, %r11
    jnz 14f                                     /* host_pd_screen serves another gigabyte */
    movabs $(host_pd_screen + 0x03), %rdx       /* present, writable */
    mov %rdx, (%rdi,%rcx,8)
    mov $1, %r11d
11: and $~0xfff, %rdx                           /* that gigabyte's table */
    mov %rax, %rcx
    shr $21, %rcx
    and $511, %ecx
    cmpq $0, (%rdx,%rcx,8)
    jne 12f                                     /* mapped already */
    mov %rax, %rsi
    or $0x9b, %rsi                              /* present, writable, PWT, PCD, 2 MiB */
    mov %rsi, (%rdx,%rcx,8)
12: add $0x200000, %rax
    cmp %r15, %rax
    jb 10b
    mov 24(%r8), %rdx                           /* the rows, made black, but not the bytes */
13: mov %r9, %rdi                               /* past each row's pixels */
    mov 16(%r8), %rcx
    xor %eax, %eax
    rep stosl
    add %r10, %r9
    dec %rdx
    jnz 13b
    ret
14: movq $0, 16(%r8)                            /* no screen */
    movq $0, 24(%r8)
    ret

/* map_pool: maps the memory for virtual machines, and the gigabyte before it and the one after it,
 * one of which holds the files that the stub loaded, in the host's tables, by pages of 1 GiB,
 * write-back. A processor without such pages gets no pool. rv_prepare calls it, once. Changes
 * rax, rbx, rcx, rdx, rsi, rdi. */
map_pool:
    movabs $pool, %rsi
    mov $0x80000001, %eax
    cpuid
    test $0x4000000, %edx                       /* pages of 1 GiB */
    jnz 1f
    movq $4, (%rsi)
    movq $4, 8(%rsi)
1:  mov (%rsi), %rcx
    mov 8(%rsi), %rdx
    cmp %rdx, %rcx
    jae 4f                                      /* no pool */
    dec %rcx
    movabs $host_pdpt, %rdi
2:  cmp $512, %rcx
    jae 4f
    cmpq $0, (%rdi,%rcx,8)
    jne 3f                                      /* mapped already */
    mov %rcx, %rax
    shl $30, %rax
    or $0x83, %rax                              /* present, writable, 1 GiB */
    mov %rax, (%rdi,%rcx,8)
3:  inc %rcx
    cmp %rdx, %rcx
    jbe 2b
4:  ret

/* map_nvme: maps the registers of each NVMe drive that the stub found, two pages, and of the network
 * card and the USB controller, 64 KiB each, in the host's
 * tables, uncached, in a gigabyte's table that is there already or else in one of host_pd_nvme. A
 * device whose place is taken by pages of another kind is left to the firmware (0). */
map_nvme:
    movabs $rv_nvme, %r8
    movabs $(host_pd_nvme + 0x03), %r9
    movabs $host_pdpt, %rdi
    mov $6, %r10d                               /* the fifth is rv_nic, and the sixth rv_usb */
1:  mov (%r8), %rax
    test %rax, %rax
    jz 5f
    mov %rax, %rcx
    shr $30, %rcx
    cmp $512, %rcx
    jae 4f
    mov (%rdi,%rcx,8), %rdx
    test %rdx, %rdx
    jnz 2f
    mov %r9, %rdx
    mov %rdx, (%rdi,%rcx,8)
2:  test $0x80, %dl                             /* a page of 1 GiB */
    jnz 4f
    and $~0xfff, %rdx
    mov %rax, %rcx
    shr $21, %rcx
    and $511, %ecx
    and $~0x1fffff, %rax
    or $0x9b, %rax                              /* present, writable, PWT, PCD, 2 MiB */
    mov (%rdx,%rcx,8), %rsi
    test %rsi, %rsi
    jz 3f
    and $~0x60, %rsi                            /* but for accessed and dirty */
    cmp %rax, %rsi
    jne 4f
3:  mov %rax, (%rdx,%rcx,8)
    jmp 5f
4:  movq $0, (%r8)
5:  add $8, %r8
    add $4096, %r9
    dec %r10d
    jnz 1b
    ret

/* hw_dma_units(hw); hw_dma_get(hw, unit, register, wide), hw_dma_put(hw, unit, register, value,
 * wide): the units that translate the devices' addresses. hw_dma_place(hw), and hw_dma_store(hw,
 * layout, config, buses, devices, place): their tables, written back from the caches together with
 * this processor's EPT, 64 bytes at a time. */
    .globl hw_dma_units, hw_dma_get, hw_dma_put, hw_dma_place, hw_dma_store
hw_dma_units:
    movabs $rv_dma, %rax
    mov 16(%rax), %rax
    ret
hw_dma_get:
    movabs $rv_dma, %rax
    add 24(%rax,%rsi,8), %rdx
    test %cl, %cl
    jz 1f
    mov (%rdx), %rax
    ret
1:  mov (%rdx), %eax
    ret
hw_dma_put:
    movabs $rv_dma, %rax
    add 24(%rax,%rsi,8), %rdx
    test %r8b, %r8b
    jz 1f
    mov %rcx, (%rdx)
    ret
1:  mov %ecx, (%rdx)
    ret
hw_dma_place:
    movabs $dma_devices, %rax
    ret
hw_dma_store:
    mov 16(%rsi), %r9                           /* this processor's pages */
    mov %rcx, %rsi
    movabs $dma_buses, %rdi
    mov $512, %ecx
    rep movsq
    mov %r8, %rsi
    movabs $dma_devices, %rdi
    mov $512, %ecx
    rep movsq
    mfence
    movabs $dma_buses, %rax
    mov $128, %ecx
1:  clflush (%rax)
    add $64, %rax
    dec %ecx
    jnz 1b
    lea (RV_PAGE_EPT_PML4 * 4096)(%r9), %rax
    mov $((RV_PAGE_COUNT - RV_PAGE_EPT_PML4) * 64), %ecx
2:  clflush (%rax)
    add $64, %rax
    dec %ecx
    jnz 2b
    mfence
    movabs $dma_buses, %rax
    ret

/* hw_fresh(hw): what no VMCS holds of a guest, as after a reset, so that a virtual machine gets
 * nothing of the guest that was here before. The vector state: with every component on, which the
 * save area has room for, the next XRSTOR gives each its first value. The debug registers, CR2,
 * and the MSRs of SYSCALL and SWAPGS. And the local APIC in x2APIC mode, software-disabled, which
 * masks its local interrupts, with its timer stopped and nothing in service. */
    .globl hw_fresh, hw_ipi, hw_xapic, hw_park
hw_xapic:
    mov $0x1b, %ecx
    rdmsr
    and $~0xc00, %eax
    wrmsr
    or $0x800, %eax
    wrmsr
    ret
hw_park:
    movabs $rv_park, %rax
    mov (%rax), %rax
    ret
hw_fresh:
    push %rbx
    mov $0xd, %eax
    xor %ecx, %ecx
    cpuid                                       /* the components that there are: edx:eax */
    pop %rbx
    xor %ecx, %ecx
    xsetbv
    mov %rsp, %r8
    and $~(RV_CPU_BLOCK - 1), %r8
    shl $32, %rdx
    or %rdx, %rax
    mov %rax, D_XCR0(%r8)
    movq $0, CPU_XSAVE + 512(%r8)
    movl $0x1f80, CPU_XSAVE + 24(%r8)           /* MXCSR, which XRSTOR takes from there anyway */
    xor %eax, %eax
    mov %rax, %cr2
    mov %rax, %dr0
    mov %rax, %dr1
    mov %rax, %dr2
    mov %rax, %dr3
    mov $0xffff0ff0, %eax
    mov %rax, %dr6
    xor %eax, %eax
    xor %edx, %edx
    mov $0xc0000081, %ecx                       /* STAR, LSTAR, CSTAR and SFMASK */
1:  wrmsr
    inc %ecx
    cmp $0xc0000085, %ecx
    jne 1b
    mov $0xc0000102, %ecx                       /* KERNEL_GS_BASE */
    wrmsr
    push %rbx                                   /* TSC_AUX and IA32_SPEC_CTRL */
    mov $7, %eax
    xor %ecx, %ecx
    cpuid
    pop %rbx
    mov %edx, %r8d
    xor %eax, %eax
    xor %edx, %edx
    mov $0xc0000103, %ecx
    wrmsr
    bt $26, %r8d
    jnc 2f
    mov $0x48, %ecx
    wrmsr
2:
    mov $0x1b, %ecx
    rdmsr
    mov %eax, %r8d
    and $0xc00, %r8d
    cmp $0xc00, %r8d
    je 1f
    or $0x800, %eax                             /* on, and then x2APIC */
    wrmsr
    or $0x400, %eax
    wrmsr
1:  xor %edx, %edx
    mov $0x80f, %ecx                            /* the spurious vector register: off */
    mov $0xff, %eax
    wrmsr
    mov $0x838, %ecx                            /* the timer's count */
    xor %eax, %eax
    wrmsr
    mov $0x808, %ecx                            /* the task priority */
    wrmsr
    mov $256, %r8d
    mov $0x80b, %ecx                            /* ends of interrupts */
2:  wrmsr
    dec %r8d
    jnz 2b
    ret

/* hw_ipi(hw, to, command): in whichever mode the local APIC is. The firmware's guest may be
 * between its own writes to the two halves of the command register: the upper one is put back. */
hw_ipi:
    mov %rdx, %r8
    or $0x4000, %r8d                            /* assert */
    mov $0x1b, %ecx
    rdmsr
    test $0x800, %eax
    jz 3f
    test $0x400, %eax
    jz 1f
    mfence                                      /* what was written before it goes before it */
    mov $0x830, %ecx
    mov %r8d, %eax
    mov %esi, %edx
    wrmsr
    ret
1:  shl $32, %rdx
    or %rdx, %rax
    movabs $0x000ffffffffff000, %rdx
    and %rdx, %rax
    mov %rax, %rcx
    shr $30, %rcx
    cmp $512, %rcx
    jae 3f
    mov 0x310(%rax), %r9d
    shl $24, %esi
    mov %esi, 0x310(%rax)
    mov %r8d, 0x300(%rax)
    mov $1000000, %ecx
2:  testl $0x1000, 0x300(%rax)                  /* until it is sent */
    jz 4f
    pause
    dec %ecx
    jnz 2b
4:  mov %r9d, 0x310(%rax)
3:  ret

/* What the processors share for the virtual machines: hw_word_put(hw, index, value),
 * hw_word_get(hw, index); hw_ring_put(hw, ring, byte), hw_ring_count(hw, ring),
 * hw_ring_get(hw, ring, at): a ring's byte is there before its count says so. */
    .globl hw_word_put, hw_word_get, hw_ring_put, hw_ring_count, hw_ring_get
    .globl hw_word_swap, hw_word_take, hw_word_or, hw_word_tell, hw_slot_save, hw_slot_keep, hw_slot_load
hw_word_put:
hw_word_tell:
    movabs $shared_words, %rax
    xchg %rdx, (%rax,%rsi,8)
    ret
hw_word_swap:
    movabs $shared_words, %rax
    xchg %rdx, (%rax,%rsi,8)
    mov %rdx, %rax
    ret
hw_word_take:
    movabs $shared_words, %rax
    xor %edx, %edx
    xchg %rdx, (%rax,%rsi,8)
    mov %rdx, %rax
    ret
hw_word_or:
    movabs $shared_words, %rax
    lock or %rdx, (%rax,%rsi,8)
    ret

/* Which processors have the virtual machines (Rv.Share). Each place of each processor has two words,
 * which only these routines write: the order that the shell gave it, and the one that the processor
 * announced. A write is by XCHG, which the processor finishes before it reads the next word: so where
 * a processor announces an order and then finds it still given, the shell, which clears the order and
 * then looks for announcements, finds this one. */
    .globl hw_given, hw_claim, hw_release, hw_held, hw_held_base, hw_held_size
    .globl hw_offer, hw_withdraw, hw_left, hw_settle, hw_vm_at, hw_vm_long
own_place:                                      /* rsi: a place -> rax: its index among all. */
    mov %rsp, %rax
    and $~(RV_CPU_BLOCK - 1), %rax
    mov D_INDEX(%rax), %rax
    shl $4, %rax
    add %rsi, %rax
    ret
hw_given:                                       /* (hw, cpu, place) */
    shl $4, %rsi
    add %rdx, %rsi
    movabs $given_words, %rax
    mov (%rax,%rsi,8), %rax
    ret
hw_claim:                                       /* (hw, place, order) -> 1 or 0 */
    call own_place
    movabs $taken_words, %rcx
    lea (%rcx,%rax,8), %rcx
    movabs $given_words, %rsi
    lea (%rsi,%rax,8), %rsi
    mov %rdx, %rax
    xchg %rax, (%rcx)                           /* announced, and seen before the next read */
    cmp %rdx, (%rsi)
    jne 1f
    mov $1, %eax
    ret
1:  xor %eax, %eax
    xchg %rax, (%rcx)
    xor %eax, %eax
    ret
hw_release:                                     /* (hw, place) */
    call own_place
    movabs $taken_words, %rcx
    xor %edx, %edx
    xchg %rdx, (%rcx,%rax,8)                    /* after all that was written to the machine */
    ret
hw_held:                                        /* (hw, place) */
    call own_place
    movabs $taken_words, %rcx
    mov (%rcx,%rax,8), %rax
    ret
hw_held_base:
    call hw_held
    lea -1(%rax), %rsi
    and $63, %esi
    jmp hw_vm_at
hw_held_size:
    call hw_held
    lea -1(%rax), %rsi
    and $63, %esi
    jmp hw_vm_long
hw_offer:                                       /* (hw, vm, cpu, place, k) */
    shl $4, %rdx
    add %rcx, %rdx
    shl $8, %r8
    lea 1(%rsi,%r8), %rsi
    movabs $given_words, %rax
    xchg %rsi, (%rax,%rdx,8)
    ret
hw_withdraw:                                    /* (hw, cpu, place) */
    shl $4, %rsi
    add %rdx, %rsi
    xor %edx, %edx
    movabs $given_words, %rax
    xchg %rdx, (%rax,%rsi,8)
    ret
hw_left:                                        /* (hw, vm, cpu, place) -> 1 or 0 */
    shl $4, %rdx
    add %rcx, %rdx
    movabs $given_words, %rax
    mov (%rax,%rdx,8), %rax
    test %rax, %rax
    jz 1f
    dec %rax
    and $63, %eax
    cmp %rsi, %rax
    je 2f
1:  movabs $taken_words, %rax
    mov (%rax,%rdx,8), %rax
    test %rax, %rax
    jz 1f
    dec %rax
    and $63, %eax
    cmp %rsi, %rax
    je 2f
1:  mov $1, %eax
    ret
2:  xor %eax, %eax
    ret
hw_settle:                                      /* (hw, vm, base, size) */
    shl $4, %rsi
    movabs $vm_ranges, %rax
    mov %rdx, (%rax,%rsi)
    mov %rcx, 8(%rax,%rsi)
    ret
hw_vm_at:                                       /* (hw, vm) */
    shl $4, %rsi
    movabs $vm_ranges, %rax
    mov (%rax,%rsi), %rax
    ret
hw_vm_long:
    shl $4, %rsi
    movabs $vm_ranges, %rax
    mov 8(%rax,%rsi), %rax
    ret

/* hw_slot_save(hw, slot), hw_slot_load(hw, slot). The words from 100 on: XCR0 in the host, CR2, DR0
 * to DR3, DR6, STAR, LSTAR, CSTAR, SFMASK, KERNEL_GS_BASE, TSC_AUX and IA32_SPEC_CTRL. */
slot_start:                                     /* r8 the block, r9 the slot, r10 its words, ecx the size of */
    mov %rsp, %r8                               /* the vector state, at most 4096, and edx:eax its components */
    and $~(RV_CPU_BLOCK - 1), %r8
    imul $CPU_SLOT_SIZE, %rsi, %rsi
    lea CPU_SLOTS(%r8,%rsi), %r9
    lea 0x1000 + 800(%r9), %r10
    push %rbx
    mov $7, %eax                                /* r11: bit 26, IA32_SPEC_CTRL */
    xor %ecx, %ecx
    cpuid
    mov %edx, %r11d
    mov $0xd, %eax
    xor %ecx, %ecx
    cpuid
    pop %rbx
    cmp $4096, %ecx
    jbe 1f
    mov $4096, %ecx
1:  ret
    .macro save_msr index, at
    mov $\index, %ecx
    rdmsr
    mov %eax, \at(%r10)
    mov %edx, \at+4(%r10)
    .endm
    .macro load_msr index, at
    mov $\index, %ecx
    mov \at(%r10), %eax
    mov \at+4(%r10), %edx
    wrmsr
    .endm
hw_slot_save:
hw_slot_keep:
    call slot_start
    lea CPU_XSAVE(%r8), %rsi
    mov %r9, %rdi
    rep movsb
    mov D_XCR0(%r8), %rax
    mov %rax, (%r10)
    mov %cr2, %rax
    mov %rax, 8(%r10)
    mov %dr0, %rax
    mov %rax, 16(%r10)
    mov %dr1, %rax
    mov %rax, 24(%r10)
    mov %dr2, %rax
    mov %rax, 32(%r10)
    mov %dr3, %rax
    mov %rax, 40(%r10)
    mov %dr6, %rax
    mov %rax, 48(%r10)
    save_msr 0xc0000081, 56
    save_msr 0xc0000082, 64
    save_msr 0xc0000083, 72
    save_msr 0xc0000084, 80
    save_msr 0xc0000102, 88
    save_msr 0xc0000103, 96
    bt $26, %r11d
    jnc 1f
    save_msr 0x48, 104
1:  ret
hw_slot_load:
    call slot_start
    mov %r9, %rsi
    lea CPU_XSAVE(%r8), %rdi
    rep movsb
    xor %ecx, %ecx                              /* every component on, as after hw_fresh: XRSTOR gives those that */
    xsetbv                                      /* this guest has off their first value, so that it finds nothing */
    shl $32, %rdx                               /* of another's there, should it put them on */
    or %rdx, %rax
    mov %rax, D_XCR0(%r8)
    mov 8(%r10), %rax
    mov %rax, %cr2
    mov 16(%r10), %rax
    mov %rax, %dr0
    mov 24(%r10), %rax
    mov %rax, %dr1
    mov 32(%r10), %rax
    mov %rax, %dr2
    mov 40(%r10), %rax
    mov %rax, %dr3
    mov 48(%r10), %rax
    mov %rax, %dr6
    load_msr 0xc0000081, 56
    load_msr 0xc0000082, 64
    load_msr 0xc0000083, 72
    load_msr 0xc0000084, 80
    load_msr 0xc0000102, 88
    load_msr 0xc0000103, 96
    bt $26, %r11d
    jnc 1f
    load_msr 0x48, 104
1:  ret
/* hw_slot_out(hw, slot, words), hw_slot_in(hw, config, slot, on, words): the slot's own words but XCR0, which are 13
 * from 108 on, and the 4096 bytes of vector state, of which what the processor does not have is zeros. */
    .globl hw_slot_out, hw_slot_in, hw_vm_window
hw_slot_out:
    push %rdx
    call slot_start
    pop %rdx
    lea 8(%r10), %rsi
    mov %rdx, %rdi
    mov %ecx, %r8d
    mov $13, %ecx
    rep movsq
    bt $26, %r11d                               /* no IA32_SPEC_CTRL: nothing was ever kept there */
    jc 1f
    movq $0, 96(%rdx)
1:  mov %r9, %rsi
    lea 7(%r8), %ecx
    shr $3, %ecx
    mov $512, %edx
    sub %ecx, %edx
    rep movsq
    mov %edx, %ecx
    xor %eax, %eax
    rep stosq
    ret
hw_slot_in:
    push %rcx
    push %r8
    mov %rdx, %rsi
    call slot_start
    pop %rsi
    pop %rax
    or $7, %rax                                 /* the host's: the guest's, and what the host needs */
    mov %rax, (%r10)
    lea 8(%r10), %rdi
    mov $13, %ecx
    rep movsq
    mov %r9, %rdi
    mov $512, %ecx
    rep movsq
    ret
/* hw_vm_window(hw, layout, vm, base, size, at, words, len, to_vm) */
hw_vm_window:
    lea (%rcx,%r9), %rax                        /* in the machine */
    mov 8(%rsp), %rdx                           /* ratvisor's */
    mov 16(%rsp), %rcx
    cmpb $0, 24(%rsp)
    je 1f
    mov %rdx, %rsi
    mov %rax, %rdi
    rep movsq
    ret
1:  mov %rax, %rsi
    mov %rdx, %rdi
    rep movsq
    ret
hw_word_get:
    movabs $shared_words, %rax
    mov (%rax,%rsi,8), %rax
    ret
hw_ring_put:
    movabs $ring_counts, %rax
    mov (%rax,%rsi,8), %rcx
    mov %ecx, %r8d
    and $32767, %r8d
    mov %rsi, %r9
    shl $15, %r9
    add %r8, %r9
    movabs $rv_buffer, %r8                      /* the rings are behind the buffer for disks */
    mov (%r8), %r8
    test %r8, %r8
    jz 1f
    mov %dl, 0x5eb000(%r8,%r9)
1:  inc %rcx
    mov %rcx, (%rax,%rsi,8)
    ret
hw_ring_count:
    movabs $ring_counts, %rax
    mov (%rax,%rsi,8), %rax
    ret
hw_ring_get:
    and $32767, %edx
    shl $15, %rsi
    add %rdx, %rsi
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    test %rax, %rax
    jz 1f
    movzbl 0x5eb000(%rax,%rsi), %eax
1:  ret

/* hw_file_size(hw, file), hw_file_byte(hw, file, at), hw_tsc_khz(hw): what the stub left in
 * rv_files. */
    .globl hw_file_size, hw_file_byte, hw_tsc_khz, hw_clock, hw_tsc
hw_clock:                                       /* hw_clock(hw, which): the last three, 0 to 2 */
    movabs $rv_files, %rax
    mov 40(%rax,%rsi,8), %rax
    ret
hw_tsc:                                         /* hw_tsc(hw): the time-stamp counter now */
    rdtsc
    shl $32, %rdx
    or %rdx, %rax
    ret
/* Where a file's two words are from rv_files on, in rsi: the third's are after the clock, and the fourth's at the end (rv_uefi). */
file_at:
    cmp $2, %rsi
    jb 9f
    mov $4, %esi
    je 9f
    mov $147, %esi
9:  shl $4, %rsi
    ret
hw_file_size:
    call file_at
    movabs $rv_files, %rax
    mov 8(%rax,%rsi), %rax
    ret
hw_file_byte:
    call file_at
    movabs $rv_files, %rcx
    add %rsi, %rcx
    xor %eax, %eax
    cmp 8(%rcx), %rdx
    jae 1f
    mov (%rcx), %rcx
    movzbl (%rcx,%rdx), %eax
1:  ret
hw_tsc_khz:
    movabs $rv_files, %rax
    mov 32(%rax), %rax
    ret

/* hw_disk_sectors(hw, vm); hw_vm_get16(hw, layout, base, size, at), and the same as hw_vm_ask16,
 * hw_vm_put16(hw, layout, base, size, at, value), and hw_vm_put64, the same with eight bytes;
 * hw_vm_buffer(hw, layout, base, size, at, from, len, to_vm). */
    .globl hw_net_mac, hw_buffer_get, hw_buffer_put
    .globl hw_disk_sectors, hw_vm_get16, hw_vm_ask16, hw_vm_put16, hw_vm_put64, hw_vm_buffer
hw_disk_sectors:
    cmp $64, %rsi
    je 1f
    movabs $rv_sectors, %rax
    mov (%rax,%rsi,8), %rax
    ret
1:  movabs $rv_area, %rax                       /* the volumes' area */
    mov (%rax), %rax
    ret
hw_net_mac:
    movabs $rv_mac, %rax
    mov (%rax), %rax
    ret
hw_buffer_get:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    movzbl (%rax,%rsi), %eax
    ret
hw_buffer_put:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    mov %dl, (%rax,%rsi)
    ret
/* The same, 8 bytes at once, and where it is. */
    .globl hw_buffer_get64, hw_buffer_put64, hw_buffer_fill64, hw_buffer_at
hw_buffer_get64:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    mov (%rax,%rsi), %rax
    ret
hw_buffer_put64:
hw_buffer_fill64:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    mov %rdx, (%rax,%rsi)
    ret
/* board_put(board, hw, at, value): the same in the USB controller's memory. board_new(hw): a Board, one word that nothing
 * reads, once. */
    .globl board_new, board_put
board_put:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    mov %rcx, (%rax,%rdx)
    ret
board_new:
    mov $1, %eax
    movabs $board_given, %rcx
    xchg %rax, (%rcx)
    test %rax, %rax
    jnz area_twice
    mov $1, %eax
    ret
hw_buffer_at:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    ret
/* hw_nvme_there(hw, drive), hw_nvme_get(hw, drive, register, wide), hw_nvme_put(hw, drive,
 * register, value, wide): the NVMe drives. hw_disk_at(hw, vm, which): where a disk is on them. */
    .globl hw_nvme_there, hw_nvme_get, hw_nvme_put, hw_disk_at
hw_nvme_there:
    movabs $rv_nvme, %rax
    cmpq $0, (%rax,%rsi,8)
    setne %al
    ret
hw_nvme_get:
    movabs $rv_nvme, %rax
    add (%rax,%rsi,8), %rdx
    test %cl, %cl
    jz 1f
    mov (%rdx), %rax
    ret
1:  mov (%rdx), %eax
    ret
hw_nvme_put:
    movabs $rv_nvme, %rax
    add (%rax,%rsi,8), %rdx
    test %r8b, %r8b
    jz 1f
    mov %rcx, (%rdx)
    ret
1:  mov %ecx, (%rdx)
    ret
/* hw_nvme_bell(hw, drive, which, value): a doorbell of the set-up queues. nvme_bell: that at %rdx, with
 * %ecx, of the drive at %rsi; uses %rax, %r10 and %r11. They are 4 bytes and more apart, as the drive says; ratvisor has
 * two pages of its registers, and with more than 1 KiB between them it leaves them alone. */
    .globl hw_nvme_bell
hw_nvme_bell:
nvme_bell:
    mov %rcx, %r11
    movabs $rv_nvme, %rax
    mov (%rax,%rsi,8), %rax
    mov (%rax), %rcx
    shr $32, %rcx
    and $15, %ecx
    cmp $8, %ecx
    ja 1f
    lea (,%rdx,4), %r10
    shl %cl, %r10
    mov %r11d, 0x1000(%rax,%r10)
1:  ret

/* What goes between ratvisor and the NVMe drives (rv_nvme's Line, one word that nothing reads). line_out has for each slot the drive that has a command in it, + 1; line_tail for each drive the
 * next place in the queue for its commands, line_taken how many answers were taken, of each 128, and
 * line_about_known whether it said what it is (bit 0) and what the volumes' area's namespace is (bit 1). In the
 * shared memory drive d's commands are at LINE_COMMANDS + d * 0x2000, 64 of 64 bytes, and its answers a page
 * after, 64 of 16 bytes; those of its set-up are in the same way at LINE_SETUP + d * 0x4000, and after them the two
 * pages of what it says. */
#define LINE_SETUP      0x21000
#define LINE_ABOUT      0x23000
#define LINE_COMMANDS   0x31000
#define LINE_LISTS      0x41000
#define LINE_BUFFERS    0x61000
    .globl line_new, line_place, line_at, line_has, line_send, line_seen, line_look, line_take
    .globl line_clear, line_learn, line_known, line_about, line_sectors, line_setup, line_reply
line_new:
    mov $1, %eax
    movabs $line_given, %rcx
    xchg %rax, (%rcx)
    test %rax, %rax
    jnz area_twice
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    lea LINE_LISTS(%rax), %rdi                  /* the slots' lists: 32 pages of their buffer each, */
    lea LINE_BUFFERS(%rax), %rcx
    xor %edx, %edx
1:  mov %rdx, %rsi                              /* so entry n of all is page n of all, */
    shr $5, %rsi
    shl $12, %rsi
    add %rdi, %rsi
    mov %rdx, %r8
    and $31, %r8d
    mov %rcx, (%rsi,%r8,8)                      /* at place n % 32 of list n / 32 */
    add $4096, %rcx
    inc %rdx
    cmp $1024, %rdx
    jb 1b
    mov $1, %eax
    ret
/* line_place(line, hw, vm, which), line_at(line, hw): hw_disk_at and hw_buffer_at. */
line_place:
    mov %rdx, %rsi
    mov %rcx, %rdx
    jmp hw_disk_at
line_at:
    jmp hw_buffer_at
/* line_sectors(line, hw, vm): hw_disk_sectors. */
line_sectors:
    mov %rdx, %rsi
    jmp hw_disk_sectors
/* line_has(line, slot) */
line_has:
    movabs $line_out, %rax
    mov (%rax,%rsi,8), %rax
    ret
/* line_send(line, hw, drive, slot, words): the words to the queue's end, and then the doorbell. */
line_send:
    movabs $line_out, %rax
    lea 1(%rdx), %r9
    mov %r9, (%rax,%rcx,8)
    movabs $line_tail, %r9
    mov (%r9,%rdx,8), %rcx                      /* the place, */
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    lea LINE_COMMANDS(%rax), %rdi
    mov %rdx, %rsi
    shl $13, %rsi
    add %rsi, %rdi
    mov %rcx, %rax
    shl $6, %rax
    add %rax, %rdi
    inc %ecx                                    /* and the next */
    and $63, %ecx
    mov %rcx, (%r9,%rdx,8)
    mov %rcx, %r10
    mov %r8, %rsi
    mov $8, %ecx
    rep movsq
    mov %r10, %rcx
    mov %rdx, %rsi
    mov $2, %edx
    jmp nvme_bell
/* line_seen(line, drive) */
line_seen:
    movabs $line_taken, %rax
    mov (%rax,%rsi,8), %rax
    ret
/* line_look(line, hw, drive): the second half of the next answer, which has its mark. */
line_look:
    movabs $line_taken, %rax
    mov (%rax,%rdx,8), %rcx
    and $63, %ecx
    shl $4, %rcx
    shl $13, %rdx
    add %rdx, %rcx
    movabs $rv_buffer, %rax
    add (%rax), %rcx
    mov LINE_COMMANDS + 0x1008(%rcx), %rax
    ret
/* line_take(line, hw, drive) */
line_take:
    mov %rdx, %r9
    call line_look                              /* it leaves %r9 */
    mov %r9, %rsi
    shr $32, %rax
    movzwl %ax, %eax                            /* the slot that it names */
    cmp $32, %eax
    jae 1f
    movabs $line_out, %rdx
    lea 1(%rsi), %rcx
    cmp %rcx, (%rdx,%rax,8)                     /* which this drive has a command in */
    jne 1f
    movq $0, (%rdx,%rax,8)
1:  movabs $line_taken, %rax
    mov (%rax,%rsi,8), %rcx
    inc %ecx
    and $127, %ecx
    mov %rcx, (%rax,%rsi,8)
    and $63, %ecx
    mov $3, %edx
    jmp nvme_bell
/* line_clear(line, hw, drive): only if the drive is off (0x14, bit 0) and says that it stopped (0x1c, bit 0). */
line_clear:
    movabs $rv_nvme, %rax
    mov (%rax,%rdx,8), %rcx
    test %rcx, %rcx
    jz 4f
    mov 0x14(%rcx), %eax
    test $1, %al
    jnz 4f
    mov 0x1c(%rcx), %eax
    test $1, %al
    jnz 4f
    xor %eax, %eax
    movabs $rv_buffer, %rcx
    mov (%rcx), %rdi
    mov %rdx, %rcx
    shl $13, %rcx
    lea LINE_COMMANDS(%rdi,%rcx), %rdi
    mov $1024, %ecx
    rep stosq
    movabs $rv_buffer, %rcx
    mov (%rcx), %rdi
    mov %rdx, %rcx
    shl $14, %rcx
    lea LINE_SETUP(%rdi,%rcx), %rdi             /* those of its set-up, and what it said of itself */
    mov $2048, %ecx
    rep stosq
    movabs $line_tail, %rcx
    mov %rax, (%rcx,%rdx,8)
    movabs $line_taken, %rcx
    mov %rax, (%rcx,%rdx,8)
    movabs $line_about_known, %rcx
    mov %rax, (%rcx,%rdx,8)
    inc %rdx
    movabs $line_out, %rcx
    mov $32, %esi
2:  cmp %rdx, -8(%rcx,%rsi,8)
    jne 3f
    mov %rax, -8(%rcx,%rsi,8)
3:  dec %esi
    jnz 2b
    mov $1, %eax
    ret
4:  xor %eax, %eax
    ret
/* line_setup(line, hw, drive, n, words): the words to place n, and then the doorbell. */
line_setup:
    movabs $line_about_known, %rax
    movq $0, (%rax,%rdx,8)
    movabs $rv_buffer, %rax
    mov (%rax), %rdi
    mov %rdx, %rax
    shl $14, %rax
    add %rax, %rdi
    mov %rcx, %rax
    shl $6, %rax
    lea LINE_SETUP(%rdi,%rax), %rdi
    lea 1(%rcx), %r10
    mov %r8, %rsi
    mov $8, %ecx
    rep movsq
    mov %r10, %rcx
    mov %rdx, %rsi
    xor %edx, %edx
    jmp nvme_bell
/* line_reply(line, hw, drive, n): the second half of the answer at place n. */
line_reply:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    shl $14, %rdx
    add %rdx, %rax
    shl $4, %rcx
    mov LINE_SETUP + 0x1008(%rax,%rcx), %rax
    ret
/* line_learn(line, drive, n, which), line_known(line, drive, which), line_about(line, hw, drive, at) */
line_learn:
    movabs $line_about_known, %rax
    lea 1(%rcx), %ecx                           /* 1 or 2: bit 0 or 1 */
    or %rcx, (%rax,%rsi,8)
    ret
line_known:
    movabs $line_about_known, %rax
    mov (%rax,%rsi,8), %rax
    mov %edx, %ecx
    shr %cl, %rax
    and $1, %eax
    ret
line_about:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    shl $14, %rdx
    add %rdx, %rax
    mov LINE_ABOUT(%rax,%rcx), %rax
    ret

/* hw_buffer_copy(hw, from, to, len). hw_nic_there(hw), hw_nic_get(hw, register), hw_nic_put(hw,
 * register, value): the network card. */
/* hw_usb_there(hw), hw_usb_get(hw, register), hw_usb_put(hw, register, value): the USB controller. */
    .globl hw_usb_there, hw_usb_get, hw_usb_put, hw_area_ports
hw_area_ports:
    movabs $rv_area, %rax
    mov 32(%rax), %rax
    ret
hw_usb_there:
    movabs $rv_usb, %rax
    cmpq $0, (%rax)
    setne %al
    ret
hw_usb_get:
    movabs $rv_usb, %rax
    mov (%rax), %rax
    mov (%rax,%rsi), %eax
    ret
hw_usb_put:                                     /* not a doorbell: those are for stick_ring, stick_bell, stick_other and stick_beside */
    movabs $rv_usb, %rax
    mov (%rax), %rax
    movabs $usb_fixed, %rcx
    mov (%rcx), %ecx
    test %ecx, %ecx                             /* 0 before the controller is set up: then it is asked */
    jnz 3f
    mov 0x14(%rax), %ecx
    and $~3, %ecx
3:  mov %rsi, %r8
    add $3, %r8                                 /* the last byte that is written, */
    cmp %rcx, %r8                               /* before the first doorbell, */
    jb 1f
    add $256 * 4, %rcx
    cmp %rcx, %rsi                              /* or the first one after the last */
    jb 2f
1:  mov %edx, (%rax,%rsi)
2:  ret
    .globl hw_cards
hw_cards:
    movabs $rv_cards, %rax
    mov (%rax,%rsi,8), %rax
    ret
    .globl hw_buffer_copy, hw_nic_there, hw_nic_get, hw_nic_put
hw_buffer_copy:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    add %rax, %rsi
    lea (%rax,%rdx), %rdi
    rep movsb
    ret
hw_nic_there:
    movabs $rv_nic, %rax
    cmpq $0, (%rax)
    setne %al
    ret
    .globl hw_nic_profile
hw_nic_profile:                                 /* hw_nic_profile(hw): 0 without such a card */
    xor %eax, %eax
    movabs $rv_nic, %rcx
    cmpq $0, (%rcx)
    je 1f
    movabs $rv_nic_kind, %rcx
    mov (%rcx), %eax
1:  ret
hw_nic_get:
    movabs $rv_nic, %rax
    mov (%rax), %rax
    mov (%rax,%rsi), %eax
    ret
hw_nic_put:
    movabs $rv_nic, %rax
    mov (%rax), %rax
    mov %edx, (%rax,%rsi)
    ret

hw_disk_at:
    mov %rdx, %rcx
    cmp $64, %rsi                               /* the volumes' area */
    je 2f
    shl $6, %rdx
    add %rsi, %rdx
    movabs $rv_disk_at, %rax
    mov (%rax,%rdx,8), %rax
    jmp 3f
2:  movabs $rv_area, %rax
    mov 8(%rax,%rdx,8), %rax
3:
    cmp $1, %rcx
    jne 1f
    test %rax, %rax
    jz 1f
    movabs $rv_nvme, %rcx                       /* the drive, if ratvisor has it */
    cmp $5, %rax                                /* 5 is a USB disk: its controller is after the network card */
    jne 4f
    add $8, %rcx
4:  cmpq $0, -8(%rcx,%rax,8)
    jne 1f
    xor %eax, %eax
1:  ret

/* The commands of the volumes' area to a USB disk (rv_usb's Errand, one word: the command's number). stick_notes has what is
 * kept of the last two, by the number's lowest bit: the number (0), the device's ends inward and outward (8, 16), where in
 * the shared memory each of the five entries is (24 on), and what the events said of each (64 on). In the shared memory
 * each has 256 bytes at STICK_WRAPS: the command's 31 bytes, the disk's answer at 64, and why it refused at 128. The page
 * after has the ring of events. An Event's word is its count: event_count has how many the controller wrote, and then
 * there are the last one's two halves. */
#define STICK_WRAPS     0x39000
#define STICK_EVENTS    0x3a000
#define STICK_PLACES    24
#define STICK_HEARD     64
#define STICK_REPORTS   0x4a9000                /* rv_usb's WRAPS: 256 bytes for each device */
#define STICK_CONTEXTS  0x4ab000                /* rv_usb's DEVICES: 0x4000 bytes for each, its contexts first */
    .globl stick_events, stick_event, stick_first, stick_second, stick_next, stick_new, stick_tag, stick_end, stick_base
    .globl stick_place, stick_send, stick_why, stick_ask, stick_halt, stick_drop, stick_note, stick_heard, stick_said
    .globl stick_sense, stick_over, stick_unknown, stick_clear, stick_look, stick_kind, stick_ring, stick_bell
    .globl stick_other, stick_beside, stick_meets, stick_polls, stick_ends
/* The notes of the errand at %rsi to %r11, and where its bytes are to %r10. Uses %rax. */
stick_find:
    mov (%rsi), %rax
    and $1, %eax
    mov %eax, %r10d
    shl $7, %eax
    movabs $stick_notes, %r11
    add %rax, %r11
    mov (%rsi), %rax
    cmp %rax, (%r11)                            /* an older one's are gone */
    jne area_twice
    shl $8, %r10d
    movabs $rv_buffer, %rax
    add (%rax), %r10
    add $STICK_WRAPS, %r10
    ret
stick_events:                                   /* it also keeps two things that the controller never changes (usb_fixed): */
    movabs $rv_usb, %rax                        /* to ask for them with each command is slow in a virtual machine */
    mov (%rax), %rax
    movabs $usb_fixed, %rdx
    mov 0x14(%rax), %ecx                        /* where its doorbells are, */
    and $~3, %ecx
    mov %ecx, (%rdx)
    mov 0x10(%rax), %eax                        /* and how large its contexts are: 64 bytes if bit 2 is set, or 32 */
    shr $2, %eax
    and $1, %eax
    add $5, %eax
    mov %eax, 4(%rdx)
    movabs $event_count, %rax
    movq $0, (%rax)
    movabs $rv_buffer, %rax
    mov (%rax), %rdi
    add $STICK_EVENTS, %rdi
    xor %eax, %eax
    mov $512, %ecx
    rep stosq
    ret
/* The ring has 256 places. The mark is 1 in the first round, and changes with each. */
stick_event:
    movabs $event_count, %rdi
    mov (%rdi), %rcx
    movzbl %cl, %edx
    shl $4, %edx
    movabs $rv_buffer, %rax
    add (%rax), %rdx
    mov STICK_EVENTS+8(%rdx), %rsi              /* the half with the mark first: the rest was there before */
    mov %rsi, %rax
    shr $32, %rax
    mov %rcx, %r8
    shr $8, %r8
    xor %r8, %rax
    and $1, %eax                                /* 1 if the mark is not that of the round before */
    jz 1f
    mov STICK_EVENTS(%rdx), %rax
    mov %rax, 8(%rdi)
    mov %rsi, 16(%rdi)
    inc %rcx
    mov %rcx, (%rdi)
    mov %rcx, %rax
    ret
1:  xor %eax, %eax
    ret
stick_first:
    mov $8, %edx
    jmp 1f
stick_second:
    mov $16, %edx
1:  mov (%rdi), %rax
    test %rax, %rax
    jz 2f
    movabs $event_count, %rcx
    cmp %rax, (%rcx)                            /* only of the last */
    jne area_twice
    mov (%rcx,%rdx), %rax
2:  ret
stick_next:
    mov (%rdi), %rax
    ret
/* stick_look(hw, device, end): what the controller itself has written of a device's end, in the device's context. It gives
 * an End, one word: the device, the end's number from bit 8 on, and its kind from bit 16 on. stick_kind(end). */
stick_look:
    movabs $usb_fixed, %rax
    mov 4(%rax), %ecx                           /* no device is there before this is set, with the controller */
    mov %rdx, %rax
    shl %cl, %rax
    mov %rsi, %rcx
    shl $14, %rcx
    add %rcx, %rax
    movabs $rv_buffer, %rcx
    add (%rcx), %rax
    mov STICK_CONTEXTS+4(%rax), %eax
    shr $3, %eax
    and $7, %eax
    shl $16, %eax
    shl $8, %edx
    or %edx, %eax
    or %esi, %eax
    ret
stick_kind:
    mov (%rdi), %rax
    shr $16, %rax
    ret
/* stick_ring(hw, slot, end): the doorbell of the controller's own commands (0, 0), or of a device's first end. */
stick_ring:
/* bell: the doorbell of slot %rsi, for the end %rdx. Uses %rax and %rcx. */
bell:
    movabs $rv_usb, %rax
    mov (%rax), %rax
    movabs $usb_fixed, %rcx
    mov (%rcx), %ecx                            /* it is set: no command goes to a controller that is not set up */
    cmp $0xf000, %ecx                           /* what is mapped (rv_usb's `begin` looked) */
    ja 1f
    add %rcx, %rax
    mov %edx, (%rax,%rsi,4)
1:  ret
/* stick_ends(slots, inward, outward), of two Ends as stick_look gives them: an Ends, one word, with the device, and the numbers
 * of the end inward from bit 8 on and of the one outward from bit 16 on. */
stick_ends:
    movzwl (%rsi), %eax
    movzbl 1(%rdx), %ecx
    shl $16, %ecx
    or %ecx, %eax
    ret
/* stick_bell(ends, hw, which): the end inward (3) or outward (4) has something new. */
stick_bell:
    movzbl (%rdi), %esi
    inc %esi
    movzbl -2(%rdi,%rdx), %edx
    jmp bell
/* stick_beside(errand, hw, device, end, at, entry): the entry, for where that device's reports go, and then its bell. */
stick_beside:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    mov %rdx, %r10
    shl $8, %r10
    lea STICK_REPORTS(%rax,%r10), %r10
    add %rax, %r8
    mov %r10, (%r8)
    mov %r9, 8(%r8)
/* stick_other(bells, hw, device, end) */
stick_other:
    lea 1(%rdx), %rsi
    mov %rcx, %rdx
    jmp bell
/* stick_meets(hw), stick_polls(slots): a Bells, one word that nothing reads. */
stick_meets:
stick_polls:
    mov $1, %eax
    ret
/* stick_new(hw, ends) */
stick_new:
    movzbl 2(%rsi), %r9d
    movzbl 1(%rsi), %esi
    movabs $stick_count, %rcx
    mov (%rcx), %rdx
    inc %edx
    or $0x80000000, %edx                        /* the machines' requests have it clear */
    mov %rdx, (%rcx)
    mov %edx, %ecx
    and $1, %ecx
    shl $7, %ecx
    movabs $stick_notes, %rdi
    add %rcx, %rdi
    mov %rdx, (%rdi)
    mov %rsi, 8(%rdi)
    mov %r9, 16(%rdi)
    add $24, %rdi
    xor %eax, %eax
    mov $13, %ecx
    rep stosq
    mov %rdx, %rax
    ret
stick_tag:
    mov (%rdi), %rax
    ret
stick_base:
    movabs $rv_buffer, %rax
    mov (%rax), %rax
    ret
/* stick_end(errand, which), stick_place(errand, which), stick_heard(errand, which) */
stick_end:
    mov $8 - 3 * 8, %edx                        /* 3 is the first */
    jmp 1f
stick_place:
    mov $STICK_PLACES, %edx
    jmp 1f
stick_heard:
    mov $STICK_HEARD, %edx
1:  mov %rsi, %rcx
    mov %rdi, %rsi
    call stick_find
    movslq %edx, %rdx
    add %rdx, %r11
    mov (%r11,%rcx,8), %rax
    ret
/* stick_send(line, errand, hw, device, words, parts), stick_why(errand, of, hw, device, parts). Both go on with the
 * data's address in %rdx and the parts at %r9. */
stick_send:
    call stick_find
    movabs $line_out, %rax
    movq $5, 31 * 8(%rax)                       /* the USB disk is drive 4 */
    mov 24(%r8), %rdx
    jmp 1f
stick_why:
    mov %rdi, %rsi
    mov %r8, %r9
    call stick_find
    xor %eax, %eax
    mov %rax, 128(%r10)
    mov %rax, 136(%r10)
    mov %rax, 144(%r10)
    lea 128(%r10), %rdx
1:  mov (%r9), %rax                             /* the command's bytes, and no answer yet */
    mov %rax, (%r10)
    mov 8(%r9), %rax
    mov %rax, 8(%r10)
    mov 16(%r9), %rax
    mov %rax, 16(%r10)
    mov 24(%r9), %rax
    mov %rax, 24(%r10)
    xor %eax, %eax
    mov %rax, 64(%r10)
    mov %rax, 72(%r10)
    movabs $rv_buffer, %rax
    mov (%rax), %rdi
    mov 48(%r9), %rcx                           /* the entry for its data, if it has any */
    mov %rcx, STICK_PLACES(%r11)
    test %rcx, %rcx
    jz 2f
    add %rdi, %rcx
    mov %rdx, (%rcx)
    mov 56(%r9), %rax
    mov %rax, 8(%rcx)
2:  mov 32(%r9), %rcx                           /* and the one for itself */
    add %rdi, %rcx
    mov %r10, (%rcx)
    mov 40(%r9), %rax
    mov %rax, 8(%rcx)
    ret
/* stick_ask(errand, hw, at, entry), stick_drop(errand, ends, at, entry), stick_halt(errand, ends, which, at, first, entry). They go on with
 * the kind of entry in %rdx, its place in %rcx, and its halves in %r8 and %r9. */
stick_ask:
    mov %rdi, %rsi
    call stick_find
    lea 64(%r10), %r8
    mov %rcx, %r9
    mov %rdx, %rcx
    mov $1, %edx
    jmp 1f
stick_drop:
    mov %rdi, %rsi
    call stick_find
    xor %r8d, %r8d
    mov %rcx, %r9
    mov %rdx, %rcx
    mov $2, %edx
    jmp 1f
stick_halt:
    mov %rdi, %rsi
    call stick_find
1:  mov %rcx, STICK_PLACES(%r11,%rdx,8)
    movq $0, STICK_HEARD(%r11,%rdx,8)
    movabs $rv_buffer, %rax
    add (%rax), %rcx
    mov %r8, (%rcx)
    mov %r9, 8(%rcx)
    ret
/* stick_note(errand, event, which) */
stick_note:
    mov (%rsi), %rax
    movabs $event_count, %rcx
    cmp %rax, (%rcx)
    jne area_twice
    mov 16(%rcx), %rcx
    mov %rdi, %rsi
    call stick_find
    mov %rcx, STICK_HEARD(%r11,%rdx,8)
    ret
/* stick_said(errand, hw, which), stick_sense(errand, hw, which) */
stick_said:
    mov %rdi, %rsi
    call stick_find
    mov 64(%r10,%rdx,8), %rax
    ret
stick_sense:
    mov %rdi, %rsi
    call stick_find
    mov 128(%r10,%rdx,8), %rax
    ret
/* stick_over(line, errand), stick_unknown(line, errand, why), stick_clear(line, errand, ends): the area's slot is free. */
stick_over:
stick_unknown:
stick_clear:
    call stick_find
    movabs $line_out, %rax
    movq $0, 31 * 8(%rax)
    ret

/* The volumes' area (rv_area). area_new(hw) and area_none() give a Medium, one word that is 1 or 0;
 * area_work(hw) the memory at the end of the region. area_leave(hw, medium) gives a Leave, one word that nothing reads. Each of
 * area_new, area_leave and area_work returns once.
 * area_got(medium, hw, line, at, to, words) and area_put(medium, hw, line, leave, order) copy from
 * and to the buffer of slot 31, and the others do nothing: they are steps of the proof. */
#define AREA_BUFFER     (0x61000 + 31 * 0x20000)
    .globl area_sectors, area_got, area_put, area_begin, area_wrote, area_kept, area_given_up, area_lost, area_passed
    .globl area_means, area_new, area_none, area_work, area_leave
area_sectors:
    xor %eax, %eax
    cmpq $0, (%rdi)
    je 1f
    movabs $rv_area, %rax
    mov (%rax), %rax
1:  ret
area_got:
    movabs $rv_buffer, %rax
    mov (%rax), %rsi
    add $AREA_BUFFER, %rsi
    mov %r8, %rdi
    mov %r9, %rcx
    rep movsq
    ret
area_put:
    movabs $rv_buffer, %rax
    mov (%rax), %rdi
    add $AREA_BUFFER, %rdi
    mov 8(%r8), %rsi                            /* the order: its first sector, where its words are, how many */
    mov 16(%r8), %rcx
    rep movsq
    ret
area_leave:
    mov $1, %eax
    movabs $area_left, %rcx
    jmp 1f
area_new:
    mov $1, %eax
    movabs $area_given, %rcx
1:
    xchg %rax, (%rcx)
    test %rax, %rax
    jnz area_twice
    inc %eax
    ret
area_work:
    xor %eax, %eax
    movabs $area_memory, %rcx
    xchg %rax, (%rcx)
    test %rax, %rax
    jz area_twice
    ret
area_twice:
    cli
    hlt
    jmp area_twice
area_none:
    xor %eax, %eax
area_begin:
area_means:
area_wrote:
area_kept:
area_given_up:
area_lost:
area_passed:
    ret

hw_vm_get16:
hw_vm_ask16:
    movzwl (%rdx,%r8), %eax
    ret
hw_vm_put16:
    mov %r9w, (%rdx,%r8)
    mfence                                      /* seen before what is read next */
    ret
hw_vm_put64:
    mov %r9, (%rdx,%r8)
    ret
hw_vm_buffer:
    add %rdx, %r8                               /* in the machine */
    movabs $rv_buffer, %rax
    add (%rax), %r9                             /* in the buffer */
    mov 8(%rsp), %rcx                           /* len */
    cmpb $0, 16(%rsp)                           /* to_vm */
    je 1f
    mov %r9, %rsi
    mov %r8, %rdi
    rep movsb
    ret
1:  mov %r8, %rsi
    mov %r9, %rdi
    rep movsb
    ret

/* hw_vm_byte(hw, layout, base, size, at, value), hw_vm_zero(hw, layout, base, size),
 * hw_vm_file(hw, layout, base, size, at, file, from, len): a virtual machine's memory. hw_vm_say is hw_vm_byte. */
    .globl hw_vm_byte, hw_vm_say, hw_vm_zero, hw_vm_file, hw_vm_retire
hw_vm_byte:
hw_vm_say:
    mov %r9b, (%rdx,%r8)
    ret
hw_vm_zero:
    mov %rdx, %rdi
    xor %eax, %eax
    rep stosb
    ret
hw_vm_retire:                                   /* (hw, layout, base, size, vm) */
    mov %rdx, %rdi
    xor %eax, %eax
    rep stosb
    shl $4, %r8
    movabs $vm_ranges, %rdx
    mov %rax, (%rdx,%r8)
    mov %rax, 8(%rdx,%r8)
    ret
hw_vm_file:
    lea (%rdx,%r8), %rdi                        /* where to */
    mov %rsi, %rax
    mov %r9, %rsi
    call file_at
    mov %rsi, %r9
    mov %rax, %rsi
    movabs $rv_files, %rax
    add %r9, %rax
    mov 8(%rsp), %rsi                           /* from */
    mov 16(%rsp), %rdx                          /* len */
    mov 8(%rax), %rcx                           /* what the file has from there, up to len */
    sub %rsi, %rcx
    jae 1f
    xor %ecx, %ecx
1:  cmp %rdx, %rcx
    cmova %rdx, %rcx
    sub %rcx, %rdx
    add (%rax), %rsi
    rep movsb
    mov %rdx, %rcx
    xor %eax, %eax
    rep stosb
    ret

/* hw_screen_width(hw), hw_screen_height(hw) -> pixels: rv_screen's, as map_screen left them.
 * hw_put_dots(hw, x, y, bits, ink, paper): eight pixels of it, in one store, which rv_screen's
 * width and height bound.
 * hw_text_put(hw, line, column, byte), hw_text_get(hw, line, column) -> byte: text for the screen.
 * hw_count_up(hw, which), hw_counted(hw, which) -> a counter's value, before one is added or not.
 * hw_cpus(hw) -> the number of processors.
 * hw_index(hw) -> the calling processor's number (D_INDEX). */
    .globl hw_screen_width, hw_screen_height, hw_put_dots, hw_index
    .globl hw_text_put, hw_text_get, hw_count_up, hw_counted, hw_cpus
hw_index:                                       /* the stack is in the processor's block */
    mov %rsp, %rax
    and $~(RV_CPU_BLOCK - 1), %rax
    mov D_INDEX(%rax), %rax
    ret
hw_screen_width:
    movabs $rv_screen, %rax
    mov 16(%rax), %rax
    ret
hw_screen_height:
    movabs $rv_screen, %rax
    mov 24(%rax), %rax
    ret
hw_put_dots:
    movabs $rv_screen, %rdi
    mov 8(%rdi), %rax                           /* bytes a row */
    imul %rdx, %rax
    add (%rdi), %rax
    vmovd %ecx, %xmm0
    vpbroadcastd %xmm0, %ymm0
    movabs $dot_bits, %rdi
    vmovdqa (%rdi), %ymm1
    vpand %ymm1, %ymm0, %ymm0
    vpcmpeqd %ymm1, %ymm0, %ymm0                /* all ones in the pixels of the 1 bits */
    vmovd %r8d, %xmm1
    vpbroadcastd %xmm1, %ymm1
    vmovd %r9d, %xmm2
    vpbroadcastd %xmm2, %ymm2
    vpblendvb %ymm0, %ymm1, %ymm2, %ymm2
    vmovdqu %ymm2, (%rax,%rsi,4)
    vzeroupper
    ret
hw_text_put:
    imul $240, %rsi, %rsi
    movabs $screen_text, %rax
    add %rsi, %rax
    mov %cl, (%rax,%rdx)
    ret
hw_text_get:
    imul $240, %rsi, %rsi
    movabs $screen_text, %rax
    add %rsi, %rax
    movzbl (%rax,%rdx), %eax
    ret
hw_count_up:
    movabs $screen_counts, %rdx
    mov $1, %eax
    lock xadd %rax, (%rdx,%rsi,8)
    ret
hw_counted:
    movabs $screen_counts, %rdx
    mov (%rdx,%rsi,8), %rax
    ret
hw_cpus:
    movabs $cpu_count, %rax
    mov (%rax), %rax
    ret

/* put_text(text in rsi), put_hex(value in rdi), put_char(al): to the first serial port. */
put_text:
    lodsb
    test %al, %al
    jz 1f
    call put_char
    jmp put_text
1:  ret

put_hex:
    mov $16, %ecx
1:  rol $4, %rdi
    mov %edi, %eax
    and $15, %eax
    cmp $10, %al
    jb 2f
    add $0x27, %al                              /* 10-15 -> 'a'-'f' */
2:  add $0x30, %al
    call put_char                               /* leaves rcx and rdi alone */
    dec %ecx
    jnz 1b
    mov $0x20, %al
    jmp put_char

put_char:
    mov %al, %r8b
    mov $0x3fd, %edx
1:  in %dx, %al
    test $0x20, %al
    jz 1b
    mov $0x3f8, %edx
    mov %r8b, %al
    out %al, %dx
    ret

/* ------------------------------------------------------------------------------------------------
 * What the Rattle runtime calls when it is a library in a foreign image. Each processor is one
 * thread, and its record is made before any Rattle code runs on it, so the runtime never asks for
 * more: the record is found from the stack, which is in the processor's block.
 * ---------------------------------------------------------------------------------------------- */
    .globl pthread_key_create
pthread_key_create:
    movl $0, (%rdi)
    xor %eax, %eax
    ret

    .globl pthread_getspecific
pthread_getspecific:
    mov %rsp, %rax
    and $~(RV_CPU_BLOCK - 1), %rax
    add $D_RECORD, %rax
    ret

/* The rest would need an operating system. Reaching one is a bug: say so and stop. */
    .globl exit, mprotect, pthread_create, pthread_detach, pthread_self, pthread_setspecific
exit:
mprotect:
pthread_create:
pthread_detach:
pthread_self:
pthread_setspecific:
    lea rt_trap_text(%rip), %rsi
    call put_text
    jmp hw_stop

/* ------------------------------------------------------------------------------------------------
 * The host's tables. Its paging maps the hypervisor's own memory to itself, and the local APIC's
 * registers, and nothing else.
 * ---------------------------------------------------------------------------------------------- */
    .section .rodata
rt_trap_text:
    .asciz "\r\nratvisor: the Rattle runtime asked for an operating system\r\n"
fault_text:
    .asciz "\r\nratvisor: fault in the host; vector and stack: "
stopped_text:
    .asciz "\r\nratvisor: stopped the machine, code "
stopped_on_text:
    .asciz "on the processor with APIC ID "
newline_text:
    .asciz "\r\n"

    .data
    .balign 4096
host_pml4:
    .quad host_pdpt + 0x03                      /* present, writable */
    .fill 511, 8, 0
host_pdpt:
    .fill (RV_BASE >> 30), 8, 0
    .quad host_pd + 0x03
    .fill 511 - (RV_BASE >> 30), 8, 0
host_pd:                                        /* the region's pages: rv_prepare writes them */
    .fill 512, 8, 0
host_pd_apic:                                   /* the APIC's page, if not in the region's GiB */
    .fill 512, 8, 0
host_pd_screen:                                 /* the screen's rows, if not in those GiBs */
    .fill 512, 8, 0

    .balign 16
host_gdt:
    .quad 0
    .quad 0x00209b0000000000                    /* HOST_CS: 64-bit code */
    .quad 0x0000930000000000                    /* HOST_DS: data */
    .quad 0, 0                                  /* HOST_TR: a VM exit loads it from the VMCS */

default_mxcsr:
    .long 0x1f80

/* What the processors share: what rv_prepare was told, and the words of `agree`, of the serial
 * port and of stopping. */
    .balign 8
cpu_count:
    .quad 0
bsp_index:
    .quad 0
region_size:
    .quad 0
pool:
    .quad 0, 0
agree_ready:
    .long 0
agree_failed:
    .long 0
agree_decision:
    .long 0
serial_held:
    .long 0
stopping:
    .long 0
    .balign 8
ucode_turn:                                     /* of `microcode`: whose turn it is, and how many came */
    .long 0, 0
ucode_refused:                                  /* how many loads left another revision than the update's */
    .quad 0
/* The microcode file, which the stub writes in the copy before rv_prepare: its address and how many
 * bytes it has, 0 if there is none. */
    .globl rv_ucode
rv_ucode:
    .quad 0, 0
/* The screen, which the stub writes in the copy before rv_prepare: the frame buffer, its bytes a
 * row, its pixels a row and its rows; 0 where it found no screen (map_screen, hw_screen_width). */
    .balign 8
    .globl rv_screen
rv_screen:
    .quad 0, 0, 0, 0
/* The files for virtual machines, which the stub writes in the copy as well: the address and the
 * size of Linux, then of its initial file system; then the frequency of the time-stamp counter in
 * kHz; then the firmware's time: year, month, day, hour, minute and second as in EFI_TIME, its
 * minutes from UTC, and the counter's value then. */
    .globl rv_files
rv_files:
    .quad 0, 0, 0, 0, 0, 0, 0, 0
    .quad 0, 0                                  /* the initial file system for a disk */
rv_buffer:
    .quad 0                                     /* where the buffer for disks is */
rv_sectors:
    .fill 64, 8, 0                              /* the size of each machine's disk */
rv_mac:
    .quad 0                                     /* the network card's address */
rv_park:
    .quad 0                                     /* where processors halt, for the firmware */
/* The units that translate the devices' addresses: the first page of 4 KiB with their registers and
 * the one after the last, how many units, and where the registers of each are. */
rv_dma:
    .quad 0, 0, 0, 0, 0, 0, 0
/* The registers of the NVMe drives that ratvisor drives, and where each machine's disk is: its first
 * sector, the drive's number + 1, and its namespace. */
rv_nvme:
    .quad 0, 0, 0, 0
rv_nic:                                         /* the network card's; right after them (map_nvme) */
    .quad 0
rv_usb:                                         /* and the USB controller's */
    .quad 0
rv_disk_at:
    .fill 3 * 64, 8, 0
/* What network cards the stub found (hw_cards). */
rv_cards:
    .quad 0, 0, 0, 0, 0
/* The volumes' area: how many sectors, its first on the drive, the drive's number + 1, and its
 * namespace. */
rv_area:
    .quad 0, 0, 0, 0
    .quad 0                                     /* and on USB, by which ports it is (hw_area_ports) */
/* The vendor and device of the network card that rv_nic is of, as PCI's first four bytes (hw_nic_profile). The stub
 * writes it where it is from rv_files on. */
rv_nic_kind:
    .quad 0
    .if rv_nic_kind - rv_files - 2336
    .error "rv_nic_kind is not where the stub writes it"
    .endif
    .quad 0
/* The firmware for virtual machines, as the files at the start: where it is, and its size. */
rv_uefi:
    .quad 0, 0
    .if rv_uefi - rv_files - 2352
    .error "rv_uefi is not where the stub writes it"
    .endif
/* Of line_*: whether line_new was called, and what the drives have (above). */
line_given:
    .quad 0
board_given:                                    /* and whether board_new was */
    .quad 0
line_out:
    .fill 32, 8, 0
line_tail:
    .fill 4, 8, 0
line_taken:
    .fill 4, 8, 0
line_about_known:
    .fill 4, 8, 0
/* Of stick_*: the last command's number, and what is kept of the last two. */
stick_count:
    .quad 0
stick_notes:
    .fill 32, 8, 0
event_count:                                    /* how many events there were, and the last one's halves */
    .fill 3, 8, 0
usb_fixed:                                      /* of the USB controller: where its doorbells are; log2 of the size of a context */
    .long 0, 0
/* Whether area_new and area_leave were called, and the memory that area_work gives, or 0. */
area_given:
    .quad 0
area_left:
    .quad 0
area_memory:
    .quad 0
screen_counts:
    .quad 0, 0, 0, 0
    .balign 32
dot_bits:                                       /* the bit of each of eight pixels */
    .long 1, 2, 4, 8, 16, 32, 64, 128

    .bss
    .balign 4096
host_pd_nvme:                                   /* the NVMe drives' registers */
    .fill 6 * 4096, 1, 0
dma_buses:                                      /* the units' two tables */
    .fill 4096, 1, 0
dma_devices:
    .fill 4096, 1, 0
host_idt:
    .fill 4096, 1, 0
screen_text:                                    /* 768 lines of 240 bytes */
    .fill 768 * 240, 1, 0
    .balign 8
shared_words:
    .fill 121224, 8, 0                          /* rv_hw bounds each access by this number; from
                                                   100680 on: docs/INTERFACES.md, "Shared words" */
given_words:                                    /* 16 for each of 512 processors, and so the next */
    .fill 8192, 8, 0
taken_words:
    .fill 8192, 8, 0
vm_ranges:                                      /* where each of 64 machines is, and how long */
    .fill 128, 8, 0
ring_counts:
    .fill 128, 8, 0
ucode_revisions:                                /* each processor's, after the last turn of all */
    .fill RV_MAX_CPUS, 4, 0

    .section .note.GNU-stack, "", @progbits
