# Run in the guest by tools/demo.sh: has Linux wait 10 ms between INIT and the first SIPI when it
# starts a processor (cpu_init_udelay), from the next boot on. Under nested KVM a parked virtual
# processor can take longer to wake than Linux's default of no wait, and KVM drops a SIPI that
# comes while the processor is in VMX root operation, handling the INIT (see README, "Limits").
echo 'GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT cpu_init_udelay=10000"' |
  sudo tee /etc/default/grub.d/99-ratvisor.cfg
sudo update-grub 2>&1 | tail -3
sudo grep -m1 -o "cpu_init_udelay=[0-9]*" /boot/grub/grub.cfg
