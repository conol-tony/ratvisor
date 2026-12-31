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

/* The largest microcode file that is read: 64 MiB, four times all that Intel publishes. */
#define UCODE_MOST      0x4000000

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
#ifdef RV_SHELL
    add $RV_WORK, %rbp                          /* and the volumes' memory */
#endif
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
     * copy). With the shell, which is there to be read, in the mode that `choose_mode` sets first. */
    mov 0x60(%rbx), %rax
    lea gop_guid(%rip), %rcx
    xor %edx, %edx
    lea 0x38(%rsp), %r8
    call *0x140(%rax)
    test %rax, %rax
    jnz 1f
    mov 0x38(%rsp), %rcx
#ifdef RV_SHELL
    call choose_mode
    test %eax, %eax
    jz 1f                                       /* only the serial port, then */
    mov screen_gop(%rip), %rcx
    lea screen_is(%rip), %r11
    call read_screen
    mov screen_gop(%rip), %rcx
#endif
    movabs $IMAGE_RV_SCREEN, %r11
    call read_screen
1:

    /* The memory for virtual machines, from gigabyte rsi to before gigabyte rdi: none, but in
     * ratvisor-shell.efi the most that BootServices->AllocatePages(AllocateAnyPages,
     * EfiReservedMemoryType, pages, &address) gives in one piece, from two gigabytes on, above
     * 4 GiB. Its first gigabyte goes to have it start at a whole one. The firmware gets it back when
     * the shell boots the next disk. */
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
    jnz 5f
    mov 0x58(%rsp), %rax
    mov %rax, pool_at(%rip)
    mov %rsi, %rax
    shl $18, %rax
    mov %rax, pool_pages(%rip)
    jmp 2f
5:  dec %rsi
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
    call find_disks
    call find_card
    cmpq $0, nic_handle(%rip)
    jne 7f
    call find_network
7:
    /* A page for processors to halt in once they go back to the firmware, of the kind that no
     * system takes for itself: AllocatePages(any, EfiRuntimeServicesCode, 1, &page). */
    mov 0x60(%rbx), %rax
    xor %ecx, %ecx
    mov $5, %edx
    mov $1, %r8d
    movq $0, 0x50(%rsp)
    lea 0x50(%rsp), %r9
    call *0x28(%rax)
    test %rax, %rax
    jnz 5f
    mov 0x50(%rsp), %rdx
    movl $0xfdebf4fa, (%rdx)                    /* cli; hlt; jmp to the hlt */
    movabs $IMAGE_RV_FILES, %rax
    mov %rdx, 608(%rax)
5:  call measure_tsc
#endif

    call load_microcode
    call find_dma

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
#ifdef RV_SHELL
    call take_nvme
#endif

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
    call free_microcode
    mov 0x40(%rsp), %rax
    test %rax, %rax
    jnz not_started
    call hide_dma
#ifndef RV_SHELL
    lea text_guest(%rip), %rcx
    call print
#else
    /* The shell, in ratvisor-shell.efi. This code is the guest now: the firmware reads the keys,
     * from its USB keyboard or serial port, and each goes to ratvisor by VMCALL (`handle` in the
     * ratvisor crate), in rcx: the character in bits 0 to 15, the scan code in bits 16 to 31, and
     * the state of the shift keys from bit 32 on; or 0 for no key, every 5 ms; and screen_state in r8. The answer in rax is
     * 0 to go on, 1 to boot the next disk, 2 to reset, 4 to go on without a pause, 5 to read or
     * write a virtual machine's disk (`serve_disk`), 6 to have the USB controller back
     * (`usb_back`), and 7 to set the screen's mode again (`renew_screen`). After each, a frame may go out and another
     * come in (`serve_network`).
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
    mov disk_result(%rip), %rdx
    movq $0, disk_result(%rip)
    mov received(%rip), %r10
    movq $0, received(%rip)
    mov screen_state(%rip), %r8
    vmcall
    call serve_network
    cmp $5, %eax
    jne 1f
    call serve_disk
    mov $4, %eax                                /* there may be more to do */
1:  cmp $6, %eax
    jne 1f
    call usb_back
    mov $4, %eax
1:  cmp $7, %eax
    jne 1f
    call renew_screen
    mov $4, %eax                                /* it is to be drawn anew */
1:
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
7:  cmp $4, %edi                                /* none: BootServices->Stall(µs) */
    je 4b
    mov 0x60(%rbx), %rax
    mov pause(%rip), %rcx
    call *0xf8(%rax)
    jmp 4b
8:  mov network(%rip), %rdi                     /* boot: the card stops, Shutdown(this) and */
    test %rdi, %rdi                             /* Stop(this) */
    jz 1f
    mov %rdi, %rcx
    call *0x28(%rdi)
    mov %rdi, %rcx
    call *0x10(%rdi)
1:  mov pool_at(%rip), %rcx                     /* BootServices->FreePages(at, pages): ratvisor */
    mov pool_pages(%rip), %rdx                  /* gave the machines' memory back before it said */
    test %rdx, %rdx                             /* to boot */
    jz done
    mov 0x60(%rbx), %rax
    call *0x30(%rax)
    jmp done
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
    call free_microcode
    lea text_not_prepared(%rip), %rcx
    call print
    jmp done

no_aps:
    test %r15, %r15
    jz 1f
    mov 0x60(%rbx), %rax                        /* BootServices->CloseEvent(event) */
    mov %r15, %rcx
    call *0x70(%rax)
1:  call free_microcode
    lea text_no_aps(%rip), %rcx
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
#ifdef RV_SHELL
    call old_mode
    call give_nvme
    call start_loader
#endif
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

/* read_screen(gop in rcx, to in r11) -> eax: 1, and there is written where the screen is in its
 * present mode, as rv_screen in hv.S has it: the frame buffer, its bytes a row, its pixels a row and
 * its rows; or 0, and nothing is written, if the hypervisor cannot use it. Nothing that the firmware
 * says is taken on trust that can be checked: 32-bit pixels, at least 672 by 224, rows no shorter
 * than their pixels, a frame buffer as large as all of its rows, that ends below the 512 GiB that
 * the host maps. Changes rcx, rdx, r8, r9, r10. */
read_screen:
    mov 0x18(%rcx), %rax                        /* gop->Mode */
    test %rax, %rax
    jz 1f
    cmpq $36, 0x10(%rax)                        /* SizeOfInfo: as much as is read below */
    jb 1f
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
    cmp %r8d, %r10d
    jb 1f
    shl $2, %r10
    mov 0x08(%rcx), %r9d                        /* the bytes of all rows: less than 2^66, */
    mov %r10, %rdx
    imul %r9, %rdx                              /* so the product may not fit */
    jo 1f
    cmp %rdx, 0x20(%rax)                        /* FrameBufferSize */
    jb 1f
    mov 0x18(%rax), %rdx                        /* FrameBufferBase */
    test %rdx, %rdx
    jz 1f
    mov %rdx, %r9
    add 0x20(%rax), %r9
    jc 1f
    movabs $0x8000000000, %rax
    cmp %rax, %r9
    ja 1f
    mov %rdx, (%r11)
    mov %r10, 8(%r11)
    mov %r8, 16(%r11)
    mov 0x08(%rcx), %r8d
    mov %r8, 24(%r11)
    mov $1, %eax
    ret
1:  xor %eax, %eax
    ret

#ifdef RV_SHELL
/* choose_mode(gop in rcx): sets the mode in which the shell can be read best. Of the modes with a
 * frame buffer that ratvisor can use, at most 3840 by 2160 and no larger than the panel, that is
 * the largest of the panel's shape, or if none has it, the largest. If the firmware does not say
 * what the panel is, it is the largest of at most 1920 by 1080, as a mode that the panel cannot
 * show leaves it dark. The firmware's own mode stays if ratvisor can use it and no other is better,
 * and comes back if the new one is refused, or is not what the firmware said that it would be
 * (read_screen). eax is 1, or 0 if that failed too, and what the screen shows is not known: the
 * hypervisor is then told of none. rbx is the system table. */
choose_mode:
    push %rsi
    push %rdi
    push %rbp
    push %r12
    push %r13
    push %r14
    push %r15
    sub $0x40, %rsp
    mov %rcx, screen_gop(%rip)
    mov %rcx, %r12
    mov 0x18(%rcx), %rax                        /* gop->Mode */
    test %rax, %rax
    jz 9f                                       /* with 0 */
    mov 0x04(%rax), %eax                        /* Mode->Mode */
    mov %eax, screen_was(%rip)
    mov %eax, screen_mode(%rip)
    call panel_size
    mov $3840, %r13d                            /* the most columns and rows of pixels */
    mov $2160, %r14d
    test %edi, %edi
    jz 1f
    cmp %r13d, %edi
    cmovb %edi, %r13d
    cmp %r14d, %ebp
    cmovb %ebp, %r14d
1:  xor %r15d, %r15d                            /* the best score: the present mode's */
    mov %r12, %rcx
    lea screen_now(%rip), %r11
    call read_screen
    test %eax, %eax
    jz 2f
    mov 0x18(%r12), %rax
    mov 0x08(%rax), %rcx
    call mode_score
    mov %rax, %r15
2:  test %edi, %edi
    jnz 3f
    mov $1920, %r13d
    mov $1080, %r14d
3:  xor %esi, %esi
4:  mov 0x18(%r12), %rax
    test %rax, %rax
    jz 6f
    cmp (%rax), %esi                            /* Mode->MaxMode */
    jae 6f
    mov %r12, %rcx                              /* gop->QueryMode(gop, mode, &size, &info) */
    mov %esi, %edx
    lea 0x30(%rsp), %r8
    lea 0x38(%rsp), %r9
    call *0x00(%r12)
    test %rax, %rax
    jnz 5f
    cmpq $36, 0x30(%rsp)                        /* as in read_screen */
    jb 7f
    mov 0x38(%rsp), %rcx
    call mode_score
    cmp %r15, %rax
    jbe 7f
    mov %rax, %r15
    mov %esi, screen_mode(%rip)
