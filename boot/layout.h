/* Where ratvisor lives in physical memory. The UEFI stub reserves [RV_BASE, RV_BASE + size) with
 * the firmware, copies the hypervisor image to RV_BASE and zeroes the rest. The size depends on
 * how many logical processors there are: 2 MiB for the image, then a block of RV_CPU_BLOCK bytes
 * for each processor, rounded up to a whole number of 2 MiB pages, which is what the EPT leaves
 * out. With the shell there are RV_WORK bytes more at the end: the memory for the volumes (`Work` in
 * rv_area). The host runs with paging that maps addresses to themselves, so these are also the
 * addresses the code is linked at. */
#define RV_BASE         0x10000000
#define RV_IMAGE_MAX    0x00200000              /* code and data of the linked image, with its bss */
#define RV_CPU_BASE     (RV_BASE + RV_IMAGE_MAX)
#define RV_CPU_SHIFT    18
#define RV_CPU_BLOCK    (1 << RV_CPU_SHIFT)     /* 256 KiB a processor, aligned to its size */
#define RV_MAX_CPUS     512
#define RV_SIZE_FOR(n)  (RV_IMAGE_MAX + (((n) * RV_CPU_BLOCK + 0x1fffff) & ~0x1fffff))
#define RV_WORK         0x01200000              /* 16 MiB of counts and 160 KiB, in pages of 2 MiB */

/* A processor's block, by the offset of each part. The first ten pages are the Rattle code's
 * `Tables`: what hw_store_page writes, and the processor reads (`Rv.Tables`). */
#define RV_PAGE_VMXON       0
#define RV_PAGE_VMCS        1
#define RV_PAGE_MSR_BITMAP  2
#define RV_PAGE_EPT_PML4    3
#define RV_PAGE_EPT_PDPT    4
#define RV_PAGE_EPT_PD      5                   /* four: the first four gigabytes' */
#define RV_PAGE_EPT_PT      9                   /* the 2 MiB with the IOMMU's registers */
#define RV_PAGE_COUNT       10
#define CPU_DATA            0xa000              /* the processor's records: see hv.S */
#define CPU_NMI_STACK       0xb000              /* one page, for IST1 */
#define CPU_XSAVE           0xc000              /* the guest's vector state while the host runs */
#define RV_XSAVE_PAGES      4
#define RV_XSAVE_BYTES      (RV_XSAVE_PAGES * 4096)
#define CPU_FAULT_STACK     0x10000             /* one page, for IST2 */
#define CPU_SLOTS           0x11000             /* 16 virtual processors: a page of vector state */
#define CPU_SLOT_SIZE       0x1400              /* and 128 words for each */
#define CPU_STACK_BOTTOM    0x25000             /* the host's stack, to the end of the block */
#define CPU_STACK_LIMIT     (CPU_STACK_BOTTOM + 0x3000)  /* Rattle code stops above this; the room
                                                            below it is for foreign code and faults */
#define CPU_STACK_TOP       RV_CPU_BLOCK

/* What rv_entry returns to the stub when it returns at all. Below 0x100 the Rattle code or the
 * entry refused to start, on this processor or on another: VMX is off, and the firmware has its
 * CR0, CR4, XCR0 and vector state back. IA32_FEATURE_CONTROL stays locked if rv_main locked it,
 * and the stub keeps the memory reserved. */
#define RV_NO_VECTORS       0x10                /* the processor lacks XSAVE, AVX, AVX2, BMI1 or
                                                   BMI2, which the Rattle code uses */
#define RV_VECTORS_TOO_BIG  0x11                /* the vector state does not fit RV_XSAVE_BYTES */
#define RV_BAD_INDEX        0x12                /* the stub named no processor that it counted */
