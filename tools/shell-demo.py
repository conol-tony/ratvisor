#!/usr/bin/env python3
"""Reusable QEMU/KVM serial-shell regression driver for ratvisor-shell.efi.

Boots build/ratvisor-shell.efi with the shell guest images (as tools/shell.sh
does) and an optional scratch NVMe volume disk under a caller-chosen RUN_DIR,
drives the serial shell over a Unix socket, checks output assertions, writes a
transcript (default: tools/observed/shell-demo.txt), and exits non-zero on any
failure. Never touches real disks.

usage: shell-demo.py RUN_DIR [--transcript PATH] [--disk PATH | --disk-mib MIB | --no-disk]
                             [--no-nic] [--only SCENARIO ...] [--list-scenarios]

Environment overrides (matching tools/shell.sh and tools/run-qemu.sh):
  SMP (default 4), MEM (default 8192 MiB), OVMF, CPU.

Other regression scripts (e.g. command grouping or Tab completion tests) can
import this module and reuse Shell, Report, launch_shell, ask, and the
individual scenario_* functions.
"""
import argparse
import contextlib
import os
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)

PROMPT = "ratvisor> "
PROMPT_REDRAW = "\r\x1b[Kratvisor> "
LINE_MAX = 96

# Common raw control key bytes (sent without appending CR/LF).
KEY_CTRL_C = b"\x03"
KEY_BS = b"\x08"
KEY_TAB = b"\x09"
KEY_ENTER = b"\x0d"
KEY_CTRL_U = b"\x15"
KEY_CTRL_RB = b"\x1d"
KEY_DEL = b"\x7f"

ANSI_RE = re.compile(
    r"\x1b\[[0-9;?=]*[ -/]*[@-~]"
    r"|\x1b\][^\x07]*\x07"
    r"|\x1b[()][0-9A-Za-z]"
    r"|\x1b[=>78c]"
)


class ShellError(RuntimeError):
    """Raised when QEMU exits unexpectedly or the serial protocol breaks."""


class ShellTimeout(ShellError):
    """Raised when an expected prompt or output does not arrive in time."""


def strip_ansi(text):
    return ANSI_RE.sub("", text)


def clean_output(text):
    """Strips ANSI codes and normalizes CRLF/CR serial output into clean lines."""
    stripped = strip_ansi(text)
    lines = []
    for raw_line in stripped.replace("\r\n", "\n").split("\n"):
        if "\r" in raw_line:
            parts = [p for p in raw_line.split("\r") if p]
            raw_line = parts[-1] if parts else ""
        line = raw_line.rstrip()
        if line and line.strip() != PROMPT.strip():
            lines.append(line)
    return "\n".join(lines)


def _strip_with_map(raw):
    """Returns (ansi_stripped_text, end_offsets_in_raw), holding back any incomplete ESC."""
    cut = raw.rfind("\x1b") if "\x1b" in raw[-32:] else len(raw)
    if cut < len(raw) and ANSI_RE.fullmatch(raw[cut:]):
        cut = len(raw)
    prefix = raw[:cut]
    out = []
    pos = []
    idx = 0
    for match in ANSI_RE.finditer(prefix):
        if match.start() > idx:
            seg = prefix[idx:match.start()]
            out.append(seg)
            pos.extend(range(idx + 1, match.start() + 1))
        idx = match.end()
    if idx < len(prefix):
        seg = prefix[idx:]
        out.append(seg)
        pos.extend(range(idx + 1, len(prefix) + 1))
    return "".join(out), pos


def _as_tuple(value):
    if not value:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


