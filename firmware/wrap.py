"""wrap.py FD OUT: puts EDK2's firmware volume behind the loader (loader.S). The entry is that of the volume's first program, the one of the type that starts it all."""
import os, struct, subprocess, sys, tempfile
BASE = 0x1000000
fd = open(sys.argv[1], "rb").read(); here = os.path.dirname(os.path.realpath(__file__))
assert fd[40:44] == b"_FVH", "not a firmware volume"
at, more = struct.unpack_from("<H", fd, 48)[0], struct.unpack_from("<H", fd, 52)[0]
if more: at = more + struct.unpack_from("<I", fd, more + 16)[0]
entry = None
while entry is None:
    at = (at + 7) & ~7; kind = fd[at + 18]; size = int.from_bytes(fd[at + 20:at + 23], "little"); head = 24
    if fd[at + 19] & 1: size, head = struct.unpack_from("<Q", fd, at + 24)[0], 32
    assert 24 < size < len(fd), "no program that starts it"
    if kind == 3:                                   # EFI_FV_FILETYPE_SECURITY_CORE
        s = at + head
        while s < at + size:
            long, what = int.from_bytes(fd[s:s + 3], "little"), fd[s + 3]
            if what == 0x10:                        # PE32
                pe = s + 4 + struct.unpack_from("<I", fd, s + 4 + 60)[0]; entry = BASE + s + 4 + struct.unpack_from("<I", fd, pe + 40)[0]; break
            if what == 0x12:                        # TE
                stripped, rva = struct.unpack_from("<H", fd, s + 4 + 6)[0], struct.unpack_from("<I", fd, s + 4 + 8)[0]; entry = BASE + s + 4 + rva - stripped + 40; break
            s = (s + long + 3) & ~3
    at += size
with tempfile.TemporaryDirectory() as d:
    subprocess.run(["gcc", "-c", "-m64", "-nostdlib", f"-DFD_BASE={BASE}", f"-DFD_SIZE={len(fd)}", f"-DFD_ENTRY={entry}", "-o", f"{d}/l.o", f"{here}/loader.S"], check=True)
    subprocess.run(["objcopy", "-O", "binary", "-j", ".setup", f"{d}/l.o", f"{d}/setup"], check=True); subprocess.run(["ld", "-m", "elf_x86_64", "-Ttext", "0", "-e", "start", "-o", f"{d}/l", f"{d}/l.o"], check=True)
    subprocess.run(["objcopy", "-O", "binary", "-j", ".text", f"{d}/l", f"{d}/text"], check=True); setup, text = open(f"{d}/setup", "rb").read(), open(f"{d}/text", "rb").read()
assert len(setup) == 1024 and len(text) == 4096 and 0x100000 + len(text) + len(fd) <= BASE
open(sys.argv[2], "wb").write(setup + text + fd); print(f"wrap.py: {sys.argv[2]}, {1024 + len(text) + len(fd)} bytes, entry {entry:#x}")
