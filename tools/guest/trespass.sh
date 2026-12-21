#!/bin/bash
# Runs inside the guest: reads the first page of the hypervisor's memory through /dev/mem. The
# hypervisor's EPT has no such page for the guest, so this never returns: the machine stops.
echo "== reading the hypervisor's memory at 0x10000000"
sync
sudo dd if=/dev/mem of=/dev/null bs=4096 skip=$((0x10000)) count=1
echo "== the read returned: the guest reached the hypervisor's memory"
