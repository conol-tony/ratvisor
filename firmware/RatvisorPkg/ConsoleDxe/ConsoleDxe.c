/* Has Linux use the machine's serial port, which is its only console: a kernel that is started without a word about a console gets one. The words go at
   the end, behind the "---" of Ubuntu's installer, which then puts them in the start of the system that it installs too. */
#include <PiDxe.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Protocol/LoadedImage.h>

#define WORDS  L" console=ttyS4,115200"
#define HDRS   SIGNATURE_32 ('H', 'd', 'r', 'S')

STATIC EFI_HANDLE_PROTOCOL  mHandle;

STATIC VOID Add (EFI_LOADED_IMAGE_PROTOCOL *Image) {
  CHAR16 *Old = Image->LoadOptions, *New;
  UINTN Count, Room = Image->LoadOptionsSize / sizeof (CHAR16);
  if (Image->ImageBase == NULL || Image->ImageSize < 0x1000 || ReadUnaligned32 ((UINT32 *)((UINT8 *)Image->ImageBase + 0x202)) != HDRS) return;
  for (Count = 0; Old != NULL && Count < Room && Old[Count] != 0; Count++) {
    if (Count + 8 <= Room && CompareMem (Old + Count, L"console=", 16) == 0) return;
  }
  /* The kernel frees nothing of this, and has read it when it takes over. */
  if (EFI_ERROR (gBS->AllocatePool (EfiLoaderData, Count * sizeof (CHAR16) + sizeof (WORDS), (VOID **)&New))) return;
  CopyMem (New, Old, Count * sizeof (CHAR16));
  CopyMem (New + Count, WORDS, sizeof (WORDS));
  Image->LoadOptions = New; Image->LoadOptionsSize = (UINT32)(Count * sizeof (CHAR16) + sizeof (WORDS));
}

/* The kernel asks for this first of all, to read its words. A hook at its start would not do, as Ubuntu's GRUB starts it by itself, without the firmware. */
STATIC EFI_STATUS EFIAPI Handle (IN EFI_HANDLE Whose, IN EFI_GUID *Protocol, OUT VOID **Interface) {
  EFI_STATUS Status = mHandle (Whose, Protocol, Interface);
  if (!EFI_ERROR (Status) && Protocol != NULL && CompareGuid (Protocol, &gEfiLoadedImageProtocolGuid)) Add (*Interface);
  return Status;
}

EFI_STATUS EFIAPI ConsoleInitialize (IN EFI_HANDLE Image, IN EFI_SYSTEM_TABLE *Table) {
  mHandle = gBS->HandleProtocol;
  gBS->HandleProtocol = Handle;
  gBS->Hdr.CRC32 = 0;
  gBS->CalculateCrc32 (gBS, gBS->Hdr.HeaderSize, &gBS->Hdr.CRC32);
  /* A driver that says anything else is taken out of memory, and its `Handle` is in use from here on. */
  return EFI_SUCCESS;
}
