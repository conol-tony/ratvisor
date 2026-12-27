#!/usr/bin/env python3
"""Makes and checks files with a partition for ratvisor's volumes, from outside of ratvisor. It reads the
format by VOLUMES.md, not by ratvisor's code, so that the one is a check of the other.

usage: volumes.py make FILE MIB              a new file: a GPT with a partition for volumes, all zeros
       volumes.py format FILE [--v2]         makes the partition ready, if its start is all zeros: for 0.1, or with
                                             an empty inventory (docs/INVENTORY.md)
       volumes.py check FILE                 checks the area, and lists the volumes
       volumes.py name FILE VOLUME           prints the volume's name (empty if nameless)
       volumes.py find FILE NAME             prints the lowest volume number carrying NAME
       volumes.py read FILE VOLUME [SECTOR COUNT]    the volume's bytes (by number or name), to standard output
       volumes.py import FILE VOLUME IMAGE [NAME]    a new volume with the content of a raw image (and optional name)

FILE is a file, for QEMU. A real drive is refused. Of an area with an inventory, all of that is checked first
(inventory.py); its hidden volumes are not there for these commands, and nothing is imported into it."""
import os, struct, subprocess, sys

GUID = "72617476-6973-6f72-8000-000000000040"
AREA, AREA_NEXT, VOLUME = b"rvolumes", b"rvarea02", b"rvvolume"
VOLUMES, MAP_ENTRIES, CHUNK = 128, 65536, 512
TABLE, MAPS, DATA = 64, 1024, 132096
SECTOR = 512
NAME_OFFSET, NAME_BYTES, NAME_MAX = 16, 16, 15


def stop(text):
    sys.exit("volumes.py: " + text)


def is_uint(text):
    return text.isascii() and text.isdigit()


def is_lower(b):
    return 97 <= b <= 122


def is_name_char(b):
    return is_lower(b) or (48 <= b <= 57) or b == 45


def validate_name(name):
    """Validates a non-empty volume name (1-15 bytes: a-z, then a-z/0-9/'-') and returns its 16-byte zero-padded form."""
    try:
        raw = name.encode("ascii")
    except UnicodeEncodeError:
        stop(f"invalid volume name {name!r}: must be lowercase ASCII")
    if not 1 <= len(raw) <= NAME_MAX:
        stop(f"invalid volume name {name!r}: length must be 1 to {NAME_MAX} bytes")
    if not is_lower(raw[0]) or not all(is_name_char(b) for b in raw[1:]):
        stop(f"invalid volume name {name!r}: must start with a-z and contain only a-z, 0-9 or '-'")
    return raw.ljust(NAME_BYTES, b"\0")


def decode_name(raw, vol, strict=False):
    """Decodes the 16-byte name field (words 2-3) of volume `vol`'s record sector.
    When `strict` is True (`check`), a malformed field fails; otherwise it is treated as nameless."""
    if len(raw) != NAME_BYTES:
        if strict:
            stop(f"volume {vol} has a truncated name field")
        return ""
    if raw == bytes(NAME_BYTES):
        return ""
    if raw[NAME_MAX] != 0:
        if strict:
            stop(f"volume {vol} has a malformed name: byte 15 is non-zero")
        return ""
    end = raw.index(0)
    if end == 0 or any(b != 0 for b in raw[end:]):
        if strict:
            stop(f"volume {vol} has a malformed name: not zero-padded")
        return ""
    if not is_lower(raw[0]) or not all(is_name_char(b) for b in raw[1:end]):
        if strict:
            stop(f"volume {vol} has a malformed name: invalid characters")
        return ""
    return raw[:end].decode("ascii")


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

    def sync(self):
        self.file.flush()
        os.fsync(self.file.fileno())


def load_inventory(area):
    """The same as `load` says, of an area of 0.2: the public volumes only, after a check of everything."""
    import inventory
    try:
        it = inventory.Inventory(area)
    except inventory.Damaged as why:
        stop(str(why))
    refs = {entry - 1: n for entry, n in it.refs.items()}
    return it.chunks, {v: (r["sectors"], r["table"], r["name"]) for v, r in it.public().items()}, refs


def load(area, strict=False):
    """The volumes: how many chunks there are, each volume's size, map and name, and what leads to each chunk."""
    first = area.read(0, 1)
    if first[:8] == AREA_NEXT:
        return load_inventory(area)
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
        if size > MAP_ENTRIES * CHUNK:
            stop(f"volume {v} has {size} sectors")
        vname = decode_name(record[NAME_OFFSET:NAME_OFFSET + NAME_BYTES], v, strict=strict)
        table = struct.unpack(f"<{MAP_ENTRIES}Q", area.read(MAPS + v * 1024, 1024))
        for at, entry in enumerate(table):
            if entry > chunks:
                stop(f"volume {v}'s map leads out of the area at {at}")
            if entry:
                refs[entry - 1] = refs.get(entry - 1, 0) + 1
        volumes[v] = (size, table, vname)
    return chunks, volumes, refs


