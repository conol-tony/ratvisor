#!/usr/bin/env python3
"""Runs ratvisor's shell in QEMU/KVM with volumes on a USB disk that is this script (QEMU's usb-redir), and has that disk
answer as none should: too late, not at all, for another command, for less than all, or with a reason that is not the one
that ratvisor may believe. Each time the request has to fail, and the volumes have to be there afterwards.

usage: volumes-odd.py RUN_DIR

RUN_DIR gets the same files as from tools/volumes-demo.py. No drive of this computer is used. The exit status is 0 if all is
as it should be."""
import importlib.util, os, re, socket, struct, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.realpath(__file__))
spec = importlib.util.spec_from_file_location("demo", f"{HERE}/volumes-demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
PROMPT = demo.PROMPT
SIZE = 520                                      # MiB
READ, WRITE, FLUSH, SENSE = 0x28, 0x2A, 0x35, 0x03
# The kinds of packets, and how a transfer ended.
HELLO, CONNECT, RESET, FACES, ENDS, SET_CONFIG, CONFIG_IS, SET_ALT, ALT_IS, CANCEL = 0, 1, 3, 4, 5, 6, 8, 9, 11, 21
CONTROL, BULK = 100, 101
GOOD, CANCELLED, STALL = 0, 1, 4
DEVICE = bytes([18, 1, 0, 2, 0, 0, 0, 64, 0x34, 0x12, 0x78, 0x56, 0, 1, 0, 0, 0, 1])
CONFIG = bytes([9, 2, 32, 0, 1, 1, 0, 0x80, 50, 9, 4, 0, 0, 2, 8, 6, 0x50, 0, 7, 5, 0x81, 2, 0, 2, 0, 7, 5, 0x02, 2, 0, 2, 0])


class Disk(threading.Thread):
    """A bulk-only disk. `odd` is what it does to the next command with the code `odd["at"]`."""

    def __init__(self, path, image):
        super().__init__(daemon=True)
        self.listens = socket.socket(socket.AF_UNIX)
        self.listens.bind(path)
        self.listens.listen(1)
        self.image, self.odd, self.keeps, self.knows_flush, self.sense = image, None, False, True, fixed(0, 0, 0)
        self.flushes, self.refused, self.lock = 0, 0, threading.Lock()
        self.fresh()

    def fresh(self):
        self.command, self.comes, self.goes, self.answer = None, None, None, None
        self.asked = []                         # the transfers inward that wait: (id, end, how many bytes, since when)

    def run(self):
        self.io = self.listens.accept()[0]
        self.send(HELLO, 0, b"volumes-odd".ljust(64, b"\0") + struct.pack("<I", 1 << 1 | 1 << 4 | 1 << 5 | 1 << 6), short=True)
        self.packet(short=True)                 # QEMU's hello
        self.send(FACES, 0, struct.pack("<I", 1) + bytes(32) + bytes([8] + 31 * [0]) + bytes([6] + 31 * [0]) + bytes([0x50] + 31 * [0]))
        kinds, sizes = [255] * 32, [0] * 32
        kinds[0] = kinds[16] = 0
        sizes[0] = sizes[16] = 64
        kinds[2] = kinds[17] = 2
        sizes[2] = sizes[17] = 512
        self.send(ENDS, 0, bytes(kinds) + bytes(32) + bytes(32) + struct.pack("<32H", *sizes))
        self.send(CONNECT, 0, struct.pack("<4B3H", 2, 0, 0, 0, 0x1234, 0x5678, 0x100))
        while True:
            try:
                kind, number, body = self.packet()
            except (ConnectionError, struct.error):
                return
            with self.lock:
                self.take(kind, number, body)

    def packet(self, short=False):
        def read(count):
            data = b""
            while len(data) < count:
                part = self.io.recv(count - len(data))
                if not part:
                    raise ConnectionError
                data += part
            return data
        kind, long = struct.unpack("<II", read(8))
        number = struct.unpack("<I", read(4))[0] if short else struct.unpack("<Q", read(8))[0]
        return kind, number, read(long)

    def send(self, kind, number, body, short=False):
        self.io.sendall(struct.pack("<II", kind, len(body)) + struct.pack("<I" if short else "<Q", number) + body)

    def take(self, kind, number, body):
        if kind == RESET:
            self.fresh()
        elif kind == SET_CONFIG:
            self.send(CONFIG_IS, number, bytes([GOOD, body[0]]))
        elif kind == SET_ALT:
            self.send(ALT_IS, number, bytes([GOOD, body[0], body[1]]))
        elif kind == CANCEL:
            for wait in [w for w in self.asked if w[0] == number]:
                self.asked.remove(wait)
                self.bulk(number, wait[1], CANCELLED, b"")
        elif kind == CONTROL:
            end, what, way, _, value, index, long = struct.unpack_from("<4B3H", body)
            data = b""
            if way == 0x80 and what == 6:
                data = {1: DEVICE, 2: CONFIG}.get(value >> 8, b"")
            elif (way, what) == (0xA1, 0xFE):
                data = b"\0"
            elif (way, what) == (0x21, 0xFF):
                self.fresh()
            data = data[:long]
            self.send(CONTROL, number, struct.pack("<4B3H", end, what, way, GOOD, value, index, len(data) if way >= 0x80 else long) + data)
        elif kind == BULK:
            end, _, low, _, high = struct.unpack_from("<BBHIH", body)
            if end == 2:
                self.bulk(number, end, GOOD, b"", long=low | high << 16)
                self.given(body[10:])
            else:
                self.asked.append((number, end, low | high << 16))
            self.serve()

    def bulk(self, number, end, status, data, long=None):
        long = len(data) if long is None else long
        self.send(BULK, number, struct.pack("<BBHIH", end, status, long & 0xFFFF, 0, long >> 16) + data)

    def strange(self, what):
        """What is odd about the command under way, of that kind."""
        return self.now.get(what)

    def given(self, data):
        if self.goes is not None:               # what is to be written
            self.goes[1] += data
            if len(self.goes[1]) >= self.goes[2]:
                if not self.strange("status"):
                    self.image.seek(self.goes[0])
                    self.image.write(self.goes[1])
                    self.image.flush()
                self.goes = None
                self.end()
            return
        if len(data) != 31 or data[:4] != b"USBC":
            return
        self.tag, self.long = struct.unpack_from("<II", data, 4)
        command = data[15:]
        self.now = {}
        if self.odd and self.odd["at"] == command[0]:
            self.now, self.odd = self.odd, None
        self.status, self.rest = 0, 0
        code, sector, count = command[0], struct.unpack_from(">I", command, 2)[0], struct.unpack_from(">H", command, 7)[0]
        reply = None
        if code == 0x12:
            reply = bytes([0, 0x80, 4, 2, 31, 0, 0, 0]) + b"odd     disk            1   "
        elif code == 0x25:
            reply = struct.pack(">II", SIZE * 2048 - 1, 512)
        elif code == 0x1A:
            reply = bytes([23, 0, 0, 0, 8, 18, 4 if self.keeps else 0]) + bytes(17)
        elif code == SENSE:
            reply = self.sense
            self.sense = fixed(0, 0, 0)
        elif code == READ:
            self.image.seek(sector * 512)
            reply = self.image.read(count * 512)
        elif code == WRITE:
            self.goes = [sector * 512, b"", count * 512]
            return
        elif code == FLUSH and self.knows_flush:
            self.flushes += 1
        elif code != 0:
            self.status, self.sense = 1, self.strange("sense") or fixed(5, 0x20, 0)
            self.refused += code == FLUSH
        if reply is not None:
            reply = reply[:self.long]
            if self.strange("short"):
                reply = reply[:-512]
            self.comes = reply
            self.ready = time.time() + self.now.get("late", 0)
            if self.now.get("late"):
                threading.Timer(self.now["late"] + 0.05, self.again).start()
            return
        self.end()

    def again(self):
        with self.lock:
            self.serve()

    def end(self):
        """The command is over: the answer is there."""
        self.answer = struct.pack("<4sIIB", self.now.get("mark", b"USBS"), self.tag ^ self.now.get("tag", 0),
                                  self.now.get("rest", 0), self.now.get("status", self.status))

    def serve(self):
        while self.asked:
            number, end, long = self.asked[0]
            if self.comes is not None:
                if time.time() < self.ready:
                    return
                data, self.comes = self.comes, None
                self.end()
                if self.strange("stall"):
                    self.asked.pop(0)
                    self.bulk(number, end, STALL, b"")
                    continue
            elif self.answer is not None:
                if self.strange("mute"):
                    return
                data, self.answer = self.answer, None
            else:
                return
            self.asked.pop(0)
            self.bulk(number, end, GOOD, data[:long])


def fixed(key, code, more, form=0x70, long=10):
    """18 bytes of why a command was refused."""
    return bytes([form, 0, key, 0, 0, 0, 0, long, 0, 0, 0, 0, code, more, 0, 0, 0, 0])


def use(shell, disk, report, log):
    def ask(line, what=None, fits=""):
        said, took = shell.ask(line)
        report.say(f"\n{PROMPT}{line}    ({took * 1000:.0f} ms)\n{said}")
        if what:
            report.expect(what, re.search(fits, said, re.M))
        return said

    def back(line, fits, what):
        end = time.time() + 12
        while not re.search(fits, shell.ask(line)[0], re.M) and time.time() < end:
            time.sleep(0.2)
        ask(line, what, fits)

    def fails(title, line, **odd):
        report.say(f"\n== {title} ==")
        disk.odd = odd
        ask(line, "the request fails", r"the drive failed")
        report.expect("the disk was asked", disk.odd is None)
        back("volume read 0 5", "still here", "the disk is reset, and the volume is what it was")

    shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
    ask("volume format", "the area is made ready", r"chunks of")
    ask("volume create 0 64", "a volume is made", r"^created$")
    ask("volume write 0 5 still here", "written", r"^written$")
    report.expect(f"the disk was told to flush {disk.flushes} times", disk.flushes > 0)

    write, read = "volume write 0 7 not this", "volume read 0 5"
    make, gone = "volume create 1 64", "volume delete 1"
    fails("A write that the disk says it did not do", write, at=WRITE, status=1)
    fails("A write of which the disk says that something is left", write, at=WRITE, rest=512)
    fails("A write whose answer is for another command", write, at=WRITE, tag=1)
    fails("A write whose answer has not the mark of one", write, at=WRITE, mark=b"USBC")
    fails("A read that gives less than all, and says that it went well", read, at=READ, short=True)
    fails("A read that stalls, and says that it went well", read, at=READ, stall=True)
    fails("A flush that the disk says it did not do, as something is wrong with the disk", make, at=FLUSH, status=1)

    disk.knows_flush = False
    report.say("\n== A disk that does not know the command to flush, and says just that ==")
    count = disk.refused
    ask(make, "a volume is made", r"^created$")
    ask(gone, "and deleted", r"^deleted$")
    report.expect(f"the disk refused to flush {disk.refused - count} times", disk.refused > count)
    for title, sense in (("it is not allowed (0x20, and then 2)", fixed(5, 0x20, 2)), ("a field is wrong (0x24)", fixed(5, 0x24, 0)),
                         ("the disk has an error (class 3)", fixed(3, 0x20, 0)),
                         ("this is of an earlier command (0x71)", fixed(5, 0x20, 0, form=0x71)),
                         ("what it says is too short to have a reason", fixed(5, 0x20, 0, long=4))):
        fails(f"A flush that the disk refuses, and the reason is that {title}", make, at=FLUSH, sense=sense)
    fails("A flush that the disk does not know, and says that something is left of its data", make, at=FLUSH, rest=1)

    report.say("\n== The data comes after 20 seconds, and the answer never ==")
    disk.odd = {"at": READ, "late": 20, "mute": True}
    said, took = shell.ask(read)
    report.say(f"\n{PROMPT}{read}    ({took:.1f} s)\n{said}")
    ms = re.findall(r"so many ms after it was asked ([0-9a-f]{16})", open(log, errors="replace").read())
    back(read, "still here", "the disk is reset, and the volume is what it was")
    ms = re.findall(r"so many ms after it was asked ([0-9a-f]{16})", open(log, errors="replace").read())
    ms = int(ms[-1], 16) if ms else 0
    report.expect(f"ratvisor gave the disk up {ms} ms after it had the command, not 30 s after the data", 30000 <= ms < 31000)
    report.expect("the request failed then", "the drive failed" in said and 29.5 < took < 36)

    report.say("\n== A disk that keeps what is written for a while, and does not know the command to flush ==")
    disk.keeps = True
    disk.odd = {"at": READ, "status": 1}        # so that it is reset, and looked at again
    ask(read, "the disk is reset", r"the drive failed")
    count = disk.refused
    end = time.time() + 5
    while time.time() < end:                    # to look at the volumes again, ratvisor has the disk flush
        shell.ask("volume list")
        time.sleep(0.2)
    ask("volume list", "the disk says that it keeps what is written, so its volumes cannot be used", r"cannot be used now")
    report.expect("it was asked to flush, and refused", disk.refused > count)
    disk.knows_flush = True
    back(read, "still here", "once it flushes, the volumes are there as they were")
    ask("volume list")


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    run = os.path.realpath(sys.argv[1])
    os.makedirs(run, exist_ok=True)
    disk, sock, redir = (f"{run}/{name}" for name in ("disk.raw", "serial.sock", "redir.sock"))
    for old in (disk, sock, redir):
        if os.path.exists(old):
            os.remove(old)
    demo.tool("make", disk, str(SIZE - 2))
    image = open(disk, "r+b")
    odd = Disk(redir, image)
    odd.start()
    env = {"SMP": "4", "MEM": "4096", **os.environ, "EFI": "ratvisor-shell.efi", "REBOOT": "1"}
    qemu = subprocess.Popen(
        [f"{HERE}/run-qemu.sh", run, "--socket", "--timeout", "300", "--", "-chardev", f"socket,id=redir,path={redir}",
         "-device", "qemu-xhci,id=usb", "-device", "usb-redir,bus=usb.0,chardev=redir,id=stick",
         "-device", "intel-iommu,intremap=off,aw-bits=48", "-nic", "none"], env=env)
    report = demo.Report(f"{run}/demo.txt")
    report.say("== A USB disk that this script is, with a partition for volumes ==")
    try:
        use(demo.Shell(sock), odd, report, f"{run}/serial.log")
    finally:
        qemu.terminate()
        qemu.wait()
    image.flush()
    report.say("\n== QEMU has ended; the file is read from outside ==")
    said = demo.tool("check", disk)
    report.say(said)
    report.expect("the area is in order", re.search(r"^volume 0: 131072 sectors", said, re.M))
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


if __name__ == "__main__":
    main()
