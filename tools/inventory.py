#!/usr/bin/env python3
"""Lists and checks the inventory of an area of 0.2 in a file, and repairs a copy of one. It reads the format by
docs/INVENTORY.md, not by ratvisor's code, so that the one is a check of the other.

usage: inventory.py check FILE               checks all of it, and says in one line what there is
       inventory.py list FILE                the same, and lists machines, switches, volumes and images
       inventory.py repair FILE BACKUP NEW   a new file NEW: FILE with the header, selector and bank of BACKUP
       inventory.py demo RUN_DIR [--usb] [PART...]   shows in QEMU what ratvisor does with one (tools/inventory-demo.py)

FILE, BACKUP and NEW are files, for QEMU or copies of a drive. A real drive is refused. Neither FILE nor BACKUP is changed.
`repair` takes nothing but a BACKUP that is all good, and is of the same area and the same generation as FILE as far as
FILE still says; if FILE doesn't say it, there is no repair. It never makes an empty inventory."""
import os, shutil, struct, sys

sys.dont_write_bytecode = True
import volumes
from volumes import CHUNK, DATA, MAPS, SECTOR, TABLE, VOLUME, VOLUMES

HEADER, SELECTOR, GRAPH = b"rvarea02", b"rvsel001", b"rvgraph1"
BANK = 256
TARGETS = {1: "public", 2: "state", 3: "root"}
# The card of slot 0, and of ratvisor as the router, first byte lowest: 02:72:61:74:76:30 and 02:72:61:74:76:01.
CARD, ROUTER = 0x307674617202, 0x017674617202
# The first half of a slot's partition's GUID, 76746172-7369-726f, as the partition table has its bytes; the other half has the slot in the last.
PARTITION = struct.unpack("<Q", bytes.fromhex("767461727369726f"))[0]
OPERATIONS = {0: None, 1: "BUILD", 2: "CLEAN"}


class Damaged(Exception):
    """The inventory can't be used, and why."""


def need(ok, why):
    if not ok:
        raise Damaged(why)


CRCS = []
for _n in range(256):
    for _ in range(8):
        _n = _n >> 1 ^ (0x82f63b78 if _n & 1 else 0)
    CRCS.append(_n)


def crc(data):
    """CRC32C."""
    c = 0xffffffff
    for byte in data:
        c = CRCS[(c ^ byte) & 255] ^ c >> 8
    return c ^ 0xffffffff


def words(data):
    return struct.unpack(f"<{len(data) // 8}Q", data)


def sealed(put):
    """A sector with these words (by number), and its CRC in word 63."""
    sector = bytearray(SECTOR)
    for at, word in put.items():
        sector[at * 8:at * 8 + 8] = word if isinstance(word, bytes) else struct.pack("<Q", word)
    sector[504:] = struct.pack("<Q", crc(sector))
    return bytes(sector)


def seal_good(sector):
    return words(sector)[63] == crc(sector[:504] + bytes(8))


def header_of(area, chunks):
    return sealed({0: HEADER, 1: chunks, 2: area, 3: 2})


def empty_selector(area, chunks):
    return sealed({0: SELECTOR, 1: 1, 2: area, 8: chunks})


def name_of(two, what, empty=False):
    raw = struct.pack("<2Q", *two)
    if raw == bytes(16):
        need(empty, f"{what} has no name")
        return ""
    end = raw.find(0)
    need(1 <= end <= 15 and not any(raw[end:]) and volumes.is_lower(raw[0])
         and all(volumes.is_name_char(b) for b in raw[1:end]), f"{what} has a malformed name")
    return raw[:end].decode("ascii")


def read_header(sector):
    """The area's ID and chunks."""
    need(sector[:8] != volumes.AREA, "it is an area of 0.1, which has no inventory")
    need(sector[:8] == HEADER, "the header is not one of an area of 0.2")
    w = words(sector)
    need(seal_good(sector), "the header's CRC is wrong")
    need(w[2] != 0 and w[3] == 2 and not any(w[4:63]), "the header has what it can't have")
    need(1 <= w[1] <= 1 << 24, "the header has no possible number of chunks")
    return w[2], w[1]