class Shell:
    """Deterministic driver for ratvisor's serial shell over a QEMU Unix socket.

    Synchronizes on ratvisor's exact prompt redraw sequence (`\\r\\x1b[Kratvisor> `)
    rather than sleeping for machine-dependent durations.
    """

    def __init__(self, sock_path, proc=None, connect_timeout=60.0, stderr_path=None):
        self.sock_path = sock_path
        self.proc = proc
        self.stderr_path = stderr_path
        self._raw = ""
        self.io = None
        deadline = time.monotonic() + connect_timeout
        while True:
            self._check_alive()
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.connect(sock_path)
                self.io = sock
                return
            except OSError as exc:
                sock.close()
                if time.monotonic() >= deadline:
                    raise ShellTimeout(
                        f"QEMU serial socket {sock_path} did not open within {connect_timeout:.0f}s: {exc}"
                        + self._stderr_tail()
                    ) from exc
                time.sleep(0.05)

    def close(self):
        if self.io is not None:
            try:
                self.io.close()
            finally:
                self.io = None

    def _stderr_tail(self):
        if not self.stderr_path or not os.path.exists(self.stderr_path):
            return ""
        try:
            with open(self.stderr_path, "r", encoding="latin-1", errors="replace") as fh:
                tail = fh.read()[-600:].strip()
            return f"\nQEMU stderr:\n{tail}" if tail else ""
        except OSError:
            return ""

    def _check_alive(self):
        if self.proc is not None and self.proc.poll() is not None:
            raise ShellError(
                f"QEMU exited unexpectedly with code {self.proc.returncode}; "
                f"recent output: {strip_ansi(self._raw[-600:])!r}"
                + self._stderr_tail()
            )

    def hear(self, timeout):
        """Reads the next chunk from the serial socket within `timeout` seconds."""
        self._check_alive()
        ready, _, _ = select.select([self.io], [], [], max(0.0, timeout))
        if not ready:
            return False
        chunk = self.io.recv(65536)
        if not chunk:
            self._check_alive()
            raise ShellError(
                f"QEMU closed serial socket; recent output: {strip_ansi(self._raw[-600:])!r}"
                + self._stderr_tail()
            )
        self._raw += chunk.decode("latin-1")
        return True

    def drain_nowait(self):
        """Reads any bytes already buffered in the kernel socket without waiting."""
        while self.hear(0):
            pass

    def until_raw(self, pattern, timeout=30.0):
        """Waits for regex `pattern` in the raw serial stream; returns (before, matched)."""
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + timeout
        while True:
            match = rx.search(self._raw)
            if match:
                before = self._raw[:match.start()]
                matched = match.group(0)
                self._raw = self._raw[match.end():]
                return before, matched
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise ShellTimeout(
                    f"timed out after {timeout:.1f}s waiting for raw pattern {rx.pattern!r}; "
                    f"tail={strip_ansi(self._raw[-600:])!r}"
                )
            self.hear(min(rem, 0.5))

    def until(self, pattern, timeout=60.0):
        """Waits for regex `pattern` in the ANSI-stripped stream; returns stripped text up to match end."""
        rx = re.compile(pattern) if isinstance(pattern, str) else pattern
        deadline = time.monotonic() + timeout
        while True:
            stripped, pos = _strip_with_map(self._raw)
            match = rx.search(stripped)
            if match:
                raw_end = pos[match.end() - 1] if match.end() > 0 else 0
                self._raw = self._raw[raw_end:]
                return stripped[:match.end()]
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise ShellTimeout(
                    f"timed out after {timeout:.1f}s waiting for {rx.pattern!r}; "
                    f"tail={stripped[-600:]!r}"
                )
            self.hear(min(rem, 0.5))

    def wait_boot(self, timeout=120.0):
        """Waits for ratvisor-shell's initial greeting and first `ratvisor> ` prompt."""
        _, matched = self.until_raw(
            r"ratvisor shell: [^\r\n]*Type help for the commands\.[\s\S]*?"
            + re.escape(PROMPT_REDRAW),
            timeout=timeout,
        )
        return clean_output(matched[:-len(PROMPT_REDRAW)])

    def wait_prompt(self, timeout=30.0):
        """Waits for the next `ratvisor> ` prompt redraw; returns cleaned output before it."""
        before, _ = self.until_raw(re.escape(PROMPT_REDRAW), timeout=timeout)
        return clean_output(before)

    def _sync_stale_prompt(self):
        """Drops any asynchronous pre-command prompt redraws (e.g. from background VM watch)."""
        self.drain_nowait()
        idx = self._raw.rfind(PROMPT_REDRAW)
        if idx != -1:
            self._raw = self._raw[idx + len(PROMPT_REDRAW):]

    def send_key(self, key, *, wait_redraw=True, expect_text=None, timeout=15.0):
        """Sends a single raw key byte WITHOUT appending a newline.

        When `wait_redraw` is True (the default at the shell prompt), waits for
        ratvisor's `\\r\\x1b[Kratvisor> ` redraw (and `expect_text` if given)
        so the firmware's UART queue never overflows and no sleeps are needed.
        Returns the raw text that arrived before that redraw.
        """
        if isinstance(key, int):
            raw_byte = bytes([key])
        elif isinstance(key, str):
            raw_byte = key.encode("latin-1")
        else:
            raw_byte = bytes(key)
        if len(raw_byte) != 1:
            raise ValueError(f"send_key expects exactly 1 byte, got {len(raw_byte)}")

        if wait_redraw:
            self._sync_stale_prompt()
        self.io.sendall(raw_byte)
        if not wait_redraw:
            return ""
        target = PROMPT_REDRAW + (expect_text or "")
        before, _ = self.until_raw(re.escape(target), timeout=timeout)
        return before

    def send_keys(self, data, *, wait_redraw=True, timeout=15.0):
        """Sends raw key bytes one at a time WITHOUT appending a newline.

        Suitable for line-editing and Tab completion tests (Tab=0x09, BS=0x08,
        Ctrl-C=0x03, Ctrl-U=0x15, partial prefixes, etc.). Returns the list of
        pre-redraw raw segments (one per byte sent).
        """
        raw_bytes = data.encode("latin-1") if isinstance(data, str) else bytes(data)
        segments = []
        for byte in raw_bytes:
            segments.append(self.send_key(byte, wait_redraw=wait_redraw, timeout=timeout))
        return segments

    def read_and_clear_line(self, timeout=15.0):
        """Synchronizes with Ctrl-U (0x15) to return the exact text on the prompt line and clear it."""
        before = self.send_key(KEY_CTRL_U, wait_redraw=True, timeout=timeout)
        return strip_ansi(before)

    def enter(self, *, timeout=60.0, expect_prompt=True):
        """Sends CR (0x0d) to execute whatever is currently on the prompt line.

        Returns `(executed_line, output, elapsed_seconds)`.
        """
        start = time.monotonic()
        self.io.sendall(KEY_ENTER)
        before_nl, _ = self.until_raw(r"\r\n", timeout=min(timeout, 20.0))
        executed = clean_output(before_nl)
        if not expect_prompt:
            return executed, "", time.monotonic() - start
        output = self.wait_prompt(timeout=timeout)
        return executed, output, time.monotonic() - start

    def ask(self, line, *, timeout=60.0, expect_prompt=True):
        """Types `line` at the `ratvisor> ` prompt, submits it, and returns `(output, elapsed)`."""
        self._sync_stale_prompt()
        typed_len = 0
        for ch in line:
            code = ord(ch)
            if 32 <= code < 127:
                if typed_len < LINE_MAX:
                    typed_len += 1
                expected = line[:typed_len]
                self.send_key(ch, wait_redraw=True, expect_text=expected, timeout=15.0)
            else:
                self.send_key(ch, wait_redraw=True, timeout=15.0)

        start = time.monotonic()
        self.io.sendall(KEY_ENTER)
        # Normal case: `\r\n` arrives immediately after the echoed command line.
        # If background `watch()` redrew the prompt right before CR, wait for the
        # redrawn `PROMPT_REDRAW + expected + \r\n`.
        before_nl, _ = self.until_raw(r"\r\n", timeout=min(timeout, 20.0))
        if "\r\x1b[K" in before_nl:
            expected_line = line[:LINE_MAX]
            if not before_nl.endswith(PROMPT_REDRAW + expected_line):
                self.until_raw(
                    re.escape(PROMPT_REDRAW + expected_line) + r"\r\n",
                    timeout=min(timeout, 20.0),
                )

        if not expect_prompt:
            return "", time.monotonic() - start
        output = self.wait_prompt(timeout=timeout)
        return output, time.monotonic() - start

    def console_attach(self, vm, timeout=20.0):
        """Runs `console <vm>` and leaves the session attached to that VM's serial console."""
        self.ask(f"console {vm}", timeout=timeout, expect_prompt=False)

    def console_detach(self, timeout=20.0):
        """Sends Ctrl-] (0x1d) to leave a VM console and waits for `ratvisor> ` to return."""
        self.io.sendall(KEY_CTRL_RB)
        return self.wait_prompt(timeout=timeout)


