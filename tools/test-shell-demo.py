#!/usr/bin/env python3
"""Regression tests for tools/shell-demo.py safety guarantees:
- unique disposable overlay/copy paths (no collision/unlinking of supplied --disk images,
  even when named RUN_DIR/disk-overlay.qcow2);
- supplied --disk images with existing volumes are never modified and failed setup aborts;
- hard-linked and canonical-path aliases to the observed transcript are protected on
  --no-update-observed and on failing runs;
- setup failures (such as negative --disk-mib or aliased paths) record a failed check
  rather than "0 ok, 0 wrong: all is as it should be".
"""
import hashlib
import importlib.util
import os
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


def test_overlay_collision_preserves_disk():
    """Supplied --disk named RUN_DIR/disk-overlay.qcow2 must survive byte-for-byte."""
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
        after = sha256_file(disk)
        assert before == after, f"supplied disk SHA-256 changed: {before} != {after}"
    print("[ok] overlay filename collision preserves supplied --disk SHA-256")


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
        name = subprocess.run(
            [sys.executable, VOLUMES_PY, "name", disk, "0"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert name == "original", f"expected volume 0 name 'original', got {name!r}"
    print("[ok] existing volume 0 causes exact-check failure, aborts dependent ops, preserves backing disk")


def test_hardlinked_transcript_and_setup_failures():
    """Hard-linked observed transcripts survive failing runs, and setup errors never report 'all is as it should be'."""
    sd = load_shell_demo()
    with tempfile.TemporaryDirectory(prefix="sd-hardlink-") as tmp:
        observed = os.path.join(tmp, "observed.txt")
        hardlink = os.path.join(tmp, "alias.txt")
        sentinel = "KNOWN GOOD OBSERVED TRANSCRIPT\n"
        with open(observed, "w", encoding="utf-8") as f:
            f.write(sentinel)
        os.link(observed, hardlink)

        # 1. Hard-linked transcript with update_observed=False must be refused upfront.
        rc = sd.run_scenarios(
            os.path.join(tmp, "run1"),
            scenarios=["help"],
            transcript=hardlink,
            update_observed=False,
            observed_path=observed,
            disk="/nonexistent/disk.raw",
        )
        assert rc == 2, f"expected rc=2 for hard-linked transcript with update_observed=False, got {rc}"
        with open(observed, encoding="utf-8") as f:
            assert f.read() == sentinel, "observed transcript was overwritten via hard link (update_observed=False)!"

        # 2. Hard-linked transcript with update_observed=True on a failing run must also leave observed intact.
        rc = sd.run_scenarios(
            os.path.join(tmp, "run2"),
            scenarios=["help"],
            transcript=hardlink,
            update_observed=True,
            observed_path=observed,
            disk="/nonexistent/disk.raw",
        )
        assert rc == 1, f"expected rc=1 for failing run, got {rc}"
        with open(observed, encoding="utf-8") as f:
            assert f.read() == sentinel, "observed transcript was overwritten on failing run via hard link!"

        # 3. Negative --disk-mib setup failure must exit non-zero and record a failed check in transcript.
        run3 = os.path.join(tmp, "run3")
        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                run3,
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
        tx = open(os.path.join(run3, "shell-demo.txt"), encoding="utf-8").read()
        assert "SOMETHING IS WRONG" in tx and "all is as it should be" not in tx, tx
        assert "0 ok, 1 wrong" in tx, tx

        # 4. --disk aliased to scratch file RUN_DIR/serial.sock is refused and preserved.
        run4 = os.path.join(tmp, "run4")
        os.makedirs(run4, exist_ok=True)
        sock_alias = os.path.join(run4, "serial.sock")
        with open(sock_alias, "wb") as f:
            f.write(b"NOT A SOCKET")
        before = sha256_file(sock_alias)
        proc = subprocess.run(
            [
                sys.executable,
                SHELL_DEMO_PY,
                run4,
                "--disk",
                sock_alias,
                "--only",
                "help",
                "--no-update-observed",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 1, f"expected rc=1 for scratch alias, got {proc.returncode}"
        assert sha256_file(sock_alias) == before, "aliased file was unlinked/modified!"
    print("[ok] hard-linked observed transcripts, scratch aliases, and setup-error transcripts all handled safely")


def main():
    test_hardlinked_transcript_and_setup_failures()
    test_overlay_collision_preserves_disk()
    test_existing_volume_aborts_and_preserves_disk()
    print("test-shell-demo.py: all checks passed")


if __name__ == "__main__":
    main()
