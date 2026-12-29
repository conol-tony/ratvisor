#!/usr/bin/env python3
"""Regression tests for tools/shell-demo.py safety guarantees:
- unique per-run QEMU working directory cleaned up in `finally` (including raw-copy fallback
  and setup failures);
- supplied --disk images are never overwritten or unlinked even when aliased to
  RUN_DIR/disk-overlay.qcow2, RUN_DIR/esp/EFI/ratvisor/vmlinuz, or RUN_DIR/esp/EFI/BOOT/BOOTX64.EFI;
- supplied --disk images with existing volumes are never modified and failed setup aborts;
- hard-linked and canonical-path aliases to the observed transcript are protected against
  both --transcript and scratch outputs (RUN_DIR/qemu.stderr, RUN_DIR/serial.log) on
  --no-update-observed and on failing runs;
- setup failures (such as negative --disk-mib or aliased paths) record a failed check
  rather than "0 ok, 0 wrong: all is as it should be".
"""
import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
SHELL_DEMO_PY = os.path.join(HERE, "shell-demo.py")
VOLUMES_PY = os.path.join(HERE, "volumes.py")
VOLUMES_USB_PY = os.path.join(HERE, "volumes-usb.py")
VOLUMES_DEMO_PY = os.path.join(HERE, "volumes-demo.py")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_shell_demo():
    return load_module("shell_demo", SHELL_DEMO_PY)


def assert_no_leftover_workdirs(run_dir):
    leftovers = [
        name
        for name in os.listdir(run_dir)
        if name.startswith(("work-", "disk-work-", "disk-scratch-", "shell-demo-stage-"))
    ]
    assert not leftovers, f"leftover temp entries in {run_dir}: {leftovers}"


def test_overlay_collision_and_cleanup():
    """Supplied --disk named RUN_DIR/disk-overlay.qcow2 survives byte-for-byte, and temp workdirs are cleaned up."""
    with tempfile.TemporaryDirectory(prefix="sd-collision-") as tmp:
        disk = os.path.join(tmp, "disk-overlay.qcow2")
        subprocess.run([sys.executable, VOLUMES_PY, "make", disk, "256"], check=True)
        subprocess.run([sys.executable, VOLUMES_PY, "format", disk], check=True)
        before = sha256_file(disk)

        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                tmp,
                "--disk",
                disk,
                "--only",
                "help",
                "--no-update-observed",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"expected rc=0, got {proc.returncode}:\n{proc.stdout}\n{proc.stderr}"
        assert os.path.isfile(disk), "supplied disk image was deleted!"
        assert sha256_file(disk) == before, "supplied disk SHA-256 changed!"
        assert_no_leftover_workdirs(tmp)
    print("[ok] overlay filename collision preserves supplied --disk SHA-256 and cleans up temp workdir")


def test_esp_guest_alias_and_raw_copy_cleanup():
    """Hard-linking supplied --disk to RUN_DIR/esp/EFI/ratvisor/vmlinuz and BOOTX64.EFI preserves hash,
    and raw-copy fallback cleans up its temporary copy."""
    sd = load_shell_demo()
    with tempfile.TemporaryDirectory(prefix="sd-esp-alias-") as tmp:
        disk = os.path.join(tmp, "orig.raw")
        subprocess.run([sys.executable, VOLUMES_PY, "make", disk, "256"], check=True)
        subprocess.run([sys.executable, VOLUMES_PY, "format", disk], check=True)
        before_size = os.path.getsize(disk)
        before_hash = sha256_file(disk)

        run_dir = os.path.join(tmp, "run")
        esp_rv = os.path.join(run_dir, "esp", "EFI", "ratvisor")
        esp_boot = os.path.join(run_dir, "esp", "EFI", "BOOT")
        os.makedirs(esp_rv, exist_ok=True)
        os.makedirs(esp_boot, exist_ok=True)
        os.link(disk, os.path.join(esp_rv, "vmlinuz"))
        os.link(disk, os.path.join(esp_boot, "BOOTX64.EFI"))

        # Simulate raw-copy fallback (qemu-img unavailable) as well to verify temp copy cleanup.
        orig_which = shutil.which
        try:
            shutil.which = lambda cmd, *a, **kw: None if cmd == "qemu-img" else orig_which(cmd, *a, **kw)
            rc = sd.run_scenarios(
                run_dir,
                scenarios=["help"],
                update_observed=False,
                disk=disk,
            )
        finally:
            shutil.which = orig_which

        assert rc == 0, f"expected rc=0 for ESP-aliased disk run, got {rc}"
        assert os.path.getsize(disk) == before_size, "supplied disk size changed!"
        assert sha256_file(disk) == before_hash, "supplied disk SHA-256 changed via ESP hard link!"
        assert_no_leftover_workdirs(run_dir)
    print("[ok] ESP hard-link aliases preserve supplied --disk SHA-256 and raw-copy fallback cleans up")


