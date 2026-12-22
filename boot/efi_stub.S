/* ratvisor.efi: a UEFI application that carries the hypervisor image.
 *
 * The firmware loads this file wherever it likes, so all of it is position independent, and the
 * PE32+ header is written out by hand: the file is a flat binary whose offsets are its addresses.
 * The entry reserves the hypervisor's memory with the firmware, as memory that no operating system
 * may use, copies the image there and enters it on every logical processor. If the hypervisor
 * starts, each call returns in the guest, and this application returns an error on purpose: the
 * boot manager then goes on to the next boot option, which is the operating system.
 *
 * The hypervisor has to put every processor under VMX, or none: a processor left outside could
 * write the hypervisor's memory. So the firmware's MP services have to know of every processor
 * and have none disabled, and they start the others (the APs) on the hypervisor while this
 * processor, the bootstrap processor, enters it too. The processors then agree to start together
 * or not at all (`agree` in hv.S).
 */
#include "layout.h"
#include "image.h"

    .code64
    .section .text
image_base:
    .ascii "MZ"
    .fill 58, 1, 0
    .long pe_header - image_base                /* e_lfanew */
pe_header:
    .ascii "PE\0\0"
    .word 0x8664                                /* x86-64 */
    .word 2                                     /* sections */
    .long 0, 0, 0
    .word section_table - optional_header
    .word 0x0206                                /* executable, no line numbers, no debug info */
optional_header:
    .word 0x20b                                 /* PE32+ */
    .byte 2, 47
    .long text_end - text_start                 /* size of code */
    .long 0, 0
    .long efi_entry - image_base
    .long text_start - image_base
    .quad 0x400000                              /* preferred base; any base works */
    .long 0x1000, 0x1000                        /* section and file alignment */
    .word 0, 0, 0, 0, 0, 0
    .long 0
    .long image_end - image_base                /* size of image */
    .long header_end - image_base               /* size of headers */
    .long 0
    .word 10                                    /* EFI application */
    .word 0
    .quad 0, 0, 0, 0
    .long 0
    .long 6                                     /* data directories */
    .quad 0, 0, 0, 0, 0
    .long reloc_start - image_base, 12          /* base relocations: one empty block */
section_table:
    .ascii ".text\0\0\0"
    .long text_end - text_start
    .long text_start - image_base
    .long text_end - text_start
    .long text_start - image_base
    .long 0, 0
    .word 0, 0
    .long 0xE0000060                            /* code, data, execute, read, write */
    .ascii ".reloc\0\0"
    .long 12
    .long reloc_start - image_base
    .long reloc_end - reloc_start
    .long reloc_start - image_base
    .long 0, 0
    .word 0, 0
    .long 0x42000040                            /* data, discardable, read */
    .balign 0x1000
header_end:

text_start:
/* EFI_STATUS efi_entry(EFI_HANDLE image, EFI_SYSTEM_TABLE *table), in the Microsoft convention.
 * It keeps the system table in rbx, the MP services in r12, the number of processors in r13, the
 * bootstrap processor's number in r14, the event of the APs' end in r15, and the size of the
 * hypervisor's memory in rbp. */