def read_selector(sector, area, chunks):
    """The generation, its bank's first sector and CRC; the bank is None if nothing was published yet."""
    need(sector[:8] == SELECTOR, "the selector is none")
    w = words(sector)
    need(seal_good(sector), "the selector's CRC is wrong")
    need(w[1] == 1 and w[7] == 0 and not any(w[9:63]), "the selector has what it can't have")
    need(w[2] == area and w[8] == chunks, "the selector is of another area")
    if w[3] == 0:
        need(not any(w[4:7]), "the selector is neither empty nor of a generation")
        return 0, None, 0
    need(w[4] == 2 - w[3] % 2 and w[5] == BANK and w[6] < 1 << 32, "the selector names no bank that this generation can be in")
    return w[3], bank_start(w[3]), w[6]


def bank_start(generation):
    return 192 if generation % 2 else 448


class Graph:
    """What a bank says. All of it is checked against itself here, and against the volumes by `Inventory`."""

    def __init__(self, bank, area, generation):
        w = self.words = words(bank)
        need(bank[:8] == GRAPH and w[1] == 1 and w[2] == area and w[3] == generation, "the bank is not of this area and generation")
        need(w[4] >= 1 and w[11] == 0, "the bank's head has what it can't have")
        self.next, ids = w[4], {}
        self.pending = self.operation(w)
        need(not any(w[15488:]), "the bank has something after its last row")

        def table(what, first, count, long, used):
            found = {}
            for n in range(count):
                row = w[first + n * long:first + (n + 1) * long]
                if row[0] == 0:
                    need(not any(row), f"{what} {n} is no row and not all zeros")
                    continue
                need(not any(row[used:]), f"{what} {n} has something after its last field")
                found[n] = row
            return found

        def stable(what, found):
            for n, row in found.items():
                need(row[0] < self.next, f"{what} {n} has an ID that was not given yet")
                need(row[0] not in ids, f"ID {row[0]} is there twice")
                ids[row[0]] = what

        def once(what, names):
            names = [n for n in names if n]
            need(len(set(names)) == len(names), f"two {what} have the same name")

        machines = table("machine", 64, 64, 64, 28)
        switches = table("switch", 4160, 8, 64, 3)
        gateways = table("gateway", 4672, 16, 64, 6)
        forwards = table("forward", 5696, 64, 8, 4)
        bindings = table("binding", 6272, 128, 8, 5)
        images = table("image", 7296, 128, 64, 18)
        self.uplink = w[6208:6272]
        need(not any(self.uplink[14:]), "the uplink has something after its last field")
        self.counts = tuple(map(len, (machines, switches, gateways, forwards, bindings, images)))
        need(w[5:11] == self.counts, "the head's counts are not those of the rows")
        for what, found in (("machine", machines), ("switch", switches), ("binding", bindings), ("image", images)):
            stable(what, found)
        self.bindings = {r[0]: {"number": r[1], "sectors": r[2], "name": name_of(r[3:5], f"binding {r[0]}", True)} for r in bindings.values()}
        self.switches = {r[0]: name_of(r[1:3], f"switch {r[0]}") for r in switches.values()}
        self.images = {r[0]: self.image(r) for r in images.values()}
        self.machines = {r[0]: self.machine(slot, r) for slot, r in machines.items()}
        once("machines", [m["name"] for m in self.machines.values()])
        once("switches", self.switches.values())
        once("images", [i["name"] for i in self.images.values()])
        taken = [m["volume"] for m in self.machines.values() if m["volume"]]
        need(len(set(taken)) == len(taken), "two machines have the same volume")
        for n, image in self.images.items():
            its = self.machines.get(image["seals"])
            need(not image["seals"] or its and its["image"] == n, f"image {n} seals a machine that does not say so")
        for n, m in self.machines.items():
            if m["mode"] == "ordinary":
                continue
            image = self.images[m["image"]]
            need(image["seals"] == n and image["source"] == n, f"machine {n} has an image that is not its own")
            need((image["memory"], image["processors"]) == (m["memory"], m["processors"]), f"machine {n} is not as large as its image")
            if m["mode"] == "suspended":
                need(m["disk"] != "partition" and (m["volume"], m["sectors"]) == (image["disk"], image["root_sectors"]), f"machine {n} is suspended and has another disk than it had")
            else:
                need(m["disk"] == "none" and image["root"] != 128, f"machine {n} is for branches only, and has a disk or an image without a root")
        lans = set()
        for r in gateways.values():
            need(r[0] in self.switches and r[1] <= 4094 and r[2] < 1 << 32 and r[3] == 24 and r[4] <= 3, "a gateway is malformed")
            need(r[:2] not in lans, "two gateways are of one network")
            lans.add(r[:2])
        ports = set()
        for r in forwards.values():
            need(1 <= r[0] < 65536 and 1 <= r[3] < 65536 and r[1] in self.machines, "a forward is malformed")
            need(r[0] < 40000 and r[0] not in (67, 68), "a forward is of a port that none can have")
            need(r[2] == next(m[25] for m in machines.values() if m[0] == r[1]), "a forward is of another network than its machine is on")
            need(r[0] not in ports, "two forwards are of one port")
            ports.add(r[0])
        self.gateways, self.forwards = gateways, forwards
        need(self.uplink[0] <= 2 and self.uplink[2] <= 8 and all(1 <= v <= 4094 for v in self.uplink[3:3 + self.uplink[2]])
             and not any(self.uplink[3 + self.uplink[2]:11]), "the uplink is malformed")
        need(self.uplink[1] in self.switches if self.uplink[0] else not self.uplink[1], "the uplink has no such switch")
        self.network(machines, switches, gateways, forwards)
        self.owners()

    def network(self, machines, switches, gateways, forwards):
        """What the ports, gateways, forwards and the uplink can be together, as docs/INVENTORY.md says it under `What fits together`."""
        def port(what, access, trunk, count, vlans):
            need(not access or count == 1, f"{what} is an access port and has not one VLAN")
            need(not trunk or count >= 1, f"{what} is a trunk and has no VLAN")
            need(access or trunk or not count, f"{what} has VLANs and no switch")
            need(len(set(vlans)) == count, f"{what} has the same VLAN twice")

        up = self.uplink
        need(up[11] < 1 << 48, "the uplink has no such address")
        port("the uplink", up[0] == 1, up[0] == 2, up[2], up[3:3 + up[2]])
        cards = {n: CARD + (n << 40) for n in range(64)}
        for slot, r in machines.items():
            what = f"machine {r[0]}"
            port(what, r[12] == 2, r[12] == 3, r[14], r[15:15 + r[14]])
            need(r[12] >= 2 or not r[13], f"{what} has a switch and no port in it")
            if r[23]:
                need(r[23] % 4 == 2 and r[23] != ROUTER, f"{what} has an address that is no card's of a machine")
                cards[slot] = r[23]
        need(len(set(cards.values())) == 64 and up[11] not in cards.values(), "two cards have the same address")
        managed, nets = {}, set()
        for r in gateways.values():
            top, net = r[2] >> 24, r[2] >> 8
            need(r[1] >= 1 and r[2] % 256 == 1 and r[2] >> 16 != 0x0ad5
                 and (top == 10 or r[2] >> 20 == 0xac1 or r[2] >> 16 == 0xc0a8), "a gateway has an address or a VLAN that none can have")
            need(net not in nets, "two gateways have the same addresses")
            need(not up[0] or r[4] < 2, "a gateway leads outside through a card that is an uplink")
            nets.add(net)
            managed[r[0], r[1]] = r[4]
        for r in machines.values():
            need(r[12] != 3 or not any((r[13], v) in managed for v in r[15:15 + r[14]]), f"machine {r[0]} is a trunk with a VLAN that has a gateway")
        need(not up[0] or not any((up[1], v) in managed for v in up[3:3 + up[2]]), "the uplink has a VLAN that has a gateway")
        need(not forwards or not up[0], "a forward leads in through a card that is an uplink")
        for f in forwards.values():
            m = next(m for m in machines.values() if m[0] == f[1])
            need(m[12] == 0 or m[12] == 2 and managed.get((m[13], m[15]), 0) >= 2, "a forward leads to a machine that has no way outside")

    def operation(self, w):
        need(w[12] in OPERATIONS, "the head has an unknown operation")
        if w[12] == 0:
            need(not any(w[13:64]), "no operation is pending and something is said of one")
            return None
        need(w[16] <= 64 and w[19] <= 64 and w[21] <= 4 and not any(w[22:24]) and not any(w[56:64]), "the pending operation is malformed")
        need(w[17] + w[18] <= w[4], "the pending operation has IDs that were not given yet")
        targets = []
        for n in range(4):
            t = w[24 + n * 8:32 + n * 8]
            if n >= w[21]:
                need(not any(t), "a target is more than there are")
                continue
            what = f"target {n}"
            need(1 <= t[0] <= VOLUMES and t[1] in TARGETS and 1 <= t[2] <= 1 << 25 and t[7] == 0, f"{what} is malformed")
            if t[1] == 1:
                need(t[6] == 0 and t[3] < w[4], f"{what} is malformed")
            else:
                need(t[3] != 0 and t[3] == w[20] and not any(t[4:6]) and t[6] <= 128, f"{what} is malformed")
            targets.append({"number": t[0] - 1, "kind": t[1], "sectors": t[2], "id": t[3], "name": name_of(t[4:6], what, True), "peer": t[6]})
        return {"kind": OPERATIONS[w[12]], "job": w[13], "phase": w[14], "owner": w[15], "image": w[20], "targets": targets}

    def image(self, r):
        what = f"image {r[0]}"
        need(r[7] < VOLUMES and r[8] <= 128 and r[16] == 1 and (r[8] == 128) == (r[11] == 0) == (r[9] == 0), f"{what} is malformed")
        need(r[14] == 1 and 1 <= r[12] <= 15360 and 1 <= r[13] <= 64 and r[10] == (r[12] + 1) * 2048 and r[11] <= 1 << 25, f"{what} has a size that none can have")
        return {"name": name_of(r[1:3], what), "source": r[3], "source_name": name_of(r[4:6], what, True), "state": r[7], "root": r[8],
                "disk": r[9], "state_sectors": r[10], "root_sectors": r[11], "memory": r[12], "processors": r[13], "seals": r[17]}

    def machine(self, slot, r):
        what = f"machine {r[0]}"
        need(r[1] == slot, f"{what} is in another slot's place")
        need(1 <= r[3] <= 64 and r[2] and r[6] <= 2 and r[8] <= 2 and r[11] <= 1 and r[12] <= 3, f"{what} is malformed")
        need((r[6] == 0) == (r[7] == 0), f"{what} is suspended without an image, or the other way round")
        need(not r[7] or r[7] in self.images, f"{what} has an image that is not there")
        need((r[8] == 2) == (r[9] != 0), f"{what} has a volume and does not say so, or the other way round")
        need(not r[9] or r[9] in self.bindings and self.bindings[r[9]]["sectors"] == r[10], f"{what} has a volume that is not there")
        need(2 <= r[2] <= 1 << 24 and r[2] % 2 == 0 and (r[2] <= 3072 or r[2] % 1024 == 0), f"{what} has a size that none can have")
        need(r[8] == 1 or not any(r[26:28]), f"{what} has a partition's GUID and no partition")
        need(r[8] != 0 or not any(r[9:12]), f"{what} has no disk and something is said of one")
        need(r[8] != 1 or r[10] and r[11] == 1 and r[26:28] == (PARTITION, slot << 56 | 0x80), f"{what} has another partition than its own")
        need(r[8] != 2 or 1 <= r[10] <= 1 << 25, f"{what} has a volume of a size that none can have")
        need(r[24] == slot, f"{what} has another's private network")
        need(r[14] <= 8 and all(1 <= v <= 4094 for v in r[15:15 + r[14]]) and not any(r[15 + r[14]:23]), f"{what} has malformed VLANs")
        need(r[13] in self.switches if r[12] >= 2 else not r[13] or r[13] in self.switches, f"{what} has no such switch")
        need(r[23] < 1 << 48, f"{what} has no such address")
        return {"slot": slot, "memory": r[2], "processors": r[3], "name": name_of(r[4:6], what), "mode": ("ordinary", "suspended", "branch only")[r[6]],
                "image": r[7], "disk": ("none", "partition", "volume")[r[8]], "volume": r[9], "sectors": r[10]}

    def owners(self):
        """Which volume each row refers to: its record. No two refer to the same one, and none to a target."""
        self.owned = {}

        def owns(number, what, *record):
            need(number < VOLUMES, f"{what} refers to what is no volume's number")
            need(number not in self.owned, f"volume {number} is referred to twice")
            self.owned[number] = (what, record)

        area = self.words[2]
        for n, b in self.bindings.items():
            owns(b["number"], f"binding {n}", b["sectors"], b["name"], None)
        for n, i in self.images.items():
            owns(i["state"], f"the state of image {n}", i["state_sectors"], "", (1, n, area, i["state"], i["root"]))
            if i["root"] != 128:
                owns(i["root"], f"the root of image {n}", i["root_sectors"], "", (2, n, area, i["root"], i["state"]))
        self.rows = set(self.owned)
        for t in self.pending["targets"] if self.pending else ():
            hidden = None if t["kind"] == 1 else (t["kind"] - 1, t["id"], area, t["number"], t["peer"])
            owns(t["number"], "the pending operation", t["sectors"], t["name"], hidden)