7:  mov 0x60(%rbx), %rax                        /* BootServices->FreePool(info) */
    mov 0x38(%rsp), %rcx
    call *0x48(%rax)
5:  inc %esi
    jmp 4b
6:  mov screen_mode(%rip), %edx
    cmp screen_was(%rip), %edx
    je 8f
    call set_mode
    movq $3, screen_state(%rip)
    test %eax, %eax
    jnz 9f
    movq $1, screen_state(%rip)
    mov screen_was(%rip), %edx                  /* the old one again, as it was */
    mov %edx, screen_mode(%rip)
    call set_mode
    jmp 9f
8:  mov $1, %eax                                /* it was not touched; read_screen looks at it */
9:  add $0x40, %rsp
    pop %r15
    pop %r14
    pop %r13
    pop %r12
    pop %rbp
    pop %rdi
    pop %rsi
    ret

/* set_mode(mode in edx) -> eax: 1 if the screen is in that mode now, and the hypervisor can use it,
 * as screen_now says; or 0. SetMode's own answer is not enough. r12 is the protocol. Changes what a
 * call of the firmware may. */
set_mode:
    push %rsi
    sub $0x20, %rsp
    mov %edx, %esi
    mov %r12, %rcx                              /* gop->SetMode(gop, mode) */
    call *0x08(%r12)
    wbinvd                                      /* as in print: it makes the screen black */
    test %rax, %rax
    jnz 1f
    mov 0x18(%r12), %rax
    test %rax, %rax
    jz 1f
    cmp 0x04(%rax), %esi                        /* Mode->Mode */
    jne 1f
    mov %r12, %rcx
    lea screen_now(%rip), %r11
    call read_screen
    jmp 2f
1:  xor %eax, %eax
2:  add $0x20, %rsp
    pop %rsi
    ret

/* mode_score(info in rcx) -> rax: how good a mode is, 0 if it will not do: its pixels, and more
 * than any number of them if it has the panel's shape, to a 64th. The panel is edi by ebp, or edi
 * is 0; a mode is at most r13d by r14d. Changes rdx, r8, r9, r10, r11. */
mode_score:
    xor %eax, %eax
    cmpl $1, 0x0c(%rcx)                         /* as in read_screen */
    ja 9f
    mov 0x04(%rcx), %r8d
    cmp $672, %r8d
    jb 9f
    cmp %r13d, %r8d
    ja 9f
    mov 0x08(%rcx), %r9d
    cmp $224, %r9d
    jb 9f
    cmp %r14d, %r9d
    ja 9f
    cmp 0x20(%rcx), %r8d
    ja 9f
    mov %r8, %rax
    imul %r9, %rax
    test %edi, %edi
    jz 9f
    mov %r8, %r10                               /* its width by the panel's height, against */
    imul %rbp, %r10                             /* its height by the panel's width */
    mov %r9, %rdx
    imul %rdi, %rdx
    sub %r10, %rdx
    jns 1f
    neg %rdx
1:  shl $6, %rdx
    cmp %r10, %rdx
    ja 9f
    bts $32, %rax
9:  ret

/* panel_size() -> edi, ebp: the panel's own columns and rows of pixels, from the first detailed
 * timing of its EDID, as BootServices->LocateProtocol(&guid, NULL, &edid) finds it: the one that
 * the firmware uses, or else the one that it read. One whose bytes do not add up to 0 is damaged,
 * and not used. 0 and 0 if there is none. With several displays it is that of the first that the
 * firmware names, which may be another's than the graphics protocol's. */
panel_size:
    push %rsi
    sub $0x30, %rsp
    lea edid_active_guid(%rip), %rsi
1:  mov 0x60(%rbx), %rax
    mov %rsi, %rcx
    xor %edx, %edx
    lea 0x28(%rsp), %r8
    call *0x140(%rax)
    test %rax, %rax
    jnz 2f
    mov 0x28(%rsp), %rcx
    cmpl $128, (%rcx)                           /* SizeOfEdid */
    jb 2f
    mov 0x08(%rcx), %rcx                        /* Edid */
    test %rcx, %rcx
    jz 2f
    movabs $0x00ffffffffffff00, %rax
    cmp %rax, (%rcx)
    jne 2f
    xor %eax, %eax
    xor %edx, %edx
4:  add (%rcx,%rdx), %al                        /* the sum of its first block */
    inc %edx
    cmp $128, %edx
    jb 4b
    test %al, %al
    jnz 2f
    cmpw $0, 54(%rcx)                           /* its pixel clock: 0 if it is no timing */
    je 2f
    movzbl 58(%rcx), %edi
    and $0xf0, %edi
    shl $4, %edi
    movzbl 56(%rcx), %eax
    or %eax, %edi
    jz 2f
    movzbl 61(%rcx), %ebp
    and $0xf0, %ebp
    shl $4, %ebp
    movzbl 59(%rcx), %eax
    or %eax, %ebp
    jz 2f
    testb $0x80, 71(%rcx)                       /* interlaced: half of the rows */
    jz 9f
    add %ebp, %ebp
    jmp 9f
2:  lea edid_discovered_guid(%rip), %rax
    cmp %rax, %rsi
    mov %rax, %rsi
    jne 1b
    xor %edi, %edi
    xor %ebp, %ebp
9:  add $0x30, %rsp
    pop %rsi
    ret

/* renew_screen: sets the screen's mode again, for a panel that lost its signal when its plug was
 * out: nothing but the firmware's driver starts the link to it. Another mode comes first, as a
 * driver may take a mode that is set already as done. The hypervisor goes on with the frame buffer
 * that it was told of, so screen_state is 0 unless the screen is there again, in every respect: it
 * draws nothing from when it asked for this until it hears otherwise. This code is the guest here. */
renew_screen:
    push %rsi
    push %rdi
    push %r12
    sub $0x30, %rsp
    cmpq $0, screen_is(%rip)                    /* the hypervisor shows nothing there */
    je 9f
    mov screen_gop(%rip), %r12
    movq $0, screen_state(%rip)
    mov screen_was(%rip), %esi
    cmp screen_mode(%rip), %esi
    jne 3f
    xor %esi, %esi                              /* or the first other one that is there */
1:  mov 0x18(%r12), %rax
    test %rax, %rax
    jz 9f
    cmp (%rax), %esi
    jae 4f
    cmp screen_mode(%rip), %esi
    je 2f
    mov %r12, %rcx                              /* gop->QueryMode(gop, mode, &size, &info) */
    mov %esi, %edx
    lea 0x20(%rsp), %r8
    lea 0x28(%rsp), %r9
    call *0x00(%r12)
    test %rax, %rax
    jnz 2f
    mov 0x60(%rbx), %rax                        /* BootServices->FreePool(info) */
    mov 0x28(%rsp), %rcx
    call *0x48(%rax)
    jmp 3f
2:  inc %esi
    jmp 1b
3:  mov %esi, %edx
    call set_mode                               /* whatever comes of it */
4:  mov screen_mode(%rip), %edx
    call set_mode
    test %eax, %eax
    jz 9f
    cld
    lea screen_now(%rip), %rsi
    lea screen_is(%rip), %rdi
    mov $4, %ecx
    repe cmpsq
    jne 9f
    mov $1, %eax
    mov screen_mode(%rip), %edx
    cmp screen_was(%rip), %edx
    je 5f
    mov $3, %eax
5:  mov %rax, screen_state(%rip)
9:  add $0x30, %rsp
    pop %r12
    pop %rdi
    pop %rsi
    ret

/* old_mode: the screen in the firmware's own mode again, if it is in another now, whether by
 * choose_mode or because renew_screen failed: what runs next, the firmware's text or a boot loader
 * that was there before, still draws for that one. */
old_mode:
    sub $0x28, %rsp
    mov screen_gop(%rip), %rcx
    test %rcx, %rcx
    jz 1f
    mov 0x18(%rcx), %rax                        /* gop->Mode */
    test %rax, %rax
    jz 1f
    mov screen_was(%rip), %edx
    cmp 0x04(%rax), %edx                        /* Mode->Mode: the mode that it is in */
    je 1f
    call *0x08(%rcx)                            /* gop->SetMode(gop, mode) */
1:  add $0x28, %rsp
    ret

    .balign 8
screen_gop:                                     /* the EFI_GRAPHICS_OUTPUT_PROTOCOL in use, or 0 */
    .quad 0
screen_is:                                      /* the screen as the hypervisor was told of it, */
    .quad 0, 0, 0, 0
screen_now:                                     /* and as set_mode left it */
    .quad 0, 0, 0, 0
screen_state:                                   /* for the hypervisor, with each key: 0 if the */
    .quad 1                                     /* screen is not as it was told; 1 if it is, or 3 */
                                                /* if it is and old_mode will set another mode */
screen_was:                                     /* the firmware's mode, */
    .long 0
screen_mode:                                    /* and the shell's */
    .long 0
edid_active_guid:                               /* EFI_EDID_ACTIVE_PROTOCOL_GUID */
    .long 0xbd8c1056
    .word 0x9f36, 0x44ec
    .byte 0x92, 0xa8, 0xa6, 0x33, 0x7f, 0x81, 0x79, 0x86
edid_discovered_guid:                           /* EFI_EDID_DISCOVERED_PROTOCOL_GUID */
    .long 0x1c0c34f6
    .word 0xd380, 0x41fa
    .byte 0xa0, 0x49, 0x8a, 0xd0, 0x6c, 0x1a, 0x66, 0xaa

