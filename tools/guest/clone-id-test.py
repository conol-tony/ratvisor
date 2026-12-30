#!/usr/bin/env python3
"""Tests guest/clone-id, the program in a machine that takes a new identity on when the running machine was copied.

usage: clone-id-test.py OUT --plain [--only CASE ...] [--jobs N]   in plain QEMU/KVM, with a host that this script plays
       clone-id-test.py OUT --ratvisor [--tree DIR]      under ratvisor, with the CPUID leaf itself
       clone-id-test.py --embed                          puts guest/clone-id into tools/guest/user-data again
       clone-id-test.py --list

Exit status: 0 if all is as expected, 1 if not, 77 if something that the test needs is not there yet (BLOCKED).

--plain copies a running Linux by QEMU's saved state, memory and processors, into a second QEMU, while the first goes on.
The guests are the ones that are shipped: images/shell/initrd as tools/make-guest.sh made it, and Ubuntu's cloud image after a first start with
tools/guest/{user-data,network-config,meta-data}. The kernel's command line has ratvisor.ask=ttyS1, so the questions of docs/INTERFACES.md
come over a serial port, where this script answers in ratvisor's place. The network is a namespace of its own: for each VLAN a
Linux station with a DHCP server and IPv6 router advertisements, and between them and the machines a switch that keeps a copy's port shut but for address
configuration until the copy said for its own turn that it is done, as ratvisor has to. OUT gets for each case what was checked (result.json), the
frames with their VLAN (lan.pcap), the consoles, and what the machines said of themselves before and after (identity.txt).

The controls (names with "control-") put a helper with one thing taken out into the guest: there the checks have to fail.

--ratvisor starts a machine in ratvisor's shell and looks at the leaf from inside. DIR is a built checkout (default: this one).

It needs KVM, unprivileged user namespaces, dnsmasq, ip, qemu-img, xorriso and debugfs, and no root.
"""
import argparse, base64, collections, copy as copy_, concurrent.futures, contextlib, fcntl, importlib.util, json, os, re, select, shutil, socket, struct, subprocess, sys, tempfile, threading, time

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
HELPER, SEED = os.path.join(REPO, "guest", "clone-id"), os.path.join(HERE, "user-data")
IMAGES = os.path.join(REPO, "images", "shell")
CLOUD = os.environ.get("UBUNTU_IMAGE", os.path.join(REPO, "images", "ubuntu", "noble-server-cloudimg-amd64.img"))
BLOCKED = 77
LEAF, MAGIC = 0x40000002, 0x64697672
PRIVATE, UNPLUGGED, ACCESS, TRUNK = 0, 1, 2, 3
NOTHING, GIVEN, DHCP = 0, 1, 2
READY, DONE, TAKEN, FAILED = 1, 2, 3, 4
PROGRAM = """.intel_syntax noprefix
sub rsp, 16
next: xor eax, eax; xor edi, edi; mov rsi, rsp; mov edx, 8; syscall; cmp eax, 8; jne out
mov eax, [rsp]; mov ecx, [rsp + 4]; xor ebx, ebx; xor edx, edx; cpuid
mov [rsp], eax; mov [rsp + 4], ebx; mov [rsp + 8], ecx; mov [rsp + 12], edx
mov eax, 1; mov edi, eax; mov rsi, rsp; mov edx, 16; syscall; jmp next
out: mov eax, 60; xor edi, edi; syscall
"""
# An application that knows nothing of all this: it tells the station who it is, 20 times a second, and greets the others that it is told of.
APP = r"""use Socket; $|=1; socket(S,AF_INET,SOCK_DGRAM,0); bind(S,pack_sockaddr_in(7777,INADDR_ANY)) or die; open R,"<","/dev/urandom"; sysread R,$x,8; $x=unpack"H*",$x;
while(1){$n++; chomp(my $h=`cat /proc/sys/kernel/hostname`); my @o=grep{time-$heard{$_}<2}sort keys %heard; send S,"S $h $x $n @o",0,pack_sockaddr_in(7777,inet_aton($_)) for @ARGV;
my $v="";vec($v,fileno S,1)=1; my $u=0; while($u++<20&&select(my $w=$v,undef,undef,0.05)>0){my $a=recv(S,my $b,900,0)or last; my($p,$i)=unpack_sockaddr_in($a); $i=inet_ntoa($i);
if($b=~/^L (.*)/){send S,"H",0,pack_sockaddr_in(7777,inet_aton($_)) for split" ",$1} elsif($b eq "H"){send S,"I",0,$a} elsif($b eq "I"){$heard{$i}=time}} select undef,undef,undef,0.05}"""


def sh(c, **k): return subprocess.run(c, shell=isinstance(c, str), check=True, capture_output=True, text=True, **k).stdout
def ip4(a): return struct.unpack(">I", socket.inet_aton(a))[0]


# ---- The host's side of the questions

class Identity:
    def __init__(self, slot, mode, vlans=(), name=None, mac=None, mtu=1480, dns=0):
        self.slot, self.mode, self.vlans, self.name, self.mtu, self.dns = slot, mode, list(vlans), name or f"web-{slot}", mtu, dns
        self.mac = mac or f"06:52:56:00:00:{slot + 1:02x}"
        self.stable, self.generation, self.id = 100 + slot, 1000 + slot, os.urandom(16)
        self.status, self.challenge, self.read = 1, 0, None

    def answer(self, n):
        mac = bytes.fromhex(self.mac.replace(":", ""))
        if n == 0: return (MAGIC, 1, self.status, self.challenge)
        if self.status == 0: return (0, 0, 0, 0)
        if n == 1: return (self.generation, 0, self.slot, self.mode | len(self.vlans) << 8)
        if n == 2: return (*struct.unpack("<IH", mac), self.stable, 0)
        if n == 3: return struct.unpack("<4I", self.name.encode().ljust(16, b"\0"))
        if n == 4: return struct.unpack("<4I", self.id)
        if n == 5: return (self.mtu, self.dns, 0, 0)
        if 8 <= n < 8 + len(self.vlans):
            vid, how, ip, router = self.vlans[n - 8]
            return (vid | how << 16, ip4(ip) if ip else 0, 24 if ip else 0, ip4(router) if router else 0)
        return (0, 0, 0, 0)


