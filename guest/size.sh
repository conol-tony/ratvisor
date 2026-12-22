# A serial console does not tell its size: ratvisor's command line does.
if [ "$(tty)" = /dev/ttyS0 ]; then
  for word in $(cat /proc/cmdline); do
    case $word in
      ratvisor.rows=*) stty rows "$(printf %d "$((10#${word#*=}))")" ;;
      ratvisor.columns=*) stty cols "$(printf %d "$((10#${word#*=}))")" ;;
    esac
  done
fi
