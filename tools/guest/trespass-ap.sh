# Runs inside the guest (SMP of 4 or more): reads the first page of the hypervisor's memory through
# /dev/mem on the processor with index 3. The EPT has no such page, so the hypervisor on that
# processor stops the whole machine: it says why, and every other processor stops with it.
echo "== processors online: $(cat /sys/devices/system/cpu/online)"
echo "== reading the hypervisor's memory at 0x10000000 on processor 3"
sudo taskset -c 3 dd if=/dev/mem of=/dev/null bs=4096 skip=$((0x10000)) count=1
echo "== still running"
