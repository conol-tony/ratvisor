#!/usr/bin/env python3
"""Runs ratvisor's own compiled code for a USB controller (build/hv.elf) in this process, against memory that is there in the
place of a controller which does nothing: it takes no command and never says that it stopped, which QEMU's always does. It
looks at what the code then does: it must not reset the controller (xHCI, 5.4.1), nor write any other of its registers once it
is given up, nor give any disk another command, nor use a buffer again that a disk had.

usage: usb-dead.py [--elf FILE]

No privileged instruction runs, and no device or drive of this computer is used. The exit status is 0 if all is as it should be."""
import ctypes, os, re, struct, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
ELF = sys.argv[2] if len(sys.argv) == 3 and sys.argv[1] == "--elf" else f"{ROOT}/build/hv.elf"
if len(sys.argv) not in (1, 3):
    sys.exit(__doc__)

# The names of the driver's words, from its source.
names = {}
for name, value in re.findall(r"^const (\w+): u64 = ([^;]+);", open(f"{ROOT}/crates/rv_usb/src/lib.rt").read(), re.M):
    try:
        names[name] = eval(value, {}, names)
    except NameError:
        pass
at = type("At", (), names)

libc = ctypes.CDLL(None, use_errno=True)
libc.mmap.restype = ctypes.c_void_p
libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]


def memory(size, where=None):
    """Zeros, at that address if one is given and nothing is there."""
    got = libc.mmap(where, size, 7, 0x22 | (0x100000 if where else 0), -1, 0)
    if got in (None, ctypes.c_void_p(-1).value) or where and got != where:
        sys.exit(f"no memory at {where}: {os.strerror(ctypes.get_errno())}")
    return got


