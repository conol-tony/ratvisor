#!/usr/bin/env python3
"""Framebuffer regression test for ratvisor's shell screen.

Boots build/ratvisor-shell.efi under QEMU/KVM with a QMP socket, once for each case of `CASES`,
captures `screendump` images, and decodes every character cell with ratvisor's own 8x16 font
(from `crates/rv_screen/src/lib.rt`) and the geometry of `rv_screen::look`. It checks:

  1. The mode that the loader chose (`choose_mode` in boot/efi_stub.S). QEMU's firmware does not
     say what its panel is, so most cases start through tools/efi/panel.c, which publishes an EDID.
  2. That every row of `help` and of the usage lines, and each refusal of `stor create` and
     `stor clone`, is whole on one console row, with the prompt and the cursor below.
  3. That Ctrl-L brings back the same picture after the display's mode was lost, which QEMU's
     monitor does here through the display's registers. A panel that needs its link trained again
     is not something that QEMU has.
  4. That `system boot` leaves the screen in the firmware's own mode.
  5. The same with a damaged EDID, and with a firmware whose SetMode goes wrong (`TROUBLE`), for
     which panel.c stands in: the loader keeps or takes back the firmware's mode if the new one is
     refused or is not one that ratvisor can use; and if Ctrl-L does not bring back the mode as it
     was, nothing at all is drawn until another Ctrl-L does.

Usage:
    tools/test-screen.py [RUN_DIR] [--case NAME]... [--jobs N]

RUN_DIR has to be short (QEMU's sockets are in it: 107 bytes at most), and /tmp is used without it.
"""

import argparse
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.realpath(os.path.join(HERE, ".."))
SHELL_DEMO_PY = os.path.join(HERE, "shell-demo.py")
RV_SCREEN_RT = os.path.join(REPO, "crates", "rv_screen", "src", "lib.rt")

VGA = ["-vga", "std"]
VGA_800 = ["-global", "VGA.xres=800", "-global", "VGA.yres=600"]
VGA_4K = ["-global", "VGA.vgamem_mb=64"]            # room for modes up to 4096x2160

# name: processors, the panel's size (None: the firmware does not say) and which protocol has its
# EDID (0 the active one, 1 the discovered one, 2 the active one, damaged, 3 the discovered one, with
# a damaged active one), QEMU's options, the mode to be chosen, and whether
# to check the text as well. The firmware starts in 1280x800 unless the options say otherwise.
CASES = {
    # The mini PC: firmware in 800x600, a 4K panel. Glyphs are doubled there.
    "4k": (12, (3840, 2160), 0, VGA + VGA_4K + VGA_800, (3840, 2160), True),
    # No mode larger than the panel, although the firmware has some.
    "800x600": (12, (800, 600), 0, VGA, (800, 600), True),
    # The firmware's mode is the panel's already.
    "1280x800": (4, (1280, 800), 1, VGA, (1280, 800), True),
    # No EDID: at most 1920x1080, but never fewer pixels than the firmware's mode.
    "no-edid": (4, None, 0, VGA, (1920, 1080), True),
    "no-edid-large": (4, None, 0, VGA + ["-global", "VGA.xres=2560", "-global", "VGA.yres=1440"], (2560, 1440), False),
    # The panel's shape comes before size: 3840x2160 and 3200x2400 are there too.
    "shape": (4, (3840, 2400), 0, VGA + VGA_4K, (2560, 1600), False),
    # No mode has the panel's shape: the largest that fits.
    "no-shape": (4, (3440, 1440), 0, VGA, (2560, 1440), False),
    # The firmware's mode is wider than the 3840 that the shell fills, so it does not stay.
    "clamp": (4, None, 0, VGA + VGA_4K + ["-global", "VGA.xres=4096", "-global", "VGA.yres=2160"], (1920, 1080), False),
    # A damaged EDID is none, or the other protocol's is taken.
    "bad-edid": (4, (2560, 1440), 2, VGA, (1920, 1080), False),
    "bad-active": (4, (2560, 1440), 3, VGA, (2560, 1440), False),
    # The best mode is refused, or is not what the firmware said: its own mode stays.
    "refused": (4, (1920, 1080), 0, VGA, (1280, 800), False),
    "other-mode": (4, (1920, 1080), 0, VGA, (1280, 800), False),
    "short": (4, (1920, 1080), 0, VGA, (1280, 800), False),
    "narrow": (4, (1920, 1080), 0, VGA, (1280, 800), False),
    "wraps": (4, (1920, 1080), 0, VGA, (1280, 800), False),
    "small-info": (4, (1920, 1080), 0, VGA, (1280, 800), False),
    # The best mode is refused, and then the firmware's own as well, after which there may be no telling
    # what the mode is: only the serial port is left.
    "stuck": (4, (1920, 1080), 0, VGA, None, False),
    "gone": (4, (1920, 1080), 0, VGA, None, False),
    # Ctrl-L fails: the mode is refused, or the frame buffer is elsewhere afterwards.
    "renew-refused": (4, (1920, 1080), 0, VGA, (1920, 1080), False),
    "renew-moved": (4, (1920, 1080), 0, VGA, (1920, 1080), False),
    # The same where the loader kept the firmware's mode, so that Ctrl-L leaves the screen in another.
    "renew-kept": (4, (1280, 800), 0, VGA, (1280, 800), False),
}

