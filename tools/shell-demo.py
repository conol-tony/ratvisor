#!/usr/bin/env python3
"""Reusable QEMU/KVM serial-shell regression driver for ratvisor-shell.efi.

Boots build/ratvisor-shell.efi with the shell guest images (as tools/shell.sh
does) and an optional scratch NVMe volume disk under a caller-chosen RUN_DIR,
drives the serial shell over a Unix socket, checks output assertions, writes a
transcript to RUN_DIR/shell-demo.txt, and exits non-zero on any failure. Never
touches real disks.

On a full passing default run (all default scenarios, default scratch NVMe disk
and NIC, exit status 0), or when `--update-observed` is explicitly passed on a
passing run, atomically replaces `tools/observed/shell-demo.txt`. Partial or
failing runs never overwrite `tools/observed/shell-demo.txt`.

Note on serial records: asynchronous background VM `watch()` notices that arrive
between commands are dropped when synchronizing to the latest `ratvisor> `
prompt redraw, so they do not appear in the shell-demo transcript. The complete,
unfiltered serial stream is always recorded in `RUN_DIR/serial.log`.

usage: shell-demo.py RUN_DIR [--transcript PATH] [--update-observed | --no-update-observed]
                             [--disk PATH | --disk-mib MIB | --no-disk]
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
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
DEFAULT_OBSERVED = os.path.join(HERE, "observed", "shell-demo.txt")

PROMPT = "ratvisor> "
PROMPT_REDRAW = "\r\x1b[Kratvisor> "
LINE_MAX = 96

# Common raw control key bytes and ANSI escape keystrokes (sent without CR/LF).
KEY_CTRL_C = b"\x03"
KEY_BS = b"\x08"
KEY_TAB = b"\x09"
KEY_ENTER = b"\x0d"
KEY_CTRL_U = b"\x15"
KEY_CTRL_RB = b"\x1d"
KEY_DEL = b"\x7f"
KEY_UP = b"\x1b[A"
KEY_DOWN = b"\x1b[B"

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


def _paths_alias(path_a, path_b):
    """Returns True if `path_a` and `path_b` refer to the same file (canonical path or hard link)."""
    if not path_a or not path_b:
        return False
    if os.path.realpath(path_a) == os.path.realpath(path_b):
        return True
    try:
        return os.path.samefile(path_a, path_b)
    except OSError:
        return False


def _atomic_copy(src, dst):
    """Atomically replaces `dst` with a copy of `src` via a unique sibling temp file."""
    dst_real = os.path.realpath(dst)
    parent = os.path.dirname(dst_real)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(dst_real)}.", suffix=".tmp", dir=parent)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst_real)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


@contextlib.contextmanager
def _termination_signal_handlers():
    """Turns SIGTERM/SIGHUP into SystemExit on the main thread so finally blocks kill QEMU."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _handle(signum, _frame):
        raise SystemExit(128 + signum)

    previous = {}
    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, _handle)
        except (OSError, ValueError):
            pass
    try:
        yield
    finally:
        for sig, old in previous.items():
            try:
                signal.signal(sig, old)
            except (OSError, ValueError):
                pass


class Shell:
    """Deterministic driver for ratvisor's serial shell over a QEMU Unix socket.

    Synchronizes on ratvisor's exact prompt redraw sequence (`\\r\\x1b[Kratvisor> `)
    rather than sleeping for machine-dependent durations. Tracks the expected
    prompt line buffer across printable keys, Backspace, Ctrl-C, and Ctrl-U so
    intermediate redraws cannot desynchronize subsequent keystrokes.
    """

    def __init__(self, sock_path, proc=None, connect_timeout=60.0, stderr_path=None):
        self.sock_path = sock_path
        self.proc = proc
        self.stderr_path = stderr_path
        self._raw = ""
        self._typed = ""
        self.last_raw_output = ""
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
        self._typed = ""
        return clean_output(matched[:-len(PROMPT_REDRAW)])

    def wait_prompt(self, timeout=30.0):
        """Waits for the next `ratvisor> ` prompt redraw; returns cleaned output before it."""
        before, _ = self.until_raw(re.escape(PROMPT_REDRAW), timeout=timeout)
        self._typed = ""
        self.last_raw_output = before
        return clean_output(before)

    def _sync_stale_prompt(self):
        """Drops asynchronous pre-command prompt redraws (e.g. background VM watch notices).

        Dropped watch messages are still preserved verbatim in `RUN_DIR/serial.log`.
        """
        self.drain_nowait()
        idx = self._raw.rfind(PROMPT_REDRAW)
        if idx != -1:
            self._raw = self._raw[idx + len(PROMPT_REDRAW):]

    def send_key(self, key, *, wait_redraw=True, expect_text=None, timeout=15.0):
        """Sends a single keystroke WITHOUT appending a newline.

        Accepts either a 1-byte key (int, 1-byte `bytes`, or 1-char `str`) or a
        multi-byte ANSI escape sequence starting with `\\x1b` (e.g. `KEY_UP` =
        `b"\\x1b[A"`, `KEY_DOWN` = `b"\\x1b[B"`), which is sent whole before
        waiting for the single resulting prompt redraw. Non-escape multi-byte
        values are rejected (use `send_keys` to send multiple single-byte keys).

        When `wait_redraw` is True (the default at the shell prompt), tracks the
        expected prompt prefix across printable ASCII, Backspace (0x08/0x7f),
        Ctrl-C (0x03), and Ctrl-U (0x15) and waits for `\\r\\x1b[Kratvisor> ` +
        expected prefix so intermediate redraws cannot desynchronize input.
        For keys whose resulting buffer cannot be predicted (e.g. Tab 0x09 or
        escape sequences like Up/Down history recall), prefix tracking resets
        until `enter()`, `read_and_clear_line()`, Ctrl-C, or Ctrl-U; run such
        raw-key tests with no background VMs emitting asynchronous watch notices.
        Returns the raw text that arrived before the matched redraw.
        """
        if isinstance(key, int):
            raw_bytes = bytes([key])
        elif isinstance(key, str):
            raw_bytes = key.encode("latin-1")
        else:
            raw_bytes = bytes(key)

        if len(raw_bytes) == 0:
            raise ValueError("send_key expects a non-empty keystroke")
        is_escape_seq = len(raw_bytes) > 1 and raw_bytes[0] == 0x1B
        if len(raw_bytes) != 1 and not is_escape_seq:
            raise ValueError(
                f"send_key expects 1 byte or an ESC sequence, got {raw_bytes!r}; "
                "use send_keys() for multiple single-byte keys"
            )

        if not wait_redraw:
            self._typed = None
            self.io.sendall(raw_bytes)
            return ""

        self._sync_stale_prompt()

        # Predict the expected line buffer when deterministic.
        predicted = None
        if len(raw_bytes) == 1:
            code = raw_bytes[0]
            if code in (0x03, 0x15):
                self._typed = ""
                predicted = ""
            elif 32 <= code < 127:
                if self._typed is not None:
                    if len(self._typed) < LINE_MAX:
                        self._typed += chr(code)
                    predicted = self._typed
            elif code in (0x08, 0x7F):
                if self._typed is not None:
                    self._typed = self._typed[:-1]
                    predicted = self._typed
            else:
                # Tab (0x09), Ctrl-P/Ctrl-N, etc.: resulting line depends on shell state.
                self._typed = None
        else:
            # Multi-byte ANSI escape sequence (e.g. Up/Down arrow history recall).
            self._typed = None

        suffix = expect_text if expect_text is not None else (predicted or "")
        self.io.sendall(raw_bytes)
        target = PROMPT_REDRAW + suffix
        before, _ = self.until_raw(re.escape(target), timeout=timeout)
        return before

    def send_keys(self, data, *, wait_redraw=True, timeout=15.0):
        """Sends single-byte raw keys one at a time WITHOUT appending a newline.

        Uses `send_key` per byte, inheriting prefix tracking across printable
        characters, Backspace (0x08), Ctrl-C (0x03), and Ctrl-U (0x15). For
        multi-byte ANSI escape sequences (such as `KEY_UP`/`KEY_DOWN`), call
        `send_key(KEY_UP)` directly. After an unknown-buffer key like Tab (0x09),
        run without background VMs emitting asynchronous watch notices until
        resynchronized via `read_and_clear_line()` or `enter()`.
        Returns the list of pre-redraw raw segments (one per byte sent).
        """
        raw_bytes = data.encode("latin-1") if isinstance(data, str) else bytes(data)
        segments = []
        for byte in raw_bytes:
            segments.append(self.send_key(byte, wait_redraw=wait_redraw, timeout=timeout))
        return segments

    def read_and_clear_line(self, timeout=15.0):
        """Synchronizes with Ctrl-U (0x15) to return the exact text on the prompt line and clear it."""
        prior_typed = self._typed
        before = self.send_key(KEY_CTRL_U, wait_redraw=True, timeout=timeout)
        wire_text = strip_ansi(before)
        if wire_text or prior_typed is None:
            return wire_text
        return prior_typed

    def enter(self, *, timeout=60.0, expect_prompt=True):
        """Sends CR (0x0d) to execute whatever is currently on the prompt line.

        Returns `(executed_line, output, elapsed_seconds)`.
        """
        expected_line = self._typed
        self._typed = ""
        start = time.monotonic()
        self.io.sendall(KEY_ENTER)
        before_nl, _ = self.until_raw(r"\r\n", timeout=min(timeout, 20.0))
        if expected_line is not None and "\r\x1b[K" in before_nl:
            if not before_nl.endswith(PROMPT_REDRAW + expected_line):
                self.until_raw(
                    re.escape(PROMPT_REDRAW + expected_line) + r"\r\n",
                    timeout=min(timeout, 20.0),
                )
            executed = expected_line
        elif expected_line is not None and not strip_ansi(before_nl):
            executed = expected_line
        else:
            executed = clean_output(before_nl)
        if not expect_prompt:
            self._typed = None
            return executed, "", time.monotonic() - start
        output = self.wait_prompt(timeout=timeout)
        return executed, output, time.monotonic() - start

    def ask(self, line, *, timeout=60.0, expect_prompt=True):
        """Types `line` at the `ratvisor> ` prompt, submits it, and returns `(output, elapsed)`."""
        self._sync_stale_prompt()
        self._typed = ""
        self.send_keys(line, wait_redraw=True, timeout=15.0)
        _, output, elapsed = self.enter(timeout=timeout, expect_prompt=expect_prompt)
        # A job goes on beside the prompt, and what became of it comes above a new one.
        if expect_prompt and re.search(r"^job \d+ has begun", output, re.M):
            start = time.monotonic()
            output += "\n" + self.wait_prompt(timeout=timeout)
            elapsed += time.monotonic() - start
        return output, elapsed

    def console_attach(self, vm, timeout=20.0):
        """Runs `vm console <vm>` and leaves the session attached to that VM's serial console."""
        self.ask(f"vm console {vm}", timeout=timeout, expect_prompt=False)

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
        self.last_ok = True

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

    def check(self, name, text, *, expect=(), absent=(), exact=None):
        """Asserts exact match (if `exact` is set) and required/forbidden substrings."""
        problems = []
        if exact is not None and text != exact:
            problems.append(f"expected exact {exact!r}, got {text!r}")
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


UNSAVED = "volatile, inventory not saved"
KEPT_BY_AN_INVENTORY = re.compile(
    r"\s*(vm (create|delete|clone)|stor (attach|detach)|net (forward|unforward|(un)?switch|plug|trunk|unplug|private|(un)?gateway))\s"
)


def without_unsaved(report, cmd, out):
    """`out` without its last line, if that says that no drive keeps the change. Only what changes something may say it, and nothing
    does once `stor format` or `stor upgrade` made an inventory here."""
    if re.match(r"\s*stor (format|upgrade)", cmd) and "free for what is written" in out:
        report.has_inventory = True
    lines = out.splitlines()
    if not lines or lines[-1] != UNSAVED:
        return out
    if getattr(report, "has_inventory", False) or not KEPT_BY_AN_INVENTORY.match(cmd):
        report.check(f"`{cmd}` does not say that it is kept nowhere", out, absent=(UNSAVED,))
    report.unsaved = getattr(report, "unsaved", 0) + 1
    return "\n".join(lines[:-1])


def ask(shell, report, cmd, name=None, *, expect=(), absent=(), exact=None, timeout=60.0):
    """Helper: sends `cmd`, logs output to `report`, and checks expect/absent/exact assertions."""
    out, took = shell.ask(cmd, timeout=timeout)
    header = f"\n{PROMPT}{cmd}    ({took * 1000:.0f} ms)"
    report.say(header + ("\n" + out if out else ""))
    out = without_unsaved(report, cmd, out)
    if name is not None or expect or absent or exact is not None:
        report.last_ok = report.check(name or cmd, out, expect=expect, absent=absent, exact=exact)
    else:
        report.last_ok = True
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


