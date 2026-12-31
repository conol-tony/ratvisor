/* The date: ratvisor says it on the command line, as `ratvisor.time=` and twelve digits, for the moment that the machine was started. From there on the
   time-stamp counter counts. What is set is kept until the machine ends. */
#include <PiDxe.h>
#include <Library/BaseLib.h>
#include <Library/DebugLib.h>
#include <Library/RealTimeClockLib.h>
#include <Library/TimeBaseLib.h>
#include <Library/TimerLib.h>
#include <Ratvisor.h>

STATIC UINT64  mAt, mHz, mCounter;
STATIC INT16   mZone = EFI_UNSPECIFIED_TIMEZONE;
STATIC UINT8   mDaylight = 0;

STATIC UINT64 Said (VOID) {
  CONST CHAR8 *At = AsciiStrStr ((CONST CHAR8 *)(UINTN)RV_COMMAND_LINE, "ratvisor.time=");
  UINT64 Value = 0;
  if (At == NULL) return 1767225600;                   /* the beginning of 2026: later than any certificate's own start would need */
  for (At += 14; *At >= '0' && *At <= '9'; At++) Value = Value * 10 + (*At - '0');
  return Value;
}

EFI_STATUS EFIAPI LibRtcInitialize (IN EFI_HANDLE ImageHandle, IN EFI_SYSTEM_TABLE *SystemTable) {
  mHz = GetPerformanceCounterProperties (NULL, NULL);
  /* The counter of a machine starts at 0 when it does. */
  mCounter = 0; mAt = Said ();
  return EFI_SUCCESS;
}

EFI_STATUS EFIAPI LibGetTime (OUT EFI_TIME *Time, OUT EFI_TIME_CAPABILITIES *Capabilities) {
  UINT64 Rest, Seconds;
  if (Time == NULL) return EFI_INVALID_PARAMETER;
  Seconds = mAt + DivU64x64Remainder (GetPerformanceCounter () - mCounter, mHz, &Rest);
  EpochToEfiTime (Seconds, Time);
  Time->Nanosecond = (UINT32)DivU64x64Remainder (MultU64x32 (Rest, 1000000000), mHz, NULL); Time->TimeZone = mZone; Time->Daylight = mDaylight;
  if (Capabilities != NULL) { Capabilities->Resolution = 1; Capabilities->Accuracy = 50000000; Capabilities->SetsToZero = FALSE; }
  return EFI_SUCCESS;
}

EFI_STATUS EFIAPI LibSetTime (IN EFI_TIME *Time) {
  mAt = EfiTimeToEpoch (Time); mCounter = GetPerformanceCounter (); mZone = Time->TimeZone; mDaylight = Time->Daylight;
  return EFI_SUCCESS;
}

EFI_STATUS EFIAPI LibGetWakeupTime (OUT BOOLEAN *Enabled, OUT BOOLEAN *Pending, OUT EFI_TIME *Time) { return EFI_UNSUPPORTED; }
EFI_STATUS EFIAPI LibSetWakeupTime (IN BOOLEAN Enabled, OUT EFI_TIME *Time) { return EFI_UNSUPPORTED; }