# How the firmware's SetMode goes wrong in a case (`TROUBLE` in tools/efi/panel.c), and in which
# call: 0 for each that sets another mode than the firmware's own. The loader sets its mode with the
# first, if it does, and Ctrl-L sets another mode and then the right one.
TROUBLE = {
    "refused": ("REFUSED", 0),
    "other-mode": ("OTHER_MODE", 0),
    "short": ("SHORT", 0),
    "narrow": ("NARROW", 0),
    "wraps": ("WRAPS", 0),
    "small-info": ("SMALL_INFO", 0),
    "stuck": ("STUCK", 0),
    "gone": ("GONE", 0),
    "renew-refused": ("REFUSED", 3),
    "renew-moved": ("MOVED", 3),
    "renew-kept": ("REFUSED", 2),
}

# Colors from crates/rv_screen/src/lib.rt.
INK = (0xD8, 0xD8, 0xD8)
PAPER = (0x00, 0x00, 0x00)
TITLE_PAPER = (0x20, 0x4A, 0x78)


def load_shell_demo():
    spec = importlib.util.spec_from_file_location("shell_demo", SHELL_DEMO_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_rv_screen_font():
    """Extracts the 95-glyph 8x16 font table directly from `crates/rv_screen/src/lib.rt`."""
    src = open(RV_SCREEN_RT, "r", encoding="utf-8").read()
    m = re.search(r'let font = b"([^"]+)";', src)
    if not m:
        raise RuntimeError(f"could not find font table in {RV_SCREEN_RT}")
    raw = m.group(1)
    # Decode \xNN hex escapes into exact bytes.
    data = bytes(int(h, 16) for h in re.findall(r"\\x([0-9a-fA-F]{2})", raw))
    if len(data) != 95 * 16:
        raise RuntimeError(f"expected 1520 font bytes (95x16), got {len(data)}")
    # Map 16-byte glyph bitmap -> ASCII character (32..=126).
    by_bitmap = {}
    for idx in range(95):
        bitmap = data[idx * 16 : (idx + 1) * 16]
        by_bitmap[bitmap] = chr(32 + idx)
    return by_bitmap


def rv_screen_look(width, height, cpus):
    """Exact Python copy of `rv_screen::look` geometry."""
    double = height >= 1400
    dot = 2 if double else 1
    columns = min(width // (8 * dot), 240)
    rows = min(height // (16 * dot), 120)
    across = max(columns // 48, 1)
    capped_cpus = min(cpus, 512)
    cells = min((capped_cpus + across - 1) // across, rows // 3)
    top = cells + 3
    lines = rows - top - 1 if rows > top else 0
    return {
        "double": double,
        "dot": dot,
        "columns": columns,
        "rows": rows,
        "across": across,
        "cells": cells,
        "top": top,
        "lines": lines,
    }


def read_ppm(path):
    """Reads a binary PPM (P6) file into (width, height, rgb_bytes)."""
    with open(path, "rb") as f:
        magic = f.readline().strip()
        if magic != b"P6":
            raise RuntimeError(f"expected P6 PPM in {path}, got {magic!r}")
        tokens = []
        while len(tokens) < 3:
            line = f.readline()
            if not line:
                raise RuntimeError(f"truncated PPM header in {path}")
            line = line.split(b"#", 1)[0].strip()
            if line:
                tokens.extend(line.split())
        width, height, maxval = int(tokens[0]), int(tokens[1]), int(tokens[2])
        if maxval != 255:
            raise RuntimeError(f"unsupported PPM maxval {maxval}")
        pixels = f.read()
        expected = width * height * 3
        if len(pixels) != expected:
            raise RuntimeError(f"PPM pixel size mismatch: {len(pixels)} != {expected}")
        return width, height, pixels


def decode_screen(ppm_path, cpus, font_map):
    """Decodes a QMP screendump PPM into `(look, grid_rows, cursor_positions)`.

    Each entry in `grid_rows` is a string of length `look['columns']` (trailing spaces kept),
    with `?` for any cell whose bitmap does not match a glyph (cursor blocks decode as `' '`
    and their `(row, col)` coordinates are recorded in `cursor_positions`).
    """
    width, height, pixels = read_ppm(ppm_path)
    look = rv_screen_look(width, height, cpus)
    dot = look["dot"]
    stride = width * 3
    grid = []
    cursors = []

    for row in range(look["rows"]):
        paper = TITLE_PAPER if row == 0 else PAPER
        chars = []
        for col in range(look["columns"]):
            all_ink = True
            bitmap = bytearray(16)
            base_x = col * 8 * dot
            base_y = row * 16 * dot
            for y in range(16):
                row_bits = 0
                py = (base_y + y * dot) * stride
                for x in range(8):
                    off = py + (base_x + x * dot) * 3
                    rgb = (pixels[off], pixels[off + 1], pixels[off + 2])
                    if rgb != INK:
                        all_ink = False
                    if rgb != paper:
                        row_bits |= 1 << x
                bitmap[y] = row_bits
            if all_ink and row > 0:
                cursors.append((row, col))
                chars.append(" ")
            else:
                ch = font_map.get(bytes(bitmap))
                chars.append(ch if ch is not None else "\ufffd")
        grid.append("".join(chars))
    return width, height, look, grid, cursors


class QmpClient:
    """Minimal QMP client for `screendump`."""

    def __init__(self, sock_path, timeout=30.0):
        deadline = time.monotonic() + timeout
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        while True:
            try:
                self.sock.connect(sock_path)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        self.sock.settimeout(timeout)
        self.file = self.sock.makefile("r", encoding="utf-8")
        greeting = json.loads(self.file.readline())
        if "QMP" not in greeting:
            raise RuntimeError(f"unexpected QMP greeting: {greeting!r}")
        self.cmd("qmp_capabilities")

    def cmd(self, execute, **arguments):
        req = {"execute": execute}
        if arguments:
            req["arguments"] = arguments
        self.sock.sendall((json.dumps(req) + "\n").encode("utf-8"))
        while True:
            line = self.file.readline()
            if not line:
                raise RuntimeError("QMP socket closed unexpectedly")
            msg = json.loads(line)
            if "error" in msg:
                raise RuntimeError(f"QMP {execute} error: {msg['error']}")
            if "return" in msg:
                return msg["return"]

    def screendump(self, path):
        self.cmd("screendump", filename=path)

    def close(self):
        try:
            self.file.close()
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def _tail_nonempty(console_rows):
    """Returns stripped console rows up through the last non-empty row."""
    stripped = [r.rstrip(" ") for r in console_rows]
    while stripped and stripped[-1] == "":
        stripped.pop()
    return stripped


def _check_prompt_and_cursor(look, grid, cursors, label):
    """Verifies the prompt row shows `ratvisor>` with the block cursor right at column 10."""
    # Find the prompt row: at or after look['top'], below the last console line.
    prompt_rows = [
        r for r in range(look["top"], look["rows"])
        if grid[r].startswith("ratvisor> ") and grid[r].rstrip(" ") == "ratvisor>"
    ]
    if not prompt_rows:
        tail = "\n".join(f"  row {r:2d}: {grid[r].rstrip()!r}" for r in range(look["top"], look["rows"]))
        raise AssertionError(f"[{label}] prompt row `ratvisor>` not found in console area:\n{tail}")
    prow = prompt_rows[-1]
    if (prow, 10) not in cursors:
        raise AssertionError(
            f"[{label}] expected cursor block at row={prow} col=10, found cursors={cursors!r}"
        )
    return prow


def build_panel(out, size, kind, trouble):
    """Builds tools/efi/panel.c, which starts ratvisor-shell.efi with the EDID of such a panel."""
    shell = os.path.join(REPO, "build", "ratvisor-shell.efi")
    obj = out + ".o"
    subprocess.run(
        ["gcc", "-Os", "-Wall", "-Wextra", "-Werror", "-ffreestanding", "-fno-stack-protector", "-fpic",
         "-mno-red-zone", "-mgeneral-regs-only", "-fno-asynchronous-unwind-tables", "-fcf-protection=none",
         "-fno-ident", f"-DPANEL_W={size[0]}", f"-DPANEL_H={size[1]}", f"-DPANEL_KIND={kind}",
         f"-DTROUBLE={trouble[0]}", f"-DTROUBLE_AT={trouble[1]}",
         f'-DSHELL="{shell}"', "-c", os.path.join(HERE, "efi", "panel.c"), "-o", obj], check=True)
    subprocess.run(["objcopy", "-R", ".note.GNU-stack", "-R", ".note.gnu.property", obj], check=True)
    subprocess.run(["ld", "-m", "i386pep", "--subsystem", "10", "-e", "efi_main",
                    "--enable-reloc-section", "-o", out, obj], check=True)


def shell_log(run_dir):
    """The serial log of the run that is going on, in launch_shell's own working directory."""
    work = [d for d in os.listdir(run_dir) if d.startswith("work-")]
    return os.path.join(run_dir, max(work, key=lambda d: os.path.getmtime(os.path.join(run_dir, d))), "serial.log")


def check_boot(shell, check, run_dir):
    """`system boot`: the next program gets the firmware's own mode."""
    shell.send_keys(b"\x15")
    shell.io.sendall(b"system boot\r")
    tail = shell.until_raw(r"panel: afterwards \d+x\d+\r", timeout=30.0)
    tail = "".join(str(part) for part in tail)
    first = re.search(r"panel: the firmware's mode (\d+x\d+)", open(shell_log(run_dir), errors="replace").read())
    after = re.search(r"panel: afterwards (\d+x\d+)", tail)
    check(
        "`system boot` leaves the screen in the firmware's mode",
        first is not None and after is not None and first.group(1) == after.group(1),
        f"first {first and first.group(1)}, afterwards {after and after.group(1)}",
    )


def check_renewal(shell, qmp, capture, check, run_dir, before, recovers):
    """Ctrl-L where the firmware does not bring back the mode as it was (`TROUBLE`), and once more."""
    shell.io.sendall(b"\x0c")
    try:
        shell.until_raw(r"the firmware did not set the screen's mode again[^\r]*\r\n.*ratvisor> ", timeout=10.0)
        said = True
    except Exception as exc:                            # whatever until_raw says of a time that ran out
        said = False
        print(f"  {exc}")
    check("the failed Ctrl-L is told on the serial port", said)
    dark, still = (os.path.join(run_dir, f"{tag}.ppm") for tag in ("06a-dark", "06b-still"))
    time.sleep(0.3)
    qmp.screendump(dark)
    shell.ask("help system")
    time.sleep(0.3)
    qmp.screendump(still)
    check("nothing is drawn after it", read_ppm(still) == read_ppm(dark), f"{dark} {still}")
    width, height, pixels = read_ppm(dark)
    check("nor was before that was told", not any(pixels), f"{width}x{height}, {dark}")
    if recovers:
        shell.io.sendall(b"\x0c")
        time.sleep(1.0)
        _, _, look, grid, cursors = capture("06c-again")
        try:
            _check_prompt_and_cursor(look, grid, cursors, "again")
            whole = any(r.startswith("ratvisor> help system") for r in grid) and grid[0] == before[0]
            check("another Ctrl-L draws all of it, with what came between", whole)
        except AssertionError as exc:
            check("another Ctrl-L draws all of it, with what came between", False, str(exc))


def run_screen_mode(sd, font_map, run_dir, mode_name, *, smp, expected_res, extra_vga_args, efi=None, text=True, panel=False, renews=False):
    """Boots ratvisor-shell in one display geometry and verifies all framebuffer invariants."""
    os.makedirs(run_dir, exist_ok=True)
    qmp_sock = os.path.join(run_dir, "qmp.sock")
    if os.path.exists(qmp_sock):
        os.unlink(qmp_sock)

    extra_qemu_args = [
        "-qmp", f"unix:{qmp_sock},server=on,wait=off",
        *extra_vga_args,
    ]
    env_overrides = {"EFI": efi} if efi else None

    all_help = list(sd.HELP_TOP + sd.HELP_VM + sd.HELP_STOR + sd.HELP_NET + sd.HELP_SYSTEM)
    help_system = list(sd.HELP_SYSTEM)

    failures = []
    checks = 0

    def check(name, cond, detail=""):
        nonlocal checks
        checks += 1
        if cond:
            print(f"  [ok] ({mode_name}) {name}")
        else:
            msg = f"  [FAIL] ({mode_name}) {name}" + (f": {detail}" if detail else "")
            print(msg)
            failures.append(msg)

    with sd.launch_shell(
        run_dir,
        disk_mib=256,
        nic=False,
        smp=smp,
        mem=6144,                       # the fixture needs some above 4 GiB, as the machines do
        boot_timeout=60.0,
        extra_qemu_args=extra_qemu_args,
        env_overrides=env_overrides,
    ) as (shell, _greeting):
        qmp = QmpClient(qmp_sock)
        try:
            def capture(tag):
                # The prompt goes to the serial port before it is drawn, so `ask` may come back while
                # the last row is still the old one: look again until the prompt is there, for 5 s.
                ppm = os.path.join(run_dir, f"{tag}.ppm")
                deadline = time.monotonic() + 5.0
                while True:
                    qmp.screendump(ppm)
                    decoded = decode_screen(ppm, smp, font_map)
                    try:
                        _check_prompt_and_cursor(decoded[2], decoded[3], decoded[4], tag)
                        return decoded
                    except AssertionError:
                        if time.monotonic() >= deadline:
                            return decoded
                        time.sleep(0.05)

            if expected_res is None:
                check("the shell works on the serial port", "system report" in shell.ask("help")[0])
                first, later = (os.path.join(run_dir, f"{tag}.ppm") for tag in ("01-first", "02-later"))
                qmp.screendump(first)
                _, _, _, grid, _ = decode_screen(first, smp, font_map)
                check("it draws nothing", not any("ratvisor" in r for r in grid), f"{first}")
                shell.ask("help system")
                shell.io.sendall(b"\x0c")
                time.sleep(0.5)
                shell.ask("help vm")
                qmp.screendump(later)
                check("nor later, nor for Ctrl-L", read_ppm(first) == read_ppm(later), f"{first} {later}")
                check_boot(shell, check, run_dir)
                return checks, failures

            # 1. `help`: all visible help rows must appear whole on consecutive console rows.
            shell.ask("help")
            w, h, look, grid, cursors = capture("01-help")
            print(
                f"== {mode_name}: framebuffer {w}x{h} "
                f"(columns={look['columns']}, rows={look['rows']}, across={look['across']}, "
                f"cells={look['cells']}, top={look['top']}, lines={look['lines']}) =="
            )
            if expected_res is not None:
                check(
                    f"framebuffer resolution is {expected_res[0]}x{expected_res[1]}",
                    (w, h) == expected_res,
                    f"got {w}x{h}",
                )
            if not text:
                try:
                    _check_prompt_and_cursor(look, grid, cursors, f"{mode_name}:help")
                    check("the prompt and the cursor are there", True)
                except AssertionError as exc:
                    check("the prompt and the cursor are there", False, str(exc))
                if renews:
                    check_renewal(shell, qmp, capture, check, run_dir, grid, recovers=mode_name != "renew-kept")
                if panel:
                    check_boot(shell, check, run_dir)
                return checks, failures
            check(
                "title row 0 starts with ' ratvisor'",
                grid[0].startswith(" ratvisor") and "\ufffd" not in grid[0],
                f"row0={grid[0].rstrip()!r}",
            )
            prow = None
            try:
                prow = _check_prompt_and_cursor(look, grid, cursors, f"{mode_name}:help")
                check("prompt and cursor intact after `help`", True)
            except AssertionError as exc:
                check("prompt and cursor intact after `help`", False, str(exc))
            console_end = prow if prow is not None else look["top"] + look["lines"]
            console = grid[look["top"] : console_end]
            check(
                "no undecodable glyphs in console after `help`",
                all("\ufffd" not in r for r in console),
                f"rows={[i for i, r in enumerate(console) if '\ufffd' in r]}",
            )
            cols = look["columns"]
            expected_help = [ln[:cols].rstrip(" ") for ln in all_help]
            visible_expected = expected_help[-look["lines"] :]
            visible_actual = _tail_nonempty(console)[-len(visible_expected) :]
            check(
                f"`help` shows all {len(visible_expected)} visible help rows whole and aligned at col 34",
                visible_actual == visible_expected,
                (
                    f"first mismatch:\n"
                    + "\n".join(
                        f"    idx {i}: got={a!r}\n           exp={e!r}"
                        for i, (a, e) in enumerate(zip(visible_actual, visible_expected))
                        if a != e
                    )[:1200]
                    + (
                        f"\n    lengths got={len(visible_actual)} exp={len(visible_expected)}"
                        if len(visible_actual) != len(visible_expected)
                        else ""
                    )
                ),
            )

            # 2. `help system` and bare `system`: 4 whole `system` rows in order.
            for cmd, tag in (("help system", "02a-help-system"), ("system", "02b-bare-system")):
                shell.ask(cmd)
                _, _, look, grid, cursors = capture(tag)
                prow = None
                try:
                    prow = _check_prompt_and_cursor(look, grid, cursors, f"{mode_name}:{cmd}")
                    check(f"prompt and cursor intact after `{cmd}`", True)
                except AssertionError as exc:
                    check(f"prompt and cursor intact after `{cmd}`", False, str(exc))
                console = grid[look["top"] : (prow if prow is not None else look["top"] + look["lines"])]
                tail = _tail_nonempty(console)
                exp_sys = [f"ratvisor> {cmd}"] + [ln[: look["columns"]].rstrip(" ") for ln in help_system]
                check(
                    f"`{cmd}` shows echo + 4 whole system rows consecutively",
                    tail[-len(exp_sys) :] == exp_sys,
                    f"got={tail[-len(exp_sys):]!r} exp={exp_sys!r}",
                )

            # 3. Unknown verb (`system nope`) and wrong-arity (`vm stop 0 extra`) usage lines.
            shell.ask("system nope")
            _, _, look, grid, cursors = capture("03a-unknown-verb")
            prow = None
            try:
                prow = _check_prompt_and_cursor(look, grid, cursors, f"{mode_name}:unknown-verb")
                check("prompt and cursor intact after unknown verb", True)
            except AssertionError as exc:
                check("prompt and cursor intact after unknown verb", False, str(exc))
            console = grid[look["top"] : (prow if prow is not None else look["top"] + look["lines"])]
            tail = _tail_nonempty(console)
            exp_unk = [
                "ratvisor> system nope",
                "unknown command, or not its arguments:",
                *[ln[: look["columns"]].rstrip(" ") for ln in help_system],
            ]
            check(
                "unknown verb `system nope` shows header + 4 whole system rows",
                tail[-len(exp_unk) :] == exp_unk,
                f"got={tail[-len(exp_unk):]!r} exp={exp_unk!r}",
            )

            shell.ask("vm stop 0 extra")
            _, _, look, grid, cursors = capture("03b-usage")
            prow = None
            try:
                prow = _check_prompt_and_cursor(look, grid, cursors, f"{mode_name}:usage")
                check("prompt and cursor intact after wrong-arity usage", True)
            except AssertionError as exc:
                check("prompt and cursor intact after wrong-arity usage", False, str(exc))
            console = grid[look["top"] : (prow if prow is not None else look["top"] + look["lines"])]
            tail = _tail_nonempty(console)
            exp_usage = [
                "ratvisor> vm stop 0 extra",
                "unknown command, or not its arguments:",
                "vm stop VM                        stops one at once, as if its power went"[: look["columns"]].rstrip(" "),
            ]
            check(
                "wrong-arity `vm stop 0 extra` shows header + whole usage row",
                tail[-len(exp_usage) :] == exp_usage,
                f"got={tail[-len(exp_usage):]!r} exp={exp_usage!r}",
            )

            # 4. `tell_creation` failure lines: prefix + reason must stay on ONE console row.
            shell.ask("stor format")
            shell.ask("stor create dup 64")
            shell.ask("stor create dup 64")
            shell.ask("stor clone dup dup")
            _, _, look, grid, cursors = capture("04-tell-creation")
            prow = None
            try:
                prow = _check_prompt_and_cursor(look, grid, cursors, f"{mode_name}:tell-creation")
                check("prompt and cursor intact after `tell_creation` refusals", True)
            except AssertionError as exc:
                check("prompt and cursor intact after `tell_creation` refusals", False, str(exc))
            console = grid[look["top"] : (prow if prow is not None else look["top"] + look["lines"])]
            tail = _tail_nonempty(console)
            exp_creation = [
                "ratvisor> stor create dup 64",
                "not created: a volume with that name already exists",
                "ratvisor> stor clone dup dup",
                "not cloned: a volume with that name already exists",
            ]
            check(
                "`tell_creation` keeps `not created:` and `not cloned:` whole on single console rows",
                tail[-len(exp_creation) :] == exp_creation,
                f"got={tail[-len(exp_creation):]!r} exp={exp_creation!r}",
            )

            # 5. The mode is lost, and Ctrl-L sets it again and draws all of it. With a line half typed.
            shell.send_keys(b"vm li")
            time.sleep(0.5)
            before = os.path.join(run_dir, "05a-before.ppm")
            again = os.path.join(run_dir, "05b-again.ppm")
            qmp.screendump(before)
            for line in ("o/h 0x1ce 4", "o/h 0x1cf 0"):         # VBE_DISPI_INDEX_ENABLE: off
                qmp.cmd("human-monitor-command", **{"command-line": line})
            time.sleep(0.3)
            qmp.screendump(again)
            check("the display's mode is lost", read_ppm(again) != read_ppm(before))
            shell.io.sendall(b"\x0c")
            deadline = time.monotonic() + 10.0
            while True:
                time.sleep(0.2)
                qmp.screendump(again)
                same = read_ppm(again) == read_ppm(before)
                if same or time.monotonic() >= deadline:
                    break
            check("Ctrl-L brings back the same picture, with the typed line", same, f"{before} {again}")

            # 6. The next program gets the firmware's own mode.
            if panel:
                check_boot(shell, check, run_dir)
        finally:
            qmp.close()

    return checks, failures


def run_case(name, run_dir):
    """Runs one case in this process. Exits with 1 if a check fails."""
    smp, size, kind, vga, expected, text = CASES[name]
    os.makedirs(run_dir, exist_ok=True)
    efi = None
    fixture = None
    try:
        if size is not None:
            # run-qemu.sh takes the program from build/.
            fixture = tempfile.mkdtemp(prefix="panel-", dir=os.path.join(REPO, "build"))
            build_panel(os.path.join(fixture, "panel.efi"), size, kind, TROUBLE.get(name, ("FINE", 0)))
            efi = os.path.join(os.path.basename(fixture), "panel.efi")
        checks, failures = run_screen_mode(
            load_shell_demo(), load_rv_screen_font(), run_dir, name, smp=smp, expected_res=expected,
            extra_vga_args=vga, efi=efi, text=text, panel=size is not None,
            renews=name.startswith("renew-"),
        )
    finally:
        if fixture is not None:
            shutil.rmtree(fixture)
    print(f"{name}: {checks - len(failures)} ok, {len(failures)} wrong")
    sys.exit(1 if failures else 0)


def main():
    parser = argparse.ArgumentParser(description="Framebuffer regression test for ratvisor's shell screen.")
    parser.add_argument("run_dir", nargs="?", help="a short path for scratch files and the images")
    parser.add_argument("--case", action="append", choices=list(CASES), help="only this one (may be repeated)")
    parser.add_argument("--jobs", type=int, default=3, help="how many to run at once (6 GiB and a few processors each)")
    parser.add_argument("--here", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    names = args.case or list(CASES)
    if args.here:
        run_case(names[0], args.run_dir)

    with tempfile.TemporaryDirectory(prefix="rv-scr-") as tmp:
        base = os.path.realpath(args.run_dir or tmp)

        def run(name):
            return subprocess.run(
                [sys.executable, os.path.realpath(__file__), os.path.join(base, name), "--case", name, "--here"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        ok = wrong = 0
        broken = []
        with ThreadPoolExecutor(max(args.jobs, 1)) as pool:
            for name, done in zip(names, pool.map(run, names)):
                print(done.stdout, end="", flush=True)
                counts = re.search(rf"^{re.escape(name)}: (\d+) ok, (\d+) wrong$", done.stdout, re.M)
                if counts is None:
                    broken.append(name)
                else:
                    ok += int(counts.group(1))
                    wrong += int(counts.group(2))
    if broken:
        print("did not finish: " + ", ".join(broken))
    if wrong or broken:
        print(f"\n{ok} ok, {wrong} wrong: SCREEN CHECK FAILED")
        sys.exit(1)
    print(f"\n{ok} ok, 0 wrong: all is as it should be")


if __name__ == "__main__":
    main()
