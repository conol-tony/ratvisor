#!/usr/bin/env python3
"""A machine with an ISO image in its CD drive, in QEMU/KVM: Ubuntu's server installer starts from it by the UEFI firmware, installs, and the installed system starts.

usage: vm-iso.py OUT ISO [--tree DIR] [--disk FILE] [--part PART]...

ISO is ubuntu-24.04.x-live-server-amd64.iso. DIR is a built tree of ratvisor (default: this one), with images/shell/uefi (tools/make-firmware.sh). OUT must not be there yet; it
gets each part's console, and the drives, which take up to 20 GiB. The exit status is 0 if all is as it should be. The parts (default: all, in this order):

  words     what `stor attach VOL VM cd` and `stor detach VM cd` refuse, and what is refused while a volume is in a CD drive
  suspended a machine that is suspended gets no CD drive, and goes on with its memory as it was; and a clone in a place where a machine had one has nothing of it
  person    Enter at the ISO's menu and nothing else: the installer's first question is on the machine's console
  fetch     a machine without a system on its disk downloads the ISO onto it, and another one starts from that
  install   the installer, answered by a file, onto an empty volume; then the installed system, from its disk alone (15 to 25 minutes, and it needs the internet)
  again     that system after ratvisor started again: `reboot` with the CD in the drive, no suspend and no live clone, `poweroff`, a cold clone (after `install`, or with --disk FILE)"""
import argparse, functools, http.server, importlib.util, os, re, shutil, socket, subprocess, sys, threading, time, traceback

HERE = os.path.dirname(os.path.realpath(__file__))
sys.dont_write_bytecode = True
USER_DATA = """#cloud-config
autoinstall:
  version: 1
  locale: en_US.UTF-8
  keyboard: {layout: us}
  identity: {hostname: rvguest, username: ubuntu, password: "$6$tjKspFygsWF1J.Fw$GkmNMR/4u050qpPaHsIy2CUoO3/9Bk6tL1f62nLsg.f.rqF6wXJgrPMrSignEApwvn7US7vWWlZ5xZA38Nd4P."}
  storage: {layout: {name: direct}}
  ssh: {install-server: false}
  apt: {fallback: offline-install, geoip: false}
  updates: security
  shutdown: reboot
"""
right = wrong = 0


def check(good, what):
    global right, wrong
    right += bool(good); wrong += not good
    print(("right  " if good else "WRONG  ") + what, flush=True)
    return bool(good)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass


def serve(folder):
    """The folder over HTTP on this computer, which a machine has at 10.0.2.2. The port."""
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=folder))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s.server_port


class Run:
    """ratvisor's shell, and the console of a machine."""
    def __init__(self, sh, log): self.sh, self.log, self.b, self.at, self.on = sh, open(log, "wb"), b"", 0, False

    def ask(self, line, t=60):
        got = self.sh.ask(line, timeout=t)[0].strip(); print(f"  ratvisor> {line}\n    " + got[-300:].replace("\n", "\n    "), flush=True)
        return got

    def attach(self, name):
        self.sh.console_attach(name); self.sh.io.settimeout(.3); self.at = len(self.b); self.on = True
        self.reader = threading.Thread(target=self.reads, daemon=True); self.reader.start()

    def reads(self):
        while self.on:
            try: x = self.sh.io.recv(65536)
            except socket.timeout: continue
            except OSError: return
            if not x: return
            self.b += x; self.log.write(x); self.log.flush()

    def text(self, a=0): return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Z0-9]|\x1b[=>]", "", self.b[a:].decode(errors="replace")).replace("\r", "")

    def until(self, rx, t=60):
        end = time.time() + t
        while time.time() < end:
            if re.search(rx, self.text(self.at), re.S):
                got = self.text(self.at); self.at = len(self.b)
                return got
            time.sleep(.3)
        print(f"  not seen in {t} s: {rx}\n    " + self.text(self.at)[-800:].replace("\n", "\n    "), flush=True)
        return None

    def say(self, x, gap=.02):
        for c in x.encode(): self.sh.io.sendall(bytes([c])); time.sleep(gap)

    def back(self): self.on = False; self.reader.join(); self.sh.console_detach(timeout=20)

    def type(self, line, end, t=60):
        """A line in the machine; the text up to `end`, which the line itself does not have."""
        self.at = len(self.b); self.say(line + "\r"); return self.until(end, t) or ""

    def login(self, t=240):
        if not self.until("rvguest login:", t): return False
        self.say("ubuntu\r"); self.until("assword:", 30); self.say("ratvisor\r"); return bool(self.until("ubuntu@rvguest", 60))


