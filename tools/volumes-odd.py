#!/usr/bin/env python3
"""Runs ratvisor's shell in QEMU/KVM with volumes on a USB disk that is this script (QEMU's usb-redir), and has that disk
answer as none should: too late, not at all, for another command, for less than all, or with a reason that is not the one
that ratvisor may believe. Each time the request has to fail, and the volumes have to be there afterwards.

usage: volumes-odd.py RUN_DIR [--cache | --silent | --empty-page | --sub-page | --cut-page | --two-pages | --cut-tail | --hidden-page | --shown-page | --twice | --two | --two-once | --short | --hub]

Each of the options is a run of its own:
  --cache     the disk says that it keeps what is written for a while, and later does not say anything of that. It does not know
              the command to flush, so nothing that is written may count as done.
  --silent    the same of a disk that never says anything of that
  --empty-page, --sub-page, --cut-page, --two-pages, --cut-tail, --hidden-page, --shown-page
              the same of one that says that its command to ask for it went well, but whose answer is no answer: the page on
              caching has a length of 0; it is one of another form, where other bytes mean that; the last bytes do not come; or
              after a page that says no there is another that says yes, or the start of one; or the answer says that it ends after
              the first, and the disk says that no more came, or how much did
  --twice     two `stor format` fail, the first after the area has its new name, and the second before that; and then the area's
              first sector cannot be read, which must not look as if it had no volumes
  --two       two disks are there with volumes of their own and the same table, and the first does not say to ratvisor what its
              area has: the second is not used in its place
  --two-once  the same, but the first says it when it is asked again
  --short     the first sector of the area comes to ratvisor as no bytes at all the first time, and the disk says that all went
              well: the disk still has to be known when it is found again
  --hub       no odd disk, but QEMU's own, behind two hubs,

RUN_DIR gets the same files as from tools/volumes-demo.py. No drive of this computer is used. The exit status is 0 if all is
as it should be."""
import hashlib, importlib.util, os, re, socket, struct, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.realpath(__file__))
spec = importlib.util.spec_from_file_location("demo", f"{HERE}/volumes-demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
PROMPT = demo.PROMPT
SIZE = 520                                      # MiB
START = 2048                                    # the first sector of the area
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
        self.failed = 0                         # how often it was odd
        self.volatile, self.kept = False, {}    # whether it loses what it was not told to flush, and what that is: by sector
        self.mute_cache = False                 # it does not say whether it keeps what is written
        self.page, self.pages = None, 0         # what it says instead of that, and how often it did
        self.page_rest = None                   # how much of that it says is missing, of the 192 bytes that ratvisor asks for
        self.left, self.true_rest = 0, False    # what is missing of the data, and whether it says so in its answer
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
                if self.volatile and not self.strange("status"):
                    for i in range(0, self.goes[2], 512):
                        self.kept[(self.goes[0] + i) // 512] = self.goes[1][i:i + 512]
                elif not self.strange("status"):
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
        self.status, self.left = 0, 0
        code, sector, count = command[0], struct.unpack_from(">I", command, 2)[0], struct.unpack_from(">H", command, 7)[0]
        odd = self.odd
        if odd and odd.get("after") and code == WRITE and sector == odd["after"]:
            del odd["after"]
        elif odd and odd["at"] == code and not odd.get("after") and odd.get("sector", sector) == sector and odd.get("if", lambda: True)():
            self.now, self.failed = odd, self.failed + 1
            if not odd.get("always"):
                self.odd = None
        reply = None
        if code == 0x12:
            reply = bytes([0, 0x80, 4, 2, 31, 0, 0, 0]) + b"odd     disk            1   "
        elif code == 0x25:
            reply = struct.pack(">II", SIZE * 2048 - 1, 512)
        elif code == 0x1A and self.mute_cache:
            self.status, self.sense = 1, fixed(5, 0x24, 0)
            self.comes, self.ready = b"", 0
            return
        elif code == 0x1A and self.page:
            reply, self.pages = self.page, self.pages + 1
            if self.page_rest is not None:
                self.now = {**self.now, "rest": self.page_rest}
        elif code == 0x1A:
            reply = bytes([23, 0, 0, 0, 8, 18, 4 if self.keeps else 0]) + bytes(17)
        elif code == SENSE:
            reply = self.sense
            self.sense = fixed(0, 0, 0)
        elif code == READ:
            self.image.seek(sector * 512)
            reply = bytearray(self.image.read(count * 512))
            for i in range(count):
                if sector + i in self.kept:
                    reply[i * 512:i * 512 + 512] = self.kept[sector + i]
        elif code == WRITE:
            self.goes = [sector * 512, b"", count * 512]
            return
        elif code == FLUSH and self.knows_flush:
            self.flushes += 1
            for at, data in self.kept.items():
                self.image.seek(at * 512)
                self.image.write(data)
            self.kept = {}
            self.image.flush()
        elif code != 0:
            self.status, self.sense = 1, self.strange("sense") or fixed(5, 0x20, 0)
            self.refused += code == FLUSH
        if reply is not None:
            reply = reply[:self.long]
            if self.strange("short"):
                reply = reply[:-512]
            self.left = self.long - len(reply)  # what is missing, for its answer to say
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
                                  self.now.get("rest", self.left if self.true_rest else 0), self.now.get("status", self.status))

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


def use(shell, disk, report, log, held):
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
        start = time.time()
        ask(line, "the request fails", r"the drive failed")
        report.expect("and at once", time.time() - start < 5)
        report.expect("the disk was asked", disk.odd is None)
        back("stor read 0 5", "still here", "the disk is reset, and the volume's sector 5 is what it was")

    def write_fails(title, **odd):
        """The write of sector 7 fails. That does not say that the disk did not write it: it has what it had, or all of the new."""
        number = held.setdefault("number", 0) + 1
        held["number"], text = number, f"write {number}"
        fails(title, f"stor write 0 7 {text}", at=WRITE, **odd)
        said = shell.ask("stor read 0 7")[0]
        report.say(f"\n{PROMPT}stor read 0 7\n{said}")
        new = text.encode().ljust(512, b"\0")
        is_old, is_new = said == held["said"], shows(new) == said
        report.expect("sector 7 is what it was: the disk did not write it" if is_old else "sector 7 has the new text: the disk had written it, before its answer"
                      if is_new else "sector 7 is what it was, or has the new text", is_old != is_new)
        if is_new:
            held["said"], held["holds"] = said, new

    def shows(sector):
        """What `stor read` says of a sector whose text is all in the first 16 bytes."""
        text = sector[:16]
        return "0: " + " ".join(f"{byte:02x}" for byte in text) + "  " + "".join(chr(byte) if 32 <= byte < 127 else "." for byte in text)

    shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
    ask("stor format", "the area is made ready", r"chunks of")
    ask("stor create main 64", "a volume is made", r"^created volume 0 main$")
    ask("stor write main 5 still here", "written", r"^written$")
    report.expect(f"the disk was told to flush {disk.flushes} times", disk.flushes > 0)

    read = "stor read main 5"
    held["holds"] = b"at first".ljust(512, b"\0")
    ask("stor write main 7 at first", "sector 7 is written", r"^written$")
    held["said"] = ask("stor read main 7", "and read", "at first")
    report.expect("as this script expects it to be shown", held["said"] == shows(held["holds"]))
    make, gone = "stor create tmp 64", "stor delete tmp"
    write_fails("A write that the disk says it did not do", status=1)
    write_fails("A write of which the disk says that something is left", rest=512)
    write_fails("A write whose answer is for another command", tag=1)
    write_fails("A write whose answer has not the mark of one", mark=b"USBC")
    fails("A read that gives less than all, and says that it went well", read, at=READ, short=True)
    fails("A read that stalls, and says that it went well", read, at=READ, stall=True)
    fails("A flush that the disk says it did not do, as something is wrong with the disk", make, at=FLUSH, status=1)

    disk.knows_flush = False
    report.say("\n== A disk that does not know the command to flush, and says just that ==")
    count = disk.refused
    ask(make, "a volume is made", r"^created volume 1 tmp$")
    ask(gone, "and deleted", r"^deleted$")
    report.expect(f"the disk refused to flush {disk.refused - count} times", disk.refused > count)
    disk.true_rest = True                       # from the next reset on it also says how much of its answer on caching is missing
    for title, sense in (("it is not allowed (0x20, and then 2)", fixed(5, 0x20, 2)), ("a field is wrong (0x24)", fixed(5, 0x24, 0)),
                         ("the disk has an error (class 3)", fixed(3, 0x20, 0)),
                         ("this is of an earlier command (0x71)", fixed(5, 0x20, 0, form=0x71)),
                         ("what it says is too short to have a reason", fixed(5, 0x20, 0, long=4))):
        fails(f"A flush that the disk refuses, and the reason is that {title}", make, at=FLUSH, sense=sense)
    report.say("\n== It was asked again whether it keeps what is written, and said how many bytes of the 192 are missing ==")
    ask(make, "a volume is made", r"^created volume 1 tmp$")
    ask(gone, "and deleted", r"^deleted$")
    fails("A flush that the disk does not know, and says that something is left of its data", make, at=FLUSH, rest=1)

    fails("A flush that the disk refuses, and its end stalls when it is asked why", make, at=SENSE, stall=True)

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
        shell.ask("stor list")
        time.sleep(0.2)
    ask("stor list", "the disk says that it keeps what is written, so its volumes cannot be used", r"cannot be used now")
    report.expect("it was asked to flush, and refused", disk.refused > count)
    disk.knows_flush = True
    back(read, "still here", "once it flushes, the volumes are there as they were")
    ask("stor list")


def asker(shell, report):
    def ask(line, what=None, fits="", unless=None):
        said, took = shell.ask(line)
        report.say(f"\n{PROMPT}{line}    ({took * 1000:.0f} ms)\n{said}")
        if what:
            report.expect(what, re.search(fits, said, re.M) and not (unless and re.search(unless, said, re.M)))
        return said
    shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
    return ask


def cache(shell, disks, report, how):
    """A disk that loses what it was not told to flush, and does not know how. It had volume 0 before."""
    ask, disk = asker(shell, report), disks[0]
    def tries(times):
        for _ in range(times):
            ask("stor create extra 64", "no volume is made", r"failed|cannot be used|not ready", r"^created")
            ask("stor list", "and none is shown", r"", r"^volume 1")
            time.sleep(1)
    tries(2)
    report.expect(f"the disk refused to flush {disk.refused} times", disk.refused > 0)
    if disk.page:
        report.expect(f"the disk gave that answer {disk.pages} times", disk.pages > 0)
    if how == "--cache":
        report.say("\n== From here on it does not say whether it keeps what is written ==")
        disk.mute_cache = True
        before = disk.refused
        disk.odd = {"at": READ, "status": 1}
        tries(4)
        report.expect(f"the disk refused to flush {disk.refused - before} times more", disk.refused > before)
    report.say("\n== It loses what it was not told to flush, and knows how to from here on ==")
    disk.kept, disk.knows_flush = {}, True
    end = time.time() + 12
    while "volume 0" not in shell.ask("stor list")[0] and time.time() < end:
        time.sleep(0.3)
    ask("stor list", "volume 0 is there, and no other", r"^volume 0: 64 MiB", r"^volume 1")
    ask("stor create extra 64", "and now one can be made", r"^created volume 1 extra$")


def short(shell, disks, report, how):
    ask, disk = asker(shell, report), disks[0]
    report.expect("the disk gave nothing for the area's first sector, and said that this went well", disk.odd is None and disk.failed == 1)
    ask("stor list", "the volumes are there", r"^volume 0: 64 MiB")
    ask("stor write 0 5 still here", "and can be written", r"^written$")
    report.say("\n== The disk fails a read, so that it is reset and found again ==")
    disk.odd = {"at": READ, "status": 1}
    ask("stor read 0 5", "the request fails", r"the drive failed")
    end = time.time() + 12
    while not re.search("still here", shell.ask("stor read 0 5")[0]) and time.time() < end:
        time.sleep(0.3)
    ask("stor read 0 5", "it is known, and has its volume", "still here")


def twice(shell, disks, report, how):
    ask, disk = asker(shell, report), disks[0]
    def back(line, fits, what):
        end = time.time() + 12
        while not re.search(fits, shell.ask(line)[0], re.M) and time.time() < end:
            time.sleep(0.2)
        ask(line, what, fits)
    report.say("\n== The first fails when all is written, and the disk is not told to keep it ==")
    disk.odd = {"at": FLUSH, "after": START, "status": 1}
    ask("stor format", "it fails", r"the drive failed")
    report.expect("the disk was asked", disk.odd is None)
    back("stor list", r"^free for", "the disk has the area that was made, and is known")
    ask("stor create main 64", "a volume is made", r"^created volume 0 main$")
    ask("stor write main 5 still here", "and written", r"^written$")
    report.say("\n== The second fails before anything is written ==")
    disk.odd = {"at": WRITE, "status": 1}
    ask("stor format anyway", "it fails", r"the drive failed")
    report.expect("the disk was asked", disk.odd is None)
    back("stor list", r"^volume 0 main: 64 MiB", "the disk is known still, and has its volume")
    ask("stor read main 5", "with what it had", "still here")
    report.say("\n== The third cannot even read what name the area has ==")
    disk.odd = {"at": READ, "status": 1, "sector": START}
    ask("stor format anyway", "it fails", r"the drive failed")
    report.expect("the disk was asked", disk.odd is None)
    back("stor read main 5", "still here", "the disk is known still, and has its volume")
    report.say("\n== The area's first sector cannot be read: that does not mean that there is something else, or nothing ==")
    # `stor format` cannot read it; ratvisor can when the disk is back, and then cannot when it looks for volumes.
    fails = iter([True, False, True])
    disk.odd = {"at": READ, "status": 1, "sector": START, "always": True, "if": lambda: next(fails, False)}
    ask("stor format", "it fails, and does not say that the partition is not empty", r"the drive failed", "anyway")
    end = time.time() + 12
    while "not ready" in (said := shell.ask("stor list")[0]) and time.time() < end:
        time.sleep(0.2)
    report.say(f"\n{PROMPT}stor list\n{said}")
    report.expect("so do the volumes, and nobody is told to format", "the drive failed" in said and "format" not in said)
    report.expect("the disk was asked for that sector three times", next(fails, None) is None)
    disk.odd = None
    back("stor read main 5", "still here", "the volume is what it was")
    report.say("\n== And one that is done ==")
    ask("stor format anyway", "it is done", r"^free for")
    ask("stor create main 64", "a volume is made", r"^created volume 0 main$")
    disk.odd = {"at": READ, "status": 1}
    ask("stor read main 5", "the disk fails, and is reset", r"the drive failed")
    back("stor list", r"^volume 0 main: 64 MiB", "it is known by its new name")


def two(shell, disks, report, how):
    ask = asker(shell, report)
    fits = r"^created volume 0 main$"
    said = ask("stor create main 64")
    time.sleep(1)
    if how == "--two-once":
        report.expect("the volume is made", re.search(fits, said, re.M))
        ask("stor write main 5 on the first", "and written", r"^written$")
    else:
        report.expect("no volume is made", not re.search(fits, said, re.M))
        ask("stor format anyway", "no area is made", r"", r"^free for")
        ask("stor list", "and there are none", r"", r"^volume \d+|^free for")
    report.expect(f"the first disk failed to say what its area has {disks[0].failed} times", disks[0].failed > 0)


def hub(shell, disks, report, how):
    ask = asker(shell, report)
    ask("stor create main 64", "the volume is made", r"^created volume 0 main$")
    ask("stor write main 5 behind the hubs", "and written", r"^written$")
    ask("stor read main 5", "and read", r"behind the hubs")


# Answers to MODE SENSE(6) that went well, and say nothing of whether the disk keeps what is written.
PAGES = {
    "--empty-page": bytes([5, 0, 0, 0, 8, 0]) + bytes(18),
    "--sub-page": bytes([23, 0, 0, 0, 0x48, 1, 0, 16]) + bytes(16),
    "--cut-page": bytes([191, 0, 0, 0, 8, 186, 0]) + bytes(5),      # as long as what is asked for, by what it says
    "--two-pages": bytes([43, 0, 0, 0, 8, 18, 0]) + bytes(17) + bytes([8, 18, 4]) + bytes(17),
    "--cut-tail": bytes([33, 0, 0, 0, 8, 18, 0]) + bytes(17) + bytes([8, 18, 4]) + bytes(7),
    "--hidden-page": bytes([23, 0, 0, 0, 8, 18, 0]) + bytes(17) + bytes([8, 18, 4]) + bytes(17),
}
PAGES["--shown-page"] = PAGES["--hidden-page"]
RESTS = {"--hidden-page": 192 - 24, "--shown-page": 192 - 44}       # the first is too much: 44 bytes come
RUNS = {"--short": short, **dict.fromkeys(PAGES, cache), "--hub": hub, "--cache": cache, "--silent": cache, "--twice": twice, "--two": two, "--two-once": two}


def other(run, how):
    """The runs with an option."""
    sock, log, count = f"{run}/serial.sock", f"{run}/serial.log", 2 if how in ("--two", "--two-once") else 1
    names = [f"{run}/{name}" for name in ("disk.raw", "second.raw")[:count]]
    redirs = [f"{run}/redir{i}.sock" for i in range(count)]
    for old in (sock, log, *names, *redirs):
        if os.path.exists(old):
            os.remove(old)
    disks, parts = [], []
    for i, name in enumerate(names):
        demo.tool("make", name, str(SIZE - 2))
        if how != "--twice":
            demo.tool("format", name)
        if how in ("--cache", "--silent", "--short", *PAGES):
            volume(name)
        if how == "--hub":
            parts += ["-device", "usb-hub,bus=usb.0,port=2,id=a", "-device", "usb-hub,bus=usb.0,port=2.3,id=b",
                      "-drive", f"if=none,id=file,file={name},format=raw", "-device", "usb-storage,bus=usb.0,port=2.3.4,drive=file"]
            break
        disk = Disk(redirs[i], open(name, "r+b"))
        disks.append(disk)
        parts += ["-chardev", f"socket,id=redir{i},path={redirs[i]}", "-device", f"usb-redir,bus=usb.0,chardev=redir{i},id=stick{i}"]
    if how in ("--cache", "--silent", *PAGES):
        disks[0].volatile, disks[0].knows_flush, disks[0].keeps, disks[0].mute_cache = True, False, True, how == "--silent"
        disks[0].page, disks[0].page_rest = PAGES.get(how), RESTS.get(how)
    def taken():
        return b"ratvisor takes the controller" in open(log, "rb").read()
    if how == "--short":
        disks[0].true_rest = True
        disks[0].odd = {"at": READ, "sector": START, "short": True, "if": taken}
    if count == 2:                              # the first fails only once ratvisor has it, not for the firmware
        disks[0].odd = {"at": READ, "sector": START, "status": 1, "always": how == "--two", "if": taken}
    was = [whole(name) for name in names]
    for disk in disks:
        disk.start()
    wait = ["-boot", "menu=on,splash-time=6000"] if how == "--hub" else []      # the firmware looks behind hubs only now and then
    env = {"SMP": "4", "MEM": "4096", **os.environ, "EFI": "ratvisor-shell.efi", "REBOOT": "1"}
    qemu = subprocess.Popen(
        [f"{HERE}/run-qemu.sh", run, "--socket", "--timeout", "150", "--", "-device", "qemu-xhci,id=usb", *parts, *wait,
         "-device", "intel-iommu,intremap=off,aw-bits=48", "-nic", "none"], env=env)
    report = demo.Report(f"{run}/demo.txt")
    report.say(f"== volumes-odd.py {how} ==")
    try:
        RUNS[how](demo.Shell(sock), disks, report, how)
    finally:
        qemu.terminate()
        qemu.wait()
    report.say("\n== QEMU has ended; the files are read from outside ==")
    for disk, name in zip(disks, names):
        disk.image.flush()
        report.say(demo.tool("check", name))
    if count == 2:
        report.expect("the second disk is what it was", whole(names[1]) == was[1])
        report.expect("the volume is on the first" if how == "--two-once" else "and so is the first",
                      (whole(names[0]) == was[0]) == (how == "--two"))
    else:
        report.expect("the area is in order, with volume 0", re.search(r"^volume 0(?: \(main\))?: 131072 sectors", demo.tool("check", names[0]), re.M))
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


def whole(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def sector_of(name, sector):
    """A sector of volume 0's first 256 KiB, found by the format in docs/VOLUMES.md."""
    with open(name, "rb") as file:
        file.seek((START + 1024) * 512)
        chunk = struct.unpack("<Q", file.read(8))[0]
        if not chunk:
            return bytes(512)
        file.seek((START + 132096 + 512 * (chunk - 1) + sector) * 512)
        return file.read(512)


def volume(name):
    """Gives the area in that file volume 0, of 64 MiB, as docs/VOLUMES.md says."""
    with open(name, "r+b") as file:
        file.seek((START + 64) * 512)
        file.write(b"rvvolume" + struct.pack("<Q", 131072))


def main():
    if len(sys.argv) == 3 and sys.argv[2] in RUNS:
        os.makedirs(sys.argv[1], exist_ok=True)
        other(os.path.realpath(sys.argv[1]), sys.argv[2])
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
        held = {}
        use(demo.Shell(sock), odd, report, f"{run}/serial.log", held)
    finally:
        qemu.terminate()
        qemu.wait()
    image.flush()
    report.say("\n== QEMU has ended; the file is read from outside ==")
    said = demo.tool("check", disk)
    report.say(said)
    report.expect("the area is in order", re.search(r"^volume 0 \(main\): 131072 sectors", said, re.M))
    for sector, holds in ((5, b"still here".ljust(512, b"\0")), (6, bytes(512)), (7, held.get("holds")), (8, bytes(512))):
        report.expect(f"sector {sector} of volume 0 is what ratvisor last showed or never wrote", sector_of(disk, sector) == holds)
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


if __name__ == "__main__":
    main()