def find_by_name(volumes, vol_name):
    """Returns the lowest volume number carrying `vol_name`, or None if none does."""
    validate_name(vol_name)
    for v in range(VOLUMES):
        if v in volumes and volumes[v][2] == vol_name:
            return v
    return None


def resolve_vol(volumes, spec):
    """Resolves a volume specifier (a decimal volume number or a valid volume name)."""
    if is_uint(spec):
        return int(spec)
    vol = find_by_name(volumes, spec)
    if vol is None:
        stop(f"there is no volume named {spec}")
    return vol


def content(area, volumes, vol, sector, count):
    """Yields the volume's bytes from `sector` on."""
    if vol not in volumes:
        stop(f"there is no volume {vol}")
    size, table, _ = volumes[vol]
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


def format_(name, inventory=False):
    area = Area(name, write=True)
    chunks = min((area.sectors - DATA) // CHUNK, 1 << 22)   # ratvisor has counts for 1 TiB
    if chunks < 1 or area.read(0, 192).count(0) != 192 * SECTOR:
        stop("the partition is too small, or not empty")
    if inventory:
        # The selector comes first: a header of 0.2 never stands before what it leads to.
        from inventory import empty_selector, header_of
        ident = struct.unpack("<Q", os.urandom(7) + b"\1")[0]
        area.write(1, empty_selector(ident, chunks))
        area.sync()
        area.write(0, header_of(ident, chunks))
        area.sync()
        return
    area.write(0, (AREA + struct.pack("<Q", chunks) + (os.urandom(7) + b"\1")).ljust(SECTOR, b"\0"))


def check(name):
    area = Area(name)
    chunks, volumes, refs = load(area, strict=True)
    seen_names = {}
    for v, (_, _, vname) in volumes.items():
        if vname:
            if vname in seen_names:
                stop(f"duplicate volume name {vname!r} on volumes {seen_names[vname]} and {v}")
            seen_names[vname] = v
    print(f"area: {area.sectors} sectors, {chunks} chunks, {len(refs)} in use")
    for v, (size, table, vname) in volumes.items():
        used = [entry for entry in table if entry]
        shared = sum(refs[entry - 1] > 1 for entry in used)
        label = f" ({vname})" if vname else ""
        print(f"volume {v}{label}: {size} sectors, {len(used)} chunks, {shared} of them shared")


def put(name, vol, image, vol_name=None):
    area = Area(name, write=True)
    if area.read(0, 1)[:8] == AREA_NEXT:
        stop("the area has an inventory; only ratvisor makes volumes there")
    chunks, volumes, refs = load(area)
    if not 0 <= vol < VOLUMES or vol in volumes:
        stop(f"{vol} is no free number")
    encoded_name = bytes(NAME_BYTES)
    if vol_name is not None:
        encoded_name = validate_name(vol_name)
        existing = find_by_name(volumes, vol_name)
        if existing is not None:
            stop(f"volume name {vol_name!r} is already used by volume {existing}")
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
    area.sync()
    area.write(TABLE + vol, (VOLUME + struct.pack("<Q", size) + encoded_name).ljust(SECTOR, b"\0"))
    label = f" ({vol_name})" if vol_name is not None else ""
    print(f"volume {vol}{label}: {size} sectors, {sum(1 for e in table if e)} chunks")


def main(args):
    match args:
        case ["make", name, mib] if is_uint(mib) and int(mib) >= 66:
            make(name, int(mib))
        case ["format", name]:
            format_(name)
        case ["format", name, "--v2"]:
            format_(name, inventory=True)
        case ["check", name]:
            check(name)
        case ["name", name, vol] if is_uint(vol):
            area = Area(name)
            volumes = load(area)[1]
            v = int(vol)
            if v not in volumes:
                stop(f"there is no volume {v}")
            vname = volumes[v][2]
            if vname:
                print(vname)
        case ["find", name, vol_name]:
            area = Area(name)
            volumes = load(area)[1]
            vol = find_by_name(volumes, vol_name)
            if vol is None:
                stop(f"there is no volume named {vol_name}")
            print(vol)
        case ["read", name, vol_spec, *rest] if len(rest) in (0, 2) and all(is_uint(x) for x in rest):
            area = Area(name)
            volumes = load(area)[1]
            vol = resolve_vol(volumes, vol_spec)
            sector, count = map(int, rest) if rest else (0, volumes.get(vol, (0,))[0])
            for part in content(area, volumes, vol, sector, count):
                sys.stdout.buffer.write(part)
        case ["import", name, vol, image] if is_uint(vol):
            put(name, int(vol), image)
        case ["import", name, vol, image, vol_name] if is_uint(vol):
            put(name, int(vol), image, vol_name)
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
