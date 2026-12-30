#!/usr/bin/env bash
# Checks every proof of ratvisor again, keeping nothing from earlier runs:
#
#   1. the spec library Rv and the model theorems RvModel, with the standalone AnTT checker and no
#      cache (it refuses holes and unlisted axioms, and checks the x86 model they import too);
#   2. the Rattle logic with Rv and RvModel mounted next to the toolchain's 42 libraries and the
#      x86 model (the logic step refuses a library with a hole or an axiom);
#   3. each of the nineteen crates, in order: its contracts, the theorem that its code meets them, and
#      the typing of that theorem, into a fresh output folder;
#   4. that nothing was assumed: no output was made with an axiom, no step was given an option
#      that skips proofs, and the sources hold no axiom or unproved marker.
#
# usage: check-all.sh [OUT]       (default OUT: build/check; it is emptied first)
#
# Prints one line per step and exits non-zero if any step fails. Logs are in OUT/*.log.
set -uo pipefail
here=$(dirname "$(readlink -f "$0")")
source "$here/prove/env.sh"
out=$(readlink -f -m "${1:-$ROOT/build/check}")
case $out in "$ROOT"/build/*) ;; *) echo "check-all.sh: OUT must be under $ROOT/build" >&2; exit 2 ;; esac
rm -rf "${out:?}"
mkdir -p "$out"
# The proving scripts accept axioms, extra options (such as --unproved-module) and another x86
# model through these; a full check must not have any.
unset AXIOMS RV_THEOREM_OPTIONS RV_VERDICT_OPTIONS X86 X86_ANY
export ANTT_HOME=$ROOT/upstream/rattle/antt
antt=$ANTT_HOME/target/release/antt
crates=(rv_volumes rv_state rv_switch rv_hw rv_screen rv_serial rv_tables rv_setup rv_microcode rv_exit rv_nvme rv_usb rv_area rv_nic rv_vm rv_net rv_term rv_shell ratvisor)
failed=0

step() {   # step NAME COMMAND...: runs COMMAND with its output in OUT/NAME.log
  local name=$1; shift
  local start=$SECONDS
  if "$@" > "$out/$name.log" 2>&1; then
    printf '%-22s passed  (%4d s)\n' "$name" $((SECONDS - start))
  else
    printf '%-22s FAILED  (%4d s), see %s\n' "$name" $((SECONDS - start)) "$out/$name.log"
    failed=1
  fi
}

antt_project() {   # antt_project FOLDER: a whole project, no cache, and every declaration admitted
  local folder=$1 log
  log=$(cd "$folder" && "$antt" check --no-cache -j "$THREADS" . 2>&1)
  local status=$?
  printf '%s\n' "$log"
  [ $status = 0 ] || return 1
  # The summary must say that nothing was rejected and nothing has a hole.
  grep -q -E '[0-9]+ declaration\(s\) admitted, 0 not' <<< "$log" || return 1
  ! grep -q -E 'with errors|[1-9][0-9]* with holes|[1-9][0-9]* rejected' <<< "$log"
}

no_assumptions() {   # the sources and the outputs carry no axiom and no skipped proof
  local bad=0
  # Rattle: an import's contract is an assumption by design (rv_hw's unsafe extern blocks). The
  # other ways to skip a proof are options of the proving steps, which this script clears above.
  # AnTT: axioms and postulates in ratvisor's own logic and proofs (holes are refused by the
  # checks above, which fail on any declaration with a hole).
  if grep -n -E '^ *(pub +)?(axiom|postulate)\b' -r --include='*.antt' "$ROOT"/logic "$ROOT"/crates; then bad=1; fi
  # Neither project file may list an axiom for the checks above to admit.
  if grep -n '"axioms"' "$ROOT"/logic/rv/antt-project.json "$ROOT"/logic/model/antt-project.json; then
    bad=1
  fi
  # Every output's stamp lists the axioms, the holes and the assumed declarations that it rests on,
  # one line each ("--@ axioms [...]"): every list must be empty, and there must be stamps to read.
  local stamps
  stamps=$(grep -r -a -h -E '^--@ (axioms|holes|rests-on) ' "$out/proved" 2> /dev/null)
  if [ -z "$stamps" ]; then echo "no stamp found in $out/proved"; bad=1; fi
  if grep -v -x -E -e '--@ (axioms|holes|rests-on) \[\]' <<< "$stamps"; then bad=1; fi
  echo "$(grep -c -E '^--@ axioms ' <<< "$stamps") stamps read"
  [ $bad = 0 ] && echo "no axiom, hole marker or skipped proof found"
  return $bad
}

step rv-antt antt_project "$ROOT/logic/rv"
step model-antt antt_project "$ROOT/logic/model"
step rattle-logic bash "$here/logic.sh" "$out/logic"
for crate in "${crates[@]}"; do
  step "prove-$crate" env RV_LOGIC="$out/logic" RV_OUT="$out/proved" bash "$here/prove.sh" "$crate"
done
step no-assumptions no_assumptions

if [ $failed = 0 ]; then
  echo "check-all.sh: every check passed ($out)"
else
  echo "check-all.sh: some checks FAILED ($out)"
fi
exit $failed
