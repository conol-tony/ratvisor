#!/usr/bin/env bash
# Proves the crates: for each, in the order of their dependencies, the contracts, the theorem
# that the code meets them, and the typing of that theorem. A step that fails stops the run.
#
# usage: prove.sh [--trial] [CRATE...]     (default: every crate)
#
# --trial runs only the theorem step of the named crates, quickly, and prints the goals that are
# still open. The crates below them must have been proved before. Run tools/logic.sh first, and
# again whenever a file under logic/ changes.
set -euo pipefail
here=$(dirname "$(readlink -f "$0")")
source "$here/prove/env.sh"
logic=${RV_LOGIC:-$ROOT/build/logic}
HASHES=$logic/hashes
CHECKED=$logic/full
LOGIC=("${LOGIC_ARGS[@]}")
while IFS= read -r pair; do LOGIC+=(--logic "$pair"); done < "$logic/libraries"
OUT=${RV_OUT:-$ROOT/build/proved}
source "$here/prove/rv.sh"

# Each crate, with the crates that it uses directly.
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
order=(rv_volumes rv_state rv_switch rv_hw rv_screen rv_serial rv_tables rv_setup rv_microcode rv_exit rv_nvme rv_usb rv_area rv_nic rv_vm rv_net rv_term rv_shell ratvisor)

trial=
[ "${1:-}" != --trial ] || { trial=1; shift; }
crates=("$@")
[ ${#crates[@]} != 0 ] || crates=("${order[@]}")
for crate in "${order[@]}"; do
  [[ " ${crates[*]} " == *" $crate "* ]] || continue
  [ -d "$ROOT/crates/$crate" ] || { echo "prove.sh: no crate $crate" >&2; exit 2; }
  if [ -n "$trial" ]; then
    rv_trial lib "$crate" "$ROOT/crates/$crate" ${uses[$crate]}
  else
    rv_lib "$crate" "$ROOT/crates/$crate" ${uses[$crate]}
    [ -s "$OUT/$crate.typing" ] || { echo "prove.sh: $crate is not proved" >&2; exit 1; }
  fi
done
