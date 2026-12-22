#!/bin/bash
# In a guest with QEMU's `edu` device: has it copy memory by DMA. First a page of this program's own
# (the control, which has to work), then the hypervisor's image, read and written. Under ratvisor
# with an IOMMU the last two have to do nothing.
sudo python3 - <<'PY'
import ctypes, glob, mmap, os, struct, time
dev = next(d for d in glob.glob('/sys/bus/pci/devices/*')
           if open(d + '/vendor').read().strip() == '0x1234' and open(d + '/device').read().strip() == '0x11e8')
open(dev + '/enable', 'w').write('1')
with open(dev + '/config', 'r+b', buffering=0) as c:
    c.seek(4); cmd = struct.unpack('<H', c.read(2))[0]
    c.seek(4); c.write(struct.pack('<H', cmd | 6))          # memory space and bus master
bar = mmap.mmap(os.open(dev + '/resource0', os.O_RDWR | os.O_SYNC), 0x1000)
page = mmap.mmap(-1, 4096, mmap.MAP_SHARED | mmap.MAP_ANONYMOUS | 0x2000)
page[:] = b'own page' * 512
ctypes.CDLL(None).mlock(ctypes.c_void_p(ctypes.addressof(ctypes.c_char.from_buffer(page))), 4096)
va = ctypes.addressof(ctypes.c_char.from_buffer(page))
with open('/proc/self/pagemap', 'rb') as f:
    f.seek(va // 4096 * 8); own = (struct.unpack('<Q', f.read(8))[0] & ((1 << 55) - 1)) * 4096
def reg(at): return (ctypes.c_uint64).from_buffer(bar, at)
def copy(src, dst, n, to_ram):
    reg(0x80).value = src; reg(0x88).value = dst; reg(0x90).value = n
    reg(0x98).value = 1 | (2 if to_ram else 0)
    for _ in range(100):
        if not reg(0x98).value & 1: return
        time.sleep(0.05)
    print('the device did not finish')
def read(at):                                               # through the device's own buffer
    page[:64] = b'\xee' * 64
    copy(own + 64, 0x40000, 64, False)                      # so that nothing old is in it
    copy(at, 0x40000, 64, False)
    copy(0x40000, own, 64, True)
    return bytes(page[:64])
print('own page at', hex(own))
print('control   ', read(own + 1024)[:24])
HV = 0x10000000
before = read(HV); print('hypervisor', before[:24].hex())
page[2048:2112] = b'\xf4' * 64
AT = 0x101fff00                                             # past the image's end, unused
copy(own + 2048, 0x40000, 64, False); copy(0x40000, AT, 64, True)
print('written   ', read(AT)[:24].hex())
PY
sudo dmesg | tail -3
