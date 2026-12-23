#!/usr/bin/env python3
"""Runs ratvisor's shell in QEMU/KVM on a scratch file, and shows what its volumes do: one is made and
written, cloned, and the clone is written; the source is what it was; and all of it is still there after a
reset, for ratvisor and for tools/volumes.py, which reads the file by itself.

usage: volumes-demo.py RUN_DIR

RUN_DIR gets the scratch file, disk.raw, which is made anew, the console (serial.log), and demo.txt: what
was typed, what came of it, and whether that is what it should be. No drive of this computer is used. The
environment may set SMP (4) and MEM (8192 MiB). The exit status is 0 if all is as it should be."""
import os, re, socket, subprocess, sys, time

HERE = os.path.dirname(os.path.realpath(__file__))
PROMPT = "ratvisor> "
ANSI = re.compile(r"\x1b\[[0-9;?=]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][0-9A-Za-z]|\x1b[=>78c]")


class Shell:
    def __init__(self, path):
        self.raw = self.said = ""
        deadline = time.time() + 60
        while True:
            try:
                self.io = socket.socket(socket.AF_UNIX)
                self.io.connect(path)
                return
            except OSError:
                self.io.close()
                if time.time() > deadline:
                    sys.exit("volumes-demo.py: QEMU does not start")
                time.sleep(0.2)

    def until(self, wanted, seconds):
        """What the console says, up to the first match of `wanted`. What came after it is kept."""
        deadline = time.time() + seconds
        while not (found := re.search(wanted, self.said)):
            self.io.settimeout(max(0.01, deadline - time.time()))
            try:
                part = self.io.recv(4096)
            except TimeoutError:
                sys.exit(f"volumes-demo.py: no {wanted!r} came, but {self.said[-600:]!r}")
            if not part:
                sys.exit("volumes-demo.py: QEMU has ended")
            self.raw = ANSI.sub("", self.raw + part.decode("latin-1"))
            whole = self.raw.rfind("\x1b") if "\x1b" in self.raw[-32:] else len(self.raw)
            self.said, self.raw = self.said + self.raw[:whole], self.raw[whole:]
        said, self.said = self.said[:found.end()], self.said[found.end():]
        return said

    def type(self, line):
        for key in line + "\r":             # as a person types: the firmware's port has a short queue
            self.io.sendall(key.encode())
            time.sleep(0.012)

    def ask(self, line, seconds=120):
        """Types a command, and gives what it answers and the seconds that this took."""
        self.type(line)
        self.until(re.escape(PROMPT + line) + r"\r*\n", 20)
        start = time.time()
        said = self.until(r"\n\r?" + PROMPT, seconds) if line != "reboot" else ""
        answer = [part.strip() for part in re.split(r"[\r\n]+", said)]
        return "\n".join(a for a in answer if a and a != PROMPT.strip()), time.time() - start


class Report:
    def __init__(self, name):
        self.file, self.good = open(name, "w"), True

    def say(self, text):
        print(text, flush=True)
        print(text, file=self.file, flush=True)

    def expect(self, what, fits):
        self.good = self.good and bool(fits)
        self.say(f"  [{'ok' if fits else 'WRONG'}] {what}")


def tool(*args):
    done = subprocess.run([sys.executable, f"{HERE}/volumes.py", *args], capture_output=True)
    return (done.stdout + done.stderr).decode("latin-1").strip()


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    run = os.path.realpath(sys.argv[1])
    os.makedirs(run, exist_ok=True)
    disk, sock = f"{run}/disk.raw", f"{run}/serial.sock"
    for old in (disk, sock):
        if os.path.exists(old):
            os.remove(old)
    subprocess.run([sys.executable, f"{HERE}/volumes.py", "make", disk, "1024"], check=True)
    env = {"SMP": "4", "MEM": "8192", **os.environ, "EFI": "ratvisor-shell.efi", "REBOOT": "1"}
    qemu = subprocess.Popen(
        [f"{HERE}/run-qemu.sh", run, "--socket", "--timeout", "600", "--",
         "-drive", f"if=none,id=vms,file={disk},format=raw", "-device", "nvme,drive=vms,serial=scratch",
         "-device", "intel-iommu,intremap=off,aw-bits=48", "-nic", "none"], env=env)
    report = Report(f"{run}/demo.txt")
    try:
        shell = Shell(sock)
        def greet():
            said = shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
            said = said[said.rindex("ratvisor shell:"):]
            report.say("\n".join(l.strip() for l in said.splitlines() if l.strip() and l.strip() != PROMPT.strip()))
            return said
        def ask(line, what=None, fits=None, seconds=120):
            said, took = shell.ask(line, seconds)
            report.say(f"\n{PROMPT}{line}    ({took * 1000:.0f} ms)" + ("\n" + said if said else ""))
            if what:
                report.expect(what, re.search(fits, said))
            return said
        report.say("== A scratch file of 1 GiB, whose partition for volumes is all zeros ==")
        greet()
        ask("volume format", "it is made ready", r"3834 chunks of 3834")
        ask("volume create 0 1024", "a volume larger than the free room is made", r"^created$")
        ask("volume read 0 5", "it reads as zeros", r"^the sector is all zeros$")
        ask("volume write 0 5 written to the source", "written", r"^written$")
        ask("volume write 0 9 not touched by the clone", "written", r"^written$")
        source = ask("volume read 0 5", "it reads as written", r"written to the s\n.*ource\.")
        ask("volume clone 0 1", "cloned", r"^cloned$")
        ask("volume list", "the clone took no room", r"3833 chunks of 3834")
        report.expect("the clone has the same content", ask("volume read 1 5") == source)
        ask("volume write 1 5 this is on the clone", "the clone is written", r"^written$")
        clone = ask("volume read 1 5", "the clone has the new content", r"this is on the c")
        report.expect("the source is what it was", ask("volume read 0 5") == source)
        ask("volume read 1 9", "the rest of the clone is still the source's", r"not touched by t")
        ask("volume create 1 64", "a number that is taken is refused", r"^not created")
        ask("volume write 0 2097152 past the end", "a sector past the end is refused", r"no such sector")
        ask("volume format", "volumes are not lost by `volume format`", r"^no: the partition is not empty")
        before = ask("volume list", "both are there, and only what the clone wrote took room", r"volume 0: 1024 MiB\nvolume 1: 1024 MiB\n.*3832 chunks of 3834")
        report.say("\n== The machine is reset ==")
        ask("reboot")
        report.expect("ratvisor finds the volumes by itself", "volume 1: 1024 MiB" in greet())
        report.expect("the same volumes, and as much room", ask("volume list") == before)
        report.expect("the source is what it was", ask("volume read 0 5") == source)
        report.expect("the clone is what it was", ask("volume read 1 5") == clone)
        ask("volume delete 0", "the source is deleted", r"^deleted$")
        ask("volume read 1 9", "the clone still has what they shared", r"not touched by t")
    finally:
        qemu.terminate()
        qemu.wait()
    report.say("\n== QEMU has ended; tools/volumes.py reads the file ==")
    said = tool("check", disk)
    report.say(said)
    report.expect("only the clone is left, with its one chunk", "volume 1: 2097152 sectors, 1 chunks, 0 of them shared" in said and "volume 0" not in said)
    report.expect("the clone's sector 5 is what was typed", tool("read", disk, "1", "5", "1").rstrip("\0") == "this is on the clone")
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


main()