def _check_no_alias(protected, destinations):
    """Raises ShellError if any writable destination aliases any protected path."""
    for label, prot in protected:
        if not prot:
            continue
        for dst in destinations:
            if dst and _paths_alias(prot, dst):
                raise ShellError(f"refusing to alias {label} ({prot}) with destination {dst}")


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
    protected_paths=(),
):
    """Context manager that boots build/ratvisor-shell.efi in QEMU under `run_dir`.

    - Runs QEMU inside a unique temporary working directory under `run_dir` holding
      the ESP copies (`EFI/ratvisor/{vmlinuz,initrd,initrd-disk}` and `EFI/BOOT/BOOTX64.EFI`),
      OVMF `vars.fd`, `serial.sock`, `qemu.stderr`, `serial.log`, and any disposable disk.
    - If `disk` is provided, attaches a disposable QCOW2 overlay in the working directory backed
      by `disk` (or a disposable raw copy if `qemu-img` is absent), refusing block devices and
      never modifying or unlinking `disk`.
    - Else if `disk_mib` is positive, creates a fresh scratch NVMe volume disk inside the
      temporary working directory.
    - Preflights every writable destination (including `run_dir/serial.log`) against `disk` and
      `protected_paths` before copying or launching.
    - Installs SIGTERM/SIGHUP handlers (on the main thread) so `finally` always kills the QEMU
      process group, publishes `run_dir/serial.log` atomically when present, and removes the
      temporary working directory (including on setup or runtime failures).
    """
    run = os.path.realpath(run_dir)
    os.makedirs(run, exist_ok=True)

    efi_path = os.path.join(REPO, "build", "ratvisor-shell.efi")
    if not os.path.isfile(efi_path):
        raise ShellError(f"missing {efi_path}; run tools/build.sh first")

    guest_dir = os.path.join(REPO, "images", "shell")
    guest_sources = []
    for fname in ("vmlinuz", "initrd", "initrd-disk", *(["uefi"] if os.path.exists(os.path.join(guest_dir, "uefi")) else [])):
        src = os.path.join(guest_dir, fname)
        if not os.path.isfile(src):
            raise ShellError(f"missing {src}; run tools/fetch-guest.sh first")
        guest_sources.append((fname, src))

    disk_path = None
    if disk is not None:
        disk_path = os.path.realpath(disk)
        _assert_not_block_device(disk_path)
        if not os.path.isfile(disk_path):
            raise ShellError(f"disk image not found: {disk_path}")
    elif disk_mib < 0:
        raise ShellError(f"--disk-mib must be non-negative, got {disk_mib}")

    protected = [("supplied disk", disk_path)] if disk_path is not None else []
    for p in protected_paths:
        if p:
            protected.append(("protected path", p))

    run_serial_log = os.path.join(run, "serial.log")
    work = tempfile.mkdtemp(prefix="work-", dir=run)
    qemu = None
    shell = None
    stderr_fh = None
    try:
        esp_rv = os.path.join(work, "esp", "EFI", "ratvisor")
        esp_boot = os.path.join(work, "esp", "EFI", "BOOT", "BOOTX64.EFI")
        sock = os.path.join(work, "serial.sock")
        work_serial_log = os.path.join(work, "serial.log")
        stderr_path = os.path.join(work, "qemu.stderr")
        vars_path = os.path.join(work, "vars.fd")

        work_disk_path = None
        if disk_path is not None:
            work_disk_path = os.path.join(
                work, "overlay.qcow2" if shutil.which("qemu-img") else "disk-copy.raw"
            )
        elif disk_mib > 0:
            work_disk_path = os.path.join(work, "disk.raw")

        writable_destinations = [
            *(os.path.join(esp_rv, fname) for fname, _ in guest_sources),
            esp_boot,
            sock,
            work_serial_log,
            stderr_path,
            vars_path,
            work_disk_path,
            run_serial_log,
        ]
        _check_no_alias(protected, writable_destinations)

        os.makedirs(esp_rv, exist_ok=True)
        for fname, src in guest_sources:
            shutil.copyfile(src, os.path.join(esp_rv, fname))

        drive_args = []
        if disk_path is not None:
            if shutil.which("qemu-img"):
                res = subprocess.run(
                    ["qemu-img", "create", "-q", "-f", "qcow2", "-b", disk_path, "-F", "raw", work_disk_path],
                    capture_output=True,
                    text=True,
                )
                if res.returncode != 0:
                    detail = (res.stderr or res.stdout).strip() or f"exit {res.returncode}"
                    raise ShellError(f"qemu-img overlay setup failed: {detail}")
                drive_args = [
                    "-drive", f"if=none,id=vms,file={work_disk_path},format=qcow2",
                    "-device", "nvme,drive=vms,serial=scratch",
                ]
            else:
                shutil.copyfile(disk_path, work_disk_path)
                drive_args = [
                    "-drive", f"if=none,id=vms,file={work_disk_path},format=raw",
                    "-device", "nvme,drive=vms,serial=scratch",
                ]
        elif disk_mib > 0:
            _assert_not_block_device(work_disk_path)
            res = subprocess.run(
                [sys.executable, os.path.join(HERE, "volumes.py"), "make", work_disk_path, str(disk_mib)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                detail = (res.stderr or res.stdout).strip() or f"exit {res.returncode}"
                raise ShellError(f"scratch disk creation failed: {detail}")
            drive_args = [
                "-drive", f"if=none,id=vms,file={work_disk_path},format=raw",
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

        stderr_fh = open(stderr_path, "wb")
        with _termination_signal_handlers():
            qemu = subprocess.Popen(
                [
                    os.path.join(HERE, "run-qemu.sh"),
                    work,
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
        if stderr_fh is not None:
            stderr_fh.close()
        work_serial_log = os.path.join(work, "serial.log")
        if os.path.isfile(work_serial_log):
            try:
                _check_no_alias(protected, [run_serial_log])
                _atomic_copy(work_serial_log, run_serial_log)
            except (ShellError, OSError):
                pass
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------
# Scenarios (named and structured so #6 command grouping and #7 completion
# can rewrite or extend individual sections cleanly).
# ---------------------------------------------------------------------------


HELP_TOP = (
    "help [GROUP]                      lists the commands, or one group: vm, stor, net, system",
)
HELP_VM = (
    "vm list                           show definitions, placement, disk and port",
    "vm create NAME MIB VCPUS          a new one, with this memory and these processors, and a root drive",
    "vm create NAME MIB VCPUS DISKMIB  the same with a root drive of this size, or 0 for none",
    "vm delete VM                      removes one that is stopped",
    "vm start VM                       starts one, which runs from then on by itself",
    "vm console VM                     shows its console; Ctrl-] or F12 comes back here",
    "vm stop VM                        power cut, also end a quiet blocked save",
    "vm clone VM NEW                   fork with memory if running, else copy disk",
    "vm clone VM NEW cold              copy settings and disk, leave stopped",
    "vm suspend VM [IMAGE]             seal and save, default image is VM name",
    "vm resume [VM]                    consume suspension and continue in place",
    "vm restore IMAGE NEW [ROOT]       run a branch and keep the saved point",
    "vm job                            show current phase, owner and progress",
    "vm cancel                         request cancellation before commit",
)
HELP_STOR = (
    "stor list                         the volumes, and the room for them",
    "stor create NAME MIB              a new one, all zeros, that takes room as it is written",
    "stor clone VOL NEW                a new one with the same content, at once",
    "stor delete VOL                   removes one that is no machine's disk",
    "stor info VOL                     its size, and whose disk it is",
    "stor read VOL SECTOR              shows 512 bytes of it",
    "stor write VOL SECTOR TEXT        writes the text there, and zeros up to 512 bytes",
    "stor attach VOL VM                is the disk of that stopped machine from now on",
    "stor detach VM                    the machine has no volume any more; the volume stays",
    "stor format                       makes the partition ready, if its start is all zeros",
    "stor format anyway                the same whatever is there: ALL VOLUMES ARE LOST",
    "stor upgrade                      enable inventory and images on v1",
    "stor images                       show saved and interrupted images",
    "stor image IMAGE                  show size, disk, port and CPU needs",
    "stor discard IMAGE                permanently remove a saved image",
    "stor recover                      finish an interrupted change or cleanup",
)
HELP_NET = (
    "net status                        the network card, and how it does",
    "net list                          the forwarded ports, and the address outside",
    "net forward PORT VM VMPORT        send outside TCP and UDP to one VM",
    "net unforward PORT                remove a forward and related flows",
    "net switches                      list switches, VLANs and gateways",
    "net ports                         show VM, link, MAC, VLANs, IP and drops",
    "net switch SW                     create a switch",
    "net unswitch SW                   delete an unused switch",
    "net plug VM SW [VID]              set an untagged access port, default 1",
    "net trunk VM SW VIDS              set a tagged layer-2 allowlist",
    "net unplug VM                     disconnect and forget membership",
    "net private VM                    use the default private NAT network",
    "net gateway SW VID CIDR MODE      set IPv4 services on an access VLAN",
    "net ungateway SW VID              remove IPv4 services",
    "net uplink SW access VID          bridge one VLAN untagged to the NIC",
    "net uplink SW trunk VIDS          bridge listed VLANs with 802.1Q tags",
    "net unuplink                      remove bridge and return NIC to NAT",
)
HELP_SYSTEM = (
    "system usb                        what is plugged in",
    "system boot                       stops them all, and boots the disk, as one guest",
    "system reboot                     resets the machine",
    "system report                     processors, memory, machines, storage, USB and network",
)
HELP_ALL = HELP_TOP + HELP_VM + HELP_STOR + HELP_NET + HELP_SYSTEM


def scenario_help(shell, report):
    """Covers `help`, `help GROUP`, and bare `GROUP` (identical group-specific help, no side effects)."""
    report.say("\n== help, help GROUP, and bare GROUP ==")
    out = ask(
        shell,
        report,
        "help",
        "help lists every grouped command line",
        expect=HELP_ALL,
        absent=("unknown command",),
    )
    report.expect(
        "help output has exact expected line set",
        tuple(out.splitlines()) == HELP_ALL,
        f"got {len(out.splitlines())} lines",
    )
    for group, expected_lines in (
        ("vm", HELP_VM),
        ("stor", HELP_STOR),
        ("net", HELP_NET),
        ("system", HELP_SYSTEM),
    ):
        bare = ask(
            shell,
            report,
            group,
            f"bare `{group}` prints exact group help",
            expect=expected_lines,
            absent=("unknown command", "ratvisor drives the network card"),
        )
        via_help = ask(
            shell,
            report,
            f"help {group}",
            f"`help {group}` prints exact group help",
            expect=expected_lines,
            absent=("unknown command",),
        )
        report.expect(
            f"bare `{group}` and `help {group}` produce identical output",
            bare == via_help and tuple(bare.splitlines()) == expected_lines,
            f"bare={len(bare.splitlines())} lines, help={len(via_help.splitlines())} lines",
        )


def scenario_net(shell, report, *, expect_nic=True):
    """Covers `net status`, `net list`, `net forward`, and `net unforward`."""
    report.say("\n== net (status, list, forward, unforward) ==")
    if expect_nic:
        ask(
            shell,
            report,
            "net status",
            "net status reports driven network card",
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
            "net status",
            "net status reports no network card",
            expect=("the machines have no network",),
            absent=("unknown command",),
        )
    ask(
        shell,
        report,
        "net list",
        "net list reports outside address status with no forwarded ports",
        absent=("unknown command", "leads to vm "),
    )
    ask(
        shell,
        report,
        "vm create netvm 512 1 0",
        "create diskless vm 0 netvm for port forwarding test",
        exact="created vm 0 netvm, which has no disk: it runs from memory",
    )
    if not report.last_ok:
        report.say("  [abort] skipping net forward checks because vm 0 setup failed")
        return
    ask(
        shell,
        report,
        "net forward 2200 netvm 22",
        "net forward adds port 2200 -> vm netvm port 22",
        expect=("port 2200 leads to vm netvm port 22",),
        absent=("unknown command", "no: a port"),
    )
    ask(
        shell,
        report,
        "net list",
        "net list shows forwarded port 2200",
        expect=("port 2200 leads to vm netvm port 22",),
    )
    ask(
        shell,
        report,
        "net unforward 2200",
        "net unforward removes port 2200",
        absent=("port 2200 leads to vm netvm port 22", "unknown command", "no: a port"),
    )
    ask(
        shell,
        report,
        "vm delete netvm",
        "delete vm netvm after net forward test",
        exact="deleted",
    )


def scenario_system(shell, report):
    """Covers `system usb` (and leaves `system boot`/`system reboot` non-destructive)."""
    report.say("\n== system (usb) ==")
    ask(
        shell,
        report,
        "system usb",
        "system usb reports USB controller ownership",
        expect=("USB",),
        absent=("unknown command",),
    )


def scenario_vm_lifecycle(shell, report):
    """Covers `vm list`, `vm create`, `vm start`, `vm console`/exit (Ctrl-]), `vm stop`, `vm delete`."""
    report.say("\n== vm lifecycle (list, create, start, console/exit, stop, delete) ==")
    ask(
        shell,
        report,
        "vm list",
        "vm list initially shows no virtual machines",
        expect=("there are no virtual machines",),
        absent=("vm 0",),
    )
    ask(
        shell,
        report,
        "vm create web 512 1 0",
        "vm create web 512 1 0 makes diskless vm 0 web",
        exact="created vm 0 web, which has no disk: it runs from memory",
    )
    if not report.last_ok:
        report.say("  [abort] skipping vm lifecycle steps because vm 0 creation failed")
        return
    ask(
        shell,
        report,
        "vm list",
        "vm list shows stopped vm 0 web",
        expect=("vm 0 web: stopped, 512 MiB, 1 vcpus, memory at MiB ",),
        absent=("there are no virtual machines", "running"),
    )
    ask(
        shell,
        report,
        "vm start web",
        "vm start launches vm web",
        exact="started vm web: vm console web shows its console",
    )
    if not report.last_ok:
        report.say("  [abort] skipping console/stop steps because vm web start failed")
        ask(shell, report, "vm delete web", "cleanup stopped vm web", exact="deleted")
        return
    ask(
        shell,
        report,
        "vm list",
        "vm list shows running vm 0 web",
        expect=("vm 0 web: running, 512 MiB, 1 vcpus, memory at MiB ",),
        absent=("vm 0 web: stopped",),
    )

    # Attach to console by name, wait for Ubuntu guest login prompt, then exit via Ctrl-].
    start_t = time.monotonic()
    shell.console_attach("web")
    console_out = shell.until(r"login: ", timeout=90.0)
    took_ms = (time.monotonic() - start_t) * 1000
    report.say(f"\n{PROMPT}vm console web    ({took_ms:.0f} ms to guest login)")
    tail_lines = [l for l in clean_output(console_out).splitlines() if l][-6:]
    report.say("\n".join(tail_lines))
    report.check(
        "vm console web shows booted Ubuntu guest login",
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
        "vm list",
        "after Ctrl-] console exit, shell prompt works and vm web is still running",
        expect=("vm 0 web: running, 512 MiB, 1 vcpus",),
        absent=("vm 0 web: stopped",),
    )

    # Without `cold` a clone of a machine that runs is to have its memory. That needs an inventory, which is not there, and nothing else is made.
    ask(
        shell,
        report,
        "vm clone web copy",
        "vm clone refuses a running source without cold",
        expect=("not cloned: forking one that runs needs an inventory",),
        absent=("created vm", "cloned volume"),
    )
    ask(
        shell,
        report,
        "vm list",
        "the refused clone made no machine, and web runs on",
        expect=("vm 0 web: running, 512 MiB, 1 vcpus",),
        absent=("copy", "vm 1"),
    )
    ask(
        shell,
        report,
        "vm clone web copy cold",
        "with cold it makes a stopped machine, also of one without a disk",
        exact="created vm 1 copy",
        absent=("cloned volume",),
    )
    ask(
        shell,
        report,
        "vm list",
        "the clone is stopped and has no volume, and web runs on",
        expect=("vm 0 web: running, 512 MiB, 1 vcpus", "vm 1 copy: stopped, 512 MiB, 1 vcpus"),
        absent=("volume",),
    )
    ask(shell, report, "vm delete copy", "vm delete removes the clone", expect=("deleted",))
    for cmd in ("vm job", "vm cancel"):
        ask(shell, report, cmd, f"`{cmd}` with no job says so", exact="no job")
    ask(
        shell,
        report,
        "vm stop web",
        "vm stop halts running vm web",
        exact="stopped",
    )
    ask(
        shell,
        report,
        "vm list",
        "vm list shows vm 0 web stopped after stop",
        expect=("vm 0 web: stopped, 512 MiB, 1 vcpus",),
        absent=("vm 0 web: running",),
    )
    ask(
        shell,
        report,
        "vm delete web",
        "vm delete removes stopped vm web",
        exact="deleted",
    )
    ask(
        shell,
        report,
        "vm list",
        "vm list shows no virtual machines after delete",
        expect=("there are no virtual machines",),
        absent=("vm 0",),
    )


def scenario_volumes(shell, report):
    """Covers `stor` format, create, list, info, read, write, clone, attach, detach, delete, and #9/#10 root provisioning."""
    report.say("\n== stor (format, create, info, read, write, clone, attach, detach, list, delete) ==")
    ask(
        shell,
        report,
        "stor format",
        "stor format initializes scratch NVMe area",
        expect=("free for what is written to volumes:", "chunks of"),
        absent=("no:", "failed"),
    )
    if not report.last_ok:
        report.say("  [abort] skipping stor scenario because stor format failed")
        return
    ask(
        shell,
        report,
        "stor list",
        "stor list initially has no volumes",
        expect=("there are no volumes", "free for what is written to volumes:"),
        absent=("volume 0",),
    )
    ask(
        shell,
        report,
        "stor create data 64",
        "stor create makes volume 0 data",
        exact="created volume 0 data",
    )
    if not report.last_ok:
        report.say("  [abort] skipping stor scenario because volume 0 creation failed")
        return
    ask(
        shell,
        report,
        "stor info data",
        "stor info reports volume 0 data size",
        exact="volume 0 data: 64 MiB",
    )
    ask(
        shell,
        report,
        "stor list",
        "stor list shows volume 0 data",
        expect=("volume 0 data: 64 MiB",),
        absent=("there are no volumes",),
    )
    ask(
        shell,
        report,
        "stor read data 5",
        "fresh volume sector reads as all zeros",
        exact="the sector is all zeros",
    )
    ask(
        shell,
        report,
        "stor write data 5 hello from shell demo",
        "stor write writes text to sector 5",
        exact="written",
    )
    ask(
        shell,
        report,
        "stor read data 5",
        "stor read returns written text",
        expect=("hello from shell", "demo"),
        absent=("the sector is all zeros",),
    )
    ask(
        shell,
        report,
        "stor clone data copy",
        "stor clone creates volume 1 copy from data",
        exact="cloned volume 1 copy",
    )
    if not report.last_ok:
        report.say("  [abort] skipping clone checks because stor clone failed")
        ask(shell, report, "stor delete data", "cleanup volume data", exact="deleted")
        return
    ask(
        shell,
        report,
        "stor read copy 5",
        "cloned volume copy inherits source sector 5",
        expect=("hello from shell", "demo"),
        absent=("the sector is all zeros",),
    )
    ask(
        shell,
        report,
        "stor write copy 5 written on clone",
        "stor write updates clone sector 5",
        exact="written",
    )
    ask(
        shell,
        report,
        "stor read copy 5",
        "clone sector 5 has new content",
        expect=("written on clone",),
        absent=("hello from shell",),
    )
    ask(
        shell,
        report,
        "stor read data 5",
        "source volume data is untouched by clone write",
        expect=("hello from shell",),
        absent=("written on clone",),
    )

    # Attach/detach volume data on a stopped VM, plus #9/#10 automatic and explicit named root provisioning.
    ask(
        shell,
        report,
        "vm create app 512 1 0",
        "vm create app 512 1 0 makes diskless vm 0 app for stor attach/detach",
        exact="created vm 0 app, which has no disk: it runs from memory",
    )
    if not report.last_ok:
        report.say("  [abort] skipping attach/detach checks because vm app creation failed")
        return
    ask(
        shell,
        report,
        "stor attach data app",
        "stor attach attaches volume data to vm app",
        exact="attached",
    )
    ask(
        shell,
        report,
        "stor info data",
        "stor info shows owner by machine name",
        exact="volume 0 data: 64 MiB, the disk of vm app",
    )
    ask(
        shell,
        report,
        "stor list",
        "stor list shows volume 0 data attached to vm app and volume 1 copy unattached",
        expect=("volume 0 data: 64 MiB, the disk of vm app", "volume 1 copy: 64 MiB"),
        absent=("volume 1 copy: 64 MiB, the disk of",),
    )
    ask(
        shell,
        report,
        "stor delete data",
        "stor delete refuses attached volume data",
        exact="not deleted: there is no such volume, or it is a machine's disk",
    )
    ask(
        shell,
        report,
        "stor detach app",
        "stor detach detaches volume from vm app",
        exact="detached",
    )
    ask(
        shell,
        report,
        "stor list",
        "stor list shows volume data detached",
        expect=("volume 0 data: 64 MiB", "volume 1 copy: 64 MiB"),
        absent=("the disk of vm app",),
    )
    ask(shell, report, "vm delete app", "vm delete removes vm app after detach", exact="deleted")

    # #9/#10 provisioning semantics: omitted DISKMIB = automatic 8192 MiB named root drive; explicit DISKMIB = sized named root drive;
    # vm delete retains volume with prose "volume N NAME was its disk, and stays, with what is on it".
    ask(
        shell,
        report,
        "vm create auto-root 512 1",
        "vm create with omitted DISKMIB provisions 8192 MiB root drive named auto-root",
        exact="created vm 0 auto-root with volume 2 auto-root as its root drive, MiB: 8192\nits first start puts Ubuntu there",
    )
    ask(
        shell,
        report,
        "vm create sized-root 512 1 1024",
        "vm create with explicit DISKMIB provisions 1024 MiB root drive named sized-root",
        exact="created vm 1 sized-root with volume 3 sized-root as its root drive, MiB: 1024\nits first start puts Ubuntu there",
    )
    ask(
        shell,
        report,
        "vm delete sized-root",
        "vm delete retains attached volume with operational prose naming the volume and its number",
        exact="deleted\nvolume 3 sized-root was its disk, and stays, with what is on it",
    )
    ask(
        shell,
        report,
        "vm delete auto-root",
        "vm delete retains automatic root volume",
        exact="deleted\nvolume 2 auto-root was its disk, and stays, with what is on it",
    )
    ask(shell, report, "stor delete sized-root", "stor delete removes volume sized-root", exact="deleted")
    ask(shell, report, "stor delete auto-root", "stor delete removes volume auto-root", exact="deleted")
    ask(shell, report, "stor delete copy", "stor delete removes volume copy", exact="deleted")
    ask(shell, report, "stor delete data", "stor delete removes volume data", exact="deleted")
    ask(
        shell,
        report,
        "stor list",
        "stor list empty after cleanup",
        expect=("there are no volumes",),
        absent=("volume 0", "volume 1", "volume 2", "volume 3"),
    )


def _ensure_volumes_formatted(shell):
    """Formats the scratch volume partition if not yet formatted (lets vm_clone run standalone)."""
    out, _ = shell.ask("stor list", timeout=30.0)
    if "no volume area: stor format makes one" in out:
        shell.ask("stor format", timeout=60.0)


def scenario_vm_clone(shell, report):
    """Covers `vm clone VM NEW` with an attached volume."""
    report.say("\n== vm clone ==")
    _ensure_volumes_formatted(shell)
    ask(shell, report, "stor create clone-src 64", "create volume 0 clone-src for vm clone", exact="created volume 0 clone-src")
    if not report.last_ok:
        report.say("  [abort] skipping vm clone steps because volume 0 creation failed (will not overwrite existing volume)")
        return
    ask(
        shell,
        report,
        "stor write clone-src 3 vm clone payload",
        "seed volume clone-src sector 3",
        exact="written",
    )
    ask(
        shell,
        report,
        "vm create base 512 1 0",
        "create vm 0 base for clone",
        exact="created vm 0 base, which has no disk: it runs from memory",
    )
    if not report.last_ok:
        report.say("  [abort] skipping vm clone steps because vm base creation failed")
        ask(shell, report, "stor delete clone-src", "cleanup volume clone-src", exact="deleted")
        return
    ask(shell, report, "stor attach clone-src base", "attach volume clone-src to vm base", exact="attached")
    if not report.last_ok:
        report.say("  [abort] skipping vm clone steps because stor attach failed")
        ask(shell, report, "vm delete base", "cleanup vm base", exact="deleted")
        ask(shell, report, "stor delete clone-src", "cleanup volume clone-src", exact="deleted")
        return
    ask(
        shell,
        report,
        "vm clone base replica",
        "vm clone base replica creates vm 1 replica with cloned volume 1 replica",
        exact="job 1 has begun: vm job shows it\ncreated vm 1 replica with volume 1 replica",
    )
    cloned_ok = report.last_ok
    if cloned_ok:
        ask(
            shell,
            report,
            "vm list",
            "vm list shows both vm 0 base and cloned vm 1 replica",
            expect=("vm 0 base: stopped, 512 MiB, 1 vcpus", "vm 1 replica: stopped, 512 MiB, 1 vcpus"),
        )
        ask(
            shell,
            report,
            "stor list",
            "stor list shows vm base and vm replica with separate named volumes",
            expect=("volume 0 clone-src: 64 MiB, the disk of vm base", "volume 1 replica: 64 MiB, the disk of vm replica"),
        )
        ask(
            shell,
            report,
            "stor read replica 3",
            "cloned vm's volume replica carries clone-src's payload",
            expect=("vm clone payload",),
            absent=("the sector is all zeros",),
        )
        ask(shell, report, "stor detach replica", "detach volume from vm replica", exact="detached")
    ask(shell, report, "stor detach base", "detach volume from vm base", exact="detached")
    if cloned_ok:
        ask(shell, report, "vm delete replica", "delete cloned vm replica", exact="deleted")
    ask(shell, report, "vm delete base", "delete source vm base", exact="deleted")
    if cloned_ok:
        ask(shell, report, "stor delete replica", "delete cloned volume replica", exact="deleted")
    ask(shell, report, "stor delete clone-src", "delete source volume clone-src", exact="deleted")


def _prepare_storage(shell, report, expect_disk, label):
    """Prepare the volumes partition when a disk is expected.

    Returns:
      - False when `expect_disk` is False (explicitly diskless `--no-disk` run);
      - True when storage is ready to use;
      - None when a disk was requested/attached but storage could not be prepared
        (records a failed check so callers abort instead of silently skipping).
    """
    if not expect_disk:
        return False
    stor_probe, _ = shell.ask("stor list", timeout=30.0)
    if "no volume area: stor format makes one" in stor_probe:
        fmt_out, _ = shell.ask("stor format", timeout=60.0)
        stor_probe, _ = shell.ask("stor list", timeout=30.0)
        if "free for what is written to volumes:" not in stor_probe:
            report.expect(
                f"storage partition ready for {label}",
                False,
                f"stor format refused or failed: {fmt_out.strip()!r}",
            )
            return None
    if (
        "no NVMe drive or USB disk" in stor_probe
        or "no volume area: stor format makes one" in stor_probe
        or "the drive failed" in stor_probe
        or "free for what is written to volumes:" not in stor_probe
    ):
        report.expect(
            f"storage partition ready for {label}",
            False,
            f"unexpected stor list output: {stor_probe.strip()!r}",
        )
        return None
    return True


def scenario_names(shell, report, expect_disk=True):
    """Covers machine and volume names by name and number, 15-byte root-collision recovery, and every Item 9/15 refusal."""
    report.say("\n== names (by name and number, 15-byte root collision, refusals, sentinel checks) ==")
    has_stor = _prepare_storage(shell, report, expect_disk, "names scenario")
    if has_stor is None:
        report.say("  [abort] skipping names scenario because storage setup failed")
        return

    # Create named machine (and named volume when a volume disk is attached); separate namespaces allow same name.
    ask(
        shell,
        report,
        "vm create web 512 1 0",
        "create diskless vm 0 web",
        exact="created vm 0 web, which has no disk: it runs from memory",
    )
    if not report.last_ok:
        report.say("  [abort] skipping names scenario because vm 0 web creation failed")
        return

    vol_web_ok = False
    attached_web = False
    if has_stor:
        ask(
            shell,
            report,
            "stor create web 64",
            "separate namespaces: create volume 0 web while vm 0 web exists",
            exact="created volume 0 web",
        )
        if not report.last_ok:
            report.say("  [abort] skipping names scenario because volume 0 web creation failed")
            ask(shell, report, "vm delete web", "cleanup vm web after failed volume setup", exact="deleted")
            return
        vol_web_ok = True
        ask(
            shell,
            report,
            "stor write web 1 named payload",
            "write to volume web by name",
            exact="written",
        )
        ask(
            shell,
            report,
            "stor read 0 1",
            "read same volume by number 0",
            expect=("named payload",),
        )
        ask(
            shell,
            report,
            "stor attach 0 web",
            "attach volume by number 0 to vm by name web",
            exact="attached",
        )
        attached_web = report.last_ok
        ask(
            shell,
            report,
            "stor info 0",
            "stor info by number reports name and owner by name",
            exact="volume 0 web: 64 MiB, the disk of vm web",
        )
    ask(
        shell,
        report,
        "net forward 2210 web 22",
        "net forward by vm name web",
        expect=("port 2210 leads to vm web port 22",),
    )
    fwd_2210_ok = report.last_ok
    ask(
        shell,
        report,
        "net forward 2211 0 80",
        "net forward by vm number 0 prints vm name web",
        expect=("port 2211 leads to vm web port 80",),
    )
    fwd_2211_ok = report.last_ok

    # Start by number, console by number, stop by name; then start by name, stop by number.
    ask(
        shell,
        report,
        "vm start 0",
        "vm start by number 0 prints name web",
        exact="started vm web: vm console web shows its console",
    )
    if report.last_ok:
        shell.console_attach(0)
        console_out = shell.until(r"login: ", timeout=90.0)
        report.check("vm console by number 0 attaches to web", console_out, expect=("login:",))
        shell.console_detach(timeout=20.0)
        ask(shell, report, "vm stop web", "vm stop by name web", exact="stopped")
    ask(
        shell,
        report,
        "vm start web",
        "vm start by name web",
        exact="started vm web: vm console web shows its console",
    )
    if report.last_ok:
        ask(shell, report, "vm stop 0", "vm stop by number 0", exact="stopped")

    if has_stor and attached_web:
        # Clone by number -> new name, verify source keeps name and clone gets NEW; delete by name frees name.
        ask(
            shell,
            report,
            "vm clone 0 web2",
            "vm clone by number 0 to new name web2",
            expect=("has begun: vm job shows it\ncreated vm 1 web2 with volume 1 web2",),
        )
        cloned_web2 = report.last_ok
        if cloned_web2:
            ask(
                shell,
                report,
                "vm list",
                "source keeps name web and clone is named web2",
                expect=("vm 0 web: stopped", "vm 1 web2: stopped"),
            )
            ask(
                shell,
                report,
                "vm delete web2",
                "delete vm web2 by name frees machine name web2 and retains volume 1 web2",
                exact="deleted\nvolume 1 web2 was its disk, and stays, with what is on it",
            )
            ask(
                shell,
                report,
                "vm create web2 512 1 0",
                "recreate diskless machine reusing freed name web2",
                exact="created vm 1 web2, which has no disk: it runs from memory",
            )
            if report.last_ok:
                ask(shell, report, "vm delete 1", "delete vm web2 by number 1", exact="deleted")
            ask(shell, report, "stor delete web2", "delete retained volume web2 by name", exact="deleted")

        # 15-byte name root-volume collision: refuse before making anything and print full untruncated 3-line hint.
        long15 = "abcdefghijklmno"
        ask(
            shell,
            report,
            f"stor create {long15} 64",
            "create 15-byte volume abcdefghijklmno",
            exact=f"created volume 1 {long15}",
        )
        if report.last_ok:
            ask(
                shell,
                report,
                f"vm create {long15} 512 1 64",
                "vm create refuses colliding 15-byte root volume with untruncated 3-line recovery hint",
                exact=(
                    f"not created: a volume named {long15} already exists\n"
                    f"try: vm create {long15} 512 1 0\n"
                    f"then: stor attach {long15} {long15}"
                ),
            )
            ask(
                shell,
                report,
                f"vm create {long15} 512 1 0",
                "recovery step 1 creates 15-byte diskless machine",
                exact=f"created vm 1 {long15}, which has no disk: it runs from memory",
            )
            if report.last_ok:
                ask(
                    shell,
                    report,
                    f"stor attach {long15} {long15}",
                    "recovery step 2 attaches existing 15-byte volume",
                    exact="attached",
                )
                if report.last_ok:
                    ask(shell, report, f"stor detach {long15}", "detach 15-byte machine", exact="detached")
                ask(shell, report, f"vm delete {long15}", "delete 15-byte machine", exact="deleted")
            ask(shell, report, f"stor delete {long15}", "delete 15-byte volume", exact="deleted")

    # Item 9 & Item 15 refusals (each distinct, leaving sentinel vm 0 web, volume 0 web, and forwards 2210/2211 untouched).
    # 1. Malformed names (uppercase, 16 bytes, leading hyphen, underscore).
    for bad in ("Web", "abcdefghijklmnop", "-bad", "bad_name"):
        ask(
            shell,
            report,
            f"vm create {bad} 512 1 0",
            f"vm create refuses malformed name `{bad}`",
            exact="not a valid name: 1 to 15 lowercase letters, digits or hyphens, starting with a letter",
        )
        ask(
            shell,
            report,
            f"vm start {bad}",
            f"vm start refuses malformed target `{bad}`",
            exact="not a valid name: 1 to 15 lowercase letters, digits or hyphens, starting with a letter",
        )
        if has_stor:
            ask(
                shell,
                report,
                f"stor create {bad} 64",
                f"stor create refuses malformed name `{bad}`",
                exact="not a valid name: 1 to 15 lowercase letters, digits or hyphens, starting with a letter",
            )
            ask(
                shell,
                report,
                f"stor info {bad}",
                f"stor info refuses malformed volume target `{bad}`",
                exact="not a valid name: 1 to 15 lowercase letters, digits or hyphens, starting with a letter",
            )

    # 2. Number where a new name is required.
    num_new_cases = [
        ("vm create 0 512 1 0", "vm create refuses number as NAME"),
        ("vm clone web 9", "vm clone refuses number as NEW"),
    ]
    if has_stor:
        num_new_cases.extend([
            ("stor create 0 64", "stor create refuses number as NAME"),
            ("stor clone web 1", "stor clone refuses number as NEW"),
        ])
    for cmd, desc in num_new_cases:
        ask(
            shell,
            report,
            cmd,
            desc,
            exact="a name must begin with a lowercase letter, not a number",
        )

    # 3. Name already taken (machine or volume).
    ask(
        shell,
        report,
        "vm create web 512 1 0",
        "vm create refuses duplicate machine name web",
        exact="not created: a virtual machine with that name already exists",
    )
    if has_stor:
        ask(
            shell,
            report,
            "vm clone web web",
            "vm clone refuses duplicate machine name web",
            exact="not cloned: a virtual machine with that name already exists",
        )
        ask(
            shell,
            report,
            "stor create web 64",
            "stor create refuses duplicate volume name web",
            exact="not created: a volume with that name already exists",
        )
        ask(
            shell,
            report,
            "stor clone web web",
            "stor clone refuses duplicate volume name web",
            exact="not cloned: a volume with that name already exists",
        )
        ask(
            shell,
            report,
            "stor create taken-vol 64",
            "setup volume taken-vol for vm clone volume-name collision",
            exact="created volume 1 taken-vol",
        )
        if report.last_ok:
            ask(
                shell,
                report,
                "vm clone web taken-vol",
                "vm clone refuses when destination volume name is already taken",
                exact="not cloned: a volume with that name already exists",
            )
            ask(shell, report, "stor delete taken-vol", "cleanup volume taken-vol", exact="deleted")

    # 4. No machine / no volume with that name or number.
    for cmd in ("vm start ghost", "vm stop ghost", "vm delete ghost", "vm console ghost", "net forward 2299 ghost 22", "stor detach ghost"):
        ask(
            shell,
            report,
            cmd,
            f"`{cmd}` refuses nonexistent machine name",
            exact="there is no virtual machine with that name",
        )
    if has_stor:
        for cmd in ("stor info missing", "stor delete missing", "stor read missing 0", "stor clone missing copy"):
            ask(
                shell,
                report,
                cmd,
                f"`{cmd}` refuses nonexistent volume name",
                exact="there is no volume with that name",
            )
        ask(
            shell,
            report,
            "stor info 99",
            "stor info 99 refuses nonexistent volume number",
            exact="there is no volume with that number",
        )
        ask(
            shell,
            report,
            "stor info 200",
            "stor info 200 refuses out-of-range volume number",
            exact="there is no volume with that number",
        )

    # Sentinel state checks: all refusals left vm 0 web, volume 0 web (if created), and forwards 2210/2211 intact.
    ask(
        shell,
        report,
        "vm list",
        "post-names-refusal vm list shows only vm 0 web stopped",
        expect=("vm 0 web: stopped, 512 MiB, 1 vcpus",),
        absent=("vm 1", "vm 0 web: running"),
    )
    if vol_web_ok:
        ask(
            shell,
            report,
            "stor list",
            "post-names-refusal stor list shows only volume 0 web attached to vm web",
            expect=("volume 0 web: 64 MiB, the disk of vm web",),
            absent=("volume 1", "taken-vol"),
        )
    ask(
        shell,
        report,
        "net list",
        "post-names-refusal net list shows only ports 2210 and 2211 to vm web",
        expect=("port 2210 leads to vm web port 22", "port 2211 leads to vm web port 80"),
        absent=("port 2299",),
    )

    # Cleanup only fixtures created by this scenario.
    if fwd_2211_ok:
        ask(shell, report, "net unforward 2211", "cleanup port 2211", absent=("port 2211",))
    if fwd_2210_ok:
        ask(shell, report, "net unforward 2210", "cleanup port 2210", absent=("port 2210",))
    if attached_web:
        ask(shell, report, "stor detach web", "cleanup detach vm web", exact="detached")
    ask(shell, report, "vm delete web", "cleanup delete vm web", exact="deleted")
    if vol_web_ok:
        ask(shell, report, "stor delete web", "cleanup delete volume web", exact="deleted")


def scenario_line_editing(shell, report):
    """Covers raw keystrokes without newline: backspace (0x08), Ctrl-U (0x15), Ctrl-C (0x03), Tab (0x09), Up arrow."""
    report.say("\n== raw keys and line editing (backspace, Ctrl-U, Ctrl-C, Tab, Up) ==")

    # Backspace (0x08): type "vm lisx", backspace, "t", then Enter -> runs `vm list`.
    shell.send_keys(b"vm lisx")
    shell.send_key(KEY_BS)
    shell.send_keys(b"t")
    executed, out, took = shell.enter()
    report.say(f"\n{PROMPT}<raw: vm lisx + BS + t + CR> -> {executed!r}    ({took * 1000:.0f} ms)\n{out}")
    report.expect("raw backspace produced exact command 'vm list'", executed == "vm list", f"got {executed!r}")
    report.check(
        "raw backspace edits line to `vm list`",
        out,
        expect=("there are no virtual machines",),
        absent=("unknown command",),
    )

    # Ctrl-U (0x15): type garbage, clear with Ctrl-U, then type `vm list` and Enter.
    shell.send_keys(b"garbage_u")
    cleared_before = shell.read_and_clear_line()
    shell.send_keys(b"vm list")
    executed, out, took = shell.enter()
    report.say(
        f"\n{PROMPT}<raw: garbage_u + Ctrl-U + vm list + CR> (cleared {cleared_before!r}) -> "
        f"{executed!r}    ({took * 1000:.0f} ms)\n{out}"
    )
    report.expect(
        "read_and_clear_line captured pre-Ctrl-U buffer",
        cleared_before == "garbage_u",
        f"got {cleared_before!r}",
    )
    report.check(
        "Ctrl-U clears line so subsequent `vm list` runs cleanly",
        out,
        expect=("there are no virtual machines",),
        absent=("unknown command",),
    )

    # Ctrl-C (0x03): type garbage, clear with Ctrl-C, then type `vm list` and Enter.
    shell.send_keys(b"garbage_c")
    shell.send_key(KEY_CTRL_C)
    shell.send_keys(b"vm list")
    executed, out, took = shell.enter()
    report.say(f"\n{PROMPT}<raw: garbage_c + Ctrl-C + vm list + CR> -> {executed!r}    ({took * 1000:.0f} ms)\n{out}")
    report.check(
        "Ctrl-C clears line so subsequent `vm list` runs cleanly",
        out,
        expect=("there are no virtual machines",),
        absent=("unknown command",),
    )

    # Multi-byte ANSI escape keystroke (Up arrow = ESC [ A): recalls previous `vm list` command.
    shell.send_key(KEY_UP)
    recalled = shell.read_and_clear_line()
    report.say(f"\n{PROMPT}<raw: UP + Ctrl-U> -> recalled {recalled!r}")
    report.expect("Up arrow recalls previous command 'vm list'", recalled == "vm list", f"got {recalled!r}")

    # Raw Tab (0x09) without newline: completes `vm li` to `vm list `.
    shell.send_keys(b"vm li")
    shell.send_key(KEY_TAB)
    tab_line = shell.read_and_clear_line()
    report.say(f"\n{PROMPT}<raw: vm li + TAB + Ctrl-U> -> line was {tab_line!r}")
    report.expect("raw Tab (0x09) completes 'vm li' to 'vm list '", tab_line == "vm list ", f"got {tab_line!r}")


def _extract_tab_listing(before, *, expected_prefix=""):
    """Validates and extracts the exact listing rows printed by `complete` before the prompt redraw.

    `expected_prefix` is the exact prompt text already pending in the serial buffer when a
    consecutive Tab follows an earlier Tab without an intervening `read_and_clear_line()`.
    For an ordinary Tab (after `send_keys()` or empty line), `expected_prefix` is `""`.

    Returns `(rows, ok)`:
    - If nothing was printed after `expected_prefix` (`rest == ""`), returns `([], True)`.
      Any stray byte (such as bell 0x07, ANSI escape, or unsolicited CRLF) returns `ok=False`.
    - Otherwise `rest` must be strictly framed as `\\r\\n<row1>\\r\\n...\\r\\n` with at least one
      non-empty row, every row printable ASCII (`0x20..=0x7E`), no stray CR/LF/ESC/BEL, and
      length <= 78 bytes.
    """
    if not before.startswith(expected_prefix):
        return [before], False
    rest = before[len(expected_prefix):]
    if rest == "":
        return [], True
    if not (rest.startswith("\r\n") and rest.endswith("\r\n") and len(rest) > 4):
        return [rest], False
    body = rest[2:-2]
    rows = body.split("\r\n")
    ok = bool(rows)
    for row in rows:
        if not row or len(row) > 78:
            ok = False
        if any(ord(ch) < 32 or ord(ch) > 126 for ch in row):
            ok = False
    return rows, ok


def _extract_net_forwards(text: str) -> tuple[list[str], bool]:
    """Extracts forwarding rows from `net list`, ignoring dynamic outside IPv4/IPv6 address lines.
    Requires a valid outside-address header line so malformed output is not masked."""
    lines = [ln for ln in text.splitlines() if ln != ""]
    if not lines:
        return [], False
    head = lines[0]
    if head != "there is no address outside yet" and not re.match(
        r"^the address outside is \d+\.\d+\.\d+\.\d+$", head
    ):
        return lines, False
    idx = 1
    if idx < len(lines) and re.match(
        r"^and by IPv6, for this network only, [0-9a-f:]+$", lines[idx]
    ):
        idx += 1
    return lines[idx:], True


def scenario_completion(shell, report, expect_disk=True):
    """Covers shell Tab completion (ratvisor#7): groups, help groups, subcommand verbs,
    `stor format anyway`, present VM names, room bounds, listing wrap, Enter after Tab,
    and state preservation across all Tab-only interactions."""
    report.say("\n== tab completion (groups, verbs, anyway, VM names, room bounds, Enter, state kept) ==")

    def check_tab(typed, expected_line, expected_rows, label):
        if typed:
            shell.send_keys(typed.encode("latin-1"))
        before = shell.send_key(KEY_TAB)
        actual_line = shell.read_and_clear_line()
        rows, crlf_ok = _extract_tab_listing(before)
        report.say(
            f"\n{PROMPT}<raw: {typed!r} + TAB + Ctrl-U> -> line={actual_line!r}, listed={rows!r}"
        )
        ok_rows = rows == expected_rows and crlf_ok and all(len(r) <= 78 for r in rows)
        report.expect(
            f"tab: {label}",
            actual_line == expected_line and ok_rows,
            f"line={actual_line!r} (expected {expected_line!r}), rows={rows!r} (expected {expected_rows!r}), crlf_ok={crlf_ok}",
        )

    # Record pre-Tab state so we can prove Tab-only cases change no shell state.
    pre_vms, _ = shell.ask("vm list")
    pre_net, _ = shell.ask("net list")
    pre_net_fwds, pre_net_ok = _extract_net_forwards(pre_net)
    pre_stor = None
    if expect_disk:
        pre_stor, _ = shell.ask("stor list")

    # Command groups, help groups, subcommand verbs, `anyway`, negative/unchanged cases.
    check_tab("h", "help ", [], "'h' completes to 'help '")
    check_tab("help", "help ", [], "exact 'help' appends trailing space")
    check_tab("  h", "  help ", [], "leading blanks + 'h' completes to '  help '")
    check_tab("s", "s", ["stor  system"], "'s' lists 'stor  system' without changing line")
    check_tab("sy", "system ", [], "'sy' completes to 'system '")
    check_tab("", "", ["help  vm  stor  net  system"], "empty line lists all 5 groups")
    check_tab(
        "vm ",
        "vm ",
        ["list  create  delete  start  console  stop  clone  suspend  resume  restore", "job  cancel"],
        "'vm ' lists all 12 vm verbs in table order, on two rows",
    )
    check_tab("vm s", "vm s", ["start  stop  suspend"], "'vm s' lists 'start  stop  suspend'")
    check_tab("vm su", "vm suspend ", [], "'vm su' completes to 'vm suspend '")
    check_tab("vm res", "vm res", ["resume  restore"], "'vm res' lists 'resume  restore'")
    check_tab("vm j", "vm job ", [], "'vm j' completes to 'vm job '")
    check_tab("vm ca", "vm cancel ", [], "'vm ca' completes to 'vm cancel '")
    check_tab("vm st", "vm st", ["start  stop"], "'vm st' lists 'start  stop'")
    check_tab("vm li", "vm list ", [], "'vm li' completes to 'vm list '")
    check_tab("stor d", "stor d", ["delete  detach  discard"], "'stor d' lists 'delete  detach  discard'")
    check_tab("stor de", "stor de", ["delete  detach"], "'stor de' lists 'delete  detach'")
    check_tab(
        "stor ",
        "stor ",
        [
            "list  create  clone  delete  info  read  write  attach  detach  format",
            "upgrade  images  image  discard  recover",
        ],
        "'stor ' lists all 15 stor verbs in table order, on two rows",
    )
    check_tab("stor im", "stor image", [], "'stor im' extends to 'stor image', which 'images' begins with too")
    check_tab("stor image", "stor image", ["images  image"], "'stor image' lists both")
    check_tab(
        "net ",
        "net ",
        [
            "status  list  forward  unforward  switches  ports  switch  unswitch  plug",
            "trunk  unplug  private  gateway  ungateway  uplink  unuplink",
        ],
        "'net ' lists all 16 net verbs in table order, on two rows",
    )
    check_tab("net sw", "net switch", [], "'net sw' extends to 'net switch', which 'switches' begins with too")
    check_tab("net unp", "net unplug ", [], "'net unp' completes to 'net unplug '")
    check_tab("vm clone web copy c", "vm clone web copy cold ", [], "'vm clone web copy c' completes to 'cold '")
    check_tab("net uplink lan ", "net uplink lan ", ["access  trunk"], "'net uplink lan ' lists its two modes")
    check_tab("net uplink lan t", "net uplink lan trunk ", [], "'net uplink lan t' completes to 'trunk '")
    check_tab(
        "net gateway lan 10 10.40.10.1/24 ",
        "net gateway lan 10 10.40.10.1/24 ",
        ["local  nat  route  both"],
        "'net gateway SW VID CIDR ' lists its four modes",
    )
    check_tab("vm cancel ", "vm cancel ", [], "'vm cancel' takes nothing, so nothing is offered")
    check_tab("help ", "help ", ["vm  stor  net  system"], "'help ' lists the 4 non-help groups")
    check_tab("help n", "help net ", [], "'help n' completes to 'help net '")
    check_tab("help h", "help h", [], "'help h' has no match (help not offered after help)")
    check_tab("xyz", "xyz", [], "'xyz' has no match and stays unchanged")
    check_tab("stor format a", "stor format anyway ", [], "'stor format a' completes to 'stor format anyway '")
    check_tab("stor write data 0 he", "stor write data 0 he", [], "free text arg is not completed")
    check_tab(
        "system ",
        "system ",
        ["usb  boot  reboot  report"],
        "'system ' lists all 4 system verbs including 'report'",
    )
    check_tab("system rep", "system report ", [], "'system rep' completes to 'system report '")

    # Room boundary:
    # 89 blanks + 'syst' (93 bytes) -> 89 blanks + 'system ' (96 bytes, trailing space fits);
    # 90 blanks + 'syst' (94 bytes) -> 90 blanks + 'system' (96 bytes, no space);
    # 91 blanks + 'syst' (95 bytes) -> unchanged (95 bytes).
    check_tab(" " * 89 + "syst", " " * 89 + "system ", [], "89 blanks + 'syst' fits at 96 bytes with trailing space")
    check_tab(" " * 90 + "syst", " " * 90 + "system", [], "90 blanks + 'syst' fits at 96 bytes with no space")
    check_tab(" " * 91 + "syst", " " * 91 + "syst", [], "91 blanks + 'syst' does not fit and stays unchanged")

    # Verify Tab-only cases changed no VM, storage, or forwarding state.
    post_vms, _ = shell.ask("vm list")
    post_net, _ = shell.ask("net list")
    post_net_fwds, post_net_ok = _extract_net_forwards(post_net)
    report.expect("tab: vm list unchanged after static Tab-only cases", post_vms == pre_vms, f"before={pre_vms!r} after={post_vms!r}")
    report.expect(
        "tab: net list unchanged after static Tab-only cases",
        pre_net_ok and post_net_ok and post_net_fwds == pre_net_fwds,
        f"before={pre_net!r} (fwds={pre_net_fwds!r}, ok={pre_net_ok}) after={post_net!r} (fwds={post_net_fwds!r}, ok={post_net_ok})",
    )
    if expect_disk:
        post_stor, _ = shell.ask("stor list")
        report.expect("tab: stor list unchanged after static Tab-only cases", post_stor == pre_stor, f"before={pre_stor!r} after={post_stor!r}")

    # Machine-name completion with VMs `web`, `web2`, `db`.
    created_vms = []
    try:
        for vm_name in ("web", "web2", "db"):
            ask(
                shell,
                report,
                f"vm create {vm_name} 256 1 0",
                f"tab: setup vm {vm_name}",
                expect=(f" {vm_name}, which has no disk: it runs from memory",),
                absent=("not created",),
            )
            if report.last_ok:
                created_vms.append(vm_name)

        if len(created_vms) == 3:
            pre_vm_state, _ = shell.ask("vm list")
            pre_net_state, _ = shell.ask("net list")
            pre_net_fwds_vm, pre_net_ok_vm = _extract_net_forwards(pre_net_state)
            pre_stor_state = shell.ask("stor list")[0] if expect_disk else None

            check_tab("vm start d", "vm start db ", [], "'vm start d' completes to 'vm start db '")
            check_tab("vm start 0", "vm start 0", [], "numeric VM slot is never completed")
            check_tab("vm start W", "vm start W", [], "VM completion is case-sensitive")
            check_tab("stor attach w", "stor attach w", [], "VOL arg 0 of stor attach is not completed even when VMs web/web2 exist")
            check_tab("stor attach data w", "stor attach data web", [], "'stor attach data w' extends to 'web'")
            check_tab("net forward 2200 d", "net forward 2200 db ", [], "'net forward 2200 d' completes to 'db '")
            for typed in ("vm suspend d", "vm resume d", "net plug d", "net trunk d", "net unplug d", "net private d"):
                check_tab(typed, typed + "b ", [], f"'{typed}' completes to 'db '")
            check_tab("vm restore d", "vm restore d", [], "an image's name is not a machine's: 'vm restore d' stays")

            # Two consecutive Tabs: `vm start w` + Tab -> `vm start web`, then Tab -> lists `web  web2`.
            shell.send_keys(b"vm start w")
            before1 = shell.send_key(KEY_TAB)
            rows1, crlf1 = _extract_tab_listing(before1, expected_prefix="")
            before2 = shell.send_key(KEY_TAB)
            rows2, crlf2 = _extract_tab_listing(before2, expected_prefix="vm start web")
            line2 = shell.read_and_clear_line()
            report.say(
                f"\n{PROMPT}<raw: 'vm start w' + TAB + TAB + Ctrl-U> -> line={line2!r}, "
                f"listed1={rows1!r}, listed2={rows2!r}"
            )
            report.expect(
                "tab: 'vm start w' + Tab extends to 'vm start web', second Tab lists 'web  web2'",
                line2 == "vm start web" and rows1 == [] and crlf1 and rows2 == ["web  web2"] and crlf2,
                f"line={line2!r}, rows1={rows1!r}, rows2={rows2!r}, crlf=({crlf1},{crlf2})",
            )

            # Wrapping check (> 78 bytes across 6 14-char VM names -> 2 rows, each <= 78 bytes).
            wrap_names = [f"wraptest00000{i}" for i in range(1, 7)]
            for wn in wrap_names:
                ask(
                    shell,
                    report,
                    f"vm create {wn} 256 1 0",
                    f"tab: setup wrap vm {wn}",
                    expect=(f" {wn}, which has no disk: it runs from memory",),
                    absent=("not created",),
                )
                if report.last_ok:
                    created_vms.append(wn)
            if all(wn in created_vms for wn in wrap_names):
                check_tab(
                    "vm start wraptest00000",
                    "vm start wraptest00000",
                    [
                        "wraptest000001  wraptest000002  wraptest000003  wraptest000004  wraptest000005",
                        "wraptest000006",
                    ],
                    "listing wraps at 78 bytes with two-space separator",
                )
                for wn in list(wrap_names):
                    ask(shell, report, f"vm delete {wn}", f"tab: delete wrap vm {wn}", exact="deleted")
                    if report.last_ok and wn in created_vms:
                        created_vms.remove(wn)

            # Verify VM/net/stor state identical before and after all VM Tab-only cases.
            post_vm_state, _ = shell.ask("vm list")
            post_net_state, _ = shell.ask("net list")
            post_net_fwds_vm, post_net_ok_vm = _extract_net_forwards(post_net_state)
            report.expect(
                "tab: vm list unchanged after VM-name Tab-only cases",
                post_vm_state == pre_vm_state,
                f"before={pre_vm_state!r} after={post_vm_state!r}",
            )
            report.expect(
                "tab: net list unchanged after VM-name Tab-only cases",
                pre_net_ok_vm and post_net_ok_vm and post_net_fwds_vm == pre_net_fwds_vm,
                f"before={pre_net_state!r} (fwds={pre_net_fwds_vm!r}, ok={pre_net_ok_vm}) after={post_net_state!r} (fwds={post_net_fwds_vm!r}, ok={post_net_ok_vm})",
            )
            if expect_disk:
                post_stor_state, _ = shell.ask("stor list")
                report.expect(
                    "tab: stor list unchanged after VM-name Tab-only cases",
                    post_stor_state == pre_stor_state,
                    f"before={pre_stor_state!r} after={post_stor_state!r}",
                )

            # Completed line followed by Enter runs the command cleanly.
            shell.send_keys(b"vm li")
            shell.send_key(KEY_TAB)
            executed, out, took = shell.enter()
            report.say(f"\n{PROMPT}<raw: 'vm li' + TAB + CR> -> {executed!r}    ({took * 1000:.0f} ms)\n{out}")
            report.check(
                "tab: completed 'vm list ' followed by Enter runs and lists live VMs",
                out,
                expect=("web:", "web2:", "db:"),
                absent=("unknown command",),
            )
    finally:
        for vm_name in list(created_vms):
            ask(shell, report, f"vm delete {vm_name}", f"tab: cleanup vm {vm_name}", exact="deleted")


def scenario_negative(shell, report, expect_disk=True):
    """Covers superseded flat spellings, unknown commands/groups/verbs, destructive wrong arity, invalid targets, garbage, and post-negative state preservation."""
    report.say("\n== negative cases (superseded flat spellings, unknown groups/verbs, destructive wrong arity, garbage) ==")

    has_stor = _prepare_storage(shell, report, expect_disk, "negative scenario")
    if has_stor is None:
        report.say("  [abort] skipping negative volume setup because storage setup failed")
        has_stor = False

    # Create live sentinel state (stopped vm 0, port forward 2201, and volume 0 if a volume area exists)
    # so destructive wrong-arity and rejected commands are proven not to mutate any state.
    ask(
        shell,
        report,
        "vm create sent 512 1 0",
        "setup sentinel vm 0 sent for negative tests",
        exact="created vm 0 sent, which has no disk: it runs from memory",
    )
    sentinel_vm = report.last_ok
    sentinel_fwd = False
    if sentinel_vm:
        ask(
            shell,
            report,
            "net forward 2201 sent 22",
            "setup sentinel port forward 2201 for negative tests",
            expect=("port 2201 leads to vm sent port 22",),
            absent=("no: a port", "there is no virtual machine"),
        )
        sentinel_fwd = report.last_ok

    sentinel_vol = False
    if has_stor:
        ask(shell, report, "stor create sentvol 64", "setup sentinel volume 0 sentvol for negative tests", exact="created volume 0 sentvol")
        sentinel_vol = report.last_ok

    # Superseded flat spellings must get the ordinary unknown-command diagnostic (no aliases/migration text).
    for old_cmd in ("list", "create 512 1", "start 0", "stop 0", "delete 0", "console 0", "clone 0", "volume", "volume list", "forward", "usb", "boot", "reboot"):
        ask(
            shell,
            report,
            old_cmd,
            f"superseded flat spelling `{old_cmd}` gets ordinary unknown-command diagnostic",
            exact="unknown command, or not its arguments: type help",
        )

    # Unknown group / uppercase / reserved verb / bad `help` args.
    ask(
        shell,
        report,
        "frobnicate",
        "unknown command is rejected",
        exact="unknown command, or not its arguments: type help",
    )
    ask(
        shell,
        report,
        "VM list",
        "uppercase group name is rejected",
        exact="unknown command, or not its arguments: type help",
    )
    ask(
        shell,
        report,
        "help bogus",
        "help with unknown group is rejected",
        exact="unknown command, or not its arguments: type help",
    )
    ask(
        shell,
        report,
        "help vm extra",
        "help with extra argument is rejected",
        exact="unknown command, or not its arguments: type help",
    )
    ask(
        shell,
        report,
        "report",
        "flat `report` is rejected as unknown command",
        exact="unknown command, or not its arguments: type help",
    )

    # Unknown verbs in known groups show that group's help with no side effects.
    for grp, help_lines in (("vm", HELP_VM), ("stor", HELP_STOR), ("net", HELP_NET), ("system", HELP_SYSTEM)):
        ask(
            shell,
            report,
            f"{grp} bogus",
            f"unknown verb `{grp} bogus` is rejected with `{grp}` group help",
            expect=("unknown command, or not its arguments:", *help_lines),
        )

    # Wrong arity on known verbs (including old pre-#10 arities and destructive commands against live sentinel state).
    ask(
        shell,
        report,
        "vm create",
        "vm create with 0 args shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_VM[1], HELP_VM[2]),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "vm create 512 1",
        "vm create without mandatory NAME (2 args) shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_VM[1], HELP_VM[2]),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "vm create bad 512 1 2 3",
        "vm create with 5 args shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_VM[1], HELP_VM[2]),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "vm clone 0",
        "vm clone without mandatory NEW (1 arg) shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_VM[7], HELP_VM[8]),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "vm list extra",
        "vm list with unexpected arg shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_VM[0]),
    )
    ask(
        shell,
        report,
        "vm start",
        "vm start with missing vm number shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_VM[4]),
        absent=("started vm",),
    )
    ask(
        shell,
        report,
        "vm start 0 extra",
        "destructive wrong-arity `vm start 0 extra` is rejected",
        expect=("unknown command, or not its arguments:", HELP_VM[4]),
        absent=("started vm",),
    )
    ask(
        shell,
        report,
        "vm stop 0 extra",
        "destructive wrong-arity `vm stop 0 extra` is rejected",
        expect=("unknown command, or not its arguments:", HELP_VM[6]),
        absent=("stopped",),
    )
    ask(
        shell,
        report,
        "vm delete 0 1",
        "destructive wrong-arity `vm delete 0 1` is rejected",
        expect=("unknown command, or not its arguments:", HELP_VM[3]),
        absent=("deleted",),
    )
    ask(
        shell,
        report,
        "stor create 0",
        "stor create with wrong arity shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_STOR[1]),
        absent=("created",),
    )
    ask(
        shell,
        report,
        "stor delete 0 extra",
        "destructive wrong-arity `stor delete 0 extra` is rejected",
        expect=("unknown command, or not its arguments:", HELP_STOR[3]),
        absent=("deleted",),
    )
    ask(
        shell,
        report,
        "stor format bogus",
        "stor format with non-anyway arg shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_STOR[9], HELP_STOR[10]),
        absent=("free for",),
    )
    ask(
        shell,
        report,
        "stor format anyway extra",
        "destructive wrong-arity `stor format anyway extra` is rejected",
        expect=("unknown command, or not its arguments:", HELP_STOR[9], HELP_STOR[10]),
        absent=("free for",),
    )
    ask(
        shell,
        report,
        "net status extra",
        "net status with extra arg shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_NET[0]),
    )
    ask(
        shell,
        report,
        "net forward 2200 0",
        "net forward with 2 args shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_NET[2]),
    )
    ask(
        shell,
        report,
        "net forward 2202 0 22 extra",
        "net forward with extra arg is rejected",
        expect=("unknown command, or not its arguments:", HELP_NET[2]),
        absent=("port 2202",),
    )
    ask(
        shell,
        report,
        "net unforward",
        "net unforward with 0 args shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_NET[3]),
    )
    ask(
        shell,
        report,
        "net unforward 2201 extra",
        "destructive wrong-arity `net unforward 2201 extra` is rejected",
        expect=("unknown command, or not its arguments:", HELP_NET[3]),
    )
    ask(
        shell,
        report,
        "system usb extra",
        "system usb with extra arg shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_SYSTEM[0]),
    )
    ask(
        shell,
        report,
        "system boot extra",
        "destructive wrong-arity `system boot extra` is rejected without leaving shell",
        expect=("unknown command, or not its arguments:", HELP_SYSTEM[1]),
        absent=("leaving the shell",),
    )
    ask(
        shell,
        report,
        "system reboot extra",
        "destructive wrong-arity `system reboot extra` is rejected without rebooting",
        expect=("unknown command, or not its arguments:", HELP_SYSTEM[2]),
    )
    ask(
        shell,
        report,
        "system report extra",
        "wrong-arity `system report extra` shows grouped usage",
        expect=("unknown command, or not its arguments:", HELP_SYSTEM[3]),
        absent=("processors:", "vm memory:"),
    )

    # The commands of 0.2.0: exact arity and words first, and then what they say where there is nothing for them to do. `vm-suspend.py` has what they do.
    for cmd, row in (
        ("vm clone 0 copy live", "vm clone VM NEW cold"),
        ("vm clone 0 copy cold now", "vm clone VM NEW cold"),
        ("vm suspend", "vm suspend VM [IMAGE]"),
        ("vm suspend 0 image extra", "vm suspend VM [IMAGE]"),
        ("vm resume 0 extra", "vm resume [VM]"),
        ("vm restore image", "vm restore IMAGE NEW [ROOT]"),
        ("vm restore image new root extra", "vm restore IMAGE NEW [ROOT]"),
        ("vm job extra", "vm job"),
        ("vm cancel now", "vm cancel"),
        ("stor upgrade now", "stor upgrade"),
        ("stor image", "stor image IMAGE"),
        ("stor discard", "stor discard IMAGE"),
        ("stor recover now", "stor recover"),
        ("net switches lan", "net switches"),
        ("net switch", "net switch SW"),
        ("net plug 0", "net plug VM SW [VID]"),
        ("net trunk 0 lan", "net trunk VM SW VIDS"),
        ("net gateway lan 10 10.40.10.1/24", "net gateway SW VID CIDR MODE"),
        ("net uplink lan access", "net uplink SW access VID"),
        ("net uplink lan bridge 10", "net uplink SW access VID"),
        ("net unuplink lan", "net unuplink"),
    ):
        ask(
            shell,
            report,
            cmd,
            f"wrong arity or word `{cmd}` shows its usage",
            expect=("unknown command, or not its arguments:", f"{row:<33} "),
            absent=("cannot do that yet", "not cloned"),
        )
    none = "there is no inventory that could have images: stor list says what there is"
    for cmd, answer in (
        ("vm suspend 0", "not suspended: VM not running" if sentinel_vm else "there is no virtual machine with that number"),
        ("vm suspend 0 image", "not suspended: VM not running" if sentinel_vm else "there is no virtual machine with that number"),
        ("vm resume", "no suspended machine"),
        ("vm resume 0", "not resumed: VM not suspended" if sentinel_vm else "there is no virtual machine with that number"),
        ("vm restore image copy", "no such image"),
        ("vm restore image copy root", "no such image"),
        ("stor discard image", "no such image"),
    ):
        ask(shell, report, cmd, f"`{cmd}` is refused, and says why", exact=answer if has_stor else none)
    ask(shell, report, "stor images", "no images at first", exact="no images" if has_stor else none)
    ask(shell, report, "stor image image", "no image of that name", exact="no such image" if has_stor else none)
    if sentinel_vm and sentinel_fwd:
        # What the switches' commands refuse, and that each change is what the lists say afterwards. The machine's forwarded port goes first and comes back.
        ask(shell, report, "net switches", "no switches at first", exact="there are no switches")
        ask(shell, report, "net plug sent lan", "no plug at a switch that is not there", exact="there is no such switch")
        ask(shell, report, "net unplug sent", "the cable of a machine with a forwarded port is taken out", exact="")
        ask(shell, report, "net list", "and nothing is forwarded to it any more", absent=("port 2201",))
        ask(shell, report, "net private sent", "it is at its own network again", exact="")
        for cmd, answer in (
            ("net switch lan", ""),
            ("net switch lan", "switch exists: there is a switch with this name"),
            ("net plug sent lan 4095", "invalid VLAN list: a VLAN is 1 to 4094, a trunk has 1 to 8 different ones"),
            ("net trunk sent lan 10,10", "invalid VLAN list: a VLAN is 1 to 4094, a trunk has 1 to 8 different ones"),
            ("net plug sent lan 10", ""),
            ("net forward 2203 sent 22", "no NAT on port: the machine has no way outside"),
            ("net gateway lan 10 10.40.10.2/24 both", "a gateway needs a private A.B.C.1/24"),
            ("net gateway lan 10 10.40.10.1/24 both", ""),
            ("net gateway lan 10 10.41.10.1/24 both", "the VLAN has a gateway already"),
            ("net trunk sent lan 10,20", "a trunk or uplink requires VLANs without a gateway"),
            ("net unswitch lan", "switch in use: unplug its machines, take its gateways and uplink away first"),
            ("net unuplink", "there is no uplink"),
        ):
            ask(shell, report, cmd, f"`{cmd}` answers {answer or 'nothing'!r}", exact=answer)
        ask(shell, report, "net switches", "the switch and its gateway are listed", exact="switch lan\n  VLAN 10: gateway 10.40.10.1/24 both")
        ask(shell, report, "net ports", "the port, its card and its address are listed", expect=("vm 0 sent: lan access 10", "  link up, card ", ", 10.40.10.", ", shut, dropped 0 from it, 0 to it"))
        ask(shell, report, "vm list", "vm list says where it is plugged in", expect=("vm 0 sent: stopped, 512 MiB, 1 vcpus", "  its port is lan access 10"))
        for cmd in ("net ungateway lan 10", "net trunk sent lan 10,20", "net unplug sent"):
            ask(shell, report, cmd, f"`{cmd}` is done", exact="")
        ask(shell, report, "net ports", "an unplugged machine has no link", expect=("vm 0 sent: unplugged", "  link down, card "))
        for cmd in ("net private sent", "net unswitch lan"):
            ask(shell, report, cmd, f"`{cmd}` is done", exact="")
        ask(shell, report, "net switches", "the switch is gone", exact="there are no switches")
        ask(shell, report, "net forward 2201 sent 22", "the forwarded port is back", expect=("port 2201 leads to vm sent port 22",))
    for cmd in ("vm job", "vm cancel"):
        ask(shell, report, cmd, f"`{cmd}` with no job says so", exact="no job")
    if expect_disk:
        ask(shell, report, "stor upgrade", "stor upgrade of an inventory is refused", exact="not done: the partition has an inventory already")
        ask(shell, report, "stor recover", "stor recover with nothing pending says so", exact="nothing to recover")
        ask(shell, report, "stor format anyway", "stor format anyway of an inventory is refused", exact="not done: the partition has an inventory")

    # Invalid values / nonexistent targets.
    ask(
        shell,
        report,
        "vm create tiny 100 1",
        "vm create with memory below 256 MiB is refused",
        expect=("not created: a virtual machine has 256 to 3072 MiB",),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "vm create badmem abc def",
        "vm create with non-numeric memory/vcpu args is refused",
        expect=("not created",),
        absent=("created vm",),
    )
    ask(
        shell,
        report,
        "vm start 99",
        "vm start on nonexistent vm number is refused",
        exact="there is no virtual machine with that number",
    )
    ask(
        shell,
        report,
        "vm stop 99",
        "vm stop on nonexistent vm number is refused",
        exact="there is no virtual machine with that number",
    )
    ask(
        shell,
        report,
        "vm console 99",
        "vm console on nonexistent vm number is refused",
        exact="there is no virtual machine with that number",
    )
    ask(
        shell,
        report,
        "vm delete 99",
        "vm delete on nonexistent vm number is refused",
        exact="there is no virtual machine with that number",
    )
    ask(
        shell,
        report,
        "vm clone 99 copy",
        "vm clone on nonexistent vm number is refused",
        exact="there is no virtual machine with that number",
    )
    ask(
        shell,
        report,
        "!@#$%^&*()",
        "punctuation garbage is rejected cleanly",
        exact="unknown command, or not its arguments: type help",
    )
    ask(
        shell,
        report,
        "   ",
        "whitespace-only line produces exact empty output",
        exact="",
    )
    ask(
        shell,
        report,
        "",
        "empty line produces exact empty output",
        exact="",
    )

    # Post-negative state verification: none of the rejected commands altered VMs, volumes, or port forwards.
    if sentinel_vm:
        ask(
            shell,
            report,
            "vm list",
            "post-negative vm list shows sentinel vm 0 sent untouched and stopped",
            expect=("vm 0 sent: stopped, 512 MiB, 1 vcpus",),
            absent=("vm 0 sent: running", "vm 1"),
        )
    if sentinel_vol:
        ask(
            shell,
            report,
            "stor list",
            "post-negative stor list shows sentinel volume 0 sentvol untouched",
            expect=("volume 0 sentvol: 64 MiB",),
            absent=("there are no volumes", "volume 1"),
        )
    if sentinel_fwd:
        ask(
            shell,
            report,
            "net list",
            "post-negative net list shows sentinel port 2201 untouched",
            expect=("port 2201 leads to vm sent port 22",),
            absent=("port 2202",),
        )
        ask(
            shell,
            report,
            "net unforward 2201",
            "cleanup sentinel port forward 2201",
            absent=("port 2201 leads to vm sent port 22", "no: a port"),
        )
    if sentinel_vm:
        ask(shell, report, "vm delete sent", "cleanup sentinel vm sent", exact="deleted")
    if sentinel_vol:
        ask(shell, report, "stor delete sentvol", "cleanup sentinel volume sentvol", exact="deleted")


def _parse_report(out):
    """Parses fixed-order `system report` output into header values and section line lists."""
    lines = out.splitlines()
    markers = (
        "processors: ",
        "vm memory: ",
        "machines: ",
        "volume area: ",
        "volume store: ",
        "volume attachments: ",
        "usb:",
        "network:",
        "switches:",
        "forwards:",
    )
    indices = {}
    pos = 0
    for marker in markers:
        found = None
        for idx in range(pos, len(lines)):
            if lines[idx] == marker or (marker.endswith(" ") and lines[idx].startswith(marker)):
                found = idx
                break
        if found is None:
            return None, f"missing section marker {marker!r}"
        indices[marker] = found
        pos = found + 1
    sections = {
        "lines": lines,
        "processors_line": lines[indices["processors: "]],
        "memory_line": lines[indices["vm memory: "]],
        "machines_line": lines[indices["machines: "]],
        "vm_list": lines[indices["machines: "] + 1 : indices["volume area: "]],
        "volume_area": lines[indices["volume area: "] : indices["volume store: "]],
        "volume_store": lines[indices["volume store: "] : indices["volume attachments: "]],
        "attachments_line": lines[indices["volume attachments: "]],
        "usb": lines[indices["usb:"] + 1 : indices["network:"]],
        "network": lines[indices["network:"] + 1 : indices["switches:"]],
        "switches": lines[indices["switches:"] + 1 : indices["forwards:"]],
        "forwards": lines[indices["forwards:"] + 1 :],
    }
    return sections, ""


def validate_raw_report(raw):
    """Validates raw serial `system report` output BEFORE any normalization or stripping.

    Returns a dict with booleans (`crlf_ok`, `ascii_ok`, `len_ok`) and diagnostics:
    - `crlf_ok`: non-empty, ends with `\\r\\n`, every line separated by exact `\\r\\n` with no
      stray `\\r` or `\\n` and no empty lines;
    - `ascii_ok`: every character in every raw line is printable ASCII (0x20..=0x7e), rejecting
      ANSI escape sequences and control/non-ASCII bytes;
    - `len_ok`: every raw line (including any trailing spaces) is <= 94 bytes before CRLF.
    """
    if not raw or not raw.endswith("\r\n"):
        return {
            "crlf_ok": False,
            "ascii_ok": False,
            "len_ok": False,
            "crlf_detail": f"missing trailing CRLF or empty raw report: {raw[-40:]!r}",
            "ascii_detail": "raw report failed CRLF framing",
            "len_detail": "raw report failed CRLF framing",
        }
    raw_lines = raw[:-2].split("\r\n")
    bad_crlf = [ln for ln in raw_lines if ("\r" in ln or "\n" in ln or len(ln) == 0)]
    crlf_ok = len(raw_lines) > 0 and not bad_crlf
    bad_ascii = [ln for ln in raw_lines if any(ord(ch) < 32 or ord(ch) >= 127 for ch in ln)]
    ascii_ok = len(raw_lines) > 0 and not bad_ascii
    too_long = [(len(ln.encode("latin-1")), ln) for ln in raw_lines if len(ln.encode("latin-1")) > 94]
    len_ok = len(raw_lines) > 0 and not too_long
    return {
        "crlf_ok": crlf_ok,
        "ascii_ok": ascii_ok,
        "len_ok": len_ok,
        "crlf_detail": f"non-CRLF or empty lines: {bad_crlf[:2]!r}",
        "ascii_detail": f"non-printable/ANSI lines: {bad_ascii[:2]!r}",
        "len_detail": f"overlong raw lines (>94 bytes): {too_long[:2]!r}",
    }


def _check_report_format(report, tag, out, *, raw):
    """Asserts raw CRLF, printable ASCII (no ANSI), <= 94 raw bytes/line, and fixed section order."""
    v = validate_raw_report(raw)
    report.expect(
        f"{tag}: raw report uses CRLF line endings",
        v["crlf_ok"],
        v["crlf_detail"],
    )
    report.expect(
        f"{tag}: raw report lines are plain printable ASCII (no ANSI)",
        v["ascii_ok"],
        v["ascii_detail"],
    )
    report.expect(
        f"{tag}: every raw report line is <= 94 bytes",
        v["len_ok"],
        v["len_detail"],
    )
    sections, err = _parse_report(out)
    report.expect(
        f"{tag}: report follows fixed section order",
        sections is not None,
        err,
    )
    return sections


def _norm_net_status(lines):
    """Normalizes live frame-counter lines in `net status` so cross-checks remain deterministic."""
    out = []
    for ln in lines:
        if ln.startswith("  frames that came: "):
            out.append("  frames that came: <live>")
        else:
            out.append(ln)
    return out


def _cross_check_report(shell, report, tag, sections, *, has_store):
    """Cross-checks `system report` sections against `vm list`, `stor list`, `system usb`, `net status`, `net switches`, and `net list`."""
    vm_out = ask(shell, report, "vm list", f"{tag}: cross-check vm list", absent=("unknown command",))
    report.expect(
        f"{tag}: report machine listing matches `vm list`",
        sections["vm_list"] == vm_out.splitlines(),
        f"report={sections['vm_list']!r} vs vm_list={vm_out.splitlines()!r}",
    )
    if has_store:
        stor_out = ask(shell, report, "stor list", f"{tag}: cross-check stor list", expect=("free for what is written to volumes:",))
        m_stor = re.search(r"free for what is written to volumes:\s+(\d+)\s+MiB,\s+(\d+)\s+chunks of\s+(\d+)", stor_out)
        chunk_line = sections["volume_store"][1] if len(sections["volume_store"]) > 1 else ""
        m_rpt = re.match(r"  chunks:\s+(\d+)\s+free of\s+(\d+)\s+\((\d+)\s+MiB free\)$", chunk_line)
        ok_store = (
            m_stor is not None
            and m_rpt is not None
            and int(m_stor.group(1)) == int(m_rpt.group(3))
            and int(m_stor.group(2)) == int(m_rpt.group(1))
            and int(m_stor.group(3)) == int(m_rpt.group(2))
            and int(m_rpt.group(3)) == int(m_rpt.group(1)) // 4
        )
        report.expect(
            f"{tag}: report volume store chunks and free MiB match `stor list`",
            ok_store,
            f"stor_list={m_stor.groups() if m_stor else None!r} vs report={chunk_line!r}",
        )
    usb_out = ask(shell, report, "system usb", f"{tag}: cross-check system usb", absent=("unknown command",))
    report.expect(
        f"{tag}: report USB section matches `system usb`",
        sections["usb"] == usb_out.splitlines(),
        f"report={sections['usb']!r} vs system_usb={usb_out.splitlines()!r}",
    )
    net_out = ask(shell, report, "net status", f"{tag}: cross-check net status", absent=("unknown command",))
    report.expect(
        f"{tag}: report network section matches `net status`",
        _norm_net_status(sections["network"]) == _norm_net_status(net_out.splitlines()),
        f"report={sections['network']!r} vs net_status={net_out.splitlines()!r}",
    )
    wired_out = ask(shell, report, "net switches", f"{tag}: cross-check net switches", absent=("unknown command",))
    report.expect(
        f"{tag}: report switches section matches `net switches`",
        sections["switches"] == wired_out.splitlines(),
        f"report={sections['switches']!r} vs net_switches={wired_out.splitlines()!r}",
    )
    fwd_out = ask(shell, report, "net list", f"{tag}: cross-check net list", absent=("unknown command",))
    report.expect(
        f"{tag}: report forwards section matches `net list`",
        sections["forwards"] == fwd_out.splitlines(),
        f"report={sections['forwards']!r} vs net_list={fwd_out.splitlines()!r}",
    )


def _check_initial_unavailable_store(report, out, sections):
    """If the initial report's store is not `ready`, assert no chunk allocation figures are leaked."""
    if sections is None or not sections["volume_store"]:
        return
    if sections["volume_store"][0] != "volume store: ready":
        report.expect(
            "initial: unavailable store shows no chunk allocation figures",
            len(sections["volume_store"]) == 1 and re.search(r"^\s*chunks:", out, re.M) is None,
            f"volume_store={sections['volume_store']!r}",
        )


def scenario_report(shell, report, *, expect_disk=True, expect_nic=True):
    """Covers `system report` across empty, stopped, running, named VM, named attached volume, and forward states."""
    report.say("\n== system report (empty, stopped, running, named VM, attached volume, forward, cross-checks) ==")

    # If a disk is attached and not yet loaded (e.g. standalone `--only report` on fresh scratch disk),
    # verify `system report` reports `not loaded` without showing chunk allocation figures before formatting.
    if expect_disk:
        pre_out = ask(
            shell,
            report,
            "system report",
            "initial system report succeeds",
            expect=("processors:", "vm memory:", "machines:", "volume area:", "volume store:", "volume attachments:"),
            absent=("unknown command",),
        )
        pre_sec = _check_report_format(report, "initial", pre_out, raw=shell.last_raw_output)
        _check_initial_unavailable_store(report, pre_out, pre_sec)

    has_store = _prepare_storage(shell, report, expect_disk, "report")
    if has_store is None:
        report.say("  [abort] skipping report scenario because storage setup failed")
        return

    # When a NIC is attached, wait briefly for DHCP to settle before taking the
    # cross-checked snapshot so `system report` and `net status`/`net list` see the same state.
    if expect_nic:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            probe, _ = shell.ask("net list", timeout=10.0)
            if "the address outside is " in probe:
                break
            time.sleep(0.1)

    # 1. Empty state (0 VMs, 0 attachments, 0 forwards).
    empty_out = ask(
        shell,
        report,
        "system report",
        "system report in empty state",
        expect=(
            "processors:",
            "machines: 0 present, 0 running, 0 stopped",
            "there are no virtual machines",
            "volume attachments: 0",
        ),
        absent=("unknown command",),
    )
    empty_sec = _check_report_format(report, "empty", empty_out, raw=shell.last_raw_output)
    if empty_sec is None:
        return
    m_cpu = re.match(r"processors: (\d+)$", empty_sec["processors_line"])
    m_mem = re.match(r"vm memory: (\d+) MiB total, (\d+) MiB allocated, (\d+) MiB free$", empty_sec["memory_line"])
    report.expect(
        "empty: processor count >= 1",
        m_cpu is not None and int(m_cpu.group(1)) >= 1,
        empty_sec["processors_line"],
    )
    pool_mib = int(m_mem.group(1)) if m_mem else 0
    report.expect(
        "empty: vm memory shows 0 allocated and full pool free",
        m_mem is not None and pool_mib > 0 and int(m_mem.group(2)) == 0 and int(m_mem.group(3)) == pool_mib,
        empty_sec["memory_line"],
    )
    if has_store:
        report.expect(
            "empty: volume area reports NVMe drive/namespace and partition geometry",
            len(empty_sec["volume_area"]) == 2
            and empty_sec["volume_area"][0].startswith("volume area: NVMe drive ")
            and " namespace " in empty_sec["volume_area"][0]
            and re.match(r"  start sector \d+, \d+ sectors$", empty_sec["volume_area"][1]) is not None,
            f"volume_area={empty_sec['volume_area']!r}",
        )
        report.expect(
            "empty: volume store is ready with chunk counts, and the inventory's generation, pending operation, job and images in this order",
            len(empty_sec["volume_store"]) == 6
            and empty_sec["volume_store"][0] == "volume store: ready"
            and re.match(r"  inventory: generation \d+$", empty_sec["volume_store"][2]) is not None
            and empty_sec["volume_store"][3:] == ["  pending: none", "  job: none", "  images: 0"],
            f"volume_store={empty_sec['volume_store']!r}",
        )
    else:
        report.expect(
            "empty (no disk): volume area and store are absent without chunk figures",
            empty_sec["volume_area"] == ["volume area: absent"]
            and empty_sec["volume_store"] == ["volume store: absent"],
            f"area={empty_sec['volume_area']!r}, store={empty_sec['volume_store']!r}",
        )
    if expect_nic:
        report.expect(
            "empty: network section shows active network card",
            any("network card" in ln for ln in empty_sec["network"]),
            f"network={empty_sec['network']!r}",
        )
    else:
        report.expect(
            "empty (no nic): network section reports no network",
            any("the machines have no network" in ln for ln in empty_sec["network"]),
            f"network={empty_sec['network']!r}",
        )
    _cross_check_report(shell, report, "empty", empty_sec, has_store=has_store)

    # 2. Stopped named VM (counts as allocated) + optional named attached volume.
    made_stop = False
    made_vol = False
    attached_vol = False
    made_run = False
    started_run = False
    made_fwd = False
    try:
        ask(
            shell,
            report,
            "vm create rptstop 512 1 0",
            "create stopped named vm rptstop (512 MiB)",
            exact="created vm 0 rptstop, which has no disk: it runs from memory",
        )
        made_stop = report.last_ok
        if not made_stop:
            report.say("  [abort] skipping populated report checks because vm rptstop creation failed")
            return

        if has_store:
            ask(
                shell,
                report,
                "stor create rptvol 64",
                "create named volume rptvol for report test",
                exact="created volume 0 rptvol",
            )
            made_vol = report.last_ok
            if made_vol:
                ask(shell, report, "stor attach rptvol rptstop", "attach rptvol to rptstop", exact="attached")
                attached_vol = report.last_ok

        # A machine that the drive's inventory keeps gets its memory at its first start; without one it has it at once.
        waiting = 0 if has_store else 512
        stopped_out = ask(
            shell,
            report,
            "system report",
            f"system report with one stopped VM counts {waiting} MiB as allocated",
            expect=(
                f"vm memory: {pool_mib} MiB total, {waiting} MiB allocated, {pool_mib - waiting} MiB free",
                "machines: 1 present, 0 running, 1 stopped",
                "vm 0 rptstop: stopped, 512 MiB, 1 vcpus",
                f"volume attachments: {1 if attached_vol else 0}",
            ),
            absent=("unknown command",),
        )
        _check_report_format(report, "stopped", stopped_out, raw=shell.last_raw_output)

        # 3. Add a running named VM + port forward, then verify full populated report and cross-checks.
        ask(
            shell,
            report,
            "vm create rptrun 512 1 0",
            "create named vm rptrun (512 MiB)",
            exact="created vm 1 rptrun, which has no disk: it runs from memory",
        )
        made_run = report.last_ok
        if made_run:
            ask(
                shell,
                report,
                "vm start rptrun",
                "start vm rptrun for populated report check",
                expect=("started vm rptrun: vm console rptrun shows its console",),
                absent=("not started",),
            )
            started_run = report.last_ok

        ask(
            shell,
            report,
            "net forward 2299 rptstop 22",
            "configure forward 2299 -> rptstop:22 for report check",
            expect=("port 2299 leads to vm rptstop port 22",),
            absent=("no: a port",),
        )
        made_fwd = report.last_ok

        if made_stop and made_run and started_run and made_fwd:
            pop_out = ask(
                shell,
                report,
                "system report",
                "system report with stopped VM, running VM, attached volume, and forward",
                expect=(
                    f"vm memory: {pool_mib} MiB total, {waiting + 512} MiB allocated, {pool_mib - waiting - 512} MiB free",
                    "machines: 2 present, 1 running, 1 stopped",
                    "vm 0 rptstop: stopped, 512 MiB, 1 vcpus",
                    "vm 1 rptrun: running, 512 MiB, 1 vcpus",
                    f"volume attachments: {1 if attached_vol else 0}",
                    "port 2299 leads to vm rptstop port 22",
                ),
                absent=("unknown command",),
            )
            pop_sec = _check_report_format(report, "populated", pop_out, raw=shell.last_raw_output)
            if pop_sec is not None:
                _cross_check_report(shell, report, "populated", pop_sec, has_store=has_store)
    finally:
        if made_fwd:
            ask(
                shell,
                report,
                "net unforward 2299",
                "cleanup report forward 2299",
                absent=("port 2299 leads to vm rptstop port 22", "no: a port"),
            )
        if started_run:
            ask(shell, report, "vm stop rptrun", "stop vm rptrun after report test", exact="stopped")
        if made_run:
            ask(shell, report, "vm delete rptrun", "delete vm rptrun after report test", exact="deleted")
        if attached_vol:
            ask(shell, report, "stor detach rptstop", "detach rptvol from rptstop", exact="detached")
        if made_stop:
            ask(shell, report, "vm delete rptstop", "delete vm rptstop after report test", exact="deleted")
        if made_vol:
            ask(shell, report, "stor delete rptvol", "delete volume rptvol after report test", exact="deleted")

    # 4. Verify report returns cleanly to empty counts after cleanup.
    cleanup_out = ask(
        shell,
        report,
        "system report",
        "system report returns to 0 machines, 0 allocated, 0 attachments after cleanup",
        expect=(
            f"vm memory: {pool_mib} MiB total, 0 MiB allocated, {pool_mib} MiB free",
            "machines: 0 present, 0 running, 0 stopped",
            "volume attachments: 0",
        ),
        absent=("rptstop", "rptrun", "port 2299"),
    )
    _check_report_format(report, "cleanup", cleanup_out, raw=shell.last_raw_output)


SCENARIOS = {
    "help": scenario_help,
    "net": scenario_net,
    "system": scenario_system,
    "vm_lifecycle": scenario_vm_lifecycle,
    "volumes": scenario_volumes,
    "vm_clone": scenario_vm_clone,
    "names": scenario_names,
    "report": scenario_report,
    "line_editing": scenario_line_editing,
    "completion": scenario_completion,
    "negative": scenario_negative,
}


def run_scenarios(
    run_dir,
    scenarios=None,
    *,
    transcript=None,
    update_observed=False,
    observed_path=DEFAULT_OBSERVED,
    disk=None,
    disk_mib=256,
    nic=True,
    smp=None,
    mem=None,
    qemu_timeout=300,
):
    """Boots ratvisor-shell in QEMU and runs the requested scenarios; returns exit code (0/1).

    Writes the run transcript to `transcript` (default: `RUN_DIR/shell-demo.txt`).
    When `update_observed` is True and all checks pass, atomically replaces
    `observed_path` (`tools/observed/shell-demo.txt`) after the run finishes.
    """
    run = os.path.realpath(run_dir)
    os.makedirs(run, exist_ok=True)
    transcript_path = transcript if transcript is not None else os.path.join(run, "shell-demo.txt")
    run_serial_log = os.path.join(run, "serial.log")
    overlaps_observed = _paths_alias(transcript_path, observed_path)
    if overlaps_observed and not update_observed:
        print(
            f"shell-demo.py: refusing to write directly to observed transcript {observed_path} "
            "when update_observed is disabled",
            file=sys.stderr,
        )
        return 2
    if observed_path and _paths_alias(observed_path, run_serial_log):
        print(
            f"shell-demo.py: refusing to alias observed transcript {observed_path} "
            f"with scratch file {run_serial_log}",
            file=sys.stderr,
        )
        return 2
    if disk is not None and (
        _paths_alias(disk, transcript_path)
        or _paths_alias(disk, run_serial_log)
        or (update_observed and _paths_alias(disk, observed_path))
    ):
        print(
            f"shell-demo.py: refusing to alias output destination with supplied disk {disk}",
            file=sys.stderr,
        )
        return 2
    fd, stage_path = tempfile.mkstemp(prefix="shell-demo-stage-", suffix=".txt", dir=run)
    os.close(fd)
    selected = list(SCENARIOS.keys()) if scenarios is None else list(scenarios)
    report = Report(stage_path)
    passed = False
    try:
        with launch_shell(
            run,
            disk=disk,
            disk_mib=disk_mib,
            nic=nic,
            smp=smp,
            mem=mem,
            qemu_timeout=qemu_timeout,
            protected_paths=(observed_path,) if observed_path else (),
        ) as (shell, greeting):
            report.say("== ratvisor-shell boot ==")
            report.say(greeting)
            report.check(
                "shell greeted and reached prompt",
                greeting,
                expect=("ratvisor shell:", "Type help for the commands."),
            )
            expect_disk = disk is not None or disk_mib > 0
            for name in selected:
                fn = SCENARIOS[name]
                if name == "net":
                    fn(shell, report, expect_nic=nic)
                elif name == "report":
                    fn(shell, report, expect_disk=expect_disk, expect_nic=nic)
                elif name in ("names", "completion", "negative"):
                    fn(shell, report, expect_disk=expect_disk)
                else:
                    fn(shell, report)
    except (ShellError, subprocess.CalledProcessError, OSError) as exc:
        report.expect(f"driver error: {exc}", False)
    finally:
        passed = report.summary()
        report.close()

    try:
        if not overlaps_observed:
            _atomic_copy(stage_path, transcript_path)
        if passed and update_observed and observed_path:
            _atomic_copy(stage_path, observed_path)
    finally:
        if os.path.exists(stage_path):
            os.remove(stage_path)
    return 0 if passed else 1


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="QEMU/KVM serial-shell regression driver for ratvisor-shell.efi."
    )
    parser.add_argument(
        "run_dir",
        nargs="?",
        help="Scratch directory for ESP, OVMF vars, serial socket/log, transcript, and scratch disk.",
    )
    parser.add_argument(
        "--transcript",
        default=None,
        help="Output transcript path (default: RUN_DIR/shell-demo.txt).",
    )
    obs_group = parser.add_mutually_exclusive_group()
    obs_group.add_argument(
        "--update-observed",
        action="store_true",
        default=None,
        help="Atomically copy the transcript to tools/observed/shell-demo.txt if all checks pass.",
    )
    obs_group.add_argument(
        "--no-update-observed",
        action="store_true",
        help="Never overwrite tools/observed/shell-demo.txt, even on a full passing run.",
    )
    disk_group = parser.add_mutually_exclusive_group()
    disk_group.add_argument(
        "--disk",
        help="Existing raw NVMe disk image (mounted via disposable qcow2 overlay in RUN_DIR; never modified, never a real block device).",
    )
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

    is_full_default_run = (
        args.only is None
        and not args.no_disk
        and not args.no_nic
        and args.disk is None
        and args.transcript is None
    )
    if args.no_update_observed:
        update_observed = False
    elif args.update_observed:
        update_observed = True
    else:
        update_observed = is_full_default_run

    rc = run_scenarios(
        args.run_dir,
        scenarios=selected,
        transcript=args.transcript,
        update_observed=update_observed,
        disk=args.disk,
        disk_mib=disk_mib,
        nic=not args.no_nic,
        qemu_timeout=args.timeout,
    )
    sys.exit(rc)


if __name__ == "__main__":
    main()
