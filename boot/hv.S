/* ratvisor's assembly layer: everything the hypervisor does that Rattle cannot say.
 *
 * It has five parts. `rv_prepare` is where the UEFI stub, on the bootstrap processor, sets up what
 * all the processors share; then `rv_entry` is where it enters the image on each processor. Each
 * records the state of the firmware on its processor, which becomes that processor's guest. The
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
#define D_LAYOUT        (CPU_DATA + 0x0c0)      /* `Layout`: 7 quads */
#define D_LAUNCH        (CPU_DATA + 0x100)      /* `Launch`: LS_QUADS quads */
#define D_REGS          (CPU_DATA + 0x200)      /* `GuestRegs`: R_QUADS quads */
#define D_XCR0          (CPU_DATA + 0x280)      /* the host's XCR0 */
#define D_FW_RSP        (CPU_DATA + 0x288)      /* the firmware's stack pointer, to return to it */
#define D_FW_GDTR       (CPU_DATA + 0x290)      /* scratch for SGDT: 10 bytes */
#define D_FW_IDTR       (CPU_DATA + 0x2a0)      /* scratch for SIDT: 10 bytes */
#define D_INDEX         (CPU_DATA + 0x2b0)      /* the processor's number, from the stub */
#define D_HOST_RSP      (CPU_DATA + 0x2b8)      /* the host's stack pointer last written to the VMCS */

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
 * reserved `size` bytes at RV_BASE: a whole number of 2 MiB pages, as layout.h says. It returns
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
    mov $RV_SIZE_FOR(RV_MAX_CPUS), %eax
    cmp %rax, %rdx
    ja prepare_refused
    movabs $cpu_count, %rax
    mov %rdi, (%rax)
    movabs $bsp_index, %rax
    mov %rsi, (%rax)
    movabs $region_size, %rax
    mov %rdx, (%rax)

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
2:  push %r15                                  /* the screen, for paint_stop after an exit */
    call map_screen
    pop %r15
    xor %eax, %eax
    pop %rbx
    ret
prepare_refused:
    mov $1, %eax
    pop %rbx
    ret

/* ------------------------------------------------------------------------------------------------
 * Entry from the UEFI stub, on each processor once rv_prepare has run: rv_entry(index), in the C
 * calling convention, on the firmware's stack and tables, where `index` is the processor's number.
 * It returns only if the hypervisor did not start, with the reason in rax; the firmware is then
 * as it was. When the hypervisor starts, the caller instead finds itself running as the guest, as
 * if this call had returned 0. The processors start together or not at all (`agree`).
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
    mov %rsp, D_FW_RSP(%r12)
    mov %rdi, %rsi
    xor %edi, %edi
    mov $0x000000ff, %eax                       /* blue in either pixel order's low byte */
    call mark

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

    mov D_INDEX(%r12), %rsi
    mov $1, %edi
    mov $0x00ffff00, %eax
    call mark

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
    mov %r13, %rdi
    mov %rbx, %rsi
    call paint_stop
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
1:  mov $-1, %eax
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
    push %rsi
    call agree
    pop %rsi
    push %rax
    push %rax
    mov $2, %edi
    test %eax, %eax
    mov $0x0000ff00, %eax                       /* green: start */
    jnz 1f
    mov $0x00ff00ff, %eax                       /* magenta: do not */
1:  call mark
    pop %rax
    pop %rax
    ret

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
    .globl hw_vmenter
hw_vmenter:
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
    mov (%rsp), %r13                            /* the vector, for paint_stop */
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
    mov %rbx, %rsi
    mov %r13, %rdi
    or $0x8000, %rdi                            /* a fault, not a stop code */
    call paint_stop
    jmp stop_machine

/* paint_stop(code in rdi, APIC ID in rsi): for a machine with no serial port, what stopped it, on
 * the screen that the stub found (rv_screen), if any: a red band across the top, then the code's
 * low 16 bits and the APIC ID's low 8 as squares, most significant first, white for 1 and grey for
 * 0. The first processor to stop calls it, on its way to hw_stop; it changes any register. */
paint_stop:
    movabs $rv_screen, %r8
    mov (%r8), %r9                              /* the frame buffer, 32 bits a pixel */
    test %r9, %r9
    jz 9f
    mov 8(%r8), %r10                            /* bytes a row */
    mov 16(%r8), %r12                           /* pixels a row */
    mov %rdi, %r13
    mov %rsi, %rbp
    call map_screen
    test %eax, %eax
    jz 9f
    mov $0x00ff0000, %eax
    xor %ecx, %ecx
    xor %edx, %edx
    mov %r12d, %esi
    mov $96, %edi
    call fill_rect
    mov $15, %ebx
