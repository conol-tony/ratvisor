#!/usr/bin/env python3
"""Measures how fast ratvisor's volumes are on a slow USB stick, and how soon its shell shows what is typed on a USB
keyboard meanwhile, in QEMU/KVM. The stick is a scratch file that QEMU slows down: each command takes a while, however
little it moves, as with a cheap stick, and there is a most that it moves in a second. The keyboard is on the same controller.

usage: usb-io.py RUN_DIR [--speed | --keys] [--measure]

A machine whose root drive is a volume on the stick writes and reads without a pause, while keys are typed at the
shell's prompt, 8 in a second, each held for 60 ms. Every key has to be shown, in order. With --speed or --keys only that half is done; the two can run at the same time, in two folders. With --measure nothing is said to
be wrong for being slow or lost, to compare with an older ratvisor. RUN_DIR gets the same files as from tools/volumes-demo.py. No drive of
this computer is used. It needs what tools/fetch-guest.sh gets. The environment may set SMP (4), MEM (4096 MiB), and the
stick: WRITES (400) and READS (1500) commands in a second, WRITE_MB (10) and READ_MB (30).

The stick is a model: it says how many commands ratvisor needs and what it does while it waits, not how fast a real stick is."""
import importlib.util, json, os, re, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.realpath(__file__))
spec = importlib.util.spec_from_file_location("usb", f"{HERE}/volumes-usb.py")
usb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usb)
demo, PROMPT = usb.demo, usb.demo.PROMPT
GUID = usb.GUID
SLOW = {"iops-write": int(os.environ.get("WRITES", 400)), "iops-read": int(os.environ.get("READS", 1500)),
        "bps-write": int(os.environ.get("WRITE_MB", 10)) * 1000000, "bps-read": int(os.environ.get("READ_MB", 30)) * 1000000}
FAST = {name: 0 for name in SLOW}
STUCK = {**SLOW, "iops-write": 4}
KEYS = "thequickbrownfoxjumpsoverlazydogs"


def make(disk):
    with open(disk, "xb") as file:
        file.truncate((2048 + 2048 * 2048 + 2048) * 512)
    table = f"label: gpt\nstart=2048, size={2048 * 2048}, type=linux, uuid={GUID}\n"
    subprocess.run(["sfdisk", "-q", disk], input=table, text=True, check=True)


