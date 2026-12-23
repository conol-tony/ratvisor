"""Reads ratvisor's region from a running QEMU through QMP and prints the bootstrap processor's
layout, launch and config records. Used by observe.sh.

usage: python3 -I observe.py QMP_SOCKET DUMP_FILE
"""
import json
import socket
import struct
import sys
import time

BASE = 0x10000000          # RV_BASE, boot/layout.h
SIZE = 0xa00000            # RV_SIZE_FOR(n) for n up to 16
BLOCK = BASE + 0x200000    # RV_CPU_BASE: the block of the processor with index 0
DATA = BLOCK + 0xa000      # its data page
D_LAYOUT, D_LAUNCH, D_INDEX = 0x2c0, 0x100, 0x2b0
STACK_LOW, STACK_HIGH = BLOCK + 0x11000, BLOCK + 0x80000

LAYOUT = "base size pages pml4 gdt idt tss pool pool_end dma dma_end".split()
LAUNCH = ("rsp rip rflags cr0 cr3 cr4 gdtr_base gdtr_limit idtr_base idtr_limit cs ss ds es fs gs "
          "tr tr_base tr_limit tr_rights ldtr ldtr_base ldtr_limit ldtr_rights").split()
CONFIG = ("revision secondary host_cr0 host_cr4 guest_cr0 guest_cr4 efer pat debugctl sysenter_cs "
          "sysenter_esp sysenter_eip fs_base gs_base dr7 xcr0_may physical_bits linear_bits").split()


def qmp(path, commands):
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.connect(path)
    stream = conn.makefile("rw")
    json.loads(stream.readline())  # the greeting
    answers = []
    for command in [{"execute": "qmp_capabilities"}] + commands:
        stream.write(json.dumps(command) + "\n")
        stream.flush()
        while True:
            answer = json.loads(stream.readline())
            if "event" not in answer:
                break
        if "error" in answer:
            raise SystemExit(f"observe.py: QMP refused {command}: {answer['error']}")
        answers.append(answer)
    conn.close()
    return answers


def words(memory, address, count):
    offset = address - BASE
    return struct.unpack_from(f"<{count}Q", memory, offset)


def main():
    path, dump = sys.argv[1], sys.argv[2]
    qmp(path, [{"execute": "stop"},
               {"execute": "pmemsave", "arguments": {"val": BASE, "size": SIZE, "filename": dump}},
               {"execute": "cont"}])
    for _ in range(50):
        try:
            memory = open(dump, "rb").read()
            if len(memory) == SIZE:
                break
        except FileNotFoundError:
            pass
        time.sleep(0.1)
    if len(memory) != SIZE:
        raise SystemExit("observe.py: the dump is incomplete")
    (index,) = words(memory, DATA + D_INDEX, 1)
    print(f"index {index:016x}")
    for name, value in zip(LAYOUT, words(memory, DATA + D_LAYOUT, len(LAYOUT))):
        print(f"layout.{name} {value:016x}")
    for name, value in zip(LAUNCH, words(memory, DATA + D_LAUNCH, len(LAUNCH))):
        print(f"launch.{name} {value:016x}")
    # The config is a local of rv_main, which is still running: find it on the host stack by
    # what it must hold (the revision is that of IA32_VMX_BASIC, and the widths are sane).
    found = []
    for address in range(STACK_LOW, STACK_HIGH - 8 * len(CONFIG), 8):
        values = words(memory, address, len(CONFIG))
        record = dict(zip(CONFIG, values))
        if (0 < record["revision"] < 2 ** 31 and record["host_cr0"] & 0x80000021 == 0x80000021
                and record["host_cr4"] & 0x2000 and 32 <= record["physical_bits"] <= 52
                and record["linear_bits"] in (48, 57) and record["xcr0_may"] & 3 == 3):
            found.append((address, values))
    if not found:
        raise SystemExit("observe.py: no config on the host stack")
    distinct = {values for _, values in found}
    if len(distinct) > 1:
        print(f"observe.py: {len(distinct)} different configs on the stack", file=sys.stderr)
    address, values = found[0]
    print(f"config.at {address:016x}")
    for name, value in zip(CONFIG, values):
        print(f"config.{name} {value:016x}")


main()
