#!/usr/bin/env python3
"""`reboot`, `shutdown`, `poweroff` and `halt` typed in machines, in QEMU/KVM: which start again, and which stay stopped.

usage: vm-reboot.py OUT [--tree DIR] [--usb] [--vcpus N] [--part PART]...

DIR is a built tree of ratvisor (default: this one). OUT must not be there yet; it gets report.txt and each run's console. Needs tools/build.sh, and a guest's
image of this version (tools/make-guest.sh). Drives are scratch files, which are removed. The exit status is 0 if all is as it should be.

  root      `reboot` three times, and each spelling of `shutdown`: a new start with the same disk, on the same console; and a machine that is to stop stays stopped
  user      an ordinary user is told that only root can do that, and the machine runs on; other words are refused
  bare      a machine without a disk, whose console is not shown, starts again too, and the prompt is there after it
  crash     Linux's own restart, and a kernel that crashed, both of which end in a halt here: the machine is not started again
  fault     a machine whose processor resets by a triple fault, as a crash without any handler does, is not started again
  many      three machines that ask again and again, each a few ms after it began, for 20 s: none is ever left stopped
  copies    a machine that was cloned as it ran, the clone, and one that was suspended and resumed
  job       two machines that ask for it while another one is cloned both start again when that is over"""
import argparse, importlib.util, os, re, struct, subprocess, sys, time, traceback

HERE = os.path.dirname(os.path.realpath(__file__))
sys.dont_write_bytecode = True


def module(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), f"{HERE}/{name}.py")
    it = importlib.util.module_from_spec(spec); spec.loader.exec_module(it)
    return it


vs = module("vm-suspend")
RESET = r"printf '\006' | dd of=/dev/port bs=1 seek=3321 2> /dev/null"


# In place of Linux: a file as Linux's boot protocol has it, whose 32-bit code is all that the machine runs. Machine 0 has no handler for a trap, nor for that; any
# other one waits 10 ms and some more for its number, and asks for a reset. It has its number from the command line, "... ratvisor.vm=NN".
TINY = """
    .code32
    .section .setup, "a"
    .org 0x1f1
    .byte 1
    .org 0x1fe
    .word 0xaa55
    .byte 0xeb, 0x66
    .ascii "HdrS"
    .word 0x20c
    .org 0x211
    .byte 1
    .org 0x260
    .long 0x10000
    .org 1024
    .text
    .globl start
start:
    mov $0x80000, %esp
    movzbl 0x20050, %ebx
    sub $48, %ebx
    jz 3f
    imul $4000000, %ebx, %ecx
    add $12000000, %ecx
    rdtsc
    mov %eax, %esi
1:  pause
    rdtsc
    sub %esi, %eax
    cmp %ecx, %eax
    jb 1b
    mov $0xcf9, %dx
    mov $6, %al
    out %al, %dx
2:  hlt
    jmp 2b
3:  push $0
    push $0
    lidt (%esp)
    int3
    jmp 2b
"""


def tiny(b, name):
    """A tree like the one that is tested, whose machines run that in place of Linux."""
    top = f"{b.out}/{name}-tree"; shell = f"{top}/images/shell"; os.makedirs(shell); its = f"{b.tree}/images/shell"
    for d in ("build", "tools", "guest"): os.symlink(f"{b.tree}/{d}", f"{top}/{d}")
    for f in ("initrd", "initrd-disk"): os.symlink(os.path.realpath(f"{its}/{f}"), f"{shell}/{f}")
    open(f"{top}/tiny.S", "w").write(TINY); run = lambda *a: subprocess.run(a, check=True, cwd=top)
    run("gcc", "-c", "-m32", "-o", "tiny.o", "tiny.S"); run("ld", "-m", "elf_i386", "-Ttext", "0x100000", "-e", "start", "-o", "tiny", "tiny.o")
    run("objcopy", "-O", "binary", "-j", ".setup", "tiny.o", "setup"); run("objcopy", "-O", "binary", "-j", ".text", "tiny", "text")
    open(f"{shell}/vmlinuz", "wb").write(open(f"{top}/setup", "rb").read() + open(f"{top}/text", "rb").read().ljust(4096, b"\0"))
    return top


