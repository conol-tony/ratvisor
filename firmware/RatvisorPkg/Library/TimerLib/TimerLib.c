/* Time by the processor's time-stamp counter, whose rate ratvisor says. There is no other clock in a machine. The rate is read once, as each
   module is loaded, and kept: what a runtime driver has of it is there after the system took the memory over. */
#include <Base.h>
#include <Library/BaseLib.h>
#include <Library/TimerLib.h>
#include <Ratvisor.h>

STATIC UINT64  mHz = 0;

STATIC UINT64 Hz (VOID) {
  if (mHz == 0) mHz = MultU64x32 (RV_TSC_KHZ, 1000);
  return mHz;
}

RETURN_STATUS EFIAPI RatvisorTimerLibConstructor (VOID) { Hz (); return RETURN_SUCCESS; }

STATIC VOID Wait (UINT64 Ticks) {
  UINT64 Start = AsmReadTsc ();
  while (AsmReadTsc () - Start < Ticks) CpuPause ();
}

UINTN EFIAPI MicroSecondDelay (IN UINTN MicroSeconds) { Wait (DivU64x32 (MultU64x64 (MicroSeconds, Hz ()), 1000000)); return MicroSeconds; }
UINTN EFIAPI NanoSecondDelay (IN UINTN NanoSeconds) { Wait (DivU64x32 (MultU64x64 (NanoSeconds, Hz ()), 1000000000)); return NanoSeconds; }
UINT64 EFIAPI GetPerformanceCounter (VOID) { return AsmReadTsc (); }

UINT64 EFIAPI GetPerformanceCounterProperties (OUT UINT64 *StartValue OPTIONAL, OUT UINT64 *EndValue OPTIONAL) {
  if (StartValue != NULL) *StartValue = 0;
  if (EndValue != NULL) *EndValue = MAX_UINT64;
  return Hz ();
}

UINT64 EFIAPI GetTimeInNanoSecond (IN UINT64 Ticks) {
  UINT64 Rest, Seconds = DivU64x64Remainder (Ticks, Hz (), &Rest);
  return MultU64x32 (Seconds, 1000000000) + DivU64x64Remainder (MultU64x32 (Rest, 1000000000), Hz (), NULL);
}