class Host:
    """Answers a machine's questions over its second serial port, and takes its answers as docs/INTERFACES.md says."""
    def __init__(self, path, identity):
        self.now, self.said, self.lock, self.turns = identity, [], threading.Lock(), 0
        self.s = socket.socket(socket.AF_UNIX); self.s.connect(path)
        # What a helper may read at a bad moment, once: the status of the machine before with the rest of this one's (it was copied between the two questions);
        # and that nothing is said, from the second look after an answer was taken on, for a second (ratvisor writes what is new).
        self.torn, self.zero, self.looks, self.did = False, False, 0, None
        self.drag = 0          # seconds that each answer takes, below the helper's 0.5
        self.run = True; self.t = threading.Thread(target=self.loop, daemon=True); self.t.start()

    def loop(self):
        held, at = b"", 0
        while self.run:
            if not select.select([self.s], [], [], 0.05)[0]: continue
            try: got = self.s.recv(4096)
            except OSError: return
            if not got: return
            if time.monotonic() - at > 0.2: held = b""         # half a question that a copy did not end
            if not held: rested = time.monotonic() - at > 0.08
            held, at = held + got, time.monotonic()      # after a rest it is the main loop's glance that asks; a question may come in pieces
            # A helper has one question open. If more are here, this program was late, and it gave the earlier ones up after 0.5 s:
            # an answer to those would be taken for the next question's, and each later one too. (CPUID cannot be late like that.)
            if len(held) >= 16: held = held[(len(held) // 8 - 1) * 8:]
            while len(held) >= 8:
                (leaf, n), held = struct.unpack("<II", held[:8]), held[8:]
                if leaf != LEAF: held = b""; break
                with self.lock:
                    i, op, challenge = self.now, n >> 28, n & 0x0fffffff
                    if op:
                        taken = challenge == i.challenge != 0 and (op == READY if i.status == 2 else 2 <= op <= 4 and i.status == 3)
                        self.said.append((time.monotonic(), op, challenge, taken, i)); r = (int(taken), 0, 0, 0)
                        if taken: i.status, i.challenge = 1, 0
                    else:
                        r = i.answer(n)
                        if n == 0 and self.torn and rested and i.status == 3: r = (*r[:2], 1, 0); self.torn, self.did = False, time.monotonic()
                        if n == 0 and self.zero and i.status == 1 and any(x[3] for x in self.said):
                            self.looks += 1
                            if self.looks == 2: self.did = time.monotonic()
                            if self.looks >= 2 and time.monotonic() < self.did + 1: r = (*r[:2], 0, 0)
                        if n == 15 and i.status == 3 and i.read is None: i.read = time.monotonic()
                if self.drag: time.sleep(self.drag)
                try: self.s.sendall(struct.pack("<4I", *r))
                except OSError: return

    def ask(self, status, identity=None):
        with self.lock:
            i = identity or self.now
            i.status, i.challenge = status, int.from_bytes(os.urandom(4), "big") % 0x0ffffffe + 1
            self.now = i; self.turns += 1
            return i.challenge

    def wait(self, challenge, seconds):
        """(operation, seconds that it took) for the answer that was taken for this challenge, or None."""
        t = time.monotonic()
        while time.monotonic() - t < seconds:
            for at, op, c, taken, _ in list(self.said):
                if c == challenge and taken: return op, at - t
            time.sleep(0.01)
        return None

    def begun(self, seconds=20):
        """Waits until the machine has read all of its new identity, and is some way into the work for it."""
        t = time.monotonic()
        while self.now.read is None and time.monotonic() - t < seconds: time.sleep(0.01)
        time.sleep(0.3); return self.now.read is not None

    def close(self): self.run = False; self.s.close()


# ---- The network

PCAP = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
SQUAT = bytes.fromhex("0200000000ee")
def ether(f): return struct.unpack_from(">H", f, 12)[0]


def setup_only(f):
    """What may pass before a copy is done: ARP, DHCP, and IPv6 neighbour discovery and MLD."""
    t = ether(f)
    if t == 0x806: return True
    if t == 0x800: return f[23] == 17 and struct.unpack_from(">HH", f, 14 + (f[14] & 15) * 4) in ((68, 67), (67, 68))
    if t == 0x86DD:
        n, at = f[20], 54
        if n == 0 and len(f) > 62: n, at = f[54], 62
        return n == 58 and len(f) > at and (f[at] in range(130, 138) or f[at] == 143)
    return False


def acks(f):
    """Whether it is a DHCPACK."""
    if ether(f) != 0x800 or f[23] != 17: return False
    at = 14 + (f[14] & 15) * 4; return struct.unpack_from(">HH", f, at) == (67, 68) and b"\x35\x01\x05" in f[at + 8 + 240:]


def declines(f):
    """Whether it is a DHCPDECLINE."""
    if ether(f) != 0x800 or f[23] != 17: return False
    u = 14 + (f[14] & 15) * 4
    return struct.unpack_from(">HH", f, u) == (68, 67) and b"\x35\x01\x04" in f[u + 8 + 240:]


class Port:
    def __init__(self, path, identity, vids, state):
        self.to, self.vids, self.state, self.trunk = path + ".nic", vids, state, identity.mode == TRUNK
        self.mac = bytes.fromhex(identity.mac.replace(":", ""))
        self.only = {ip4(v[2]) for v in identity.vlans if v[1] == GIVEN}         # ratvisor's own networks: its address and no other
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); self.s.bind(path + ".sw"); self.s.setblocking(False)
        self.count, self.wire, self.four, self.six = collections.Counter(), collections.Counter(), set(), set()
        self.claims, self.asks = {}, {}     # the addresses that its ARP frames say are its own, and when first; when it asked for each one without saying that: (VLAN, address)
        self.data = set()       # as four, without what may pass before a copy is done


class Lan:
    def __init__(self, d, out, nets, squat=()):
        """nets: {vid: (prefix, dhcp)}, dhcp None, "" for .100-.120, or more arguments for dnsmasq. squat: addresses that a silent station has."""
        # What the squatters' answers do: seconds that each comes late, how many there are before the rest is lost, and whether a server hears that an address was declined.
        # Without that it offers the same one again, as ratvisor's does, which gives a place's address whoever has it.
        self.slow, self.answers, self.deaf, self.asked, self.later, self.replied = 0, None, False, 0, [], []
        self.once = None   # (from when on, seconds): one more answer, that much late, whatever answers says
        self.held = None   # a host whose answers are slow from a DHCPACK until the next question for an address of the squatters'
        self.mute = 0      # for how many seconds, from the first on, the routers' answers to "who has" are lost
        self.ports, self.taps, self.squat, self.procs, self.heard = [], {}, {socket.inet_aton(a) for a in squat}, [], {}
        self.cap = open(f"{out}/lan.pcap", "wb"); self.cap.write(PCAP); self.lock = threading.Lock(); self.run = True
        sh("ip link set lo up; sysctl -qw net.ipv4.ip_forward=0 net.ipv4.conf.all.arp_ignore=1 net.ipv6.conf.all.forwarding=1")
        for v, (net, dhcp) in nets.items():
            fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK); fcntl.ioctl(fd, 0x400454CA, struct.pack("16sH22x", b"v%d" % v, 0x1002)); self.taps[v] = fd
            sh(f"ip addr add {net}.1/24 dev v{v}; ip addr add {net}.250/24 dev v{v}; ip -6 addr add fd40:{v}::1/64 dev v{v} nodad; ip link set v{v} up")
            if dhcp is None: continue
            self.procs.append(subprocess.Popen(["dnsmasq", "--no-daemon", "--conf-file=/dev/null", "--port=0", f"--interface=v{v}", "--bind-interfaces", "--except-interface=lo", "--user=root",
                "--dhcp-authoritative", "--no-ping", "--dhcp-sequential-ip", *(dhcp.split() or [f"--dhcp-range={net}.100,{net}.120,255.255.255.0,10m"]), f"--dhcp-range=fd40:{v}::,ra-only", "--enable-ra",
                f"--dhcp-leasefile={d}/leases-{v}", f"--pid-file={d}/dns-{v}.pid"], stderr=open(f"{out}/dnsmasq-{v}.log", "w")))
            self.serve = self.procs[0].args
        self.leases = lambda: "".join(open(f"{d}/leases-{v}").read() for v in nets if os.path.exists(f"{d}/leases-{v}"))
        self.u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.u.bind(("", 7777)); self.u.setblocking(False)
        self.t = threading.Thread(target=self.loop, daemon=True); self.t.start()

    def note(self, vid, f):
        t = time.time(); f = f[:12] + struct.pack(">HH", 0x8100, vid) + f[12:]; self.cap.write(struct.pack("<IIII", int(t), int(t % 1 * 1e6), len(f), len(f)) + f)

    def out(self, p, vid, f):
        if p.state == "closed" or (f[0] & 1 == 0 and f[:6] != p.mac) or (p.state == "handoff" and not setup_only(f)): return
        if p.trunk: f = f[:12] + struct.pack(">HH", 0x8100, vid) + f[12:]
        try: p.s.sendto(f, p.to)
        except OSError: p.count["not taken"] += 1

    def forward(self, vid, f, came=None):
        if self.mute and came is None and ether(f) == 0x806 and f[20:22] == b"\0\2" and f[31] == 1:
            self.mute_from = getattr(self, "mute_from", time.monotonic())
            if time.monotonic() - self.mute_from < self.mute: return
        self.note(vid, f)
        if self.deaf and declines(f): self.declined = getattr(self, "declined", 0) + 1; return
        if self.held and came is None and acks(f): self.held.drag = 0.15
        for p in self.ports:
            if p is not came and vid in p.vids: self.out(p, vid, f)
        if came is not None and vid in self.taps: os.write(self.taps[vid], f)
        if ether(f) == 0x806 and f[38:42] in self.squat and f[21] == 1:
            self.asked += 1; slow = self.slow
            if self.held: self.held.drag = 0; self.held = None
            if self.once and time.monotonic() >= self.once[0]: slow = self.once[1]; self.once = None
            elif self.answers is not None and self.asked > self.answers: return
            self.later.append((time.monotonic() + slow, vid, f[6:12] + SQUAT + f[12:20] + b"\0\2" + SQUAT + f[38:42] + f[22:32] + bytes(18))); self.due()

    def due(self):
        now = time.monotonic(); ready = [x for x in self.later if x[0] <= now]; self.later = [x for x in self.later if x[0] > now]
        for _, vid, f in ready: self.replied.append(now); self.forward(vid, f)

    def take(self, p, f):
        vid = p.vids[0] if p.vids else 0
        if len(f) >= 18 and ether(f) == 0x8100:
            vid = struct.unpack_from(">H", f, 14)[0] & 4095; f = f[:12] + f[16:]
            if not p.trunk or vid not in p.vids: p.count["drop: VLAN"] += 1; return
        elif p.trunk or not p.vids: p.count["drop: no VLAN"] += 1; return
        if p.state == "closed": p.count["drop: closed"] += 1; return
        if f[6:12] != p.mac: p.count["drop: not its card's address"] += 1; return
        if p.state == "handoff" and not setup_only(f): p.count["drop: data before the end"] += 1; return
        if ether(f) == 0x800 and p.only and p.state == "open" and not setup_only(f) and ip4(socket.inet_ntoa(f[26:30])) not in p.only: p.count["drop: not its address"] += 1; return
        if ether(f) == 0x806 and f[28:32] != bytes(4): p.claims.setdefault(socket.inet_ntoa(f[28:32]), time.monotonic())
        elif ether(f) == 0x806 and f[21] == 1: p.asks.setdefault((vid, socket.inet_ntoa(f[38:42])), []).append(time.monotonic())
        p.count["passed"] += 1; p.wire[f[6:12].hex(":")] += 1
        if ether(f) == 0x86DD and f[22:38] != bytes(16): p.six.add(socket.inet_ntop(socket.AF_INET6, f[22:38]))
        if ether(f) == 0x800 and f[26:30] != bytes(4): p.four.add(socket.inet_ntoa(f[26:30])); setup_only(f) or p.data.add(socket.inet_ntoa(f[26:30]))
        self.forward(vid, f, p)

    def loop(self):
        while self.run:
            ports = list(self.ports); r = select.select([p.s for p in ports] + list(self.taps.values()) + [self.u], [], [], 0.05)[0]
            with self.lock:
                self.due()
                for p in ports:
                    if p.s in r:
                        with contextlib.suppress(BlockingIOError):
                            for _ in range(32): self.take(p, p.s.recv(65536))
                for v, fd in self.taps.items():
                    if fd in r: self.forward(v, os.read(fd, 65536))
            if self.u in r:
                m, a = self.u.recvfrom(2000)
                if m[:2] != b"S ": continue
                w, now = m.decode().split(), time.monotonic()
                e = self.heard.setdefault((a[0], w[1]), {"times": [], "n": [], "others": set()}); e["times"].append(now); e["n"].append(int(w[3])); e["others"] |= set(w[4:]); e["secret"] = w[2]
                net = a[0].rsplit(".", 1)[0] + "."
                self.u.sendto(("L " + " ".join({i for (i, _), x in self.heard.items() if i.startswith(net) and i != a[0] and now - x["times"][-1] < 1})).encode(), a)

    def of(self, name): return {k[0]: v for k, v in list(self.heard.items()) if k[1] == name}

    def close(self):
        self.run = False; self.t.join(); self.cap.close(); self.u.close()
        for p in self.procs: p.terminate(); p.wait()
        for fd in self.taps.values(): os.close(fd)


