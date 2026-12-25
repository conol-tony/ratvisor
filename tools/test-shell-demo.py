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
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
SHELL_DEMO_PY = os.path.join(HERE, "shell-demo.py")
VOLUMES_PY = os.path.join(HERE, "volumes.py")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_shell_demo():
    spec = importlib.util.spec_from_file_location("shell_demo", SHELL_DEMO_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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
        assert "[WRONG] create volume 0 for vm clone" in proc.stdout, proc.stdout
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


def main():
    test_observed_transcript_and_setup_failures()
    test_overlay_collision_and_cleanup()
    test_esp_guest_alias_and_raw_copy_cleanup()
    test_existing_volume_aborts_and_preserves_disk()
    print("test-shell-demo.py: all checks passed")


if __name__ == "__main__":
    main()
