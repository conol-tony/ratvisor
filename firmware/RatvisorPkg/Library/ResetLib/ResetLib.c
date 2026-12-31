/* A machine has no chipset. It asks for a new start at port 0xcf9, as a PC does; and one that halts without interrupts is over. */
#include <Uefi/UefiBaseType.h>
#include <Library/BaseLib.h>
#include <Library/CpuLib.h>
#include <Library/IoLib.h>
#include <Library/ResetSystemLib.h>

STATIC VOID Halt (VOID) { DisableInterrupts (); for (;;) CpuSleep (); }
VOID EFIAPI ResetCold (VOID) { DisableInterrupts (); IoWrite8 (0xcf9, 6); Halt (); }
VOID EFIAPI ResetWarm (VOID) { ResetCold (); }
VOID EFIAPI ResetShutdown (VOID) { Halt (); }
VOID EFIAPI ResetPlatformSpecific (IN UINTN DataSize, IN VOID *ResetData) { ResetCold (); }
VOID EFIAPI ResetSystem (IN EFI_RESET_TYPE Type, IN EFI_STATUS Status, IN UINTN DataSize, IN VOID *ResetData OPTIONAL) { if (Type == EfiResetShutdown) ResetShutdown (); ResetCold (); }
