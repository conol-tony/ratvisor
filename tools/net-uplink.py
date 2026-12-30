#!/usr/bin/env python3
"""The direct network card (crates/rv_nic) against an Ethernet peer that is a program of its own: one datagram of a socket is a
frame. No interface, bridge or network of this computer is used, and no root is needed.

usage: net-uplink.py OUT (--direct | --firmware) [--part driver|broken|live|bridge|saved|cut|doubt|script|late ...] [--driver FILE] [--tree DIR]

--direct, with QEMU's 82576 (igb):
  driver   ratvisor's own compiled driver runs in this process, on the registers of QEMU's card (over qtest) and on memory that
           both share. It takes each role, both ways, byte for byte, up to 1518 bytes with a tag.
  broken   the same code, on a card that is made up here and does what QEMU's never does: it does not stop, or says of a frame
           that it is damaged, that its tag was taken out, or that it goes on in the next buffer.
  live     build/ratvisor-shell.efi with that card: NAT, for two machines, seen from the wire and from the machines.
  bridge   the same with `net uplink` typed: a trunk and an access port on the wire, four Linux machines at switches, and the cable
           out and in; what each side gets is compared byte for byte. Then `net unuplink`, and NAT again.
  saved    an uplink that the drive has: on the same card, on another station, on a card of the firmware's, and with two cards of which the
           first or the second has the cable. It opens on its own card and station only, and nothing else takes its place.
  cut      QEMU killed at eight moments while `net uplink` looks at the card, writes and opens: afterwards all of it is there, or nothing.
  doubt    the way is open, and the drive fails while a job writes to it: the first or the second selector of a cold clone, which is on the drive
           then or not. Nothing goes through in either direction until the drive was read again, whatever the job waits for; and then what is
           new does, and nothing that was sent meanwhile.
  script   tools/shell.sh with PEER.
--firmware, with a card that only the firmware drives (parts driver, live and late):
  driver   the driver has no card: it gives no role, and touches no register.
  live     NAT as before, up to 1514 bytes.
  late     the same, and ratvisor's first processor stands still for a second while the second machine asks for its router at its start: it has its
           router, and is on the wire, all the same (ratvisor#16). With a guest/clone-id from before 7e7ac60 (--tree) it fails.

`live` and `late` also have lines with [seen], which are no checks and are not counted: what each `send` in a machine gave, its address, routes and neighbours, and how many of
its frames were in its card's ring, were taken by ratvisor, and are on the wire. PART-rings.txt has each frame of both rings with its time.
No check of `live` uses that. Three of `late` do: that the router was late, by the ring, and what the helper said and which router it has, by the machine.

OUT gets PCAPs of both ends, every register access, what the consoles said and result.json. What needs a part of ratvisor that is
not in this build is BLOCKED, and never passes. --driver compiles FILE for crates/rv_nic/src/lib.rt in `driver` and `broken`, to see
that a wrong one is found. --tree takes another checkout that is built, with its tools.

Exit status: 0 if all is as it should be and nothing is blocked, 3 if what could be tried is, 1 if not."""
import argparse, base64, contextlib, ctypes, gzip, hashlib, importlib.util, json, mmap, os, pty, random, re, select, shutil, signal, socket, struct, subprocess, sys, tempfile, threading, time

sys.dont_write_bytecode = True
sys.stdout.reconfigure(line_buffering=True)
HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)
MAC = bytes.fromhex("525400820576")                                             # the card's own address
WEB, APP, FAR, ALL = (bytes.fromhex(x) for x in ("0600000000aa", "0600000000ab", "0600000000bb", "ffffffffffff"))
NAT, ACCESS, TRUNK = 0, 1, 2
IGB = 0x10C98086
R = random.Random(82576)


# ---- What came out.

class Results:
    def __init__(self, out):
        self.out, self.rows, self.blocked, self.seen = out, [], [], []

    def ok(self, name, good, note=""):
        self.rows.append((name, bool(good), str(note)))
        print(("  [ok]      " if good else "  [WRONG]   ") + name + (f": {note}" if note != "" else ""))
        return bool(good)

    def block(self, name, why):
        self.blocked.append((name, why))
        print(f"  [BLOCKED] {name}: {why}")

    def end(self):
        wrong = [r[0] for r in self.rows if not r[1]]
        status = 1 if wrong or not self.rows else 3 if self.blocked else 0
        with open(os.path.join(self.out, "result.json"), "w") as f:
            json.dump({"status": status, "wrong": wrong, "blocked": self.blocked, "checks": self.rows, "seen": self.seen}, f, indent=1)
        print(f"{len(self.rows) - len(wrong)} ok, {len(wrong)} wrong, {len(self.blocked)} blocked: exit {status}")
        return status


# ---- The wire.

def frame(n, dst, src, tag=None, kind=0x88B5):
    head = dst + src + (struct.pack(">HH", 0x8100, tag) if tag is not None else b"") + struct.pack(">H", kind)
    return head + R.randbytes(n - len(head))


class Peer:
    """The other end of the cable. What passes is in a PCAP of its own, beside the one that QEMU writes."""
    def __init__(self, where, pcap):
        self.nic, self.path = f"{where}/nic.sock", f"{where}/peer.sock"
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.s.bind(self.path)
        self.s.settimeout(5)                                                    # a card that takes nothing more is a wrong one, not one to wait for
        self.lock = threading.Lock()
        self.cap = open(pcap, "wb")
        self.cap.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))

    def note(self, f):
        t = time.time()
        with self.lock:
            self.cap.write(struct.pack("<IIII", int(t), int(t % 1 * 1e6), len(f), len(f)) + f)
            self.cap.flush()

    def send(self, *frames):
        for f in frames:
            self.note(f)
            self.s.sendto(f, self.nic)

    def get(self, wait=0.3, most=None):
        """What came: it waits for the first, and then until nothing more does."""
        out = []
        while (most is None or len(out) < most) and select.select([self.s], [], [], 0.05 if out else wait)[0]:
            out.append(self.s.recv(65536))
            self.note(out[-1])
        return out

    def args(self, model="igb", mac=MAC, id="uplink", more=""):
        return ["-netdev", f"dgram,id={id},local.type=unix,local.path={self.nic},remote.type=unix,remote.path={self.path}",
                "-device", f"{model},netdev={id},mac={mac.hex(':')}{more}"]

    def close(self):
        self.s.close()
        self.cap.close()


def pcap(path):
    data = open(path, "rb").read()
    at, out = 24, []
    while at < len(data):
        n = struct.unpack_from("<I", data, at + 8)[0]
        out.append(data[at + 16:at + 16 + n])
        at += 16 + n
    return out


# ---- The driver's own compiled code, in this process.

TAKES, SENDS, TAKEN, SENT, END, N = 0x461000, 0x462000, 0x463000, 0x483000, 0x4A3000, 64
FROM, TO = 131082, 133130                                                       # rv_net's two windows for frames
CTRL, STATUS, RCTL = 0x0, 0x8, 0x100
TAKE_RING, SEND_RING = 0xC000, 0xE000
STATE = 78976

EXPORTS = """//! What tools/net-uplink.py calls. It is no part of the hypervisor, and not proved.
use rv_hw::Hw;
use rv_nic::{nic_free, nic_generation, nic_give, nic_give_wide, nic_link, nic_look, nic_role, nic_stop, nic_take, nic_take_wide, nic_works, take_role};

#[unsafe(no_mangle)]
pub extern "C" fn w_take_role(hw: &mut Hw, role: u64, profile: u64) -> u64 { take_role(hw, role, profile) as u64 }
#[unsafe(no_mangle)]
pub extern "C" fn w_role(hw: &mut Hw, role: u64) -> u64 { nic_role(hw, role) as u64 }
#[unsafe(no_mangle)]
pub extern "C" fn w_works(hw: &mut Hw) -> u64 { nic_works(hw) as u64 }
#[unsafe(no_mangle)]
pub extern "C" fn w_stop(hw: &mut Hw) -> u64 { nic_stop(hw) as u64 }
#[unsafe(no_mangle)]
pub extern "C" fn w_free(hw: &mut Hw) -> u64 { nic_free(hw) as u64 }
#[unsafe(no_mangle)]
pub extern "C" fn w_link(hw: &mut Hw) -> u64 { nic_link(hw) as u64 }
#[unsafe(no_mangle)]
pub extern "C" fn w_generation(hw: &mut Hw) -> u64 { nic_generation(hw) }
#[unsafe(no_mangle)]
pub extern "C" fn w_take(hw: &mut Hw, to: u64) -> u64 { nic_take(hw, to) }
#[unsafe(no_mangle)]
pub extern "C" fn w_take_wide(hw: &mut Hw, to: u64, generation: u64) -> u64 { nic_take_wide(hw, to, generation) }
#[unsafe(no_mangle)]
pub extern "C" fn w_give(hw: &mut Hw, from: u64, len: u64) -> u64 { nic_give(hw, from, len); 0 }
#[unsafe(no_mangle)]
pub extern "C" fn w_give_wide(hw: &mut Hw, from: u64, len: u64, generation: u64) -> u64 { nic_give_wide(hw, from, len, generation) as u64 }
/// 1 if it works, 2 if it stopped for certain, and its role from bit 8 on.
#[unsafe(no_mangle)]
pub extern "C" fn w_look(hw: &mut Hw) -> u64 { let card = nic_look(hw); card.works as u64 + card.stopped as u64 * 2 + card.role * 256 }
"""


def compile_driver(work, source=None):
    """hv.elf with those functions added. `take_role`, which `nic_role` calls with the card's own profile, is private, so the
    crate is compiled again from a copy in which it is not: that is all that differs."""
    home = os.environ.get("RATTLE_HOME", os.path.expanduser("~/.rattle"))
    rattle, core = f"{home}/bin/rattle", f"{home}/toolchain/root/bazel-out/k8-fastbuild/bin/library/core/core"
    build = f"{ROOT}/build"
    names = re.search(r"^crates=\((.*)\)$", open(f"{ROOT}/tools/build.sh").read(), re.M)[1].split()
    text = open(source or f"{ROOT}/crates/rv_nic/src/lib.rt").read()
    assert text.count("\nfn take_role(") == 1
    os.makedirs(f"{work}/rv_nic")
    with open(f"{work}/rv_nic/lib.rt", "w") as f:
        f.write(text.replace("\nfn take_role(", "\npub fn take_role("))
    with open(f"{work}/wire.rt", "w") as f:
        f.write(EXPORTS)
    again = {name: f"{ROOT}/crates/{name}/src/lib.rt" for name in ("rv_net", "rv_shell", "ratvisor")}
    again.update(rv_nic=f"{work}/rv_nic/lib.rt", wire=f"{work}/wire.rt")
    uses, bodies, objects = ["--interface", core + ".rti", "--codegen-interface", core + ".rtc"], [core + ".rtg"], []
    run = lambda *a: subprocess.run([rattle, *a], check=True, cwd=ROOT)
    for name in names + ["wire"]:
        at = f"{work}/{name}" if name in again else f"{build}/{name}"
        if name in again:
            run("interface", "--crate-name", name, "--output", at + ".rti", "--codegen-output", at + ".rtc", *uses, again[name])
            run("bodies", "--crate-name", name, "--output", at + ".rtb", "--export-output", at + ".rtg", *uses, again[name])
            run("object", "--crate-name", name, "--output", at + ".rts", at + ".rtb", *bodies)
        uses += ["--interface", at + ".rti", "--codegen-interface", at + ".rtc"]
        bodies.append(at + ".rtg")
        objects.append(at + ".rts")
    # The assembly layer again, with stubs for these functions too, as tools/build.sh makes it.
    run("imports", "--crate-name", "wire", "--output", f"{work}/imports.o", *objects, core + ".rts")
    subprocess.run(["ld", "-m", "elf_x86_64", "-static", "-nostdlib", "-z", "noexecstack", "--no-warn-rwx-segments", "-T", f"{ROOT}/boot/hv.ld", "-o", f"{work}/wire.image", f"{build}/hv.o", f"{work}/imports.o"], check=True)
    run("link", "--unproved", "--crate-name", "wire", "--table-space", "65536", "--output", f"{work}/wire.elf", "--image", f"{work}/wire.image", *objects, core + ".rts")
    return f"{work}/wire.elf"


LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.mmap.restype = ctypes.c_void_p
LIBC.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]


def memory(size, where, fd=-1, offset=0):
    """Memory at that address, where nothing may be: zeros, or a part of a file that others see too."""
    got = LIBC.mmap(where, size, 7, 0x100000 | (0x22 if fd < 0 else 0x01), fd, offset)
    if got != where:
        sys.exit(f"net-uplink.py: no memory at {where:#x}: {os.strerror(ctypes.get_errno())}")
    return got