efi_entry:
    push %rbx
    push %rbp
    push %rdi
    push %rsi
    push %r12
    push %r13
    push %r14
    push %r15
    sub $0x68, %rsp                             /* shadow space, three arguments, six locals */
    mov %rdx, %rbx
    mov %rdx, system_table(%rip)
    mov %rcx, image_handle(%rip)
    xor %r15d, %r15d

    lea text_hello(%rip), %rcx
    call print

    /* BootServices->LocateProtocol(&EFI_MP_SERVICES_PROTOCOL_GUID, NULL, &mp), then
     * mp->GetNumberOfProcessors(mp, &count, &enabled) and mp->WhoAmI(mp, &bsp) */
    mov 0x60(%rbx), %rax
    lea mp_services_guid(%rip), %rcx
    xor %edx, %edx
    lea 0x38(%rsp), %r8
    call *0x140(%rax)
    test %rax, %rax
    jnz no_count
    mov 0x38(%rsp), %r12
    mov %r12, %rcx
    lea 0x40(%rsp), %rdx
    lea 0x48(%rsp), %r8
    call *0x00(%r12)
    test %rax, %rax
    jnz no_count
    mov 0x40(%rsp), %r13
    cmp 0x48(%rsp), %r13                        /* none disabled */
    jne disabled
    test %r13, %r13
    jz no_count
    cmp $RV_MAX_CPUS, %r13
    ja disabled
    mov %r12, %rcx
    lea 0x50(%rsp), %rdx
    call *0x30(%r12)
    test %rax, %rax
    jnz no_count
    mov 0x50(%rsp), %r14
    cmp %r13, %r14
    jae no_count

    lea text_count(%rip), %rcx
    call print
    mov %r13, %rcx
    call print_hex
    lea text_newline(%rip), %rcx
    call print

    /* BootServices->AllocatePages(AllocateAddress, EfiReservedMemoryType, pages, &address), for
     * 2 MiB and a block for each processor (layout.h) */
    imul $RV_CPU_BLOCK, %r13, %rbp
    add $0x1fffff, %rbp
    and $~0x1fffff, %rbp
    add $RV_IMAGE_MAX, %rbp
    mov 0x60(%rbx), %rax
    mov $2, %ecx
    xor %edx, %edx
    mov %rbp, %r8
    shr $12, %r8
    movabs $RV_BASE, %r10
    mov %r10, 0x58(%rsp)
    lea 0x58(%rsp), %r9
    call *0x28(%rax)
    test %rax, %rax
    jnz no_memory

    cld
    lea payload(%rip), %rsi
    movabs $RV_BASE, %rdi
    mov $IMAGE_FILE_BYTES, %ecx
    rep movsb
    mov %rbp, %rcx
    sub $IMAGE_FILE_BYTES, %rcx
    xor %eax, %eax
    rep stosb

    /* BootServices->LocateProtocol(&EFI_GRAPHICS_OUTPUT_PROTOCOL_GUID, NULL, &gop): where the
     * screen is, for the hypervisor to paint how far it got and why it stopped (rv_screen, in the
     * copy). Only a frame buffer of 32-bit pixels, at least 672 by 224, below the 512 GiB that the
     * host maps. */
    mov 0x60(%rbx), %rax
    lea gop_guid(%rip), %rcx
    xor %edx, %edx
    lea 0x38(%rsp), %r8
    call *0x140(%rax)
    test %rax, %rax
    jnz 1f
    mov 0x38(%rsp), %rax
    mov 0x18(%rax), %rax                        /* gop->Mode */
    test %rax, %rax
    jz 1f
    mov 0x08(%rax), %rcx                        /* Mode->Info */
    test %rcx, %rcx
    jz 1f
    cmpl $1, 0x0c(%rcx)                         /* PixelFormat: RGB or BGR, 8 bits each */
    ja 1f
    mov 0x04(%rcx), %r8d                        /* HorizontalResolution */
    cmp $672, %r8d
    jb 1f
    cmpl $224, 0x08(%rcx)                       /* VerticalResolution */
    jb 1f
    mov 0x20(%rcx), %r10d                       /* PixelsPerScanLine */
    mov 0x18(%rax), %rdx                        /* FrameBufferBase */
    mov 0x20(%rax), %r9                         /* FrameBufferSize */
    add %rdx, %r9
    movabs $0x8000000000, %r11
    cmp %r11, %r9
    ja 1f
    movabs $IMAGE_RV_SCREEN, %r11
    mov %rdx, (%r11)
    shl $2, %r10
    mov %r10, 8(%r11)
    mov %r8, 16(%r11)
    mov 0x08(%rcx), %r8d                        /* VerticalResolution */
    mov %r8, 24(%r11)
1:

    /* The memory for virtual machines, from gigabyte rsi to before gigabyte rdi: none, but in
     * ratvisor-shell.efi the most that BootServices->AllocatePages(AllocateAnyPages,
     * EfiReservedMemoryType, pages, &address) gives in one piece, from two gigabytes on, above
     * 4 GiB. Its first gigabyte goes to have it start at a whole one. No system uses it again. */
    mov $4, %esi
    mov $4, %edi
#ifdef RV_SHELL
    mov $256, %esi
1:  mov 0x60(%rbx), %rax
    xor %ecx, %ecx
    xor %edx, %edx
    mov %rsi, %r8
    shl $18, %r8
    lea 0x58(%rsp), %r9
    call *0x28(%rax)
    test %rax, %rax
    jz 2f
    dec %rsi
    cmp $2, %rsi
    jae 1b
    jmp 3f