/* load_files: reads Linux and its initial file system, EFI/ratvisor/vmlinuz and
 * EFI/ratvisor/initrd, to files_at, and leaves where they are and how long in rv_files: from the
 * disk that this program came from, or, since a boot loader may name another as that (GRUB names
 * its root), from the first of the firmware's file systems that has them. A file that is not
 * there has no size. rbx is the system table. */
load_files:
    push %rdi
    sub $0x20, %rsp
    lea text_files(%rip), %rcx
    call print
    lea load_from(%rip), %rdi
    call each_disk
    add $0x20, %rsp
    pop %rdi
    ret
#endif

/* each_disk(routine in rdi): calls the routine with a device in rcx, the disk that this program came
 * from and then each of the firmware's file systems, until it returns 1 in eax. It keeps the registers that
 * a call of the firmware does. rbx is the system table. */
each_disk:
    push %rsi
    push %rdi
    push %r14
    sub $0x40, %rsp
    movq $0, 0x28(%rsp)
    movq $0, 0x38(%rsp)
    mov 0x60(%rbx), %rax                        /* HandleProtocol(image, &loaded image, &) */
    mov image_handle(%rip), %rcx
    lea loaded_image_guid(%rip), %rdx
    lea 0x28(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 1f
    mov 0x28(%rsp), %rcx                        /* its device */
    mov 0x18(%rcx), %rcx
    call *%rdi
    test %eax, %eax
    jnz 3f
    /* LocateHandleBuffer(ByProtocol, &file system, NULL, &count, &handles) */
1:  movq $0, 0x30(%rsp)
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
    call *%rdi
    test %eax, %eax
    jz 2b
3:  mov 0x38(%rsp), %rcx                        /* BootServices->FreePool(handles) */
    test %rcx, %rcx
    jz 4f
    mov 0x60(%rbx), %rax
    call *0x48(%rax)
4:  add $0x40, %rsp
    pop %r14
    pop %rdi
    pop %rsi
    ret

/* load_microcode: reads EFI/ratvisor/microcode.bin, if there is such a file, into memory of its own, and
 * tells the hypervisor where it is and how many bytes it has (rv_ucode), just as many as were read;
 * free_microcode gives that memory back. What is in the file only the hypervisor looks at. Both keep every register but rax, rcx, rdx and
 * r8 to r11. rbx is the system table. */
load_microcode:
    push %rdi
    sub $0x20, %rsp
    lea microcode_from(%rip), %rdi
    call each_disk
    add $0x20, %rsp
    pop %rdi
    ret

/* microcode_from(device in rcx): the same from one disk. eax is 1 if the file is there, read or not, and if the
 * disk cannot say whether it is: then no other disk's is taken in its place. */
microcode_from:
    push %rsi
    push %rdi
    sub $0x48, %rsp
    mov 0x60(%rbx), %rax                        /* HandleProtocol(device, &file system, &) */
    lea file_system_guid(%rip), %rdx
    lea 0x28(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 8f
    mov 0x28(%rsp), %rcx                        /* OpenVolume(it, &root) */
    lea 0x30(%rsp), %rdx
    call *0x08(%rcx)
    test %rax, %rax
    jnz 8f
    mov 0x30(%rsp), %rcx                        /* root->Open(root, &file, name, read, 0) */
    lea 0x28(%rsp), %rdx
    lea name_microcode(%rip), %r8
    mov $1, %r9d
    movq $0, 0x20(%rsp)
    call *0x08(%rcx)
    mov %rax, %rsi
    mov 0x30(%rsp), %rcx                        /* root->Close(root) */
    call *0x10(%rcx)
    movabs $0x800000000000000e, %rax            /* EFI_NOT_FOUND */
    cmp %rax, %rsi
    je 8f
    test %rsi, %rsi
    jz 5f
    lea text_no_open(%rip), %rcx
    call print
    mov $1, %eax
    jmp 9f
5:  mov 0x28(%rsp), %rsi                        /* the file, */
    mov %rsi, %rcx                              /* whose size is where its end is: */
    mov $-1, %rdx                               /* file->SetPosition(file, end) */
    call *0x38(%rsi)
    test %rax, %rax
    jnz 7f
    mov %rsi, %rcx                              /* file->GetPosition(file, &size) */
    lea 0x38(%rsp), %rdx
    call *0x30(%rsi)
    test %rax, %rax
    jnz 7f
    mov %rsi, %rcx
    xor %edx, %edx
    call *0x38(%rsi)
    test %rax, %rax
    jnz 7f
    mov 0x38(%rsp), %rdi
    test %rdi, %rdi
    jz 7f
    cmp $UCODE_MOST, %rdi
    ja 7f
    mov 0x60(%rbx), %rax                        /* AllocatePages(any, EfiLoaderData, pages, &at) */
    xor %ecx, %ecx
    mov $2, %edx
    lea 0xfff(%rdi), %r8
    shr $12, %r8
    lea 0x30(%rsp), %r9
    call *0x28(%rax)
    test %rax, %rax
    jnz 7f
    mov 0x30(%rsp), %rax
    mov %rax, microcode_at(%rip)
    lea 0xfff(%rdi), %rcx
    shr $12, %rcx
    mov %rcx, microcode_pages(%rip)
    mov %rsi, %rcx                              /* file->Read(file, &size, at) */
    lea 0x38(%rsp), %rdx
    mov %rax, %r8
    call *0x20(%rsi)
    test %rax, %rax
    jnz 7f
    cmp 0x38(%rsp), %rdi
    jne 7f
    movabs $IMAGE_RV_UCODE, %rdx
    mov microcode_at(%rip), %rax
    mov %rax, 0(%rdx)
    mov %rdi, 8(%rdx)
    jmp 6f
7:  lea text_microcode(%rip), %rcx              /* it is there, and no use */
    call print
6:  mov %rsi, %rcx                              /* file->Close(file) */
    call *0x10(%rsi)
    mov $1, %eax
    jmp 9f
8:  xor %eax, %eax
9:  add $0x48, %rsp
    pop %rdi
    pop %rsi
    ret

free_microcode:
    sub $0x28, %rsp
    mov microcode_at(%rip), %rcx                /* BootServices->FreePages(at, pages) */
    mov microcode_pages(%rip), %rdx
    test %rdx, %rdx
    jz 1f
    movq $0, microcode_pages(%rip)
    mov 0x60(%rbx), %rax
    call *0x30(%rax)
1:  add $0x28, %rsp
    ret

    .balign 8
microcode_at:
    .quad 0
microcode_pages:
    .quad 0
name_microcode:
    .string16 "\\EFI\\ratvisor\\microcode.bin"
text_microcode:
    .asciz "ratvisor: microcode.bin is there, but it is empty, too large, or cannot be read\r\n"
text_no_open:
    .asciz "ratvisor: whether there is a microcode.bin cannot be found out: the disk gave an error\r\n"

#ifdef RV_SHELL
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
3:  lea name_initrd(%rip), %rdx
    test %rsi, %rsi
    mov $16, %esi
    jz 5f
    lea name_initrd_disk(%rip), %rdx            /* the third is after the clock */
    incb third(%rip)
    mov $64, %esi
    cmpb $2, third(%rip)
    jb 5f
    ja 4f
    lea name_uefi(%rip), %rdx                   /* and the fourth at the end (rv_uefi) */
    mov $2352, %esi
5:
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

/* find_disks: takes 4.7 MiB after the files for the buffers (`rv_nvme`), and 4 MiB for the consoles,
 * looks at every device that the firmware reads blocks from, and tells ratvisor the size of those that are virtual machines' disks. No
 * other device is ever read or written for a machine. rbx is the system table. */
find_disks:
    push %rsi
    push %rdi
    push %r14
    sub $0x40, %rsp
    cmpq $0x9ec000, files_room(%rip)
    jb 9f
    mov files_at(%rip), %rax
    add $0xfff, %rax
    and $~0xfff, %rax
    mov %rax, buffer(%rip)
    movabs $IMAGE_RV_FILES, %rdx
    mov %rax, 80(%rdx)
    /* The firmware may have given only the disk that it booted a driver: ConnectController(handle,
     * NULL, NULL, TRUE) for each of LocateHandleBuffer(AllHandles, NULL, NULL, &count, &handles). */
    movq $0, 0x30(%rsp)
    movq $0, 0x38(%rsp)
    mov 0x60(%rbx), %rax
    xor %ecx, %ecx
    xor %edx, %edx
    xor %r8d, %r8d
    lea 0x30(%rsp), %r9
    lea 0x38(%rsp), %r10
    mov %r10, 0x20(%rsp)
    call *0x138(%rax)
    test %rax, %rax
    jnz 9f
    xor %r14d, %r14d
1:  cmp 0x30(%rsp), %r14
    jae 2f
    mov 0x38(%rsp), %rax
    mov (%rax,%r14,8), %rcx
    inc %r14
    xor %edx, %edx
    xor %r8d, %r8d
    mov $1, %r9d
    mov 0x60(%rbx), %rax
    call *0x108(%rax)
    jmp 1b
2:  call note_disks
9:  add $0x40, %rsp
    pop %r14
    pop %rdi
    pop %rsi
    ret

/* note_disks: notes which of the firmware's partitions are machines' disks, and which is the volumes' area. */
note_disks:
    push %rsi
    push %rdi
    push %r14
    sub $0x40, %rsp
    movq $0, area_path(%rip)
    movq $0, 0x30(%rsp)                         /* LocateHandleBuffer(ByProtocol, &block I/O, */
    movq $0, 0x38(%rsp)                         /* NULL, &count, &handles) */
    mov 0x60(%rbx), %rax
    mov $2, %ecx
    lea block_io_guid(%rip), %rdx
    xor %r8d, %r8d
    lea 0x30(%rsp), %r9
    lea 0x38(%rsp), %r10
    mov %r10, 0x20(%rsp)
    call *0x138(%rax)
    test %rax, %rax
    jnz 9f
    xor %r14d, %r14d
1:  cmp 0x30(%rsp), %r14
    jae 8f
    mov 0x38(%rsp), %rax                        /* HandleProtocol(handle, &device path, &) */
    mov (%rax,%r14,8), %rsi
    inc %r14
    mov 0x60(%rbx), %rax
    mov %rsi, %rcx
    lea device_path_guid(%rip), %rdx
    lea 0x28(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 1b
    mov 0x28(%rsp), %rdx
    mov %rdx, nvme_path(%rip)
    movl $0, nvme_space(%rip)
    movl $0, on_usb(%rip)
2:  movzwl (%rdx), %eax                         /* its nodes: type, subtype, and length */
    cmp $0x7f, %al                              /* the end */
    je 1b
    movzwl 2(%rdx), %ecx
    cmp $4, %ecx
    jb 1b
    cmp $0x0104, %eax                           /* a partition */
    je 3f
    cmp $0x1703, %eax                           /* an NVMe drive's namespace */
    jne 4f
    mov 4(%rdx), %r8d
    mov %r8d, nvme_space(%rip)
4:  cmp $0x0503, %eax                           /* a USB device */
    jne 4f
    movl $1, on_usb(%rip)
4:  add %rcx, %rdx
    jmp 2b
3:  cmp $42, %ecx
    jb 1b
    cmpb $0x7f, (%rdx,%rcx)                     /* the last node: the firmware finds partitions */
    jne 1b                                      /* within the machine's disk as well */
    cmpb $2, 41(%rdx)                           /* that has a GUID */
    jne 1b
    mov 24(%rdx), %rax
    cmp disk_guid(%rip), %rax
    jne 1b
    mov 32(%rdx), %rax
    movabs $0x00ffffffffffffff, %rcx
    and %rcx, %rax
    mov disk_guid+8(%rip), %r8
    and %rcx, %r8
    cmp %r8, %rax
    jne 1b
    movzbl 39(%rdx), %edi                       /* N */
    mov 8(%rdx), %rax                           /* its first sector */
    mov %rax, nvme_start(%rip)
    cmp $64, %edi                               /* 64 is the volumes' area */
    ja 1b
    mov 0x60(%rbx), %rax                        /* HandleProtocol(handle, &block I/O, &) */
    mov %rsi, %rcx
    lea block_io_guid(%rip), %rdx
    lea 0x28(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 1b
    mov 0x28(%rsp), %rcx
    mov 0x08(%rcx), %rdx                        /* its medium: there, not read-only, and with */
    cmpb $0, 5(%rdx)                            /* sectors of 512 bytes */
    je 1b
    cmpb $0, 7(%rdx)
    jne 1b
    cmpl $512, 12(%rdx)
    jne 1b
    mov 24(%rdx), %rax                          /* the last block */
    inc %rax
    cmp $64, %edi
    je 5f
    lea disks(%rip), %rdx
    mov %rcx, (%rdx,%rdi,8)
    cmpl $0, usb_tried(%rip)                    /* once ratvisor runs, only its own notes */
    jne 1b
    movabs $IMAGE_RV_FILES, %rdx
    mov %rax, 88(%rdx,%rdi,8)
    cmpl $0, on_usb(%rip)
    je 4f
    call note_usb
    jmp 1b
4:  cmpl $0, nvme_space(%rip)
    je 1b
    call note_nvme
    jmp 1b
5:  cmpl $0, usb_tried(%rip)                    /* the area: the first on an NVMe drive, */
    jne 1b
    cmpl $0, on_usb(%rip)
    jne 6f
    cmpl $0, nvme_space(%rip)
    je 1b
    movabs $IMAGE_RV_FILES, %rdx
    cmpq $0, 2296(%rdx)
    jne 1b
    mov %rax, 2296(%rdx)
    call note_nvme
    jmp 1b
6:  cmpq $0, area_path(%rip)                    /* or without one, the first on a USB disk, so that */
    jne 1b                                      /* a stick that is plugged in takes no drive's place */
    mov %rax, area_long(%rip)
    mov nvme_start(%rip), %rax
    mov %rax, area_start(%rip)
    mov nvme_path(%rip), %rax
    mov %rax, area_path(%rip)
    jmp 1b
8:  mov area_path(%rip), %rax
    test %rax, %rax
    jz 9f
    movabs $IMAGE_RV_FILES, %rdx
    cmpq $0, 2296(%rdx)
    jne 9f
    mov %rax, nvme_path(%rip)
    mov area_start(%rip), %rax
    mov %rax, nvme_start(%rip)
    mov $64, %edi
    call note_usb
9:  add $0x40, %rsp
    pop %r14
    pop %rdi
    pop %rsi
    ret

/* note_usb: machine edi's disk, or for 64 the volumes' area, is on USB, by the path at nvme_path, from nvme_start on. The first
 * controller with such a disk becomes ratvisor's (rv_usb), if it is an xHCI whose registers are below
 * 512 GiB, with its other disks. */
note_usb:
    push %rsi
    sub $0x40, %rsp
    cmpl $0, usb_tried(%rip)
    jne 9f
    mov 0x60(%rbx), %rax                        /* LocateDevicePath(&PCI I/O, &path, &handle) */
    lea pci_io_guid(%rip), %rcx
    lea nvme_path(%rip), %rdx
    lea 0x30(%rsp), %r8
    call *0xb8(%rax)
    test %rax, %rax
    jnz 9f
    mov 0x30(%rsp), %rsi
    mov usb_handle(%rip), %rax
    cmp %rsi, %rax
    je 5f
    test %rax, %rax
    jnz 9f
    mov 0x60(%rbx), %rax                        /* HandleProtocol(handle, &PCI I/O, &) */
    mov %rsi, %rcx
    lea pci_io_guid(%rip), %rdx
    lea 0x38(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 9f
    push %rdi
    push %rsi
    mov 0x48(%rsp), %rdi
    mov $8, %r8d                                /* its class */
    call card_read
    shr $8, %eax
    xor %esi, %esi
    cmp $0x0c0330, %eax
    jne 3f
    mov $0x14, %r8d                             /* where its registers are */
    call card_read
    mov %eax, %esi
    shl $32, %rsi
    mov $0x10, %r8d
    call card_read
    mov %eax, %ecx
    and $7, %ecx
    cmp $4, %ecx                                /* memory, with an address of 64 bits */
    je 2f
    xor %esi, %esi
    test %ecx, %ecx
    jnz 3f
2:  and $~0xf, %eax
    or %rax, %rsi
3:  mov %rsi, %rax
    pop %rsi
    pop %rdi
    test %rax, %rax
    jz 9f
    test $0xfff, %eax
    jnz 9f
    mov %eax, %ecx                              /* 64 KiB in one page of 2 MiB */
    and $0x1fffff, %ecx
    cmp $0x1f0000, %ecx
    ja 9f
    mov %rax, %rcx
    shr $39, %rcx
    jnz 9f
    mov %rsi, usb_handle(%rip)
    movabs $IMAGE_RV_FILES, %rdx
    mov %rax, 712(%rdx)
5:  movabs $IMAGE_RV_FILES, %rdx
    mov nvme_start(%rip), %rax
    cmp $64, %edi
    je 6f
    mov %rax, 720(%rdx,%rdi,8)
    movq $5, 1232(%rdx,%rdi,8)
    bts %rdi, usb_disks(%rip)
    jmp 9f
6:  mov %rax, 2304(%rdx)                        /* the volumes' area (rv_area) */
    call usb_ports
    mov %rax, 2328(%rdx)
    movq $5, 2312(%rdx)
    movq $0, 2320(%rdx)
    mov area_long(%rip), %rax
    mov %rax, 2296(%rdx)
9:  add $0x40, %rsp
    pop %rsi
    ret

/* usb_ports: by which of the controller's ports the device at nvme_path is, whose first nodes after the controller are for
 * USB: that port, counted from 1, and in the bytes after it that of each hub on the way; or 0 if this cannot tell. Uses %rcx
 * and %r8 to %r10. */
usb_ports:
    mov nvme_path(%rip), %r8
    xor %eax, %eax
    xor %ecx, %ecx
1:  cmpw $0x0503, (%r8)                         /* USB: its parent's port, from 0, and the interface */
    jne 2f
    cmp $48, %ecx                               /* at most five hubs */
    ja 8f
    movzbl 4(%r8), %r9d
    inc %r9d
    cmp $255, %r9d
    ja 8f
    shl %cl, %r9
    or %r9, %rax
    add $8, %ecx
    movzwl 2(%r8), %r10d
    cmp $6, %r10d
    jb 8f
    add %r10, %r8
    jmp 1b
2:  cmpw $0x1103, (%r8)                         /* a unit of the device: only the first is ratvisor's */
    jne 3f
    cmpb $0, 4(%r8)
    jne 8f
    movzwl 2(%r8), %r10d
    add %r10, %r8
3:  cmpw $0x0104, (%r8)                         /* and then the partition */
    jne 8f
    ret
8:  xor %eax, %eax
    ret

/* not_usb: no machine's disk is on ratvisor's USB controller, and neither is the volumes' area. Before ratvisor runs. */
not_usb:
    movabs $IMAGE_RV_FILES, %rdx
    movq $0, 712(%rdx)
    cmpq $5, 2312(%rdx)
    jne 3f
    movq $0, 2296(%rdx)
    movq $0, 2312(%rdx)
3:
    xor %ecx, %ecx
1:  cmpq $5, 1232(%rdx,%rcx,8)
    jne 2f
    movq $0, 1232(%rdx,%rcx,8)
2:  inc %ecx
    cmp $64, %ecx
    jb 1b
    movl $1, usb_tried(%rip)
    ret

/* usb_back: gives the firmware the USB controller back, since ratvisor cannot use it, and looks for
 * the machines' disks there again, for up to ten seconds. */
usb_back:
    push %rsi
    push %rdi
    push %r12
    sub $0x20, %rsp
    lea disks(%rip), %rdi
    mov usb_disks(%rip), %r12                   /* the machines whose disks are there */
    movl $1, usb_tried(%rip)
    xor %ecx, %ecx
1:  bt %rcx, %r12
    jnc 2f
    movq $0, (%rdi,%rcx,8)
2:  inc %ecx
    cmp $64, %ecx
    jb 1b
    mov $20, %esi
3:  mov usb_handle(%rip), %rcx
    call connect
    mov 0x60(%rbx), %rax
    mov $500000, %ecx
    call *0xf8(%rax)
    call note_disks
    xor %ecx, %ecx
4:  bt %rcx, %r12
    jnc 5f
    cmpq $0, (%rdi,%rcx,8)
    je 6f
5:  inc %ecx
    cmp $64, %ecx
    jb 4b
    jmp 7f
6:  dec %esi
    jnz 3b
7:  movq $0, usb_handle(%rip)
    add $0x20, %rsp
    pop %r12
    pop %rdi
    pop %rsi
    ret

/* start_loader: once the firmware has had a drive's controller back, what it knew of the disks before
 * is no longer so, and nor is what the boot loader knows that started this program. Starts another
 * in its place, \EFI\ratvisor\boot\grubx64.efi of the first file system that has it, waiting
 * ten seconds for one. It returns if there is none. */
start_loader:
    push %rsi
    push %rdi
    push %r12
    push %r13
    push %r14
    sub $0x40, %rsp
    cmpl $0, disks_taken(%rip)
    je 9f
    mov $20, %r13d
1:  movq $0, 0x30(%rsp)                         /* ConnectController for all handles, as above */
    movq $0, 0x38(%rsp)
    mov 0x60(%rbx), %rax
    xor %ecx, %ecx
    xor %edx, %edx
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
    call connect
    jmp 2b
3:  movq $0, 0x30(%rsp)                         /* LocateHandleBuffer(ByProtocol, &file system, */
    movq $0, 0x38(%rsp)                         /* NULL, &count, &handles) */
    mov 0x60(%rbx), %rax
    mov $2, %ecx
    lea file_system_guid(%rip), %rdx
    xor %r8d, %r8d
    lea 0x30(%rsp), %r9
    lea 0x38(%rsp), %r10
    mov %r10, 0x20(%rsp)
    call *0x138(%rax)
    test %rax, %rax
    jnz 8f
    xor %r14d, %r14d
4:  cmp 0x30(%rsp), %r14
    jae 8f
    mov 0x38(%rsp), %rax                        /* HandleProtocol(handle, &device path, &) */
    mov (%rax,%r14,8), %rcx
    inc %r14
    mov 0x60(%rbx), %rax
    lea device_path_guid(%rip), %rdx
    movq $0, 0x28(%rsp)
    lea 0x28(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 4b
    mov 0x28(%rsp), %rsi                        /* its path, and the file's after it */
    test %rsi, %rsi
    jz 4b
    lea loader_path(%rip), %rdi
    mov $896, %edx
5:  cmpb $0x7f, (%rsi)
    je 6f
    movzwl 2(%rsi), %ecx
    cmp $4, %ecx
    jb 4b
    sub %ecx, %edx
    jb 4b
    cld
    rep movsb
    jmp 5b
6:  lea loader_file(%rip), %rsi
    mov $(loader_file_end - loader_file), %ecx
    cld
    rep movsb
    mov 0x60(%rbx), %rax                        /* LoadImage(FALSE, image, &path, NULL, 0, &it) */
    xor %ecx, %ecx
    mov image_handle(%rip), %rdx
    lea loader_path(%rip), %r8
    xor %r9d, %r9d
    movq $0, 0x20(%rsp)
    lea loader_handle(%rip), %r10
    mov %r10, 0x28(%rsp)
    call *0xc8(%rax)
    test %rax, %rax
    jnz 4b
7:  mov 0x60(%rbx), %rax                        /* StartImage(it, NULL, NULL) */
    mov loader_handle(%rip), %rcx
    xor %edx, %edx
    xor %r8d, %r8d
    call *0xd0(%rax)
    mov 0x58(%rbx), %rax                        /* it came back: ResetSystem(cold, 0, 0, NULL) */
    xor %ecx, %ecx
    xor %edx, %edx
    xor %r8d, %r8d
    xor %r9d, %r9d
    call *0x68(%rax)
8:  mov 0x60(%rbx), %rax
    mov $500000, %ecx
    call *0xf8(%rax)
    dec %r13d
    jnz 1b
9:  add $0x40, %rsp
    pop %r14
    pop %r13
    pop %r12
    pop %rdi
    pop %rsi
    ret

/* note_nvme: machine edi's disk is in the namespace nvme_space of an NVMe drive, by the path at
 * nvme_path, from nvme_start on. Puts the drive among the four of rv_nvme if ratvisor can use it:
 * with registers at 4 KiB pages below 512 GiB, queues of 64 entries, pages of 4 KiB and doorbells at
 * most 1 KiB apart. Otherwise the firmware's driver goes on serving the disk. */
note_nvme:
    push %rsi
    push %r12
    push %r13
    sub $0x40, %rsp
    mov 0x60(%rbx), %rax                        /* LocateDevicePath(&PCI I/O, &path, &handle) */
    lea pci_io_guid(%rip), %rcx
    lea nvme_path(%rip), %rdx
    lea 0x30(%rsp), %r8
    call *0xb8(%rax)
    test %rax, %rax
    jnz 9f
    mov 0x30(%rsp), %rsi
    lea nvme_handles(%rip), %r13                /* there already? */
    xor %r12d, %r12d
1:  mov (%r13,%r12,8), %rax
    cmp %rsi, %rax
    je 5f
    test %rax, %rax
    jz 2f
    inc %r12d
    cmp $4, %r12d
    jb 1b
    jmp 9f
2:  mov 0x60(%rbx), %rax                        /* HandleProtocol(handle, &PCI I/O, &) */
    mov %rsi, %rcx
    lea pci_io_guid(%rip), %rdx
    lea 0x38(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 9f
    mov 0x38(%rsp), %rcx                        /* Pci.Read(this, 32 bits, 0x10, 2, &) */
    mov $2, %edx
    mov $0x10, %r8d
    mov $2, %r9d
    lea 0x28(%rsp), %rax
    mov %rax, 0x20(%rsp)
    mov 0x38(%rsp), %rax
    call *0x30(%rax)
    test %rax, %rax
    jnz 9f
    mov 0x28(%rsp), %rax
    mov %eax, %ecx
    and $7, %ecx
    cmp $4, %ecx                                /* memory, with an address of 64 bits */
    je 3f
    test %ecx, %ecx
    jnz 9f
    mov %eax, %eax
3:  and $~0xf, %rax
    jz 9f
    test $0xfff, %eax
    jnz 9f
    mov %rax, %rdx
    shr $39, %rdx
    jnz 9f
    mov (%rax), %rdx                            /* what it can do */
    movzwl %dx, %ecx
    cmp $63, %ecx
    jb 9f
    bt $37, %rdx
    jnc 9f
    mov %rdx, %rcx
    shr $48, %rcx
    test $0xf, %cl
    jnz 9f
    mov %rdx, %rcx
    shr $32, %rcx
    and $0xf, %ecx
    cmp $8, %ecx
    ja 9f
    mov %rsi, (%r13,%r12,8)
    movabs $IMAGE_RV_FILES, %rdx
    mov %rax, 672(%rdx,%r12,8)
5:  movabs $IMAGE_RV_FILES, %rdx
    cmp $64, %edi
    je 6f
    mov nvme_start(%rip), %rax
    mov %rax, 720(%rdx,%rdi,8)
    lea 1(%r12), %eax
    mov %rax, 1232(%rdx,%rdi,8)
    mov nvme_space(%rip), %eax
    mov %rax, 1744(%rdx,%rdi,8)
    jmp 9f
6:  mov nvme_start(%rip), %rax                  /* the volumes' area (rv_area) */
    mov %rax, 2304(%rdx)
    lea 1(%r12), %eax
    mov %rax, 2312(%rdx)
    mov nvme_space(%rip), %eax
    mov %rax, 2320(%rdx)
9:  add $0x40, %rsp
    pop %r13
    pop %r12
    pop %rsi
    ret

/* take_nvme: takes from the firmware each drive, the network card and the USB controller, whose registers the hypervisor has mapped, with
 * DisconnectController(handle, NULL, NULL), and lets it reach memory again. One that the firmware
 * keeps is left to it. */
take_nvme:
    push %rsi
    push %rdi
    push %r12
    sub $0x40, %rsp
    xor %esi, %esi
    lea nvme_handles(%rip), %r12
1:  mov (%r12,%rsi,8), %rdi
    test %rdi, %rdi
    jz 4f
    movabs $IMAGE_RV_FILES, %rdx
    cmpq $0, 672(%rdx,%rsi,8)
    jne 6f
    cmp $5, %esi
    jne 3f
    call not_usb
    jmp 3f
6:
    mov 0x60(%rbx), %rax
    mov %rdi, %rcx
    xor %edx, %edx
    xor %r8d, %r8d
    call *0x110(%rax)
    test %rax, %rax
    jnz 2f
    mov 0x60(%rbx), %rax                        /* HandleProtocol(handle, &PCI I/O, &) */
    mov %rdi, %rcx
    lea pci_io_guid(%rip), %rdx
    lea 0x38(%rsp), %r8
    call *0x98(%rax)
    test %rax, %rax
    jnz 2f
    mov 0x38(%rsp), %rcx                        /* Pci.Read(this, 16 bits, 4, 1, &command) */
    mov $1, %edx
    mov $4, %r8d
    mov $1, %r9d
    lea 0x30(%rsp), %rax
    mov %rax, 0x20(%rsp)
    mov 0x38(%rsp), %rax
    call *0x30(%rax)
    orw $0x406, 0x30(%rsp)                      /* memory, bus master, and no interrupts */
    mov 0x38(%rsp), %rcx                        /* Pci.Write, the same */
    mov $1, %edx
    mov $4, %r8d
    mov $1, %r9d
    lea 0x30(%rsp), %rax
    mov %rax, 0x20(%rsp)
    mov 0x38(%rsp), %rax
    call *0x38(%rax)
    cmp $4, %esi
    je 4f
    movl $1, disks_taken(%rip)
    jmp 4f
2:  mov %rdi, %rcx
    call connect
    movabs $IMAGE_RV_FILES, %rdx
    movq $0, 672(%rdx,%rsi,8)
    cmp $5, %esi                                /* the USB controller */
    jne 5f
    call not_usb
5:  cmp $4, %esi                                /* the network card */
    jne 3f
    movq $0, 600(%rdx)
3:  movq $0, (%r12,%rsi,8)                      /* not ratvisor's */
4:  inc %esi
    cmp $6, %esi
    jb 1b
    add $0x40, %rsp
    pop %r12
    pop %rdi
    pop %rsi
    ret

/* give_nvme: gives the firmware back the drives that take_nvme took. */
give_nvme:
    push %rsi
    push %r12
    sub $0x28, %rsp
    xor %esi, %esi
    lea nvme_handles(%rip), %r12
1:  mov (%r12,%rsi,8), %rcx
    movq $0, (%r12,%rsi,8)
    test %rcx, %rcx
    jz 2f
    call connect
2:  inc %esi
    cmp $6, %esi
    jb 1b
    add $0x28, %rsp
    pop %r12
    pop %rsi
    ret

/* connect(handle in rcx): ConnectController(handle, NULL, NULL, TRUE). */
connect:
    sub $0x28, %rsp
    xor %edx, %edx
    xor %r8d, %r8d
    mov $1, %r9d
    mov 0x60(%rbx), %rax
    call *0x108(%rax)
    add $0x28, %rsp
    ret

    .balign 8
nvme_handles:                                   /* the drives, as the firmware knows them */
    .quad 0, 0, 0, 0
nic_handle:                                     /* and the network card, right after them */
    .quad 0
usb_handle:                                     /* and the USB controller */
    .quad 0
on_usb:
    .long 0
usb_tried:                                      /* the controller is the firmware's for good */
    .long 0
disks_taken:
    .long 0
    .balign 8
usb_disks:                                      /* a bit for each machine whose disk is there */
    .quad 0
area_path:                                      /* the volumes' area on a USB disk: its path, */
    .quad 0
area_start:                                     /* its first sector, */
    .quad 0
area_long:                                      /* and how many it has */
    .quad 0
loader_handle:
    .quad 0
loader_file:                                    /* a path's node for a file, and its end */
    .byte 4, 4
    .word loader_file_last - loader_file
    .word '\\', 'E', 'F', 'I', '\\', 'r', 'a', 't', 'v', 'i', 's', 'o', 'r', '\\', 'b', 'o', 'o', 't', '\\'
    .word 'g', 'r', 'u', 'b', 'x', '6', '4', '.', 'e', 'f', 'i', 0
loader_file_last:
    .byte 0x7f, 0xff, 4, 0
loader_file_end:
    .balign 8
loader_path:
    .fill 1024, 1, 0
cards:                                          /* those of a kind that ratvisor drives, at most 8 */
    .fill 16, 8, 0                              /* the handle, and where the registers are */
card_ids:                                       /* the vendor and device of each of them */
    .fill 8, 4, 0
card_kinds:                                     /* their device and vendor: I220 to I226, and 82576 */
    .long 0x15f28086, 0x15f38086, 0x15f78086, 0x15f88086, 0x31008086, 0x31018086, 0x31028086
    .long 0x55028086, 0x55038086, 0x0d9f8086, 0x125b8086, 0x125c8086, 0x125d8086, 0x125e8086
    .long 0x10c98086, 0
    .balign 8
nvme_path:
    .quad 0
nvme_start:
    .quad 0
nvme_space:
    .long 0
pci_io_guid:                                    /* 4cf5b200-68b8-4ca5-9eec-b23e3f50029a */
    .long 0x4cf5b200
    .word 0x68b8, 0x4ca5
    .byte 0x9e, 0xec, 0xb2, 0x3e, 0x3f, 0x50, 0x02, 0x9a

/* find_card: looks among the PCI devices for a network card that ratvisor drives (rv_nic), and takes
 * the first whose cable is in, waiting up to eight seconds for the link, or else none. Its registers
 * have to be at a 64 KiB boundary below 512 GiB. rbx is the system table. */
find_card:
    push %rsi
    push %rdi
    push %r12
    push %r14
    push %r15
    sub $0x40, %rsp
    cmpq $0, buffer(%rip)
    je 9f
    movq $0, 0x30(%rsp)                         /* LocateHandleBuffer(ByProtocol, &PCI I/O, */
    movq $0, 0x38(%rsp)                         /* NULL, &count, &handles) */
    mov 0x60(%rbx), %rax
    mov $2, %ecx
    lea pci_io_guid(%rip), %rdx
    xor %r8d, %r8d
    lea 0x30(%rsp), %r9
    lea 0x38(%rsp), %r10
    mov %r10, 0x20(%rsp)
    call *0x138(%rax)
    test %rax, %rax
    jnz 9f
    mov 0x38(%rsp), %r15
    xor %esi, %esi
    lea cards(%rip), %r12
    xor %r14d, %r14d                            /* how many cards */
1:  cmp 0x30(%rsp), %rsi
    jae 5f
    cmp $8, %r14d
    jae 5f
    mov (%r15,%rsi,8), %rcx                     /* HandleProtocol(handle, &PCI I/O, &) */
    inc %rsi
    lea pci_io_guid(%rip), %rdx
    lea 0x28(%rsp), %r8
    mov 0x60(%rbx), %rax
    call *0x98(%rax)
    test %rax, %rax
    jnz 1b
    mov 0x28(%rsp), %rdi
    xor %r8d, %r8d                              /* its vendor and device */
    call card_read
    lea card_kinds(%rip), %rdx
2:  mov (%rdx), %ecx
    test %ecx, %ecx
    jz 1b
    add $4, %rdx
    cmp %ecx, %eax
    jne 2b
    lea card_ids(%rip), %rcx                    /* for the one that is taken, if it is this one */
    mov %eax, (%rcx,%r14,4)
    cmp $2, %r14d                               /* for the shell to show */
    jae 2f
    mov %r14d, %ecx
    shl $4, %ecx
    movabs $(IMAGE_RV_FILES + 2264), %rdx
    mov %rax, (%rdx,%rcx)
2:  mov $0x14, %r8d                             /* where its registers are */
    call card_read
    mov %eax, %eax
    shl $32, %rax
    mov %rax, 8(%r12)
    mov $0x10, %r8d
    call card_read
    mov %eax, %ecx
    and $7, %ecx
    cmp $4, %ecx                                /* memory, with an address of 64 bits */
    je 3f
    test %ecx, %ecx
    jnz 1b
    movq $0, 8(%r12)
3:  and $~0xf, %eax
    or %rax, 8(%r12)
    mov 8(%r12), %rax
    test %rax, %rax
    jz 1b
    test $0xffff, %eax
    jnz 1b
    shr $39, %rax
    jnz 1b
    mov $4, %r8d                                /* its command register: memory on */
    call card_read
    or $2, %eax
    and $0xffff, %eax
    mov %eax, card_word(%rip)
    mov %rdi, %rcx                              /* Pci.Write(this, 16 bits, 4, 1, &) */
    mov $1, %edx
    mov $4, %r8d
    mov $1, %r9d
    lea card_word(%rip), %rax
    mov %rax, 0x20(%rsp)
    call *0x38(%rdi)
    mov 8(%r12), %rdx
    mov 0(%rdx), %eax                           /* the link may come up (SLU) */
    test $0x40, %eax
    jnz 4f
    or $0x40, %eax
    mov %eax, 0(%rdx)
4:  mov -8(%r15,%rsi,8), %rax
    mov %rax, (%r12)
    add $16, %r12
    inc %r14d
    jmp 1b
5:  test %r14d, %r14d
    jz 9f
    mov $800, %esi
card_look:
    cmp $700, %esi                              /* no link after a second: each card's transceiver */
    jne 6f                                      /* wakes and agrees on a speed again */
    lea cards(%rip), %r12
    mov %r14d, %edi
7:  mov 8(%r12), %r8
    xor %r9d, %r9d                              /* at the address 0, or 1 on the 82576 */
    call card_wake
    mov $0x200000, %r9d
    call card_wake
    add $16, %r12
    dec %edi
    jnz 7b
6:  lea cards(%rip), %r12
    mov %r14d, %edi
7:  mov 8(%r12), %rdx
    testl $2, 8(%rdx)                           /* the link is up */
    jnz 8f
    add $16, %r12
    dec %edi
    jnz 7b
    mov 0x60(%rbx), %rax
    mov $10000, %ecx
    call *0xf8(%rax)
    dec %esi
    jnz card_look
    call note_cards
    jmp 9f
8:  call note_cards
    mov 0x5404(%rdx), %eax                      /* its address, if it is valid and not 0 */
    test %eax, %eax
    jns 9f
    movzwl %ax, %eax
    shl $32, %rax
    mov 0x5400(%rdx), %ecx
    or %rcx, %rax
    jz 9f
    movabs $IMAGE_RV_FILES, %rcx
    mov %rax, 600(%rcx)
    mov %rdx, 704(%rcx)
    mov (%r12), %rax
    mov %rax, nic_handle(%rip)
    lea cards(%rip), %rax                       /* and which kind it is (hw_nic_profile) */
    sub %rax, %r12
    shr $4, %r12
    lea card_ids(%rip), %rax
    mov (%rax,%r12,4), %eax
    mov %rax, 2336(%rcx)
9:  add $0x40, %rsp
    pop %r15
    pop %r14
    pop %r12
    pop %rdi
    pop %rsi
    ret

/* note_cards: notes how many cards there are, r14, and the state of the first two. Changes rax, rcx,
 * r8 and r9. */
note_cards:
    movabs $(IMAGE_RV_FILES + 2256), %r8
    mov %r14, (%r8)
    lea cards(%rip), %rcx
    mov 8(%rcx), %r9
    mov 8(%r9), %eax
    mov %rax, 16(%r8)
    cmp $2, %r14d
    jb 1f
    mov 24(%rcx), %r9
    mov 8(%r9), %eax
    mov %rax, 32(%r8)
1:  ret

/* card_wake: has the transceiver at the address r9 (from bit 21 on) of the card whose registers are
 * at r8 leave its sleep and agree on a speed again, by its control register (MDIC). Changes rax,
 * rcx and rdx. */
card_wake:
    lea 0x08000000(%r9), %eax                   /* read register 0 */
    mov %eax, 0x20(%r8)
    call card_ready
    jc 1f
    and $0xf7ff, %eax                           /* not asleep, and agree again */
    or $0x1200, %eax
    lea 0x04000000(%rax,%r9), %eax              /* write it */
    mov %eax, 0x20(%r8)
    call card_ready
1:  ret
card_ready:                                     /* eax is MDIC; carry set if it failed */
    mov $100000, %ecx
1:  mov 0x20(%r8), %eax
    bt $28, %eax
    jc 2f
    pause
    dec %ecx
    jnz 1b
    stc
    ret
2:  bt $30, %eax
    ret

/* card_read: eax is the 4 bytes at r8 of the configuration of the device whose PCI I/O is rdi. */
card_read:
    sub $0x38, %rsp
    movl $0, card_word(%rip)
    mov %rdi, %rcx
    mov $2, %edx
    mov $1, %r9d
    lea card_word(%rip), %rax
    mov %rax, 0x20(%rsp)
    call *0x30(%rdi)
    mov card_word(%rip), %eax
    add $0x38, %rsp
    ret
    .balign 8
card_word:
    .quad 0

/* find_network: takes the first network card whose cable is in for ratvisor, from the firmware's own
 * network stack, waiting up to four seconds for the link. rbx is the system table. */
find_network:
    push %rsi
    push %rdi
    push %r12
    push %r14
    push %r15
    sub $0x40, %rsp
    cmpq $0, buffer(%rip)
    je 9f
    movq $0, 0x30(%rsp)                         /* LocateHandleBuffer(ByProtocol, &network, */
    movq $0, 0x38(%rsp)                         /* NULL, &count, &handles) */
    mov 0x60(%rbx), %rax
    mov $2, %ecx
    lea network_guid(%rip), %rdx
    xor %r8d, %r8d
    lea 0x30(%rsp), %r9
    lea 0x38(%rsp), %r10
    mov %r10, 0x20(%rsp)
    call *0x138(%rax)
    test %rax, %rax
    jnz 9f
    mov 0x30(%rsp), %r14                        /* how many */
    mov 0x38(%rsp), %r15
    xor %esi, %esi
1:  cmp %r14, %rsi                              /* each is opened and started, and its place in */
    jae 4f                                      /* the list then has the protocol, or 0 */
    mov (%r15,%rsi,8), %rcx                     /* OpenProtocol(handle, &network, &p, image, */
    movq $0, (%r15,%rsi,8)                      /* NULL, EXCLUSIVE) */
    lea network_guid(%rip), %rdx
    lea 0x38(%rsp), %r8
    mov image_handle(%rip), %r9
    movq $0, 0x20(%rsp)
    movq $0x20, 0x28(%rsp)
    mov 0x60(%rbx), %rax
    call *0x118(%rax)
    test %rax, %rax
    jnz 3f
    mov 0x38(%rsp), %rdi
    mov 0x78(%rdi), %rax                        /* its mode: 0 stopped, 1 started */
    cmpl $0, (%rax)
    jne 2f
    mov %rdi, %rcx
    call *0x08(%rdi)                            /* Start(this) */
2:  mov 0x78(%rdi), %rax
    cmpl $1, (%rax)
    jne 2f
    mov %rdi, %rcx                              /* Initialize(this, 0, 0) */
    xor %edx, %edx
    xor %r8d, %r8d
    call *0x18(%rdi)
2:  mov 0x78(%rdi), %rax
    cmpl $2, (%rax)
    jne 3f
    mov %rdi, (%r15,%rsi,8)
    mov 0x78(%rdi), %rax                        /* ReceiveFilters(this, unicast + broadcast, */
    mov 0x18(%rax), %edx                        /* and all multicast (IPv6) if it can, 0, */
    and $0x10, %edx                             /* FALSE, 0, NULL) */
    or $5, %edx
    mov %rdi, %rcx
    xor %r8d, %r8d
    xor %r9d, %r9d
    movq $0, 0x20(%rsp)
    movq $0, 0x28(%rsp)
    call *0x30(%rdi)
3:  inc %rsi
    jmp 1b
4:  mov $400, %r12d
5:  xor %esi, %esi
6:  cmp %r14, %rsi
    jae 8f
    mov (%r15,%rsi,8), %rdi
    inc %rsi
    test %rdi, %rdi
    jz 6b
    mov %rdi, %rcx                              /* GetStatus(this, &interrupts, NULL) */
    lea 0x30(%rsp), %rdx
    xor %r8d, %r8d
    call *0x58(%rdi)
    mov 0x78(%rdi), %rax
    cmpb $1, 648(%rax)                          /* an Ethernet card (IfType) */
    jne 6b
    cmpb $0, 651(%rax)                          /* says nothing of its cable, or */
    je 7f
    cmpb $0, 652(%rax)                          /* the cable is in */
    je 6b
7:  mov %rdi, network(%rip)
    mov 552(%rax), %rdx                         /* its address now, of 6 bytes */
    shl $16, %rdx
    shr $16, %rdx
    movabs $IMAGE_RV_FILES, %rax
    mov %rdx, 600(%rax)
    jmp 9f
8:  mov 0x60(%rbx), %rax
    mov $10000, %ecx
    call *0xf8(%rax)
    dec %r12d
    jnz 5b
9:  add $0x40, %rsp
    pop %r15
    pop %r14
    pop %r12
    pop %rdi
    pop %rsi
    ret

/* serve_network: sends the frame of r10 bytes that is at r11 in the buffer, if r10 is not 0, waits
 * until the card has it, and looks if one came. Keeps rax, rdx, r8 and r9, and notes the pause. */
serve_network:
    push %rax
    push %rdx
    push %r8
    push %r9
    push %rdi
    push %rsi
    sub $0x48, %rsp
    cmp $5, %eax
    je 1f
    mov $5000, %ecx
    cmp %rcx, %r9
    cmova %rcx, %r9
    mov %r9, pause(%rip)
1:  mov network(%rip), %rdi
    test %rdi, %rdi
    jz 9f
    test %r10, %r10
    jz 5f
    mov %rdi, %rcx                              /* Transmit(this, 0, length, frame, NULL, NULL, */
    xor %edx, %edx                              /* NULL) */
    mov %r10, %r8
    mov buffer(%rip), %r9
    add %r11, %r9
    movq $0, 0x20(%rsp)
    movq $0, 0x28(%rsp)
    movq $0, 0x30(%rsp)
    call *0x60(%rdi)
    test %rax, %rax
    jnz 5f
    mov $100000, %esi
4:  movq $0, 0x40(%rsp)                         /* GetStatus(this, NULL, &sent) */
    mov %rdi, %rcx
    xor %edx, %edx
    lea 0x40(%rsp), %r8
    call *0x58(%rdi)
    test %rax, %rax
    jnz 5f
    cmpq $0, 0x40(%rsp)
    jne 5f
    pause
    dec %esi
    jnz 4b
5:  movq $2038, 0x40(%rsp)                      /* Receive(this, NULL, &length, frame, NULL, */
    mov %rdi, %rcx                              /* NULL, NULL) */
    xor %edx, %edx
    lea 0x40(%rsp), %r8
    mov buffer(%rip), %r9
    add $131082, %r9
    movq $0, 0x20(%rsp)
    movq $0, 0x28(%rsp)
    movq $0, 0x30(%rsp)
    call *0x68(%rdi)
    test %rax, %rax
    jnz 9f
    mov 0x40(%rsp), %rax
    mov %rax, received(%rip)
9:  add $0x48, %rsp
    pop %rsi
    pop %rdi
    pop %r9
    pop %r8
    pop %rdx
    pop %rax
    ret

/* serve_disk: does what ratvisor asked with the answer 5: rdx has 1 to read, 2 to write or 3 to
 * flush in bits 0 to 7, and the machine from bit 8 on; r8 the first sector, and r9 how many bytes.
 * Leaves in disk_result how it went. */
serve_disk:
    sub $0x38, %rsp
    movq $2, disk_result(%rip)
    movzbl %dh, %eax
    movzbl %dl, %edx
    and $63, %eax
    lea disks(%rip), %rcx
    mov (%rcx,%rax,8), %rcx
    test %rcx, %rcx
    jz 3f
    cmp $3, %edx
    je 2f
    mov %rcx, %r10
    mov %edx, %r11d
    mov 0x08(%rcx), %rdx                        /* (this, medium's ID, sector, bytes, buffer) */
    mov (%rdx), %edx
    mov buffer(%rip), %rax
    mov %rax, 0x20(%rsp)
    cmp $2, %r11d
    je 1f
    call *0x18(%r10)                            /* ReadBlocks */
    jmp 4f
1:  call *0x20(%r10)                            /* WriteBlocks */
    jmp 4f
2:  call *0x28(%rcx)                            /* FlushBlocks(this) */
4:  test %rax, %rax
    jnz 3f
    movq $1, disk_result(%rip)
3:  add $0x38, %rsp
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
    /* RuntimeServices->GetTime(&time, NULL), and when that was by the time-stamp counter. */
    lea firmware_time(%rip), %rcx
    xor %edx, %edx
    mov 0x58(%rbx), %rax
    call *0x18(%rax)
    test %rax, %rax
    jnz 1f
    movabs $IMAGE_RV_FILES, %rcx
    mov firmware_time(%rip), %rax
    mov %rax, 40(%rcx)
    movswq firmware_time+12(%rip), %rax         /* minutes from UTC, or 0x7ff for not known */
    mov %rax, 48(%rcx)
    rdtsc
    shl $32, %rdx
    or %rdx, %rax
    mov %rax, 56(%rcx)
1:  add $0x20, %rsp
    pop %rsi
    ret

    .balign 8
firmware_time:                                  /* an EFI_TIME */
    .quad 0, 0
/* The partitions of the virtual machines' disks: machine N's is the one whose unique GUID is
 * 72617476-6973-6f72-8000-0000000000NN, N in two hexadecimal digits. For each, its EFI_BLOCK_IO_PROTOCOL. */
disks:
    .fill 64, 8, 0
disk_result:                                    /* of the last request: 1 done, 2 not */
    .quad 0
buffer:
    .quad 0
disk_guid:                                      /* but for its last byte */
    .long 0x72617476
    .word 0x6973, 0x6f72
    .byte 0x80, 0, 0, 0, 0, 0, 0
third:
    .byte 0
    .balign 8
network:                                        /* the EFI_SIMPLE_NETWORK_PROTOCOL in use, or 0 */
    .quad 0
received:                                       /* the length of the frame that came */
    .quad 0
pause:
    .quad 5000
network_guid:                                   /* a19832b9-ac25-11d3-9a2d-0090273fc14d */
    .long 0xa19832b9
    .word 0xac25, 0x11d3
    .byte 0x9a, 0x2d, 0x00, 0x90, 0x27, 0x3f, 0xc1, 0x4d
    .balign 8
block_io_guid:                                  /* 964e5b21-6459-11d2-8e39-00a0c969723b */
    .long 0x964e5b21
    .word 0x6459, 0x11d2
    .byte 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b
device_path_guid:                               /* 09576e91-6d3f-11d2-8e39-00a0c969723b */
    .long 0x09576e91
    .word 0x6d3f, 0x11d2
    .byte 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b
pool_at:                                        /* the memory for virtual machines, all of it */
    .quad 0
pool_pages:
    .quad 0
files_at:
    .quad 0
files_room:
    .quad 0
volume:
    .quad 0
input_ex_guid:                                  /* dd9e7534-7762-4698-8c14-f58517a625aa */
    .long 0xdd9e7534
    .word 0x7762, 0x4698
    .byte 0x8c, 0x14, 0xf5, 0x85, 0x17, 0xa6, 0x25, 0xaa
text_files:
    .asciz "ratvisor: loading linux for virtual machines\r\n"
    .balign 2
name_kernel:
    .string16 "\\EFI\\ratvisor\\vmlinuz"
name_uefi:
    .string16 "\\EFI\\ratvisor\\uefi"
name_initrd_disk:
    .string16 "\\EFI\\ratvisor\\initrd-disk"
name_initrd:
    .string16 "\\EFI\\ratvisor\\initrd"
#endif
    .balign 8
dmar_at:                                        /* the DMAR table, if ratvisor has the units */
    .quad 0

/* find_dma: finds the units that translate the devices' addresses (VT-d) in the firmware's DMAR
 * table, for the hypervisor (rv_dma): at most four, with all their registers in the same 2 MiB of
 * the fourth gigabyte, and none that the firmware uses itself, since it would reach for the
 * registers again later. Otherwise it leaves rv_dma 0, and says so of the last case. rbx is the
 * system table. Keeps every register but rax, rcx, rdx and r8 to r11. */
find_dma:
    push %rsi
    push %rdi
    push %r12
    push %r13
    push %r14
    push %r15
    push %rbp
    sub $0x50, %rsp                             /* room for calls, then up to four bases at 0x28 */
    mov 0x68(%rbx), %rcx                        /* the configuration tables: a GUID and a pointer */
    mov 0x70(%rbx), %rdx
    movabs $0x11d3e4f18868e871, %r8             /* EFI_ACPI_20_TABLE_GUID */
    movabs $0x81883cc7800022bc, %r9
1:  test %rcx, %rcx
    jz 9f
    cmp %r8, 0(%rdx)
    jne 2f
    cmp %r9, 8(%rdx)
    je 3f
2:  add $24, %rdx
    dec %rcx
    jmp 1b
3:  mov 16(%rdx), %rdx                          /* the RSDP, and the XSDT that it names */
    mov 24(%rdx), %rdx
    test %rdx, %rdx
    jz 9f
    mov 4(%rdx), %ecx
    sub $36, %ecx
    jbe 9f
    shr $3, %ecx
    add $36, %rdx
4:  mov (%rdx), %rsi
    test %rsi, %rsi
    jz 5f
    cmpl $0x52414d44, (%rsi)                    /* "DMAR" */
    je 6f
5:  add $8, %rdx
    dec %ecx
    jnz 4b
    jmp 9f
6:  mov 4(%rsi), %edi
    add %rsi, %rdi                              /* its end */
    lea 48(%rsi), %rdx                          /* its first structure */
    xor %r12d, %r12d                            /* how many units */
    mov $-1, %r13                               /* the first page of registers */
    xor %r14d, %r14d                            /* the one after the last */
7:  lea 4(%rdx), %rax
    cmp %rdi, %rax
    ja 8f
    movzwl 2(%rdx), %r15d                       /* its length */
    cmp $4, %r15d
    jb 9f
    cmpw $0, (%rdx)                             /* a unit */
    jne 2f
    cmp $4, %r12
    jae 9f
    mov 8(%rdx), %r8
    mov %r8, 0x28(%rsp,%r12,8)
    inc %r12
    mov %r8, %rax
    shr $30, %rax
    cmp $3, %rax                                /* in the fourth gigabyte */
    jne 9f
    test $0xfff, %r8d
    jnz 9f
    cmpl $0, 0x1c(%r8)                          /* the firmware uses it: it translates, or has */
    jne 3f                                      /* tables, a queue, or interrupts */
    testl $0x80000000, 0x64(%r8)                /* or protects memory from devices */
    jnz 3f
    /* Its registers end after those of its translations, and those of its faults. */
    mov 0x10(%r8), %r9
    shr $8, %r9
    and $0x3ff, %r9d
    inc %r9d
    mov 0x08(%r8), %r10
    mov %r10, %r11
    shr $24, %r10
    and $0x3ff, %r10d
    shr $40, %r11
    and $0xff, %r11d
    lea 1(%r10,%r11), %r10
    cmp %r10, %r9
    cmovb %r10, %r9
    shl $4, %r9
    lea 0xfff(%r8,%r9), %r9
    shr $12, %r9
    shr $12, %r8
    cmp %r13, %r8
    cmovb %r8, %r13
    cmp %r14, %r9
    cmova %r9, %r14
2:  add %r15, %rdx
    jmp 7b
8:  test %r12, %r12
    jz 9f
    mov %r13, %rax                              /* all in the same 2 MiB */
    shr $9, %rax
    lea -1(%r14), %rcx
    shr $9, %rcx
    cmp %rax, %rcx
    jne 9f
    movabs $IMAGE_RV_FILES, %rax
    mov %r13, 616(%rax)
    mov %r14, 624(%rax)
    mov %r12, 632(%rax)
    mov 0x28(%rsp), %rcx
    mov %rcx, 640(%rax)
    mov 0x30(%rsp), %rcx
    mov %rcx, 648(%rax)
    mov 0x38(%rsp), %rcx
    mov %rcx, 656(%rax)
    mov 0x40(%rsp), %rcx
    mov %rcx, 664(%rax)
    mov %rsi, dmar_at(%rip)
    jmp 9f
3:  lea text_dma_used(%rip), %rcx
    call print
9:  add $0x50, %rsp
    pop %rbp
    pop %r15
    pop %r14
    pop %r13
    pop %r12
    pop %rdi
    pop %rsi
    ret

/* hide_dma: once the hypervisor has the units, whose registers the guest cannot reach, their table
 * gets another name, which no system looks for, and the checksum that goes with it. */
hide_dma:
    mov dmar_at(%rip), %rcx
    test %rcx, %rcx
    jz 1f
    movb $0x58, (%rcx)                          /* "XMAR" */
    subb $(0x58 - 0x44), 9(%rcx)
1:  ret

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
loaded_image_guid:                              /* 5b1b31a1-9562-11d2-8e3f-00a0c969723b */
    .long 0x5b1b31a1
    .word 0x9562, 0x11d2
    .byte 0x8e, 0x3f, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b
file_system_guid:                               /* 964e5b22-6459-11d2-8e39-00a0c969723b */
    .long 0x964e5b22
    .word 0x6459, 0x11d2
    .byte 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b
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
text_dma_used:
    .asciz "ratvisor: the firmware uses the IOMMU, so ratvisor leaves it alone\r\n"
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
