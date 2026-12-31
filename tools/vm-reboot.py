#!/usr/bin/env python3
"""`reboot`, `shutdown`, `poweroff` and `halt` typed in machines, in QEMU/KVM: which start again, and which stay stopped.

usage: vm-reboot.py OUT [--tree DIR] [--usb] [--vcpus N] [--part PART]...

DIR is a built tree of ratvisor (default: this one). OUT must not be there yet; it gets report.txt and each run's console. Needs tools/build.sh, and a guest's
image of this version (tools/make-guest.sh). Drives are scratch files, which are removed. The exit status is 0 if all is as it should be.

  root      `reboot` three times, and each spelling of `shutdown`: a new start with the same disk, on the same console; and a machine that is to stop stays stopped
  user      an ordinary user is told that only root can do that, and the machine runs on; other words are refused
  bare      a machine without a disk, whose console is not shown, starts again too, and the prompt is there after it
  crash     a machine that crashes into a reset, or halts, is not started again
  copies    a machine that was cloned as it ran, the clone, and one that was suspended and resumed
  job       a machine that asks for it while another one is cloned starts again when that is over"""
import argparse, importlib.util, os, re, struct, sys, time, traceback

HERE = os.path.dirname(os.path.realpath(__file__))
sys.dont_write_bytecode = True


def module(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), f"{HERE}/{name}.py")
    it = importlib.util.module_from_spec(spec); spec.loader.exec_module(it)
    return it


vs = module("vm-suspend")
RESET = r"printf '\006' | dd of=/dev/port bs=1 seek=3321 2> /dev/null"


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
        run.makes("other", mib=512, vcpus=1, disk=0); run.ask("vm job"); run.job()
        run.g.at("other", f"(sleep 2.5; {RESET}) > /dev/null 2>&1 &"); run.begins("vm clone web web2")
        # What ratvisor has of the job, and of how the other machine, which is number 1, does: read from QEMU's memory, which touches no processor.
        waits = early = begun = 0; end = time.monotonic() + 60
        while time.monotonic() < end:
            run.sh.drain_nowait(); (before, kind, _), (state, why), (after, still, _) = run.job(), ended(run, 1), run.job()
            if before and kind: begun = before
            if before == after and kind and still and begun: waits += state == 2 and why == 6; early += waits > 0 and state != 2
            elif begun and before and not kind: break
        run.answers(); listed = run.ask("vm list")
        b.ok("the other machine asked while the clone was made, and waited", waits > 0 and early == 0, (waits, early))
        b.ok("the clone is there, and runs", " web2: running" in listed, listed)
        time.sleep(3); run.g.login("other"); up = uptime(run, "other"); b.ok("then the other one started again", " other: running" in run.ask("vm list") and up < 40, up)
        b.ok("and the clone still runs", " web2: running" in run.ask("vm list"))
    b.gone(disk)


PARTS = {"root": root, "user": user, "bare": bare, "crash": crash, "copies": copies, "job": job}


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