# ---- The machines

class Qmp:
    def __init__(self, path):
        end = time.monotonic() + 20
        while True:
            self.s = socket.socket(socket.AF_UNIX)
            try: self.s.connect(path); break
            except OSError:
                self.s.close()
                if time.monotonic() > end: raise
                time.sleep(0.05)
        self.f = self.s.makefile("rw"); self.f.readline(); self("qmp_capabilities")

    def __call__(self, cmd, **args):
        self.f.write(json.dumps({"execute": cmd, "arguments": args}) + "\n"); self.f.flush()
        while True:
            r = json.loads(self.f.readline() or "{}")
            if "event" in r: continue
            if "return" not in r: raise RuntimeError(f"{cmd}: {r}")
            return r["return"]

    def migrated(self):
        while (s := self("query-migrate")["status"]) not in ("completed", "failed"): time.sleep(0.02)
        if s == "failed": raise RuntimeError("the machine's state was not copied")


class Machine:
    def __init__(self, d, name, identity, path, initrd=None, disk=None, seed=None, cloud=False, incoming=False, more=""):
        self.d, self.name, base = d, name, f"{d}/{name}"
        self.text = b""; self.cloud = cloud
        args = ["qemu-system-x86_64", "-enable-kvm", "-machine", "q35", "-cpu", "host", "-smp", "4", "-m", "1024" if cloud else "768", "-display", "none", "-nodefaults",
            "-serial", f"unix:{base}.con,server=on,wait=off", "-serial", f"unix:{base}.id,server=on,wait=off", "-qmp", f"unix:{base}.qmp,server=on,wait=off",
            "-netdev", f"dgram,id=n,local.type=unix,local.path={path}.nic,remote.type=unix,remote.path={path}.sw", "-device", f"virtio-net-pci,netdev=n,mac={identity.mac},romfile=",
            "-kernel", f"{IMAGES}/vmlinuz", "-initrd", f"{IMAGES}/initrd-disk" if cloud else initrd]
        line = "console=ttyS0 quiet ratvisor.ask=ttyS1 "
        if cloud: line += "root=LABEL=cloudimg-rootfs ro systemd.mask=snapd.service systemd.mask=snapd.seeded.service systemd.mask=systemd-networkd-wait-online.service "
        else: line += f"ratvisor.vm={identity.slot} "
        args += ["-append", line + more]
        if disk: args += ["-blockdev", f"qcow2,node-name=disk,file.driver=file,file.filename={disk}", "-device", "virtio-blk-pci,drive=disk"]
        if seed: args += ["-drive", f"if=none,id=seed,file={seed},format=raw,readonly=on", "-device", "virtio-blk-pci,drive=seed"]
        if incoming: args += ["-incoming", "defer"]
        self.p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stderr=open(base + ".err", "w")); self.qmp = Qmp(base + ".qmp")
        self.host = Host(base + ".id", identity)
        self.c = socket.socket(socket.AF_UNIX); self.c.connect(base + ".con")

    def until(self, want, seconds):
        end, at = time.monotonic() + seconds, getattr(self, "seen", 0)
        while time.monotonic() < end:
            if m := re.search(want, self.text[at:]): self.seen = at + m.end(); return self.text[at:at + m.end()]
            if select.select([self.c], [], [], 0.1)[0]: self.text += self.c.recv(65536)
        raise TimeoutError(f"{self.name}: no {want!r} on the console within {seconds} s; it ends with {self.text[-300:]!r}")

    def login(self, seconds=120):
        self.until(rb"login: ", seconds); self.c.sendall(b"ubuntu\n" if self.cloud else b"root\n")
        self.until(rb"assword: ", 20); self.c.sendall(b"ubuntu\n"); self.until(rb"[$#] ", 30)
        if self.cloud: self.c.sendall(b"sudo -s\n"); time.sleep(0.5)
        self.c.sendall(b"stty -echo; PS1=; bind 'set enable-bracketed-paste off'; unalias -a; set +m; dmesg -n 1; echo READ''Y\n"); self.until(rb"READY\r?\n", 30)

    def do(self, command, seconds=30):
        m = os.urandom(4).hex(); self.c.sendall(f"{command}\necho {m[:4]}''{m[4:]}\n".encode())
        return self.until(rf"(?s){m}\r?\n".encode(), seconds).decode(errors="replace").replace("\r", "").rsplit(m, 1)[0]

    def put(self, path, text):
        self.do(f": > {path}.b")
        b = base64.b64encode(text.encode()).decode()
        for i in range(0, len(b), 900): self.do(f"printf %s {b[i:i + 900]} >> {path}.b")
        self.do(f"base64 -d {path}.b > {path}; rm {path}.b")

    def talk(self, *targets):
        self.put("/tmp/app.pl", APP); self.do(f"setsid perl /tmp/app.pl {' '.join(targets)} < /dev/null > /dev/null 2>&1 &")

    def about(self):
        t = self.do("echo name $(cat /proc/sys/kernel/hostname); echo machine $(cat /etc/machine-id); for i in /sys/class/net/*; do echo link ${i##*/} $(cat $i/address) mtu $(cat $i/mtu); done;"
            " awk '/\\|-- /{a=$2} /32 host LOCAL/{print \"four\", a}' /proc/net/fib_trie | sort -u;"
            " awk '{print \"six\", $1, $5, $6}' /proc/net/if_inet6; awk 'NR>1{print \"route\", $1, $2, $3}' /proc/net/route; awk 'NR>1{print \"neighbour\", $1, $4, $6}' /proc/net/arp; grep nameserver /etc/resolv.conf")
        r = {k: re.findall(rf"^{k} (.*)$", t, re.M) for k in ("name", "machine", "link", "four", "six", "route", "neighbour")}
        r["text"] = t; r["four"] = [a for a in r["four"] if not a.startswith("127.")]; r["six"] = [a for a in r["six"] if not a.endswith(" lo")]
        return r

    def save(self, to, disk=None):
        """Stops it, writes its state, has its disk go on in a new layer, and lets it run again. How long it stood still."""
        t = time.monotonic(); self.qmp("stop")
        if disk: self.qmp("blockdev-snapshot-sync", **{"node-name": "disk", "snapshot-file": disk, "snapshot-node-name": "disk2", "format": "qcow2"})
        self.qmp("migrate-set-parameters", **{"announce-rounds": 0, "max-bandwidth": 1 << 34}); self.qmp("migrate", uri="file:" + to); self.qmp.migrated()
        self.qmp("cont"); return time.monotonic() - t

    def load(self, frm): self.qmp("migrate-set-parameters", **{"announce-rounds": 0}); self.qmp("migrate-incoming", uri="file:" + frm); self.qmp.migrated()

    def end(self, out=None):
        with contextlib.suppress(OSError):
            while select.select([self.c], [], [], 0.05)[0] and (b := self.c.recv(65536)): self.text += b
        self.p.kill(); self.p.wait(); self.host.close(); self.c.close()
        if out: open(f"{out}/{self.name}.console.txt", "wb").write(self.text)


