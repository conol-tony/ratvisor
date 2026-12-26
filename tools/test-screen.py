#!/usr/bin/env python3
"""Framebuffer regression test for ratvisor's shell screen (ratvisor#12).

Boots build/ratvisor-shell.efi under QEMU/KVM with a QMP socket, runs shell commands that
exercise `put_help_row` (`help`, `help system`, wrong-arity usage) and `tell_creation`
(`stor create` and `stor clone` duplicate-name refusals), captures QMP `screendump` PPM
images, decodes every character cell using ratvisor's own 8x16 font table from
`crates/rv_screen/src/lib.rt` and exact `rv_screen::look` geometry, and verifies that:

  1. Title bar, console rows, and prompt + cursor row match the expected screen layout.
  2. Every help/usage row appears whole on one console row with descriptions at column 34
     (truncated only at screen width, never split into per-token / per-space rows).
  3. `tell_creation` diagnostics (`not created: ...`, `not cloned: ...`) each appear whole
     on one console row (not split across two rows).

Usage:
    tools/test-screen.py [RUN_DIR] [--mode both|1280x800|800x600] [--efi NAME]
"""

import argparse
import importlib.util
import json
import os
import re
import socket
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.realpath(os.path.join(HERE, ".."))
SHELL_DEMO_PY = os.path.join(HERE, "shell-demo.py")
RV_SCREEN_RT = os.path.join(REPO, "crates", "rv_screen", "src", "lib.rt")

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


def run_screen_mode(sd, font_map, run_dir, mode_name, *, smp, expected_res, extra_vga_args, efi=None):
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
        mem=4096,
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
        finally:
            qmp.close()

    return checks, failures


def main():
    parser = argparse.ArgumentParser(description="Framebuffer regression test for ratvisor shell UI (ratvisor#12).")
    parser.add_argument("run_dir", nargs="?", default=None, help="Optional directory for scratch files and PPM dumps.")
    parser.add_argument(
        "--mode",
        choices=("both", "1280x800", "800x600"),
        default="both",
        help="Display geometry to test (default: both 1280x800@4cpu and 800x600@12cpu).",
    )
    parser.add_argument(
        "--efi",
        default=None,
        help="Optional EFI binary name under build/ (default: ratvisor-shell.efi).",
    )
    args = parser.parse_args()

    sd = load_shell_demo()
    font_map = load_rv_screen_font()

    modes = []
    if args.mode in ("both", "1280x800"):
        modes.append(("1280x800-4cpu", 4, (1280, 800), []))
    if args.mode in ("both", "800x600"):
        modes.append(
            ("800x600-12cpu", 12, (800, 600), ["-vga", "std", "-global", "VGA.xres=800", "-global", "VGA.yres=600"])
        )

    total_checks = 0
    all_failures = []

    if args.run_dir:
        base_dir = os.path.realpath(args.run_dir)
        os.makedirs(base_dir, exist_ok=True)
        for idx, (name, smp, exp_res, vga_args) in enumerate(modes):
            c, f = run_screen_mode(
                sd,
                font_map,
                os.path.join(base_dir, f"m{idx}"),
                name,
                smp=smp,
                expected_res=exp_res,
                extra_vga_args=vga_args,
                efi=args.efi,
            )
            total_checks += c
            all_failures.extend(f)
    else:
        with tempfile.TemporaryDirectory(prefix="rv-scr-") as tmp:
            for idx, (name, smp, exp_res, vga_args) in enumerate(modes):
                c, f = run_screen_mode(
                    sd,
                    font_map,
                    os.path.join(tmp, f"m{idx}"),
                    name,
                    smp=smp,
                    expected_res=exp_res,
                    extra_vga_args=vga_args,
                    efi=args.efi,
                )
                total_checks += c
                all_failures.extend(f)

    ok_count = total_checks - len(all_failures)
    if all_failures:
        print(f"\n{ok_count} ok, {len(all_failures)} wrong: SCREEN CHECK FAILED")
        sys.exit(1)
    print(f"\n{ok_count} ok, 0 wrong: all is as it should be")


if __name__ == "__main__":
    main()