class Driver:
    """The driver, with its registers led to `card.get` and `card.put`. The buffer is at the same address here and for the card."""
    BUFFER, SIZE = 0x1000000, 6205440

    def __init__(self, elf, ram):
        memory(self.SIZE, self.BUFFER, ram, self.BUFFER)
        data = open(elf, "rb").read()
        first, size, count = struct.unpack_from("<Q", data, 32)[0], *struct.unpack_from("<HH", data, 54)
        parts = [p for p in (struct.unpack_from("<IIQQQQQQ", data, first + i * size) for i in range(count)) if p[0] == 1]
        low, high = min(p[3] for p in parts), max(p[3] + p[6] for p in parts)
        memory((high - low + 4095) // 4096 * 4096, low)
        for _, _, offset, where, _, there, _, _ in parts:
            ctypes.memmove(where, data[offset:offset + there], there)
        # Some names are there twice: the assembly layer's own come first.
        self.names = {}
        for line in subprocess.run(["nm", elf], capture_output=True, text=True, check=True).stdout.splitlines():
            if line[0] != " ":
                where, _, name = line.split(" ", 2)
                self.names[name] = min(int(where, 16), self.names.get(name, 1 << 64))
        self.stubs, self.used, self.made, self.keep, self.card, self.errors = memory(65536, 0x20000000), 0, {}, [], None, []
        self.hw = memory(4096, 0x20010000)
        self.lead("hw_nic_get", lambda hw, r, _: self.card.get(r))
        self.lead("hw_nic_put", lambda hw, r, v: self.card.put(r, v & 0xFFFFFFFF) or 0)
        self.lead("hw_nic_there", lambda hw, _, __: int(self.card is not None))
        self.profile = 0
        if "hw_nic_profile" in self.names:
            self.lead("hw_nic_profile", lambda hw, _, __: self.profile)
        self.u64(self.names["rv_buffer"]).value = self.BUFFER
        self.u64(self.names["rv_mac"]).value = int.from_bytes(MAC, "little")
        self.u64(self.names["rv_files"] + 32).value = 1                          # the card's own clock is what passes

    @staticmethod
    def u64(where):
        return ctypes.c_uint64.from_address(where)

    def lead(self, name, function):
        def call(*args):
            try:
                return function(*args)
            except Exception as e:                                              # it may not go through the driver's frames
                self.errors.append(f"{name}{args[1:]}: {e!r}")
                return 0xFFFFFFFF
        back = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64)(call)
        self.keep.append(back)
        ctypes.memmove(self.names[name], b"\x48\xb8" + struct.pack("<Q", ctypes.cast(back, ctypes.c_void_p).value) + b"\xff\xe0", 12)

    def run(self, where, count=0):
        code = bytes.fromhex("53554154415541564157 4883ec08 4d31f6 4d31ff 48b8") + struct.pack("<Q", where) + bytes.fromhex("ffd0 4883c408 415f415e415d415c5d5b c3")
        ctypes.memmove(self.stubs + self.used, code, len(code))
        self.used += 64
        return ctypes.CFUNCTYPE(ctypes.c_uint64, *[ctypes.c_uint64] * count)(self.stubs + self.used - 64)

    def __getattr__(self, name):
        """`d.take(x)` calls w_take past the runtime's way in, with r14 and r15 as 0: there is no bound for its stack."""
        if name.startswith("_") or "wire::w_" + name not in self.names:
            raise AttributeError(name)

        def call(*args):
            if name not in self.made:
                self.made[name] = self.run(self.names["wire::w_" + name], len(args) + 1)
            got = self.made[name](self.hw, *args)
            if self.errors:
                raise RuntimeError(self.errors)
            return got
        return call

    def word(self, i):
        return self.u64(self.names["shared_words"] + 8 * i)

    def bytes(self, at, n):
        return ctypes.string_at(self.BUFFER + at, n)

    def store(self, at, data):
        ctypes.memmove(self.BUFFER + at, data, len(data))

    def new(self, card):
        """As after the start of ratvisor, with that card."""
        self.card = card
        for i in range(5):
            self.word(STATE + i).value = 0
        ctypes.memset(self.BUFFER, 0, self.SIZE)

    def all_wide(self, generation):
        """All that came, each as rv_net would find it. Nothing after a frame's end may be written."""
        out = []
        while True:
            self.store(TO, b"\xEE" * 2038)
            n = self.take_wide(TO, generation)
            if not n:
                return out
            out.append(self.bytes(TO, n))
            if self.bytes(TO + n, 2038 - n) != b"\xEE" * (2038 - n):
                self.errors.append(f"{n} bytes, and more were written")

    def all_nat(self):
        out = []
        while n := self.take(TO):
            out.append(self.bytes(TO, n))
        return out

    def out_wide(self, f, generation):
        self.store(FROM, f)
        return self.give_wide(FROM, len(f), generation)


class Igb:
    """QEMU's 82576, over qtest. Its clock goes on by 100 µs with each read of a register, as the driver's waits do."""
    def __init__(self, out, tag, tmp, ram):
        self.d = tempfile.mkdtemp(prefix=tag + "-", dir=tmp)
        self.tag, self.out = tag, out
        self.peer = Peer(self.d, f"{out}/{tag}-peer.pcap")
        l = socket.socket(socket.AF_UNIX)
        l.bind(self.d + "/qt")
        l.listen(1)
        self.log = open(f"{out}/{tag}-registers.txt", "w")
        peer = self.peer.args()
        self.q = subprocess.Popen(["qemu-system-x86_64", "-machine", "q35,memory-backend=ram", "-m", "64", "-object", f"memory-backend-file,id=ram,size=64M,mem-path={ram},share=on",
                                   "-display", "none", "-nodefaults", "-accel", "qtest", "-qtest", f"unix:{self.d}/qt", "-qmp", f"unix:{self.d}/qmp,server=on,wait=off",
                                   *peer[:3], peer[3] + ",addr=04.0", "-object", f"filter-dump,id=f,netdev=uplink,file={out}/{tag}-qemu.pcap"], stderr=open(f"{out}/{tag}-qemu.err", "w"),
                                  preexec_fn=lambda: LIBC.prctl(1, signal.SIGKILL))         # it ends with this process, however that ends
        l.settimeout(20)
        self.c, _ = l.accept()
        l.close()
        self.f, self.qmp = self.c.makefile("rb"), Qmp(self.d + "/qmp")
        self.config = lambda r: self("outl 0xcf8 %#x" % (0x80000000 | 4 << 11 | r))
        self.config(0)
        self.id = int(self("inl 0xcfc"), 16)
        self.config(0x10)
        self("outl 0xcfc 0xe0000000")
        self.config(4)
        self("outl 0xcfc 0x6")

    def __call__(self, line):
        self.c.sendall(line.encode() + b"\n")
        while True:
            got = self.f.readline().decode().split()
            if not got:
                raise EOFError("QEMU ended")
            if got[0] == "OK":
                return got[1] if len(got) > 1 else ""
            if got[0] != "IRQ":
                raise RuntimeError(line + ": " + " ".join(got))

    def get(self, r):
        self("clock_step 100000")
        v = int(self("readl %#x" % (0xE0000000 + r)), 16)
        self.log.write(f"get {r:05x} {v:08x}\n")
        return v

    def put(self, r, v):
        self.log.write(f"put {r:05x} {v:08x}\n")
        self("writel %#x %#x" % (0xE0000000 + r, v))

    def settle(self, ms=5):
        """What the peer sent is in memory, after this; and the card's timers went on."""
        time.sleep(0.1)
        for _ in range(ms):
            self("clock_step 1000000")

    def link(self, wait=3000):
        for i in range(wait):
            if self.get(STATUS) >> 1 & 1:
                return True
            self("clock_step 1000000")
        return False

    def close(self):
        self.log.close()
        self.q.terminate()
        self.q.wait()
        self.peer.close()


class Qmp:
    def __init__(self, path, wait=20):
        end = time.monotonic() + wait
        while True:
            self.s = socket.socket(socket.AF_UNIX)
            try:
                self.s.connect(path)
                break
            except OSError:
                self.s.close()
                if time.monotonic() > end:
                    raise
                time.sleep(0.05)
        self.f = self.s.makefile("rw")
        json.loads(self.f.readline())
        self("qmp_capabilities")

    def __call__(self, command, **args):
        self.f.write(json.dumps({"execute": command, "arguments": args}) + "\n")
        self.f.flush()
        while True:
            got = json.loads(self.f.readline())
            if "error" in got:
                raise RuntimeError(f"{command}: {got['error']}")
            if "return" in got:
                return got["return"]


def driver_direct(res, d, tmp, ram):
    out = res.out
    card = Igb(out, "driver", tmp, ram)
    peer = card.peer
    d.new(card)
    print("== The compiled driver on QEMU's 82576 ==")
    res.ok("the card that is there is an 82576", card.id == IGB, f"{card.id:#x}")
    # NAT, as it starts by itself.
    res.ok("it starts as NAT", d.works() == 1 and d.look() == 1 and card.get(RCTL) == 0x04008012, f"filter {card.get(RCTL):#010x}, generation {d.generation()}")
    res.ok("the link comes", card.link() and d.link() == 1)
    own, foreign = frame(200, MAC, FAR), frame(200, WEB, FAR)
    peer.send(foreign, own, frame(1518, MAC, FAR, 10))
    card.settle()
    g = d.generation()
    wide = d.all_wide(g)
    res.ok("NAT takes what is for the station, and neither what is for others nor 1518 bytes", d.all_nat() == [own])
    res.ok("a switch's functions do nothing while the card is NAT's", wide == [] and d.out_wide(frame(100, FAR, WEB), g) == 0 and not peer.get(0.2))
    sizes = []
    for n in (1514, 1515):
        d.store(FROM, frame(n, FAR, MAC))
        d.give(FROM, n)
        sizes += [len(f) for f in peer.get()]
    res.ok("NAT sends 1514 bytes, and not 1515", sizes == [1514], sizes)
    # Who may serve a switch.
    before, puts = d.word(STATE).value, card.log.tell()
    wrong = [d.take_role(role, who) for role in (ACCESS, TRUNK) for who in (0, 0x125C8086, 0x15F38086, 0x10D38086, 0x1000_0000_0000 + IGB)] + [d.take_role(3, IGB)]
    res.ok("no other card, unknown card or unknown role gets one, and no register is touched", not any(wrong) and card.log.tell() == puts and d.word(STATE).value == before)
    d.profile = card.id
    if "hw_nic_profile" in d.names and "hw_nic_profile" in open(f"{ROOT}/crates/rv_nic/src/lib.rt").read():
        res.ok("nic_role, by the card's own profile, gives it a switch's role", d.role(TRUNK) == 1 and d.role(NAT) == 1)
    else:
        res.ok("nic_role refuses a switch's roles while no profile is known, and NAT goes on", d.role(TRUNK) == 0 and d.role(ACCESS) == 0 and d.role(NAT) == 1 and d.word(STATE).value == before)
        res.block("nic_role(TRUNK) by the card's own profile", "C1's hw_nic_profile is not in this build; the rest here gives the profile that PCI says to the function that nic_role calls")
    # A switch.
    res.ok("the 82576 gets the role of a trunk", d.take_role(TRUNK, card.id) == 1 and d.look() == 1 + TRUNK * 256)
    g2 = d.generation()
    res.ok("the filter is as it has to be, and tags stay in", card.get(RCTL) == 0x0400801A and not card.get(CTRL) >> 30 & 1, f"RCTL {card.get(RCTL):#010x}, CTRL {card.get(CTRL):#010x}, generation {g} to {g2}")
    card.link()
    d.store(FROM, own)
    d.give(FROM, len(own))
    peer.send(own)
    card.settle()
    res.ok("NAT's functions do nothing now", d.take(TO) == 0 and not peer.get(0.2))
    d.all_wide(g2)
    tag = lambda pcp, dei, vid: pcp << 13 | dei << 12 | vid
    into = {"untagged 60": frame(60, WEB, FAR), "untagged 1514": frame(1514, WEB, FAR), "for another machine, 1514": frame(1514, APP, FAR), "VID 10, 64": frame(64, WEB, FAR, 10), "VID 10, 1518": frame(1518, WEB, FAR, 10),
            "VID 20, 1518, for another machine": frame(1518, APP, FAR, 20), "PCP 5 DEI 1 VID 4094, 1518": frame(1518, WEB, FAR, tag(5, 1, 4094)), "VID 0, 100": frame(100, WEB, FAR, 0), "multicast, VID 10, 1518": frame(1518, bytes.fromhex("333300000001"), FAR, 10),
            "broadcast, 1514": frame(1514, ALL, FAR), "a provider's tag, 1514": frame(1514, WEB, FAR, kind=0x88A8), "two tags, 1518": frame(1518, WEB, FAR, 10, 0x8100), "for the station": frame(300, MAC, FAR)}
    for name, f in into.items():
        peer.send(f)
        card.settle()
        got = d.all_wide(g2)
        res.ok(f"in: {name}", got == [f], [len(x) for x in got])
    outward = {"untagged 60, from web": frame(60, FAR, WEB), "untagged 1514, from web": frame(1514, FAR, WEB), "VID 10, 1518, from web": frame(1518, FAR, WEB, 10), "VID 20, 1518, from app": frame(1518, FAR, APP, 20),
               "PCP 5 DEI 1 VID 4094, 1518": frame(1518, FAR, WEB, tag(5, 1, 4094)), "broadcast, VID 20, 1518": frame(1518, ALL, APP, 20)}
    for name, f in outward.items():
        said, got = d.out_wide(f, g2), peer.get()
        res.ok(f"out: {name}", said == 1 and got == [f], [len(x) for x in got])
    refused = [R.randbytes(13), frame(1515, FAR, WEB), frame(1518, FAR, WEB), frame(1518, FAR, WEB, kind=0x88A8), frame(1519, FAR, WEB, 10), frame(2038, FAR, WEB, 10), b""]
    res.ok("out: 13 bytes, 1515 without a tag, 1518 without one or with a provider's, 1519 and more are refused", not any(d.out_wide(f, g2) for f in refused) and not peer.get(0.2))
    res.ok("nothing that was sent comes back in", d.all_wide(g2) == [])
    peer.send(*[frame(n, WEB, FAR, 10) for n in (1519, 1522, 2000, 4000, 9000)], *[frame(n, WEB, FAR) for n in (1515, 1518)])
    card.settle()
    res.ok("in: longer ones do not come", d.all_wide(g2) == [])
    many, got = [frame(1518, (WEB, APP)[i % 2], FAR, 10 + i % 2) for i in range(300)], []
    for i in range(0, 300, 30):
        peer.send(*many[i:i + 30])
        card.settle(1)
        got += d.all_wide(g2)
    res.ok("in: 300 of 1518 bytes, in order, for two machines", got == many, len(got))
    many, got = [frame(1518, FAR, (WEB, APP)[i % 2], 10 + i % 2) for i in range(300)], []
    said = 0
    for f in many:
        said += d.out_wide(f, g2)
        got += peer.get(0.5, 1)
    res.ok("out: 300 of 1518 bytes, in order, from two machines", got == many and said == 300, len(got))
    res.ok("both ends' PCAPs have the 300 each way", all(set(many) <= set(pcap(f"{out}/driver-{end}.pcap")) for end in ("peer", "qemu")))
    # Longer frames, let in on purpose: a frame's rest is no frame.
    card.put(RCTL, 0x0400803A)
    good = frame(300, WEB, FAR, 10)
    peer.send(frame(3000, WEB, FAR, 10), good, frame(2048 + 200, WEB, FAR, 10), good)
    card.settle()
    got = d.all_wide(g2)
    res.ok("with long frames let in, the last part of one is not taken for a frame", got == [good, good], [len(x) for x in got])
    card.put(RCTL, 0x0400801A)
    # The tag taken out by the card.
    was = card.get(CTRL)
    card.put(CTRL, was | 1 << 30)
    peer.send(frame(1518, WEB, FAR, 10))
    card.settle()
    got = d.all_wide(g2)
    res.ok("a frame whose tag the card took out is dropped", got == [], [len(x) for x in got])
    res.ok("and the role is not taken for given then: it starts anew", d.take_role(TRUNK, card.id) == 1 and d.generation() > g2 and not card.get(CTRL) >> 30 & 1)
    g3 = d.generation()
    card.link()
    f = frame(1518, WEB, FAR, 10)
    peer.send(f)
    card.settle()
    res.ok("who has the generation from before gets and sends nothing", d.all_wide(g2) == [] and d.out_wide(f, g2) == 0 and not peer.get(0.2))
    res.ok("who has the present one does", d.all_wide(g3) == [f])
    res.ok("the same role again, on a card that runs in it, changes nothing", d.take_role(TRUNK, card.id) == 1 and d.generation() == g3)
    # The cable, and a card that was reset.
    card.qmp("set_link", name="uplink", up=False)
    d.out_wide(frame(100, FAR, WEB), g3)
    res.ok("without the cable the link is known to be gone, and nothing is on the wire", d.link() == 0 and not peer.get(0.2))
    card.qmp("set_link", name="uplink", up=True)
    up = card.link()
    late = peer.get(0.2)
    peer.send(f)
    card.settle()
    d.out_wide(many[0], g3)
    res.ok("with it again, both ways go on", up and d.link() == 1 and d.all_wide(g3) == [f] and peer.get() == [many[0]] and not late)
    card.put(CTRL, card.get(CTRL) | 1 << 26)
    res.ok("a card that was reset is started again when asked for its role", d.take_role(TRUNK, card.id) == 1 and d.generation() > g3 and card.link())
    g4 = d.generation()
    peer.send(f)
    card.settle()
    res.ok("and takes frames then", d.all_wide(g4) == [f])
    # Back to NAT with frames in the rings.
    peer.send(*[frame(1518, WEB, FAR, 10) for _ in range(20)])
    card.settle()
    res.ok("back to NAT: 20 frames that waited are forgotten", d.role(NAT) == 1 and card.link() and d.all_nat() == [] and d.all_wide(g4) == [] and d.generation() > g4, f"filter {card.get(RCTL):#010x}")
    peer.send(foreign, own)
    card.settle()
    res.ok("and it takes what is for the station, and nothing else", d.all_nat() == [own])
    res.ok("access, by way of NAT", d.take_role(ACCESS, card.id) == 1 and d.look() == 1 + ACCESS * 256 and card.link())
    # The stop, while the wire is full.
    g5 = d.generation()
    going, noise = threading.Event(), random.Random(1)

    def flood():
        while not going.is_set():
            try:
                peer.s.sendto(WEB + FAR + b"\x81\x00\x00\x0a" + noise.randbytes(1502), socket.MSG_DONTWAIT, peer.nic)
            except (BlockingIOError, TimeoutError):
                time.sleep(0.001)
    d.store(TAKEN, b"\xC3" * (END - TAKEN))
    t = threading.Thread(target=flood, daemon=True)
    t.start()
    time.sleep(0.2)
    card.settle()
    came = d.bytes(TAKEN, END - TAKEN) != b"\xC3" * (END - TAKEN)
    stopped = d.stop()
    d.store(TAKES, b"\xC3" * (END - TAKES))
    time.sleep(0.2)
    card.settle(50)
    card.put(SEND_RING + 0x18, 5)
    card.put(TAKE_RING + 0x18, 5)
    card.settle(50)
    quiet = d.bytes(TAKES, END - TAKES) == b"\xC3" * (END - TAKES)
    going.set()
    t.join()
    res.ok("the stop, with frames still coming: it says that it stopped, and no byte of the card's memory changes after that", came and stopped == 1 and quiet and d.look() == 2, f"frames came before: {came}")
    peer.get(0.2)
    res.ok("nothing is taken, sent or free then", d.all_wide(g5) == [] and d.out_wide(f, d.generation()) == 0 and d.free() == 0 and d.works() == 0 and not peer.get(0.2))
    res.ok("and it can start again", d.take_role(TRUNK, card.id) == 1 and card.link())
    # What the socket still held of the flood may come first.
    for _ in range(20):
        card.settle(1)
        if not d.all_wide(d.generation()):
            break
    peer.send(f)
    card.settle()
    res.ok("and takes frames", d.all_wide(d.generation())[-1:] == [f])
    # The control: the card does write if nobody stops it, also when it says that it reaches for no memory.
    d.store(TAKEN, b"\xC3" * (END - TAKEN))
    card.put(CTRL, card.get(CTRL) | 4)
    says = not card.get(STATUS) >> 19 & 1
    peer.send(f)
    card.settle()
    res.ok("control: with master disable alone, the card says that it is done, and writes a frame", says and d.bytes(TAKEN, END - TAKEN) != b"\xC3" * (END - TAKEN))
    res.ok("nothing outside of the card's memory was written by it", d.bytes(0, FROM) == bytes(FROM) and not any(d.bytes(135168, TAKES - 135168)) and not any(d.bytes(END, d.SIZE - END)))
    card.close()