2:  mov 0x58(%rsp), %rax
    add $0x3fffffff, %rax
    shr $30, %rax
    lea -1(%rax,%rsi), %rdi
    cmp $512, %rdi
    ja 3f
    cmp $4, %rax
    jb 3f
    mov %rax, %rsi
    jmp 4f
3:  mov $4, %esi                                /* none that will do */
    mov $4, %edi
    jmp 5f

    /* Of the gigabyte that this leaves out, before the pool or after it, the larger part is for
     * the files that virtual machines start from: Linux and its initial file system. */
4:  mov 0x58(%rsp), %rax                        /* before the pool */
    mov %rsi, %rcx
    shl $30, %rcx
    sub %rax, %rcx
    cmp $0x20000000, %rcx
    jae 6f
    mov $0x40000000, %edx                       /* after it */
    sub %rcx, %rdx
    mov %rdx, %rcx
    mov %rdi, %rax
    shl $30, %rax
6:  mov %rax, files_at(%rip)
    mov %rcx, files_room(%rip)
    call load_files
5:  call measure_tsc
#endif

    /* The last line before the hypervisor takes the screen, and no cursor there from now on:
     * ConOut->EnableCursor(ConOut, FALSE). Neither changes rsi or rdi. */
    lea text_entering(%rip), %rcx
    call print
    mov 0x40(%rbx), %rcx
    xor %edx, %edx
    call *0x40(%rcx)

    /* rv_prepare(count, bsp, size, pool, pool_end), in the C convention, like rv_entry below. */
    mov %rsi, %rcx
    mov %rdi, %r8
    mov %r13, %rdi
    mov %r14, %rsi
    mov %rbp, %rdx
    movabs $IMAGE_RV_PREPARE, %rax
    call *%rax
    test %rax, %rax
    jnz not_prepared

    cmp $1, %r13
    je enter
    /* BootServices->CreateEvent(0, 0, NULL, NULL, &event): an event with no notification, which
     * CheckEvent can test. Then mp->StartupAllAPs(mp, ap_procedure, FALSE, event, 0, mp, NULL):
     * each AP enters the hypervisor, and the firmware signals the event once every AP has come
     * back from it. With an event, the call does not wait for that. */
    mov 0x60(%rbx), %rax
    xor %ecx, %ecx
    xor %edx, %edx
    xor %r8d, %r8d
    xor %r9d, %r9d
    lea 0x38(%rsp), %r10
    mov %r10, 0x20(%rsp)
    call *0x50(%rax)
    test %rax, %rax
    jnz no_aps
    mov 0x38(%rsp), %r15
    mov %r12, %rcx
    lea ap_procedure(%rip), %rdx
    xor %r8d, %r8d
    mov %r15, %r9
    movq $0, 0x20(%rsp)
    mov %r12, 0x28(%rsp)
    movq $0, 0x30(%rsp)
    call *0x10(%r12)
    test %rax, %rax
    jnz no_aps

    /* rv_entry(index), in the C convention. Every register but rsp may change across it, but for
     * those of the Microsoft convention's that rv_entry keeps: rbx, rbp, rsi, rdi and r12 to r15,
     * and the vector registers. */
enter:
    mov %r14, %rdi
#ifdef RV_SHELL
    mov $1, %esi
#else
    xor %esi, %esi
#endif
    movabs $IMAGE_RV_ENTRY, %rax
    call *%rax
    mov %rax, 0x40(%rsp)

    /* What the firmware prints from here on goes to the bottom of the screen, below what the
     * hypervisor shows: ConOut->QueryMode(ConOut, ConOut->Mode->Mode, &columns, &rows), then
     * ConOut->SetCursorPosition(ConOut, 0, rows - 2). */
    mov 0x40(%rbx), %rcx
    mov 0x48(%rcx), %rax
    movslq 0x04(%rax), %rdx
    lea 0x50(%rsp), %r8
    lea 0x58(%rsp), %r9
    call *0x18(%rcx)
    test %rax, %rax
    jnz 1f
    mov 0x58(%rsp), %r8
    sub $2, %r8
    jb 1f
    mov 0x40(%rbx), %rcx
    xor %edx, %edx
    call *0x38(%rcx)
