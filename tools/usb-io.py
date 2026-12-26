#!/usr/bin/env python3
"""Measures how fast ratvisor's volumes are on a slow USB stick, and how soon its shell shows what is typed on a USB
keyboard meanwhile, in QEMU/KVM. The stick is a scratch file that QEMU slows down: each command takes a while, however
little it moves, as with a cheap stick, and there is a most that it moves in a second. The keyboard is on the same controller.

usage: usb-io.py RUN_DIR [--speed | --keys | --two] [--measure | --control]

A machine whose root drive is a volume on the stick writes and reads without a pause, while keys are typed at the
shell's prompt, 8 in a second, each held for 60 ms. Every key has to be shown, in order. With --speed, --keys or --two only that part is done; the three can run at the same time, in three folders. In the last, two
machines read, and each has to get on while keys are typed, while one is held, and after that. With --control each thing
that a machine is to do in the background fails at once, and what looks whether it goes on has to say so. With --measure nothing is said to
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
CRAWL = {**SLOW, "iops-read": 20}
KEYS = "thequickbrownfoxjumpsoverlazydogs"


def make(disk):
    with open(disk, "xb") as file:
        file.truncate((2048 + 2048 * 2048 + 2048) * 512)
    table = f"label: gpt\nstart=2048, size={2048 * 2048}, type=linux, uuid={GUID}\n"
    subprocess.run(["sfdisk", "-q", disk], input=table, text=True, check=True)


class Bench:
    def __init__(self, shell, monitor, report, strict, parts, control):
        self.shell, self.monitor, self.report, self.strict, self.parts, self.control = shell, monitor, report, strict, parts, control
        self.clocks = {}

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
        said = self.shell.until(rf"END-{self.shell.count}-\d+\s", seconds)
        if not said.rstrip().endswith("-0"):
            self.report.expect(f"the machine does this without a failure: {line}", False)
        # A console begins with what the machine said before.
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
        over = time.time()
        # An older ratvisor may have missed that a key was let go, and repeats it until another comes.
        self.speed(FAST)
        for _ in range(10):
            self.press("s")
            until = time.time() + 1
            while time.time() < until:
                shell.hear(max(0, until - time.time()))
            if not shell.hear(1):
                break
        shell.io.sendall(b"\x15s\r")
        shell.until(r"type help[\s\S]*?" + PROMPT, 120)
        return over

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
        self.login()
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
        if "two" in self.parts:
            self.two()
        said = self.there("dmesg | grep -c -i 'I/O error\\|EXT4-fs error' | sed 's/^/ERRORS /'")
        self.expect("the machine saw no disk error", re.search(r"^\s*ERRORS 0\s", said, re.M), always=True)
        self.leave()
        self.speed(FAST)
        self.ask("vm stop box", r"^stopped$")
        if "two" in self.parts:
            self.ask("vm stop twin", r"^stopped$")

    def login(self):
        for text, then in (("root", "Password: "), ("ubuntu", r"[$#] ")):
            self.shell.type(text)
            self.shell.until(then, 60)
        self.shell.type("stty -echo; PS1=; bind 'set enable-bracketed-paste off'; echo READ''Y")
        self.shell.until(r"READY\s", 60)

    def hold(self, down):
        self.monitor.do("input-send-event", events=[{"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": "z"}}}])

    def clock(self, vm):
        """What a machine's clock says, which runs a little faster or slower than ours."""
        said = float(re.search(r"NOW ([\d.]+)", self.there("echo NOW $EPOCHREALTIME"))[1])
        self.clocks[vm].append((time.time(), said))     # it answers at once, but typing the question takes a while

    def begin(self, vm, work):
        """Has a machine do something over and over in the background, and note how much its disk did, and when."""
        # What the notes need is read from the disk before that.
        self.there("sleep 0; awk 'BEGIN {}' < /dev/null; cat /dev/null")
        self.clocks[vm] = []
        self.clock(vm)
        self.there("(while :; do read -r -a f < /sys/block/vda/stat; echo $EPOCHREALTIME $((f[0] + f[4] + f[15])) ${f[2]} ${f[6]}; sleep 0.1; done > /dev/shm/log) & echo $! > /run/watch")
        self.there(f"({'exit 1' if self.control else work}) > /dev/null 2>&1 & echo $! > /run/job")

    def end(self, vm):
        self.clock(vm)
        alive = self.there("kill -0 $(cat /run/job) 2> /dev/null && echo ALIVE; true")
        self.went(f"{vm}'s work in the background goes on to the end", "ALIVE" in alive)
        self.there("kill $(cat /run/job) $(cat /run/watch) 2> /dev/null; wait; true")

    def went(self, what, fits):
        """With --control the work ends at once, and each of these has to see that."""
        if self.control:
            self.report.expect(f"seen: not so that {what}", not fits)
        else:
            self.report.expect(what, fits)

    def done(self, vm, start, end):
        """How many requests its disk did between two times of ours, whatever they were, and how many sectors it read and wrote."""
        (a, x), (b, y) = self.clocks[vm]
        start, end = (x + (now - a) * (y - x) / (b - a) for now in (start, end))
        said = self.there("awk -v a=%.3f -v b=%.3f '$1 >= a && !f {f = 1; r = $2; s = $3; w = $4} $1 <= b {R = $2; S = $3; W = $4} "
                          "END {print \"DID\", R - r, S - s, W - w}' /dev/shm/log" % (start, end))
        return [int(n) for n in re.search(r"DID (-?\d+) (-?\d+) (-?\d+)", said).groups()]

    def two(self):
        """Two machines read a stick that is so slow that each request takes a while."""
        shell, say = self.shell, self.report.say
        say("\n== A clone of the machine runs too, and both read the slowed stick ==")
        self.leave()
        self.speed(FAST)
        self.ask("vm clone box twin", r"^created vm 1 twin")
        self.ask("vm start twin", r"^started vm twin")
        for vm in ("twin", "box"):
            shell.type(f"vm console {vm}")
            if vm == "twin":
                shell.until(r"vm1 login: ", 120)
                self.login()
            else:
                time.sleep(1)
            self.begin(vm, "while :; do dd if=/old of=/dev/null bs=128k iflag=direct; done")
            self.leave()
        self.speed(CRAWL)
        time.sleep(1.5)
        spans = {}

        def span(name, seconds, step=None):
            start, i = time.time(), 0
            while time.time() < start + seconds:
                if step:
                    self.press(KEYS[i % len(KEYS)])
                    i += 1
                until = min(start + i * 0.125, start + seconds) if step else start + seconds
                while time.time() < until:
                    shell.hear(max(0, until - time.time()))
            spans[name] = (start, time.time())

        def drawn():
            while shell.hear(0):
                pass
            shell.said = ""
            time.sleep(0.5)
            while shell.hear(0):
                pass
            return len(shell.said)
        span("nothing is typed", 4)
        span("keys are typed", 6, True)
        time.sleep(0.5)
        still = drawn()
        span("after that", 4)
        self.expect(f"the shell draws nothing once no key is typed ({still} bytes)", still == 0)
        self.hold(True)
        span("a key is held", 4)
        self.hold(False)
        time.sleep(0.5)
        still = drawn()
        span("after it was let go", 4)
        self.expect(f"the shell draws nothing once no key is held ({still} bytes)", still == 0)
        self.speed(FAST)
        time.sleep(0.5)
        shell.io.sendall(b"\r")
        shell.until(r"type help[\s\S]*?" + PROMPT, 120)
        rates = {}
        for vm in ("twin", "box"):
            shell.type(f"vm console {vm}")
            time.sleep(1)
            self.end(vm)
            for name, (start, end) in spans.items():
                rates[vm, name] = self.done(vm, start, end)[0] / (end - start)
            if vm == "twin":
                self.leave()
        self.shell.said = ""
        for name in spans:
            say(f"{name}: requests in a second: box {rates['box', name]:.1f}, twin {rates['twin', name]:.1f}")
            both = [rates[vm, name] for vm in ("box", "twin")]
            part = 0.3 if name in ("keys are typed", "a key is held") else 0.7
            if self.control:
                self.went(f"{name}: both read", min(both) > 0)
                continue
            self.expect(f"{name}: each gets its turn: neither has less than half of the other", min(both) >= max(both) / 2 > 0)
            self.expect(f"{name}: both together get on, at {part} of the pace without keys or more",
                        sum(both) >= part * sum(rates[vm, "nothing is typed"] for vm in ("box", "twin")))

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
            if limits is STUCK and not self.strict:
                continue                    # with one sector for each write a single request would take a minute
            self.begin("box", line)
            if self.control:
                self.there("sync")
            self.leave()
            self.speed(limits)
            time.sleep(1)
            start = time.time()
            end = self.keys(what, most)
            self.console()
            self.end("box")
            _, read, wrote = self.done("box", start, end)
            self.report.say(f"meanwhile its disk read {read / 2048 / (end - start):.2f} MiB/s and wrote {wrote / 2048 / (end - start):.2f}")
            self.went(f"{what}: its disk {'reads' if 'reads' in what else 'writes'} while keys are typed", (read if "reads" in what else wrote) > 0)
            self.there("sync")
            self.speed(SLOW)