# ---- A card that is made up.

class Odd:
    """A card of registers only, which does as it is told but for `faults`. It keeps what was written, in order."""
    def __init__(self, *faults):
        self.faults, self.r, self.puts = faults, {CTRL: 0x40, TAKE_RING + 0x28: 1 << 25, SEND_RING + 0x28: 1 << 25}, []

    def get(self, r):
        if "gone" in self.faults:
            return 0xFFFFFFFF
        v = self.r.get(r, 0)
        if r == STATUS:
            v = 0x83 | (0 if self.r[CTRL] & 4 and "master" not in self.faults else 1 << 19)
        if r == 0x10:
            v = 1 << 9
        if r == 0x20:
            v = 1 << 28
        if r == RCTL and "filter" in self.faults:
            v &= ~8
        return v

    def put(self, r, v):
        self.puts.append((r, v))
        if r in (TAKE_RING + 0x28, SEND_RING + 0x28):
            off = "take ring" if r < SEND_RING else "send ring"
            if off in self.faults:
                v |= 1 << 25
            if "never on" in self.faults and v >> 25 & 1:
                v &= ~(1 << 25)
        self.r[r] = v
        if r == CTRL and v >> 26 & 1:
            # A real card forgets its registers now; the reset is over at once, or never.
            self.r = {CTRL: 0x40 | (1 << 26 if "reset" in self.faults else 0)}


def driver_broken(res, d):
    print("== The compiled driver on a card that is made up ==")
    marks = b"\xC3" * (END - TAKES)

    def running(role=TRUNK):
        card = Odd()
        d.new(card)
        good = d.take_role(role, IGB) == 1
        return card, good, d.generation()
    card, good, g = running()
    res.ok("one without a fault starts, as a trunk and as NAT", good and running(NAT)[1])
    order = [i for i, (r, v) in enumerate(card.puts) if r == CTRL and v >> 26 & 1]
    first = card.puts[:order[0]]
    res.ok("before the reset both rings are told to be off, and the card to reach for no memory", (TAKE_RING + 0x28, 0) in first and (SEND_RING + 0x28, 0) in first and (RCTL, 0) in first and any(r == CTRL and v & 4 for r, v in first))
    for fault, what in (("take ring", "its ring to receive stays on"), ("send ring", "its ring to send stays on"), ("master", "it never says that it reaches for no memory"), ("reset", "its reset never ends"), ("gone", "it is gone, and all bits are ones")):
        card, good, g = running()
        d.store(TAKES, marks)
        card.faults = (fault,)
        said = d.stop()
        res.ok(f"{what}: the stop says no", good and said == 0 and d.look() == 0 and not d.free(), f"state {d.word(STATE).value % 65536:#x}")
        n = len(card.puts)
        card.faults = ()
        got = [d.take_role(r, IGB) for r in (NAT, ACCESS, TRUNK)], d.role(NAT), d.works(), d.take(TO), d.take_wide(TO, d.generation()), d.out_wide(frame(100, FAR, WEB), d.generation())
        d.store(FROM, frame(100, FAR, WEB))
        d.give(FROM, 100)
        res.ok("  and it gets no role again, no register is written, and its buffers stay as they are", got == ([0, 0, 0], 0, 0, 0, 0, 0) and len(card.puts) == n and d.bytes(TAKES, END - TAKES) == marks)
        res.ok("  though a later stop may tell the truth", d.stop() == 1 and d.look() == 0 and d.take_role(NAT, IGB) == 0)
        card, good, g = running()
        d.store(TAKES, marks)
        card.faults = (fault,)
        res.ok("  the same at a change of the role: it has none, and the rings are not used again", d.take_role(ACCESS, IGB) == 0 and d.look() == 0 and d.bytes(TAKES, END - TAKES) == marks and d.take_role(ACCESS, IGB) == 0)
        d.new(Odd(fault))
        res.ok("  and at the start: the firmware's card is not taken over", d.works() == 0 and d.look() == 0 and not any(d.bytes(TAKES, END - TAKES)))
    card, good, g = running()
    card.faults = ("never on",)
    res.ok("its rings do not start: it has no role, but stopped, and may start later", d.take_role(NAT, 0) == 0 and d.look() == 2 and d.free() == 0 and (setattr(card, "faults", ()) or d.take_role(NAT, 0) == 1))
    card, good, g = running(NAT)
    card.faults = ("filter",)
    res.ok("it does not take frames for any address: it is no trunk", d.take_role(TRUNK, IGB) == 0 and d.look() == 2)
    # What the card can say of a frame. DD is bit 0, EOP bit 1, VP bit 3, and the length is from bit 32 on.
    def came(*parts, role=TRUNK):
        card, _, g = running(role)
        for i, (state, f) in enumerate(parts):
            d.store(TAKEN + 2048 * i, f)
            d.store(TAKES + 16 * i, struct.pack("<QQ", 0, state | len(f) << 32))
        got = d.all_wide(g) if role else d.all_nat()
        given = [struct.unpack("<QQ", d.bytes(TAKES + 16 * i, 16)) for i in range(len(parts))]
        if given != [(d.BUFFER + TAKEN + 2048 * i, 0) for i in range(len(parts))] or card.r[TAKE_RING + 0x18] != len(parts) - 1:
            res.ok("each place is the card's again", False, given)
        return got
    a, b, small = frame(1518, WEB, FAR, 10), frame(1514, WEB, FAR), frame(60, WEB, FAR)
    res.ok("whole ones are taken", came((3, a), (3, b), (3, small)) == [a, b, small])
    res.ok("so are those with a wrong checksum inside, which is not the card's to judge", came((3 | 1 << 29, small), (3 | 1 << 30, b)) == [small, b])
    for at in (24, 25, 26, 28, 31):
        res.ok(f"one with the error in bit {at} is dropped, and the next taken", came((3 | 1 << at, a), (3, small)) == [small] and came((3 | 1 << at, b), (3, small), role=NAT) == [small])
    res.ok("one whose tag was taken out (VP) is dropped", came((3 | 8 | 10 << 48, b), (3, small)) == [small])
    res.ok("1515 to 1518 bytes without a tag, 1519 with one and 13 are dropped", came(*[(3, x) for x in (frame(1515, WEB, FAR), frame(1518, WEB, FAR), frame(1518, WEB, FAR, kind=0x88A8), frame(1519, WEB, FAR, 10), a[:13], small)]) == [small])
    part = R.randbytes(2048)
    res.ok("of one in two, three or 63 buffers no part is taken, also if the last looks like a frame", came((1, part), (3, small), (3, a)) == [a] and came((1, part), (1, part), (3, small), (3, a)) == [a] and came(*[(1, part)] * 62, (3, small), (3, a)) == [a])
    res.ok("  nor if the first looks like one", came((1, small), (3, small), (3, a)) == [a] and came((1, b), (3, small), (3, b), role=NAT) == [b])
    res.ok("  the same as NAT", came((1, part), (3, small), (3, b), role=NAT) == [b] and came(*[(1, part)] * 62, (3, small), (3, b), role=NAT) == [b])
    card, _, g = running()
    d.store(TAKEN, part)
    d.store(TAKES, struct.pack("<QQ", 0, 1 | 2048 << 32))
    one = d.all_wide(g)
    d.store(TAKEN + 2048, small)
    d.store(TAKES + 16, struct.pack("<QQ", 0, 3 | 60 << 32))
    two = d.all_wide(g)
    res.ok("  and if the last comes only later", one == [] and two == [])
    card, _, g = running()
    d.store(TAKES, struct.pack("<QQ", 0, 1 | 2048 << 32))
    d.all_wide(g)
    d.take_role(ACCESS, IGB)
    d.store(TAKEN, small)
    d.store(TAKES, struct.pack("<QQ", 0, 3 | 60 << 32))
    res.ok("  but the first after a new start is one", d.all_wide(d.generation()) == [small])
    card, _, g = running()
    sent = [d.out_wide(frame(1518, FAR, WEB, 10), g) for _ in range(65)]
    words = [struct.unpack("<QQ", d.bytes(SENDS + 16 * i, 16)) for i in range(N)]
    res.ok("64 frames fill the ring, and the 65th is refused", sum(sent) == 64 and not sent[64] and d.free() == 0)
    res.ok("each descriptor names its own buffer, 1518 bytes, and asks for no tag", words == [(d.BUFFER + SENT + 2048 * i, 0x2B300000 + 1518 + (1518 << 46)) for i in range(N)])


# ---- ratvisor itself, in QEMU.

