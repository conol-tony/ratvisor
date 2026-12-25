#!/usr/bin/env bash
# Says whether an initial file system of tools/make-guest.sh is older than what this repository puts in it. An old
# one would start a machine whose root drive is empty, and leave the drive empty.
#
# usage: guest-old.sh INITRD      exit status 0 if it is old, or not there
here=$(dirname "$(readlink -f "$0")")
for file in "$here"/../guest/* "$here/make-guest.sh"; do
  [ ! "$file" -nt "$1" ] || exit 0
done
exit 1
