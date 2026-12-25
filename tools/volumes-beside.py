#!/usr/bin/env python3
"""Runs ratvisor's shell in QEMU/KVM on a scratch file with two partitions, one a machine's disk and one for
volumes, and uses both at once: Ubuntu copies files and compares them while the shell writes, reads and
clones volumes on the same drive. It also has Ubuntu fetch a file from this computer, through ratvisor's NAT.

usage: volumes-beside.py RUN_DIR

It needs what tools/fetch-guest.sh --image gets, and 5 GB for the scratch files. RUN_DIR gets the same files as from
tools/volumes-demo.py. No drive of this computer is used. With USB=1 in the environment the file is a USB disk, not an NVMe
drive. The exit status is 0 if all is as it should be."""
import functools, http.server, importlib.util, os, re, shutil, subprocess, sys, threading

HERE = os.path.dirname(os.path.realpath(__file__))
spec = importlib.util.spec_from_file_location("demo", f"{HERE}/volumes-demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)
PROMPT = demo.PROMPT
ROOT = 7340032                              # the sectors of the machine's partition: 3.5 GiB
GUID = "72617476-6973-6f72-8000-0000000000"
COPIES = 12


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def make(run, disk):
    demo.SEED["network-config"] = "version: 2\nethernets:\n  all:\n    match: {name: 'e*'}\n    dhcp4: true\n"
    raw = demo.ubuntu(run)
    with open(disk, "xb") as file:
        file.truncate((2048 + ROOT + 512 * 2048 + 4096) * 512)
    table = f"label: gpt\nstart=2048, size={ROOT}, type=linux, uuid={GUID}00\nstart={2048 + ROOT}, size={512 * 2048}, type=linux, uuid={GUID}40\n"
    subprocess.run(["sfdisk", "-q", disk], input=table, text=True, check=True)
    subprocess.run(["dd", "bs=1M", "status=none", "conv=notrunc,sparse", f"if={raw}", f"of={disk}", "seek=1"], check=True)
    os.remove(raw)
    os.makedirs(f"{run}/esp/EFI/ratvisor", exist_ok=True)
    for name in ("vmlinuz", "initrd", "initrd-disk"):
        shutil.copyfile(f"{HERE}/../images/shell/{name}", f"{run}/esp/EFI/ratvisor/{name}")


def use(shell, report, port):
    def ask(line, what=None, fits=""):
        said, took = shell.ask(line)
        report.say(f"\n{PROMPT}{line}    ({took * 1000:.0f} ms)\n{said}")
        if what:
            report.expect(what, re.search(fits, said, re.M))
        return said

    def there(line, what=None, fits=""):
        shell.count += 1
        shell.type(line + f'; echo "EN""D-{shell.count}-$?"')
        said = shell.until(rf"END-{shell.count}-\d+", 180)
        said = re.sub(r"[\s\S]*END-\d+-\d+\s(?=[\s\S])", "", said).replace(f"END-{shell.count}-", "exit status ")
        said = "\n".join(l.strip() for l in said.splitlines() if l.strip())
        report.say(f"\nubuntu@vm0$ {line}\n{said}")
        if what:
            report.expect(what, re.search(fits, said, re.M))

    def leave():
        shell.io.sendall(b"\x1d")
        shell.until(PROMPT, 20)

    shell.until(r"Type help for the commands\.[\s\S]*?\n\r?" + PROMPT, 120)
    ask("stor format", "an area beside a machine's partition is made ready", r"chunks of")
    ask("vm create main 2048 2", "a machine is made, whose disk is its partition", r"^created vm 0 main, whose disk is its partition$")
    ask("vm start main", "it starts, from its partition", r"^started vm main")
    shell.type("vm console main")
    shell.until("login: ", 240)
    for text, then in (("ubuntu", "Password: "), ("ubuntu", r"\$ ")):
        shell.type(text)
        shell.until(then, 60)
    shell.type("stty -echo; PS1=; bind 'set enable-bracketed-paste off'; cloud-init status --wait > /dev/null; sleep 2; echo READ''Y")
    shell.until(r"READY\s", 240)
    there(f"curl -s -m 20 http://10.0.2.2:{port}/hello", "it reaches this computer", r"^hello from the host$")
    there("dd if=/dev/urandom of=/tmp/new bs=1M count=200 2> /dev/null; sha256sum < /tmp/new > /tmp/sum")
    there(f"(for i in $(seq {COPIES}); do sudo dd if=/tmp/new of=/home/ubuntu/new bs=1M conv=fsync 2> /dev/null; "
          "sudo sh -c 'echo 3 > /proc/sys/vm/drop_caches'; "
          "sha256sum < /home/ubuntu/new | cmp -s - /tmp/sum && echo same >> /tmp/ok || echo differs >> /tmp/ok; done; "
          "touch /tmp/finished) > /dev/null 2>&1 & true")
    leave()
    ask("stor create scratch 256", "a volume is made meanwhile", r"^created volume 0 scratch$")
    wrong = 0
    for i in range(60):
        wrote = shell.ask(f"stor write scratch {i * 700} text number {i}")[0]
        read = shell.ask(f"stor read scratch {i * 700}")[0]
        wrong += wrote != "written" or f"text number {i}" not in read.replace("\n", "")
    report.expect(f"60 sectors of it are written and read back, {wrong} of them wrong", wrong == 0)
    ask("stor clone scratch copy", "it is cloned", r"^cloned volume 1 copy$")
    ask("stor write copy 700 changed", "the clone is written", r"^written$")
    ask("stor read scratch 700", "the source is what it was", r"text number 1")
    shell.type("vm console main")
    there("wc -l < /tmp/ok")
    there("while [ ! -e /tmp/finished ]; do sleep 0.5; done; sort /tmp/ok | uniq -c",
          "every copy that the machine made reads back the same", rf"^{COPIES} same$")
    there("sudo dmesg | grep -c -i 'I/O error\\|EXT4-fs error'", "with no disk error", r"^0\n")
    there("sync")
    leave()
    ask("vm stop main", "stopped", r"^stopped$")


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    run = os.path.realpath(sys.argv[1])
    os.makedirs(f"{run}/www", exist_ok=True)
    disk, sock = f"{run}/disk.raw", f"{run}/serial.sock"
    for old in (disk, sock):
        if os.path.exists(old):
            os.remove(old)
    make(run, disk)
    with open(f"{run}/www/hello", "w") as file:
        file.write("hello from the host\n")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=f"{run}/www"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {"SMP": "4", "MEM": "8192", **os.environ, "EFI": "ratvisor-shell.efi", "REBOOT": "1"}
    drive = ["-device", "nvme,drive=vms,serial=scratch"]
    if env.get("USB") == "1":
        drive = ["-device", "qemu-xhci,id=usb", "-device", "usb-storage,bus=usb.0,drive=vms"]
    qemu = subprocess.Popen(
        [f"{HERE}/run-qemu.sh", run, "--socket", "--timeout", "600", "--",
         "-drive", f"if=none,id=vms,file={disk},format=raw", *drive,
         "-device", "intel-iommu,intremap=off,aw-bits=48", "-nic", "user,model=igb"], env=env)
    report = demo.Report(f"{run}/demo.txt")
    if env.get("USB") == "1":
        report.say(f"== The drive: {' '.join(drive)} ==")
    try:
        use(demo.Shell(sock), report, server.server_port)
    finally:
        qemu.terminate()
        qemu.wait()
    report.say("\n== QEMU has ended; the file is read from outside ==")
    report.say(demo.tool("check", disk))
    part, root = f"{run}/part.raw", f"{run}/root.ext4"
    subprocess.run(["dd", "bs=1M", "status=none", "conv=sparse", "skip=1", f"count={ROOT // 2048}", f"if={disk}", f"of={part}"], check=True)
    demo.cut(part, root)
    subprocess.run(["e2fsck", "-p", "-E", "journal_only", root], capture_output=True)
    done = subprocess.run(["e2fsck", "-f", "-n", root], capture_output=True, text=True)
    report.expect("the machine's file system is in order: " + done.stdout.strip().splitlines()[-1], done.returncode == 0)
    os.remove(part)
    os.remove(root)
    report.say("\nall is as it should be" if report.good else "\nSOMETHING IS WRONG")
    sys.exit(0 if report.good else 1)


if __name__ == "__main__":
    main()