class Report:
    """Records transcript lines and pass/fail counts across test steps."""

    def __init__(self, transcript_path=None):
        self.transcript_path = transcript_path
        self._file = None
        if transcript_path:
            os.makedirs(os.path.dirname(os.path.realpath(transcript_path)), exist_ok=True)
            self._file = open(transcript_path, "w", encoding="utf-8")
        self.ok = 0
        self.wrong = 0

    @property
    def good(self):
        return self.wrong == 0

    def close(self):
        if self._file is not None:
            self._file.close()
            self._file = None

    def say(self, text):
        print(text, flush=True)
        if self._file is not None:
            print(text, file=self._file, flush=True)

    def expect(self, name, condition, detail=None):
        passed = bool(condition)
        if passed:
            self.ok += 1
            self.say(f"  [ok] {name}")
        else:
            self.wrong += 1
            suffix = f" ({detail})" if detail else ""
            self.say(f"  [WRONG] {name}{suffix}")
        return passed

    def check(self, name, text, *, expect=(), absent=()):
        """Asserts every substring in `expect` is present and every substring in `absent` is absent."""
        problems = []
        for sub in _as_tuple(expect):
            if sub not in text:
                problems.append(f"missing {sub!r}")
        for sub in _as_tuple(absent):
            if sub in text:
                problems.append(f"unexpected {sub!r}")
        return self.expect(name, not problems, "; ".join(problems) if problems else None)

    def summary(self):
        verdict = "all is as it should be" if self.good else "SOMETHING IS WRONG"
        self.say(f"\n{self.ok} ok, {self.wrong} wrong: {verdict}")
        return self.good


def ask(shell, report, cmd, name=None, *, expect=(), absent=(), timeout=60.0):
    """Helper: sends `cmd`, logs output to `report`, and checks expect/absent assertions."""
    out, took = shell.ask(cmd, timeout=timeout)
    header = f"\n{PROMPT}{cmd}    ({took * 1000:.0f} ms)"
    report.say(header + ("\n" + out if out else ""))
    if name is not None or expect or absent:
        report.check(name or cmd, out, expect=expect, absent=absent)
    return out