class Bench:
    def __init__(self, shell, monitor, report, strict, parts):
        self.shell, self.monitor, self.report, self.strict, self.parts = shell, monitor, report, strict, parts

    def expect(self, what, fits, always=False):
        if self.strict or always:
            self.report.expect(what, fits)
        else:
            self.report.say(f"  [{'as wanted' if fits else 'not as wanted'}] {what}")

    def speed(self, limits):
        self.monitor.do("qom-set", path="/objects/speed", property="limits", value=limits)

    def ask(self, line, fits="", seconds=300):
        said, took = self.shell.ask(line, seconds)
        self.report.say(f"{PROMPT}{line}    ({took * 1000:.0f} ms)")
        if not re.search(fits, said, re.M):
            self.report.expect(f"it says {fits!r}, but: {said}", False)
        return took

    def there(self, line, seconds=300):
        self.shell.count += 1
        self.shell.type(line + f'; echo "EN""D-{self.shell.count}-$?"')
        said = self.shell.until(rf"END-{self.shell.count}-\d+", seconds)
        return re.sub(r"[\s\S]*END-\d+-\d+\s(?=[\s\S])", "", said)

    def leave(self):
        self.shell.io.sendall(b"\x1d")
        self.shell.until(PROMPT, 60)

    def console(self):
        self.shell.type("vm console box")
        time.sleep(1)

    def press(self, key):
        self.monitor.do("send-key", keys=[{"type": "qcode", "data": key}], **{"hold-time": 60})

    def keys(self, when, most):
        """Types KEYS on the USB keyboard, and says how long each took to be shown."""
        shell, took, shown, sent = self.shell, [], "", []
        while shell.hear(0.3):
            pass
        shell.said = ""
        start = time.time()

        def look(until):
            nonlocal shown
            while time.time() < until:
                if shell.hear(max(0, until - time.time())):
                    now = time.time()
                    # The shell draws the whole line anew for each key. What came may end within the next drawing, prompt and all.
                    at = shell.said.rfind(PROMPT)
                    line = shell.said[at + len(PROMPT):].split("\r")[0].strip() if at >= 0 else shown
                    if len(line) <= len(shown):
                        continue            # nothing new, or only the first part of the line came yet
                    for letter in line[len(shown):]:
                        # The echo of a key that was lost never comes: this one is of the next such letter.
                        at = next((i for i in range(len(took), len(sent)) if KEYS[i] == letter), None)
                        if at is not None:
                            took.extend([None] * (at - len(took)))
                            took.append(now - sent[at])
                    shown = line
        for i, key in enumerate(KEYS):
            look(start + i * 0.125)
            sent.append(time.time())
            self.press(key)
        end = time.time() + 60
        while len(shown) < len(KEYS) and time.time() < end:
            before = len(shown)
            look(time.time() + (3 if len(shown) else 10))
            if len(shown) == before:
                break
        came = sorted(t * 1000 for t in took if t is not None)
        lost = len(KEYS) - len(came)
        middle, worst = (came[len(came) // 2], came[-1]) if came else (0, 0)
        # Once keys are lost it is not known which echo is of which key.
        self.report.say(f"{when}: {len(KEYS)} keys, " + (f"{lost} not shown, or other ones too" if shown != KEYS else
                                                         f"all shown; ms until shown: {middle:.0f} in the middle, {worst:.0f} at worst"))
        self.expect(f"{when}: every key is shown, in order", shown == KEYS)
        if shown == KEYS:
            self.expect(f"{when}: within {most} ms", worst <= most)
        # An older ratvisor may have missed that a key was let go, and repeats it until another comes.
        self.speed(FAST)
        time.sleep(1)
        self.press("s")
        time.sleep(0.5)
        shell.io.sendall(b"\r")
        shell.until(r"type help[\s\S]*?" + PROMPT, 120)

    def run(self):
        shell, say = self.shell, self.report.say
        shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
        self.ask("stor format", r"chunks of")
        self.keys("nothing else goes on", 400)

        say("\n== A machine is made whose root drive is on the stick, which is not slowed down yet ==")
        self.ask("vm create box 1024 1 1024", r"^created vm 0 box")
        start = time.time()
        self.ask("vm start box", r"^started vm box")
        shell.type("vm console box")
        shell.until(r"vm0 login: ", 280)
        say(f"Ubuntu was put on it and started in {time.time() - start:.0f} s")
        for text, then in (("root", "Password: "), ("ubuntu", r"[$#] ")):
            shell.type(text)
            shell.until(then, 60)
        shell.type("stty -echo; PS1=; bind 'set enable-bracketed-paste off'; echo READ''Y")
        shell.until(r"READY\s", 60)
        self.there("dd if=/dev/zero of=/old bs=1M count=64 conv=fsync 2> /dev/null; sync")

        say(f"\n== The stick is slowed down: {SLOW} ==")
        self.leave()
        self.speed(SLOW)
        if "speed" in self.parts:
            self.speeds()
        else:
            self.console()
        if "keys" in self.parts:
            self.typing()
        said = self.there("dmesg | grep -c -i 'I/O error\\|EXT4-fs error' | sed 's/^/ERRORS /'")
        self.expect("the machine saw no disk error", re.search(r"^\s*ERRORS 0\s", said, re.M), always=True)
        self.leave()
        self.speed(FAST)
        self.ask("vm stop box", r"^stopped$")

    def speeds(self):
        self.ask("stor create other 64", r"^created")
        self.ask("stor write other 5 some text", r"^written$")     # to a chunk that it has not yet
        self.ask("stor write other 6 some text", r"^written$")
        self.ask("stor read other 5", r"some text")
        self.ask("stor clone other more", r"^cloned")
        self.ask("stor write more 5 other text", r"^written$")     # a copy of the chunk
        self.ask("stor list", r"more")
        self.ask("system report", r"chunks:")
        self.console()

        def rate(what, line, floor):
            said = self.there(line)
            found = re.search(r"(\d+) bytes.*?, ([\d.]+) s", said)
            mb = int(found[1]) / float(found[2]) / 1e6 if found else 0
            self.report.say(f"{what}: {mb:.2f} MB/s")
            self.expect(f"{what}: at least {floor} MB/s", mb >= floor)
        rate("the machine writes 4 MiB, where it wrote before", "dd if=/dev/zero of=/old bs=1M count=4 oflag=direct conv=notrunc 2>&1", 5)
        rate("the machine writes 4 MiB, to new places", "dd if=/dev/zero of=/new bs=1M count=4 oflag=direct conv=fsync 2>&1", 1.5)
        rate("the machine reads 32 MiB", "dd if=/old of=/dev/null bs=1M count=32 iflag=direct 2>&1", 10)

    def typing(self):
        for what, limits, most, line in (
                ("a machine writes", SLOW, 400, "while :; do dd if=/dev/zero of=/old bs=1M count=16 oflag=direct conv=notrunc; done"),
                ("a machine writes, and each write takes 1/4 s", STUCK, 3000, "while :; do dd if=/dev/zero of=/old bs=1M count=16 oflag=direct conv=notrunc; done"),
                ("a machine makes files", SLOW, 400, "while :; do cp /usr/bin/bash /usr/bin/perl /tmp/; sync; rm /tmp/bash /tmp/perl; done"),
                ("a machine reads", SLOW, 400, "while :; do dd if=/old of=/dev/null bs=1M iflag=direct; done")):
            self.there(f"({line}) > /dev/null 2>&1 & echo $! > /run/job")
            self.leave()
            self.speed(limits)
            time.sleep(1)
            self.keys(what, most)
            self.console()
            self.there("kill $(cat /run/job); wait 2> /dev/null; sync")
            self.speed(SLOW)


def main():
    options = set(sys.argv[2:])
    if len(sys.argv) < 2 or options - {"--speed", "--keys", "--measure"}:
        sys.exit(__doc__)
    strict = "--measure" not in options
    parts = {"speed", "keys"} & {o[2:] for o in options} or {"speed", "keys"}
    run = os.path.realpath(sys.argv[1])
    os.makedirs(f"{run}/esp/EFI/ratvisor", exist_ok=True)
    disk, sock, qmp = (f"{run}/{name}" for name in ("disk.raw", "serial.sock", "qmp.sock"))
    for old in (disk, sock, qmp):
        if os.path.exists(old):
            os.remove(old)
    make(disk)
    for name in ("vmlinuz", "initrd", "initrd-disk"):
        shutil.copyfile(f"{HERE}/../images/shell/{name}", f"{run}/esp/EFI/ratvisor/{name}")
    env = {"SMP": "4", "MEM": "4096", **os.environ, "EFI": "ratvisor-shell.efi", "REBOOT": "1"}
    node = {"driver": "raw", "node-name": "vms", "file": {"driver": "throttle", "throttle-group": "speed", "file": {"driver": "file", "filename": disk}}}
    qemu = subprocess.Popen(
        [f"{HERE}/run-qemu.sh", run, "--socket", "--timeout", "600", "--", "-qmp", f"unix:{qmp},server=on,wait=off",
         "-object", json.dumps({"qom-type": "throttle-group", "id": "speed", "limits": {}}), "-blockdev", json.dumps(node),
         "-device", "qemu-xhci,id=usb", "-device", "usb-storage,bus=usb.0,drive=vms", "-device", "usb-kbd,bus=usb.0",
         "-device", "intel-iommu,intremap=off,aw-bits=48", "-nic", "none"], env=env)
    report = demo.Report(f"{run}/demo.txt")
    try:
        shell = demo.Shell(sock)
        Bench(shell, usb.Monitor(qmp), report, strict, parts).run()
    finally:
        qemu.terminate()
        qemu.wait()
    said = demo.tool("check", disk)
    report.say(said)
    report.expect("the area is in order, with its volumes", len(re.findall(r"^volume \d+ \([a-z]+\): ", said, re.M)) == (3 if "speed" in parts else 1))
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


if __name__ == "__main__":
    main()
