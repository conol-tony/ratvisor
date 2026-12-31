/* What EDK2's payload asks of whoever started it, from what ratvisor leaves in a machine's memory. */
#include <Uefi/UefiBaseType.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/BlParseLib.h>
#include <Library/DebugLib.h>
#include <Library/HobLib.h>
#include <Library/IoLib.h>
#include <Library/SmmStoreParseLib.h>
#include <Ratvisor.h>

UINT64 MakeAcpi (VOID);

VOID *EFIAPI GetParameterBase (VOID) { return (VOID *)(UINTN)RV_BOOT_PARAMS; }

RETURN_STATUS EFIAPI ParseMemoryInfo (IN BL_MEM_INFO_CALLBACK MemInfoCallback, IN VOID *Params) {
  UINTN I;
  MEMORY_MAP_ENTRY Entry;
  RETURN_STATUS Status;
  for (I = 0; I < RV_E820_COUNT && I < 128; I++) {
    ZeroMem (&Entry, sizeof (Entry));
    Entry.Base = RV_E820[I].Base; Entry.Size = RV_E820[I].Size; Entry.Type = (UINT8)RV_E820[I].Type;
    Status = MemInfoCallback (&Entry, Params);
    if (RETURN_ERROR (Status) && Status != RETURN_ALREADY_STARTED) return Status;
    if (Status == RETURN_ALREADY_STARTED) return RETURN_SUCCESS;
  }
  return RETURN_SUCCESS;
}

/* Who made this computer: a table of version 3 with the firmware's entry, whose date Linux wants to be after 2000 before it believes in PCI by ports, the system's own, the chassis, which some programs ask for, and the end. */
#pragma pack(1)
STATIC struct {
  UINT8 Type0, Long0; UINT16 Handle0; UINT8 Vendor0, Version0; UINT16 Segment0; UINT8 Date0, Size0; UINT64 Can0; UINT8 More0[2], Major0, Minor0, Ec0[2]; CHAR8 Text0[sizeof ("ratvisor\0" "1\0" "12/31/2026\0")];
  UINT8 Type1, Long1; UINT16 Handle1; UINT8 Maker1, Product, Version, Serial; UINT8 Uuid[16]; UINT8 Wake, Sku, Family; CHAR8 Text1[sizeof ("ratvisor\0ratvisor VM\0")];
  UINT8 Type3, Long3; UINT16 Handle3; UINT8 Maker3, Kind, Version3, Serial3, Asset, Boot, Power, Heat, Lock; CHAR8 Text3[sizeof ("ratvisor\0")];
  UINT8 Type127, Long127; UINT16 Handle127, End;
} mSystem = {
  0, 24, 0, 1, 2, 0, 3, 0, BIT7 | BIT15, { 0, BIT3 | BIT4 }, 0, 1, { 0xff, 0xff }, "ratvisor\0" "1\0" "12/31/2026\0",
  1, 27, 1, 1, 2, 0, 0, { 0 }, 6, 0, 0, "ratvisor\0ratvisor VM\0", 3, 13, 3, 1, 1, 0, 0, 0, 3, 3, 3, 2, "ratvisor\0", 127, 4, 127, 0
};
STATIC struct { CHAR8 Anchor[5]; UINT8 Sum, Long, Major, Minor, Rev, Entry, Reserved; UINT32 Most; UINT64 Table; } mEntry = { { '_', 'S', 'M', '3', '_' }, 0, 24, 3, 0, 0, 1, 0, sizeof (mSystem), 0 };
#pragma pack()

RETURN_STATUS EFIAPI ParseSmbiosTable (OUT UNIVERSAL_PAYLOAD_SMBIOS_TABLE *SmbiosTable) {
  UNIVERSAL_PAYLOAD_SMBIOS_TABLE *Third;
  mEntry.Table = (UINTN)&mSystem; mEntry.Sum = 0; mEntry.Sum = CalculateCheckSum8 ((UINT8 *)&mEntry, sizeof (mEntry));
  SmbiosTable->SmBiosEntryPoint = (UINTN)&mEntry;
  /* The payload says this in the name of a table of version 2, where one of version 3 is not taken: it is said again in its own. */
  Third = BuildGuidHob (&gUniversalPayloadSmbios3TableGuid, sizeof (*Third));
  if (Third == NULL) return RETURN_OUT_OF_RESOURCES;
  ZeroMem (Third, sizeof (*Third));
  Third->Header.Revision = UNIVERSAL_PAYLOAD_SMBIOS_TABLE_REVISION; Third->Header.Length = sizeof (*Third); Third->SmBiosEntryPoint = (UINTN)&mEntry;
  return RETURN_SUCCESS;
}

RETURN_STATUS EFIAPI ParseAcpiTableInfo (OUT UNIVERSAL_PAYLOAD_ACPI_TABLE *AcpiTableHob) { AcpiTableHob->Rsdp = MakeAcpi (); return RETURN_SUCCESS; }

RETURN_STATUS EFIAPI ParseSerialInfo (OUT SERIAL_PORT_INFO *Info) {
  ZeroMem (Info, sizeof (*Info));
  Info->Type = 1; Info->BaseAddr = 0xc000; Info->Baud = 115200; Info->RegWidth = 1; Info->InputHertz = 1843200;
  return RETURN_SUCCESS;
}

RETURN_STATUS EFIAPI ParseGfxInfo (OUT EFI_PEI_GRAPHICS_INFO_HOB *GfxInfo) { return RETURN_NOT_FOUND; }
RETURN_STATUS EFIAPI ParseGfxDeviceInfo (OUT EFI_PEI_GRAPHICS_DEVICE_INFO_HOB *Info) { return RETURN_NOT_FOUND; }

RETURN_STATUS EFIAPI ParseSmmStoreInfo (OUT SMMSTORE_INFO *SmmStoreInfo) { return RETURN_NOT_FOUND; }

RETURN_STATUS EFIAPI ParseMiscInfo (VOID) {
  UINT32 Device;
  /* What ratvisor said stays until the system takes over. */
  BuildMemoryAllocationHob (RV_LOW_BASE, RV_LOW_SIZE, EfiBootServicesData);
  /* The cards have their addresses already, and nobody gives them others: only that they answer there is said. */
  for (Device = 0; Device < 4; Device++) {
    IoWrite32 (0xcf8, 0x80000000 | Device << 11);
    if (IoRead32 (0xcfc) == MAX_UINT32) continue;
    IoWrite32 (0xcf8, 0x80000004 | Device << 11);
    IoWrite16 (0xcfc, 7);
  }
  return RETURN_SUCCESS;
}
