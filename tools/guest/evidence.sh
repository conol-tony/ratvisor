#!/bin/bash
# Runs inside the guest: what the guest can see of the hypervisor under it.
echo "== kernel"
uname -r
echo "== processor flags"
echo "vmx flag count: $(grep -c -w vmx /proc/cpuinfo)"
echo "hypervisor flag: $(grep -m1 -o -w hypervisor /proc/cpuinfo)"
echo "== what the kernel made of the machine"
sudo dmesg | grep -i -E "hypervisor|paravirtualized|kvm-|x86/fpu: Enabled|unchecked MSR" | cut -c1-160
echo "== CPUID, as the guest reads it"
sudo modprobe cpuid
sudo python3 - <<'PY'
import os, struct
fd = os.open('/dev/cpu/0/cpuid', os.O_RDONLY)
def cpuid(leaf, sub=0):
    return struct.unpack('<4I', os.pread(fd, 16, leaf | (sub << 32)))
a, b, c, d = cpuid(0x40000000)
print('leaf 0x40000000: eax=%#x name=%r' % (a, struct.pack('<3I', b, c, d).decode('ascii', 'replace')))
print('leaf 0x40000001: %#x %#x %#x %#x' % cpuid(0x40000001))
a, b, c, d = cpuid(1)
print('leaf 1: ecx=%#010x vmx=%d smx=%d hypervisor=%d osxsave=%d' % (c, c >> 5 & 1, c >> 6 & 1, c >> 31 & 1, c >> 27 & 1))
print('leaf 1: x2apic=%d dtes64=%d ds-cpl=%d ds=%d' % (c >> 21 & 1, c >> 2 & 1, c >> 4 & 1, d >> 21 & 1))
a, b, c, d = cpuid(6)
print('leaf 6: hardware-feedback=%d thread-director=%d' % (a >> 19 & 1, a >> 23 & 1))
a, b, c, d = cpuid(7)
print('leaf 7: sgx=%d processor-trace=%d pconfig=%d' % (b >> 2 & 1, b >> 25 & 1, d >> 18 & 1))
a, b, c, d = cpuid(0xd, 1)
print('leaf 0xd.1: xsaves=%d xss-processor-trace=%d' % (a >> 3 & 1, c >> 8 & 1))
PY
echo "== MSRs that the guest may read but not write, and one that it may write"
sudo modprobe msr
sudo python3 - <<'PY'
import errno, os, struct
fd = os.open('/dev/cpu/0/msr', os.O_RDWR)
def name(e):
    return errno.errorcode.get(e.errno, str(e.errno))
for label, index in (('IA32_APIC_BASE', 0x1b), ('IA32_MISC_ENABLE', 0x1a0), ('IA32_PEBS_ENABLE', 0x3f1),
                     ('IA32_RTIT_CTL', 0x570), ('IA32_DS_AREA', 0x600), ('IA32_HW_FEEDBACK_CONFIG', 0x17d1),
                     ('IA32_TSC_AUX', 0xc0000103)):
    try:
        value = struct.unpack('<Q', os.pread(fd, 8, index))[0]
    except OSError as e:
        print('%s (%#x): the read faults (%s); writing 0: ' % (label, index, name(e)), end='')
        value = 0
    else:
        print('%s (%#x) = %#x; writing it back: ' % (label, index, value), end='')
    try:
        os.pwrite(fd, struct.pack('<Q', value), index)
        print('written')
    except OSError as e:
        print('refused (%s)' % name(e))
PY
echo "== the hypervisor's memory, in the guest's map"
sudo grep -i -E "^10000000-103fffff" /proc/iomem
echo "== a VMX instruction in the guest"
python3 - <<'PY'
import ctypes, mmap, os, signal
pid = os.fork()
if pid == 0:
    code = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
    code.write(b"\x0f\x01\xc1\xc3")         # vmcall; ret
    ctypes.CFUNCTYPE(None)(ctypes.addressof(ctypes.c_char.from_buffer(code)))()
    os._exit(0)
_, status = os.waitpid(pid, 0)
if os.WIFSIGNALED(status):
    print('vmcall: killed by', signal.Signals(os.WTERMSIG(status)).name)
else:
    print('vmcall: returned')
PY
echo "== done"