def bare_machines(b, name, names, seconds):
    """Starts such machines, waits, and gives what `vm list` says then, and all that the shell said."""
    was = b.demo.REPO; b.demo.REPO = tiny(b, name)
    try:
        disk = b.drive(name)
        with b.on(name, disk, seconds + 60) as run:
            for n in names: run.ask(f"vm create {n} 256 1 0")
            for n in names: run.ask(f"vm start {n}", timeout=30)
            end = time.monotonic() + seconds; said = ""
            while time.monotonic() < end: run.sh.drain_nowait(); time.sleep(0.05)
            run.answers(); listed = [run.ask("vm list") for _ in range(4)]
            for root_, _, files in os.walk(f"{b.out}/{name}"):
                for f in files:
                    if f == "serial.log": said = open(f"{root_}/{f}", "rb").read().decode(errors="replace")
        b.gone(disk)
        return listed, said
    finally:
        b.demo.REPO = was


def fault(b):
    listed, said = bare_machines(b, "fault", ["none"], 6)
    b.ok("a machine that ends by a triple fault is stopped, and that is said", "vm none has reset itself, and is stopped" in said and "none: stopped" in listed[-1], listed[-1])
    b.ok("it was started once", said.count("started vm none") == 1, said.count("started vm none"))


def many(b):
    names = ["none", "one", "two", "three"]; listed, said = bare_machines(b, "many", names, 20)
    times = {n: said.count(f"started vm {n}:") for n in names[1:]}
    b.ok("three that ask all the time start again all the time", min(times.values()) > 20, times)
    b.ok("none of them is ever left stopped", all(f"{n}: running" in l for n in names[1:] for l in listed) and not any(f"vm {n} has" in said for n in names[1:]), listed[-1])
    b.ok("and the shell takes commands meanwhile", "none: stopped" in listed[-1])


def web(run, mib=512):
    """Machine web, with Ubuntu on a drive of its own: one that runs from memory would not show that its disk is the same after a start."""
    run.ask("stor format"); run.makes("web", mib=mib, disk=1024); run.b.ok("web runs from its drive", " / ext4 " in run.g.at("web", "cat /proc/mounts"))


def uptime(run, name):
    return int(run.g.at(name, "cut -d. -f1 /proc/uptime").strip())


def ended(run, vm):
    """Whether a machine runs (1) or has ended (2), and why, in the words that its processors share with the shell (`VM_STATE` and `VM_WHY` in rv_vm)."""
    run.qmp("pmemsave", val=run.words - 8 * 104776 + 8 * (24576 + 64 * vm), size=152, filename=run.seen)
    with open(run.seen, "rb") as f: got = struct.unpack("<19Q", f.read())
    os.unlink(run.seen)
    return got[3], got[18]


def types(run, name, text, until, seconds=60):
    """Types something at the machine's console and leaves that shown; what comes until `until`. What was there before is read first."""
    sh = run.sh; sh.console_attach(name); time.sleep(0.5); mark = f"m{time.monotonic_ns()}"
    sh.io.sendall(f"echo {mark[:3]}''{mark[3:]}\r".encode()); sh.until(mark, timeout=20)
    sh.io.sendall(text.encode() + b"\r"); start = time.monotonic()
    return sh.until(until, timeout=seconds), time.monotonic() - start


def again(run, name, text, what):
    """`text` has to start the machine anew, by itself, on the console that is shown."""
    run.g.at(name, f"echo '{what}' > /root/kept; sync") ; cpus = run.g.at(name, "nproc").strip()
    said, took = types(run, name, text, r"Linux version[\s\S]*login: ")
    run.b.ok(f"{what}: it starts again by itself, and its console is still shown", "has halted" not in said and "started vm" in said, f"{took:.1f} s")
    run.sh.console_detach(); run.g.login(name)
    got = run.g.at(name, "cat /root/kept; nproc; cut -d. -f1 /proc/uptime").split("\n"); got = [x.strip() for x in got if x.strip()]
    run.b.ok(f"{what}: a new start, with its disk and all its processors", len(got) == 3 and got[0] == what and got[1] == cpus and int(got[2]) < 60, got)
    where = run.g.where(name); run.b.ok(f"{what}: it has its network", re.match(r"\d", where[0]) is not None, where)


