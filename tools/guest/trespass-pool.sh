#!/bin/bash
# Runs inside the guest, booted by the shell's `boot` command: reads one word of a page of the
# memory set aside for virtual machines, which it maps from /dev/mem (a plain read of /dev/mem
# fails in Linux itself, which has no mapping of reserved memory). The guest's EPT has no such
# page, so the word never comes: the machine stops. PAGE is the page's number (0x100000 is 4 GiB).
page=${PAGE:-0x100000}
sync
sudo python3 - "$((page))" <<'PY'
import mmap, os, sys
page = int(sys.argv[1])
fd = os.open("/dev/mem", os.O_RDONLY | os.O_SYNC)
view = mmap.mmap(fd, 4096, mmap.MAP_SHARED, mmap.PROT_READ, offset=page * 4096)
print(f"== mapped page {page:#x}; reading it", flush=True)
word = int.from_bytes(view[0:4], "little")
print(f"== THE GUEST READ THE PAGE: {word:#010x}", flush=True)
PY
echo "== the script went on"