def _assert_not_block_device(path):
    if os.path.exists(path) and stat.S_ISBLK(os.stat(path).st_mode):
        raise ShellError(f"refusing to use real block device: {path}")


def _terminate_qemu(proc):
    """Ensures QEMU and its `timeout` wrapper process group are killed cleanly."""
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    proc.wait(timeout=5)


@contextlib.contextmanager
def launch_shell(
    run_dir,
    *,
    disk=None,
    disk_mib=256,
    nic=True,
    smp=None,
    mem=None,
    qemu_timeout=300,
    extra_qemu_args=(),
    env_overrides=None,
    boot_timeout=120.0,
):
    """Context manager that boots build/ratvisor-shell.efi in QEMU under `run_dir`.

    - Copies `images/shell/{vmlinuz,initrd,initrd-disk}` into `run_dir/esp/EFI/ratvisor/`.
    - If `disk` is provided, attaches that raw image as an NVMe drive (refusing block devices).
    - Else if `disk_mib` is positive, creates a fresh scratch NVMe volume disk `run_dir/disk.raw`.
    - Always kills the QEMU process group on exit or failure.
    """
    run = os.path.realpath(run_dir)
    os.makedirs(run, exist_ok=True)

    efi_path = os.path.join(REPO, "build", "ratvisor-shell.efi")
    if not os.path.isfile(efi_path):
        raise ShellError(f"missing {efi_path}; run tools/build.sh first")

    guest_dir = os.path.join(REPO, "images", "shell")
    esp_rv = os.path.join(run, "esp", "EFI", "ratvisor")
    os.makedirs(esp_rv, exist_ok=True)
    for fname in ("vmlinuz", "initrd", "initrd-disk"):
        src = os.path.join(guest_dir, fname)
        if not os.path.isfile(src):
            raise ShellError(f"missing {src}; run tools/fetch-guest.sh first")
        shutil.copyfile(src, os.path.join(esp_rv, fname))

    sock = os.path.join(run, "serial.sock")
    if os.path.exists(sock):
        os.remove(sock)

    drive_args = []
    if disk is not None:
        disk_path = os.path.realpath(disk)
        _assert_not_block_device(disk_path)
        if not os.path.isfile(disk_path):
            raise ShellError(f"disk image not found: {disk_path}")
        drive_args = [
            "-drive", f"if=none,id=vms,file={disk_path},format=raw",
            "-device", "nvme,drive=vms,serial=scratch",
        ]
    elif disk_mib:
        disk_path = os.path.join(run, "disk.raw")
        _assert_not_block_device(disk_path)
        if os.path.exists(disk_path):
            os.remove(disk_path)
        subprocess.run(
            [sys.executable, os.path.join(HERE, "volumes.py"), "make", disk_path, str(disk_mib)],
            check=True,
        )
        drive_args = [
            "-drive", f"if=none,id=vms,file={disk_path},format=raw",
            "-device", "nvme,drive=vms,serial=scratch",
        ]

    nic_args = ["-nic", "user,model=igb"] if nic else ["-nic", "none"]

    env = {
        "SMP": str(smp if smp is not None else os.environ.get("SMP", "4")),
        "MEM": str(mem if mem is not None else os.environ.get("MEM", "8192")),
        **os.environ,
        "EFI": "ratvisor-shell.efi",
    }
    if env_overrides:
        env.update(env_overrides)

    stderr_path = os.path.join(run, "qemu.stderr")
    stderr_fh = open(stderr_path, "wb")
    qemu = None
    shell = None
    try:
        qemu = subprocess.Popen(
            [
                os.path.join(HERE, "run-qemu.sh"),
                run,
                "--socket",
                "--timeout",
                str(qemu_timeout),
                "--",
                "-device",
                "intel-iommu,intremap=off,aw-bits=48",
                *drive_args,
                *nic_args,
                *extra_qemu_args,
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr_fh,
            start_new_session=True,
        )
        shell = Shell(sock, proc=qemu, stderr_path=stderr_path)
        greeting = shell.wait_boot(timeout=boot_timeout)
        yield shell, greeting
    finally:
        if shell is not None:
            shell.close()
        _terminate_qemu(qemu)
        stderr_fh.close()


# ---------------------------------------------------------------------------
# Scenarios (named and structured so #6 command grouping and #7 completion
# can rewrite or extend individual sections cleanly).
# ---------------------------------------------------------------------------


def scenario_help(shell, report):
    """Covers `help` output."""
    report.say("\n== help ==")
    ask(
        shell,
        report,
        "help",
        "help lists shell commands",
        expect=(
            "list",
            "create MIB VCPUS",
            "delete NUMBER",
            "start NUMBER",
            "console NUMBER",
            "stop NUMBER",
            "clone NUMBER",
            "volume",
            "forward",
            "net",
            "usb",
            "boot",
            "reboot",
        ),
        absent=("unknown command",),
    )


def scenario_net(shell, report, *, expect_nic=True):
    """Covers `net` status reporting."""
    report.say("\n== net ==")
    if expect_nic:
        ask(
            shell,
            report,
            "net",
            "net reports driven network card",
            expect=(
                "a card that ratvisor can drive",
                "ratvisor drives the network card",
                "frames that came:",
            ),
            absent=("unknown command", "the machines have no network"),
        )
    else:
        ask(
            shell,
            report,
            "net",
            "net reports no network card",
            expect=("the machines have no network",),
            absent=("unknown command",),
        )


def scenario_vm_lifecycle(shell, report):
    """Covers `list`, `create`, `start`, `console`/exit (Ctrl-]), `stop`, `delete`."""
    report.say("\n== vm lifecycle (list, create, start, console/exit, stop, delete) ==")
    ask(
        shell,
        report,
        "list",
        "list initially shows no virtual machines",
        expect=("there are no virtual machines",),
        absent=("vm 0:",),
    )
    ask(
        shell,
        report,
        "create 512 1",
        "create makes vm 0",
        expect=("created vm 0",),
        absent=("not created",),
    )
    ask(
        shell,
        report,
        "list",
        "list shows stopped vm 0",
        expect=("vm 0: stopped, 512 MiB, 1 vcpus, memory at MiB ",),
        absent=("there are no virtual machines", "running"),
    )
    ask(
        shell,
        report,
        "start 0",
        "start launches vm 0",
        expect=("started vm 0: console 0 shows its console",),
        absent=("not started",),
    )
    ask(
        shell,
        report,
        "list",
        "list shows running vm 0",
        expect=("vm 0: running, 512 MiB, 1 vcpus, memory at MiB ",),
        absent=("vm 0: stopped",),
    )

    # Attach to console 0, wait for Ubuntu guest login prompt, then exit via Ctrl-].
    start_t = time.monotonic()
    shell.console_attach(0)
    console_out = shell.until(r"login: ", timeout=90.0)
    took_ms = (time.monotonic() - start_t) * 1000
    report.say(f"\n{PROMPT}console 0    ({took_ms:.0f} ms to guest login)")
    tail_lines = [l for l in clean_output(console_out).splitlines() if l][-6:]
    report.say("\n".join(tail_lines))
    report.check(
        "console 0 shows booted Ubuntu guest login",
        console_out,
        expect=("login:",),
        absent=("there is no virtual machine",),
    )

    detach_start = time.monotonic()
    shell.console_detach(timeout=20.0)
    report.say(f"\n<Ctrl-]>    ({(time.monotonic() - detach_start) * 1000:.0f} ms)")
    ask(
        shell,
        report,
        "list",
        "after Ctrl-] console exit, shell prompt works and vm 0 is still running",
        expect=("vm 0: running, 512 MiB, 1 vcpus",),
        absent=("vm 0: stopped",),
    )

    ask(
        shell,
        report,
        "stop 0",
        "stop halts running vm 0",
        expect=("stopped",),
        absent=("there is no running", "does not stop"),
    )
    ask(
        shell,
        report,
        "list",
        "list shows vm 0 stopped after stop",
        expect=("vm 0: stopped, 512 MiB, 1 vcpus",),
        absent=("vm 0: running",),
    )
    ask(
        shell,
        report,
        "delete 0",
        "delete removes stopped vm 0",
        expect=("deleted",),
        absent=("there is no stopped", "stays"),
    )
    ask(
        shell,
        report,
        "list",
        "list shows no virtual machines after delete",
        expect=("there are no virtual machines",),
        absent=("vm 0:",),
    )


def scenario_volumes(shell, report):
    """Covers `volume` help, format, create, list, read, write, clone, attach, detach, delete."""
    report.say("\n== volumes (format, create, read, write, clone, attach, detach, list, delete) ==")
    ask(
        shell,
        report,
        "volume",
        "volume alone prints subcommand help",
        expect=(
            "volume list",
            "volume create VOLUME MIB",
            "volume clone VOLUME NEW",
            "volume delete VOLUME",
            "volume read VOLUME SECTOR",
            "volume write VOLUME SECTOR TEXT",
            "volume attach VOLUME NUMBER",
            "volume detach NUMBER",
            "volume format",
        ),
        absent=("unknown command",),
    )
    ask(
        shell,
        report,
        "volume format",
        "volume format initializes scratch NVMe area",
        expect=("free for what is written to volumes:", "chunks of"),
        absent=("no:", "failed"),
    )
    ask(
        shell,
        report,
        "volume list",
        "volume list initially has no volumes",
        expect=("there are no volumes", "free for what is written to volumes:"),
        absent=("volume 0:",),
    )
    ask(
        shell,
        report,
        "volume create 0 64",
        "volume create makes volume 0",
        expect=("created",),
        absent=("not created",),
    )
    ask(
        shell,
        report,
        "volume list",
        "volume list shows volume 0",
        expect=("volume 0: 64 MiB",),
        absent=("there are no volumes",),
    )
    ask(
        shell,
        report,
        "volume read 0 5",
        "fresh volume sector reads as all zeros",
        expect=("the sector is all zeros",),
        absent=("no such",),
    )
    ask(
        shell,
        report,
        "volume write 0 5 hello from shell demo",
        "volume write writes text to sector 5",
        expect=("written",),
        absent=("not written", "no such"),
    )
    ask(
        shell,
        report,
        "volume read 0 5",
        "volume read returns written text",
        expect=("hello from shell", "demo"),
        absent=("the sector is all zeros",),
    )
    ask(
        shell,
        report,
        "volume clone 0 1",
        "volume clone creates volume 1 from volume 0",
        expect=("cloned",),
        absent=("not cloned",),
    )
    ask(
        shell,
        report,
        "volume read 1 5",
        "cloned volume 1 inherits source sector 5",
        expect=("hello from shell", "demo"),
        absent=("the sector is all zeros",),
    )
    ask(
        shell,
        report,
        "volume write 1 5 written on clone",
        "volume write updates clone sector 5",
        expect=("written",),
        absent=("not written",),
    )
    ask(
        shell,
        report,
        "volume read 1 5",
        "clone sector 5 has new content",
        expect=("written on clone",),
        absent=("hello from shell",),
    )
    ask(
        shell,
        report,
        "volume read 0 5",
        "source volume 0 is untouched by clone write",
        expect=("hello from shell",),
        absent=("written on clone",),
    )

    # Attach/detach volume 0 on a stopped VM.
    ask(
        shell,
        report,
        "create 512 1",
        "create vm 0 for volume attach/detach",
        expect=("created vm 0",),
    )
    ask(
        shell,
        report,
        "volume attach 0 0",
        "volume attach attaches volume 0 to vm 0",
        expect=("attached",),
        absent=("not attached", "there is no stopped"),
    )
    ask(
        shell,
        report,
        "volume list",
        "volume list shows volume 0 attached to vm 0 and volume 1 unattached",
        expect=("volume 0: 64 MiB, the disk of vm 0", "volume 1: 64 MiB"),
        absent=("volume 1: 64 MiB, the disk of",),
    )
    ask(
        shell,
        report,
        "volume delete 0",
        "volume delete refuses attached volume 0",
        expect=("not deleted: there is no such volume, or it is a machine's disk",),
        absent=("\ndeleted",),
    )
    ask(
        shell,
        report,
        "volume detach 0",
        "volume detach detaches volume from vm 0",
        expect=("detached",),
        absent=("there is no stopped",),
    )
    ask(
        shell,
        report,
        "volume list",
        "volume list shows volume 0 detached",
        expect=("volume 0: 64 MiB", "volume 1: 64 MiB"),
        absent=("the disk of vm 0",),
    )
    ask(shell, report, "delete 0", "delete vm 0 after detach", expect=("deleted",))
    ask(shell, report, "volume delete 1", "volume delete removes volume 1", expect=("deleted",))
    ask(shell, report, "volume delete 0", "volume delete removes volume 0", expect=("deleted",))
    ask(
        shell,
        report,
        "volume list",
        "volume list empty after cleanup",
        expect=("there are no volumes",),
        absent=("volume 0:", "volume 1:"),
    )


def _ensure_volumes_formatted(shell):
    """Formats the scratch volume partition if not yet formatted (lets vm_clone run standalone)."""
    out, _ = shell.ask("volume list", timeout=30.0)
    if "see volume format" in out:
        shell.ask("volume format", timeout=60.0)


def scenario_vm_clone(shell, report):
    """Covers VM `clone` with an attached volume."""
    report.say("\n== vm clone ==")
    _ensure_volumes_formatted(shell)
    ask(shell, report, "volume create 0 64", "create volume 0 for vm clone", expect=("created",))
    ask(
        shell,
        report,
        "volume write 0 3 vm clone payload",
        "seed volume 0 sector 3",
        expect=("written",),
    )
    ask(shell, report, "create 512 1", "create vm 0 for clone", expect=("created vm 0",))
    ask(shell, report, "volume attach 0 0", "attach volume 0 to vm 0", expect=("attached",))
    ask(
        shell,
        report,
        "clone 0",
        "clone 0 creates vm 1 with cloned volume 1",
        expect=("created vm 1 with volume 1",),
        absent=("not cloned", "there is no"),
    )
    ask(
        shell,
        report,
        "list",
        "list shows both vm 0 and cloned vm 1",
        expect=("vm 0: stopped, 512 MiB, 1 vcpus", "vm 1: stopped, 512 MiB, 1 vcpus"),
    )
    ask(
        shell,
        report,
        "volume list",
        "volume list shows vm 0 and vm 1 with separate volumes",
        expect=("volume 0: 64 MiB, the disk of vm 0", "volume 1: 64 MiB, the disk of vm 1"),
    )
    ask(
        shell,
        report,
        "volume read 1 3",
        "cloned vm's volume 1 carries vm 0's payload",
        expect=("vm clone payload",),
        absent=("the sector is all zeros",),
    )
    ask(shell, report, "volume detach 1", "detach volume from vm 1", expect=("detached",))
    ask(shell, report, "volume detach 0", "detach volume from vm 0", expect=("detached",))
    ask(shell, report, "delete 1", "delete cloned vm 1", expect=("deleted",))
    ask(shell, report, "delete 0", "delete source vm 0", expect=("deleted",))
    ask(shell, report, "volume delete 1", "delete cloned volume 1", expect=("deleted",))
    ask(shell, report, "volume delete 0", "delete source volume 0", expect=("deleted",))


def scenario_line_editing(shell, report):
    """Covers raw key byte input without newline: backspace (0x08), Ctrl-U (0x15), Ctrl-C (0x03), Tab (0x09)."""
    report.say("\n== raw keys and line editing (backspace, Ctrl-U, Ctrl-C, Tab) ==")

    # Backspace (0x08): type "lisx", backspace, "t", then Enter -> runs `list`.
    shell.send_keys(b"lisx")
    shell.send_key(KEY_BS)
    shell.send_keys(b"t")
    executed, out, took = shell.enter()
    report.say(f"\n{PROMPT}<raw: lisx + BS + t + CR> -> {executed!r}    ({took * 1000:.0f} ms)\n{out}")
    report.check(
        "raw backspace edits line to `list`",
        out,
        expect=("there are no virtual machines",),
        absent=("unknown command",),
    )

    # Ctrl-U (0x15): type garbage, clear with Ctrl-U, then type `list` and Enter.
    shell.send_keys(b"garbage_u")
    cleared_before = shell.read_and_clear_line()
    shell.send_keys(b"list")
    executed, out, took = shell.enter()
    report.say(
        f"\n{PROMPT}<raw: garbage_u + Ctrl-U + list + CR> (cleared {cleared_before!r}) -> "
        f"{executed!r}    ({took * 1000:.0f} ms)\n{out}"
    )
    report.expect("read_and_clear_line captured pre-Ctrl-U buffer", cleared_before == "garbage_u")
    report.check(
        "Ctrl-U clears line so subsequent `list` runs cleanly",
        out,
        expect=("there are no virtual machines",),
        absent=("unknown command",),
    )

    # Ctrl-C (0x03): type garbage, clear with Ctrl-C, then type `list` and Enter.
    shell.send_keys(b"garbage_c")
    shell.send_key(KEY_CTRL_C)
    shell.send_keys(b"list")
    executed, out, took = shell.enter()
    report.say(f"\n{PROMPT}<raw: garbage_c + Ctrl-C + list + CR> -> {executed!r}    ({took * 1000:.0f} ms)\n{out}")
    report.check(
        "Ctrl-C clears line so subsequent `list` runs cleanly",
        out,
        expect=("there are no virtual machines",),
        absent=("unknown command",),
    )

    # Raw Tab (0x09) without newline: prompt redraws cleanly (no crash/hang) and accepts further keys.
    # On main today Tab is ignored; #7 completion tests will assert completed text here.
    shell.send_keys(b"li")
    shell.send_key(KEY_TAB)
    tab_line = shell.read_and_clear_line()
    report.say(f"\n{PROMPT}<raw: li + TAB + Ctrl-U> -> line was {tab_line!r}")
    report.expect("raw Tab (0x09) keeps prompt responsive", tab_line.startswith("li"))


def scenario_negative(shell, report):
    """Covers unknown commands, wrong arity, invalid targets, and garbage input."""
    report.say("\n== negative cases (unknown command, wrong arity, invalid targets, garbage) ==")
    ask(
        shell,
        report,
        "frobnicate",
        "unknown command is rejected",
        expect=("unknown command, or not its arguments: type help",),
    )
    ask(
        shell,
        report,
        "create",
        "create with 0 args is rejected",
        expect=("unknown command, or not its arguments: type help",),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "create 512",
        "create with 1 arg is rejected",
        expect=("unknown command, or not its arguments: type help",),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "create 512 1 2",
        "create with 3 args is rejected",
        expect=("unknown command, or not its arguments: type help",),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "list extra",
        "list with unexpected arg is rejected",
        expect=("unknown command, or not its arguments: type help",),
    )
    ask(
        shell,
        report,
        "start",
        "start with missing vm number is rejected",
        expect=("unknown command, or not its arguments: type help",),
        absent=("started vm",),
    )
    ask(
        shell,
        report,
        "create 100 1",
        "create with memory below 256 MiB is refused",
        expect=("not created: a virtual machine has 256 to 3072 MiB",),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "create abc def",
        "create with non-numeric args is refused",
        expect=("not created",),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "start 99",
        "start on nonexistent vm is refused",
        expect=("there is no stopped virtual machine with that number",),
        absent=("started vm",),
    )
    ask(
        shell,
        report,
        "stop 99",
        "stop on nonexistent vm is refused",
        expect=("there is no running virtual machine with that number",),
        absent=("stopped",),
    )
    ask(
        shell,
        report,
        "console 99",
        "console on nonexistent vm is refused",
        expect=("there is no virtual machine with that number",),
    )
    ask(
        shell,
        report,
        "delete 99",
        "delete on nonexistent vm is refused",
        expect=("there is no stopped virtual machine with that number",),
        absent=("deleted",),
    )
    ask(
        shell,
        report,
        "clone 99",
        "clone on nonexistent vm is refused",
        expect=("there is no virtual machine with that number and a volume",),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "volume bogus",
        "unknown volume subcommand is rejected",
        expect=("unknown command, or not its arguments: type volume",),
    )
    ask(
        shell,
        report,
        "volume create 0",
        "volume create with wrong arity is rejected",
        expect=("unknown command, or not its arguments: type volume",),
        absent=("created",),
    )
    ask(
        shell,
        report,
        "!@#$%^&*()",
        "punctuation garbage is rejected cleanly",
        expect=("unknown command, or not its arguments: type help",),
    )
    ask(
        shell,
        report,
        "   ",
        "whitespace-only line produces no error",
        absent=("unknown command",),
    )
    ask(
        shell,
        report,
        "",
        "empty line produces no error",
        absent=("unknown command",),
    )


SCENARIOS = {
    "help": scenario_help,
    "net": scenario_net,
    "vm_lifecycle": scenario_vm_lifecycle,
    "volumes": scenario_volumes,
    "vm_clone": scenario_vm_clone,
    "line_editing": scenario_line_editing,
    "negative": scenario_negative,
}


def run_scenarios(
    run_dir,
    scenarios=None,
    *,
    transcript=None,
    disk=None,
    disk_mib=256,
    nic=True,
    smp=None,
    mem=None,
    qemu_timeout=300,
):
    """Boots ratvisor-shell in QEMU and runs the requested scenarios; returns exit code (0/1)."""
    selected = list(SCENARIOS.keys()) if scenarios is None else list(scenarios)
    report = Report(transcript)
    try:
        with launch_shell(
            run_dir,
            disk=disk,
            disk_mib=disk_mib,
            nic=nic,
            smp=smp,
            mem=mem,
            qemu_timeout=qemu_timeout,
        ) as (shell, greeting):
            report.say("== ratvisor-shell boot ==")
            report.say(greeting)
            report.check(
                "shell greeted and reached prompt",
                greeting,
                expect=("ratvisor shell:", "Type help for the commands."),
            )
            for name in selected:
                fn = SCENARIOS[name]
                if name == "net":
                    fn(shell, report, expect_nic=nic)
                else:
                    fn(shell, report)
    except ShellError as exc:
        report.expect(f"driver error: {exc}", False)
    finally:
        passed = report.summary()
        report.close()
    return 0 if passed else 1


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="QEMU/KVM serial-shell regression driver for ratvisor-shell.efi."
    )
    parser.add_argument(
        "run_dir",
        nargs="?",
        help="Scratch directory for ESP, OVMF vars, serial socket/log, and scratch disk.",
    )
    parser.add_argument(
        "--transcript",
        default=os.path.join(HERE, "observed", "shell-demo.txt"),
        help="Output transcript path (default: tools/observed/shell-demo.txt).",
    )
    disk_group = parser.add_mutually_exclusive_group()
    disk_group.add_argument("--disk", help="Existing raw NVMe disk image (never a real block device).")
    disk_group.add_argument(
        "--disk-mib",
        type=int,
        default=256,
        help="Size in MiB of fresh scratch NVMe volume disk in RUN_DIR (default: 256).",
    )
    disk_group.add_argument(
        "--no-disk",
        action="store_true",
        help="Boot without an NVMe disk image (like tools/shell.sh without DISK).",
    )
    parser.add_argument(
        "--no-nic",
        action="store_true",
        help="Boot with `-nic none` instead of `-nic user,model=igb`.",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        choices=list(SCENARIOS.keys()),
        help="Run only the named scenario(s).",
    )
    parser.add_argument(
        "--list-scenarios",
        action="store_true",
        help="Print available scenario names and exit.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="Outer QEMU timeout in seconds (default: 300).",
    )
    args = parser.parse_args(argv)
    if args.list_scenarios:
        for name in SCENARIOS:
            print(name)
        sys.exit(0)
    if not args.run_dir:
        parser.error("RUN_DIR is required (unless --list-scenarios is passed)")
    return args


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    disk_mib = 0 if args.no_disk else args.disk_mib
    selected = args.only
    if selected is None and args.no_disk:
        selected = [k for k in SCENARIOS if k not in ("volumes", "vm_clone")]
    rc = run_scenarios(
        args.run_dir,
        scenarios=selected,
        transcript=args.transcript,
        disk=args.disk,
        disk_mib=disk_mib,
        nic=not args.no_nic,
        qemu_timeout=args.timeout,
    )
    sys.exit(rc)


if __name__ == "__main__":
    main()
