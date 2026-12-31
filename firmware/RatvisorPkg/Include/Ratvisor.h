/* What ratvisor leaves in a machine's memory for whoever starts there (`load_linux` in crates/rv_vm): Linux's boot parameters, and
   what Jailhouse says of the platform. */
#ifndef RATVISOR_H_
#define RATVISOR_H_
#define RV_BOOT_PARAMS  0x10000
#define RV_SETUP_DATA   0x11000
#define RV_COMMAND_LINE 0x20000
/* From the boot parameters to the loader's stack: kept until the system that boots takes over. */
#define RV_LOW_BASE     0x10000
#define RV_LOW_SIZE     0x60000
#define RV_E820_COUNT   (*(volatile UINT8 *)(UINTN)(RV_BOOT_PARAMS + 0x1e8))
#define RV_E820         ((RV_E820_ENTRY *)(UINTN)(RV_BOOT_PARAMS + 0x2d0))
#define RV_CPUS         (*(volatile UINT16 *)(UINTN)(RV_SETUP_DATA + 22))
#define RV_TSC_KHZ      (*(volatile UINT32 *)(UINTN)(RV_SETUP_DATA + 32))
#pragma pack(1)
typedef struct { UINT64 Base; UINT64 Size; UINT32 Type; } RV_E820_ENTRY;
#pragma pack()
#endif