def test_existing_volume_aborts_and_preserves_disk():
    """vm_clone against a disk that already has volume 0 fails cleanly and leaves disk untouched."""
    with tempfile.TemporaryDirectory(prefix="sd-vol0-") as tmp:
        run_dir = os.path.join(tmp, "run")
        disk = os.path.join(tmp, "orig.raw")
        vol_img = os.path.join(tmp, "vol0.raw")
        subprocess.run([sys.executable, VOLUMES_PY, "make", disk, "256"], check=True)
        subprocess.run([sys.executable, VOLUMES_PY, "format", disk], check=True)
        with open(vol_img, "wb") as f:
            f.truncate(64 * 1024 * 1024)
            f.seek(3 * 512)
            f.write(b"ORIGINAL DATA MUST SURVIVE")
        subprocess.run([sys.executable, VOLUMES_PY, "import", disk, "0", vol_img, "original"], check=True)
        os.remove(vol_img)
        before = sha256_file(disk)

        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                run_dir,
                "--only",
                "vm_clone",
                "--disk",
                disk,
                "--no-update-observed",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0, f"expected failure, got rc=0:\n{proc.stdout}"
        assert "[WRONG] create volume 0 clone-src for vm clone" in proc.stdout, proc.stdout
        assert "[abort]" in proc.stdout, proc.stdout
        assert "SOMETHING IS WRONG" in proc.stdout, proc.stdout
        assert sha256_file(disk) == before, "backing disk was modified!"
        assert_no_leftover_workdirs(run_dir)
        name = subprocess.run(
            [sys.executable, VOLUMES_PY, "name", disk, "0"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert name == "original", f"expected volume 0 name 'original', got {name!r}"
    print("[ok] existing volume 0 causes exact-check failure, aborts dependent ops, preserves backing disk")


def test_observed_transcript_and_setup_failures():
    """Hard-linked observed transcripts survive --transcript aliases, qemu.stderr/serial.log aliases,
    and failing runs; setup errors never report 'all is as it should be'."""
    sd = load_shell_demo()
    with tempfile.TemporaryDirectory(prefix="sd-hardlink-") as tmp:
        observed = os.path.join(tmp, "observed.txt")
        hardlink = os.path.join(tmp, "alias.txt")
        sentinel = "KNOWN GOOD OBSERVED TRANSCRIPT\n"
        with open(observed, "w", encoding="utf-8") as f:
            f.write(sentinel)
        os.link(observed, hardlink)
        before_obs = sha256_file(observed)

        # 1. Hard-linked --transcript with update_observed=False must be refused upfront.
        rc = sd.run_scenarios(
            os.path.join(tmp, "run1"),
            scenarios=["help"],
            transcript=hardlink,
            update_observed=False,
            observed_path=observed,
            disk="/nonexistent/disk.raw",
        )
        assert rc == 2, f"expected rc=2 for hard-linked transcript with update_observed=False, got {rc}"
        assert sha256_file(observed) == before_obs

        # 2. Hard-linked --transcript with update_observed=True on a failing run must leave observed intact.
        run2 = os.path.join(tmp, "run2")
        rc = sd.run_scenarios(
            run2,
            scenarios=["help"],
            transcript=hardlink,
            update_observed=True,
            observed_path=observed,
            disk="/nonexistent/disk.raw",
        )
        assert rc == 1, f"expected rc=1 for failing run, got {rc}"
        assert sha256_file(observed) == before_obs
        assert_no_leftover_workdirs(run2)

        # 3. Observed transcript hard-linked to RUN_DIR/qemu.stderr must survive a full KVM help run.
        run3 = os.path.join(tmp, "run3")
        os.makedirs(run3, exist_ok=True)
        os.link(observed, os.path.join(run3, "qemu.stderr"))
        rc = sd.run_scenarios(
            run3,
            scenarios=["help"],
            update_observed=False,
            observed_path=observed,
            disk_mib=0,
        )
        assert rc == 0, f"expected rc=0 when observed is hard-linked to RUN_DIR/qemu.stderr, got {rc}"
        assert sha256_file(observed) == before_obs, "observed transcript was overwritten via RUN_DIR/qemu.stderr!"
        assert_no_leftover_workdirs(run3)

        # 4. Observed transcript hard-linked to RUN_DIR/serial.log must be rejected upfront and preserved.
        run4 = os.path.join(tmp, "run4")
        os.makedirs(run4, exist_ok=True)
        os.link(observed, os.path.join(run4, "serial.log"))
        rc = sd.run_scenarios(
            run4,
            scenarios=["help"],
            update_observed=False,
            observed_path=observed,
            disk_mib=0,
        )
        assert rc == 2, f"expected rc=2 when observed is hard-linked to RUN_DIR/serial.log, got {rc}"
        assert sha256_file(observed) == before_obs, "observed transcript was overwritten via RUN_DIR/serial.log!"

        # 5. Negative --disk-mib setup failure must exit 1, record a failed check, and leave no temp workdirs.
        run5 = os.path.join(tmp, "run5")
        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                run5,
                "--disk-mib",
                "-3",
                "--only",
                "help",
                "--no-update-observed",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 1, f"expected rc=1 for --disk-mib -3, got {proc.returncode}"
        tx = open(os.path.join(run5, "shell-demo.txt"), encoding="utf-8").read()
        assert "SOMETHING IS WRONG" in tx and "all is as it should be" not in tx, tx
        assert "0 ok, 1 wrong" in tx, tx
        assert_no_leftover_workdirs(run5)

        # 6. Supplied --disk aliased to RUN_DIR/serial.log is rejected upfront and preserved.
        run6 = os.path.join(tmp, "run6")
        os.makedirs(run6, exist_ok=True)
        serial_alias = os.path.join(run6, "serial.log")
        with open(serial_alias, "wb") as f:
            f.write(b"NOT A SERIAL LOG")
        before_alias = sha256_file(serial_alias)
        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                run6,
                "--disk",
                serial_alias,
                "--only",
                "help",
                "--no-update-observed",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 2, f"expected rc=2 for serial.log alias, got {proc.returncode}"
        assert sha256_file(serial_alias) == before_alias, "aliased file was modified!"
    print("[ok] hard-linked observed transcripts (transcript/qemu.stderr/serial.log), disk aliases, and setup errors all handled safely")


def test_volumes_two_way():
    """Two-way host (tools/volumes.py) <-> ratvisor shell volume-name interoperability,
    including nameless volumes and duplicate-name lowest-slot resolution."""
    sd = load_shell_demo()
    with tempfile.TemporaryDirectory(prefix="sd-twoway-") as tmp:
        # Direction 1: host tools/volumes.py creates named, nameless, and duplicate-name volumes;
        # ratvisor reads and inspects them by name and by number.
        disk_in = os.path.join(tmp, "from-host.raw")
        subprocess.run([sys.executable, VOLUMES_PY, "make", disk_in, "512"], check=True)
        subprocess.run([sys.executable, VOLUMES_PY, "format", disk_in], check=True)
        for slot, name, payload in (
            ("0", "imported", b"hello-from-host-imported\n"),
            ("1", None, b"hello-from-nameless-vol1\n"),
            ("2", "dup", b"dup-low-slot-2\n"),
            ("3", "dup-tmp", b"dup-high-slot-3\n"),
        ):
            img = os.path.join(tmp, f"vol{slot}.raw")
            with open(img, "wb") as f:
                f.truncate(64 * 1024 * 1024)
                f.seek(0)
                f.write(payload)
            cmd = [sys.executable, VOLUMES_PY, "import", disk_in, slot, img]
            if name is not None:
                cmd.append(name)
            subprocess.run(cmd, check=True)
            os.remove(img)
        # Simulate an outside tool leaving duplicate name "dup" on slot 3's record sector.
        import struct
        with open(disk_in, "r+b") as f:
            f.seek(512)
            head = f.read(512)
            table, count, size = struct.unpack_from("<QII", head, 72)
            want = bytes.fromhex("76746172" "7369" "726f" "8000" "000000000040")
            part_start = None
            for n in range(count):
                f.seek(table * 512 + n * size)
                entry = f.read(size)
                if entry[16:32] == want:
                    part_start, _ = struct.unpack_from("<QQ", entry, 32)
                    break
            assert part_start is not None
            f.seek((part_start + 64 + 3) * 512 + 16)
            f.write(b"dup".ljust(16, b"\0"))

        run_in = os.path.join(tmp, "run-in")
        with sd.launch_shell(run_in, disk=disk_in) as (sh, _greeting):
            out, _ = sh.ask("stor list")
            assert "volume 0 imported: 64 MiB" in out, out
            assert "volume 1: 64 MiB" in out, out
            assert "volume 2 dup: 64 MiB" in out, out
            assert "volume 3 dup: 64 MiB" in out, out

            out, _ = sh.ask("stor info imported")
            assert "volume 0 imported: 64 MiB" in out, out
            out, _ = sh.ask("stor read imported 0")
            assert "hello-from-host-" in out and "imported" in out, out

            out, _ = sh.ask("stor info 1")
            assert "volume 1 (no name): 64 MiB" in out, out
            out, _ = sh.ask("stor read 1 0")
            assert "hello-from-namel" in out and "ess-vol1" in out, out

            # Duplicate name resolves to lowest-numbered volume; higher one stays reachable by number.
            out, _ = sh.ask("stor info dup")
            assert "volume 2 dup: 64 MiB" in out, out
            out, _ = sh.ask("stor read dup 0")
            assert "dup-low-slot-2" in out, out
            out, _ = sh.ask("stor read 3 0")
            assert "dup-high-slot-3" in out, out

            # Retained-volume messages include the numeric slot so duplicate names are unambiguous.
            out, _ = sh.ask("vm create dupvm 512 1 0")
            assert "created vm 0 dupvm" in out, out
            out, _ = sh.ask("stor attach 3 dupvm")
            assert out.split("\n") == ["attached", "volatile, inventory not saved"], out
            out, _ = sh.ask("stor attach 0 dupvm")
            assert out.strip() == "attached\nvolume 3 dup was its disk, and stays, with what is on it\nvolatile, inventory not saved", out
            out, _ = sh.ask("stor attach 3 dupvm")
            assert out.strip() == "attached\nvolume 0 imported was its disk, and stays, with what is on it\nvolatile, inventory not saved", out
            out, _ = sh.ask("vm delete dupvm")
            assert out.strip() == "deleted\nvolume 3 dup was its disk, and stays, with what is on it\nvolatile, inventory not saved", out
            out, _ = sh.ask("stor delete 3")
            assert out.strip() == "deleted", out
            out, _ = sh.ask("stor info dup")
            assert "volume 2 dup: 64 MiB" in out, out

        # Direction 2: ratvisor formats and creates named volumes; host tools/volumes.py reads them back.
        disk_out = os.path.join(tmp, "from-ratvisor.raw")
        subprocess.run([sys.executable, VOLUMES_PY, "make", disk_out, "256"], check=True)
        run_out = os.path.join(tmp, "run-out")
        with sd.launch_shell(
            run_out,
            disk_mib=0,
            extra_qemu_args=(
                "-drive", f"if=none,id=vms,file={disk_out},format=raw",
                "-device", "nvme,drive=vms,serial=scratch",
            ),
        ) as (sh, _greeting):
            out, _ = sh.ask("stor format")
            assert "free for what is written to volumes:" in out, out
            out, _ = sh.ask("stor create alpha 64")
            assert "created volume 0 alpha" in out, out
            out, _ = sh.ask("stor write alpha 0 written-by-ratvisor")
            assert "written" in out, out
            out, _ = sh.ask("stor clone alpha beta")
            assert "cloned volume 1 beta" in out, out

        check = subprocess.run(
            [sys.executable, VOLUMES_PY, "check", disk_out],
            capture_output=True, text=True, check=True,
        ).stdout
        assert "volume 0 (alpha): 131072 sectors" in check and "volume 1 (beta): 131072 sectors" in check, check
        name0 = subprocess.run(
            [sys.executable, VOLUMES_PY, "name", disk_out, "0"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        name1 = subprocess.run(
            [sys.executable, VOLUMES_PY, "name", disk_out, "1"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        find_a = subprocess.run(
            [sys.executable, VOLUMES_PY, "find", disk_out, "alpha"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        find_b = subprocess.run(
            [sys.executable, VOLUMES_PY, "find", disk_out, "beta"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert (name0, name1, find_a, find_b) == ("alpha", "beta", "0", "1"), (name0, name1, find_a, find_b)
        sec0 = subprocess.run(
            [sys.executable, VOLUMES_PY, "read", disk_out, "beta", "0", "1"],
            capture_output=True, check=True,
        ).stdout
        assert sec0.startswith(b"written-by-ratvisor"), sec0[:64]
    print("[ok] two-way tools/volumes.py <-> ratvisor shell volume names, nameless volumes, and duplicate resolution")


def test_names_existing_volume_aborts_and_optional_modes():
    """names scenario against a disk that already has volume 0 `web` aborts without touching the disk;
    --no-disk and --no-nic modes pass cleanly with 0 wrong."""
    with tempfile.TemporaryDirectory(prefix="sd-names-safe-") as tmp:
        run_dir = os.path.join(tmp, "run")
        disk = os.path.join(tmp, "orig.raw")
        vol_img = os.path.join(tmp, "vol0.raw")
        subprocess.run([sys.executable, VOLUMES_PY, "make", disk, "256"], check=True)
        subprocess.run([sys.executable, VOLUMES_PY, "format", disk], check=True)
        with open(vol_img, "wb") as f:
            f.truncate(64 * 1024 * 1024)
            f.seek(512)
            f.write(b"EXISTING WEB VOLUME DATA")
        subprocess.run([sys.executable, VOLUMES_PY, "import", disk, "0", vol_img, "web"], check=True)
        os.remove(vol_img)
        before = sha256_file(disk)

        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                run_dir,
                "--only",
                "names",
                "--disk",
                disk,
                "--no-update-observed",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0, f"expected failure, got rc=0:\n{proc.stdout}"
        assert "[WRONG] separate namespaces: create volume 0 web while vm 0 web exists" in proc.stdout, proc.stdout
        assert "[abort] skipping names scenario" in proc.stdout, proc.stdout
        assert "stor write web" not in proc.stdout, proc.stdout
        assert "stor delete web" not in proc.stdout, proc.stdout
        assert sha256_file(disk) == before, "backing disk was modified!"
        assert_no_leftover_workdirs(run_dir)

        for flag in ("--no-disk", "--no-nic"):
            mdir = os.path.join(tmp, f"run-{flag.lstrip('-')}")
            proc = subprocess.run(
                [sys.executable, SHELL_DEMO_PY, mdir, flag, "--no-update-observed"],
                capture_output=True,
                text=True,
            )
            assert proc.returncode == 0, f"{flag} failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
            assert "0 wrong: all is as it should be" in proc.stdout, proc.stdout
            assert_no_leftover_workdirs(mdir)
    print("[ok] names scenario aborts cleanly on existing volume `web`, and --no-disk / --no-nic modes pass")


def test_nonempty_unformatted_disk_fails_names():
    """Supplied --disk with non-empty unformatted partition fails storage setup rather than silently skipping names checks."""
    with tempfile.TemporaryDirectory(prefix="sd-nonempty-") as tmp:
        run_dir = os.path.join(tmp, "run")
        disk = os.path.join(tmp, "nonempty.raw")
        subprocess.run([sys.executable, VOLUMES_PY, "make", disk, "128"], check=True)
        with open(disk, "r+b") as f:
            f.seek(2048 * 512)
            f.write(b"reserved")
        before = sha256_file(disk)

        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                run_dir,
                "--only",
                "names",
                "--disk",
                disk,
                "--no-update-observed",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0, f"expected failure for nonempty unformatted disk, got rc=0:\n{proc.stdout}"
        assert "[WRONG] storage partition ready for names scenario" in proc.stdout, proc.stdout
        assert "[abort] skipping names scenario because storage setup failed" in proc.stdout, proc.stdout
        assert "SOMETHING IS WRONG" in proc.stdout and "all is as it should be" not in proc.stdout, proc.stdout
        assert sha256_file(disk) == before, "backing disk was modified!"
        assert_no_leftover_workdirs(run_dir)
    print("[ok] nonempty unformatted --disk records a failed check, aborts names scenario, and preserves backing disk")


def test_report_modes():
    """`system report` handles unformatted (`not loaded`), diskless (`absent`), and nonempty unformatted disks safely."""
    with tempfile.TemporaryDirectory(prefix="sd-report-") as tmp:
        # 1. Fresh unformatted scratch disk: initial report says `not loaded` without chunk figures, then formats and cross-checks.
        run_unfmt = os.path.join(tmp, "run-unfmt")
        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                run_unfmt,
                "--only",
                "report",
                "--no-update-observed",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"standalone report failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
        assert "volume store: not loaded" in proc.stdout, proc.stdout
        assert "[ok] initial: unavailable store shows no chunk allocation figures" in proc.stdout, proc.stdout
        assert "0 wrong: all is as it should be" in proc.stdout, proc.stdout
        assert_no_leftover_workdirs(run_unfmt)

        # 2. Diskless (`--no-disk`): reports absent area/store with no chunk figures.
        run_nodisk = os.path.join(tmp, "run-nodisk")
        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                run_nodisk,
                "--only",
                "report",
                "--no-disk",
                "--no-update-observed",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"diskless report failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
        assert "volume area: absent" in proc.stdout and "volume store: absent" in proc.stdout, proc.stdout
        assert re.search(r"^\s*chunks:", proc.stdout, re.M) is None, proc.stdout
        assert "0 wrong: all is as it should be" in proc.stdout, proc.stdout
        assert_no_leftover_workdirs(run_nodisk)
    print("[ok] system report handles unformatted (`not loaded`) and diskless (`absent`) modes without leaking chunk figures")


def test_report_validators_reject_leaks_and_wire_violations():
    """Unit regressions proving USB chunk-leak checks catch stripped output and raw report
    validation catches LF-only endings, ANSI escapes, and trailing-space length violations."""
    sd = load_shell_demo()
    vusb = load_module("volumes_usb", VOLUMES_USB_PY)

    # 1. USB allocation-leak check must reject both indented and whitespace-stripped `chunks:` lines.
    leaked_indented = (
        "volume store: USB not ready\n"
        "  chunks: 1790 free of 1790 (447 MiB free)\n"
        "volume attachments: 0\n"
    )
    # Emulate tools/volumes-demo.py Shell.ask stripping leading whitespace from every line.
    leaked_stripped = "\n".join(line.strip() for line in leaked_indented.splitlines())
    clean_usb = "volume store: USB not ready\nvolume attachments: 0\n"
    assert not vusb.report_omits_chunks(leaked_indented), "failed to reject indented chunks leak"
    assert not vusb.report_omits_chunks(leaked_stripped), "failed to reject stripped chunks leak"
    assert vusb.report_omits_chunks(clean_usb), "clean report should pass report_omits_chunks"

    # 2. Raw report format check must pass on clean CRLF ASCII <= 94 bytes, and reject:
    #    (a) LF-only line endings, (b) injected ANSI escape, (c) 100 trailing spaces.
    good_raw = (
        "processors: 4\r\n"
        "vm memory: 5120 MiB total, 0 MiB allocated, 5120 MiB free\r\n"
        "machines: 0 present, 0 running, 0 stopped\r\n"
        "there are no virtual machines\r\n"
        "volume area: absent\r\n"
        "volume store: absent\r\n"
        "volume attachments: 0\r\n"
    )
    res_good = sd.validate_raw_report(good_raw)
    assert res_good["crlf_ok"] and res_good["ascii_ok"] and res_good["len_ok"], res_good

    res_lf = sd.validate_raw_report(good_raw.replace("\r\n", "\n"))
    assert not res_lf["crlf_ok"], f"LF-only report must fail crlf_ok: {res_lf}"

    res_ansi = sd.validate_raw_report(good_raw.replace("processors: 4", "\x1b[31mprocessors: 4\x1b[0m"))
    assert not res_ansi["ascii_ok"], f"ANSI-injected report must fail ascii_ok: {res_ansi}"

    res_trail = sd.validate_raw_report(good_raw.replace("processors: 4\r\n", "processors: 4" + " " * 100 + "\r\n"))
    assert not res_trail["len_ok"], f"100-trailing-space report must fail len_ok: {res_trail}"

    # 3. Initial unavailable-store guard must check the first section line and fail (not skip!) on a leaked `chunks:` line.
    not_loaded_clean = (
        "processors: 4\n"
        "vm memory: 5120 MiB total, 0 MiB allocated, 5120 MiB free\n"
        "machines: 0 present, 0 running, 0 stopped\n"
        "there are no virtual machines\n"
        "volume area: NVMe drive 0 namespace 1\n"
        "  start sector 2048, 522240 sectors\n"
        "volume store: not loaded\n"
        "volume attachments: 0\n"
        "usb:\n"
        "network:\n"
        "switches:\n"
        "forwards:\n"
    )
    not_loaded_leaked = not_loaded_clean.replace(
        "volume store: not loaded\n",
        "volume store: not loaded\n  chunks: 762 free of 762 (190 MiB free)\n",
    )
    with tempfile.TemporaryDirectory(prefix="sd-unavail-") as tmp:
        r_clean = sd.Report(os.path.join(tmp, "clean.txt"))
        sec_clean, err = sd._parse_report(not_loaded_clean)
        assert sec_clean is not None, err
        sd._check_initial_unavailable_store(r_clean, not_loaded_clean, sec_clean)
        assert (r_clean.ok, r_clean.wrong) == (1, 0), (r_clean.ok, r_clean.wrong)
        r_clean.close()

        r_leak = sd.Report(os.path.join(tmp, "leak.txt"))
        sec_leak, err = sd._parse_report(not_loaded_leaked)
        assert sec_leak is not None, err
        sd._check_initial_unavailable_store(r_leak, not_loaded_leaked, sec_leak)
        assert (r_leak.ok, r_leak.wrong) == (0, 1), (r_leak.ok, r_leak.wrong)
        r_leak.close()

    print("[ok] report validators reject stripped USB chunk leaks, not-loaded chunk leaks, LF-only endings, ANSI escapes, and overlong trailing spaces")


def test_completion_listing_validator():
    """Unit checks for `_extract_tab_listing` used by `scenario_completion`."""
    sd = load_shell_demo()
    # Ordinary no-listing Tab: strictly empty pre-redraw output.
    rows, ok = sd._extract_tab_listing("")
    assert rows == [] and ok, (rows, ok)
    # Ordinary listing Tab: exact leading and trailing CRLF, printable ASCII <= 78 bytes.
    rows, ok = sd._extract_tab_listing("\r\nstor  system\r\n")
    assert rows == ["stor  system"] and ok, (rows, ok)
    rows, ok = sd._extract_tab_listing("\r\nrow1  a\r\nrow2  b\r\n")
    assert rows == ["row1  a", "row2  b"] and ok, (rows, ok)
    # Consecutive Tab: pending previous prompt text must match `expected_prefix` exactly.
    rows, ok = sd._extract_tab_listing("vm start web\r\nweb  web2\r\n", expected_prefix="vm start web")
    assert rows == ["web  web2"] and ok, (rows, ok)
    rows, ok = sd._extract_tab_listing("vm start web", expected_prefix="vm start web")
    assert rows == [] and ok, (rows, ok)
    # Reject unwanted output on ordinary no-listing cases (bell, ANSI escape, unsolicited CRLF, stray text).
    for bad_nomatch in ("\x07", "\x1b[31m", "\r\n", "\r\n\r\n", "stray", "\n"):
        _, ok_bad = sd._extract_tab_listing(bad_nomatch)
        assert not ok_bad, f"must reject unwanted no-listing output {bad_nomatch!r}"
    # Reject malformed framing, bells, ANSI escapes, empty rows, and >78-byte rows on listings.
    for bad_list in (
        "\x07\r\nstor  system\r\n",
        "\nstor  system\r\n",
        "\r\n\nstor  system\r\n",
        "\r\nstor  system\n",
        "\r\nstor  system",
        "\r\n\x1b[31mstor\x1b[0m  system\r\n",
        "\r\nstor  system\r\n\r\n",
        "\r\n" + "a" * 79 + "\r\n",
        "vm start web\r\nweb  web2\r\n",  # unexpected prefix when expected_prefix=""
    ):
        _, ok_bad = sd._extract_tab_listing(bad_list)
        assert not ok_bad, f"must reject malformed listing {bad_list!r}"
    # Reject prefix mismatch or injected bell on consecutive Tab.
    for bad_consec in ("vm start we\r\nweb  web2\r\n", "vm start web\x07\r\nweb  web2\r\n", "vm start web\x07"):
        _, ok_bad = sd._extract_tab_listing(bad_consec, expected_prefix="vm start web")
        assert not ok_bad, f"must reject malformed consecutive-Tab output {bad_consec!r}"
    # Forwarding-row extractor ignores dynamic DHCP IPv4/IPv6 address transitions while preserving forwards.
    pre_fwds, pre_ok = sd._extract_net_forwards("there is no address outside yet\n")
    post_fwds, post_ok = sd._extract_net_forwards(
        "the address outside is 10.0.2.15\nand by IPv6, for this network only, fe80:0:0:0:5054:ff:fe12:3456\n"
    )
    assert pre_ok and post_ok and pre_fwds == [] and post_fwds == [], (pre_fwds, pre_ok, post_fwds, post_ok)
    with_fwd, with_ok = sd._extract_net_forwards(
        "the address outside is 10.0.2.15\nport 2200 leads to vm web port 22\n"
    )
    assert with_ok and with_fwd == ["port 2200 leads to vm web port 22"], (with_fwd, with_ok)
    assert with_fwd != pre_fwds, "added forwarding row must be detected"
    _, bad_net_ok = sd._extract_net_forwards("unexpected net list output\n")
    assert not bad_net_ok, "malformed net list header must be rejected"
    print("[ok] completion listing validator rejects bells, ANSI escapes, unsolicited CRLFs, and malformed framing")


def main():
    test_report_validators_reject_leaks_and_wire_violations()
    test_completion_listing_validator()
    test_observed_transcript_and_setup_failures()
    test_overlay_collision_and_cleanup()
    test_esp_guest_alias_and_raw_copy_cleanup()
    test_existing_volume_aborts_and_preserves_disk()
    test_volumes_two_way()
    test_names_existing_volume_aborts_and_optional_modes()
    test_nonempty_unformatted_disk_fails_names()
    test_report_modes()
    print("test-shell-demo.py: all checks passed")


if __name__ == "__main__":
    main()
