#!/usr/bin/env bash
# Prints QEMU options for NUMA nodes of equal size that split the processors and the memory evenly,
# with distance 10 within a node and 20 between nodes: numa-args.sh NODES PROCESSORS MEMORY_MIB
# For example: QEMU_ARGS="$(tools/numa-args.sh 2 8 2048)" SMP=8 MEM=2048 tools/demo.sh RUN tools/guest/numa.sh
set -euo pipefail
nodes=$1 cpus=$2 mem=$3
per_cpu=$((cpus / nodes)) per_mem=$((mem / nodes))
out=()
for ((n = 0; n < nodes; n++)); do
  first=$((n * per_cpu)) last=$((n * per_cpu + per_cpu - 1))
  out+=(-object "memory-backend-ram,id=m$n,size=${per_mem}M"
    -numa "node,nodeid=$n,cpus=$first-$last,memdev=m$n")
done
for ((a = 0; a < nodes; a++)); do
  for ((b = a + 1; b < nodes; b++)); do
    out+=(-numa "dist,src=$a,dst=$b,val=20")
  done
done
echo "${out[*]}"
