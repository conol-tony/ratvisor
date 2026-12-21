# Runs inside the guest: restarts the machine. The firmware then starts ratvisor again, on every
# processor, and it boots the guest again (run with REBOOT=1, so that QEMU resets the machine).
echo "== processors online: $(cat /sys/devices/system/cpu/online); rebooting"
sudo systemctl reboot