def cpio(files):
    """A newc archive of {path: bytes}, to go after an initrd: what comes later wins."""
    out = bytearray()
    for i, (name, data) in enumerate([*files.items(), ("TRAILER!!!", b"")]):
        n = name.encode() + b"\0"; f = [i + 1, 0o100755 if data else 0, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(n), 0]
        for part in (b"070701" + b"".join(b"%08X" % x for x in f) + n, data): out += part; out += bytes(-len(out) % 4)
    return bytes(out) + bytes(-len(out) % 512)


# ---- The cases

def dhcp(*vids): return [(v, DHCP, None, None) for v in vids]
OUTSIDE = {10: ("10.40.10", ""), 20: ("10.40.20", "")}
def private(slot): return [(0, GIVEN, f"10.213.{slot}.2", f"10.213.{slot}.1")]
def managed(slot): return [(10, GIVEN, f"10.40.10.{slot + 2}", "10.40.10.1")]

# What the port is: mode, VLANs for a slot, the switch's VLANs for a slot, the networks outside, whom the application talks to.
KINDS = {
    "private": (PRIVATE, private, lambda s: [1000 + s], {1000 + s: (f"10.213.{s}", f"--dhcp-range=10.213.{s}.2,10.213.{s}.2,255.255.255.0,10m") for s in range(3)}, lambda s: [f"10.213.{n}.1" for n in range(3)]),
    "managed": (ACCESS, managed, lambda s: [10], {10: ("10.40.10", "--dhcp-range=10.40.10.2,static " + " ".join(f"--dhcp-host=06:52:56:00:00:{s + 1:02x},10.40.10.{s + 2}" for s in range(3)))}, lambda s: ["10.40.10.250"]),
    "access": (ACCESS, lambda s: dhcp(10), lambda s: [10], OUTSIDE, lambda s: ["10.40.10.250"]),
    "trunk": (TRUNK, lambda s: dhcp(10, 20), lambda s: [10, 20], OUTSIDE, lambda s: ["10.40.10.250", "10.40.20.250"]),
    "mac-only": (ACCESS, lambda s: [(10, NOTHING, None, None)] if s else dhcp(10), lambda s: [10], OUTSIDE, lambda s: ["10.40.10.250"]),
    "unplugged": (UNPLUGGED, lambda s: [], lambda s: [], OUTSIDE, lambda s: ["10.40.10.250"]),
}
# case: (kind, what is different)
BASE = {
    **{k: (k, "") for k in KINDS},
    "access-duplicate": ("access", "duplicate"), "trunk-duplicate": ("trunk", "duplicate"), "access-all-taken": ("access", "all-taken"), "same-offer": ("access", "same-offer"), "late-answer": ("access", "late-answer"), "freed": ("access", "freed"), "late-start": ("access", "late-start"), "late-again": ("access", "late-again"), "zero-read": ("access", "zero-read"), "torn-read": ("access", "torn-read"), "private-taken": ("private", "private-taken"),
    "no-dhcp": ("access", "no-dhcp"), "nonsense": ("access", "nonsense"), "no-helper": ("access", "no-helper"), "typed-address": ("access", "typed"),
    "asked-late": ("private", "late"), "router-late": ("private", "router-late"), "copy-of-copy": ("trunk", "again"), "another-turn": ("access", "turn"), "resume": ("access", "resume"), "lease-lost": ("access", "lease-lost"), "cold": ("access", "cold"), "stale-disk": ("access", "stale-disk"),
}
ONCE = ("same-offer", "zero-read", "torn-read")      # the owner answers once in all, and the server goes on offering the address
CLOUD_CASES = {f"cloud-{k}": (k, "") for k in KINDS} | {"cloud-taken": ("access", "all-taken"), "cloud-typed-address": ("access", "typed"), "cloud-no-helper": ("access", "no-helper"), "cloud-another-turn": ("access", "turn"), "cloud-cold": ("access", "cold")}
# control: (kind, difference, what is taken out of the helper, what has to go wrong)
# Without both places in which the helper waits for late answers: either finds what the other missed.
UNHEARD = [("    late_answers();\n    for (@links)", "    for (@links)"), ("    late_answers();                                                       # for", "    # for")]
# As the main loop was in 5ec2af2: what it glanced at counts as seen to, whatever all of it said then.
GLANCED = ("    $last = $read->{glance};", "    $last = $g;")
NOTHING_SAID = ("    if (!$read->{status}) { doze(0.1); next } ", "    ")
# What is wrong has to have been seen to happen. So a control may name what has to be right too: a helper that stands still does nothing wrong.
def seen(expect, res):
    expect = (expect,) if isinstance(expect, str) else expect
    return any(expect[0] in k and not v for k, v in res.items()) and all(any(e in k and v for k, v in res.items()) for e in expect[1:])
CONTROLS = {
    "control-late-answer": ("access", "turn", [("sub moved { my $w = who();", "sub moved { return 0; my $w = who();"), ("$now->{challenge} & 0x0fffffff", "who()->{challenge} & 0x0fffffff")], "answers only for the turn that it did the work for"),
    "control-early-answer": ("access", "", [("    network($w, $card);\n    if (!$same)", "    answer($DONE); network($w, $card);\n    if (!$same)")], "had an address when it said that it was done"),
    "control-keeps-card": ("access", "", [("    set_hardware($card, $w->{mac});\n    go_on();", "    go_on();"), ('    fail($FAILED, "$card has another address") if hardware($card) ne $w->{mac};\n', "")], "the copy says that it is done"),
    "control-no-probe": ("access", "duplicate", [('while (defined(my $f = hear($o->{r}, $until))) {\n            next if length $f < 42;', 'while (defined(my $f = hear($o->{r}, $until))) {\n            next unless $self;'), *UNHEARD], "an address that another has was not taken"),
    "control-forgets-declined": ("access", "same-offer", [("        next if $declined{ $offer->{ip} };", "        "), ("$declined{ $got->{ip} } || another_has", "another_has"), ("    if (clock() < $was->[1] + $QUIET) { $open[-1]{known} = $which if $now->{mode} != $PRIVATE; return $was->[0] }\n", "")], "it told nobody that a taken one is its own"),
    "control-forgets-next-try": ("access", "same-offer", [("    if (clock() < $was->[1] + $QUIET) { $open[-1]{known} = $which if $now->{mode} != $PRIVATE; return $was->[0] }\n", "")], "nor at any later try"),
    # As it was in f25323b: the time before the first question counts; what a later try does not hear at once is not heard; one link after the other.
    "control-early-window": ("access", "late-start", [("    for (1 .. 3) {\n        go_on();   ", "    $o->{first} = clock();\n    for (1 .. 3) {\n        go_on();   ")], "it told nobody that a taken one is its own"),
    "control-deaf-again": ("access", "late-again", [("$open[-1]{known} = $which if", "pop @open if")], ("60 s passed between the last answer and that", "it did try again", "the owner answered once more, to a later try", "it takes the address in the end")),
    "control-one-link": ("trunk", "", [("    for my $o (@open) {\n        next if", "    for my $o (@open[0 .. !!@open - 1]) {\n        next if")], ("each second, on every VLAN by itself", "the copy has one address on each VLAN")),
    "control-zero-ends": ("access", "zero-read", [GLANCED, NOTHING_SAID, ("        if ($none) { doze(0.02); next }", "        return { status => 0, key => \"none\" } if $none;")], ("it did try again", "the bad read was given")),
    "control-torn-counts": ("access", "torn-read", [GLANCED], ("it did try again", "the bad read was given")),
    "control-deaf-later": ("access", "late-answer", [*UNHEARD], "it told nobody that a taken one is its own"),
    "control-keeps-id": ("access", "", [("    set_machine_id($w->{id});\n    set_name", "    set_name")], "name and machine ID are new"),
    "control-keeps-address": ("mac-only", "", [("            my ($a) = addresses($link) or last;", "            last;"), ('        fail($FAILED, "$link keeps an address") if addresses($link);\n', ""), ('{ $old{$_} and fail($FAILED, "it still has an address of the first machine\'s") for known($card) }', "{}")], "without addresses of its own or the first one's"),
    "control-half-done": ("private", "router-late", [(" && way_out() == ($v->{router} || 0)", ""), ("            eval { strip($card) } if $r != $DONE;", "")], "it has its way out in the end"),
    "control-typed": ("access", "typed", [("    return \"it is not yet who ratvisor says\" if $applied ne $w->{self};\n    my $card = card() // return", "    return; my $card = card() // return")], "refuses to be copied"),
}