class Bench:
    def __init__(self, a):
        self.a = a; spec = importlib.util.spec_from_file_location("d", a.tree + "/tools/shell-demo.py"); self.d = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.d)
        self.base = a.out + "/area.raw"

    def drive(self, name):
        """A new drive whose volume `cd` is the ISO: a copy that shares its blocks where the file system can do that."""
        v = [sys.executable, HERE + "/volumes.py"]
        if not os.path.exists(self.base):
            for more in (["make", self.base, "40960"], ["format", self.base], ["import", self.base, "0", self.a.iso, "cd"]): subprocess.run(v + more, check=True, stdout=subprocess.DEVNULL)
        return self.copy(self.base, name)

    def copy(self, of, name):
        to = f"{self.a.out}/{name}.raw"; subprocess.run(["cp", "--reflink=auto", "--sparse=always", of, to], check=True)
        return to

    def on(self, name, disk, seconds, mem=9216):
        more = ["-blockdev", f"driver=raw,node-name=stick,file.driver=file,file.filename={disk},cache.no-flush=on,file.cache.no-flush=on", "-device", "nvme,id=nvme,serial=rv", "-device", "nvme-ns,bus=nvme,drive=stick,atomic.nawupf=255"]
        return self.d.launch_shell(f"{self.a.out}/{name}", smp=6, mem=mem, disk_mib=0, nic=True, qemu_timeout=seconds, extra_qemu_args=more)


def upgraded(m):
    m.ask("stor upgrade")
    for _ in range(60):
        if "no job" in m.ask("vm job"): return
        time.sleep(1)


def words(b):
    disk = b.drive("words")
    with b.on("words", disk, 300) as (sh, _):
        m = Run(sh, b.a.out + "/words/console")
        check("inventory" in m.ask("stor attach cd 0 cd"), "without an inventory there is no CD drive, and that is said")
        upgraded(m); m.ask("vm create web 1024 1 64"); m.ask("vm create two 1024 1 0")
        check("not its arguments" in m.ask("stor attach cd web dc"), "another third word is refused")
        check("machine's disk" in m.ask("stor attach web two cd"), "a machine's disk does not go into a CD drive")
        check("no CD drive" in m.ask("stor detach web cd"), "a machine without a CD drive has none to detach")
        check("attached" in m.ask("stor attach cd two cd"), "a volume goes into a CD drive")
        check("in its CD drive is volume 0" in m.ask("vm list"), "`vm list` shows it"); check("in the CD drive of vm two" in m.ask("stor list"), "and `stor list`"); check("in the CD drive of vm two" in m.ask("stor info cd"), "and `stor info`")
        for line in ("stor delete cd", "stor write cd 0 x", "stor attach cd web"): check("CD drive" in m.ask(line), f"while it is there, `{line}` is refused")
        check("CD drive" in m.ask("vm delete two"), "nor is the machine deleted")
        m.ask("vm start two"); time.sleep(3)
        check("not done" in m.ask("stor detach two cd") or "stop" in m.ask("stor detach two cd"), "nor is it taken out while the machine runs")
        check("cannot" in m.ask("vm suspend two"), "nor is that machine suspended"); check("cannot" in m.ask("vm clone two copy"), "nor cloned as it runs")
        m.ask("vm stop two"); time.sleep(2)
        check("detached" in m.ask("stor detach two cd"), "it comes out of a machine that is stopped")
        check("deleted" in m.ask("stor delete cd"), "and can be deleted then")
    os.unlink(disk)


def person(b):
    disk = b.drive("person")
    with b.on("person", disk, 500) as (sh, _):
        m = Run(sh, b.a.out + "/person/console"); upgraded(m); m.ask("vm create web 4096 2 16384"); m.ask("stor attach cd web cd"); m.ask("vm start web"); m.attach("web")
        if check(m.until("GNU GRUB", 60), "the ISO's menu"):
            m.say("\r"); check(m.until("Linux version", 60), "its kernel"); check(m.until("rich mode|basic mode", 240), "the installer's first question on the console, with nothing typed for that")
            m.say("\r"); check(m.until("English", 60), "it takes keys: the choice of a language")
        m.back()
    os.unlink(disk)


