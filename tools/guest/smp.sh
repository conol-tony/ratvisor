#!/bin/bash
# Runs inside the guest: every processor runs under the hypervisor, and a processor that the guest
# stops can be started again (by INIT and SIPI, which the hypervisor does for it).
echo "== processors"
echo "online: $(cat /sys/devices/system/cpu/online), nproc: $(nproc)"
sudo dmesg | grep -E "smp: Brought up|smpboot: Total of|x86: Booting SMP|NUMA|SRAT|node [0-9]" | cut -c1-160
lscpu | grep -E "^CPU\(s\)|On-line|NUMA|^Thread|^Core|^Socket"

check_all() {
  echo "== CPUID on each processor"
  sudo modprobe cpuid
  sudo python3 - <<'PY'
import glob, os, struct
for path in sorted(glob.glob('/dev/cpu/[0-9]*/cpuid'), key=lambda p: int(p.split('/')[3])):
    fd = os.open(path, os.O_RDONLY)
    def cpuid(leaf, sub=0):
        return struct.unpack('<4I', os.pread(fd, 16, leaf | (sub << 32)))
    _, b, c, d = cpuid(0x40000000)
    name = struct.pack('<3I', b, c, d).decode('ascii', 'replace')
    _, b1, c1, _ = cpuid(1)
    print('cpu %s: apic id %d, leaf 0x40000000 %r, vmx %d, hypervisor %d'
          % (path.split('/')[3], b1 >> 24, name, c1 >> 5 & 1, c1 >> 31 & 1))
    os.close(fd)
PY
  echo "== VMCALL on each processor"
  for cpu in $(seq 0 $(($(nproc --all) - 1))); do
    [ "$(cat /sys/devices/system/cpu/cpu$cpu/online 2>/dev/null || echo 1)" = 1 ] || continue
    taskset -c "$cpu" python3 - "$cpu" <<'PY'
import ctypes, mmap, os, signal, sys
pid = os.fork()
if pid == 0:
    code = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
    code.write(b"\x0f\x01\xc1\xc3")         # vmcall; ret
    ctypes.CFUNCTYPE(None)(ctypes.addressof(ctypes.c_char.from_buffer(code)))()
    os._exit(0)
_, status = os.waitpid(pid, 0)
where = os.sched_getaffinity(0)
print('cpu %s (affinity %s): vmcall %s' % (sys.argv[1], sorted(where),
      'killed by ' + signal.Signals(os.WTERMSIG(status)).name if os.WIFSIGNALED(status) else 'returned'))
PY
  done
}

check_all
echo "== each processor but the first, stopped and started again"
for dir in /sys/devices/system/cpu/cpu[0-9]*; do
  [ -f "$dir/online" ] || continue
  cpu=${dir##*cpu}
  echo 0 | sudo tee "$dir/online" > /dev/null && echo "cpu $cpu offline: $(cat /sys/devices/system/cpu/online)"
  sleep 1
  echo 1 | sudo tee "$dir/online" > /dev/null && echo "cpu $cpu online again: $(cat /sys/devices/system/cpu/online)"
done
sudo dmesg | grep -E "smpboot|CPU[0-9]+ is now offline|Booting Node" | tail -n 20 | cut -c1-160
check_all
echo "== all processors busy at once for a while"
for cpu in $(seq 0 $(($(nproc) - 1))); do
  taskset -c "$cpu" sh -c 'i=0; while [ $i -lt 200000 ]; do i=$((i+1)); done' &
done
wait
echo "load done: $(cat /proc/loadavg)"
echo "== done"
