# Run in the guest by tools/demo.sh, with QEMU's NUMA options (tools/numa-args.sh): what the guest
# knows of its NUMA nodes, and whether memory that a process touches on a node's processor comes
# from that node.
echo "== nodes"
lscpu | grep -i -E '^NUMA|^CPU\(s\)'
for n in /sys/devices/system/node/node[0-9]*; do
  echo "$(basename "$n"): cpus $(cat "$n/cpulist"), distance $(cat "$n/distance"), $(grep MemTotal "$n/meminfo" | awk '{print $4, $5}')"
done
sudo dmesg | grep -i -E 'NUMA|SRAT|SLIT|node [0-9]' | grep -v -E 'zone|On node' | head -20
echo "== memory touched on each node's first processor comes from that node"
used() { awk '/MemUsed/ {print $4}' "/sys/devices/system/node/node$1/meminfo"; }
for n in /sys/devices/system/node/node[0-9]*; do
  node=${n##*node}
  cpu=$(cut -d, -f1 "$n/cpulist" | cut -d- -f1)
  before=$(used "$node")
  taskset -c "$cpu" python3 -c '
import sys, time
block = bytearray(256 * 1024 * 1024)
for i in range(0, len(block), 4096):
    block[i] = 1
open(sys.argv[1], "w").write("ready")
time.sleep(3)
' "/tmp/ready$node" &
  while [ ! -s "/tmp/ready$node" ]; do sleep 0.2; done
  during=$(used "$node")
  others=""
  for m in /sys/devices/system/node/node[0-9]*; do
    other=${m##*node}
    [ "$other" = "$node" ] || others="$others node$other:$(used "$other")kB"
  done
  wait
  echo "node$node (cpu $cpu): used $before kB before, $during kB while 256 MiB are touched (+$(( (during - before) / 1024 )) MiB);$others"
done
echo "== memory per node, from the firmware's map"
sudo dmesg | grep -E 'NODE_DATA|Initmem setup node|node   [0-9]: \[mem' | head -10