def fetch(b):
    port = serve(os.path.dirname(os.path.abspath(b.a.iso))); size = os.path.getsize(b.a.iso); mib = size // 1048576 + 1; name = os.path.basename(b.a.iso)
    disk = f"{b.a.out}/fetch.raw"; subprocess.run([sys.executable, HERE + "/volumes.py", "make", disk, "40960"], check=True, stdout=subprocess.DEVNULL)
    with b.on("fetch", disk, 1800) as (sh, _):
        m = Run(sh, b.a.out + "/fetch/console"); m.ask("stor format"); m.ask(f"stor create iso {mib}"); m.ask("stor write iso 0 mine"); m.ask("vm create get 1024 2 0"); m.ask("stor attach iso get"); m.ask("vm start get"); m.attach("get")
        if check(m.until("login:|ubuntu@|root@", 120), "a machine whose disk has no system runs from memory"):
            if "login:" in m.text(max(0, len(m.b) - 200)): m.say("ubuntu\r"); m.until("assword:", 30); m.say("ubuntu\r"); m.until(r"\$ ", 30)
            m.say("su -\r"); m.until("assword:", 30); m.say("ubuntu\r"); m.until("# ", 30)
            got = m.type(f"exec 3<>/dev/tcp/10.0.2.2/{port}; printf 'GET /{name} HTTP/1.0\\r\\n\\r\\n' >&3; while IFS= read -r l <&3 && [ ${{#l}} -gt 1 ]; do :; done; dd of=/dev/vda bs=1M iflag=fullblock oflag=direct conv=notrunc status=none <&3; echo wrote-$?; sync; head -c {size} /dev/vda | sha256sum; echo sum-$((1+1))", "sum-2", 1500)
            check(subprocess.run(["sha256sum", b.a.iso], capture_output=True, text=True).stdout[:64] in got, "it downloads the ISO onto its disk, whole")
        m.back(); m.ask("vm stop get"); time.sleep(2); m.ask("stor detach get"); m.ask("vm create web 4096 2 0"); m.ask("stor attach iso web cd"); m.ask("vm start web"); m.attach("web")
        check(m.until("GNU GRUB", 60), "another machine starts from that volume in its CD drive"); m.back()
    os.unlink(disk)


def install(b):
    seed = b.a.out + "/seed"; os.makedirs(seed)
    for f, t in (("user-data", USER_DATA), ("meta-data", ""), ("vendor-data", "")): open(f"{seed}/{f}", "w").write(t)
    disk, port = b.drive("installed"), serve(seed)
    with b.on("install", disk, 2700) as (sh, _):
        m = Run(sh, b.a.out + "/install/console"); upgraded(m); m.ask("vm create web 4096 2 16384"); m.ask("stor attach cd web cd"); m.ask("vm start web"); m.attach("web")
        if not check(m.until("GNU GRUB", 90), "the ISO's menu"): return
        m.say("c"); time.sleep(1); m.say(f"linux /casper/vmlinuz autoinstall ds=nocloud-net\\;s=http://10.0.2.2:{port}/ ---\r", .03); time.sleep(4); m.say("initrd /casper/initrd\r", .03); time.sleep(12); m.say("boot\r")
        if not check(m.until("subiquity/", 300), "the installer runs"): return
        if not check(m.until(r"\] reboot: ", 2000), "it is done, and asks for a restart"): return
        time.sleep(8); m.back(); m.ask("vm stop web"); time.sleep(2); check("detached" in m.ask("stor detach web cd"), "the CD is out"); m.ask("vm start web"); m.attach("web")
        if not check(m.login(), "the installed system starts from its disk alone, and lets one log in"): return
        got = m.type("ls -d /sys/firmware/efi; lsblk -nro NAME,SIZE,MOUNTPOINTS; ping -c2 10.0.2.2 | tail -2; echo kept-$((6*7)) > ~/kept; sync; systemctl --failed --no-legend; echo end-$((1+1))", "end-2", 60)
        check("\n/sys/firmware/efi" in got, "by UEFI"); check(re.search(r"\nvda\S* \S+ /\n", got), "its root is on the volume"); check(" 0% packet loss" in got, "it has the network"); check("failed" not in got.split("echo end-")[-1], "no unit failed")
        m.type("sudo -S -p '' poweroff <<< ratvisor", r"\] reboot: |Power down|System halted", 120); time.sleep(6); m.back()