def stops(run, name, text, what):
    said, took = types(run, name, text, r"has halted|has reset itself[^\r\n]*", 40)
    run.sh.wait_prompt(timeout=20); time.sleep(3); listed = run.ask("vm list")
    run.b.ok(f"{what}: it ends, and stays stopped", re.search(rf" {name}: stopped", listed) is not None, f"{took:.1f} s: " + said.strip().split("\n")[-1][-80:])


def starts(run, name):
    run.ask(f"vm start {name}", timeout=60); run.g.login(name)


def root(b):
    disk = b.drive("root")
    with b.on("root", disk, 900) as run:
        web(run)
        run.makes("other", mib=256, vcpus=1, disk=0)
        for text, what in (("reboot", "reboot"), ("reboot", "reboot again"), ("reboot", "and again"), ("shutdown -r now", "shutdown -r now"), ("shutdown --reboot", "shutdown --reboot")): again(run, "web", text, what)
        for text in ("shutdown now", "shutdown -h now", "shutdown -P +0", "poweroff", "halt"): stops(run, "web", text, text); starts(run, "web")
        listed = run.ask("vm list"); b.ok("the other machine ran on all the time", " other: running" in listed and uptime(run, "other") > 60, listed)
    b.gone(disk)


def user(b):
    disk = b.drive("user")
    with b.on("user", disk, 300) as run:
        web(run)
        for name in ("reboot", "shutdown", "poweroff", "halt"):
            got = run.g.at("web", f"su ubuntu -c {name}; echo $?"); b.ok(f"{name} by an ordinary user: only root can", f"{name if name != 'shutdown' else 'poweroff'}: only root can do that. Type: su -c" in got and got.strip().endswith("1"), got)
        for words in ("+5", "-c", "tomorrow"):
            got = run.g.at("web", f"shutdown {words}; echo $?"); b.ok(f"shutdown {words}: refused, with its usage", "usage: shutdown" in got and got.strip().endswith("1"), got)
        b.ok("the machine runs on", " web: running" in run.ask("vm list"))
    b.gone(disk)


def bare(b):
    disk = b.drive("bare")
    with b.on("bare", disk, 300) as run:
        run.ask("stor format"); run.makes("bare", mib=512, vcpus=1, disk=0)
        run.g.at("bare", f"(sleep 3; {RESET}) > /dev/null 2>&1 &"); said = run.sh.until(r"started vm bare[^\r\n]*", timeout=30); after = run.sh.wait_prompt(timeout=5)
        b.ok("its console is not shown: the shell says that it started, and has its prompt", "has halted" not in said + after and "has reset" not in said + after, (said[-60:], after))
        run.g.login("bare"); up = uptime(run, "bare"); b.ok("it is a new start", up < 40, up)
        for byte in ("002", "000", "012"):
            run.g.at("bare", f"printf '\\{byte}' | dd of=/dev/port bs=1 seek=3321 2> /dev/null")
        time.sleep(2); b.ok("a byte without the reset's bit resets nothing", " bare: running" in run.ask("vm list") and uptime(run, "bare") >= up)
    b.gone(disk)


def crash(b):
    disk = b.drive("crash")
    with b.on("crash", disk, 300) as run:
        web(run)
        # Linux's own call for a restart ends in a halt here, as it is Jailhouse's guest.
        stops(run, "web", "sync; perl -e 'syscall(169, 0xfee1dead, 672274793, 0x1234567, 0)'", "Linux's own restart, which halts"); starts(run, "web")
        run.g.at("web", "sysctl -w kernel.panic=1 kernel.sysrq=1 > /dev/null 2>&1; echo 1 > /proc/sys/kernel/panic; echo 1 > /proc/sys/kernel/sysrq; sync")
        said, _ = types(run, "web", "echo c > /proc/sysrq-trigger", r"has halted|has reset itself[^\r\n]*", 40); run.sh.wait_prompt(timeout=20); time.sleep(4)
        b.ok("a kernel that crashed is not started again", " web: stopped" in run.ask("vm list"), said.strip().split("\n")[-1][-90:])
    b.gone(disk)


