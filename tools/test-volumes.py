#!/usr/bin/env python3
"""Offline regression tests for tools/volumes.py (volume names, zero-sector records, malformed/duplicate handling), and for
tools/inventory.py (docs/INVENTORY.md): the golden values, what has to be refused and why, and repair."""
import concurrent.futures
import functools
import hashlib
import os
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
import inventory

HERE = os.path.dirname(os.path.realpath(__file__))
VOLUMES_PY = os.path.join(HERE, "volumes.py")
INVENTORY_PY = os.path.join(HERE, "inventory.py")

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


# ---- The inventory. What follows encodes it a second time, byte by byte, and takes nothing from tools/inventory.py. ----

ID, CHUNKS = 0x1122334455667788, 40


@functools.lru_cache(maxsize=None)
def crc32c(data):
    c = 0xFFFFFFFF
    for x in data:
        c ^= x
        for _ in range(8):
            c = (c >> 1) ^ (0x82F63B78 if c & 1 else 0)
    return c ^ 0xFFFFFFFF


def pack(size, fields, seal=False):
    """`size` bytes with a word, or eight bytes, at each word number of `fields`."""
    b = bytearray(size)
    for at, v in fields.items():
        b[at * 8:at * 8 + 8] = v if isinstance(v, bytes) else struct.pack("<Q", v)
    if seal:
        b[size - 8:] = struct.pack("<Q", crc32c(bytes(b)))
    return bytes(b)


def name2(text):
    raw = text.encode().ljust(16, b"\0")
    return raw[:8], raw[8:]


def row(at, *fields):
    return {at + n: v for n, v in enumerate(fields)}


def head(gen, nxt, counts, **more):
    return {**row(0, b"rvgraph1", 1, ID, gen, nxt, *counts), **{int(k[1:]): v for k, v in more.items()}}


def bank(*parts):
    return pack(131072, {at: v for part in parts for at, v in part.items()})


def selector(gen, graph, **more):
    if graph is None:
        fields = {0: b"rvsel001", 1: 1, 2: ID, 8: CHUNKS}
    else:
        fields = {0: b"rvsel001", 1: 1, 2: ID, 3: gen, 4: 2 - gen % 2, 5: 256, 6: crc32c(graph), 8: CHUNKS}
    return pack(512, {**fields, **{int(k[1:]): v for k, v in more.items()}}, seal=True)


HEADER = pack(512, {0: b"rvarea02", 1: CHUNKS, 2: ID, 3: 2}, seal=True)
WEB = {**row(64 + 2 * 64, 1, 2, 1024, 2, *name2("web"), 0, 0, 2, 2, 1024, 0, 2, 3, 1, 10), 64 + 128 + 23: 0x030000005652,
       64 + 128 + 24: 2, 64 + 128 + 25: 1}
LAN = row(4160, 3, *name2("lan"))
BOUND = row(6272, 2, 5, 1024, *name2("web-disk"))
G1 = bank(head(1, 1, [0] * 6))
G2 = bank(head(2, 4, [1, 1, 0, 0, 1, 0]), WEB, LAN, BOUND)
G3 = bank(head(3, 4, [1, 1, 0, 0, 0, 0], w12=2, w14=8, w21=1), row(24, 6, 1, 1024, 2, *name2("web-disk")),
          {**WEB, 64 + 128 + 8: 0, 64 + 128 + 9: 0, 64 + 128 + 10: 0}, LAN)


def hidden(role, sectors, image, number, peer):
    return pack(512, {0: b"rvvolume", 1: sectors, 4: role, 5: image, 6: ID, 7: number, 8: peer}, seal=True)


def public(sectors, text):
    return pack(512, row(0, b"rvvolume", sectors, *name2(text)))


# An image, ID 9, with the state in volume 6, 1 MiB more than the 1024 MiB of memory, and the root in volume 7.
STATE = 1025 * 2048
IMAGE = {**row(7296, 9, *name2("base"), 1, *name2("web"), 2, 6, 7, 2, STATE, 1024, 1024, 2, 1), 7296 + 16: 1}
G4 = bank(head(4, 10, [1, 1, 0, 0, 1, 1]), WEB, LAN, BOUND, IMAGE)
WEB_DISK = {5: public(1024, "web-disk")}
PAIR = {6: hidden(1, STATE, 9, 6, 7), 7: hidden(2, 1024, 9, 7, 6)}


def lay(disk, gen, graph, records, header=HEADER, select=None):
    """Makes `disk` an area with this generation selected, and nothing of an older one."""
    start = partition_start(disk)
    with open(disk, "r+b") as f:
        f.seek(start * SECTOR)
        f.write(bytes(1024 * SECTOR))
        for sector, data in [(0, header), (1, select or selector(gen, graph))] + [(TABLE + v, r) for v, r in records.items()] \
                + ([(192 if gen % 2 else 448, graph)] if graph else []):
            f.seek((start + sector) * SECTOR)
            f.write(data)


