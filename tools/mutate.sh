#!/usr/bin/env bash
# A negative control: changes one place of a crate's code, in a copy, and tries the proof again.
# A proof that still passes says that nothing proved depends on that place.
#
# usage: mutate.sh CRATE NAME OLD NEW      (OLD must occur exactly once in the crate's lib.rt)
#
# Prints "NAME: killed" with the functions whose goals are now open, or "NAME: SURVIVED". The
# copy and its log stay in build/mutants/NAME and build/mutants/NAME.log. The crates below CRATE
# must have been proved (tools/prove.sh).
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
source "$here/prove/env.sh"
crate=$1 name=$2 old=$3 new=$4
logic=${RV_LOGIC:-$ROOT/build/logic}
HASHES=$logic/hashes
CHECKED=$logic/full
LOGIC=("${LOGIC_ARGS[@]}")
while IFS= read -r pair; do LOGIC+=(--logic "$pair"); done < "$logic/libraries"
OUT=${RV_OUT:-$ROOT/build/proved}
source "$here/prove/rv.sh"
declare -A uses=(
  [rv_hw]="core"
  [rv_screen]="core rv_hw"
  [rv_serial]="core rv_hw rv_screen"
  [rv_tables]="core rv_hw"
  [rv_setup]="core rv_hw rv_screen rv_serial rv_tables"
  [rv_microcode]="core rv_hw rv_screen rv_serial"
  [rv_nic]="core rv_hw"
  [rv_usb]="core rv_hw rv_screen rv_serial rv_nvme"
  [rv_nvme]="core rv_hw"
  [rv_volumes]="core"
  [rv_state]="core"
  [rv_switch]="core"
  [rv_area]="core rv_hw rv_screen rv_serial rv_nvme rv_usb rv_volumes"
  [rv_vm]="core rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_area rv_usb"
  [rv_net]="core rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_switch rv_area rv_nic rv_usb rv_vm"
  [rv_term]="core rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_area rv_usb rv_vm"
  [rv_shell]="core rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_switch rv_area rv_nic rv_usb rv_vm rv_net rv_term"
  [rv_exit]="core rv_hw rv_screen rv_serial rv_tables rv_setup"
  [ratvisor]="core rv_hw rv_screen rv_serial rv_tables rv_setup rv_exit rv_nvme rv_volumes rv_state rv_switch rv_area rv_nic rv_usb rv_vm rv_net rv_term rv_shell"
)
mutants=$ROOT/build/mutants
mkdir -p "$mutants"
copy=$mutants/$name
rm -rf "${copy:?}"
cp -R "$ROOT/crates/$crate" "$copy"
python3 - "$copy/src/lib.rt" "$old" "$new" <<'PY'
import sys
path, old, new = sys.argv[1:]
text = open(path).read()
if text.count(old) != 1:
    sys.exit("mutate.sh: the old text occurs %d times, not once" % text.count(old))
open(path, "w").write(text.replace(old, new))
PY
# The trial writes its cache beside the proved outputs, under the mutant's name.
status=0
OUT=$mutants/out-$name
mkdir -p "$OUT"
for file in "${RV_OUT:-$ROOT/build/proved}"/*; do
  case $file in
    */"$crate".*) ;;                       # the mutant has its own state
    *) ln -sf "$file" "$OUT/" ;;
  esac
done
rv_trial lib "$crate" "$copy" ${uses[$crate]} > "$mutants/$name.log" 2>&1 || status=$?
if [ $status = 0 ]; then
  echo "$name: SURVIVED"
else
  echo "$name: killed ($(grep -c '^    goal ' "$mutants/$name.log") goals open: $(grep '^error: `' "$mutants/$name.log" | sed 's/^error: `\([^`]*\)`.*/\1/' | sort -u | tr '\n' ' '))"
fi