def ones(data):
    data += b"\0" * (len(data) % 2)
    s = sum(struct.unpack(f">{len(data) // 2}H", data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


class Outside(threading.Thread):
    """The network on the peer's side: a router at 192.0.2.1 with DHCP and ARP, and a program that answers UDP there."""
    IP, LEASE = bytes((192, 0, 2, 1)), bytes((192, 0, 2, 15))

    def __init__(self, peer):
        super().__init__(daemon=True)
        self.peer, self.frames, self.udp, self.over = peer, [], [], threading.Event()

    def run(self):
        while not self.over.is_set():
            for f in self.peer.get(0.1, 1):
                self.frames.append(f)
                kind = f[12:14]
                if kind == b"\x08\x06" and f[20:22] == b"\0\1" and f[38:42] == self.IP:
                    self.peer.send(f[6:12] + FAR + f[12:20] + b"\0\2" + FAR + self.IP + f[22:32] + bytes(18))
                elif kind == b"\x08\x00" and f[23] == 17:
                    self.heard(f)

    def packet(self, port, to, to_port, data, target=None):
        udp = struct.pack(">HHHH", port, to_port, 8 + len(data), 0) + data
        head = bytearray(struct.pack(">BBHHHBBH", 0x45, 0, 20 + len(udp), 0, 0x4000, 64, 17, 0) + self.IP + to)
        struct.pack_into(">H", head, 10, ones(bytes(head)))
        return (target or MAC) + FAR + b"\x08\x00" + bytes(head) + udp

    def heard(self, f):
        port, to = struct.unpack(">HH", f[34:38])
        data = f[42:34 + struct.unpack(">H", f[38:40])[0]]
        if to == 67:
            at, kind = 240, 0
            while at < len(data) and data[at] != 255:
                if data[at] == 53:
                    kind = data[at + 2]
                at += 1 if data[at] == 0 else 2 + data[at + 1]
            answer = bytearray(data[:240])
            answer[0], answer[16:20], answer[20:24] = 2, self.LEASE, self.IP
            answer += bytes((53, 1, 2 if kind == 1 else 5, 54, 4)) + self.IP + bytes((51, 4, 0, 1, 81, 128, 1, 4, 255, 255, 255, 0, 3, 4)) + self.IP + bytes((6, 4)) + self.IP + b"\xff"
            self.peer.send(self.packet(67, b"\xff" * 4, 68, bytes(answer).ljust(300, b"\0"), ALL))
        elif f[30:34] == self.IP:
            self.udp.append((f, port, to, data))
            if to == 7:
                self.peer.send(self.packet(7, f[26:30], port, data[::-1]))

    def wait(self, what, seconds=30):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if got := what():
                return got
            time.sleep(0.05)
        return None


def demo():
    spec = importlib.util.spec_from_file_location("shell_demo", f"{ROOT}/tools/shell-demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# In a machine: sends 1452 bytes of its own to the program outside, and shows what comes back; then waits for some from there. What each `send`
# gave is in SENT: the number of bytes, or the error's number with a minus (-101: the machine knows no way there).
ASK = ("perl -MSocket -e 'socket(S,2,2,0);bind(S,sockaddr_in({port},INADDR_ANY));$d=\"{mark}\"x{times};$t=sockaddr_in(7,inet_aton(\"192.0.2.1\"));"
       "for(1..5){{$n=send(S,$d,0,$t);push @s,defined $n?$n:-$!;$r=\"\";vec($r,fileno(S),1)=1;if(select($r,undef,undef,2)){{recv(S,$b,2000,0);last}}}}"
       "print \"SENT \",join(\",\",@s),\"\\n\";print \"BACK\",$b eq reverse($d)?\"-whole-\":\"-wrong-\",length($b),\"-\\n\";"
       "recv(S,$b,2000,0);print \"IN-\",length($b),\"-\",unpack(\"%32C*\",$b),\"-\\n\"'")

# In a machine, with what Ubuntu Base has: its time since the start, routes, neighbours, addresses, what its card counted, and what the program
# that gives it its address said.
NETWORK = ("for f in uptime net/route net/arp net/fib_trie net/dev; do echo \"== $f\"; cat /proc/$f; done; echo == helper; cat /run/ratvisor-clone-id.log; echo NETWORK''-END")


def network(text):
    """What `NETWORK` gave, in one line."""
    part = {p.split("\n", 1)[0]: p.split("\n", 1)[1] for p in re.split(r"^== ", text.replace("\r", ""), flags=re.M)[1:]}
    dotted = lambda word: ".".join(str(b) for b in bytes.fromhex(word)[::-1])
    routes = [r.split() for r in part["net/route"].splitlines()[1:] if r.strip()]
    first = [dotted(r[2]) for r in routes if r[1] == "00000000" and r[2] != "00000000"]
    near = [f"{n[0]} is at {n[3]} ({n[2]})" for n in (r.split() for r in part["net/arp"].splitlines()[1:]) if len(n) > 3]
    own = sorted(set(re.findall(r"\|-- (\S+)\n\s+/32 host LOCAL", part["net/fib_trie"])) - {"127.0.0.1"})
    card = next(([int(x) for x in l.split(":")[1].split()] for l in part["net/dev"].splitlines() if re.match(r"\s*e\w+:", l)), None)
    helper = part["helper"].split("NETWORK-END")[0].strip().replace("\n", " | ")
    return (f"{part['uptime'].split()[0]} s after its start: address {', '.join(own) or 'none'}; default route {', '.join(first) or 'NONE'}; neighbours {', '.join(near) or 'none'}; "
            + (f"its card sent {card[9]} and got {card[1]}, dropped {card[11]} and {card[3]}" if card else "no card") + f"; its helper: {helper or 'nothing'}")


class Inside:
    """What the machines' cards have in their rings, seen from outside while all runs: QEMU's memory is read, and nothing is written there and nobody
    stopped, so ratvisor and its machines are what they are without this. A machine's driver puts a frame in the ring, ratvisor takes it and says so
    there: how many of each is exact, but for what `gaps` says. What a frame was (`frame`) is known only if ratvisor had not taken it when it had been
    read: until then its place and its memory are not the driver's to use again. One that was taken by then may read as a later one, which the driver
    writes there before it says so, and no later look can tell. So `frame` has nothing then, and `read` has what was there, which proves nothing. If the
    next one is in the ring by the next look, that is seen, and `read` has nothing either; for what ratvisor gave a machine it is not looked for. A ring that is gone at any look leaves a hole. One that began anew between two looks is
    seen by its place or its counts; if it is where the old one was and its counts could be the old one's, it is not seen. So that a frame was not seen
    never proves that there was none. tools/test-net-uplink.py has a driver and a ratvisor that go on between any two reads."""
    WORDS, LONG = 24576, 64                                                     # VM_WORDS in rv_vm, and how many a machine has
    FROM, TO = 25, 20                                                           # its rings, as rv_vm calls them (SENT, NET), and where their pages are
    RINGS, STATUS = 32, 41

    def __init__(self, qemu, mem, elf):
        """`qemu` is the process that `launch_shell` started, or one above it; `mem` is in MiB."""
        self.pid = self.below(qemu)
        size, self.low = mem << 20, 0x80000000 if mem << 20 >= 0xB0000000 else mem << 20     # q35 has the rest from 4 GiB on
        there = [int(l.split("-")[0], 16) for l in open(f"/proc/{self.pid}/maps") if (lambda a, b: int(b, 16) - int(a, 16))(*l.split()[0].split("-")) == size]
        if len(there) != 1:
            raise RuntimeError(f"QEMU has {len(there)} parts of {size:#x} bytes")
        self.ram, self.mem = there[0], os.open(f"/proc/{self.pid}/mem", os.O_RDONLY)
        names = {l.split()[2]: int(l.split()[0], 16) for l in subprocess.run(["nm", elf], capture_output=True, text=True, check=True).stdout.splitlines() if l[0] != " " and len(l.split()) == 3}
        self.words, self.ranges = names["shared_words"], names["vm_ranges"]
        self.begin()
        self.thread = threading.Thread(target=self.watch, daemon=True)
        self.thread.start()

    def begin(self):
        self.over, self.log, self.seen, self.marks, self.failed, self.lock = threading.Event(), [], {}, [], None, threading.Lock()
        self.fresh, self.gaps = {}, {}                                          # what the last look read of each ring; where the counts have a hole
        self.good, self.whole, self.half = {}, threading.Lock(), False          # how many looks read a machine's ring for sending; held for a look; one is not over

    @staticmethod
    def below(pid):
        """The QEMU among a process and those that it started."""
        todo = [pid]
        while todo:
            pid = todo.pop()
            if open(f"/proc/{pid}/comm").read().startswith("qemu-system"):
                return pid
            todo += map(int, open(f"/proc/{pid}/task/{pid}/children").read().split())
        raise RuntimeError("no QEMU")

    def at(self, where, n):
        return os.pread(self.mem, n, self.ram + (where if where < self.low else where - (1 << 32) + self.low))

    def u64(self, where):
        return struct.unpack("<Q", self.at(where, 8))[0]

    def ring(self, vm, which):
        """Where a machine's ring is, or nothing while its driver has none."""
        base, size = struct.unpack("<QQ", self.at(self.ranges + 16 * vm, 16))
        word = lambda n: self.u64(self.words + 8 * (self.WORDS + vm * self.LONG + n))
        rings = word(which + self.RINGS) % (1 << 32) * 4096
        return (base, base + rings) if size and word(self.STATUS) >> 2 & 1 and 0 < rings <= size - 8192 else None

    def frame(self, base, rings, head, most=64):
        """The first bytes of a frame, after the driver's ten."""
        got, n = b"", head % 128
        for _ in range(18):
            at, long, flags, after = struct.unpack("<QIHH", self.at(rings + 16 * n, 16))
            got += self.at(base + at, min(long, most + 10 - len(got)))
            if len(got) >= most + 10 or not flags & 1:
                break
            n = after % 128
        return got[10:]

    def place(self, rings, n):
        """The first descriptor of the machine's frame `n`; and all that it has: its descriptors, and the memory that they say."""
        head = struct.unpack("<H", self.at(rings + 2052 + n % 128 * 2, 2))[0] % 128
        has, d = set(), head
        for _ in range(18):
            where, _, flags, after = struct.unpack("<QIHH", self.at(rings + 16 * d, 16))
            has |= {("descriptor", d), ("memory", where)}
            if not flags & 1:
                break
            d = after % 128
        return head, has

    def hole(self, vm, why):
        with self.lock:
            self.gaps.setdefault(vm, why)

    def look(self):
        with self.whole:
            self.half = True
            self.look_once()
            self.half = False

    def look_once(self):
        now = time.time()
        for vm in range(2):
            for which in (self.FROM, self.TO):
                there = self.ring(vm, which)
                if there is None:
                    if (vm, which) in self.seen:
                        self.hole(vm, "its ring was gone, and what came before that may not have been seen")
                    continue
                base, rings = there
                # First how many were taken, and then how many were put in: so whatever was taken by the first is among the second.
                used = struct.unpack("<H", self.at(rings + 4098, 2))[0]
                put = struct.unpack("<H", self.at(rings + 2050, 2))[0]
                if (put - used) % 65536 > 128:                                  # the driver began the ring anew in between, and the next look may not show it
                    self.hole(vm, "the counts of a ring did not fit")
                    continue
                was = self.seen.get((vm, which))
                if was is None or was[0] != rings or (put - was[1]) % 65536 > 128 or (used - was[2]) % 65536 > 128:         # it is new, or began anew
                    if was is not None or put > 128:
                        self.hole(vm, "a ring began anew, or went on too fast")
                    was = (rings, 0, 0) if put <= 128 else (rings, put, used)
                    with self.lock:
                        self.log = [e for e in self.log if (e["vm"], e["which"]) != (vm, which)]
                    self.fresh.pop(vm, None)
                a, b = was[1], was[2]
                if which == self.FROM:
                    new = []
                    while a != put:
                        head, has = self.place(rings, a)
                        new.append((dict(vm=vm, which=which, n=a, put=now, taken=None, read=self.frame(base, rings, head)), has))
                        a = (a + 1) % 65536
                    # What ratvisor has not taken by now was not the driver's to use again while it was read. The others may be: those that came
                    # meanwhile count too, and any of them may be where an earlier one was.
                    still = struct.unpack("<H", self.at(rings + 4098, 2))[0] if new else a
                    maybe = [(e, has) for e, has in new if (e["n"] - still) % 65536 >= 128]
                    for e, _ in new:
                        e["frame"] = e["read"] if (e["n"] - still) % 65536 < 128 else b""
                    after, then = [], struct.unpack("<H", self.at(rings + 2050, 2))[0] if new else a
                    while a != then and len(after) <= 128:
                        after.append(self.place(rings, a)[1])
                        a = (a + 1) % 65536
                    a = put
                    with self.lock:
                        # And so may those of this look be where one of the last look was, whose reading they had begun to disturb.
                        for e, has in self.fresh.get(vm, []):
                            if any(has & h for h in [h for _, h in new] + after):
                                e["read"] = b""
                        for k, (e, has) in enumerate(new):
                            if (e, has) in maybe and any(has & h for h in [h for _, h in new[k + 1:]] + after):
                                e["read"] = b""
                            self.log.append(e)
                    self.fresh[vm] = maybe
                    while b != used:
                        with self.lock:
                            mine = [e for e in self.log if (e["vm"], e["which"], e["n"]) == (vm, which, b) and e["taken"] is None]
                            for e in mine:
                                e["taken"] = now
                        if not mine:
                            self.hole(vm, "ratvisor took a frame that was not seen")
                        b = (b + 1) % 65536
                else:
                    a = put
                    while b != used:
                        f = self.frame(base, rings, struct.unpack("<I", self.at(rings + 4100 + b % 128 * 8, 4))[0])
                        with self.lock:
                            self.log.append(dict(vm=vm, which=which, n=b, put=now, taken=now, frame=b"", read=f))
                        b = (b + 1) % 65536
                self.seen[vm, which] = (rings, a, b)
                if which == self.FROM:
                    self.good[vm] = self.good.get(vm, 0) + 1

    def known(self, vm, wait=2):
        """The machine's frames, how many ratvisor gave it, and why the looks at its ring may have missed some, or nothing: all of one moment, between
        two looks, and after two more that read this machine's own ring."""
        end, good = time.monotonic() + wait, self.good.get(vm, 0)
        read = lambda: self.good.get(vm, 0) >= good + 2
        while not read() and self.failed is None and time.monotonic() < end:
            time.sleep(0.002)
        with self.whole:
            return self.sent(vm), len(self.given(vm)), [why for why in (
                f"the look inside ended: {self.failed or 'in the middle'}" if self.failed or self.half else "" if read() else "its ring could not be read now",
                self.gaps.get(vm, "")) if why]

    def watch(self):
        try:
            while not self.over.is_set():
                self.look()
                time.sleep(0.002)
        except Exception as e:                                                  # QEMU ended, or it is not as this knows it: that is said, and `live` goes on
            if not self.over.is_set():
                self.failed = repr(e)

    def sent(self, vm, reads=lambda f: True):
        """The frames that the machine's driver put in its ring; or those that read like that, known or not."""
        with self.lock:
            return [dict(e) for e in self.log if e["vm"] == vm and e["which"] == self.FROM and reads(e["read"])]

    def given(self, vm):
        """Those that ratvisor put in."""
        with self.lock:
            return [dict(e) for e in self.log if e["vm"] == vm and e["which"] == self.TO]

    def waits(self, vm):
        """How long the router's answer took, for each time that the machine asked who has its address; None if ratvisor has not taken it."""
        router = bytes((10, 213, vm, 1))
        return [None if e["taken"] is None else e["taken"] - e["put"] for e in self.sent(vm, lambda f: asks_for(f, router))]

    def write(self, path, start):
        with open(path, "w") as f:
            for e in sorted(self.sent(0) + self.sent(1) + self.given(0) + self.given(1) + self.marks, key=lambda e: e["put"]):
                if "mark" in e:
                    f.write(f"{e['put'] - start:9.3f} -- {e['mark']}\n")
                    continue
                f.write(f"{e['put'] - start:9.3f} vm {e['vm']} " + (f"sent {'and it was never taken' if e['taken'] is None else 'taken after %.1f ms' % ((e['taken'] - e['put']) * 1000)}" if e["which"] == self.FROM else "got")
                        + f" #{e['n']}: {spoken(e['read'])}{' (or not: its place was free again when it was read)' if e['read'] and not e['frame'] else ''}\n")

    def close(self):
        self.over.set()
        self.thread.join()
        os.close(self.mem)


class Late(threading.Thread):
    """Makes ratvisor's router answer the second machine late, as a processor that is busy for a second does: QEMU's thread of the first processor,
    which has ratvisor's shell and its network, stands still, and all others go on. It begins while the machine's helper (guest/clone-id) asks three times,
    0.25 s apart, whether its address is free, so half a second before it is needed, and ends when it has asked for its router three times in 0.75 s and given up."""
    SEIZE, INTERRUPT, DETACH, ALL_THREADS = 0x4206, 0x4207, 17, 0x40000000

    def __init__(self, inside, thread, vm=1):
        super().__init__(daemon=True)
        self.inside, self.id, self.vm, self.stood, self.failed = inside, thread, vm, 0, None
        self.own, self.router = bytes((10, 213, vm, 2)), bytes((10, 213, vm, 1))

    def trace(self, what):
        LIBC.ptrace.argtypes = [ctypes.c_long, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p]
        LIBC.ptrace.restype = ctypes.c_long
        if LIBC.ptrace(what, self.id, None, None) < 0:
            raise OSError(ctypes.get_errno(), "ptrace: " + os.strerror(ctypes.get_errno()))

    def count(self, ip):
        return self.inside.sent(self.vm, lambda f: asks_for(f, ip))

    def until(self, what, seconds):
        end = time.monotonic() + seconds
        while not (got := what()) and time.monotonic() < end and not self.inside.over.is_set():
            time.sleep(0.002)
        return got

    def run(self):
        try:
            if not self.until(lambda: len(self.count(self.own)) >= 2, 120):
                raise RuntimeError("the machine never asked whether its address is free")
            self.trace(self.SEIZE)                                              # the thread that began it ends it: that is this one
            try:
                self.trace(self.INTERRUPT)
                os.waitpid(self.id, self.ALL_THREADS)
                began = time.monotonic()
                asked = self.until(lambda: len(self.count(self.router)) >= 3, 5)
                time.sleep(0.4)
                self.stood = time.monotonic() - began
            finally:
                self.trace(self.DETACH)
            if not asked:
                raise RuntimeError("the machine did not ask three times for its router")
        except (OSError, RuntimeError) as e:
            self.failed = repr(e)


class Named:
    """`Results`, with a word before each name."""
    def __init__(self, res, word):
        self.res, self.word, self.out, self.seen = res, word, res.out, res.seen

    def ok(self, name, *more):
        return self.res.ok(f"{self.word}: {name}", *more)

    def block(self, name, why):
        self.res.block(f"{self.word}: {name}", why)


def asks_for(f, ip):
    return f[12:14] == b"\x08\x06" and f[20:22] == b"\0\1" and f[38:42] == ip


def spoken(f):
    ip = lambda at: socket.inet_ntoa(f[at:at + 4])
    if not f:
        return "not known, as the next one was in its place when it was read"
    if f[12:14] == b"\x08\x06" and len(f) >= 42:
        return f"ARP {'who has' if f[21] == 1 else 'answer to'} {ip(38)}, from {ip(28)} at {f[22:28].hex(':')}"
    if f[12:14] == b"\x08\x00" and len(f) >= 38:
        ports = " ports %d to %d" % struct.unpack(">HH", f[34:38]) if f[23] in (6, 17) else ""
        return f"IPv4 {ip(26)} to {ip(30)}, protocol {f[23]}{ports}, {struct.unpack('>H', f[16:18])[0]} bytes"
    return f"type {f[12:14].hex()} from {f[6:12].hex(':')} to {f[:6].hex(':')}"


def whereabouts(inside, vm, port, sent, wire):
    """Where a machine's packets to the program outside are: what `send` gave, how many the ring had, how many ratvisor took, and how many are on the wire.
    If none is there, it says where they were lost only as far as that is proved: by `send`, which refused each one; or by frames in the ring that are
    certain to be some of those that `send` took (`Inside`), whatever else was there. Where the others were lost is not known, and why is said: that
    they were not seen in the ring proves nothing. ratvisor does not count what it drops of a private machine."""
    said = [int(n) for n in sent.split(",") if n] if sent is not None else None
    good = None if said is None else sum(n == 1452 for n in said)
    none = said is not None and all(n < 0 for n in said)                        # also if it was never called
    text = f"send took {'nobody knows how many' if good is None else good}" + "".join(f", {said.count(n)} refused with {os.strerror(-n)!r}" for n in sorted({n for n in said or [] if n < 0}))
    ours = lambda f: f[12:14] == b"\x08\x00" and f[23] == 17 and f[30:38] == Outside.IP + struct.pack(">HH", port, 7)
    mine, like, why = [], 0, ["the ring was not seen"]
    if inside is not None:
        every, given, why = inside.known(vm)
        mine, like = [e for e in every if ours(e["frame"])], sum(not e["frame"] and ours(e["read"]) for e in every)
        text += f"; {len(mine)} in the ring for certain, {sum(e['taken'] is not None for e in mine)} of them taken by ratvisor"
        text += f", and {like} that may be another" if like else ""
    text += f"; {wire} on the wire"
    took = sum(e["taken"] is not None for e in mine)
    if not wire:
        if none and not mine and not like:
            text += "; LOST in the machine: it refused each send" if said else "; LOST in the machine: it never called send"
        elif none:
            text += "; WHERE they were lost is not known: send took none, and the ring has some"
        elif why:
            text += "; WHERE they were lost is not known"
        elif not mine or not good or len(mine) > good:
            text += "; WHERE they were lost is not known: " + ("the ring has more than send took" if mine else "none was seen in the ring for certain")
        elif len(mine) < good:
            text += f"; LOST in part: {took} after ratvisor took them, {len(mine) - took} in the ring; WHERE the other {good - len(mine)} of {good} were lost is not known"
        elif not took:
            text += "; LOST in the ring: ratvisor has taken none by now"
        elif took == good:
            text += "; LOST after ratvisor took them: in it, or between it and the card"
        else:
            text += f"; LOST in part in the ring, and {took} after ratvisor took them"
    if inside is not None:
        text += f". Of all its {len(every)} frames ratvisor took {sum(e['taken'] is not None for e in every)}, and it gave the machine {given}"
        late = sum(not e["frame"] for e in every)
        why = why + ([f"{late} of them had been taken before they were read, so what they were is not certain"] if late else [])
    return text + "".join(f"; {w}" for w in why)


def typed(ask):
    """Whether this build's shell does what it is told of switches: it may list the commands and not have them yet."""
    said = ask("net unuplink")                                                  # which changes nothing here, for there is no uplink
    return "cannot do that yet" not in said and "help" not in said


# ---- Linux in the machines.

# In a machine: `take SECONDS` notes each frame of the type 88b5 that comes, with the tag that it had; `send TO SOURCE TAG BYTES SEED` sends one.
FRAMES = r"""use strict; use warnings;
my ($card) = grep { $_ ne "lo" } map { s{.*/}{}r } glob "/sys/class/net/e*";
open(my $i, "<", "/sys/class/net/$card/ifindex"); my $index = <$i> + 0;
my $type = $ARGV[0] eq "send" && $ARGV[3] ne "none" ? 0x8100 : 3;
socket(my $s, 17, 3, unpack("S", pack("n", $type))) or die "socket: $!";
bind($s, pack("S n i x12", 17, $type, $index)) or die "bind: $!";
my $what = shift;
if ($what eq "take") {
    setsockopt($s, 263, 8, pack("i", 1)) or die "auxdata: $!";
    open(my $o, ">", "/tmp/got") or die; select($o); $| = 1; select(STDOUT);
    my $end = time + shift; my $count = 0;
    while (time < $end) {
        my $r = ""; vec($r, fileno($s), 1) = 1;
        next unless select($r, undef, undef, 0.5);
        my $data = "\0" x 4096; my $more = "\0" x 256; my $who = "\0" x 32;
        my $iov = pack("P Q", $data, 4096);
        my $h = pack("P Q P Q P Q Q", $who, 32, $iov, 1, $more, 256, 0);
        my $n = syscall(47, fileno($s), $h, 0);
        next if $n < 14;
        my $frame = substr($data, 0, $n);
        my ($status, undef, undef, undef, undef, $tci, $tpid) = unpack("L L L S S S S", substr($more, 16, 20));
        next if unpack("n", substr($frame, 12, 2)) != 0x88b5 || ord(substr($who, 10, 1)) == 4;
        my $tag = $status & 0x10 ? sprintf("%04x", $tci) : "none";
        print $o join(" ", $n, $tag, unpack("H12 H12", $frame)), "\n";
        open(my $f, ">", sprintf("/tmp/frame.%03d", $count++)); print $f substr($frame, 14); close $f;
    }
} else {
    my ($to, $source, $tag, $size, $seed) = @ARGV;
    my $body = join "", map { chr(($_ * 7 + int($_ / 251) + $seed) % 256) } 0 .. $size - 1;
    my $frame = pack("H12 H12", $to, $source) . ($tag eq "none" ? "" : pack("n H4", 0x8100, $tag)) . pack("n", 0x88b5) . $body;
    defined(send($s, $frame, 0)) ? print "sent ", length($frame), "\n" : print "refused: $!\n";
}
"""
# `serve PORT` takes a million bytes over TCP and says if they are the right ones; `send TO PORT` sends them.
STREAM = r"""use strict; use warnings; use Socket; $| = 1;
my $data = join "", map { chr(($_ * 13 + int($_ / 256)) % 256) } 0 .. 999999;
socket(my $s, AF_INET, SOCK_STREAM, 0); setsockopt($s, SOL_SOCKET, SO_REUSEADDR, 1);
if ($ARGV[0] eq "serve") {
    bind($s, pack_sockaddr_in($ARGV[1], INADDR_ANY)) or die "bind: $!"; listen($s, 5);
    while (my $peer = accept(my $a, $s)) {
        my ($all, $part) = ("", ""); $all .= $part while sysread($a, $part, 65536);
        my ($port, $who) = unpack_sockaddr_in($peer); print inet_ntoa($who), " ", length($all), " ", $all eq $data ? "same" : "other", "\n";
    }
} else {
    $SIG{ALRM} = sub { print "no answer\n"; exit }; alarm(5);
    connect($s, pack_sockaddr_in($ARGV[2], inet_aton($ARGV[1]))) or do { print "no answer: $!\n"; exit };
    my $at = 0; $at += syswrite($s, $data, 65536, $at) while $at < length $data;
    print "sent $at\n";
}
"""
# Every IPv4 address that the machine has but its own loop, its default router, and its name servers.
WHERE = r"""perl -e 'open F,"/proc/net/fib_trie";while(<F>){$l=$1 if /\|-- (\S+)/;$s{$l}=1 if /host LOCAL/&&$l!~/^127/}open F,"/proc/net/route";while(<F>){@f=split;$g=join ".",reverse unpack "C4",pack "H8",$f[2] if $f[1] eq "00000000"}open F,"/etc/resolv.conf";while(<F>){push @n,$1 if /^nameserver (\S+)/}print join(",",sort keys %s)," ",$g||"none"," ",join(",",@n)||"none","\n"'"""
WORD = r"""perl -MSocket -e 'socket(S,2,2,0);$d="MARK"x363;$t=sockaddr_in(7,inet_aton("192.0.2.1"));for(1..3){send(S,$d,0,$t);$r="";vec($r,fileno(S),1)=1;if(select($r,undef,undef,1)){recv(S,$b,2000,0);last}}print defined $b&&$b eq reverse($d)?"whole":"nothing","\n"'"""


class Guests:
    """Machines with Linux, by their names. One console is on at a time."""

    def __init__(self, sh, names, note=lambda text: None):
        self.sh, self.names, self.note, self.said = sh, names, note, 0
        self.mac = {name: bytes([0x02, 0x72, 0x61, 0x74, 0x76, 0x30 + n]) for n, name in enumerate(names)}

    def line(self, text, timeout=40):
        self.said += 1
        mark = f"{os.getpid()}{self.said:05d}"
        self.sh.io.sendall((f"echo; echo @@1@@{mark}0\n" + text + f"\necho; echo @@$?@@{mark}\n").encode())
        out, _ = self.sh.until_raw(rf"@@\d+@@{mark}\r\n", timeout=timeout)
        out = out[out.rindex(f"{mark}0\r\n") + len(mark) + 3:]
        return re.sub(r"\x1b\[\??[0-9;]*[a-zA-Z]", "", out).replace("\r", "").strip()

    def at(self, name, text, timeout=40):
        self.sh.console_attach(name)
        time.sleep(0.1)
        out = self.line(text, timeout)
        self.sh.console_detach()
        self.note(f"{name}$ {text[:200]}\n{out}\n")
        return out

    def login(self, name):
        self.sh.console_attach(name)
        self.sh.io.sendall(b"\r")
        self.sh.until(r"login: ", timeout=100)
        self.sh.io.sendall(b"root\r")
        self.sh.until(r"assword: ", timeout=30)
        self.sh.io.sendall(b"ubuntu\r")
        self.sh.until_raw(r"root@[\w-]+:~# ", timeout=60)
        self.line("stty -echo; bind 'set enable-bracketed-paste off'; PS1=; PS2=; PROMPT_COMMAND=; dmesg -n 1")
        for file, text in (("frames", FRAMES), ("stream", STREAM)):
            data = base64.b64encode(gzip.compress(text.encode(), 9)).decode()
            for i in range(0, len(data), 900):
                self.line(f"echo {data[i:i + 900]} {'>' if i == 0 else '>>'} /tmp/{file}.b")
            if self.line(f"base64 -d /tmp/{file}.b | gunzip > /tmp/{file}; md5sum < /tmp/{file}")[:32] != hashlib.md5(text.encode()).hexdigest():
                raise RuntimeError(f"{name} has not got {file}")
        self.line(self.WIDE)
        self.sh.console_detach()

    # Its MTU is 1480 as it is told, and these tests are of the largest frames.
    WIDE = """perl -MSocket -e 'my ($c)=map{s{.*/}{}r}glob "/sys/class/net/e*";socket(S,2,2,0);ioctl(S,0x8922,pack("a16 i x20",$c,1500))'"""

    def carrier(self, name):
        return self.at(name, "cat /sys/class/net/e*/carrier 2>&1")

    def where(self, name):
        """Its address, router and name server, once it has an address."""
        return self.at(name, f"for i in $(seq 30); do {WHERE} | tee /tmp/w; grep -q '^[0-9]' /tmp/w && break; sleep 1; done").splitlines()[-1].split(" ")

    def listen(self, name, seconds=300):
        self.at(name, f"(perl /tmp/frames take {seconds} > /tmp/take.log 2>&1 &)")

    def heard(self, name):
        got = self.at(name, "cat /tmp/take.log; [ -s /tmp/got ] && paste -d' ' /tmp/got <(md5sum /tmp/frame.* | cut -c1-32)")
        return [l for l in got.splitlines() if l.strip()]

    def sends(self, name, to, tag, size, seed, source=None):
        line = f"perl /tmp/frames send {to.hex()} {(source or self.mac[name]).hex()} {'none' if tag is None else '%04x' % tag} {size} {seed}"
        said = self.at(name, line)
        if "Message too long" in said:                                          # its network was set up after `login`, with that MTU: nothing was sent
            self.at(name, self.WIDE)
            said = self.at(name, line)
        return said


def body(n, seed):
    return bytes((i * 7 + i // 251 + seed) % 256 for i in range(n))


def marked(to, source, tag, size, seed):
    """The frame that `sends` sends, as it is with that tag."""
    return to + source + (struct.pack(">HH", 0x8100, tag) if tag is not None else b"") + b"\x88\xb5" + body(size, seed)


def noted(to, source, tag, size, seed):
    """What `heard` says of it."""
    return f"{size + 14} {'none' if tag is None else '%04x' % tag} {to.hex()} {source.hex()} {hashlib.md5(body(size, seed)).hexdigest()}"


def bridge(res, tmp):
    """`net uplink`, typed, with four machines at switches; and an independent peer on the wire."""
    print("== net uplink, with four machines ==")
    sd, out = demo(), res.out
    d = tempfile.mkdtemp(prefix="bridge-", dir=tmp)
    peer = Peer(d, f"{out}/bridge-peer.pcap")
    args = [*peer.args(), "-object", f"filter-dump,id=f,netdev=uplink,file={out}/bridge-qemu.pcap", "-qmp", f"unix:{d}/qmp,server=on,wait=off"]
    said = open(f"{out}/bridge-console.txt", "w")
    outside = None
    try:
        with sd.launch_shell(f"{out}/bridge", disk_mib=128, nic=False, smp=6, mem=6144, extra_qemu_args=args, qemu_timeout=420) as (sh, greeting):
            def note(text):
                said.write(text)
                said.flush()

            def ask(line, **more):
                got = sh.ask(line, **more)[0]
                note(f"ratvisor> {line}\n{got}\n")
                return got

            if not typed(ask):
                res.block("net uplink bridges machines, tagged and untagged", "this build's shell has no such command (G2)")
                return
            state = lambda: ask("net status")
            is_open = lambda: re.search(r"uplink\W.*\bopen\b", state()) is not None
            soon = lambda what, seconds=20: any(what() or time.sleep(0.5) for _ in range(seconds * 2))
            names = ["web", "app", "db", "far"]

            def made():
                for line in (*[f"vm create {name} 512 1 0" for name in names], "net switch edge", "net switch other", "net plug web edge 10", "net plug app edge 20",
                             "net trunk db edge 10,20,30", "net plug far other 10"):
                    ask(line)

            made()
            # What is in the way of it.
            got = ask("net uplink edge trunk 10,20")
            res.ok("not without an area to keep it in", got.strip() and not is_open(), repr(got))
            for line in ("net private web", "net private app", "net private db", "net private far", "net unswitch edge", "net unswitch other", *[f"vm delete {name}" for name in names]):
                ask(line)
            ask("stor format", timeout=60)
            made()
            ask("net gateway other 10 10.40.10.1/24 nat")
            res.ok("not beside a gateway with NAT", not is_open() and "gateway" in ask("net uplink edge trunk 10,20").lower() and not is_open())
            ask("net ungateway other 10")
            ask("vm start far")
            got = ask("net uplink edge trunk 10,20")
            res.ok("not while a machine runs", "stop" in got.lower() and not is_open(), repr(got))
            ask("vm stop far")
            for line in ("net uplink edge trunk 10,10", "net uplink edge access 4095", "net uplink none access 10"):
                got = ask(line)
                res.ok(f"refused: {line}", got.strip() and not is_open(), repr(got))
            ask("net uplink edge trunk 10,20")
            res.ok("it is open", soon(is_open), state().strip().splitlines()[-1:])
            got = ask("net uplink edge trunk 10,20")
            res.ok("only one", got.strip() != "" and is_open(), repr(got))
            for name in names:
                ask(f"vm start {name}", timeout=60)
            g = Guests(sh, names, note)
            for name in names:
                g.login(name)
                g.listen(name)
            # The first frame after a driver has set its ring up can be lost: one of another kind goes before those that count.
            for tag in (10, 20):
                peer.send(frame(100, ALL, WEB, tag, 0x88B6))
            time.sleep(1)
            want = {name: [] for name in names}

            def ours():
                return [f for f in peer.get(0.6) if b"\x88\xb5" in (f[12:14], f[16:18])]

            def leaves(what, name, to, tag, size, seed, wire, here={}):
                g.sends(name, to, tag, size, seed)
                exact = [marked(to, g.mac[name], None if wire == "plain" else wire, size, seed)] if wire else []
                res.ok(f"{what}: {'is on the wire, whole' if wire else 'is not on the wire'}", ours() == exact)
                for other, t in here.items():
                    want[other].append(noted(to, g.mac[name], t, size, seed))

            def comes(what, to, tag, size, seed, here, source=WEB, raw=None):
                peer.send(raw or marked(to, source, tag, size, seed))
                res.ok(f"{what}: nothing goes back", ours() == [])
                for other, t in here.items():
                    want[other].append(noted(to, source, t, size, seed))

            def compare(when):
                time.sleep(0.5)
                for name in names:
                    got = g.heard(name)
                    res.ok(f"{when}: {name} has just what is for it, byte for byte", got == want[name], len(got) if got == want[name] else f"{got}, not {want[name]}")

            web, app, db, far = (g.mac[name] for name in names)
            leaves("1514 bytes of web for one outside", "web", FAR, None, 1500, 1, 10)
            leaves("of app", "app", FAR, None, 1500, 2, 20)
            leaves("1518 of db with the tag 20", "db", FAR, 20, 1500, 3, 20)
            leaves("db's tag 30, which the wire has not", "db", FAR, 30, 700, 4, None)
            leaves("the other switch's", "far", FAR, None, 700, 5, None)
            leaves("what is for all", "web", ALL, None, 700, 6, 10, {"db": 10})
            leaves("what is for app, on another VLAN", "web", app, None, 700, 7, None)
            leaves("what is for db", "web", db, None, 1500, 8, None, {"db": 10})
            g.sends("web", FAR, None, 700, 9, source=app)
            res.ok("another's card address: is not on the wire", ours() == [])
            comes("1518 bytes for web", web, 10, 1500, 20, {"web": None})
            comes("for app", app, 20, 1500, 21, {"app": None})
            comes("for db", db, 10, 1500, 22, {"db": 10})
            comes("for all of VLAN 20", ALL, 20, 700, 23, {"app": None, "db": 20})
            comes("for web, on VLAN 20", web, 20, 700, 24, {})
            comes("VLAN 30", ALL, 30, 700, 25, {})
            comes("no tag", ALL, None, 700, 26, {})
            comes("from web's own card", ALL, 10, 700, 27, {}, source=web)
            comes("for the other switch's card", far, 10, 700, 28, {})
            comes("two tags", ALL, 10, 700, 29, {}, raw=ALL + WEB + bytes.fromhex("8100000a81000014") + b"\x88\xb5" + body(700, 29))
            comes("a provider's tag", ALL, 10, 700, 29, {}, raw=ALL + WEB + bytes.fromhex("88a8000a") + b"\x88\xb5" + body(700, 29))
            comes("1519 bytes", ALL, 10, 1501, 29, {})
            comes("for bridges", bytes.fromhex("0180c2000000"), 10, 700, 29, {})
            compare("as a trunk")

            qmp = Qmp(f"{d}/qmp")
            qmp("set_link", name="uplink", up=False)
            res.ok("the cable is out: it is not open", soon(lambda: not is_open()))
            comes("with the cable out", ALL, 10, 700, 30, {})
            leaves("with the cable out, for db", "web", db, None, 700, 31, None, {"db": 10})
            qmp("set_link", name="uplink", up=True)
            res.ok("the cable is in: it opens again by itself, after a new look at the card", soon(is_open, 40))
            comes("after that, for web", web, 10, 1500, 32, {"web": None})
            leaves("after that, from web", "web", FAR, None, 1500, 33, 10)
            compare("after the cable")

            got = ask("net unuplink")
            res.ok("no unuplink while they run", "stop" in got.lower() and is_open(), repr(got))
            for name in names:
                ask(f"vm stop {name}")
            peer.get(0.5)                                                       # what they sent before, over the uplink
            ask("net unuplink")
            outside = Outside(peer)
            outside.start()
            res.ok("without it the card is NAT's, and gets its address", outside.wait(lambda: "192.0.2.15" in ask("net list"), 40))
            ask("net private far")
            ask("vm start far", timeout=60)
            ask("vm start web", timeout=60)
            for name in ("far", "web"):
                g.login(name)
            res.ok("a private machine is outside", g.at("far", WORD.replace("MARK", "far!")) == "whole")
            res.ok("one at the switch is not", g.at("web", WORD.replace("MARK", "web!")) == "nothing")
            seen = {f[6:12] for f in outside.frames}
            res.ok("all that leaves now has the station's address", seen == {MAC}, sorted(x.hex(":") for x in seen))
            ask("vm stop far")
            ask("vm stop web")
            outside.over.set()
            outside.join()
            outside = None

            ask("net uplink edge access 10")
            res.ok("an access port on the wire: it is open", soon(is_open))
            ask("vm start web", timeout=60)
            ask("vm start db", timeout=60)
            for name in ("web", "db"):
                g.login(name)
                g.listen(name)
            peer.send(frame(100, ALL, WEB, None, 0x88B6))
            time.sleep(1)
            peer.get(0.3)
            names = ["web", "db"]
            want = {name: [] for name in names}
            leaves("1514 bytes of web", "web", FAR, None, 1500, 40, "plain")
            leaves("1518 of db lose their tag", "db", FAR, 10, 1500, 41, "plain")
            leaves("db's VLAN 20", "db", FAR, 20, 700, 42, None)
            comes("1514 bytes for web", web, None, 1500, 43, {"web": None})
            comes("for all", ALL, None, 700, 44, {"web": None, "db": 10})
            comes("a tag, though it is the right one", ALL, 10, 700, 45, {})
            compare("as an access port")
            for name in names:
                ask(f"vm stop {name}")
    finally:
        if outside:
            outside.over.set()
            outside.join()
        peer.close()
        said.close()


OTHER = bytes.fromhex("525400820577")


@contextlib.contextmanager
def started(res, tmp, name, area, cards=((MAC, True),), model="igb", served=None):
    """ratvisor with the drive `area`, which outlasts it, and with cards, each on a peer of its own: address, and whether its cable is in from the start.
    With `served`, the socket of a `Drive`, that is the drive, and what the first card did with each frame is in the file `NAME-card.txt`. At the end QEMU is killed as it is."""
    d = tempfile.mkdtemp(prefix="s-", dir=tmp)
    peers, args = [], ["-qmp", f"unix:{d}/qmp,server=on,wait=off", *(["-drive", f"if=none,id=vms,file={area},format=raw"] if not served else
                   ["-blockdev", f"driver=nbd,server.type=unix,server.path={served},node-name=vms"]), "-device", "nvme,drive=vms,serial=scratch"]
    if served:
        args += ["-trace", "e1000e_rx_written_to_guest", "-trace", "e1000e_core_ctrl_sw_reset", "-D", f"{res.out}/{name}-card.txt"]
    for n, (mac, _) in enumerate(cards):
        os.mkdir(f"{d}/{n}")
        peers.append(Peer(f"{d}/{n}", f"{res.out}/{name}-peer{n}.pcap"))
        # Two 82576 do not fit on one bus: each has the places for its virtual functions 16 further on.
        args += ["-device", f"pcie-root-port,id=port{n},chassis={n + 1}", *peers[n].args(model, mac, f"uplink{n}", f",bus=port{n}")]

    def pull():
        q = Qmp(f"{d}/qmp", 60)
        for n, (_, link) in enumerate(cards):
            if not link:
                q("set_link", name=f"uplink{n}", up=False)
        q.s.close()                                                             # it has one at a time
    puller = threading.Thread(target=pull)
    puller.start()
    try:
        with open(f"{res.out}/{name}-console.txt", "w") as said, demo().launch_shell(f"{res.out}/{name}", disk_mib=0, nic=False, smp=4, mem=4096, extra_qemu_args=args, qemu_timeout=240) as (sh, greeting):
            puller.join()

            def note(text):
                said.write(text)
                said.flush()

            def ask(line, **more):
                got = sh.ask(line, **more)[0]
                note(f"ratvisor> {line}\n{got}\n")
                return got

            sh.asked, sh.note, sh.qmp = ask, note, Qmp(f"{d}/qmp")
            pid = struct.unpack("3i", sh.qmp.s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
            try:
                yield sh, peers
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)                                # what waits to be written is lost
    finally:
        puller.join()
        for p in peers:
            p.close()


def warm(g, names):
    """The first frame after a driver has set its ring up can be lost: one of another kind goes before those that count."""
    for name in names:
        g.at(name, "perl -MSocket -e 'socket(S,2,2,0);setsockopt(S,1,6,1);send(S,\"x\",0,sockaddr_in(9,INADDR_BROADCAST))'")
    time.sleep(1)


def way(ask, seconds=20):
    """What `net status` says of the uplink, when it no more waits."""
    for _ in range(seconds * 2):
        lines = [x for x in ask("net status").splitlines() if "uplink" in x]
        if any(re.search(r"\bopen\b|unavailable", x) for x in lines):
            break
        time.sleep(0.5)
    return " ".join(lines)


def joins(f):
    """Whether this is the firmware's own word about its card's own address: that the card listens to the address's group, a multicast listener
    report (MLD), or the question whether another station has the address (a neighbour solicitation for it), both from no address. The firmware sends it at a time of its choice, before ratvisor runs; ratvisor has no such frame, for NAT neither."""
    group = bytes.fromhex("ff0200000000000000000001ff") + f[9:12]
    if len(f) == 78:
        own = b"\xfe\x80" + bytes(6) + bytes([f[6] ^ 2]) + f[7:9] + b"\xff\xfe" + f[9:12]
        return (f[:6] == b"\x33\x33" + group[12:] and f[12:14] == b"\x86\xdd" and f[20] == 58 and f[22:38] == bytes(16) and f[38:54] == group
                and f[54:56] == b"\x87\0" and f[62:78] == own)
    return (len(f) == 86 and f[:6] == b"\x33\x33" + group[12:] and f[12:14] == b"\x86\xdd" and f[20] == 0 and f[22:38] == bytes(16) and f[38:54] == group
            and f[54] == 58 and f[62] == 131 and f[70:86] == group)


def make_area(res, tmp, uplink):
    """A drive with two machines at a switch; and with its uplink."""
    area = f"{tmp}/area-{'with' if uplink else 'without'}.raw"
    subprocess.run([sys.executable, f"{ROOT}/tools/volumes.py", "make", area, "128"], check=True, capture_output=True)
    with started(res, tmp, os.path.basename(area)[:-4], area) as (sh, _):
        ask = sh.asked
        if not typed(ask):
            return None
        ask("stor format", timeout=60)
        for line in ("vm create web 512 1 0", "vm create app 512 1 0", "net switch edge", "net plug web edge 10", "net plug app edge 10", *["net uplink edge trunk 10,20"][:uplink]):
            ask(line)
        if uplink:
            res.ok("made: it is open", re.search(r"\bopen\b", way(ask)) is not None)
    return area


def saved(res, tmp):
    """The uplink that the drive has, on the card that it was made for, and on others."""
    print("== an uplink from the drive ==")
    area = make_area(res, tmp, True)
    if area is None:
        res.block("a saved uplink opens on its own card only", "this build's shell has no such command (G2)")
        return
    for name, what, cards, model, at in (
            ("same", "the same card", ((MAC, True),), "igb", 0),
            ("station", "another station", ((OTHER, True),), "igb", None),
            ("model", "a card that the firmware drives", ((MAC, True),), "virtio-net-pci", None),
            ("later", "two cards, and the later one, which is not the saved one, has the cable", ((MAC, False), (OTHER, True)), "igb", None),
            ("later-own", "two cards, and the later one is the saved one", ((OTHER, False), (MAC, True)), "igb", 1)):
        copy = f"{tmp}/{name}.raw"
        shutil.copyfile(area, copy)
        with started(res, tmp, f"saved-{name}", copy, cards, model) as (sh, peers):
            ask = sh.asked
            said = way(ask)
            res.ok(f"{what}: it is {'unavailable' if at is None else 'open'}", re.search("unavailable" if at is None else r"\bopen\b", said) is not None, repr(said))
            g = Guests(sh, ["web", "app"], sh.note)
            for vm in ("web", "app"):
                ask(f"vm start {vm}", timeout=60)
            for vm in ("web", "app"):
                g.login(vm)
                g.listen(vm, 40)
            for p in peers:
                p.get(0.1)
            warm(g, ("web", "app"))
            g.sends("web", g.mac["app"], None, 700, 1)                          # for the other machine
            g.sends("web", FAR, None, 1500, 2)                                  # for outside
            for p in peers:
                p.send(marked(g.mac["app"], FAR, 10, 1500, 3))
            time.sleep(0.5)
            want = [noted(g.mac["app"], g.mac["web"], None, 700, 1)] + ([] if at is None else [noted(g.mac["app"], FAR, None, 1500, 3)])
            got = g.heard("app")
            res.ok(f"{what}: app has {'only what its neighbour sent' if at is None else 'both frames, whole'}", got == want, len(got) if got == want else f"{got}, not {want}")
            for n, p in enumerate(peers):
                came = [f for f in p.get(1) if f[12:14] == b"\x88\xb5" or f[12:14] == b"\x81\0" and f[16:18] == b"\x88\xb5"]
                came = [f for f in came if f[:6] != ALL]
                res.ok(f"{what}: wire {n} has {'the frame for outside, tagged' if n == at else 'nothing of a machine'}", came == ([marked(FAR, g.mac["web"], 10, 1500, 2)] if n == at else []), len(came))
            if at is None:
                own = {mac for mac, _ in cards}
                sent = [f for n in range(len(peers)) for f in pcap(f"{res.out}/saved-{name}-peer{n}.pcap") if f[6:12] in own and not joins(f)]
                res.ok(f"{what}: and there is no NAT instead", not sent, "; ".join(f[:60].hex() for f in sent[:4]))


class Drive(threading.Thread):
    """A drive that fails when it is told to: an NBD server for the file `path`, whose requests are done one after the other. From `arm` on it
    counts what is written to `sector`, and at the `nth` of these it fails, with that write done or not; and then each request, until `heal`."""
    def __init__(self, where, path, sector):
        super().__init__(daemon=True)
        self.at, self.file, self.sector = where, open(path, "r+b", buffering=0), sector
        self.nth = self.seen = self.refused = 0
        self.done = self.failed = False
        self.door = socket.socket(socket.AF_UNIX)
        self.door.bind(where)
        self.door.listen(4)
        self.start()

    def arm(self, nth, done):
        self.seen, self.done, self.nth = 0, done, nth

    def heal(self):
        self.nth, self.failed = 0, False

    def fails(self, kind, at, data):
        if not self.failed and self.nth and kind == 1 and at <= self.sector * 512 < at + len(data):
            self.seen += 1
            if self.seen == self.nth:
                self.failed = True
                if self.done:
                    self.file.seek(at)
                    self.file.write(data)
        self.refused += self.failed
        return self.failed

    def run(self):
        while True:
            peer = self.door.accept()[0]
            threading.Thread(target=self.serve, args=(peer,), daemon=True).start()

    def serve(self, peer):
        f = peer.makefile("rb")
        def say(option, kind, data=b""):
            peer.sendall(struct.pack(">QIII", 0x3e889045565a9, option, kind, len(data)) + data)
        size = os.fstat(self.file.fileno()).st_size
        with contextlib.suppress(OSError, struct.error, ValueError):
            peer.sendall(b"NBDMAGIC" + b"IHAVEOPT" + struct.pack(">H", 3))
            f.read(4)
            while True:
                _, option, n = struct.unpack(">8sII", f.read(16))
                f.read(n)
                if option == 7:                                                 # GO: what is served, that it can flush, and then the requests
                    say(option, 3, struct.pack(">HQH", 0, size, 5))
                    say(option, 1)
                    break
                say(option, 0x80000001 if option != 2 else 1)
                if option == 2:
                    return
            while True:
                _, _, kind, tag, at, n = struct.unpack(">IHHQQI", f.read(28))
                data = f.read(n) if kind == 1 else b""
                if kind == 2:
                    return
                bad, back = self.fails(kind, at, data), b""
                if not bad and kind < 2:
                    self.file.seek(at)
                    if kind == 1:
                        self.file.write(data)
                    else:
                        back = self.file.read(n)
                peer.sendall(struct.pack(">IIQ", 0x67446698, 5 if bad else 0, tag) + (back if not bad else b""))


def doubt(res, tmp):
    """The drive fails at a cold clone's first or second selector, and it is there then or not, while the way over the uplink is open."""
    print("== a drive that fails while a job writes to it, with an uplink ==")
    first = make_area(res, tmp, True)
    if first is None:
        res.block("an uplink is shut while it is not known what the drive has", "this build's shell has no such command (G2)")
        return
    sys.path.insert(0, f"{ROOT}/tools")
    import volumes
    sector = volumes.Area(first).start + 1
    with started(res, tmp, "doubt-disk", first) as (sh, _):
        sh.asked("vm create disky 256 1 8", timeout=60)
    foreign = lambda peers: [f for f in peers[0].get(1) if f[:6] == FAR]
    for nth, done in ((1, False), (1, True), (2, False), (2, True)):
        what = f"selector {nth}, which is {'' if done else 'not '}on the drive"
        name = f"doubt-{nth}{'d' if done else 'n'}"
        copy = f"{tmp}/{name}.raw"
        shutil.copyfile(first, copy)
        drive = Drive(f"{tmp}/{name}.sock", copy, sector)
        with started(res, tmp, name, copy, served=drive.at) as (sh, peers):
            ask = sh.asked
            res.ok(f"{what}: the way is open first", re.search(r"\bopen\b", way(ask)) is not None)
            g = Guests(sh, ["web", "app"], sh.note)
            for vm in ("web", "app"):
                ask(f"vm start {vm}", timeout=60)
            for vm in ("web", "app"):
                g.login(vm)
                g.listen(vm, 200)
            warm(g, ("web", "app"))
            peers[0].get(0.1)
            g.sends("web", FAR, None, 700, 1)
            peers[0].send(marked(g.mac["app"], FAR, 10, 700, 2))
            res.ok(f"{what}: a frame goes out", foreign(peers) == [marked(FAR, g.mac["web"], 10, 700, 1)])
            drive.arm(nth, done)
            sh.send_keys("vm clone disky copy cold", wait_redraw=True)          # (not `ask`, which waits for the job's end)
            sh.enter()
            for _ in range(20):
                job = ask("vm job")
                if "blocked" in job:
                    break
                time.sleep(0.5)
            res.ok(f"{what}: the job waits for the drive", "blocked" in job and drive.failed, repr(job))
            said = ask("net status")
            res.ok(f"{what}: the way is shut while it does", "unavailable" in said and not re.search(r"uplink.*\bopen\b", said), repr(said))
            peers[0].get(0.1)
            for n in range(3):
                g.sends("web", FAR, None, 700, 10 + n)
                peers[0].send(marked(g.mac["app"], FAR, 10, 700, 20 + n))
            g.sends("web", g.mac["app"], None, 700, 30)
            res.ok(f"{what}: nothing goes out meanwhile", not foreign(peers))
            want = [noted(g.mac["app"], FAR, None, 700, 2), noted(g.mac["app"], g.mac["web"], None, 700, 30)]
            got = g.heard("app")
            res.ok(f"{what}: nothing comes in, and the machines still have each other", got == want, f"{got}, not {want}")
            res.ok(f"{what}: it is still blocked, and still shut", "blocked" in ask("vm job") and "unavailable" in ask("net status"))
            drive.heal()
            for _ in range(60):
                if "no job" in (job := ask("vm job")):
                    break
                time.sleep(0.5)
            res.ok(f"{what}: the drive is there again, and the job ends", "no job" in job, repr(job))
            opened = False
            for _ in range(40):
                if opened := re.search(r"\bopen\b", way(ask, 1)) is not None:
                    break
                time.sleep(0.5)
            res.ok(f"{what}: then the way is open again", opened)
            g.sends("web", FAR, None, 700, 40)
            peers[0].send(marked(g.mac["app"], FAR, 10, 700, 41))
            came = foreign(peers)
            res.ok(f"{what}: what is sent now goes out, and nothing from before", came == [marked(FAR, g.mac["web"], 10, 700, 40)], len(came))
            got = g.heard("app")
            # QEMU's wire keeps what the card did not take, and gives it to the card once it is set up again. So a frame that was sent meanwhile
            # may come now, but only if the card got it after its last reset: each that comes is one that the card wrote since.
            late = [noted(g.mac["app"], FAR, None, 700, 20 + n) for n in range(3)]
            took = open(f"{res.out}/{name}-card.txt").read().rpartition("sw_reset")[2].count("written_to_guest")
            new = got[len(want):]
            res.ok(f"{what}: and comes in, and nothing that the card had before", got[:len(want)] == want and new[-1:] == [noted(g.mac["app"], FAR, None, 700, 41)]
                   and all(x in late for x in new[:-1]) and len(new) == took, f"{got}, and the card wrote {took}")
            listed = ask("vm list")
            res.ok(f"{what}: the clone is {'made' if nth == 2 else 'taken back'}", ("copy: stopped" in listed) == (nth == 2), listed)
        told = subprocess.run([sys.executable, f"{ROOT}/tools/inventory.py", "check", copy], capture_output=True, text=True)
        res.ok(f"{what}: the inventory is in order, with nothing pending", told.returncode == 0 and "pending" not in told.stdout, told.stdout + told.stderr)
        os.remove(copy)


def cut(res, tmp):
    """QEMU is killed around the uplink's three steps: the card is looked at, the graph is written, the way opens. The drive takes 50 writes a
    second, and what is kept is some 260 of them: so most of the moments are in the middle of that, and the last is after it."""
    print("== QEMU killed while an uplink is made ==")
    area = make_area(res, tmp, False)
    if area is None:
        res.block("an uplink that is cut off while it is made is there whole, or not at all", "this build's shell has no such command (G2)")
        return
    ends, written = set(), []
    for tenths in (0, 3, 8, 13, 18, 25, 40, 80):
        copy, name = f"{tmp}/cut.raw", f"cut-{tenths:02}"
        shutil.copyfile(area, copy)
        with started(res, tmp, name, copy) as (sh, peers):
            sh.asked("net status")
            sh.qmp("block_set_io_throttle", device="vms", bps=0, bps_rd=0, bps_wr=0, iops=0, iops_rd=0, iops_wr=50)
            writes = lambda: next(x["stats"]["wr_operations"] for x in sh.qmp("query-blockstats") if x["device"] == "vms")
            before = writes()
            sh.send_keys("net uplink edge trunk 10,20")
            sh.io.sendall(b"\r")
            time.sleep(tenths / 10)
            written.append(writes() - before)
        with started(res, tmp, f"{name}-after", copy) as (sh, peers):
            said = way(sh.asked, 8)
            opened = re.search(r"\bopen\b", said) is not None
            ends.add(opened)
            sh.note(f"# cut after {written[-1]} writes\n")
            ports = sh.asked("net switches")
            res.ok(f"cut after {tenths / 10} s: {'the whole uplink is there' if opened else 'there is none, and NAT asks for an address'}",
                   ("10,20" in said + ports) if opened else "unavailable" not in said and any(f[:12] == ALL + MAC and f[23:24] == b"\x11" for f in peers[0].get(8, 1) + pcap(f"{res.out}/{name}-after-peer0.pcap")), repr(said))
    res.ok("some were cut before it was kept, and some after", ends == {False, True}, sorted(ends))
    res.ok("and at least three in the middle of the writes", sum(0 < n < max(written) for n in written) >= 3, written)


def live(res, tmp, model, part="live"):
    """NAT with two machines, seen from both ends. As the part `late`, the second one's router answers late when it starts (`Late`)."""
    print(f"== ratvisor in QEMU, with a card that {'it' if model == 'igb' else 'the firmware'} drives ==")
    sd, out = demo(), res.out
    d = tempfile.mkdtemp(prefix=f"{part}-", dir=tmp)
    peer = Peer(d, f"{out}/{part}-peer.pcap")
    outside = Outside(peer)
    args = [*peer.args(model), "-object", f"filter-dump,id=f,netdev=uplink,file={out}/{part}-qemu.pcap", "-qmp", f"unix:{d}/qmp,server=on,wait=off"]
    outside.start()
    said = open(f"{out}/{part}-console.txt", "w")
    direct = model == "igb"
    said_last = {}
    inside, start, late = None, time.time(), None

    def note(text):
        """What was seen, for whoever looks for the cause of a failure. The line itself decides nothing."""
        print(f"  [seen]    {text}")
        said.write(f"seen: {text}\n")
        said.flush()
        res.seen.append(text)

    def mark(what):
        if inside is not None:
            inside.marks.append(dict(put=time.time(), mark=what))

    def state(sh, name, when):
        sh.io.sendall(NETWORK.encode() + b"\r")
        try:
            got = "".join(sh.until_raw(r"NETWORK-END", 15))
            said.write(sd.clean_output(got) + "\n")
            said_last[name] = network(got)
        except sd.ShellTimeout:                                                 # `live` does not need it
            said_last[name] = "it did not say in 15 s"
        except (LookupError, ValueError) as e:                                  # the kernel may have written in between
            said_last[name] = f"this cannot be read ({e!r}); it is in the console's text"
        note(f"{name}, {when}: {said_last[name]}")
    try:
        with sd.launch_shell(f"{out}/{part}", disk_mib=0 if direct else 128, nic=False, smp=4, mem=6144, extra_qemu_args=args, qemu_timeout=280) as (sh, greeting):
            def ask(line, **more):
                got = sh.ask(line, **more)[0]
                said.write(f"ratvisor> {line}\n{got}\n")
                said.flush()
                return got
            qmp = Qmp(f"{d}/qmp")
            count = lambda: int(re.search(r"frames that came: (\d+)", ask("net status"))[1])
            try:
                inside = Inside(sh.proc.pid, 6144, f"{ROOT}/build/hv.elf")
            except (OSError, RuntimeError, KeyError, subprocess.CalledProcessError) as e:
                note(f"the machines' rings cannot be seen: {e!r}")
            if part == "late":
                if inside is None:
                    res.block("the router answers late", "QEMU's memory cannot be read here, so nobody knows when the machine asks")
                    return
                late = Late(inside, next(c["thread-id"] for c in qmp("query-cpus-fast") if c["cpu-index"] == 0))
                late.start()
            status = ask("net status")
            res.ok("net status says who drives the card", ("ratvisor drives the network card" if direct else "the firmware drives the network card") in status)
            res.ok("the router's lease comes", outside.wait(lambda: "192.0.2.15" in ask("net list")))
            if direct:
                a = count()
                peer.send(frame(1514, WEB, FAR), frame(1518, WEB, FAR, 10), frame(1518, MAC, FAR, 10))
                time.sleep(0.5)
                b = count()
                res.ok("as NAT it takes no frame for others", b - a <= 1, f"{b - a} came")
            if not direct:
                ask("stor format", timeout=60)                                  # an uplink needs an area: that is not to be why it is refused
            for slot, name in enumerate(("web", "app")):
                ask(f"vm create {name} 512 1 0")
                ask(f"net forward {2200 + slot} {name} {5000 + slot}")
                ask(f"vm start {name}")
                mark(f"{name} is started")
            for slot, (name, letter) in enumerate((("web", "w"), ("app", "a"))):
                mark(f"vm console {name} is typed")
                sh.console_attach(name)
                mark(f"the console of {name} is there")
                sh.until(rf"vm{slot} login: ", 90)
                mark(f"{name} asks who logs in")
                sh.io.sendall(b"ubuntu\r")
                sh.until("assword: ", 30)
                sh.io.sendall(b"ubuntu\r")
                sh.until_raw(r"\$ ", 30)
                sh.io.sendall(b"stty -echo; PS1=; bind 'set enable-bracketed-paste off'; echo READ''Y\r")
                sh.until_raw(r"READY\s", 15)
                state(sh, name, "before it sends")
                sh.io.sendall(ASK.format(port=5000 + slot, mark=letter, times=1452).encode() + b"\r")
                got = "".join(sh.until_raw(r"BACK-\w+-\d*-", 20))
                said.write(sd.clean_output(got) + "\n")
                sent = [u for u in outside.udp if u[3] == letter.encode() * 1452]
                res.ok(f"out: 1452 bytes of {name} are on the wire, from the station's address, 1494 in all", sent and all(u[0][:12] == FAR + MAC and len(u[0]) == 1494 for u in sent), len(sent))
                res.ok(f"in: {name} has the answer, whole", "BACK-whole-1452-" in got)
                each = re.search(r"SENT ([-\d,]*)", got)
                note(f"{name}: " + whereabouts(inside, slot, 5000 + slot, each and each[1], len(sent)))
                into = R.randbytes(1452)
                # With another tag of this program the frame would be 1498 long: NAT has no use for a tag.
                peer.send(outside.packet(9999, outside.LEASE, 2200 + slot, into))
                got = "".join(sh.until_raw(r"IN-\d+-\d+-", 15))
                said.write(sd.clean_output(got) + "\n")
                res.ok(f"in: {name} has what came to its port, whole", f"IN-1452-{sum(into)}-" in got)
                state(sh, name, "after that")
                if inside is not None:
                    note(f"{name}: the router's answers took " + (", ".join("for ever" if w is None else f"{w * 1000:.0f} ms" for w in inside.waits(slot)) or "nothing: it was never asked for"))
                sh.console_detach()
                mark("the shell is there again")
            if late is not None:
                late.join(10)
                asked = late.count(late.router)
                held = [w for w in inside.waits(1)[:3] if w is not None]
                res.ok("the first processor stood still while app asked for its router, and no answer came in time", late.failed is None and len(held) == 3 and asked[2]["put"] + 0.25 < asked[0]["taken"],
                       late.failed or f"{late.stood:.2f} s; the answers took {', '.join(f'{w * 1000:.0f}' for w in held)} ms")
                got = said_last["app"]
                res.ok("app's helper saw it", "10.213.1.1 does not answer" in got, got.split("its helper: ")[-1])
                res.ok("app has its router all the same", "default route 10.213.1.1;" in got, "".join(got.split(";")[1:2]).strip())
            if direct:
                qmp("set_link", name="uplink", up=False)
                down = outside.wait(lambda: not int(re.search(r"its state now ([0-9a-f]+)", ask("net status"))[1], 16) >> 1 & 1, 10)
                qmp("set_link", name="uplink", up=True)
                up = outside.wait(lambda: int(re.search(r"its state now ([0-9a-f]+)", ask("net status"))[1], 16) >> 1 & 1, 10)
                a = count()
                peer.send(outside.packet(9999, outside.LEASE, 2200, b"after"))
                res.ok("the cable out and in is seen, and frames come again", down and up and outside.wait(lambda: count() > a, 10))
            if not direct:
                if not typed(ask):
                    res.block("net uplink is refused, and NAT goes on", "this build's shell has no such command (G2)")
                else:
                    for name in ("web", "app"):
                        ask(f"vm stop {name}")
                    for slot in range(2):
                        ask(f"net unforward {2200 + slot}")
                    ask("net switch edge")
                    got = ask("net uplink edge trunk 10,20")
                    res.ok("net uplink is refused", "bridge requires a supported direct NIC" in got, repr(got))
                    res.ok("and NAT goes on", "192.0.2.15" in ask("net list"))
            for name in ("web", "app"):
                ask(f"vm stop {name}")
            sent = {f[6:12] for f in outside.frames}
            res.ok("every frame from this side had the station's address", sent == {MAC}, sorted(x.hex(":") for x in sent))
            res.ok("none was longer than 1514 bytes", max(map(len, outside.frames)) <= 1514)
    finally:
        if inside is not None:
            inside.write(f"{out}/{part}-rings.txt", start)
            inside.close()
        outside.over.set()
        outside.join()
        peer.close()
        said.close()
    a, b = pcap(f"{out}/{part}-peer.pcap"), pcap(f"{out}/{part}-qemu.pcap")
    res.ok("each frame that the peer has from the card is in QEMU's own PCAP", {f for f in a if f[6:12] == MAC} <= set(b), f"{len(a)} at the peer, {len(b)} in QEMU")


def script(res, tmp):
    """tools/shell.sh on a terminal of its own, with PEER."""
    print("== tools/shell.sh with PEER ==")
    d = tempfile.mkdtemp(prefix="script-", dir=tmp)
    peer = Peer(d, f"{res.out}/script-peer.pcap")
    outside = Outside(peer)
    outside.start()
    pid, fd = pty.fork()
    if not pid:
        os.environ.update(PEER=d, PEER_MAC=MAC.hex(":"), PEER_PCAP=f"{res.out}/script-qemu.pcap", SMP="2", MEM="4096")
        os.execv(f"{ROOT}/tools/shell.sh", ["shell.sh", f"{d}/run"])
    text = b""

    def until(what, seconds):
        nonlocal text
        end = time.monotonic() + seconds
        while what not in text and time.monotonic() < end:
            if select.select([fd], [], [], 0.5)[0]:
                try:
                    text += os.read(fd, 65536)
                except OSError:
                    break
        return what in text
    try:
        res.ok("it starts", until(b"Type help for the commands.", 90) and until(b"ratvisor> ", 10))
        res.ok("ratvisor asks the peer for an address", outside.wait(lambda: any(f[:12] == ALL + MAC and f[23:24] == b"\x11" for f in outside.frames), 20))
        time.sleep(1)
        for c in b"net list":
            os.write(fd, bytes([c]))
            time.sleep(0.05)
        os.write(fd, b"\r")
        res.ok("and has the one that the peer gave", until(b"192.0.2.15", 10))
        os.write(fd, b"\x01x")
        until(b"\0never", 3)
    finally:
        try:
            for _ in range(50):
                if os.waitpid(pid, os.WNOHANG)[0]:
                    break
                time.sleep(0.1)
            else:
                os.kill(pid, signal.SIGTERM)
                os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        outside.over.set()
        outside.join()
        peer.close()
        with open(f"{res.out}/script-terminal.txt", "wb") as f:
            f.write(text)


def main():
    a = argparse.ArgumentParser(usage=__doc__)
    a.add_argument("out")
    which = a.add_mutually_exclusive_group(required=True)
    which.add_argument("--direct", action="store_true")
    which.add_argument("--firmware", action="store_true")
    a.add_argument("--part", action="append", choices=("driver", "broken", "live", "bridge", "saved", "cut", "doubt", "script", "late"))
    a.add_argument("--driver")
    a.add_argument("--tree")
    a = a.parse_args()
    if a.tree:
        global ROOT
        ROOT = os.path.realpath(a.tree)
    parts = a.part or (["driver", "broken", "live", "bridge", "saved", "cut", "doubt", "script"] if a.direct else ["driver", "live", "late"])
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    res = Results(out)
    # Sockets have short names, and the memory that QEMU's card and this process share is no file on a drive.
    tmp = tempfile.mkdtemp(prefix="uplink-", dir="/tmp")
    try:
        if "driver" in parts or "broken" in parts:
            os.makedirs(f"{tmp}/build")
            elf = compile_driver(f"{tmp}/build", a.driver)
            ram = f"{tmp}/ram"
            with open(ram, "wb") as f:
                f.truncate(64 << 20)
            fd = os.open(ram, os.O_RDWR)
            d = Driver(elf, fd)
            if a.direct:
                if "driver" in parts:
                    driver_direct(res, d, tmp, ram)
                if "broken" in parts:
                    driver_broken(res, d)
            else:
                print("== The compiled driver without a card of its own ==")
                d.new(None)
                got = [d.role(r) for r in (NAT, ACCESS, TRUNK)] + [d.take_role(r, IGB) for r in (NAT, ACCESS, TRUNK)] + [d.works(), d.free(), d.link(), d.take(TO), d.take_wide(TO, 0), d.out_wide(frame(100, FAR, WEB), 0)]
                res.ok("it gives no role, takes and sends nothing, and touches no register", not any(got), got)
                res.ok("and there is nothing to stop", d.stop() == 1)
        if "live" in parts:
            live(res, tmp, "igb" if a.direct else "virtio-net-pci")
        if "late" in parts and not a.direct:
            print("== The same, and the second machine's router answers late when it starts ==")
            live(Named(res, "late"), tmp, "virtio-net-pci", "late")
        if "bridge" in parts and a.direct:
            bridge(res, tmp)
        if "saved" in parts and a.direct:
            saved(res, tmp)
        if "cut" in parts and a.direct:
            cut(res, tmp)
        if "doubt" in parts and a.direct:
            doubt(res, tmp)
        if "script" in parts:
            script(res, tmp)
    except Exception as e:
        import traceback
        traceback.print_exc()
        res.ok("it ran to its end", False, repr(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(res.end())


if __name__ == "__main__":
    main()