class Inventory:
    """An area of 0.2 with its volumes, all of it checked."""

    def __init__(self, area):
        self.disk = area
        self.area, self.chunks = read_header(area.read(0, 1))
        need(DATA + self.chunks * CHUNK <= area.sectors, f"the area has no room for its {self.chunks} chunks")
        self.generation, start, total = read_selector(area.read(1, 1), self.area, self.chunks)
        self.graph = None
        if start is not None:
            bank = area.read(start, BANK)
            need(crc(bank) == total, "the bank is not the one that was selected")
            self.graph = Graph(bank, self.area, self.generation)
        self.volumes, self.refs = {}, {}
        for v in range(VOLUMES):
            self.record(v, area.read(TABLE + v, 1))
        for v in self.graph.rows if self.graph else ():
            need(v in self.volumes, f"{self.graph.owned[v][0]} refers to volume {v}, which is not there")
        seen = [r["name"] for r in self.volumes.values() if r["name"]]
        need(len(set(seen)) == len(seen), "two volumes have the same name")

    def record(self, v, sector):
        if sector[:8] != VOLUME:
            return
        w = words(sector)
        need(w[1] <= 1 << 25, f"volume {v} has {w[1]} sectors")
        hidden = None
        if any(w[4:]):
            need(seal_good(sector) and w[4] in (1, 2) and not any(w[2:4]) and not any(w[9:63]), f"volume {v}'s record is malformed")
            hidden = w[4:9]
        name = name_of(w[2:4], f"volume {v}", True)
        owner = self.graph.owned.get(v) if self.graph else None
        if owner:
            need(owner[1] == (w[1], name, hidden), f"volume {v} is not what {owner[0]} says")
        else:
            need(hidden is None, f"volume {v} is hidden, and nothing refers to it")
        table = words(self.disk.read(MAPS + v * 1024, 1024))
        for entry in table:
            need(entry <= self.chunks, f"volume {v}'s map leads out of the area")
            if entry:
                self.refs[entry] = self.refs.get(entry, 0) + 1
        self.volumes[v] = {"sectors": w[1], "name": name, "hidden": hidden, "table": table}

    def public(self):
        """The volumes that one may name: neither hidden ones nor targets of a pending operation."""
        targets = {t["number"] for t in self.graph.pending["targets"]} if self.graph and self.graph.pending else set()
        return {v: r for v, r in self.volumes.items() if not r["hidden"] and v not in targets}


