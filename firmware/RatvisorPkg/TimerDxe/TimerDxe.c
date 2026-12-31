/* The timer tick, by the one mode that the local APIC's timer of a machine has: at a value of the time-stamp counter. */
#include <PiDxe.h>
#include <Library/BaseLib.h>
#include <Library/DebugLib.h>
#include <Library/LocalApicLib.h>
#include <Library/TimerLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Protocol/Cpu.h>
#include <Protocol/Timer.h>

#define VECTOR        0x40
#define DEADLINE      0x6e0
#define TIMER_ENTRY   0x832
#define BY_DEADLINE   BIT18
#define FIRST_PERIOD  100000        /* 10 ms, in units of 100 ns */

STATIC EFI_TIMER_NOTIFY  mNotify = NULL;
STATIC UINT64            mPeriod = 0, mTicks = 0, mLast = 0, mHz;

STATIC VOID Next (VOID) { AsmWriteMsr64 (DEADLINE, mPeriod == 0 ? 0 : AsmReadTsc () + mTicks); }

STATIC VOID EFIAPI Tick (IN EFI_EXCEPTION_TYPE Type, IN EFI_SYSTEM_CONTEXT Context) {
  EFI_TPL Tpl = gBS->RaiseTPL (TPL_HIGH_LEVEL);
  UINT64 Now = AsmReadTsc (), Passed = DivU64x64Remainder (MultU64x32 (Now - mLast, 10000000), mHz, NULL);
  mLast = Now;
  SendApicEoi ();
  Next ();
  if (mNotify != NULL) mNotify (Passed);
  gBS->RestoreTPL (Tpl);
}

STATIC EFI_STATUS EFIAPI Register (IN EFI_TIMER_ARCH_PROTOCOL *This, IN EFI_TIMER_NOTIFY Notify) {
  if (Notify == NULL && mNotify == NULL) return EFI_INVALID_PARAMETER;
  if (Notify != NULL && mNotify != NULL) return EFI_ALREADY_STARTED;
  mNotify = Notify;
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI SetPeriod (IN EFI_TIMER_ARCH_PROTOCOL *This, IN UINT64 Period) {
  mPeriod = Period; mTicks = DivU64x32 (MultU64x64 (Period, mHz), 10000000); mLast = AsmReadTsc ();
  AsmWriteMsr64 (TIMER_ENTRY, VECTOR | BY_DEADLINE | (Period == 0 ? BIT16 : 0));
  Next ();
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI GetPeriod (IN EFI_TIMER_ARCH_PROTOCOL *This, OUT UINT64 *Period) {
  if (Period == NULL) return EFI_INVALID_PARAMETER;
  *Period = mPeriod;
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI Soft (IN EFI_TIMER_ARCH_PROTOCOL *This) { return EFI_UNSUPPORTED; }

STATIC EFI_TIMER_ARCH_PROTOCOL  mTimer = { Register, SetPeriod, GetPeriod, Soft };

EFI_STATUS EFIAPI TimerInitialize (IN EFI_HANDLE ImageHandle, IN EFI_SYSTEM_TABLE *SystemTable) {
  EFI_CPU_ARCH_PROTOCOL *Cpu;
  EFI_HANDLE Handle = NULL;
  EFI_STATUS Status = gBS->LocateProtocol (&gEfiCpuArchProtocolGuid, NULL, (VOID **)&Cpu);
  if (EFI_ERROR (Status)) return Status;
  mHz = GetPerformanceCounterProperties (NULL, NULL);
  SetPeriod (&mTimer, 0);
  Status = Cpu->RegisterInterruptHandler (Cpu, VECTOR, Tick);
  if (EFI_ERROR (Status)) return Status;
  SetPeriod (&mTimer, FIRST_PERIOD);
  return gBS->InstallMultipleProtocolInterfaces (&Handle, &gEfiTimerArchProtocolGuid, &mTimer, NULL);
}