def again(b):
    disk = b.copy(b.a.disk or b.a.out + "/installed.raw", "again")
    with b.on("again", disk, 600, 14336) as (sh, _):
        m = Run(sh, b.a.out + "/again/console"); check("web: stopped" in m.ask("vm list"), "the machine is there after ratvisor started again"); m.ask("stor attach cd web cd"); m.ask("vm start web"); m.attach("web")
        if not check(m.login(), "its disk comes before the CD"): return
        check("\nkept-42" in m.type("cat ~/kept; echo end-$((1+1))", "end-2"), "what was written is there"); m.back()
        check("cannot" in m.ask("vm clone web two"), "no live clone, and that is said"); check("cannot" in m.ask("vm suspend web"), "nor a suspend"); m.attach("web"); m.say("\r"); time.sleep(1)
        m.type("sudo -S -p '' reboot <<< ratvisor", r"\] reboot: ", 120); check(m.login(), "`reboot` starts it again"); check("\nkept-42" in m.type("cat ~/kept; echo end-$((1+1))", "end-2"), "with its disk")
        m.type("sudo -S -p '' poweroff <<< ratvisor", r"\] reboot: |Power down|System halted", 120); time.sleep(6); m.back(); check("web: stopped" in m.ask("vm list"), "`poweroff` leaves it stopped")
        m.ask("stor detach web cd"); m.ask("vm clone web copy cold", 120); check("started" in m.ask("vm start copy"), "a cold clone of it starts, beside the stopped one, which keeps its memory"); m.attach("copy"); check(m.login(), "and lets one log in"); m.back()
    os.unlink(disk)


def suspended(b):
    disk = b.drive("suspended")
    with b.on("suspended", disk, 600) as (sh, _):
        m = Run(sh, b.a.out + "/suspended/console"); upgraded(m); m.ask("vm create web 512 1 0"); m.ask("vm create two 512 1 0"); m.ask("stor attach cd two cd"); m.ask("vm start two"); m.attach("two")
        check(m.until("GNU GRUB", 60), "a machine reads its CD, in place 1"); m.back(); m.ask("vm stop two"); time.sleep(2); m.ask("stor detach two cd"); m.ask("vm delete two")
        m.ask("vm start web"); m.attach("web"); m.until("login:", 120); m.say("ubuntu\r"); m.until("assword:", 30); m.say("ubuntu\r"); m.until(r"\$ ", 30); m.say("su -\r"); m.until("assword:", 30); m.say("ubuntu\r"); m.until("# ", 30); m.back()

        def ends(line, name, state):
            m.ask(line)
            for _ in range(60):
                if f"{name}: {state}" in (got := m.ask("vm list")) and "no job" in m.ask("vm job"): return True
                time.sleep(1)
            return False

        def sums():
            m.attach("web2"); m.say("\r"); time.sleep(1); got = m.type("sha256sum < /dev/shm/x; echo sum-$((1+1))", "sum-2", 60); m.back()
            return re.findall(r"[0-9a-f]{64}", got)
        check(ends("vm clone web web2", "web2", "running"), "another one is cloned as it runs, to place 1")
        m.attach("web2"); m.say("\r"); time.sleep(1); m.type("mount -o remount,size=400M /dev/shm; perl -e 'print \"\\1\\0\" x 524288 for 1..320' > /dev/shm/x; echo full-$((1+1))", "full-2", 60)
        m.back(); one = sums()
        check(ends("vm suspend web2", "web2", "suspended"), "it is suspended")
        # Nothing takes the CD drive away again before the machine goes on: a ratvisor that gives it one would then write into the memory that is looked at.
        check("suspended" in m.ask("stor attach cd web2 cd"), "then it is given no CD drive"); check("CD drive" not in m.ask("vm list"), "it has none")
        check(ends("vm resume web2", "web2", "running"), "it goes on"); two = sums(); check(one and one == two, "with its memory as it was")
        check(ends("vm suspend web2", "web2", "suspended"), "and is suspended again"); check("suspended" in m.ask("stor detach web2 cd"), "and no CD drive is taken from it")
    os.unlink(disk)


PARTS = {"words": words, "suspended": suspended, "person": person, "fetch": fetch, "install": install, "again": again}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("out"); p.add_argument("iso"); p.add_argument("--tree", default=os.path.dirname(HERE)); p.add_argument("--disk"); p.add_argument("--part", action="append", choices=list(PARTS))
    a = p.parse_args(); a.out, a.tree = os.path.abspath(a.out), os.path.abspath(a.tree); os.makedirs(a.out)
    if not os.path.exists(a.tree + "/images/shell/uefi"): sys.exit("vm-iso.py: no images/shell/uefi: tools/make-firmware.sh makes it")
    b = Bench(a)
    for name in a.part or list(PARTS):
        print(f"== {name}", flush=True)
        try: PARTS[name](b)
        except Exception: traceback.print_exc(file=sys.stdout); check(False, f"{name} came to its end")
    if os.path.exists(b.base): os.unlink(b.base)
    print(f"{right} right, {wrong} wrong"); return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
