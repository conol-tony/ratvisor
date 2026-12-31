/* The ACPI tables of a machine: "reduced hardware", as there is no chipset; its processors; and one PCI bus without interrupt lines, since the cards interrupt by
   messages only. The payload copies them to where the system may keep them. */
#include <Uefi/UefiBaseType.h>
#include <IndustryStandard/Acpi.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Ratvisor.h>
#include "Dsdt.h"

#define ID      SIGNATURE_64 ('R', 'A', 'T', 'V', 'S', 'R', 0, 0)
#define TABLE   SIGNATURE_64 ('R', 'A', 'T', 'V', 'I', 'S', 'O', 'R')

#pragma pack(1)
typedef struct { EFI_ACPI_DESCRIPTION_HEADER Header; UINT64 Table[2]; } XSDT;
typedef struct { EFI_ACPI_6_3_MULTIPLE_APIC_DESCRIPTION_TABLE_HEADER Header; EFI_ACPI_6_3_PROCESSOR_LOCAL_APIC_STRUCTURE Cpu[64]; } MADT;
#pragma pack()

STATIC EFI_ACPI_6_3_ROOT_SYSTEM_DESCRIPTION_POINTER  mRsdp;
STATIC XSDT                                          mXsdt;
STATIC EFI_ACPI_6_3_FIXED_ACPI_DESCRIPTION_TABLE     mFadt;
STATIC MADT                                          mMadt;

STATIC VOID Head (EFI_ACPI_DESCRIPTION_HEADER *H, UINT32 Signature, UINT32 Length, UINT8 Revision) {
  H->Signature = Signature; H->Length = Length; H->Revision = Revision; CopyMem (H->OemId, "RATVSR", 6); H->OemTableId = TABLE; H->OemRevision = 1;
  H->CreatorId = SIGNATURE_32 ('R', 'V', 'F', 'W'); H->CreatorRevision = 1; H->Checksum = 0;
}
STATIC VOID Sum (VOID *At, UINTN Length, UINT8 *Checksum) { *Checksum = 0; *Checksum = CalculateCheckSum8 (At, Length); }

UINT64 MakeAcpi (VOID) {
  UINTN I, Cpus = RV_CPUS; UINT32 Window = 0;
  Cpus = Cpus < 1 ? 1 : Cpus > 64 ? 64 : Cpus;
  /* The devices' 64 KiB are right behind the memory that begins at 1 MiB; the DSDT has a mark where that address goes. */
  for (I = 0; I < RV_E820_COUNT; I++) if (RV_E820[I].Base == 0x100000) Window = (UINT32)(RV_E820[I].Base + RV_E820[I].Size);
  for (I = 0; I + 8 <= sizeof (dsdt_aml_code); I++) {
    if (ReadUnaligned32 ((UINT32 *)&dsdt_aml_code[I]) == 0xb1ab0000) WriteUnaligned32 ((UINT32 *)&dsdt_aml_code[I], Window);
    else if (ReadUnaligned32 ((UINT32 *)&dsdt_aml_code[I]) == 0xb1abffff) WriteUnaligned32 ((UINT32 *)&dsdt_aml_code[I], Window + 0xffff);
  }
  Sum (dsdt_aml_code, sizeof (dsdt_aml_code), &((EFI_ACPI_DESCRIPTION_HEADER *)dsdt_aml_code)->Checksum);

  Head (&mFadt.Header, EFI_ACPI_6_3_FIXED_ACPI_DESCRIPTION_TABLE_SIGNATURE, sizeof (mFadt), EFI_ACPI_6_3_FIXED_ACPI_DESCRIPTION_TABLE_REVISION);
  mFadt.MinorVersion = EFI_ACPI_6_3_FIXED_ACPI_DESCRIPTION_TABLE_MINOR_REVISION;
  mFadt.Dsdt = (UINT32)(UINTN)dsdt_aml_code; mFadt.XDsdt = (UINTN)dsdt_aml_code;
  mFadt.IaPcBootArch = EFI_ACPI_6_3_VGA_NOT_PRESENT | EFI_ACPI_6_3_CMOS_RTC_NOT_PRESENT;
  mFadt.Flags = EFI_ACPI_6_3_WBINVD | EFI_ACPI_6_3_PWR_BUTTON | EFI_ACPI_6_3_SLP_BUTTON | EFI_ACPI_6_3_RESET_REG_SUP | EFI_ACPI_6_3_HEADLESS | EFI_ACPI_6_3_HW_REDUCED_ACPI;
  mFadt.ResetReg.AddressSpaceId = EFI_ACPI_6_3_SYSTEM_IO; mFadt.ResetReg.RegisterBitWidth = 8; mFadt.ResetReg.AccessSize = EFI_ACPI_6_3_BYTE; mFadt.ResetReg.Address = 0xcf9;
  mFadt.ResetValue = 6;
  Sum (&mFadt, sizeof (mFadt), &mFadt.Header.Checksum);

  Head (&mMadt.Header.Header, EFI_ACPI_6_3_MULTIPLE_APIC_DESCRIPTION_TABLE_SIGNATURE, (UINT32)(sizeof (mMadt.Header) + Cpus * sizeof (mMadt.Cpu[0])), EFI_ACPI_6_3_MULTIPLE_APIC_DESCRIPTION_TABLE_REVISION);
  mMadt.Header.LocalApicAddress = 0xfee00000;
  for (I = 0; I < Cpus; I++) {
    mMadt.Cpu[I].Type = EFI_ACPI_6_3_PROCESSOR_LOCAL_APIC; mMadt.Cpu[I].Length = sizeof (mMadt.Cpu[0]);
    mMadt.Cpu[I].AcpiProcessorUid = (UINT8)I; mMadt.Cpu[I].ApicId = (UINT8)I; mMadt.Cpu[I].Flags = EFI_ACPI_6_3_LOCAL_APIC_ENABLED;
  }
  Sum (&mMadt, mMadt.Header.Header.Length, &mMadt.Header.Header.Checksum);

  Head (&mXsdt.Header, EFI_ACPI_6_3_EXTENDED_SYSTEM_DESCRIPTION_TABLE_SIGNATURE, sizeof (mXsdt), EFI_ACPI_6_3_EXTENDED_SYSTEM_DESCRIPTION_TABLE_REVISION);
  mXsdt.Table[0] = (UINTN)&mFadt; mXsdt.Table[1] = (UINTN)&mMadt;
  Sum (&mXsdt, sizeof (mXsdt), &mXsdt.Header.Checksum);

  mRsdp.Signature = EFI_ACPI_6_3_ROOT_SYSTEM_DESCRIPTION_POINTER_SIGNATURE; CopyMem (mRsdp.OemId, "RATVSR", 6); mRsdp.Revision = 2; mRsdp.Length = sizeof (mRsdp);
  mRsdp.XsdtAddress = (UINTN)&mXsdt;
  Sum (&mRsdp, 20, &mRsdp.Checksum); Sum (&mRsdp, sizeof (mRsdp), &mRsdp.ExtendedChecksum);
  return (UINTN)&mRsdp;
}
