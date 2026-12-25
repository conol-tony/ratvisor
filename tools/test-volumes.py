#!/usr/bin/env python3
"""Offline regression tests for tools/volumes.py (volume names, zero-sector records, malformed/duplicate handling)."""
import os
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
VOLUMES_PY = os.path.join(HERE, "volumes.py")

VOLUME = b"rvvolume"
TABLE = 64
SECTOR = 512
MAP_ENTRIES = 65536
CHUNK = 512


def run_vol(*args, expect_ok=True):
    proc = subprocess.run(
        [sys.executable, VOLUMES_PY, *args],
        capture_output=True,
    )
    if expect_ok and proc.returncode != 0:
        raise AssertionError(
            f"volumes.py {' '.join(args)} failed (rc={proc.returncode}): {proc.stderr.decode('utf-8', 'replace')}"
        )
    if not expect_ok and proc.returncode == 0:
        raise AssertionError(
            f"volumes.py {' '.join(args)} unexpectedly succeeded: {proc.stdout.decode('utf-8', 'replace')}"
        )
    return proc


def partition_start(disk_path):
    with open(disk_path, "rb") as f:
        f.seek(SECTOR)
        head = f.read(SECTOR)
        table, count, size = struct.unpack_from("<QII", head, 72)
        want = bytes.fromhex("76746172" "7369" "726f" "8000" "000000000040")
        for n in range(count):
            f.seek(table * SECTOR + n * size)
            entry = f.read(size)
            if entry[16:32] == want:
                start, _ = struct.unpack_from("<QQ", entry, 32)
                return start
    raise AssertionError("volumes partition not found")


def write_record(disk_path, vol, size_sectors, raw_name16):
    assert len(raw_name16) == 16
    start = partition_start(disk_path)
    rec = (VOLUME + struct.pack("<Q", size_sectors) + raw_name16).ljust(SECTOR, b"\0")
    with open(disk_path, "r+b") as f:
        f.seek((start + TABLE + vol) * SECTOR)
        f.write(rec)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        disk = os.path.join(tmp, "disk.img")
        run_vol("make", disk, "80")
        run_vol("format", disk)

        # New imports still require a positive size (0-byte image refused).
        zero_img = os.path.join(tmp, "zero.raw")
        with open(zero_img, "wb"):
            pass
        run_vol("import", disk, "0", zero_img, "zero-imp", expect_ok=False)

        # Create a 10-sector named volume 1 ("data") via import.
        payload = b"".join(bytes([(i * 37 + 11) % 256]) * SECTOR for i in range(10))
        img1 = os.path.join(tmp, "vol1.raw")
        with open(img1, "wb") as f:
            f.write(payload)
        run_vol("import", disk, "1", img1, "data")

        # Write a valid 0-sector named volume 0 ("empty") directly, as rv_volumes::create allows.
        write_record(disk, 0, 0, b"empty".ljust(16, b"\0"))

        # check, name, find, and read must all work alongside the 0-sector record.
        chk = run_vol("check", disk).stdout.decode()
        assert "volume 0 (empty): 0 sectors" in chk, chk
        assert "volume 1 (data): 10 sectors" in chk, chk

        assert run_vol("name", disk, "0").stdout.decode().strip() == "empty"
        assert run_vol("name", disk, "1").stdout.decode().strip() == "data"
        assert run_vol("find", disk, "empty").stdout.decode().strip() == "0"
        assert run_vol("find", disk, "data").stdout.decode().strip() == "1"

        assert run_vol("read", disk, "empty").stdout == b""
        assert run_vol("read", disk, "0").stdout == b""
        run_vol("read", disk, "empty", "0", "1", expect_ok=False)
        assert run_vol("read", disk, "data").stdout == payload
        assert run_vol("read", disk, "1").stdout == payload
        assert run_vol("read", disk, "data", "2", "3").stdout == payload[2 * SECTOR : 5 * SECTOR]

        # Duplicate name on disk: lowest id wins for find/read, but check rejects duplicates.
        write_record(disk, 2, 0, b"data".ljust(16, b"\0"))
        assert run_vol("find", disk, "data").stdout.decode().strip() == "1"
        assert run_vol("read", disk, "data").stdout == payload
        run_vol("check", disk, expect_ok=False)

        # Malformed on-disk name: treated as nameless outside check, rejected by check.
        write_record(disk, 2, 0, b"BAD!".ljust(16, b"\0"))
        assert run_vol("name", disk, "2").stdout.decode() == ""
        assert run_vol("find", disk, "data").stdout.decode().strip() == "1"
        assert run_vol("read", disk, "data").stdout == payload
        run_vol("check", disk, expect_ok=False)

        # Malformed query name is always rejected; non-ASCII digits are not accepted as volume numbers.
        run_vol("find", disk, "BAD!", expect_ok=False)
        run_vol("name", disk, "\u0660", expect_ok=False)

        # Oversized record (> MAP_ENTRIES * CHUNK) is still rejected by load.
        write_record(disk, 2, MAP_ENTRIES * CHUNK + 1, bytes(16))
        run_vol("find", disk, "data", expect_ok=False)
        run_vol("check", disk, expect_ok=False)

    print("test-volumes.py: all checks passed")


if __name__ == "__main__":
    main()