def poke(disk, sector, data):
    with open(disk, "r+b") as f:
        f.seek((partition_start(disk) + sector) * SECTOR)
        f.write(data)


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


def run_inventory(*args, why=None):
    """Runs inventory.py. With `why`, it has to refuse, and to say just this."""
    proc = subprocess.run([sys.executable, INVENTORY_PY, *args], capture_output=True, text=True)
    if why is None:
        assert proc.returncode == 0, f"inventory.py {args}: {proc.stderr}"
        return proc.stdout
    assert proc.returncode == 1 and proc.stderr.strip() == "inventory.py: " + why, f"inventory.py {args}: not {why!r}: {proc.stdout}{proc.stderr}"
    return ""


def golden():
    for what, data, start in (("header", HEADER, "3f064525b1cdc33d"), ("selector-empty", selector(0, None), "dafd756d7cd82f93"),
                              ("bank-1", G1, "75c9202c2840d08c"), ("selector-1", selector(1, G1), "f1889a79a628a5ca"),
                              ("bank-2", G2, "a23a03065ed499b2"), ("selector-2", selector(2, G2), "403685082f8c66f0"),
                              ("bank-3", G3, "26247cb4014b2bc8"), ("selector-3", selector(3, G3), "cb111b40da8fb644"),
                              ("hidden", hidden(1, 4096, 9, 6, 7), "14ca98282d97959b")):
        assert hashlib.sha256(data).hexdigest().startswith(start), what