5:  bt %rbx, %r13
    mov $0x00ffffff, %eax
    jc 6f
    mov $0x00404040, %eax
6:  mov $15, %ecx
    sub %ebx, %ecx
    imul $40, %ecx
    add $32, %ecx
    mov $128, %edx
    mov $32, %esi
    mov $32, %edi
    call fill_rect
    dec %ebx
    jns 5b
    mov $7, %ebx
7:  bt %rbx, %rbp
    mov $0x00ffffff, %eax
    jc 8f
    mov $0x00404040, %eax
8:  mov $7, %ecx
    sub %ebx, %ecx
    imul $40, %ecx
    add $32, %ecx
    mov $192, %edx
    mov $32, %esi
    mov $32, %edi
    call fill_rect
    dec %ebx
    jns 7b
9:  ret

/* map_screen: maps the first 1024 rows of the screen (rv_screen), or all of them if fewer, in the
 * host's tables, which otherwise map only the region and the APIC's page: by 2 MiB pages,
 * uncacheable, in a gigabyte's table that is there already or else in host_pd_screen, which
 * serves one gigabyte only. rv_prepare calls it, and paint_stop again, which changes nothing then.
 * Returns eax 1 if those rows are mapped, else 0, with r9 the frame buffer and r10 its bytes a row.
 * Changes rax, rcx, rdx, rsi, rdi, r8, r9, r10, r11, r15. */
map_screen:
    movabs $rv_screen, %r8
    mov (%r8), %r9
    mov 8(%r8), %r10
    xor %eax, %eax
    test %r9, %r9
    jz 13f
    mov 24(%r8), %rax                           /* rows */
    mov $1024, %ecx
    cmp %rcx, %rax
    cmova %rcx, %rax
    imul %r10, %rax
    lea (%r9,%rax), %r15                        /* the end of the rows mapped */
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
    mov $1, %eax
13: ret
14: xor %eax, %eax
    ret

/* mark(colour in eax, stage in edi, processor index in rsi): for a machine with no serial port,
 * how far each processor got, as a 12-pixel square on the screen (rv_screen) at column index % 32
 * and, in the group of rows for index / 32, at row `stage`: 0 it entered rv_entry, 1 it calls
 * rv_main, 2 it has the answer of hw_agree (green to start, magenta not). It runs before the
 * first VM exit, on the firmware's page tables, which map the screen. Changes no register. */
mark:
    push %rax
    push %rcx
    push %rdx
    push %rsi
    push %rdi
    push %r8
    push %r9
    push %r10
    push %r11
    push %r14
    movabs $rv_screen, %r8
    mov (%r8), %r9
    test %r9, %r9
    jz 1f
    mov 8(%r8), %r10
    mov %rsi, %rcx
    shr $5, %rcx
    imul $56, %ecx, %edx
    shl $4, %edi
    add %edi, %edx
    add $260, %edx                              /* y */
    lea 12(%rdx), %rcx
    cmp 24(%r8), %rcx
    ja 1f                                       /* below the screen */
    mov %esi, %ecx
    and $31, %ecx
    shl $4, %ecx
    add $32, %ecx                               /* x */
    mov $12, %esi
    mov $12, %edi
    call fill_rect
1:  pop %r14
    pop %r11
    pop %r10
    pop %r9
    pop %r8
    pop %rdi
    pop %rsi
    pop %rdx
    pop %rcx
    pop %rax
    ret

/* fill_rect: the colour in eax over x in ecx, y in edx, width in esi, height in edi, of the frame
 * buffer at r9 with r10 bytes a row. Changes rdx, rdi, r11, r14. */
fill_rect:
1:  test %edi, %edi
    jz 3f
    mov %rdx, %r11
    imul %r10, %r11
    add %r9, %r11
    lea (%r11,%rcx,4), %r11
    mov %esi, %r14d
2:  test %r14d, %r14d
    jz 4f
    mov %eax, (%r11)
    add $4, %r11
    dec %r14d
    jmp 2b
4:  inc %edx
    dec %edi
    jmp 1b
3:  ret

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
host_pd_screen:                                 /* the screen's rows, for paint_stop */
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
/* The screen, which the stub writes in the copy before rv_prepare: the frame buffer, its bytes a
 * row, its pixels a row and its rows; 0 where it found no screen to paint (paint_stop, mark). */
    .balign 8
    .globl rv_screen
rv_screen:
    .quad 0, 0, 0, 0

    .bss
    .balign 4096
host_idt:
    .fill 4096, 1, 0

    .section .note.GNU-stack, "", @progbits