def summary(it):
    g = it.graph
    counts = g.counts if g else (0,) * 6
    print(f"inventory: area {it.area:016x}, generation {it.generation}, {it.chunks} chunks, {len(it.refs)} in use")
    print("  " + ", ".join(f"{n} {what}" for n, what in zip(counts, ("machines", "switches", "gateways", "forwards", "bindings", "images")))
          + f", {len(it.volumes)} volumes, {sum(1 for r in it.volumes.values() if r['hidden'])} of them hidden")
    if g and g.pending:
        p = g.pending
        print(f"  pending: {p['kind']}, job {p['job']}, phase {p['phase']}, volumes {' '.join(str(t['number']) for t in p['targets']) or 'none'}")


def listing(it):
    summary(it)
    g = it.graph
    for v, r in it.public().items():
        print(f"volume {v}: {r['sectors']} sectors {r['name']}".rstrip())
    if not g:
        return
    for n, m in sorted(g.machines.items(), key=lambda e: e[1]["slot"]):
        disk = f"volume {g.bindings[m['volume']]['number']}" if m["volume"] else m["disk"]
        print(f"machine {m['slot']}: {m['name']}, ID {n}, {m['memory']} MiB, {m['processors']} processors, disk {disk}, {m['mode']}")
    for n, s in g.switches.items():
        print(f"switch {s}: ID {n}")
    for n, i in g.images.items():
        print(f"image {i['name']}: ID {n}, of {i['source_name'] or i['source']}, {i['memory']} MiB")