1:
    /* Wait for the APs to come back from it, as guests or not: BootServices->CheckEvent(event),
     * then BootServices->Stall(10000). For as long as they take, saying so every ten seconds:
     * each AP comes back into ap_procedure, in this image, which the firmware frees once the
     * stub returns. */
    test %r15, %r15
    jz report
1:  mov $1000, %esi
2:  mov 0x60(%rbx), %rax
    mov %r15, %rcx
    call *0x78(%rax)
    test %rax, %rax
    jz 3f
    mov 0x60(%rbx), %rax
    mov $10000, %ecx
    call *0xf8(%rax)
    dec %esi
    jnz 2b
    lea text_late(%rip), %rcx
    call print
    jmp 1b
3:  mov 0x60(%rbx), %rax                        /* BootServices->CloseEvent(event) */
    mov %r15, %rcx
    call *0x70(%rax)

report:
    mov 0x40(%rsp), %rax
    test %rax, %rax
    jnz not_started
#ifndef RV_SHELL
    lea text_guest(%rip), %rcx
    call print
#else
    /* The shell, in ratvisor-shell.efi. This code is the guest now: the firmware reads the keys,
     * from its USB keyboard or serial port, and each goes to ratvisor by VMCALL (`handle` in the
     * ratvisor crate), in rcx: the character in bits 0 to 15, the scan code in bits 16 to 31, and
     * the state of the shift keys from bit 32 on; or 0 for no key, every 5 ms. The answer in rax is
     * 0 to go on, 1 to boot the next disk, 2 to reset, and 4 to go on without a pause.
     *
     * First BootServices->SetWatchdogTimer(0, 0, 0, NULL): the firmware would reset the machine
     * after five minutes in this application. Then BootServices->HandleProtocol(ConsoleInHandle,
     * &EFI_SIMPLE_TEXT_INPUT_EX_PROTOCOL_GUID, &ex), which tells the shift keys' state. */
    mov 0x60(%rbx), %rax
    xor %ecx, %ecx
    xor %edx, %edx
    xor %r8d, %r8d
    xor %r9d, %r9d
    call *0x100(%rax)
    movq $0, 0x38(%rsp)
    mov 0x60(%rbx), %rax
    mov 0x28(%rbx), %rcx
    lea input_ex_guid(%rip), %rdx
    lea 0x38(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jz 4f
    movq $0, 0x38(%rsp)

4:  xor %esi, %esi                              /* no key */
5:  mov %rsi, %rcx
    vmcall
    cmp $1, %eax
    je 8f
    cmp $2, %eax
    je 9f
    mov %eax, %edi
6:  movq $0, 0x50(%rsp)
    movq $0, 0x58(%rsp)
    lea 0x50(%rsp), %rdx
    mov 0x38(%rsp), %rcx
    test %rcx, %rcx
    jz 1f
    call *0x08(%rcx)                            /* ex->ReadKeyStrokeEx(ex, &key) */
    jmp 2f
1:  mov 0x30(%rbx), %rcx                        /* ConIn->ReadKeyStroke(ConIn, &key) */
    call *0x08(%rcx)
2:  test %rax, %rax
    jnz 7f
    mov 0x50(%rsp), %ecx                        /* the scan code, then the character */
    test %ecx, %ecx
    jz 6b
    rol $16, %ecx
    mov 0x54(%rsp), %esi
    shl $32, %rsi
    or %rcx, %rsi
    jmp 5b
7:  cmp $4, %edi                                /* none: BootServices->Stall(5000) */
    je 4b
    mov 0x60(%rbx), %rax
    mov $5000, %ecx
    call *0xf8(%rax)
    jmp 4b
8:  jmp done                                    /* boot */
9:  mov 0x58(%rbx), %rax                        /* RuntimeServices->ResetSystem(cold, 0, 0, NULL) */
    xor %ecx, %ecx
    xor %edx, %edx
    xor %r8d, %r8d
    xor %r9d, %r9d
    call *0x68(%rax)
#endif
    jmp done

no_count:
    lea text_no_count(%rip), %rcx
    call print
    jmp done

disabled:
    lea text_disabled(%rip), %rcx
    call print
    jmp done

no_memory:
    lea text_no_memory(%rip), %rcx
    call print
    jmp done

not_prepared:
    lea text_not_prepared(%rip), %rcx
    call print
    jmp done

no_aps:
    test %r15, %r15
    jz 1f
    mov 0x60(%rbx), %rax                        /* BootServices->CloseEvent(event) */
    mov %r15, %rcx
    call *0x70(%rax)
1:  lea text_no_aps(%rip), %rcx
    call print
    jmp done

not_started:
    lea text_not_started(%rip), %rcx
    call print
    mov 0x40(%rsp), %rcx
    call print_hex
    lea text_without(%rip), %rcx
    call print

done:
    add $0x68, %rsp
    pop %r15
    pop %r14
    pop %r13
    pop %r12
    pop %rsi
    pop %rdi
    pop %rbp
    pop %rbx
    movabs $0x800000000000000E, %rax            /* EFI_NOT_FOUND: try the next boot option */
    ret

/* VOID ap_procedure(VOID *mp), in the Microsoft convention: what each AP runs, as
 * mp->WhoAmI(mp, &index), then rv_entry(index). It keeps the registers that its caller may rely
 * on, as rv_entry does. An AP that cannot say who it is does not come, and then the hypervisor
 * starts on no processor. */
ap_procedure:
    push %rbx
    push %rbp
    push %rdi
    push %rsi
    push %r12
    push %r13
    push %r14
    push %r15
    sub $0x38, %rsp
    lea 0x28(%rsp), %rdx
    call *0x30(%rcx)
    test %rax, %rax
    jnz 1f
    mov 0x28(%rsp), %rdi
    xor %esi, %esi
    movabs $IMAGE_RV_ENTRY, %rax
    call *%rax
1:  add $0x38, %rsp
    pop %r15
    pop %r14
    pop %r13
    pop %r12
    pop %rsi
    pop %rdi
    pop %rbp
    pop %rbx
    ret

#ifdef RV_SHELL
/* load_files: reads Linux and its initial file system, EFI/ratvisor/vmlinuz and
 * EFI/ratvisor/initrd, to files_at, and leaves where they are and how long in rv_files: from the
 * disk that this program came from, or, since a boot loader may name another as that (GRUB names
 * its root), from the first of the firmware's file systems that has them. A file that is not
 * there has no size. rbx is the system table. */
load_files:
    push %rsi
    push %rdi
    push %r14
    sub $0x40, %rsp
    lea text_files(%rip), %rcx
    call print
    movq $0, 0x28(%rsp)
    mov 0x60(%rbx), %rax                        /* HandleProtocol(image, &loaded image, &) */
    mov image_handle(%rip), %rcx
    lea loaded_image_guid(%rip), %rdx
    lea 0x28(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 1f
    mov 0x28(%rsp), %rcx                        /* its device */
    mov 0x18(%rcx), %rcx
    call load_from
    test %eax, %eax
    jnz 3f
    /* LocateHandleBuffer(ByProtocol, &file system, NULL, &count, &handles) */
1:  movq $0, 0x30(%rsp)
    movq $0, 0x38(%rsp)
    mov 0x60(%rbx), %rax
    mov $2, %ecx
    lea file_system_guid(%rip), %rdx
    xor %r8d, %r8d
    lea 0x30(%rsp), %r9
    lea 0x38(%rsp), %r10
    mov %r10, 0x20(%rsp)
    call *0x138(%rax)
    test %rax, %rax
    jnz 3f
    xor %r14d, %r14d
2:  cmp 0x30(%rsp), %r14
    jae 3f
    mov 0x38(%rsp), %rax
    mov (%rax,%r14,8), %rcx
    inc %r14
    call load_from
    test %eax, %eax
    jz 2b
3:  add $0x40, %rsp
    pop %r14
    pop %rdi
    pop %rsi
    ret

/* load_from(device in rcx): the same from one disk. eax is 1 if Linux is there. */
load_from:
    push %rsi
    push %rdi
    sub $0x38, %rsp
    mov 0x60(%rbx), %rax                        /* HandleProtocol(device, &file system, &) */
    lea file_system_guid(%rip), %rdx
    lea 0x28(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 4f
    mov 0x28(%rsp), %rcx                        /* OpenVolume(it, &root) */
    lea volume(%rip), %rdx
    call *0x08(%rcx)
    test %rax, %rax
    jnz 4f
    lea name_kernel(%rip), %rdx
    xor %esi, %esi
1:  mov volume(%rip), %rcx                      /* root->Open(root, &file, name, read, 0) */
    mov %rdx, %r8
    lea 0x28(%rsp), %rdx
    mov $1, %r9d
    movq $0, 0x20(%rsp)
    call *0x08(%rcx)
    test %rax, %rax
    jnz 3f
    mov files_room(%rip), %rax                  /* file->Read(file, &size, where) */
    mov %rax, 0x30(%rsp)
    mov 0x28(%rsp), %rcx
    lea 0x30(%rsp), %rdx
    mov files_at(%rip), %r8
    call *0x20(%rcx)
    mov %rax, %rdi
    mov 0x28(%rsp), %rcx                        /* file->Close(file) */
    call *0x10(%rcx)
    test %rdi, %rdi
    jnz 3f
    movabs $IMAGE_RV_FILES, %rdx
    mov files_at(%rip), %rax
    mov 0x30(%rsp), %rcx
    mov %rax, (%rdx,%rsi)
    mov %rcx, 8(%rdx,%rsi)
    add $0xfff, %rcx                            /* the next one from the next page on */
    and $~0xfff, %rcx
    add %rcx, files_at(%rip)
    sub %rcx, files_room(%rip)
    ja 3f
    movq $0, files_room(%rip)
3:  add $16, %rsi
    lea name_initrd(%rip), %rdx
    cmp $16, %rsi
    jne 4f
    movabs $IMAGE_RV_FILES, %rax                /* without Linux, no initial file system */
    cmpq $0, 8(%rax)
    jne 1b
4:  movabs $IMAGE_RV_FILES, %rdx
    xor %eax, %eax
    cmpq $0, 8(%rdx)
    setne %al
    add $0x38, %rsp
    pop %rdi
    pop %rsi
    ret

/* measure_tsc: how far the time-stamp counter counts in 50 ms of BootServices->Stall, in kHz. */
measure_tsc:
    push %rsi
    sub $0x20, %rsp
    rdtsc
    shl $32, %rdx
    or %rdx, %rax
    mov %rax, %rsi
    mov 0x60(%rbx), %rax
    mov $50000, %ecx
    call *0xf8(%rax)
    rdtsc
    shl $32, %rdx
    or %rdx, %rax
    sub %rsi, %rax
    xor %edx, %edx
    mov $50, %ecx
    div %rcx
    movabs $IMAGE_RV_FILES, %rcx
    mov %rax, 32(%rcx)
    add $0x20, %rsp
    pop %rsi
    ret

    .balign 8
files_at:
    .quad 0
files_room:
    .quad 0
volume:
    .quad 0
loaded_image_guid:                              /* 5b1b31a1-9562-11d2-8e3f-00a0c969723b */
    .long 0x5b1b31a1
    .word 0x9562, 0x11d2
    .byte 0x8e, 0x3f, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b
file_system_guid:                               /* 964e5b22-6459-11d2-8e39-00a0c969723b */
    .long 0x964e5b22
    .word 0x6459, 0x11d2
    .byte 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b
input_ex_guid:                                  /* dd9e7534-7762-4698-8c14-f58517a625aa */
    .long 0xdd9e7534
    .word 0x7762, 0x4698
    .byte 0x8c, 0x14, 0xf5, 0x85, 0x17, 0xa6, 0x25, 0xaa
text_files:
    .asciz "ratvisor: loading linux for virtual machines\r\n"
    .balign 2
name_kernel:
    .string16 "\\EFI\\ratvisor\\vmlinuz"
name_initrd:
    .string16 "\\EFI\\ratvisor\\initrd"
#endif

/* print(text in rcx): to the first serial port, and then to the firmware's console (ConOut), so
 * that a machine with no serial port shows it on its screen. At most 255 characters reach the
 * console. Changes rax, rcx, rdx, r8, r9, r10, r11. */
print:
    push %rcx
    sub $0x220, %rsp                            /* shadow space, then 256 UCS-2 characters */
    mov %rcx, %r8
1:  movzbl (%r8), %ecx
    test %cl, %cl
    jz 3f
    mov $0x3fd, %edx
2:  in %dx, %al
    test $0x20, %al
    jz 2b
    mov $0x3f8, %edx
    mov %cl, %al
    out %al, %dx
    inc %r8
    jmp 1b
3:  mov 0x220(%rsp), %r8                        /* the text again, widened into the buffer */
    lea 0x20(%rsp), %r9
    mov $255, %r10d
4:  movzbl (%r8), %eax
    mov %ax, (%r9)
    test %eax, %eax
    jz 5f
    inc %r8
    add $2, %r9
    dec %r10d
    jnz 4b
    movw $0, (%r9)
5:  mov system_table(%rip), %rax
    test %rax, %rax
    jz 6f
    mov 0x40(%rax), %rcx                        /* ConOut */
    test %rcx, %rcx
    jz 6f
    lea 0x20(%rsp), %rdx
    call *0x08(%rcx)                            /* ConOut->OutputString(ConOut, text) */
    wbinvd                                      /* once the firmware runs as the guest, its
                                                   screen may be cached: write it back */
6:  add $0x228, %rsp
    ret

/* print_hex(value in rcx): sixteen hexadecimal digits, by print. Changes rax, rcx, rdx, r8, r9,
 * r10, r11. */
print_hex:
    sub $0x28, %rsp                             /* seventeen bytes of text, keeping rsp aligned */
    mov %rcx, %r9
    xor %r10d, %r10d
1:  rol $4, %r9
    mov %r9d, %ecx
    and $15, %ecx
    cmp $10, %cl
    jb 2f
    add $0x27, %cl                              /* 10-15 -> 'a'-'f' */
2:  add $0x30, %cl
    mov %cl, (%rsp,%r10)
    inc %r10d
    cmp $16, %r10d
    jb 1b
    movb $0, 16(%rsp)
    mov %rsp, %rcx
    call print
    add $0x28, %rsp
    ret

    .balign 8
system_table:                                   /* the firmware's system table, for print */
    .quad 0
image_handle:                                   /* this program's own handle */
    .quad 0
text_hello:
    .asciz "\r\nratvisor: loading the hypervisor\r\n"
text_count:
    .asciz "ratvisor: logical processors "
text_newline:
    .asciz "\r\n"
text_no_count:
    .asciz "ratvisor: the firmware does not say which processors there are; booting without the hypervisor\r\n"
text_disabled:
    .asciz "ratvisor: the firmware has disabled a processor, or knows of more than ratvisor takes; booting without the hypervisor\r\n"
text_no_memory:
    .asciz "ratvisor: the firmware refused the hypervisor's memory; booting without it\r\n"
text_not_prepared:
    .asciz "ratvisor: the hypervisor refused its memory; booting without it\r\n"
text_no_aps:
    .asciz "ratvisor: the firmware did not start the other processors; booting without the hypervisor\r\n"

    .balign 4
mp_services_guid:                               /* EFI_MP_SERVICES_PROTOCOL_GUID */
    .long 0x3fdda605
    .word 0xa76e, 0x4f46
    .byte 0xad, 0x29, 0x12, 0xf4, 0x53, 0x1b, 0x3d, 0x08
gop_guid:                                       /* EFI_GRAPHICS_OUTPUT_PROTOCOL_GUID */
    .long 0x9042a9de
    .word 0x23dc, 0x4a38
    .byte 0x96, 0xfb, 0x7a, 0xde, 0xd0, 0x80, 0x51, 0x6a
text_not_started:
    .asciz "ratvisor: the hypervisor did not start, reason "
text_without:
    .asciz "; booting without it\r\n"
text_late:
    .asciz "ratvisor: still waiting for the other processors to come back to the firmware\r\n"
text_entering:
    .asciz "ratvisor: starting the hypervisor on every processor\r\n"
text_guest:
    .asciz "ratvisor: the firmware now runs as the guest; handing over to the next boot option\r\n"

    .if IMAGE_MEMORY_BYTES > RV_IMAGE_MAX
    .error "the hypervisor image does not fit RV_IMAGE_MAX"
    .endif

    .balign 16
payload:
    .incbin "hv.bin"
    .balign 0x1000
text_end:

reloc_start:
    .long 0, 12
    .word 0, 0
    .balign 0x1000
reloc_end:
image_end:

    .section .note.GNU-stack, "", @progbits