def load():
    data = open(ELF, "rb").read()
    first, size, count = struct.unpack_from("<Q", data, 32)[0], *struct.unpack_from("<HH", data, 54)
    parts = [struct.unpack_from("<IIQQQQQQ", data, first + i * size) for i in range(count)]
    parts = [part for part in parts if part[0] == 1]
    low, high = min(part[3] for part in parts), max(part[3] + part[6] for part in parts)
    memory((high - low + 4095) // 4096 * 4096, low)
    for _, _, offset, where, _, there, _, _ in parts:
        ctypes.memmove(where, data[offset:offset + there], there)
    symbols = {}
    for line in subprocess.run(["nm", ELF], capture_output=True, text=True, check=True).stdout.splitlines():
        where, _, name = line.split(" ", 2) if line[0] != " " else ("0", "", "")
        symbols.setdefault(name, int(where, 16))
    return symbols


symbols = load()
STUBS = memory(65536)
stubs = 0


def call(name, *args):
    """Calls one of its functions, with r15, below which its stack may not go, as 0."""
    global stubs
    code = (bytes.fromhex("53554154415541564157 4883ec08 4d31f6 4d31ff 48b8") + struct.pack("<Q", symbols[name])
            + bytes.fromhex("ffd0 4883c408 415f415e415d415c5d5b c3"))
    ctypes.memmove(STUBS + stubs, code, len(code))
    function = ctypes.CFUNCTYPE(ctypes.c_uint64, *[ctypes.c_uint64] * len(args))(STUBS + stubs)
    stubs += 64
    return function(*args)


def u64(where):
    return ctypes.c_uint64.from_address(where)


def word(which):
    return u64(symbols["shared_words"] + 8 * which)


def of(device, which):
    return word(at.DEVICE + device * 32 + which)


bad = 0


def expect(what, good):
    global bad
    bad += not good
    print(f"  [{'ok' if good else 'WRONG'}] {what}")


# The controller's registers are memory that holds what was written last.
MMIO, BUFFER, HW, SLOTS = memory(65536), memory(64 << 20), memory(4096), memory(65536)
RUN, BELLS = 0x20, 0x2000


def reg(where):
    return ctypes.c_uint32.from_address(MMIO + where)


khz = 1
for line in open("/proc/cpuinfo"):
    if line.startswith("cpu MHz"):
        khz = max(khz, int(float(line.split(":")[1]) * 1000))


def fresh(halted=False):
    """A controller that is set up and runs, with two disks, on device 0 and 1, of machines 1 and 2."""
    ctypes.memset(MMIO, 0, 65536)
    ctypes.memset(BUFFER, 0, 64 << 20)
    ctypes.memset(SLOTS, 0, 65536)
    for i in range(at.WORDS, at.AREA_AT + 1):
        word(i).value = 0
    reg(0).value, reg(4).value, reg(0x14).value, reg(0x18).value = RUN, 8 << 24 | 32, BELLS, 0x1000
    reg(RUN).value, reg(RUN + 4).value = 1, int(halted)
    u64(symbols["rv_usb"]).value, u64(symbols["rv_buffer"]).value = MMIO, BUFFER
    u64(symbols["rv_files"] + 32).value = khz // 50         # its clock runs 50 times as fast
    call("stick_events", HW)
    word(at.STATE).value = at.WORKS
    word(at.RINGS + 4 * at.MOST).value = 256
    word(at.ALIVE).value = 0x30003
    for device in range(2):
        vm = device + 1
        for which, value in ((at.KIND, at.DISK), (at.PORT, vm), (at.ROOT, vm), (at.SPEED, 4), (at.IN, 3), (at.OUT, 4), (at.SECTORS, 1 << 20)):
            of(device, which).value = value
        for which in range(3):
            word(at.RINGS + device * 4 + which).value = 256
        u64(ON + 8 * vm).value = device + 1
        u64(symbols["rv_disk_at"] + 8 * vm).value, u64(symbols["rv_disk_at"] + 8 * (64 + vm)).value = 2048, 5
        u64(symbols["rv_sectors"] + 8 * vm).value = 65536


# `Slots` (crates/rv_nvme) as the compiler lays it out: first `on`, 64 words that say which device each machine's disk is,
# and one more; then these fields, of 33 words each.
FIELDS = "busy since tries said part vm epoch head kind sector all done waits".split()
ON = SLOTS


def slot(which, field):
    return u64(SLOTS + 8 * (64 + 33 * FIELDS.index(field) + which))


def ask(which, vm, since):
    for field, value in (("busy", 1), ("vm", vm), ("kind", 2), ("sector", 64), ("all", 65536), ("since", since)):
        slot(which, field).value = value


def ring(device, which):
    """How many entries a ring has."""
    where = BUFFER + at.DEVICES + device * 0x4000 + (which + 1) * 0x1000
    return sum(u64(where + 16 * i + 8).value != 0 for i in range(256))


def ports():
    """The registers of the controller's own 8 ports."""
    return [reg(RUN + 0x400 + 16 * i).value for i in range(8)]


def bell(device):
    return reg(BELLS + 4 * (device + 1)).value


print("== The controller is to stop, and does not say that it did ==")
fresh()
call("rv_usb::halt", HW)
expect("it was told to stop", not reg(RUN).value & 1)
expect(f"and not to reset (command register {reg(RUN).value:#x})", not reg(RUN).value & 2)
expect("that it may still run is kept", word(at.RUNS_ON).value == 1)

print("== The same, and it says that it stopped ==")
fresh(halted=True)
call("rv_usb::halt", HW)
expect(f"it is told to reset (command register {reg(RUN).value:#x})", reg(RUN).value & 2)
expect("it reaches for nothing any more", word(at.RUNS_ON).value == 0)

print("== Slot 28's request is on a disk that fails, slot 29's waits for another; and the controller answers nothing ==")
fresh()
ask(5, 1, 0)
slot(5, "done").value = 65536 - 512
if call("rv_usb::usb_part", SLOTS, 5) != 512:
    sys.exit("the slots' fields are not where this script thinks")
slot(5, "busy").value = 0
ask(28, 1, 1)
call("rv_usb::usb_poll", HW, SLOTS)
expect("the first disk has slot 28's request", of(0, at.NOW).value == 29 and ring(0, at.OUTWARD) == 1 and bell(0))
ask(29, 2, 2)
of(0, at.CODES + at.OUTWARD).value = 256 + 4                # its end outward failed
word(at.RENEWED).value = 0
said = call("rv_usb::usb_poll", HW, SLOTS)
print(f"  state {word(at.STATE).value}, buffers kept {word(at.LOOSE).value:#x}, the disks' requests {of(0, at.NOW).value} and {of(1, at.NOW).value}")
expect("the controller is given up", word(at.STATE).value == at.DEAD)
expect("but not reset", not reg(RUN).value & 2)
expect(f"and none of its ports was written after that ({', '.join(f'{value:#x}' for value in ports())})", not any(ports()))
was = ctypes.string_at(MMIO, 65536)
for turn in range(2, 6):
    call("rv_usb::usb_poll", HW, SLOTS)
expect("the other disk got nothing, then or later", ring(1, at.OUTWARD) + ring(1, at.INWARD) == 0 and not bell(1) and of(1, at.NOW).value == 0)
expect("both requests ended", slot(28, "busy").value != 1 and slot(29, "busy").value != 1)
expect("slot 28's buffer is kept from any other use", call("rv_usb::usb_loose", HW, 28) & 1)
slot(28, "busy").value = slot(29, "busy").value = 0
free = []
for i in range(30):
    now = call("rv_vm::slot_for", HW, SLOTS, 7)
    if now >= 32:
        break
    free.append(now)
    slot(now, "busy").value, slot(now, "vm").value = 1, 8
expect(f"{len(free)} other slots can be used", sorted(free) == [i for i in range(30) if i != 28])
ends = [ring(device, which) for device in range(2) for which in range(3)]
for device in range(2):
    call("rv_usb::push", HW, device, at.OUTWARD, 1, 1)
expect("nothing can be put in a ring any more", ends == [ring(device, which) for device in range(2) for which in range(3)])

for device in range(2):
    call("rv_usb::renew", HW, ON, device)
call("rv_usb::root_reset", HW, 1)
expect("nor any register, by all this, by setting a disk up anew, or by resetting a port", ctypes.string_at(MMIO, 65536) == was)

print("== It says at last that it stopped ==")
word(at.TROUBLE).value = 0                      # that would be said on the serial port, which is not for this process
call("rv_usb::usb_step", HW, ON)
expect("not before it does", call("rv_usb::usb_loose", HW, 28) & 1)
reg(RUN + 4).value = 1
call("rv_usb::usb_step", HW, ON)
expect("then slot 28's buffer can be used", not call("rv_usb::usb_loose", HW, 28) & 1)

print("all is as it should be" if not bad else "SOMETHING IS WRONG")
sys.exit(bad != 0)