def prepare_cloud(out, d, log):
    """The cloud image after its first start with the seed as it is shipped: the test of a fresh image, and the disk for the other cases."""
    disk = f"{out}/cloud.qcow2"; seed = f"{out}/seed.iso"; key = f"{out}/cloud.key"
    want = "".join(sh(["sha256sum", f"{HERE}/{f}"]).split()[0] for f in ("user-data", "network-config", "meta-data"))
    if os.path.exists(key) and open(key).read() == want: return disk, seed
    for f in (disk, seed, key):
        with contextlib.suppress(FileNotFoundError): os.unlink(f)
    subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-output", seed, "-volid", "cidata", "-joliet", "-rock", "user-data", "meta-data", "network-config"], cwd=HERE, check=True, capture_output=True)
    sh(["qemu-img", "create", "-q", "-f", "qcow2", "-b", os.path.realpath(CLOUD), "-F", "qcow2", disk, "8G"])
    i = Identity(0, PRIVATE, private(0)); lan = Lan(d, out, KINDS["private"][3]); m = None
    try:
        p = Port(f"{d}/p0", i, [1000], "open"); lan.ports.append(p)
        m = Machine(d, "fresh", i, f"{d}/p0", disk=disk, seed=seed, cloud=True); m.login(300)
        said = m.do("cloud-init status --wait; systemctl is-active ratvisor-clone-id; sha256sum /usr/local/sbin/ratvisor-clone-id; journalctl --no-pager -u ratvisor-clone-id -o cat", 300)
        log("the fresh cloud image has the helper from its seed, and it runs", re.search(r"^active$", said, re.M) and sh(["sha256sum", HELPER]).split()[0] in said and "this is machine 0" in said, said.strip().splitlines()[-1])
        m.c.sendall(b"poweroff\n"); m.p.wait(90)
        open(key, "w").write(want)
    finally:
        if m: m.end(out)
        lan.close()
    return disk, seed