def copies(b):
    disk = b.drive("copies")
    with b.on("copies", disk, 900) as run:
        web(run)
        said, _ = run.ends("vm clone web web2"); b.ok("web is cloned as it runs", "it runs" in said, said); run.g.names.append("web2")
        again(run, "web2", "reboot", "reboot of a clone"); again(run, "web", "reboot", "reboot of what it was cloned from")
        a, c = run.who("web"), run.who("web2"); b.ok("they are two machines after that too", a["mac"] != c["mac"] and a["machine"] != c["machine"] and a["address"] != c["address"], (a, c))
        vs.must(run, "vm suspend web", "suspended vm web"); vs.must(run, "vm resume web", "resumed vm web"); again(run, "web", "reboot", "reboot of a resumed one")
        stops(run, "web2", "shutdown now", "shutdown of a clone")
    b.gone(disk)


def job(b):
    disk = b.drive("job")
    with b.on("job", disk, 600) as run:
        web(run, 1024)
        run.makes("other", mib=256, vcpus=1, disk=0); run.makes("third", mib=256, vcpus=1, disk=0); run.ask("vm job"); run.job()
        for n, wait in (("other", 3.5), ("third", 2.5)): run.g.at(n, f"(sleep {wait}; {RESET}) > /dev/null 2>&1 &")
        run.begins("vm clone web web2")
        # What ratvisor has of the job, and of how the other two machines, which are numbers 1 and 2, do: read from QEMU's memory, which touches no processor.
        waits, early, begun = [0, 0], [0, 0], 0; end = time.monotonic() + 60
        while time.monotonic() < end:
            run.sh.drain_nowait(); (before, kind, _), do, (after, still, _) = run.job(), [ended(run, 1), ended(run, 2)], run.job()
            if before and kind: begun = before
            if before == after and kind and still and begun:
                for i, (state, why) in enumerate(do): waits[i] += state == 2 and why == 6; early[i] += waits[i] > 0 and state != 2
            elif begun and before and not kind: break
        run.answers(); listed = run.ask("vm list")
        b.ok("both others asked while the clone was made, and waited", min(waits) > 0 and max(early) == 0, (waits, early))
        b.ok("the clone is there, and runs", " web2: running" in listed, listed)
        time.sleep(3); listed = run.ask("vm list"); b.ok("then both started again", " other: running" in listed and " third: running" in listed, listed)
        for n in ("other", "third"):
            if f" {n}: running" in listed: run.g.login(n); up = uptime(run, n); b.ok(f"{n}: it is a new start", up < 40, up)
        b.ok("and the clone still runs", " web2: running" in run.ask("vm list"))
    b.gone(disk)


PARTS = {"root": root, "user": user, "bare": bare, "crash": crash, "fault": fault, "many": many, "copies": copies, "job": job}


def main():
    a = argparse.ArgumentParser(); a.add_argument("out"); a.add_argument("--tree", default=os.path.dirname(HERE)); a.add_argument("--part", action="append", choices=list(PARTS))
    a.add_argument("--vcpus", type=int, default=2); a.add_argument("--smp", type=int, default=5); a.add_argument("--usb", action="store_true")
    a = a.parse_args(); a.mib, a.flush, a.sector = 512, False, False
    a.out, a.tree = os.path.realpath(a.out), os.path.realpath(a.tree)
    os.makedirs(a.out); b = vs.Bench(a); b.disks = []
    for part in a.part or list(PARTS):
        b.say(f"{part}: {'USB' if a.usb else 'NVMe'}, {a.vcpus} virtual processors, load {os.getloadavg()[0]:.1f}")
        try:
            PARTS[part](b)
        except Exception as e:
            b.ok(f"{part} ran to its end", False, f"{type(e).__name__}: {str(e)[-1200:]}"); traceback.print_exc(file=b.text)
        finally:
            b.gone(*b.disks)
    b.say(f"{b.right} right, {b.wrong} wrong")
    return b.wrong != 0


if __name__ == "__main__":
    sys.exit(main())