def main():
    options = set(sys.argv[2:])
    if len(sys.argv) < 2 or options - {"--speed", "--keys", "--two", "--measure", "--control"}:
        sys.exit(__doc__)
    strict = "--measure" not in options
    parts = {"speed", "keys", "two"} & {o[2:] for o in options} or {"speed", "keys", "two"}
    run = os.path.realpath(sys.argv[1])
    os.makedirs(f"{run}/esp/EFI/ratvisor", exist_ok=True)
    disk, sock, qmp = (f"{run}/{name}" for name in ("disk.raw", "serial.sock", "qmp.sock"))
    for old in (disk, sock, qmp):
        if os.path.exists(old):
            os.remove(old)
    make(disk)
    for name in ("vmlinuz", "initrd", "initrd-disk"):
        shutil.copyfile(f"{HERE}/../images/shell/{name}", f"{run}/esp/EFI/ratvisor/{name}")
    env = {"SMP": "4", "MEM": "6144" if "two" in parts else "4096", **os.environ, "EFI": "ratvisor-shell.efi", "REBOOT": "1"}
    node = {"driver": "raw", "node-name": "vms", "file": {"driver": "throttle", "throttle-group": "speed", "file": {"driver": "file", "filename": disk}}}
    qemu = subprocess.Popen(
        [f"{HERE}/run-qemu.sh", run, "--socket", "--timeout", "600", "--", "-qmp", f"unix:{qmp},server=on,wait=off",
         "-object", json.dumps({"qom-type": "throttle-group", "id": "speed", "limits": {}}), "-blockdev", json.dumps(node),
         "-device", "qemu-xhci,id=usb", "-device", "usb-storage,bus=usb.0,drive=vms", "-device", "usb-kbd,bus=usb.0",
         "-device", "intel-iommu,intremap=off,aw-bits=48", "-nic", "none"], env=env)
    report = demo.Report(f"{run}/demo.txt")
    try:
        shell = demo.Shell(sock)
        Bench(shell, usb.Monitor(qmp), report, strict, parts, "--control" in options).run()
    finally:
        qemu.terminate()
        qemu.wait()
    said = demo.tool("check", disk)
    report.say(said)
    report.expect("the area is in order, with its volumes", len(re.findall(r"^volume \d+ \([a-z]+\): ", said, re.M)) == 1 + 2 * ("speed" in parts) + ("two" in parts))
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


if __name__ == "__main__":
    main()