def case(out, name, kind, how, change=(), cloud=False, common=None):
    mode, vlans, vids, nets, peers = KINDS[kind]
    os.makedirs(out, exist_ok=True); d = tempfile.mkdtemp(prefix="rvid-", dir=os.environ.get("TMPDIR", "/var/tmp")); res, notes, about = {}, {}, []
    def ok(what, good, note=""):
        res[what] = bool(good); notes[what] = str(note); print(("[ok]    " if good else "[WRONG] ") + f"{name}: {what}" + (f": {note}" if note != "" else ""), flush=True); return bool(good)
    def new(slot): return Identity(slot, mode, vlans(slot), dns=ip4(vlans(slot)[0][3]) if vlans(slot) and vlans(slot)[0][3] else 0)
    def plug(i, state, n): p = Port(f"{d}/p{n}", i, vids(i.slot), state); lan.ports.append(p); return p
    def keep(m, when): a = m.about(); about.append(f"== {m.name}, {when} ==\n{a['text']}"); return a
    def log(m): return m.do("journalctl --no-pager -b -u ratvisor-clone-id -o cat" if cloud else "cat /run/ratvisor-clone-id.log")
    squat = {"duplicate": ["10.40.10.101", "10.40.20.101"], "all-taken": [f"10.40.10.{i}" for i in range(101, 121)], "private-taken": ["10.213.1.2"], "same-offer": ["10.40.10.101"], "late-answer": ["10.40.10.101"], "freed": ["10.40.10.101"], "late-start": ["10.40.10.101"], "late-again": ["10.40.10.101"], "zero-read": ["10.40.10.101"], "torn-read": ["10.40.10.101"]}.get(how, [])
    if name == "cloud-taken": squat = [f"10.40.10.{i}" for i in range(101, 121)]
    ms, disk, seed, initrd = [], None, None, None
    lan = Lan(d, out, nets, squat); lan.mute = 2 if how == "router-late" else 0
    if how in ONCE: lan.answers, lan.deaf = 1, True
    if how == "late-answer": lan.slow, lan.deaf = 4.5, True
    if how in ("freed", "late-again"): lan.deaf = True
    if how == "late-start": lan.slow, lan.deaf = 6, True
    try:
        if cloud:
            disk, seed = f"{d}/one.qcow2", common[1]; sh(["qemu-img", "create", "-q", "-f", "qcow2", "-b", common[0], "-F", "qcow2", disk])
        else:
            initrd = f"{d}/initrd"; data = open(f"{IMAGES}/initrd", "rb").read(); extra = {}
            if change:
                text = open(HELPER).read()
                for old, to in change:
                    assert text.count(old) == 1, f"{name}: what is to be changed is there {text.count(old)} times: {old}"
                    text = text.replace(old, to)
                extra["usr/sbin/ratvisor-clone-id"] = text.encode()
            if how == "no-helper": extra["usr/sbin/ratvisor-clone-id"] = b"#!/bin/sh\nexit 1\n"
            open(initrd, "wb").write(data + bytes(-len(data) % 512) + (cpio(extra) if extra else b""))
            if how in ("cold", "stale-disk"): disk = f"{d}/one.qcow2"; sh(["qemu-img", "create", "-q", "-f", "qcow2", disk, "2G"])
        one = new(0); one.status = 0 if how == "late" else 1; port = plug(one, "open", 0)
        a = Machine(d, "first", one, f"{d}/p0", initrd, disk, seed, cloud); ms.append(a)
        if mode == UNPLUGGED: a.qmp("set_link", name="n", up=False)
        a.login()
        if how == "no-helper" and cloud: a.do("systemctl stop ratvisor-clone-id")
        a.talk(*peers(0))
        t = time.monotonic()
        while mode != UNPLUGGED and how != "no-helper" and len({k[0] for k in lan.heard}) < len(one.vlans) and time.monotonic() - t < 40: time.sleep(0.1)
        while how not in ("no-helper", "late") and "this is machine" not in log(a) and time.monotonic() - t < 120: time.sleep(0.3)
        if how == "router-late":
            # The router says nothing for as long as the helper asks. It tries again after 5 s; an address alone is not all that it is to have.
            time.sleep(12); now = keep(a, "later"); text = log(a); about.append("the helper's log:\n" + text)
            ok("the router did not answer at first", "does not answer" in text, text.strip().splitlines()[-1]); ok("it has its address", now["four"] == ["10.213.0.2"], now["four"])
            ok("it has its way out in the end", any("10.213.0.1" in x or "0100D50A" in x for x in now["route"]), now["route"]); return res, notes
        time.sleep(1); before = keep(a, "before"); mine = before["name"][0]; b4 = lan.of(mine)
        if mode != UNPLUGGED and how != "no-helper": ok("the first machine has its addresses, and talks to the station on each VLAN", len(b4) == len(one.vlans), sorted(b4))
        if how == "typed": a.do("ip addr add 10.40.10.77/24 dev $(ls /sys/class/net | grep ^e)" if cloud else """perl -MSocket -e 'socket(S,2,2,0); ioctl(S,0x8916,pack("a16 a24","eth0:1",pack_sockaddr_in(0,inet_aton("10.40.10.77")))) or die'""")

        if how == "stale-disk":
            # The system on a disk is the one that was put there: an /init of 0.1 has no helper, whatever the initrd has.
            a.do("sed -i '/ratvisor-clone-id/d' /init; sync"); a.end(); ms.remove(a); lan.ports.clear(); two = new(1); plug(two, "open", 1)
            b = Machine(d, "stale", two, f"{d}/p1", initrd, disk); ms.append(b); b.login()
            ok("a disk with an older system on it has no helper, so it refuses to be copied", b.host.wait(b.host.ask(2), 3) is None); return res, notes
        if how == "cold":
            a.do("sync"); time.sleep(0.5); a.end(out); ms.remove(a); lan.ports.clear()
            copy = f"{d}/two.qcow2"; shutil.copy(disk, copy); two = new(1); two.stable = 777; p2 = plug(two, "open", 1)
            b = Machine(d, "cold", two, f"{d}/p1", initrd, copy, seed, cloud); ms.append(b); b.login(); b.talk(*peers(1)); t = time.monotonic()
            while "this is machine" not in log(b) and time.monotonic() - t < 120: time.sleep(0.3)
            time.sleep(3); now = keep(b, "after its own start")
            ok("the disk's copy is another machine at its first start: card, name, machine ID and address", now["name"] != before["name"] and now["machine"] != before["machine"] and not set(now["four"]) & set(before["four"]) and now["four"], [now["name"], now["four"]])
            ok("only its own card's address came to the wire", set(p2.wire) == {two.mac}, dict(p2.wire)); ok("it talks to the station", lan.of(now["name"][0])); return res, notes

        # "late": until now this ratvisor said nothing in the leaf, so the machine has its addresses as in 0.1.
        if how == "late": one.vlans, one.mtu, one.dns, one.name = [], 0, 0, ""
        ready = a.host.wait(a.host.ask(2), 4)
        if how == "late":
            time.sleep(3); times = lan.of(mine)["10.213.0.2"]["times"]
            ok("its network went on while it was asked", max(y - x for x, y in zip(times, times[1:])) < 0.8); ok("it is the machine that it was", {k: v for k, v in keep(a, "asked").items() if k in ("name", "link", "four", "route")} == {k: before[k] for k in ("name", "link", "four", "route")})
        if how in ("no-helper", "typed"):
            ok("the first machine refuses to be copied", ready is None, "" if how == "no-helper" else log(a).strip().splitlines()[-1])
            time.sleep(0.5); ok("and goes on", how == "no-helper" or time.monotonic() - max(v["times"][-1] for v in lan.of(mine).values()) < 1); return res, notes
        if not ready: about.append(f"the first machine's helper, asked and silent, load {os.getloadavg()[0]:.0f}:\n" + a.do("ps -eo pid,etimes,stat,wchan:20,args | grep -v '\\]$'; cat /proc/uptime; systemctl list-jobs --no-pager 2> /dev/null") + log(a))
        ok("the first machine says that it can be copied", ready and ready[0] == READY, f"after {ready[1]:.2f} s" if ready else "")
        if how == "lease-lost":
            # Its address was given up while it slept, and at first nobody gives it another: it has to go on asking.
            for p in lan.procs: p.terminate(); p.wait()
            nak = [x.replace(".100,", ".50,").replace(".120,", ".60,") for x in lan.serve]; os.unlink(f"{d}/leases-10")
            lan.procs = [subprocess.Popen([x.replace(".50,10.40.10.60,255.255.255.0,", ".50,static,") for x in nak], stderr=open(f"{out}/dnsmasq-none.log", "w"))]
            none = lan.procs[0]; time.sleep(0.5)
            with a.host.lock: one.generation += 500
            time.sleep(14); gone = keep(a, "without a lease"); none.terminate(); none.wait(); lan.procs = [subprocess.Popen(nak, stderr=open(f"{out}/dnsmasq-again.log", "w"))]
            t = time.monotonic()
            while time.monotonic() - t < 45 and not (now := keep(a, "later"))["four"]: time.sleep(2)
            ok("it gives an address up that is not its own any more", not gone["four"], gone["four"]); ok("and gets another as soon as there is one", len(now["four"]) == 1 and now["four"] != before["four"], now["four"])
            time.sleep(1); ok("with which it talks", now["four"][0] in lan.of(mine) if now["four"] else False); return res, notes
        if how == "resume":
            # The machine itself goes on after a sleep: it keeps everything, and asks for its addresses again.
            seen = open(f"{out}/dnsmasq-10.log").read().count("DHCPACK"); a.qmp("stop"); time.sleep(3)
            with a.host.lock: one.generation += 500
            a.qmp("cont"); time.sleep(3); after = keep(a, "after a sleep")
            ok("after a sleep it is the same machine", all(after[k] == before[k] for k in ("name", "machine", "link", "four")), after["four"])
            ok("and had its lease renewed", open(f"{out}/dnsmasq-10.log").read().count("DHCPACK") == seen + 1); ok("and talks", time.monotonic() - lan.of(mine)[before["four"][0]]["times"][-1] < 1); return res, notes

        stood = a.save(f"{d}/state", f"{d}/one-b.qcow2" if cloud else None)
        if cloud: sh(["qemu-img", "create", "-q", "-f", "qcow2", "-b", disk, "-F", "qcow2", f"{d}/two.qcow2"])
        two = new(1)
        if how == "nonsense": two.vlans = [(10, DHCP, None, None), (20, DHCP, None, None)]
        if how == "no-dhcp":
            for p in lan.procs: p.terminate(); p.wait()
        p2 = plug(two, "handoff", 1); b = Machine(d, "copy", two, f"{d}/p1", initrd, f"{d}/two.qcow2" if cloud else None, seed, cloud, True); ms.append(b); b.load(f"{d}/state")
        b.text, b.seen = b"", 0
        if how == "late": two.vlans, two.mtu, two.dns = [], 0, 0
        if how == "late-start": lan.held = b.host
        if how == "torn-read": b.host.now = copy_.copy(one); b.host.now.status, b.host.now.challenge = 1, 0; b.qmp("cont"); time.sleep(2)      # at rest, as the first one still
        b.host.torn, b.host.zero = how == "torn-read", how == "zero-read"
        challenge = b.host.ask(3, two); t0 = time.monotonic(); b.qmp("cont")

        if how == "turn":
            # While the copy is at it, it becomes another one still. What it did for the turn before must not count.
            began = b.host.begun(); early = b.host.wait(challenge, 0.01); three = new(2); third = b.host.ask(3, three); p2.mac = bytes.fromhex(three.mac.replace(":", ""))
            ok("it was at work", began and early is None); said = b.host.wait(third, 60); after = keep(b, "after both turns")
            ok("it answers only for the turn that it did the work for", said and said[0] == DONE and any(three.mac in l for l in after["link"]) and after["name"] == [three.name] and (cloud or after["machine"] == [three.id.hex()]), [said, after["name"], after["link"]])
            ok("no answer for the first turn was taken", not any(c == challenge and taken for _, _, c, taken, _ in b.host.said)); return res, notes
        if how == "again":
            began = b.host.begun(); b.save(f"{d}/state2"); three = new(2); p3 = plug(three, "handoff", 2); c = Machine(d, "copy-of-copy", three, f"{d}/p2", initrd, None, None, False, True); ms.append(c); c.load(f"{d}/state2")
            early = b.host.wait(challenge, 0.01); third = c.host.ask(3, three); c.qmp("cont"); x, y = c.host.wait(third, 60), b.host.wait(challenge, 60)
            ok("the second copy was made in the middle of the first one's work", began and early is None); ok("each says that it is done, for itself", x and y and x[0] == y[0] == DONE, [x, y])
            ok("the second took nothing on for the first one's turn", all(ch == third for _, _, ch, taken, _ in c.host.said if taken))
            u, v = keep(b, "after"), keep(c, "after"); sets = [set(z["four"]) for z in (before, u, v)]
            ok("all three have their own addresses, names and IDs", all(sets) and not (sets[0] & sets[1] or sets[0] & sets[2] or sets[1] & sets[2]) and len({z["name"][0] for z in (before, u, v)}) == len({z["machine"][0] for z in (before, u, v)}) == 3, [sorted(s) for s in sets])
            ok("only their own cards' addresses came to the wire", set(p2.wire) == {two.mac} and set(p3.wire) == {three.mac}); return res, notes

        said = b.host.wait(challenge, 60)
        want = {"all-taken": TAKEN, "private-taken": TAKEN, "same-offer": TAKEN, "late-answer": TAKEN, "freed": TAKEN, "late-start": TAKEN, "late-again": TAKEN, "zero-read": TAKEN, "torn-read": TAKEN, "no-dhcp": FAILED, "nonsense": FAILED}.get(how)
        if want:
            ok("it says why it did not work, and not that it did", said and said[0] == want and not any(op == DONE for _, op, *_ in b.host.said), said); p2.state = "closed"
            after = keep(b, "after"); ok("it keeps no address, neither the first one's nor a taken one", not after["four"], after["four"]); ok("nothing of its data came to the wire", not lan.of(two.name) and not p2.data, sorted(p2.data))
            if how == "late-start":
                # What it reads between the server's answer and its first question takes seconds. They are not the owner's.
                first = p2.asks[(10, squat[0])][0]; ok("the owner answered 6 s after the first question, and was heard", lan.held is None and lan.replied and 5.9 < lan.replied[0] - first < 7, [round(x - first, 2) for x in lan.replied])
            if how in (*ONCE, "freed", "late-again"):
                # It tries again each 5 s, as the machine that it is now. The owner's one answer in all, or none any more, does not make the address free.
                ok("the owner was asked, and the server offered the same address again", lan.asked >= 1 and lan.declined >= 1, [lan.asked, lan.declined])
                if how not in ONCE: lan.answers = 0
                if how == "late-again": lan.once = (time.monotonic() + 20, 2)
                p2.state = "handoff"; had = []; since = time.monotonic()
                while time.monotonic() - since < 25 or log(b).count("declined") < 2 and time.monotonic() - since < 90: had += keep(b, "while it tries again")["four"]; time.sleep(1)
                text = log(b); about.append("the helper's log:\n" + text)
                if text.count("declined") < 2: about.append("it did not try again:\n" + b.do("for p in $(ls /proc | grep '^[0-9]'); do c=$(tr '\\0' ' ' < /proc/$p/cmdline 2> /dev/null); case $c in *clone-id*|*cpuid*|*stty*) echo $p $c; grep State /proc/$p/status; cat /proc/$p/wchan /proc/$p/syscall; echo; cat /proc/$p/stack;; esac; done") + f"the host: {b.host.now.status} {b.host.now.challenge} turns {b.host.turns}, {len(b.host.said)} said, thread {b.host.t.is_alive()}")
                ok("nor at any later try", not had, had); ok("it did try again", text.count("declined") > 1, text.count("declined"))
                if how in ("zero-read", "torn-read"): ok("the bad read was given", b.host.did is not None)
                if how not in ONCE:
                    # But one that nobody answered for in a minute is.
                    # Counted on the wire, from the last answer that it had to the first frame that says the address is its own.
                    while time.monotonic() - lan.replied[-1] < 100 and not had: had = keep(b, "later")["four"]; time.sleep(1)
                    # Whether there is an interval at all comes first: a helper that stands still has none, and that is not one that is too short.
                    at = p2.claims.get(squat[0]); last = lan.replied[-1]
                    if how == "late-again": ok("the owner answered once more, to a later try", lan.once is None and len(lan.replied) > 1 and last - lan.replied[0] > 20, [round(x - lan.replied[0], 1) for x in lan.replied])
                    if ok("it takes the address in the end", had == squat and at is not None and at > last, had): ok("60 s passed between the last answer and that", at - last >= 60, round(at - last, 2))
            if squat and not cloud and how not in ("freed", "late-again"): ok("and it told nobody that a taken one is its own", not set(p2.claims) & set(squat), sorted(p2.claims))
            n = {k: len(v["times"]) for k, v in lan.of(mine).items()}; time.sleep(1); ok("the first machine goes on", all(len(v["times"]) - n[k] > 5 for k, v in lan.of(mine).items()) and n); return res, notes

        passed = set(p2.four)
        ok("the copy says that it is done", said and said[0] == DONE, f"after {said[1]:.2f} s" if said else [x[1:4] for x in b.host.said])
        if not said: about.append("the helper's log:\n" + log(b)); return res, notes
        p2.state = "open"; at_once = b.do("cat /proc/net/fib_trie") if change else ""
        if change: ok("the copy had an address when it said that it was done", re.search(r"10\.(40|213)\.\d+\.\d+", at_once.replace("10.40.10.0", "").replace("10.40.10.255", "")))
        time.sleep(4); after = keep(b, "after"); about.append("the helper's log:\n" + log(b)); still = keep(a, "at the same time")
        new_ones, old_ones = lan.of(two.name), lan.of(mine); own = [v for v in two.vlans or vlans(1) if v[1] != NOTHING]
        ok("name and machine ID are new", after["name"] == [two.name] and after["machine"] == [two.id.hex()] != before["machine"], [before["name"], before["machine"], after["name"], after["machine"]])
        ok("every link has the new card's address", all(two.mac in l for l in after["link"] if not l.startswith("lo ")) and len(after["link"]) == len(before["link"]), after["link"])
        ok("nothing of the first one's addresses is left in it", not set(after["four"]) & set(before["four"]) and not {x.split()[0] for x in after["six"]} & {x.split()[0] for x in before["six"]}, after["four"])
        ok("the first machine is what it was", all(still[k] == before[k] for k in ("name", "machine", "link", "four")))
        if mode != UNPLUGGED: ok("of the copy only frames from its own card's address came to the wire", set(p2.wire) == {two.mac}, dict(p2.wire)); notes["held back at the copy's port"] = dict(p2.count); ok("no address of the first one's was used by the copy", not p2.four & port.four and not p2.six & port.six, [sorted(p2.four), sorted(p2.six)])
        if not own: ok("it is without addresses of its own or the first one's", not after["four"] and not after["route"], after["four"]); ok("the wire has none of them either", not p2.four); return res, notes
        ok("the copy has one address on each VLAN", len(after["four"]) == len(own), after["four"])
        if mode != PRIVATE and not cloud:
            asks = {(v, x): p2.asks.get((v, x), []) for v in p2.vids for x in after["four"] if x.startswith(f"10.40.{v}.")}; before_it = {k: p2.claims.get(k[1], 0) - (t[0] if t else 0) for k, t in asks.items()}
            ok("it asked for each for 7 s, and only then said that it has it", len(asks) == len(own) and all(asks.values()) and all(6.95 <= x for x in before_it.values()), [round(x, 2) for x in before_it.values()])
            # Within its own 7 s: another link's may end later, and nothing is claimed before all are over.
            gaps = {k[0]: max(y - x for x, y in zip(t, [*t[1:], max(t[-1], t[0] + 7)])) if t else 99 for k, t in asks.items()}; ok("and each second, on every VLAN by itself", all(x < 2.2 for x in gaps.values()), {k: round(x, 2) for k, x in gaps.items()})
        if own[0][1] == GIVEN: ok("it is the one that the host gave", after["four"] == [v[2] for v in own])
        if own[0][1] == DHCP or cloud: ok("the DHCP server has each on record for this card", all(re.search(rf"{two.mac} {re.escape(x)} ", lan.leases()) for x in after["four"]) and after["four"])
        ok("no neighbour is left that the copy did not meet itself", all(n.split()[2] in {x.split()[0] for x in after["link"]} for n in after["neighbour"]))
        fresh = [v["times"][-1] > time.monotonic() - 1.5 for v in (*new_ones.values(), *old_ones.values())]
        ok("both talk to the station at once, on every VLAN", len(new_ones) == len(own) and len(old_ones) == len(b4) and all(fresh), sorted([*new_ones, *old_ones]))
        ok("the same program goes on in the copy", new_ones and {v["secret"] for v in new_ones.values()} == {v["secret"] for v in old_ones.values()} and all(v["n"][0] > 10 for v in new_ones.values()))
        meet = all(any(k in o["others"] for o in old_ones.values()) for k in new_ones) and all(any(k in o["others"] for o in new_ones.values()) for k in old_ones)
        if kind == "private": ok("neither reaches the other's private network", not any(o["others"] for o in (*old_ones.values(), *new_ones.values())))
        else: ok("each reaches the other directly, on every VLAN", new_ones and meet)
        gap = max(y - x for v in old_ones.values() for x, y in zip(v["times"], v["times"][1:])); ok("the first machine stood still only for the save", gap < stood + 0.8, f"saved in {stood:.2f} s, longest silence {gap:.2f} s")
        nb = sh("ip neigh"); ok("the station knows each address by its own card", all(re.search(rf"^{re.escape(x)} .*{two.mac}", nb, re.M) for x in new_ones) and all(re.search(rf"^{re.escape(x)} .*{one.mac}", nb, re.M) for x in old_ones))
        if how == "duplicate": ok("an address that another has was not taken", not set(after["four"]) & set(squat), after["four"]); ok("it was declined", "declined" in "".join(about))
        again = b.host.wait(b.host.ask(2), 4); ok("the copy can be copied in its turn", again and again[0] == READY)
        return res, notes
    except Exception as e:
        ok("the test ran to its end", False, f"{type(e).__name__}: {e}"); return res, notes
    finally:
        for m in ms: m.end(out)
        lan.close(); shutil.rmtree(d, ignore_errors=True)
        open(f"{out}/identity.txt", "w").write("\n".join(about)); json.dump({"case": name, "results": res, "notes": notes}, open(f"{out}/result.json", "w"), indent=1)