def repair(name, backup, new):
    """Whether FILE is of the backup's generation is asked of what FILE still has: each part that is good has to agree, and the
    generation has to be said by its selector or, if that is damaged, by the bank, with no later one in the other bank."""
    good = Inventory(volumes.Area(backup))
    source, bad = volumes.Area(backup), volumes.Area(name)
    need(bad.sectors == source.sectors, "the backup is of an area of another size")
    said_area = said_generation = False
    try:
        need(read_header(bad.read(0, 1)) == (good.area, good.chunks), "stranger")
        said_area = True
    except Damaged as why:
        need(str(why) != "stranger", "the backup is of another area")
        need(bad.read(0, 1)[:8] != volumes.AREA, "the file has an area of 0.1")
    sector = bad.read(1, 1)
    if sector[:8] == SELECTOR and seal_good(sector):
        need(sector == source.read(1, 1), "the selector is good, and is not the backup's: the backup is of another area or generation")
        said_area = said_generation = True
    start = bank_start(good.generation)
    for at in (192, 448):
        w = words(bad.read(at, 1))
        if struct.pack("<Q", w[0]) == GRAPH and w[2] == good.area and w[3] > good.generation and not said_generation:
            need(False, f"the file has a bank of generation {w[3]}, which is later than the backup's")
    if good.generation and not said_generation and bad.read(start, BANK) == source.read(start, BANK):
        said_area = said_generation = True
    need(said_area and said_generation, "nothing in the file says that it is of the backup's area and generation")
    with open(new, "xb"):
        pass
    try:
        shutil.copyfile(name, new)
        area = volumes.Area(new, write=True)
        if good.generation:
            area.write(start, source.read(start, BANK))
        area.sync()
        area.write(1, source.read(1, 1))
        area.sync()
        area.write(0, source.read(0, 1))
        area.sync()
        summary(Inventory(volumes.Area(new)))
    except BaseException:
        os.unlink(new)
        raise


def main(args):
    try:
        match args:
            case ["check", name]:
                summary(Inventory(volumes.Area(name)))
            case ["list", name]:
                listing(Inventory(volumes.Area(name)))
            case ["repair", name, backup, new]:
                if os.path.lexists(new):
                    raise Damaged(f"{new} is there already")
                repair(name, backup, new)
            case ["demo", *rest]:
                here = os.path.dirname(os.path.realpath(__file__))
                os.execv(sys.executable, [sys.executable, f"{here}/inventory-demo.py", *rest])
            case _:
                sys.exit(__doc__)
    except Damaged as why:
        sys.exit(f"inventory.py: {why}")


if __name__ == "__main__":
    main(sys.argv[1:])
