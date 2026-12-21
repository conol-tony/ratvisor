#!/usr/bin/env python3
"""Turn the linked hypervisor image (a statically linked ELF64 executable) into the flat bytes that
the UEFI stub copies to its load address.

usage: mkflat.py ELF OUT.bin HEADER.h [SYMBOL...]

The flat file holds every loadable segment at (address - lowest address); gaps are zero. The header
gets the sizes and the address of each SYMBOL, as #defines.
"""
import struct
import sys


def main():
    elf_path, out_path, header_path, symbols = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
    data = open(elf_path, "rb").read()
    assert data[:4] == b"\x7fELF" and data[4] == 2, "not an ELF64 file"
    (e_type, _machine, _version, e_entry, e_phoff, e_shoff, _flags, _ehsize, e_phentsize, e_phnum,
     e_shentsize, e_shnum, _shstrndx) = struct.unpack_from("<HHIQQQIHHHHHH", data, 16)
    assert e_type == 2, "the image must be linked at fixed addresses (ET_EXEC)"
    loads = []
    for n in range(e_phnum):
        p_type, _flags, p_offset, p_vaddr, _paddr, p_filesz, p_memsz, _align = struct.unpack_from(
            "<IIQQQQQQ", data, e_phoff + n * e_phentsize)
        if p_type == 1 and p_memsz:
            loads.append((p_vaddr, p_offset, p_filesz, p_memsz))
    low = min(v for v, _, _, _ in loads)
    file_end = max(v + size for v, _, size, _ in loads)
    memory_end = max(v + size for v, _, _, size in loads)
    image = bytearray(file_end - low)
    for vaddr, offset, filesz, _ in loads:
        image[vaddr - low:vaddr - low + filesz] = data[offset:offset + filesz]

    table = {}
    for n in range(e_shnum):
        (_name, sh_type, _flags, _addr, sh_offset, sh_size, sh_link, _info, _align,
         _entsize) = struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + n * e_shentsize)
        if sh_type != 2:
            continue
        strings = struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + sh_link * e_shentsize)[4]
        for k in range(sh_size // 24):
            st_name, _info, _other, _shndx, st_value, _size = struct.unpack_from(
                "<IBBHQQ", data, sh_offset + 24 * k)
            end = data.index(b"\0", strings + st_name)
            table[data[strings + st_name:end].decode("utf-8", "replace")] = st_value

    open(out_path, "wb").write(image)
    facts = {"IMAGE_BASE": low, "IMAGE_FILE_BYTES": file_end - low,
             "IMAGE_MEMORY_BYTES": memory_end - low}
    for symbol in symbols:
        if symbol not in table:
            sys.exit(f"mkflat: no symbol {symbol} in {elf_path}")
        facts["IMAGE_" + symbol.upper()] = table[symbol]
    with open(header_path, "w") as header:
        for name, value in facts.items():
            header.write(f"#define {name} {value:#x}\n")
            print(f"{name:24s} = {value:#x}")


main()