# ---- What does not need a machine

def embedded():
    """guest/clone-id as tools/guest/user-data has it, and where that is in the text."""
    text = open(SEED).read(); m = re.search(r"  - path: /usr/local/sbin/ratvisor-clone-id\n    permissions: \"0755\"\n    content: \|\n(.*?)(?=^runcmd:)", text, re.S | re.M)
    return text, m


def embed():
    text, m = embedded(); body = "".join("      " + l if l.strip() else "\n" for l in open(HELPER).read().splitlines(True))
    open(SEED, "w").write(text[:m.start(1)] + body + text[m.end(1):])


def still(ok):
    _, m = embedded(); ok("the seed for the cloud image has guest/clone-id, word for word", "".join(l[6:] if l.strip() else "\n" for l in m[1].splitlines(True)) == open(HELPER).read())
    with tempfile.TemporaryDirectory() as t:
        open(f"{t}/a.S", "w").write(PROGRAM); sh(["as", "-o", f"{t}/a.o", f"{t}/a.S"]); sh(["objcopy", "-O", "binary", "-j", ".text", f"{t}/a.o", f"{t}/a.bin"])
        code = "".join(re.findall(r'"([0-9a-f]{20,})"', open(HELPER).read())); ok("the helper's machine code is the assembly that it says", bytes.fromhex(code) == open(f"{t}/a.bin", "rb").read(), f"{len(code) // 2} bytes")
    right = {"it did try again": True, "the owner answered once more, to a later try": True, "it takes the address in the end": True, "60 s passed between the last answer and that": False}; want = CONTROLS["control-deaf-again"][3]
    still_one = {"it did try again": False, "the owner answered once more, to a later try": False, "it takes the address in the end": False}
    ok("a control counts a claim that is too early, and not a helper that stands still", seen(want, right) and not seen(want, still_one) and not any(seen(want, {**right, k: False}) for k in still_one) and not seen(want, {**right, "60 s passed between the last answer and that": True}))
    ok("the guest's initrd is not older than guest/", subprocess.run([f"{REPO}/tools/guest-old.sh", f"{IMAGES}/initrd"]).returncode == 1)


