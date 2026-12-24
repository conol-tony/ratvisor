#!/usr/bin/env python3
"""Makes and checks files with a partition for ratvisor's volumes, from outside of ratvisor. It reads the
format by VOLUMES.md, not by ratvisor's code, so that the one is a check of the other.

usage: volumes.py make FILE MIB              a new file: a GPT with a partition for volumes, all zeros
       volumes.py format FILE                makes the partition ready, if its start is all zeros
       volumes.py check FILE                 checks the area, and lists the volumes
       volumes.py read FILE VOLUME [SECTOR COUNT]    the volume's bytes, to standard output
       volumes.py import FILE VOLUME IMAGE   a new volume with the content of a raw image

FILE is a file, for QEMU. A real drive is refused."""
import os, struct, subprocess, sys

GUID = "72617476-6973-6f72-8000-000000000040"
AREA, VOLUME = b"rvolumes", b"rvvolume"
VOLUMES, MAP_ENTRIES, CHUNK = 128, 65536, 512
TABLE, MAPS, DATA = 64, 1024, 132096
SECTOR = 512


def stop(text):
    sys.exit("volumes.py: " + text)


class Area:
    """The partition with the area's GUID, in a file."""

    def __init__(self, name, write=False):
        if not os.path.isfile(name):
            stop(f"{name} is not a file")
        self.file = open(name, "r+b" if write else "rb")
        self.file.seek(SECTOR)
        head = self.file.read(SECTOR)
        if head[:8] != b"EFI PART":
            stop(f"{name} has no GPT")
        table, count, size = struct.unpack_from("<QII", head, 72)
        want = bytes.fromhex("76746172" "7369" "726f" "8000" "000000000040")
        for n in range(count):
            self.file.seek(table * SECTOR + n * size)
            entry = self.file.read(size)
            if entry[16:32] == want:
                self.start, last = struct.unpack_from("<QQ", entry, 32)
                self.sectors = last + 1 - self.start
                return
        stop(f"{name} has no partition with the GUID {GUID}")

    def read(self, sector, count):
        if sector + count > self.sectors:
            stop(f"sector {sector} is not in the area")
        self.file.seek((self.start + sector) * SECTOR)
        return self.file.read(count * SECTOR)

    def write(self, sector, data):
        if len(data) % SECTOR or sector + len(data) // SECTOR > self.sectors:
            stop("a write that does not fit the area")
        self.file.seek((self.start + sector) * SECTOR)
        self.file.write(data)


def load(area):
    """The volumes: how many chunks there are, each volume's size and map, and what leads to each chunk."""
    first = area.read(0, 1)
    if first[:8] != AREA:
        stop("the partition holds no volumes")
    chunks = struct.unpack_from("<Q", first, 8)[0]
    if DATA + chunks * CHUNK > area.sectors:
        stop(f"the area has no room for its {chunks} chunks")
    volumes, refs = {}, {}
    for v in range(VOLUMES):
        record = area.read(TABLE + v, 1)
        if record[:8] != VOLUME:
            continue
        size = struct.unpack_from("<Q", record, 8)[0]
        if not 1 <= size <= MAP_ENTRIES * CHUNK:
            stop(f"volume {v} has {size} sectors")
        table = struct.unpack(f"<{MAP_ENTRIES}Q", area.read(MAPS + v * 1024, 1024))
        for at, entry in enumerate(table):
            if entry > chunks:
                stop(f"volume {v}'s map leads out of the area at {at}")
            if entry:
                refs[entry - 1] = refs.get(entry - 1, 0) + 1
        volumes[v] = (size, table)
    return chunks, volumes, refs


def content(area, volumes, vol, sector, count):
    """Yields the volume's bytes from `sector` on."""
    if vol not in volumes:
        stop(f"there is no volume {vol}")
    size, table = volumes[vol]
    if sector + count > size:
        stop(f"volume {vol} has {size} sectors")
    while count:
        part = min(count, CHUNK - sector % CHUNK)
        entry = table[sector // CHUNK]
        yield area.read(DATA + (entry - 1) * CHUNK + sector % CHUNK, part) if entry else bytes(part * SECTOR)
        sector, count = sector + part, count - part


def make(name, mib):
    if os.path.exists(name):
        stop(f"{name} is there already")
    with open(name, "xb") as file:
        file.truncate((mib + 2) * 1048576)
    script = f'label: gpt\nstart=2048, size={mib * 2048 - 2048}, type=linux, uuid={GUID}, name="ratvisor volumes"\n'
    subprocess.run(["sfdisk", "-q", name], input=script, text=True, check=True)


def format_(name):
    area = Area(name, write=True)
    chunks = min((area.sectors - DATA) // CHUNK, 1 << 22)   # ratvisor has counts for 1 TiB
    if chunks < 1 or area.read(0, 192).count(0) != 192 * SECTOR:
        stop("the partition is too small, or not empty")
    area.write(0, (AREA + struct.pack("<Q", chunks) + (os.urandom(7) + b"\1")).ljust(SECTOR, b"\0"))


def check(name):
    area = Area(name)
    chunks, volumes, refs = load(area)
    print(f"area: {area.sectors} sectors, {chunks} chunks, {len(refs)} in use")
    for v, (size, table) in volumes.items():
        used = [entry for entry in table if entry]
        shared = sum(refs[entry - 1] > 1 for entry in used)
        print(f"volume {v}: {size} sectors, {len(used)} chunks, {shared} of them shared")


def put(name, vol, image):
    area = Area(name, write=True)
    chunks, volumes, refs = load(area)
    if not 0 <= vol < VOLUMES or vol in volumes:
        stop(f"{vol} is no free number")
    size = os.path.getsize(image) // SECTOR
    if os.path.getsize(image) % SECTOR or not 1 <= size <= MAP_ENTRIES * CHUNK:
        stop(f"{image} cannot be a volume")
    free = (p for p in range(chunks) if p not in refs)
    table = [0] * MAP_ENTRIES
    with open(image, "rb") as file:
        for at in range((size + CHUNK - 1) // CHUNK):
            data = file.read(CHUNK * SECTOR)
            if data.count(0) == len(data):
                continue
            p = next(free, None)
            if p is None:
                stop("the area is full; the volume was not made")
            area.write(DATA + p * CHUNK, data.ljust(CHUNK * SECTOR, b"\0"))
            table[at] = p + 1
    area.write(MAPS + vol * 1024, struct.pack(f"<{MAP_ENTRIES}Q", *table))
    area.file.flush()
    os.fsync(area.file.fileno())
    area.write(TABLE + vol, (VOLUME + struct.pack("<Q", size)).ljust(SECTOR, b"\0"))
    print(f"volume {vol}: {size} sectors, {sum(1 for e in table if e)} chunks")


def main(args):
    match args:
        case ["make", name, mib] if mib.isdigit() and int(mib) >= 66:
            make(name, int(mib))
        case ["format", name]:
            format_(name)
        case ["check", name]:
            check(name)
        case ["read", name, vol, *rest] if len(rest) in (0, 2):
            area = Area(name)
            volumes = load(area)[1]
            sector, count = map(int, rest) if rest else (0, volumes.get(int(vol), (0,))[0])
            for part in content(area, volumes, int(vol), sector, count):
                sys.stdout.buffer.write(part)
        case ["import", name, vol, image]:
            put(name, int(vol), image)
        case _:
            sys.exit(__doc__)


main(sys.argv[1:])