def inventories(tmp):
    golden()
    disk = os.path.join(tmp, "next.img")
    run_vol("make", disk, "90")
    run_inventory("check", disk, why="the header is not one of an area of 0.2")

    # What `format --v2` makes is an empty inventory, in just two sectors; and it is not made twice.
    blank = os.path.join(tmp, "blank.img")
    run_vol("make", blank, "80")
    run_vol("format", blank, "--v2")
    assert "generation 0" in run_inventory("check", blank)
    start = partition_start(blank)
    with open(blank, "rb") as f:
        f.seek(start * SECTOR)
        first = f.read(1024 * SECTOR)
    ident, chunks = struct.unpack_from("<QQ", first, 8)[::-1]
    assert first[:512] == pack(512, {0: b"rvarea02", 1: chunks, 2: ident, 3: 2}, seal=True)
    assert first[512:1024] == pack(512, {0: b"rvsel001", 1: 1, 2: ident, 8: chunks}, seal=True)
    assert not any(first[1024:])
    was = digest(blank)
    run_vol("format", blank, "--v2", expect_ok=False)
    run_vol("format", blank, expect_ok=False)
    assert digest(blank) == was
    old = os.path.join(tmp, "old.img")
    run_vol("make", old, "80")
    run_vol("format", old)
    run_inventory("check", old, why="it is an area of 0.1, which has no inventory")

    # Good ones, and what the commands for volumes make of them.
    lay(disk, 1, G1, {})
    run_inventory("check", disk)
    lay(disk, 2, G2, WEB_DISK)
    assert "machine 2: web, ID 1, 1024 MiB, 2 processors, disk volume 5, ordinary" in run_inventory("list", disk)
    assert run_vol("find", disk, "web-disk").stdout.strip() == b"5"
    assert run_vol("read", disk, "5").stdout == bytes(1024 * SECTOR)
    raw = os.path.join(tmp, "new.raw")
    with open(raw, "wb") as f:
        f.write(b"x" * SECTOR)
    was = digest(disk)
    run_vol("import", disk, "9", raw, expect_ok=False)
    assert digest(disk) == was
    # A volume that is to be removed may be there or not, and either way nobody can name it.
    for there in (WEB_DISK, {}):
        lay(disk, 3, G3, there)
        assert "pending: CLEAN, job 0, phase 8, volumes 5" in run_inventory("check", disk)
        run_vol("read", disk, "5", expect_ok=False)
    # Hidden volumes are there for the check, but not to read by number, nor in a list.
    lay(disk, 4, G4, WEB_DISK | PAIR)
    said = run_inventory("list", disk)
    assert "3 volumes, 2 of them hidden" in said and "volume 6" not in said and "volume 7" not in said
    run_vol("read", disk, "6", expect_ok=False)
    run_vol("read", disk, "7", "0", "1", expect_ok=False)
    assert "volume 6" not in run_vol("check", disk).stdout.decode()

    # What is damaged stays closed, whatever else is good; and the other bank is never taken instead.
    def bad(why, gen=4, graph=G4, records=WEB_DISK | PAIR, **more):
        lay(disk, gen, graph, records, **more)
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            for done in [pool.submit(run_inventory, "check", disk, why=why), pool.submit(run_vol, "check", disk, expect_ok=False),
                         pool.submit(run_vol, "read", disk, "5", expect_ok=False)]:
                done.result()

    bad("the header's CRC is wrong", header=HEADER[:100] + b"\1" + HEADER[101:])
    bad("the selector is none", select=bytes(512))
    good = selector(4, G4)
    bad("the selector's CRC is wrong", select=good[:200] + b"\1" + good[201:])
    bad("the selector has what it can't have", select=selector(4, G4, w7=1))
    bad("the selector is of another area", select=selector(4, G4, w2=ID + 1))
    bad("the selector is of another area", select=selector(4, G4, w8=CHUNKS + 1))
    bad("the selector is neither empty nor of a generation", select=selector(4, G4, w3=0))
    bad("the selector names no bank that this generation can be in", select=selector(4, G4, w4=1))
    bad("the selector names no bank that this generation can be in", select=selector(4, G4, w5=255))
    bad("the bank is not the one that was selected", select=selector(4, G4, w6=1))
    bad("the bank is not of this area and generation", select=selector(6, G4))
    lay(disk, 3, bank(head(3, 4, [1, 1, 0, 0, 1, 0]), WEB, LAN, BOUND), WEB_DISK)
    run_inventory("check", disk)
    poke(disk, 448, G2)
    poke(disk, 192, b"\0" * 512)
    run_inventory("check", disk, why="the bank is not the one that was selected")

    # What a bank can't say, in a bank that is well sealed.
    def says(why, records=WEB_DISK | PAIR, **words):
        graph = bytearray(G4)
        for at, v in words.items():
            graph[int(at[1:]) * 8:int(at[1:]) * 8 + 8] = struct.pack("<Q", v)
        bad(why, graph=bytes(graph), records=records)

    says("machine 1 is in another slot's place", w193=3)
    says("the head's counts are not those of the rows", w5=2)
    says("binding 0 has something after its last field", w6277=1)
    says("ID 2 is there twice", w4160=2)
    says("image 0 has an ID that was not given yet", w4=9)
    says("machine 1 has a volume that is not there", w201=4)
    says("machine 1 has a volume that is not there", w202=1025)
    says("machine 1 has no such switch", w205=5)
    says("machine 1 is suspended without an image, or the other way round", w198=1)
    says("the bank has something after its last row", w16383=1)
    says("no operation is pending and something is said of one", w24=9)
    says("volume 5 is referred to twice", w7303=5)
    says("image 9 seals a machine that does not say so", w7313=1)
    says("image 9 has a size that none can have", w7306=4096)
    says("image 9 has a size that none can have", w7308=15361, w7306=15362 * 2048)
    says("image 9 has a size that none can have", w7309=65)
    says("image 9 has a size that none can have", w7310=2)
    says("image 9 is malformed", w7305=0)
    says("image 9 is malformed", w7307=0)
    says("image 9 is malformed", w7312=2)
    # Whose image it is: machine 1 suspended by it (its words are 192 on, the image's 7296 on), and what must not be then.
    sealed_ = dict(w198=1, w199=9, w7313=1)
    lay(disk, 4, bank(head(4, 10, [1, 1, 0, 0, 1, 1]), WEB, LAN, BOUND, IMAGE, {198: 1, 199: 9, 7313: 1}), WEB_DISK | PAIR)
    assert "disk volume 5, suspended" in run_inventory("list", disk)
    says("machine 1 has an image that is not its own", w198=1, w199=9)
    says("machine 1 has an image that is not its own", **sealed_ | dict(w7299=2))
    says("machine 1 is not as large as its image", **sealed_ | dict(w194=2048))
    says("machine 1 is not as large as its image", **sealed_ | dict(w195=3))
    says("machine 1 is suspended and has another disk than it had", **sealed_ | dict(w7305=4))
    says("machine 1 is suspended and has another disk than it had", **sealed_ | dict(w200=0, w201=0, w202=0))
    says("machine 1 is for branches only, and has a disk or an image without a root", **sealed_ | dict(w198=2))
    bare = dict(w200=0, w201=0, w202=0)
    lay(disk, 4, bank(head(4, 10, [1, 1, 0, 0, 1, 1]), {**WEB, 200: 0, 201: 0, 202: 0}, LAN, BOUND, IMAGE, {198: 2, 199: 9, 7313: 1}), WEB_DISK | PAIR)
    assert "disk none, branch only" in run_inventory("list", disk)
    says("machine 1 is for branches only, and has a disk or an image without a root", **sealed_ | bare | dict(w198=2, w7304=128, w7305=0, w7307=0))
    says("volume 6 is referred to twice", w12=1, w20=9, w21=1, w24=7, w25=2, w26=4096, w27=9, w30=7)
    says("binding 2 refers to volume 8, which is not there", records=PAIR, w6273=8)

    # And of the machines' network: the same inventories as ratvisor's own code gets, and what each is comes from neither.
    base, cases = {}, []
    with open(os.path.join(HERE, "regress", "graphs.txt")) as f:
        for line in f:
            if line.strip() and line[0] != "#":
                what, *rest = line.split()
                words = {int(k): int(v, 0) for k, v in (word.split("=") for word in rest[what != "base":])}
                if what == "base":
                    base |= words
                else:
                    cases.append((what == "good", rest[0], bank(base, words)))
    assert len(cases) > 50 and len({name for _, name, _ in cases}) == len(cases) and len({graph for _, _, graph in cases}) == len(cases)
    for good_, name, graph in cases:
        try:
            inventory.Graph(graph, ID, 1)
            assert good_, f"{name}: taken for good"
        except inventory.Damaged as why:
            assert not good_, f"{name}: {why}"

    # What the volumes are not.
    bad("the root of image 9 refers to volume 7, which is not there", records=WEB_DISK | {6: PAIR[6]})
    bad("volume 5 is not what binding 2 says", records=PAIR | {5: public(1024, "web-disc")})
    bad("volume 5 is not what binding 2 says", records=PAIR | {5: public(1025, "web-disk")})
    bad("volume 7 is not what the root of image 9 says", records=WEB_DISK | {6: PAIR[6], 7: hidden(2, 1024, 8, 7, 6)})
    bad("volume 8 is hidden, and nothing refers to it", records=WEB_DISK | PAIR | {8: hidden(1, 4096, 9, 8, 7)})
    bad("volume 6's record is malformed", records=WEB_DISK | PAIR | {6: PAIR[6][:-1] + b"\1"})
    bad("two volumes have the same name", records=WEB_DISK | PAIR | {9: public(8, "web-disk")})

    # Repair: only from the same area and generation, only into a new file, and never when the file doesn't say what it is.
    backup, new = os.path.join(tmp, "backup.img"), os.path.join(tmp, "repaired.img")
    lay(disk, 4, G4, WEB_DISK | PAIR)
    subprocess.run(["cp", disk, backup], check=True)
    whole = digest(backup)
    for sectors in ([0], [1], [448], [0, 448], [0, 1]):
        lay(disk, 4, G4, WEB_DISK | PAIR)
        for sector in sectors:
            poke(disk, sector, b"\x55" * SECTOR)
        was = digest(disk)
        run_inventory("repair", disk, backup, new)
        assert digest(new) == whole and digest(disk) == was and digest(backup) == whole, sectors
        run_inventory("repair", disk, backup, new, why=f"{new} is there already")
        os.unlink(new)

    def hopeless(why):
        was = digest(disk)
        run_inventory("repair", disk, backup, new, why=why)
        assert not os.path.exists(new) and digest(disk) == was and digest(backup) == whole

    lay(disk, 4, G4, WEB_DISK | PAIR)
    poke(disk, 1, bytes(SECTOR))
    poke(disk, 448, bytes(SECTOR))
    hopeless("nothing in the file says that it is of the backup's area and generation")
    G5 = bank(head(5, 10, [1, 1, 0, 0, 1, 1]), WEB, LAN, BOUND, IMAGE)
    poke(disk, 448, G4)
    poke(disk, 192, G5)
    hopeless("the file has a bank of generation 5, which is later than the backup's")
    lay(disk, 5, G5, WEB_DISK | PAIR)
    poke(disk, 0, bytes(SECTOR))
    hopeless("the selector is good, and is not the backup's: the backup is of another area or generation")
    lay(disk, 4, G4, WEB_DISK | PAIR, header=pack(512, {0: b"rvarea02", 1: CHUNKS, 2: ID + 1, 3: 2}, seal=True))
    hopeless("the backup is of another area")
    # The volumes have to be what the inventory of the backup says: it is no use for others.
    lay(disk, 4, G4, WEB_DISK)
    poke(disk, 0, bytes(SECTOR))
    hopeless("the state of image 9 refers to volume 6, which is not there")
    lay(disk, 4, G4, PAIR)
    was = digest(disk)
    run_inventory("repair", backup, disk, new, why="binding 2 refers to volume 5, which is not there")
    assert not os.path.exists(new) and digest(disk) == was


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

        inventories(tmp)

    print("test-volumes.py: all checks passed")


if __name__ == "__main__":
    main()