def plain(out, only, jobs):
    cases = {**{n: (*c, (), False, None) for n, c in BASE.items()}, **{n: (*c, (), True, None) for n, c in CLOUD_CASES.items()}, **{n: (*c, False, w) for n, (*c, w) in CONTROLS.items()}}
    if only and (bad := set(only) - set(cases)): sys.exit(f"there is no case {', '.join(sorted(bad))}")
    todo, wrong, total, common = only or list(cases), [], 0, None
    def ok(what, good, note=""):
        nonlocal total; total += 1; print(("[ok]    " if good else "[WRONG] ") + what + (f": {note}" if note != "" else ""), flush=True)
        if not good: wrong.append(what)
    still(ok)
    if any(cases[n][3] for n in todo):
        if not os.path.exists(CLOUD): print(f"BLOCKED: the cloud image is not there: {CLOUD}"); return BLOCKED
        d = tempfile.mkdtemp(prefix="rvid-", dir=os.environ.get("TMPDIR", "/var/tmp"))
        # Each case has a network namespace of its own, and so has this.
        r = subprocess.run(["unshare", "-Urn", sys.executable, "-B", __file__, out, "--prepare", d]); shutil.rmtree(d, ignore_errors=True)
        ok("a fresh cloud image gets the helper", r.returncode == 0)
        if r.returncode: todo = [n for n in todo if not cases[n][3]]
    def one(n): return n, subprocess.run(["unshare", "-Urn", sys.executable, "-B", __file__, out, "--case", n], capture_output=True, text=True)
    for n, r in concurrent.futures.ThreadPoolExecutor(jobs).map(one, todo):
        expect = cases[n][4]; print(r.stdout, end="", flush=True); print(r.stderr[-2000:], end="", file=sys.stderr)
        try: res = json.load(open(f"{out}/{n}/result.json"))["results"]
        except OSError: res = {}
        if expect:
            bad = [k for k, v in res.items() if not v]; ok(f"{n}: the checks see it", seen(expect, res), "; ".join(bad))
        else:
            total += len(res); wrong += [f"{n}: {k}" for k, v in res.items() if not v] + ([] if res else [f"{n}: nothing was checked"])
    print(f"\n{total} checks, {len(wrong)} wrong" + "".join(f"\n  {w}" for w in wrong)); return 1 if wrong else 0


# ---- Under ratvisor

def ratvisor(out, tree):
    """The leaf itself, asked from inside a machine of ratvisor's shell."""
    spec = importlib.util.spec_from_file_location("shell_demo", f"{tree}/tools/shell-demo.py"); demo = importlib.util.module_from_spec(spec); spec.loader.exec_module(demo)
    wrong = []
    def ok(what, good, note=""):
        print(("[ok]    " if good else "[WRONG] ") + what + (f": {note}" if note != "" else ""), flush=True); wrong.extend([] if good else [what])
    still(ok); print(f"ratvisor: {tree} at {sh(['git', '-C', tree, 'rev-parse', 'HEAD']).strip()}")
    with demo.launch_shell(out) as shell:
        def do(c, end, seconds=60): shell.io.sendall(c.encode() + b"\r"); return shell.until(end, timeout=seconds)
        shell, _ = shell; shell.ask("vm create web 512 2 0"); shell.ask("vm start web"); shell.console_attach("web"); shell.until("login: ", 120); do("root", "assword: "); do("ubuntu", r"applicable law\."); time.sleep(2); do("stty -echo; PS1=; echo READ''Y", "READY")
        said = do("ratvisor-clone-id there; echo there $?; cat /run/ratvisor-clone-id.log; hostname; cat /sys/class/net/e*/address; awk '/\\|-- /{a=$2} /32 host LOCAL/{print a}' /proc/net/fib_trie | sort -u;"
            " perl -e 'open F, q(</usr/sbin/ratvisor-clone-id); local $/; $_ = <F>; /(my \\$CODE = .*?;\\n)/s and $c = $1; /(sub program \\{.*?\\n\\})/s; eval qq($c $1; open O, q(>/tmp/ask); print O program(); close O); die $@ if $@';"
            " chmod +x /tmp/ask; perl -e 'print pack q(L*), map { (0x40000002, $_) } 0 .. 5, 8 .. 15' | /tmp/ask | od -An -v -tx4 -w16; echo OV''ER", "OVER")
    open(f"{out}/leaf.txt", "w").write(said); rows = [r.split() for r in re.findall(r"^\s*((?:[0-9a-f]{8}\s+){3}[0-9a-f]{8})\s*$", said, re.M)]
    ok("the helper's program reaches the leaf", len(rows) == 14 and rows[0][:2] == ["64697672", "00000001"], rows[:1])
    ok("the machine has its own address", "10.213.0.2" in said)
    there = re.search(r"there (\d)", said); status = int(rows[0][2], 16) if rows else 0
    ok("the helper reads the same from it", there and (there[1] == "0") == (status != 0), f"status {status}")
    if wrong: return 1
    if status == 0:
        print("BLOCKED: this ratvisor says 'unavailable' in the identity leaf, so nothing can be asked or answered. It takes C1's hook (evidence/C1/ADAPTER), and a running copy takes C2.\nThat is all that was tested here."); return BLOCKED
    ok("the helper took on who it is", "this is machine 0" in said); return 1 if wrong else 0


if __name__ == "__main__":
    a = argparse.ArgumentParser(usage=__doc__.split("\n\n")[1]); a.add_argument("out", nargs="?"); a.add_argument("--plain", action="store_true"); a.add_argument("--ratvisor", action="store_true"); a.add_argument("--embed", action="store_true")
    a.add_argument("--list", action="store_true"); a.add_argument("--only", nargs="+"); a.add_argument("--jobs", type=int, default=4, help="cases at a time, each with up to three machines of 4 processors"); a.add_argument("--tree", default=REPO); a.add_argument("--case", help=argparse.SUPPRESS); a.add_argument("--prepare", help=argparse.SUPPRESS); o = a.parse_args()
    if o.embed: embed(); sys.exit(0)
    if o.list: print("\n".join([*BASE, *CLOUD_CASES, *CONTROLS])); sys.exit(0)
    if not o.out: a.error("OUT is needed")
    out = os.path.realpath(o.out); os.makedirs(out, exist_ok=True)
    if o.prepare:
        good = []; prepare_cloud(out, o.prepare, lambda w, g, n="": (good.append(bool(g)), print(("[ok]    " if g else "[WRONG] ") + w + f": {n}", flush=True))); sys.exit(0 if all(good) else 1)
    if o.case:
        n = o.case; w = f"{out}/{n}"; shutil.rmtree(w, ignore_errors=True)
        if n in CONTROLS: kind, how, change, _ = CONTROLS[n]; r, _ = case(w, n, kind, how, change)
        elif n in CLOUD_CASES: r, _ = case(w, n, *CLOUD_CASES[n], (), True, (f"{out}/cloud.qcow2", f"{out}/seed.iso"))
        else: r, _ = case(w, n, *BASE[n])
        sys.exit(0 if r and all(r.values()) else 1)
    if o.plain == o.ratvisor: a.error("either --plain or --ratvisor")
    sys.exit(plain(out, o.only, o.jobs) if o.plain else ratvisor(out, os.path.realpath(o.tree)))
